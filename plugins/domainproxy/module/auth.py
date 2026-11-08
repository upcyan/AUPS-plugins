"""访问鉴权：Basic Auth + 会话 Cookie，参照 cf_proxy HANDOFF §6 设计。

- Basic 凭据按 RFC 7617 以 UTF-8 解码比较（atob 直出 Latin1 会让非 ASCII 密码永不匹配）
- 会话 Cookie 值只用 base64url 字符集（+/= 是 Cookie 值边缘字符）
- 比较一律走 hmac.compare_digest
- 子资源 fallback：Sec-Fetch-Site: same-origin，或 Referer 同源且 Sec-Fetch-Site 为 none/空
"""
import base64
import binascii
import hmac
import urllib.parse

SESSION_COOKIE = "proxy_auth"
SITE_COOKIE = "proxy_host"


def encode_session(user, password):
    raw = (str(user) + ":" + str(password)).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def encode_token(text):
    return base64.urlsafe_b64encode(str(text).encode("utf-8")).rstrip(b"=").decode("ascii")


def decode_token(value):
    if not value:
        return None
    pad = "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value + pad).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def decode_session(value):
    """还原 base64url 会话值为 user:pass，失败返回 None。"""
    if not value:
        return None
    pad = "=" * (-len(value) % 4)
    try:
        raw = base64.urlsafe_b64decode(value + pad)
        text = raw.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    if ":" not in text:
        return None
    return tuple(text.split(":", 1))


def check_pair(user, password, expect_user, expect_pass):
    # compare_digest 不接受非 ASCII 字符串，统一按 UTF-8 字节比较（RFC 7617 语义）
    if not expect_user or not expect_pass:
        return False
    return (hmac.compare_digest(str(user).encode("utf-8"), str(expect_user).encode("utf-8"))
            and hmac.compare_digest(str(password).encode("utf-8"), str(expect_pass).encode("utf-8")))


def check_basic(header_value, expect_user, expect_pass):
    """解析 Authorization: Basic 头并按 RFC 7617 UTF-8 比较。"""
    if not header_value or not header_value.lower().startswith("basic "):
        return False
    try:
        raw = base64.b64decode(header_value.split(None, 1)[1].strip())
        text = raw.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    if ":" not in text:
        return False
    user, password = text.split(":", 1)
    return check_pair(user, password, expect_user, expect_pass)


def parse_cookies(header_value):
    out = {}
    for part in (header_value or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _referer_host(referer):
    try:
        return urllib.parse.urlsplit(referer).hostname
    except ValueError:
        return None


def subresource_allowed(headers, own_host):
    """无凭据时的放行特征：已代理页面的同源子资源（cf_proxy HANDOFF §5.4-4）。

    - Sec-Fetch-Site: same-origin
    - 或 Referer 为本代理域 且 Sec-Fetch-Site 为 none/空
    """
    site = (headers.get("sec-fetch-site") or "").strip().lower()
    if site == "same-origin":
        return True
    referer = headers.get("referer") or ""
    if referer and _referer_host(referer) == own_host and site in ("", "none"):
        return True
    return False


def authorized(headers, cfg):
    """统一鉴权入口。返回 True/False。cfg 需含 auth_user/auth_pass。"""
    user, password = str(cfg.get("auth_user") or ""), str(cfg.get("auth_pass") or "")
    if not user or not password:
        return False
    cookies = parse_cookies(headers.get("cookie"))
    session = decode_session(cookies.get(SESSION_COOKIE, ""))
    if session and check_pair(session[0], session[1], user, password):
        return True
    return check_basic(headers.get("authorization"), user, password)
