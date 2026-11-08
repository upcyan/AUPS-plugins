"""domainproxy 服务器端到端冒烟测试：真实 ThreadingHTTPServer + 本地 mock 上游。

对照 cf_proxy HANDOFF §9 断言清单适配版；不依赖 systemd/DNS/外网（桩掉解析与上游连接工厂）。
"""
import base64
import gzip
import http.client
import importlib.util
import ipaddress
import json
import pathlib
import re
import socket
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
BASIC = "Basic " + base64.b64encode(b"admin:pw123").decode("ascii")
PNG = bytes.fromhex("89504e470d0a1a0a0000000d") + bytes(range(32, 96))
CSS = "body{background:url(https://github.com/bg.png)} a{color:red}"
HTML = (
    "<!doctype html><html><head>"
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'">'
    "<title>GH</title></head><body>"
    '<a id="same" href="https://github.com/org/repo">repo</a>'
    '<a id="rel" href="/trending">trending</a>'
    '<a id="cross" href="https://raw.githubusercontent.com/o/r/main/f">raw</a>'
    '<a id="ext" href="https://external.example/x">ext</a>'
    '<div class="markdown-body"><a id="guard" href="https://github.com/readme">r</a></div>'
    '<img srcset="https://github.com/a.png 1x, https://raw.githubusercontent.com/b.png 2x">'
    '<script src="https://github.com/app.js" integrity="sha384-abc"></script>'
    "</body></html>"
)


class MockUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, status, ctype, body, extra=None):
        self.send_response(status)
        if ctype:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _route(self):
        p = self.path.split("?")[0]
        if p == "/html":
            self._send(200, "text/html; charset=utf-8", HTML.encode(), [
                ("Set-Cookie", "sess=abc; Domain=.github.com; Path=/elsewhere; HttpOnly"),
                ("X-Power", "should-not-leak"),
            ])
        elif p == "/gzip-html":
            self._send(200, "text/html; charset=utf-8", gzip.compress(HTML.encode()), [("Content-Encoding", "gzip")])
        elif p == "/png":
            self._send(200, "image/png", PNG)
        elif p == "/css":
            self._send(200, "text/css", CSS.encode())
        elif p == "/302":
            self.send_response(302)
            self.send_header("Location", "https://github.com/redirected")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif p == "/echo":
            payload = json.dumps({
                "method": self.command,
                "cookie": self.headers.get("cookie") or "",
                "xcustom": self.headers.get("x-custom") or "",
                "authorization": self.headers.get("authorization") or "",
                "secfetch": self.headers.get("sec-fetch-site") or "",
                "body": self.rfile.read(int(self.headers.get("content-length") or 0)).decode("utf-8", "replace"),
            }).encode()
            self._send(200, "application/json", payload)
        elif p == "/range":
            self.send_response(206)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Range", "bytes 0-9/%d" % len(PNG))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", "10")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(PNG[:10])
        else:
            self._send(404, "text/plain", b"not found")

    do_GET = _route
    do_HEAD = _route
    do_POST = _route


def ws_echo_server(holder, stop):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    holder.clear()
    holder.append(srv.getsockname()[1])

    def handle(c):
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                d = c.recv(4096)
                if not d:
                    return
                buf += d
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: mock-accept\r\n\r\n")
            while True:
                d = c.recv(4096)
                if not d:
                    break
                c.sendall(d)
        except OSError:
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass

    srv.settimeout(0.2)
    while not stop.is_set():
        try:
            c, _ = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(target=handle, args=(c,), daemon=True).start()
    srv.close()


def _build_modules(tmp):
    mods = {}
    for name in ("review", "review.modules", "review.modules.domainproxy", "review.core"):
        mods[name] = types.ModuleType(name)
        mods[name].__path__ = []
    for name in ("config", "errors"):
        mods["review." + name] = types.ModuleType("review." + name)
    mods["review.config"].plugin_dir = lambda a, b: str(pathlib.Path(tmp) / b)
    mods["review.errors"].AppError = type("AppError", (RuntimeError,), {})
    mods["review.core"].rproxy = types.SimpleNamespace(
        backend_list=lambda: {"backends": [{"name": "caddy", "capabilities": ["sites"]}]}
    )
    return mods


def _load(mods, name):
    mod_name = "review.modules.domainproxy." + name
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / "plugins/domainproxy/module" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    setattr(mods["review.modules.domainproxy"], name, module)
    spec.loader.exec_module(module)
    return module


def base_cfg(**over):
    cfg = {
        "domain": "", "prefix": "p", "port": 18765, "backend": "caddy",
        "auth_user": "admin", "auth_pass": "pw123", "secret_path": "", "allow_public": False,
        "sites": [
            {"host": "github.com", "profile": "github", "clean_path": True, "js_rewrite": False,
             "extra_hosts": ["raw.githubusercontent.com", "api.github.com"], "aliases": ["www.github.com"]},
            {"host": "example.test", "profile": "generic", "clean_path": False, "js_rewrite": False,
             "extra_hosts": [], "aliases": []},
        ],
    }
    cfg.update(over)
    return cfg


def hget(headers, name):
    """大小写不敏感取第一个匹配头。"""
    for k, v in headers:
        if k.lower() == name.lower():
            return v
    return None


def hall(headers, name):
    """大小写不敏感取全部匹配头值。"""
    return [v for k, v in headers if k.lower() == name.lower()]


class ProxyE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mods = _build_modules(self.tmp.name)
        self.patcher = unittest.mock.patch.dict(sys.modules, self.mods)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.service = _load(self.mods, "service")
        self.proxy = _load(self.mods, "proxy")
        self.auth_mod = _load(self.mods, "auth")
        _load(self.mods, "rewrite")
        self.server_mod = _load(self.mods, "server")

        self.mock_port = [None]
        stop = threading.Event()
        threading.Thread(target=ws_echo_server, args=(self.mock_port, stop), daemon=True).start()
        for _ in range(50):
            if self.mock_port[0]:
                break
            stop_wait = 0.02
            import time
            time.sleep(stop_wait)
        self.ws_stop = stop
        self.addCleanup(stop.set)

        self.mock = ThreadingHTTPServer(("127.0.0.1", 0), MockUpstream)
        self.mock.daemon_threads = True
        threading.Thread(target=self.mock.serve_forever, daemon=True).start()
        self.addCleanup(self.mock.shutdown)
        self.addCleanup(self.mock.server_close)

        self.http_port = [None]

    def start_proxy(self, cfg_over=None):
        self.service._save(base_cfg(**(cfg_over or {})))
        mp, self.proxy, self.server_mod = self.mock_port, self.proxy, self.server_mod

        def fake_resolve(host, port):
            return [ipaddress.ip_address("140.82.112.3")]

        def fake_open(scheme, host, port, timeout):
            return http.client.HTTPConnection("127.0.0.1", self.mock.server_port, timeout=timeout)

        def fake_ws(scheme, host, port, timeout):
            return socket.create_connection(("127.0.0.1", self.mock_port[0]), timeout=timeout)

        p1 = unittest.mock.patch.object(self.proxy, "_resolve_addrs", fake_resolve)
        p2 = unittest.mock.patch.object(self.proxy, "_open_connection", fake_open)
        p3 = unittest.mock.patch.object(self.server_mod, "_open_ws_socket", fake_ws)
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.server_mod.Handler)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        self.port = srv.server_address[1]

    def req(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=dict(headers or {}))
        r = conn.getresponse()
        data = r.read()
        # headers 保持列表（Set-Cookie 可重复），用 hget/hall 取
        return (r.status, r.getheaders(), data, conn)

    # ---- 鉴权 ----
    def test_auth_401_and_basic_and_session(self):
        self.start_proxy()
        st, hd, body, _ = self.req("GET", "/p/https://github.com/html")
        self.assertEqual(st, 401)
        self.assertIn("Basic", hget(hd, "WWW-Authenticate") or "")
        self.assertIn("需要登录", body.decode())

        st, hd, body, _ = self.req("GET", "/p/https://github.com/html", {"Authorization": BASIC})
        self.assertEqual(st, 200, body.decode("utf-8", "replace"))
        sc = hall(hd, "Set-Cookie")
        sess = [v for v in sc if v.startswith("proxy_auth=")]
        self.assertTrue(sess, sc)
        self.assertIn("HttpOnly", sess[0])
        self.assertNotIn("Secure", sess[0])  # http 入口不加 Secure

        cookie = sess[0].split(";")[0]
        st, _, _, _ = self.req("GET", "/p/https://github.com/html", {"Cookie": cookie})
        self.assertEqual(st, 200)

        # 同源子资源 fallback：无凭据但 Sec-Fetch-Site same-origin
        st, _, _, _ = self.req("GET", "/p/https://github.com/png", {"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(st, 200)

    def test_options_preflight_no_auth(self):
        self.start_proxy()
        st, _, _, _ = self.req("OPTIONS", "/p/https://github.com/html")
        self.assertEqual(st, 204)

    # ---- HTML 改写 ----
    def test_html_rewrite_and_headers(self):
        self.start_proxy()
        st, hd, body, _ = self.req("GET", "/p/https://github.com/html", {"Authorization": BASIC})
        html = body.decode()
        self.assertEqual(st, 200)
        self.assertIn("<script>", html)                       # 注入脚本
        self.assertNotIn("Content-Security-Policy", html)     # CSP meta 删除
        self.assertIsNone(hget(hd, "X-Power"))                # 响应头白名单
        # 干净路径：同站绝对链接 → 相对；主页链接 → 前缀；跨站允许域 → 前缀；外链不动
        self.assertIn('id="same" href="/org/repo"', html)
        self.assertIn('id="rel" href="/trending"', html)
        self.assertIn('id="cross" href="http://127.0.0.1:%d/p/https://raw.githubusercontent.com/o/r/main/f"' % self.port, html)
        self.assertIn('id="ext" href="https://external.example/x"', html)
        # 水合保护区零改写
        self.assertIn('id="guard" href="https://github.com/readme"', html)
        # srcset 改写：同站走干净路径相对形式，跨站走前缀形式
        self.assertIn("/a.png 1x", html)
        self.assertIn("http://127.0.0.1:%d/p/https://raw.githubusercontent.com/b.png 2x" % self.port, html)
        # 上游 Set-Cookie 去 Domain、Path 统一 /；proxy_host Cookie 下发
        sc = " | ".join(hall(hd, "Set-Cookie"))
        self.assertIn("sess=abc", sc)
        self.assertNotIn("Domain=", sc)
        self.assertIn("Path=/", sc)
        self.assertIn("proxy_host=", sc)
        # SRI 保留（JS 透传）
        self.assertIn("integrity", html)

    def test_gzip_html_decoded_rewritten_no_encoding(self):
        self.start_proxy()
        st, hd, body, _ = self.req("GET", "/p/https://github.com/gzip-html", {"Authorization": BASIC})
        self.assertEqual(st, 200)
        self.assertIsNone(hget(hd, "Content-Encoding"))
        html = body.decode()
        self.assertIn("<script>", html)
        self.assertIn('id="same" href="/org/repo"', html)

    def test_css_rewritten(self):
        self.start_proxy()
        st, hd, body, _ = self.req("GET", "/p/https://github.com/css", {"Authorization": BASIC})
        css = body.decode()
        # github.com 是 clean_path 站点：同站 url() 改为相对路径（回源靠 proxy_host Cookie）
        self.assertIn("url(/bg.png)", css)
        self.assertIn("a{color:red}", css)

    # ---- 二进制 / Range / Location ----
    def test_binary_passthrough_byte_identical(self):
        self.start_proxy()
        st, hd, body, _ = self.req("GET", "/p/https://github.com/png", {"Authorization": BASIC})
        self.assertEqual(st, 200)
        self.assertEqual(body, PNG)
        self.assertEqual(hget(hd, "Content-Type"), "image/png")
        self.assertEqual(hget(hd, "Content-Length"), str(len(PNG)))

    def test_range_partial(self):
        self.start_proxy()
        st, hd, body, _ = self.req("GET", "/p/https://github.com/range", {"Authorization": BASIC, "Range": "bytes=0-9"})
        self.assertEqual(st, 206)
        self.assertEqual(hget(hd, "Content-Range"), "bytes 0-9/%d" % len(PNG))
        self.assertEqual(body, PNG[:10])

    def test_location_rewritten(self):
        self.start_proxy()
        st, hd, _, _ = self.req("GET", "/p/https://github.com/302", {"Authorization": BASIC})
        self.assertEqual(st, 302)
        self.assertEqual(hget(hd, "Location"), "http://127.0.0.1:%d/p/https://github.com/redirected" % self.port)

    # ---- 路由 ----
    def test_usage_page_and_prefix_root(self):
        self.start_proxy()
        # 无凭据一律 401 挑战（usage 页也要登录后才能看）
        st, _, _, _ = self.req("GET", "/")
        self.assertEqual(st, 401)
        st, _, body, _ = self.req("GET", "/", {"Authorization": BASIC})
        self.assertEqual(st, 200)
        self.assertIn("域名代理", body.decode())
        self.assertIn("https://github.com", body.decode())
        st, _, body, _ = self.req("GET", "/p/", {"Authorization": BASIC})
        self.assertEqual(st, 200)
        self.assertIn("域名代理", body.decode())

    def test_clean_path_cookie_routing(self):
        self.start_proxy()
        cookie = "proxy_host=" + self.auth_mod.encode_token("https://github.com")
        st, _, body, _ = self.req("GET", "/html", {"Authorization": BASIC, "Cookie": cookie})
        self.assertEqual(st, 200, body.decode("utf-8", "replace"))
        self.assertIn("<script>", body.decode())  # 命中 mock 上游 /html

    def test_folded_slashes(self):
        self.start_proxy()
        st, _, _, _ = self.req("GET", "/p/https:/github.com/html", {"Authorization": BASIC})
        self.assertEqual(st, 200)

    def test_whitelist_403_and_private_403(self):
        self.start_proxy()
        for target, msg in (("https://evil.test/x", "允许列表"), ("https://192.168.1.5/x", "非公网"), ("https://localhost/x", "允许列表")):
            st, _, body, _ = self.req("GET", "/p/" + target, {"Authorization": BASIC})
            self.assertEqual(st, 403, target)
            self.assertIn(msg, body.decode(), target)

    def test_self_proxy_unwrap_and_public_ip_rule(self):
        self.start_proxy({"allow_public": True})
        # 目标=本域 → 302 解包
        st, hd, _, _ = self.req("GET", "/p/https://proxy.test/x", {"Authorization": BASIC, "Host": "proxy.test"})
        self.assertEqual(st, 302)
        self.assertEqual(hget(hd, "Location"), "https://proxy.test/x")
        # allow_public 放开公网，但私网黑名单恒生效
        st, _, body, _ = self.req("GET", "/p/https://10.0.0.5/x", {"Authorization": BASIC, "Host": "proxy.test"})
        self.assertEqual(st, 403)
        self.assertIn("非公网", body.decode())

    # ---- 写方法 / 头过滤 ----
    def test_post_body_and_header_filtering(self):
        self.start_proxy()
        st, _, body, _ = self.req(
            "POST", "/p/https://github.com/echo",
            {"Authorization": BASIC, "Content-Type": "application/x-www-form-urlencoded",
             "Cookie": "a=1; proxy_auth=zzz; proxy_host=yyy", "Sec-Fetch-Site": "same-origin", "X-Custom": "yes"},
            body=b"a=1&b=2",
        )
        self.assertEqual(st, 200)
        d = json.loads(body)
        self.assertEqual(d["method"], "POST")
        self.assertEqual(d["body"], "a=1&b=2")
        self.assertEqual(d["xcustom"], "yes")
        self.assertEqual(d["authorization"], BASIC)
        self.assertEqual(d["secfetch"], "")  # Sec-Fetch-* 不透传
        self.assertIn("a=1", d["cookie"])
        self.assertNotIn("proxy_auth", d["cookie"])
        self.assertNotIn("proxy_host", d["cookie"])

    def test_secret_path_gate(self):
        self.start_proxy({"secret_path": "my-secret"})
        st, _, _, _ = self.req("GET", "/p/https://github.com/html", {"Authorization": BASIC})
        self.assertEqual(st, 200)  # 旧前缀变成普通路径 → usage 页（200）
        st, _, body, _ = self.req("GET", "/my-secret/https://github.com/html", {"Authorization": BASIC})
        self.assertEqual(st, 200)
        self.assertIn("<script>", body.decode())
        st, _, _, _ = self.req("GET", "/wrong/https://github.com/html", {"Authorization": BASIC})
        self.assertEqual(st, 200)  # 非门禁路径 → usage 页
        # gate 计算：secret 覆盖 prefix
        self.assertEqual(self.server_mod._gate({"secret_path": "s", "prefix": "p"}), "/s/")
        self.assertEqual(self.server_mod._gate({"secret_path": "", "prefix": "p"}), "/p/")
        self.assertEqual(self.server_mod._gate({"secret_path": "", "prefix": ""}), "/")

    # ---- WebSocket 隧道 ----
    def test_ws_tunnel_echo(self):
        self.start_proxy()
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(s.close)
        key = "dGhlIHNhbXBsZSBub25jZQ=="
        s.sendall((
            "GET /p/https://github.com/ws HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: " + key + "\r\nSec-WebSocket-Version: 13\r\n"
            "Authorization: " + BASIC + "\r\n\r\n"
        ).encode())
        buf = b""
        s.settimeout(2)
        while True:
            try:
                d = s.recv(4096)
            except socket.timeout:
                break
            if not d:
                break
            buf += d
            if b"101" in buf.split(b"\r\n")[0]:
                break
            # 非升级响应（错误页）：读完 Content-Length 即退出
            m = re.search(rb"content-length: (\d+)", buf, re.IGNORECASE)
            if m and b"\r\n\r\n" in buf:
                hdr_end = buf.index(b"\r\n\r\n") + 4
                if len(buf) - hdr_end >= int(m.group(1)):
                    break
        self.assertIn("101", buf.split(b"\r\n")[0].decode("latin-1"),
                      "WS 握手失败: " + buf.decode("latin-1", "replace"))
        self.assertIn("Sec-WebSocket-Accept", buf.decode("latin-1"))
        frame = b"\x81\x05hello"
        s.sendall(frame)
        got = b""
        while len(got) < len(frame):
            d = s.recv(4096)
            if not d:
                break
            got += d
        self.assertEqual(got, frame)


if __name__ == "__main__":
    unittest.main()
