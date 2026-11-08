"""上游回源：SSRF 单一放行点 + http.client 流式请求（cf_proxy HANDOFF §7 设计）。

- validate_target 是唯一放行点：所有上游请求（fetch_upstream / WS 隧道）先经它校验
- 三层：协议 allowlist → 域名 allowlist（allow_public 可放开公网）→ 私网黑名单
- Python 侧等价 undici：http.client 不自动解压，响应字节原样透传是安全的
- _resolve_addrs / _open_connection 独立成函数便于测试桩替换
"""
import ipaddress
import re
import socket
import ssl
import http.client
import urllib.parse
from ...errors import AppError

FOLD_RE = re.compile(r"^(https?):/+(.+)$", re.IGNORECASE)
RESERVED_NAME_SUFFIXES = (".localhost", ".internal", ".local", ".home.arpa")


def normalize_target(raw):
    """兼容前端把 // 折叠成 / 的路径（HANDOFF §5.4-6）：https:/x → https://x。"""
    text = (raw or "").strip()
    m = FOLD_RE.match(text)
    if m:
        text = m.group(1) + "://" + m.group(2)
    return text


def _is_private_addr(addr):
    if addr.version == 6:
        mapped = getattr(addr, "ipv4_mapped", None)
        if mapped is not None:
            addr = mapped
    return addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved or addr.is_multicast


def _is_reserved_name(host):
    return host == "localhost" or host.endswith(RESERVED_NAME_SUFFIXES)


def _resolve_addrs(host, port):
    return [ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def _check_ip_literal(host, allow_public):
    """IP 字面量先经解析器归一，防 0x7f.0.0.1 / 2130706433 等变体绕过。"""
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if _is_private_addr(addr):
        raise AppError("目标解析到非公网地址，已拒绝")
    if not allow_public:
        raise AppError("目标域名不在允许列表")
    return True


def validate_target(raw, allow_hosts, allow_public=False):
    """SSRF 单一放行点。返回 (scheme, host, port, path_query)。

    allow_hosts: 允许的域名集合（精确或 endswith('.x') 子域）。allow_public 时放开公网任意域名。
    """
    text = normalize_target(raw)
    try:
        p = urllib.parse.urlsplit(text)
    except ValueError:
        raise AppError("目标地址无法解析")
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise AppError("仅允许 http/https 的白名单站点地址")
    if p.port not in (None, 80, 443):
        raise AppError("仅允许 80/443 端口目标")
    host = p.hostname.lower().rstrip(".")
    if p.port == 80 and p.scheme != "http" or p.port == 443 and p.scheme == "http":
        raise AppError("端口与协议不匹配")
    if _check_ip_literal(host, allow_public):
        pass
    elif not _allowed_host(host, allow_hosts):
        if allow_public and not _is_reserved_name(host):
            _check_dns(host, 443 if p.scheme == "https" else 80)
        else:
            raise AppError("目标域名不在允许列表")
    elif _is_reserved_name(host):
        raise AppError("目标为保留主机名，已拒绝")
    else:
        _check_dns(host, 443 if p.scheme == "https" else 80)
    path = p.path or "/"
    if p.query:
        path += "?" + p.query
    return p.scheme, host, p.port or (443 if p.scheme == "https" else 80), path


def _allowed_host(host, allow_hosts):
    for base in allow_hosts:
        if host == base or host.endswith("." + base):
            return True
    return False


def _check_dns(host, port):
    try:
        addrs = _resolve_addrs(host, port)
    except OSError:
        raise AppError("目标域名解析失败")
    if not addrs:
        raise AppError("目标域名解析失败")
    for addr in addrs:
        if _is_private_addr(addr):
            raise AppError("目标解析到非公网地址，已拒绝")


def _open_connection(scheme, host, port, timeout):
    if scheme == "https":
        return http.client.HTTPSConnection(host, port=port, timeout=timeout)
    return http.client.HTTPConnection(host, port=port, timeout=timeout)


def fetch_upstream(method, target, headers, body=None, timeout=60, encode_chunked=False):
    """发起上游请求。target 为 validate_target 的返回值。

    headers: dict（已白名单过滤）。body: 字节迭代器（需自带 Content-Length 头）或 None；
    encode_chunked=True 时由 http.client 做块式编码（请求体未知长度场景）。
    返回 http.client.HTTPResponse——连接归响应所有，由调用方 resp.close() 释放。
    幂等方法（GET/HEAD）连接失败自动重试一次。
    """
    scheme, host, port, path = target
    retryable = method.upper() in ("GET", "HEAD")
    for attempt in (0, 1):
        conn = _open_connection(scheme, host, port, timeout)
        try:
            conn.request(method, path, body=body, headers=headers, encode_chunked=encode_chunked)
            return conn.getresponse()
        except (ConnectionError, socket.timeout, TimeoutError, http.client.HTTPException, OSError):
            try:
                conn.close()
            except Exception:
                pass
            if attempt == 1 or not retryable:
                raise AppError("上游请求失败，请稍后重试")
    raise AppError("上游请求失败，请稍后重试")
