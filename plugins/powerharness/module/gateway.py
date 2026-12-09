"""powerharness 网关：把面板前缀下的请求转发给本机 DSH 实例。

三个关键机制（都是实测结论，不是推断）：

1. **``<base>`` 改写**：DSH 的 index 用 ``<base href="./">``、资源全为相对路径，
   只需把它改成 ``<base href="/api/powerharness/frame/">``，浏览器就把所有相对
   路径解析到前缀下。**根绝对路径不受 ``<base>`` 影响**（HTML 规范如此），所以
   这条路线只对「上游本身就写相对路径」的应用有效 —— DSH 恰好是。ZCode / KimiCode
   通篇根绝对路径，用不了这招，只能运行时重写。

2. **cookie 注入**：DSH 的会话 cookie 名是 ``dsh-auth-<sha256(authority)>``，
   authority 来自 Host 头。浏览器直连时 cookie 绑在面板域名上，但上游实例
   看到的 Host 也是面板域名（我们原样透传），所以理论上对得上 —— 然而浏览器
   手里根本没有这个 cookie（它没走 token 交换）。因此由网关自己持有一份：
   拿 launch token 换 cookie，缓存，并在每个请求里剥掉浏览器的同名 cookie
   后再注入。

3. **``accept-encoding: identity``**：必须强制。否则上游回压缩内容，网关做
   ``<base>`` 改写时读到的是 gzip 字节，解出来是乱码（实测踩过 Z_DATA_ERROR）。

WS 侧另有两条硬规则：必须注入 cookie（否则 401），且 Origin 必须与 Host 同源
（否则 403）—— 所以 Origin 一律如实透传，不改写。
"""

import json
import socket
import threading
import time
from urllib.parse import urlsplit

_HOP_BY_HOP = frozenset((
    "connection", "keep-alive", "proxy-connection", "transfer-encoding",
    "te", "trailers", "upgrade", "content-length",
))

# 上游给浏览器设的 cookie 属性：Gateway 与面板不同源，Secure/SameSite 组合
# 会让浏览器在 iframe 里不发它，统一去掉后由面板自身的同源策略兜底。
_COOKIE_DROP_ATTRS = ("domain", "samesite", "secure", "partitioned")

_cookie_cache = {}
_cookie_lock = threading.Lock()


def strip_prefix(path, prefix):
    """命中前缀返回剥后的路径，否则 None。"""
    if path == prefix:
        return "/"
    if path.startswith(prefix + "/"):
        return path[len(prefix):]
    if path.startswith(prefix + "?"):
        return "/" + path[len(prefix):]
    return None


def _cookie_name(authority):
    """本地实现 DSH 的 cookie 命名，避免依赖上游内部模块。

    DSH 用 ``dsh-auth-<base64url(sha256(authority))>``；authority 在明文 HTTP
    下是 Host 头（不含协议），HTTPS 下是 origin。
    """
    import base64
    import hashlib
    digest = hashlib.sha256(authority.encode("utf-8")).digest()
    return "dsh-auth-" + base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def exchange_cookie(launch_token, port, host_header):
    """用 launch token 换一份会话 cookie。

    请求必须带 ``Host``：DSH 用 Host 算 authority，换出来的 cookie 只对同一个
    authority 有效。``launch_token`` 为空说明实例没起来，返回 None。
    """
    if not launch_token:
        return None

    key = (port, host_header)
    with _cookie_lock:
        hit = _cookie_cache.get(key)
        if hit and hit["expires"] > time.time():
            return hit["value"]

    path = "/?token=" + launch_token
    request = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host_header}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("latin-1")

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(request)
            raw = b""
            while b"\r\n\r\n" not in raw:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                raw += chunk
    except OSError:
        return None

    head = raw.split(b"\r\n\r\n", 1)[0].decode("latin-1", "replace")
    cookies = []
    for line in head.split("\r\n"):
        if line.lower().startswith("set-cookie:"):
            value = line.split(":", 1)[1].strip()
            if value.startswith("dsh-auth"):
                cookies.append(value.split(";", 1)[0])

    if not cookies:
        return None

    value = cookies[0]
    # DSH 的 cookie Max-Age 默认 30 天；这里缓存 1 小时就重换，避免上游
    # 重启后 token 变了我们还拿着旧 cookie。
    with _cookie_lock:
        _cookie_cache[key] = {"value": value, "expires": time.time() + 3600}
    return value


def forget_cookie(port=None):
    """实例重启后调用，丢掉旧 cookie。"""
    with _cookie_lock:
        if port is None:
            _cookie_cache.clear()
        else:
            for key in [k for k in _cookie_cache if k[0] == port]:
                _cookie_cache.pop(key, None)


def forward_headers(raw_headers, cookie_value):
    """构造发往上游的请求头。

    - 剥掉 hop-by-hop 头与浏览器带来的 dsh-auth-*（避免叠加成
      ``dsh-auth=X; dsh-auth=Y``，服务端通常取第一个，就会一直用旧值）
    - 强制 identity 编码，保证 HTML 能在网关侧安全改写
    - Host 原样保留：DSH 的 authority 由它派生，改了 cookie 就对不上
    """
    out = []
    browser_cookies = []
    for key, value in raw_headers:
        # ASGI 的 headers 是 (bytes, bytes) 对。不先归一化就直接和 str 比较，
        # 所有分支都会静默失效 —— 表现为 hop-by-hop 头与浏览器的旧 dsh-auth-*
        # 全被原样转发，cookie 还会重复出现。
        k = key.decode("latin-1") if isinstance(key, (bytes, bytearray)) else str(key)
        v = value.decode("latin-1") if isinstance(value, (bytes, bytearray)) else str(value)
        lk = k.strip().lower()
        if lk in _HOP_BY_HOP:
            continue
        if lk == "accept-encoding":
            out.append((b"accept-encoding", b"identity"))
            continue
        if lk == "cookie":
            browser_cookies.append(v)
            continue
        out.append((k.encode("latin-1"), v.encode("latin-1")))

    kept = []
    for blob in browser_cookies:
        for part in blob.split(";"):
            part = part.strip()
            # 浏览器手里的 dsh-auth-* 是上一次换来的、可能已过期的那份；
            # 留着会和网关注入的拼成 "X; Y"，服务端取第一个 → 一直用旧值。
            if not part or part.lower().startswith("dsh-auth"):
                continue
            kept.append(part)
    if cookie_value:
        kept.append(cookie_value)
    if kept:
        out.append((b"cookie", "; ".join(kept).encode("latin-1")))

    return out


def sanitize_set_cookie(value):
    """转发上游 Set-Cookie 时去掉会阻断 iframe 的属性。"""
    parts = [p.strip() for p in value.split(";")]
    kept = [parts[0]]
    for attr in parts[1:]:
        name = attr.split("=", 1)[0].strip().lower()
        if name in _COOKIE_DROP_ATTRS:
            continue
        kept.append(attr)
    return "; ".join(kept)


def rewrite_html(body, prefix):
    """把 ``<base>`` 指到面板前缀下。

    DSH 用的可能是 ``./`` 或 ``/``，两种都要覆盖；顺带把显式的根绝对
    ``src/href`` 也改到前缀下 —— DSH 目前只有一处 ``/api/file``，但上游
    升级可能变多，这里兜一层。
    """
    import re
    text = body.decode("utf-8", "replace")
    text = re.sub(r'<base\s+href="(?:\./|/)"\s*/?\s*>',
                  f'<base href="{prefix}/">', text, count=1)
    if "<base" not in text.lower():
        # 没有 base 标签时补一个，保证相对路径仍然落在前缀下
        text = re.sub(r"(<head[^>]*>)", r"\1" + f'<base href="{prefix}/">',
                      text, count=1, flags=re.I)

    def _fix(match):
        attr, quote, url = match.group(1), match.group(2), match.group(3)
        if url.startswith(("//", prefix)):
            return match.group(0)
        return f"{attr}={quote}{prefix}{url}{quote}"

    text = re.sub(
        r'\b(src|href|action|poster)=(["\'])(/(?!/)[^"\']*)\2',
        _fix, text, flags=re.I)
    return text.encode("utf-8")


def is_web_socket_path(path):
    """上游唯一需要 upgrade 的路径。"""
    return urlsplit(path).path.rstrip("/") == "/api/remote.mux"
