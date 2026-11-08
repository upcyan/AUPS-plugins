"""域名代理服务器：完整浏览器代理请求流水线（cf_proxy HANDOFF §2）。

0. OPTIONS → 204（CORS 预检不触发鉴权）
1. 鉴权：Basic / 会话 Cookie / 同源子资源 fallback
2. 路由：显式前缀 → 干净路径 Cookie → usage 输入页三分流
2.5 SSRF 单一放行点（proxy.validate_target）
3. 防自代理死循环（目标=本域 → 302 解包）
4. WebSocket 原生 socket 双向隧道
5. 回源 http.client：请求头黑名单 + Host/Referer/Origin 换写 + 自身 Cookie 过滤 + 请求体流式
6. 响应头白名单转发；Location / WWW-Authenticate 重写；Set-Cookie 去 Domain、Path=/、Secure 条件化
7. 分支：text/html 缓冲改写注入 / text/css url() 重写 / 其余流式透传（不落内存）
"""
import gzip
import json
import re
import socket
import ssl
import threading
import urllib.parse
import zlib
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ...errors import AppError
from . import auth, proxy, rewrite, service

MAX_HTML = 8 * 1024 * 1024
MAX_CSS = 4 * 1024 * 1024
CHUNK = 65536
WS_HEADERS = ("sec-websocket-key", "sec-websocket-version", "sec-websocket-protocol", "sec-websocket-extensions")

# 请求头黑名单：剥离 hop-by-hop、代理自身头与 Sec-Fetch-*（HANDOFF §5.4-7）
REQ_DENY = frozenset((
    "host", "connection", "keep-alive", "proxy-connection", "transfer-encoding", "te", "trailers",
    "upgrade", "content-length", "expect", "accept-encoding", "cookie", "authorization",
    "x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "x-real-ip",
))
REQ_DENY_PREFIX = ("sec-fetch-", "proxy-", "x-aups-")

# 响应头白名单：CSP/XFO/COOP/COEP/CORP/Permissions-Policy/HSTS/report-to/nel/alt-svc 天然被剥
RESP_ALLOW = frozenset((
    "content-type", "content-length", "content-range", "content-encoding", "content-language",
    "etag", "last-modified", "accept-ranges", "cache-control", "expires", "vary",
    "location", "www-authenticate", "docker-content-digest",
))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AUPS-domainproxy"
    sys_version = ""

    # ---- 方法分发 ----
    def do_OPTIONS(self):
        self._send(204, [("content-length", "0")], b"")
        self.wfile.flush()

    def do_HEAD(self):
        self._pipeline()

    def do_GET(self):
        self._pipeline()

    def do_POST(self):
        self._pipeline()

    def do_PUT(self):
        self._pipeline()

    def do_PATCH(self):
        self._pipeline()

    def do_DELETE(self):
        self._pipeline()

    def log_message(self, fmt, *args):
        pass

    # ---- 主流水线 ----
    def _pipeline(self):
        try:
            cfg = service.read_config()
            own_host = (self.headers.get("host") or "").lower().rstrip(".")
            own_scheme = (self.headers.get("x-forwarded-proto") or "http").strip()
            own_origin = own_scheme + "://" + own_host
            gate = _gate(cfg)
            allow = service.allowlist(cfg)
            allow_public = bool(cfg.get("allow_public"))

            if not self._authorized(cfg, own_host):
                return
            target = self._route(cfg, gate, allow, allow_public, own_origin)
            if target is None:
                return
            scheme, host, port, path_q = target
            if host == own_host:
                # 防自代理死循环：302 解包（HANDOFF §5.4-5）
                self._redirect(302, scheme + "://" + host + path_q)
                return
            if self.headers.get("upgrade", "").lower() == "websocket":
                self._ws_tunnel(target, own_host)
                return
            self._upstream(cfg, target, own_host, own_origin, gate)
        except AppError as e:
            try:
                self._error_page(403, "代理请求被拒绝", str(e))
            except Exception:
                pass
        except Exception as e:
            try:
                self._error_page(502, "代理请求失败", str(e))
            except Exception:
                pass

    # ---- 鉴权 ----
    def _authorized(self, cfg, own_host):
        self._set_session_after_basic = False
        if auth.authorized(self.headers, cfg):
            # Basic 首登成功 → 下发会话 Cookie（cf_proxy HANDOFF §6）
            self._set_session_after_basic = auth.check_basic(
                self.headers.get("authorization"), cfg.get("auth_user"), cfg.get("auth_pass"))
            return True
        if auth.subresource_allowed(self.headers, own_host):
            return True
        body = _page(401, "需要登录", "请输入访问凭据（浏览器会弹出认证框），或通过 <code>/使用说明</code> 中的方式携带凭据访问。")
        self._send(401, [
            ("WWW-Authenticate", 'Basic realm="domainproxy"'),
            ("Cache-Control", "no-store"),
            ("Content-Type", "text/html; charset=utf-8"),
            ("Content-Length", str(len(body))),
        ], body)
        return False

    # ---- 路由 ----
    def _route(self, cfg, gate, allow, allow_public, own_origin):
        """返回 validate_target 元组；usage/错误分支内自行响应并返回 None。"""
        own_host = (self.headers.get("host") or "").lower().rstrip(".")
        path = self.path
        prefix_part = None
        if path.startswith(gate):
            cand = proxy.normalize_target(path[len(gate):])
            if re.match(r"^https?://", cand, re.IGNORECASE):
                prefix_part = cand
        if prefix_part is None:
            u = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query).get("u")
            if u:
                # usage 页表单回跳
                self._redirect(302, own_origin + gate + proxy.normalize_target(u[0]))
                return None
        if prefix_part is not None:
            try:
                return proxy.validate_target(prefix_part, allow, allow_public)
            except Exception as e:
                self._error_page(403, "目标被拒绝", str(e))
                return None
        # 干净路径 / usage 三分流
        cookies = auth.parse_cookies(self.headers.get("cookie"))
        cookie_target = _decode_site_cookie(cookies.get(auth.SITE_COOKIE, ""))
        document = "text/html" in (self.headers.get("accept") or "")
        site_fetch = (self.headers.get("sec-fetch-site") or "").strip().lower()
        referer = self.headers.get("referer") or ""
        same_origin_ref = referer and auth._referer_host(referer) == own_host
        if not cookie_target:
            self._usage_page(cfg, own_origin, gate)
            return None
        if path in ("/", "") and document and not same_origin_ref:
            self._usage_page(cfg, own_origin, gate)
            return None
        scheme, chost = cookie_target
        try:
            return proxy.validate_target(scheme + "://" + chost + path, allow, allow_public)
        except Exception as e:
            self._error_page(403, "目标被拒绝", str(e))
            return None

    # ---- HTTP 回源与响应 ----
    def _upstream(self, cfg, target, own_host, own_origin, gate):
        scheme, host, port, path_q = target
        site = service.resolve_site(cfg, host)
        headers = self._build_request_headers(target, own_host, gate)
        body, encode_chunked, total = self._request_body()
        if total > 0 and self.command != "HEAD":
            headers["Content-Length"] = str(total)
        elif encode_chunked:
            headers["Transfer-Encoding"] = "chunked"
        resp = proxy.fetch_upstream(self.command, target, headers, body=body, encode_chunked=encode_chunked)
        try:
            self._respond(resp, target, site, cfg, own_origin, gate)
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def _build_request_headers(self, target, own_host, gate):
        scheme, host, port, path_q = target
        target_origin = scheme + "://" + host
        out = {}
        for k, v in self.headers.items():
            lk = k.lower()
            if lk in REQ_DENY or any(lk.startswith(p) for p in REQ_DENY_PREFIX):
                continue
            if lk == "referer":
                mapped = _map_self_url(v, own_host, gate, target_origin)
                if mapped:
                    out["Referer"] = mapped
                continue
            if lk == "origin":
                try:
                    op = urllib.parse.urlsplit(v.strip())
                    own = (op.hostname or "").lower().rstrip(".") == own_host
                except ValueError:
                    own = False
                out["Origin"] = target_origin if own else v
                continue
            out[k] = v
        out["Accept-Encoding"] = "gzip"
        # 过滤代理自身 Cookie，转发上游 Cookie
        cookies = auth.parse_cookies(self.headers.get("cookie"))
        upstream = {k: v for k, v in cookies.items() if k not in (auth.SESSION_COOKIE, auth.SITE_COOKIE)}
        if upstream:
            out["Cookie"] = "; ".join(k + "=" + v for k, v in upstream.items())
        if self.headers.get("authorization"):
            out["Authorization"] = self.headers.get("authorization")
        return out

    def _request_body(self):
        """把请求体转成流。返回 (iter, encode_chunked, content_length_or_None)。"""
        te = (self.headers.get("transfer-encoding") or "").lower()
        if "chunked" in te:
            return self._chunked_reader(), True, None
        try:
            total = int(self.headers.get("content-length") or 0)
        except ValueError:
            total = 0
        if total <= 0:
            return None, False, 0
        if self.command == "HEAD":
            return None, False, total
        remaining = [total]

        def gen():
            while remaining[0] > 0:
                chunk = self.rfile.read(min(CHUNK, remaining[0]))
                if not chunk:
                    break
                remaining[0] -= len(chunk)
                yield chunk
        return gen(), False, total

    def _chunked_reader(self):
        while True:
            line = self.rfile.readline(65536).strip()
            if b";" in line:
                line = line.split(b";", 1)[0]
            try:
                size = int(line or b"0", 16)
            except ValueError:
                break
            if size == 0:
                while True:
                    trailer = self.rfile.readline(65536)
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                break
            remaining = size
            while remaining > 0:
                chunk = self.rfile.read(min(CHUNK, remaining))
                if not chunk:
                    return
                remaining -= len(chunk)
                yield chunk
            self.rfile.readline(65536)

    def _respond(self, resp, target, site, cfg, own_origin, gate):
        scheme, host, port, path_q = target
        status = resp.status
        headers = resp.headers
        ctype = (headers.get("content-type") or "").strip()
        base_ctype = ctype.split(";")[0].strip().lower()
        rewriteable = site.get("profile") != "registry"
        secure = own_origin.startswith("https://")

        out = []
        set_cookies = headers.get_all("set-cookie") or []
        location = headers.get("location")
        for k, v in headers.items():
            lk = k.lower()
            if lk in ("set-cookie", "location", "content-length", "content-type"):
                continue
            if lk in RESP_ALLOW:
                out.append((k, v))
        if location is not None:
            out.append(("Location", _rewrite_location(location, target, own_origin, gate)))
        for v in set_cookies:
            out.append(("Set-Cookie", _process_set_cookie(v, secure)))
        if self._set_session_after_basic:
            out.append(("Set-Cookie", auth.SESSION_COOKIE + "=" + auth.encode_session(cfg.get("auth_user"), cfg.get("auth_pass")) + "; Path=/; Max-Age=2592000; HttpOnly" + ("; Secure" if secure else "")))
        if site.get("clean_path") and status == 200 and base_ctype == "text/html":
            sc = scheme + "://" + host
            out.append(("Set-Cookie", auth.SITE_COOKIE + "=" + auth.encode_token(sc) + "; Path=/; Max-Age=2592000"))
        if self.command == "HEAD" or status in (204, 304):
            simple = list(out)
            cl = headers.get("content-length")
            if cl:
                simple.append(("Content-Length", cl))
            if ctype:
                simple.append(("Content-Type", ctype))
            self._send(status, simple, b"", head_only=self.command == "HEAD")
            return

        if rewriteable and base_ctype == "text/html":
            self._respond_html(resp, status, ctype, out, target, site, cfg, own_origin, gate)
            return
        if rewriteable and base_ctype == "text/css":
            self._respond_css(resp, status, ctype, out, target, site, cfg, own_origin, gate)
            return
        self._respond_passthrough(resp, status, ctype, out)

    def _respond_html(self, resp, status, ctype, out, target, site, cfg, own_origin, gate):
        encoding = (resp.headers.get("content-encoding") or "").strip().lower()
        buf = bytearray()
        while len(buf) <= MAX_HTML:
            chunk = resp.read(CHUNK)
            if not chunk:
                break
            buf.extend(chunk)
        data = bytes(buf)
        if len(buf) > MAX_HTML:
            # 超大 HTML：放弃改写按原样透传（含压缩字节与原头）
            passthrough = [(k, v) for k, v in out if k.lower() != "content-length"]
            cl = resp.headers.get("content-length")
            if cl:
                passthrough.append(("Content-Length", cl))
            self._send(status, passthrough, data, extra_stream=resp)
            return
        if encoding in ("gzip", "x-gzip"):
            try:
                data = gzip.decompress(data)
            except OSError:
                # 解压失败：原样透传压缩字节（保留 content-encoding）
                passthrough = [(k, v) for k, v in out if k.lower() != "content-length"]
                cl = resp.headers.get("content-length")
                if cl:
                    passthrough.append(("Content-Length", cl))
                self._send(status, passthrough, data)
                return
        elif encoding == "deflate":
            try:
                data = zlib.decompress(data, zlib.MAX_WBITS | 32)
            except zlib.error:
                pass
        ctx = _rewrite_ctx(target, site, cfg, gate, own_origin)
        try:
            text = data.decode(_charset(ctype), errors="replace")
            rewritten = rewrite.rewrite_html(text, ctx)
            body = rewritten.encode("utf-8")
            ctype_out = _ensure_utf8(ctype)
        except Exception:
            body, ctype_out = data, (ctype or "text/html")
        final = [(k, v) for k, v in out if k.lower() not in ("content-length", "content-encoding")]
        final.append(("Content-Type", ctype_out))
        final.append(("Content-Length", str(len(body))))
        final.append(("Cache-Control", "no-store"))
        self._send(status, final, body)

    def _respond_css(self, resp, status, ctype, out, target, site, cfg, own_origin, gate):
        encoding = (resp.headers.get("content-encoding") or "").strip().lower()
        buf = bytearray()
        while len(buf) <= MAX_CSS:
            chunk = resp.read(CHUNK)
            if not chunk:
                break
            buf.extend(chunk)
        data = bytes(buf)
        if len(buf) > MAX_CSS:
            passthrough = [(k, v) for k, v in out if k.lower() != "content-length"]
            cl = resp.headers.get("content-length")
            if cl:
                passthrough.append(("Content-Length", cl))
            self._send(status, passthrough, data, extra_stream=resp)
            return
        if encoding in ("gzip", "x-gzip"):
            try:
                data = gzip.decompress(data)
            except OSError:
                pass
        ctx = _rewrite_ctx(target, site, cfg, gate, own_origin)
        body = data
        try:
            body = rewrite.rewrite_css(data.decode("utf-8", errors="replace"), ctx).encode("utf-8")
        except Exception:
            pass
        final = [(k, v) for k, v in out if k.lower() not in ("content-length", "content-encoding")]
        final.append(("Content-Type", ctype or "text/css"))
        final.append(("Content-Length", str(len(body))))
        self._send(status, final, body)

    def _respond_passthrough(self, resp, status, ctype, out):
        final = [(k, v) for k, v in out]
        if ctype and not any(k.lower() == "content-type" for k, _ in final):
            final.append(("Content-Type", ctype))
        cl = resp.headers.get("content-length")
        if cl is not None:
            final.append(("Content-Length", cl))
            self._send(status, final, None)
            try:
                remaining = int(cl)
            except ValueError:
                remaining = 0
            while remaining > 0:
                chunk = resp.read(min(CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                self.wfile.write(chunk)
            self.wfile.flush()
        else:
            final.append(("Transfer-Encoding", "chunked"))
            self._send(status, final, None)
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                self._write_chunk(chunk)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

    # ---- WebSocket 隧道 ----
    def _ws_tunnel(self, target, own_host):
        scheme, host, port, path_q = target
        sock = _open_ws_socket(scheme, host, port, 30)
        try:
            lines = ["GET " + path_q + " HTTP/1.1", "Host: " + host, "Upgrade: websocket", "Connection: Upgrade"]
            for h in WS_HEADERS:
                v = self.headers.get(h)
                if v:
                    lines.append(_header_name(h) + ": " + v)
            if self.headers.get("authorization"):
                lines.append("Authorization: " + self.headers.get("authorization"))
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8"))
            status_line, resp_headers = _read_ws_response(sock)
            if not status_line or " 101 " not in status_line:
                self._error_page(502, "上游 WebSocket 握手失败", (status_line or "").strip())
                return
            self.send_response_only(101, "Switching Protocols")
            for name in ("Upgrade", "Connection", "Sec-WebSocket-Accept", "Sec-WebSocket-Protocol", "Sec-WebSocket-Extensions"):
                v = resp_headers.get(name)
                if v:
                    self.send_header(name, v)
            self.end_headers()
            self.wfile.flush()
            sock.settimeout(None)
            stop = threading.Event()

            def pump_up():
                try:
                    while True:
                        data = self.rfile.read1(CHUNK)
                        if not data:
                            break
                        sock.sendall(data)
                except OSError:
                    pass
                finally:
                    stop.set()
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

            t = threading.Thread(target=pump_up, daemon=True)
            t.start()
            try:
                while not stop.is_set():
                    data = sock.recv(CHUNK)
                    if not data:
                        break
                    self.connection.sendall(data)
            except OSError:
                pass
            finally:
                stop.set()
                self.close_connection = True
                try:
                    sock.close()
                except OSError:
                    pass
        except (OSError, ssl.SSLError) as e:
            self._error_page(502, "上游 WebSocket 连接失败", str(e))
            try:
                sock.close()
            except Exception:
                pass

    # ---- 页面与响应助手 ----
    def _usage_page(self, cfg, own_origin, gate):
        sites = cfg.get("sites") or []
        rows = "".join(
            "<li><code>" + escape((own_origin + gate + "https://" + s.get("host", "")) + "/") + "</code></li>"
            for s in sites
        )
        body = _page(
            200,
            "域名代理",
            "<p>输入目标地址（需在允许列表内），回车经代理访问：</p>"
            '<form method="GET" action=""><input name="u" placeholder="https://github.com" style="min-width:280px" required> '
            '<button type="submit">打开</button></form>'
            "<h3>已配置站点</h3><ul>" + (rows or "<li>暂无，请在面板「站点策略」中添加</li>") + "</ul>"
            "<p class='mut'>首次进入后会话 Cookie 会记住站点（干净路径模式）；Docker 用法见面板使用说明。</p>",
        )
        self._send(200, [("content-type", "text/html; charset=utf-8"), ("cache-control", "no-store"), ("content-length", str(len(body)))], body)

    def _error_page(self, status, title, detail):
        body = _page(status, title, "<pre>" + escape(str(detail)) + "</pre>")
        self._send(status, [("content-type", "text/html; charset=utf-8"), ("content-length", str(len(body)))], body)

    def _redirect(self, code, loc):
        body = b""
        self.send_response(code)
        self.send_header("Location", loc)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send(self, status, headers, body, head_only=False, extra_stream=None):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if head_only:
            return
        if body:
            self.wfile.write(body)
        if extra_stream is not None:
            while True:
                chunk = extra_stream.read(CHUNK)
                if not chunk:
                    break
                self.wfile.write(chunk)
        self.wfile.flush()

    def _write_chunk(self, data):
        self.wfile.write(("%x\r\n" % len(data)).encode("ascii") + data + b"\r\n")


# ---- 模块级助手 ----

def _open_ws_socket(scheme, host, port, timeout):
    """WS 上游连接工厂（测试桩替换点）。"""
    sock = socket.create_connection((host, port), timeout=timeout)
    if scheme == "https":
        sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
    return sock


def _gate(cfg):
    secret = (cfg.get("secret_path") or "").strip().strip("/")
    if secret:
        return "/" + secret + "/"
    prefix = (cfg.get("prefix") or "").strip().strip("/")
    return ("/" + prefix + "/") if prefix else "/"


def _map_self_url(value, own_host, gate, target_origin):
    """把指向本代理域的 Referer 映射回目标空间。"""
    try:
        p = urllib.parse.urlsplit(value)
    except ValueError:
        return None
    if (p.hostname or "").lower().rstrip(".") != own_host:
        return None
    path = p.path or "/"
    if path.startswith(gate):
        path = path[len(gate) - 1:]
        if re.match(r"^/https?://", path):
            try:
                tp = urllib.parse.urlsplit(proxy.normalize_target(path[1:]))
                return tp.scheme + "://" + (tp.hostname or "") + ((tp.path or "/") + (("?" + tp.query) if tp.query else ""))
            except ValueError:
                return None
    return target_origin + path + (("?" + p.query) if p.query else "")


def _rewrite_location(loc, target, own_origin, gate):
    """Location 重写为代理前缀 URL（浏览器/docker 客户端自行跟随，凭据语义天然正确）。"""
    scheme, host, port, path_q = target
    base = scheme + "://" + host
    try:
        absolute = urllib.parse.urljoin(base, loc)
        p = urllib.parse.urlsplit(absolute)
    except ValueError:
        return loc
    if p.scheme not in ("http", "https") or not p.hostname:
        return loc
    return own_origin + gate + absolute


def _process_set_cookie(value, secure):
    parts = [p.strip() for p in value.split(";") if p.strip()]
    if not parts:
        return value
    out = [parts[0]]
    has_samesite = False
    for p in parts[1:]:
        k = p.split("=", 1)[0].strip().lower()
        if k in ("domain", "path", "secure", "samesite"):
            has_samesite = has_samesite or k == "samesite"
            continue
        out.append(p)
    out.append("Path=/")
    if not has_samesite:
        out.append("SameSite=Lax")
    if secure:
        out.append("Secure")
    return "; ".join(out)


def _decode_site_cookie(value):
    """还原 proxy_host Cookie → (scheme, host)；失败 None。"""
    text = auth.decode_token(value)
    if not text:
        return None
    m = re.match(r"^(https?)://([a-z0-9.\-]+)$", text.strip())
    if not m:
        return None
    return m.group(1), m.group(2)


def _rewrite_ctx(target, site, cfg, gate, own_origin):
    """rewrite.map_url / build_inject 所需上下文。"""
    scheme, host, port, path_q = target
    return {
        "base_origin": scheme + "://" + host,
        "target_host": host,
        "own_origin": own_origin,
        "prefix": gate,
        "clean": bool(site.get("clean_path")),
        "js_rewrite": bool(site.get("js_rewrite")),
        "allowed": service.allowlist(cfg),
    }


def _charset(ctype):
    m = re.search(r"charset=([\w\-]+)", ctype or "", re.IGNORECASE)
    return m.group(1) if m else "utf-8"


def _ensure_utf8(ctype):
    if "charset=" in (ctype or ""):
        return re.sub(r"charset=[\w\-]+", "charset=utf-8", ctype, flags=re.IGNORECASE)
    return (ctype or "text/html") + "; charset=utf-8"


def _page(status, title, html):
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>" + escape(title) + "</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:640px;margin:48px auto;padding:0 16px;color:#1f2328}"
        "h1{font-size:20px}pre{background:#f6f8fa;padding:12px;border-radius:6px;overflow:auto;white-space:pre-wrap}"
        "code{background:#f6f8fa;padding:1px 4px;border-radius:4px}"
        ".mut{color:#59636e}input,button{padding:6px 10px;font-size:14px}ul{padding-left:20px}</style></head>"
        "<body><h1>" + escape(title) + "</h1>" + html + "</body></html>"
    ).encode("utf-8")


def _header_name(lower):
    return "-".join(p.capitalize() for p in lower.split("-"))


def _read_ws_response(sock):
    """从原始 socket 读取 101 响应（无缓冲读取，避免吞掉首帧）。"""
    f = sock.makefile("rb", buffering=0)
    try:
        status_line = f.readline(65536)
        headers = {}
        while True:
            line = f.readline(65536)
            if not line or line in (b"\r\n", b"\n"):
                break
            if b":" in line:
                k, v = line.split(b":", 1)
                try:
                    headers[k.decode("latin-1").strip()] = v.decode("latin-1").strip()
                except UnicodeDecodeError:
                    pass
        return status_line.decode("latin-1", errors="replace"), headers
    finally:
        try:
            f.close()
        except Exception:
            pass


def main():
    cfg = service.read_config()
    server = ThreadingHTTPServer(("127.0.0.1", int(cfg.get("port", 18765))), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
