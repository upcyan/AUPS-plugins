"""域名代理服务管理：配置 v2（按域名策略）、反代站点联动、systemd 生命周期。

配置文件：<config>/domainproxy/config.json（原子写 + 0600，含访问凭据）。
站点配置：[{host, profile, extra_hosts, aliases, clean_path, js_rewrite}]，
白名单 = host + aliases + extra_hosts 并集；profile 只影响改写行为（server/rewrite 消费）。
"""
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from ... import config
from ...core import rproxy
from ...errors import AppError

UNIT = "/etc/systemd/system/aups-domainproxy.service"
HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
PROFILES = ("generic", "github", "registry")

PROFILE_PRESETS = {
    "generic": {"extra_hosts": [], "aliases": [], "clean_path": False, "js_rewrite": False, "hint": "通用站点：HTML/CSS 改写 + 注入脚本"},
    "github": {
        "extra_hosts": ["api.github.com", "raw.githubusercontent.com", "objects.githubusercontent.com", "codeload.github.com", "avatars.githubusercontent.com"],
        "aliases": ["www.github.com"],
        "clean_path": True, "js_rewrite": False,
        "hint": "GitHub 专用：水合保护区零改写 + 干净路径（SPA 路由）+ JS 恒不改写",
    },
    "registry": {
        "extra_hosts": ["auth.docker.io", "production.cloudflare.docker.com"],
        "aliases": [],
        "clean_path": False, "js_rewrite": False,
        "hint": "Docker Registry：纯流式透传不改写，保留 WWW-Authenticate/Docker-Content-Digest",
    },
}


def _path():
    return Path(config.plugin_dir("domainproxy", "config")) / "config.json"


def _default_sites():
    return [
        {"host": "github.com", "profile": "github", "clean_path": True, "js_rewrite": False,
         "extra_hosts": list(PROFILE_PRESETS["github"]["extra_hosts"]), "aliases": list(PROFILE_PRESETS["github"]["aliases"])},
        {"host": "registry-1.docker.io", "profile": "registry", "clean_path": False, "js_rewrite": False,
         "extra_hosts": list(PROFILE_PRESETS["registry"]["extra_hosts"]), "aliases": []},
    ]


def read_config():
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    cfg = {
        "domain": str(data.get("domain") or ""),
        "prefix": str(data.get("prefix") or "p"),
        "port": int(data.get("port") or 18765),
        "backend": str(data.get("backend") or "caddy"),
        "auth_user": str(data.get("auth_user") or "admin"),
        "auth_pass": str(data.get("auth_pass") or ""),
        "secret_path": str(data.get("secret_path") or ""),
        "allow_public": bool(data.get("allow_public")),
        "sites": _normalize_sites(data.get("sites")),
    }
    return cfg


def _normalize_sites(raw):
    sites = []
    seen = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        host = str(item.get("host") or "").strip().lower()
        if not host or host in seen:
            continue
        seen.add(host)
        profile = item.get("profile") if item.get("profile") in PROFILES else "generic"
        sites.append({
            "host": host,
            "profile": profile,
            "clean_path": bool(item.get("clean_path")),
            "js_rewrite": bool(item.get("js_rewrite")),
            "extra_hosts": _host_list(item.get("extra_hosts"), seen),
            "aliases": _host_list(item.get("aliases"), seen),
        })
    if not sites:
        return _default_sites()
    return sites


def _host_list(raw, seen):
    out = []
    for item in raw if isinstance(raw, list) else [raw] if isinstance(raw, str) and raw else []:
        host = str(item).strip().lower()
        if host and HOST_RE.fullmatch(host) and host not in seen:
            seen.add(host)
            out.append(host)
    return out


def allowlist(cfg):
    """SSRF 域名白名单：全部站点的 host + aliases + extra_hosts 并集。"""
    hosts = set()
    for s in cfg.get("sites") or []:
        hosts.add(s["host"])
        hosts.update(s.get("aliases") or [])
        hosts.update(s.get("extra_hosts") or [])
    return hosts


def resolve_site(cfg, host):
    """按域名取站点策略；白名单内但未建站的域用 generic 预设。"""
    host = (host or "").lower().rstrip(".")
    for s in cfg.get("sites") or []:
        if host == s["host"] or host in (s.get("aliases") or []):
            return s
        if host in (s.get("extra_hosts") or []):
            # 关联域继承主站点策略（github raw 等与主站同构）
            return {**s, "host": host}
    return {"host": host, "profile": "generic", "clean_path": False, "js_rewrite": False, "extra_hosts": [], "aliases": []}


def _check_host(host, what="域名"):
    host = str(host or "").strip().lower()
    if not HOST_RE.fullmatch(host):
        raise AppError(what + "格式无效: " + str(host))
    return host


def _save(cfg):
    _path().parent.mkdir(parents=True, exist_ok=True)
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _path())
    try:
        os.chmod(_path(), 0o600)
    except OSError:
        pass


# ---- 站点 CRUD ----

def site_add(host=None, profile="generic", extra_hosts=None, aliases=None, clean_path=False, js_rewrite=False, **_):
    cfg = read_config()
    host = _check_host(host, "站点域名")
    if profile not in PROFILES:
        raise AppError("未知策略预设: " + str(profile))
    if any(s["host"] == host for s in cfg["sites"]):
        raise AppError("站点已存在: " + host)
    seen = {s["host"] for s in cfg["sites"]}
    site = {
        "host": host, "profile": profile, "clean_path": bool(clean_path),
        "js_rewrite": bool(js_rewrite),
        "extra_hosts": _host_list(extra_hosts or [], seen),
        "aliases": _host_list(aliases or [], seen),
    }
    cfg["sites"].append(site)
    _save(cfg)
    _restart_if_running()
    return {"ok": True, "sites": cfg["sites"]}


def site_update(host=None, profile=None, extra_hosts=None, aliases=None, clean_path=None, js_rewrite=None, **_):
    cfg = read_config()
    host = _check_host(host, "站点域名")
    site = next((s for s in cfg["sites"] if s["host"] == host), None)
    if site is None:
        raise AppError("站点不存在: " + host)
    if profile is not None:
        if profile not in PROFILES:
            raise AppError("未知策略预设: " + str(profile))
        site["profile"] = profile
    if clean_path is not None:
        site["clean_path"] = bool(clean_path)
    if js_rewrite is not None:
        site["js_rewrite"] = bool(js_rewrite)
    if extra_hosts is not None:
        site["extra_hosts"] = _host_list(extra_hosts, {host})
    if aliases is not None:
        site["aliases"] = _host_list(aliases, {host})
    _save(cfg)
    _restart_if_running()
    return {"ok": True, "sites": cfg["sites"]}


def site_delete(host=None, **_):
    cfg = read_config()
    host = _check_host(host, "站点域名")
    before = len(cfg["sites"])
    cfg["sites"] = [s for s in cfg["sites"] if s["host"] != host]
    if len(cfg["sites"]) == before:
        raise AppError("站点不存在: " + host)
    _save(cfg)
    _restart_if_running()
    return {"ok": True, "sites": cfg["sites"]}


def presets():
    return {k: {**v, "extra_hosts": list(v["extra_hosts"]), "aliases": list(v["aliases"])} for k, v in PROFILE_PRESETS.items()}


def auth_reset():
    """生成随机强密码并保存（服务运行中自动重启生效）。"""
    cfg = read_config()
    cfg["auth_pass"] = secrets.token_urlsafe(18)
    _save(cfg)
    _restart_if_running()
    return {"ok": True, "auth_user": cfg["auth_user"], "auth_pass": cfg["auth_pass"]}


# ---- 全局配置与生命周期 ----

def status():
    c = read_config()
    running = False
    if os.path.exists("/run/systemd/system"):
        running = subprocess.run(["systemctl", "is-active", "aups-domainproxy"], capture_output=True).returncode == 0
    base = "https://" + c["domain"] + "/" if c.get("domain") else ""
    available = []
    for item in rproxy.backend_list().get("backends", []):
        if "sites" in (item.get("capabilities") or []):
            available.append({"name": item["name"], "title": item.get("title") or item["name"]})
    url = base + _gate_path(c) + "https://" + ((c.get("sites") or [{}])[0].get("host") or "github.com") + "/"
    return {**c, "running": running, "backends": available, "auth_set": bool(c.get("auth_pass")), "url": url}


def _gate_path(c):
    secret = (c.get("secret_path") or "").strip().strip("/")
    if secret:
        return secret + "/"
    prefix = (c.get("prefix") or "").strip().strip("/")
    return (prefix + "/") if prefix else ""


def configure(domain="", prefix="p", port=18765, backend="caddy", auth_user="admin", auth_pass="", secret_path="", allow_public=False, **_):
    domain = str(domain or "").strip().lower()
    prefix = str(prefix or "").strip().strip("/")
    port = int(port)
    if domain and not re.fullmatch(r"[a-z0-9.-]+", domain):
        raise AppError("域名格式无效")
    if prefix and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", prefix):
        raise AppError("入口前缀格式无效")
    if secret_path and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", str(secret_path).strip()):
        raise AppError("私密路径格式无效")
    if not 1024 <= port <= 65535:
        raise AppError("内部端口需为 1024-65535")
    auth_user = str(auth_user or "admin").strip()
    if not auth_user:
        raise AppError("访问用户名不能为空")
    old = read_config()
    data = {
        "domain": domain, "prefix": prefix, "port": port, "backend": backend,
        "auth_user": auth_user,
        "auth_pass": str(auth_pass or old.get("auth_pass") or ""),
        "secret_path": str(secret_path or "").strip(),
        "allow_public": bool(allow_public),
        "sites": old.get("sites") or _default_sites(),
    }
    if not data["auth_pass"]:
        raise AppError("访问密码不能为空，请先设置或使用「重置密码」生成")
    if domain:
        try:
            if old.get("domain") == domain and old.get("backend") == backend:
                rproxy.site_update(backend, domain, mode="reverse_proxy", target="127.0.0.1:%d" % port, options={"websocket": True})
            else:
                rproxy.site_create(backend, domain, mode="reverse_proxy", target="127.0.0.1:%d" % port, options={"websocket": True})
                if old.get("domain"):
                    try:
                        rproxy.site_delete(old.get("backend", backend), old["domain"])
                    except Exception:
                        pass
        except Exception as e:
            raise AppError("反代站点配置失败: " + str(e))
    _save(data)
    return start()


def start():
    text = (
        "[Unit]\nDescription=AUPS Domain Proxy\nAfter=network-online.target\n"
        "[Service]\nExecStart=" + sys.executable + " -m aups.modules.domainproxy.server\n"
        "Environment=PYTHONUNBUFFERED=1\nRestart=on-failure\nUser=root\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    Path(UNIT).write_text(text, encoding="utf-8")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "aups-domainproxy"], check=True)
    return status()


def stop():
    subprocess.run(["systemctl", "disable", "--now", "aups-domainproxy"], check=False)
    return {**read_config(), "running": False}


def _restart_if_running():
    if not os.path.exists("/run/systemd/system"):
        return
    if subprocess.run(["systemctl", "is-active", "--quiet", "aups-domainproxy"]).returncode == 0:
        subprocess.run(["systemctl", "restart", "aups-domainproxy"], check=False)


def remove():
    old = read_config()
    result = stop()
    if old.get("domain") and old.get("backend"):
        try:
            rproxy.site_delete(old["backend"], old["domain"])
        except Exception:
            pass
    return result
