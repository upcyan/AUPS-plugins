"""远程终端插件：主机清单、凭据加密、连接参数构造。

设计要点：
- 主机凭据（密码）用本机密钥做 encrypt-then-MAC 后落盘（0600），面板与插件
  都不落地明文；私钥只存路径，不复制内容。
- SSH 全程按 argv 数组调用，不经 shell，主机名/用户名/端口做白名单校验，
  避免命令注入。
- 私钥路径限制在已知安全目录内（插件 keys 目录 / root 与当前用户的 ~/.ssh），
  防止把任意系统文件当作 -i 参数传入。

本模块不依赖 web 层，CLI 与 Web 共用。
"""

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import time

from ... import config
from ...errors import AppError
from ...util import has_cmd

PLUGIN = "terminal"

_HOST_RE = re.compile(r"^[A-Za-z0-9._:\-\[\]]{1,255}$")
_USER_RE = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")
_NAME_RE = re.compile(r"^[^\x00-\x1f]{1,64}$")

_LABEL = "远程终端"


# ---------- 路径 ----------

def conf_dir():
    """插件配置目录（hosts.json / settings.json / known_hosts / keys）。"""
    d = os.path.join(config.PANEL_CONFIG_DIR, PLUGIN)
    os.makedirs(d, exist_ok=True)
    return d


def keys_dir():
    d = os.path.join(conf_dir(), "keys")
    os.makedirs(d, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _hosts_path():
    return os.path.join(conf_dir(), "hosts.json")


def _settings_path():
    return os.path.join(conf_dir(), "settings.json")


def known_hosts_path():
    return os.path.join(conf_dir(), "known_hosts")


def _write_private(path, text):
    """原子写 + 0600：先写临时文件再 rename，避免中途失败留下半截配置。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read_json(path, fallback):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, (dict, list)) else fallback
    except (OSError, ValueError):
        return fallback


# ---------- 凭据加密（无第三方依赖：SHA256-CTR keystream + HMAC） ----------

_SECRET_NAME = "secret"
_ENC_PREFIX = "v1"


def _master_secret():
    """本机主密钥：优先复用面板 WEB_SECRET_FILE，缺失时在插件目录自建一份。"""
    try:
        with open(config.WEB_SECRET_FILE, encoding="utf-8") as f:
            s = f.read().strip()
        if s:
            return s.encode()
    except OSError:
        pass
    path = os.path.join(conf_dir(), _SECRET_NAME)
    try:
        with open(path, encoding="utf-8") as f:
            s = f.read().strip()
        if s:
            return s.encode()
    except OSError:
        pass
    raw = base64.b16encode(os.urandom(32)).decode()
    _write_private(path, raw)
    return raw.encode()


def _key():
    return hashlib.pbkdf2_hmac("sha256", _master_secret(), b"aups-terminal-cred-v1",
                               60000, 32)


def _keystream(key, nonce, n):
    out = bytearray()
    counter = 0
    while len(out) < n:
        out.extend(hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest())
        counter += 1
    return bytes(out[:n])


def encrypt_secret(plain):
    """明文 → 'v1.<nonce>.<ct>.<mac>'（base64url 各段）。"""
    if not plain:
        return ""
    key = _key()
    nonce = os.urandom(12)
    data = plain.encode("utf-8")
    ct = bytes(a ^ b for a, b in zip(data, _keystream(key, nonce, len(data))))
    mac = hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]
    b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")
    return "%s.%s.%s.%s" % (_ENC_PREFIX, b64(nonce), b64(ct), b64(mac))


def decrypt_secret(blob):
    """'v1....' → 明文；格式不符或校验失败抛 AppError（不静默返回空串）。"""
    if not blob:
        return ""
    try:
        ver, n64, c64, m64 = blob.split(".")
        if ver != _ENC_PREFIX:
            raise ValueError("版本不支持")
        pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        nonce, ct, mac = pad(n64), pad(c64), pad(m64)
        key = _key()
        expect = hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(expect, mac):
            raise ValueError("校验失败")
        data = bytes(a ^ b for a, b in zip(ct, _keystream(key, nonce, len(ct))))
        return data.decode("utf-8")
    except AppError:
        raise
    except Exception:
        raise AppError("主机密码解密失败（本机主密钥可能已更换），请重新填写密码")


# ---------- 校验 ----------

def _clean_name(name, field="名称"):
    name = (name or "").strip()
    if not name:
        raise AppError("%s不能为空" % field)
    if not _NAME_RE.match(name):
        raise AppError("%s含非法字符（不允许控制字符）" % field)
    return name


def _clean_host(host):
    host = (host or "").strip()
    if not host:
        raise AppError("主机地址不能为空")
    if not _HOST_RE.match(host):
        raise AppError("主机地址含非法字符（只允许字母/数字/点/冒号/短横线/方括号）")
    return host


def _clean_user(user):
    user = (user or "root").strip() or "root"
    if not _USER_RE.match(user):
        raise AppError("用户名含非法字符")
    return user


def _clean_port(port):
    try:
        p = int(port)
    except (TypeError, ValueError):
        raise AppError("端口必须是数字")
    if not (1 <= p <= 65535):
        raise AppError("端口需在 1-65535 之间")
    return p


def allowed_key_roots():
    """允许作为 -i 参数的私钥目录。"""
    roots = [keys_dir()]
    for extra in ("/root/.ssh", os.path.expanduser("~/.ssh")):
        if extra and os.path.isdir(extra):
            roots.append(extra)
    seen, out = set(), []
    for r in roots:
        r = os.path.realpath(r)
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


def _clean_key_path(path):
    path = (path or "").strip()
    if not path:
        raise AppError("私钥路径不能为空")
    real = os.path.realpath(path)
    if not os.path.isfile(real):
        raise AppError("私钥文件不存在: %s" % path)
    roots = allowed_key_roots()
    if not any(real == r or real.startswith(r + os.sep) for r in roots):
        raise AppError("私钥必须放在以下目录之一：%s" % "、".join(roots))
    return real


# ---------- 主机清单 ----------

def load_hosts():
    d = _read_json(_hosts_path(), [])
    return [h for h in d if isinstance(h, dict) and h.get("id")] if isinstance(d, list) else []


def _save_hosts(items):
    _write_private(_hosts_path(), json.dumps(items, ensure_ascii=False, indent=2) + "\n")


def _public(rec, with_secret_state=True):
    """对外表示：剔除密文，只告知是否已配置密码。"""
    out = {"id": rec.get("id"), "name": rec.get("name"),
           "host": rec.get("host"), "port": rec.get("port", 22),
           "user": rec.get("user", "root"), "note": rec.get("note", ""),
           "created": rec.get("created"), "last_used": rec.get("last_used")}
    auth = rec.get("auth") or {}
    kind = auth.get("type") or "key"
    out["auth_type"] = kind
    out["key_path"] = auth.get("key_path") or ""
    if with_secret_state:
        out["has_password"] = bool(auth.get("secret"))
    return out


def get_host(hid):
    for h in load_hosts():
        if h.get("id") == hid:
            return h
    raise AppError("主机不存在: %s" % hid)


def list_hosts():
    items = load_hosts()
    items.sort(key=lambda h: (h.get("name") or "").lower())
    return {"hosts": [_public(h) for h in items],
            "settings": get_settings(),
            "key_roots": allowed_key_roots(),
            "has_sshpass": has_cmd("sshpass"),
            "has_ssh": has_cmd("ssh")}


def _new_id(items):
    base = "h%x" % int(time.time() * 1000)
    ids = {h.get("id") for h in items}
    if base not in ids:
        return base
    i = 1
    while "%s%d" % (base, i) in ids:
        i += 1
    return "%s%d" % (base, i)


def _normalize(body, old=None):
    """校验并归一化主机字段；old 存在时保留未提交的凭据。"""
    old = old or {}
    name = _clean_name(body.get("name", old.get("name")), "主机名称")
    host = _clean_host(body.get("host", old.get("host")))
    user = _clean_user(body.get("user", old.get("user")))
    port = _clean_port(body.get("port", old.get("port", 22)))
    note = str(body.get("note", old.get("note", "")) or "")[:200]

    auth_type = body.get("auth_type") or (old.get("auth") or {}).get("type") or "key"
    if auth_type not in ("key", "password"):
        raise AppError("认证方式只能是 key 或 password")
    old_auth = old.get("auth") or {}
    auth = {"type": auth_type, "key_path": "", "secret": ""}
    if auth_type == "key":
        kp = body.get("key_path", old_auth.get("key_path") if old_auth.get("type") == "key" else "")
        auth["key_path"] = _clean_key_path(kp)
    else:
        pwd = body.get("password")
        if pwd:  # 新密码：加密落盘
            auth["secret"] = encrypt_secret(str(pwd))
        elif old_auth.get("type") == "password" and old_auth.get("secret"):
            auth["secret"] = old_auth["secret"]
        else:
            raise AppError("密码认证需要填写密码")
    return {"name": name, "host": host, "user": user, "port": port,
            "note": note, "auth": auth}


def add_host(body):
    items = load_hosts()
    if any((h.get("name") or "").lower() == (body.get("name") or "").strip().lower()
           for h in items):
        raise AppError("主机名称已存在")
    rec = _normalize(body)
    rec["id"] = _new_id(items)
    rec["created"] = int(time.time())
    rec["last_used"] = 0
    items.append(rec)
    _save_hosts(items)
    return {"host": _public(rec)}


def update_host(hid, body):
    items = load_hosts()
    idx = next((i for i, h in enumerate(items) if h.get("id") == hid), -1)
    if idx < 0:
        raise AppError("主机不存在: %s" % hid)
    old = items[idx]
    rec = _normalize(body, old)
    rec.update({"id": hid, "created": old.get("created"),
                "last_used": old.get("last_used", 0)})
    items[idx] = rec
    _save_hosts(items)
    return {"host": _public(rec)}


def delete_host(hid):
    items = load_hosts()
    keep = [h for h in items if h.get("id") != hid]
    if len(keep) == len(items):
        raise AppError("主机不存在: %s" % hid)
    _save_hosts(keep)
    from . import term
    term.manager().kill_user_sessions_for_host(hid)
    return {"deleted": hid}


# ---------- 设置 ----------

_DEFAULT_SETTINGS = {"persist": True, "grace_sec": 600, "allow_local": True,
                     "admin_only": True}


def get_settings():
    d = _read_json(_settings_path(), {})
    out = dict(_DEFAULT_SETTINGS)
    if isinstance(d, dict):
        for k, v in d.items():
            if k in out:
                out[k] = v
    try:
        g = int(out.get("grace_sec") or 600)
    except (TypeError, ValueError):
        g = 600
    out["grace_sec"] = max(60, min(86400, g))
    out["persist"] = bool(out.get("persist", True))
    out["allow_local"] = bool(out.get("allow_local", True))
    out["admin_only"] = bool(out.get("admin_only", True))
    return out


def set_settings(patch):
    cur = get_settings()
    for k in ("persist", "allow_local", "admin_only"):
        if k in (patch or {}):
            cur[k] = bool(patch[k])
    if "grace_sec" in (patch or {}):
        try:
            cur["grace_sec"] = max(60, min(86400, int(patch["grace_sec"])))
        except (TypeError, ValueError):
            raise AppError("保留时长必须是 60-86400 之间的秒数")
    _write_private(_settings_path(), json.dumps(cur, ensure_ascii=False, indent=2) + "\n")
    return {"settings": cur}


# ---------- 连接参数 ----------

def _ssh_base(rec):
    kh = known_hosts_path()
    if not os.path.isfile(kh):
        _write_private(kh, "")
    return [
        "ssh", "-tt",
        "-p", str(rec.get("port") or 22),
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "UserKnownHostsFile=%s" % kh,
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-o", "LogLevel=ERROR",
        "-o", "ConnectTimeout=15",
        "-l", rec.get("user") or "root",
        rec.get("host"),
    ]


def build_connection(hid, cols=120, rows=32, shell=""):
    """返回 (argv, env, cleanup)。密码经环境变量 SSHPASS 传给 sshpass，不进 argv。"""
    if not has_cmd("ssh"):
        raise AppError("系统未安装 ssh 客户端（OpenSSH），无法建立远程终端")
    rec = get_host(hid)
    auth = rec.get("auth") or {}
    argv = _ssh_base(rec)
    env = {}
    if (auth.get("type") or "key") == "key":
        kp = auth.get("key_path") or ""
        if not kp or not os.path.isfile(kp):
            raise AppError("私钥文件不存在（可能已被删除），请更新主机配置")
        argv = argv[:1] + ["-i", kp, "-o", "IdentitiesOnly=yes",
                           "-o", "PreferredAuthentications=publickey"] + argv[1:]
    else:
        if not has_cmd("sshpass"):
            raise AppError("密码认证需要 sshpass（apt install sshpass），或改用密钥认证")
        pwd = decrypt_secret(auth.get("secret"))
        env["SSHPASS"] = pwd
        argv = ["sshpass", "-e"] + argv + [
            "-o", "PubkeyAuthentication=no",
            "-o", "PreferredAuthentications=password,keyboard-interactive",
        ]
    if shell:
        argv += ["--", shell]
    # 记录最近使用时间（失败不影响连接）
    try:
        items = load_hosts()
        for h in items:
            if h.get("id") == hid:
                h["last_used"] = int(time.time())
        _save_hosts(items)
    except OSError:
        pass
    return argv, env, rec


def local_shell_argv(shell=None):
    """本机终端：默认登录 shell，限制在常见系统 shell 内。"""
    # 白名单按 realpath 比对（/bin/sh 常是 busybox 的软链），但 exec 用原路径：
    # 直接执行 realpath 后的 /bin/busybox 不带 applet 名会以 127 退出。
    allowed = ["/bin/bash", "/usr/bin/bash", "/bin/zsh", "/usr/bin/zsh", "/bin/sh"]
    ok = [p for p in allowed if os.path.isfile(p)]
    reals = {os.path.realpath(p): p for p in ok}

    def _pick(path):
        real = os.path.realpath(path)
        return reals.get(real)

    if shell:
        hit = _pick(shell)
        if not hit:
            raise AppError("本地 shell 仅允许：%s" % "、".join(ok or allowed))
        return [hit, "-l"]
    # 未指定时取用户登录 shell；不可用（容器里常没有 bash）则退回 sh
    hit = _pick(os.environ.get("SHELL") or "")
    if not hit:
        hit = "/bin/sh" if os.path.isfile("/bin/sh") else (ok[0] if ok else "")
    if not hit:
        raise AppError("找不到可用的本地 shell（bash/sh/zsh）")
    return [hit, "-l"]


def test_host(hid):
    """探测连通性：SSH 握手 + 身份认证，不分配 tty、不执行交互。"""
    rec = get_host(hid)
    auth = rec.get("auth") or {}
    err, code = "", 0
    if not has_cmd("ssh"):
        raise AppError("系统未安装 ssh 客户端")
    kh = known_hosts_path()
    argv = ["ssh", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "UserKnownHostsFile=%s" % kh, "-o", "LogLevel=ERROR",
            "-p", str(rec.get("port") or 22), "-l", rec.get("user") or "root",
            rec.get("host"), "true"]
    env = dict(os.environ)
    if (auth.get("type") or "key") == "password":
        if not has_cmd("sshpass"):
            raise AppError("密码认证测试连接需要 sshpass")
        env["SSHPASS"] = decrypt_secret(auth.get("secret"))
        # 不能用 BatchMode=yes：它会禁掉所有交互式认证，sshpass 应答的密码
        # 直接被丢弃，密码主机永远探测失败。改用 NumberOfPasswordPrompts=1，
        # 既限制尝试次数又能让 sshpass 正常应答。
        argv = ["sshpass", "-e"] + argv + [
            "-o", "PubkeyAuthentication=no",
            "-o", "NumberOfPasswordPrompts=1",
            "-o", "PreferredAuthentications=password,keyboard-interactive"]
    else:
        kp = auth.get("key_path") or ""
        if not kp or not os.path.isfile(kp):
            raise AppError("私钥文件不存在")
        # 密钥探测可以（也应该）用 BatchMode：避免卡在密码提示上
        argv = argv[:1] + ["-i", kp, "-o", "IdentitiesOnly=yes",
                           "-o", "BatchMode=yes",
                           "-o", "PreferredAuthentications=publickey"] + argv[1:]
    t0 = time.time()
    # 核心 util.run 不支持 timeout：连通性探测必须自己有超时上限，
    # 否则不可达主机会把请求（和面板 worker）一直挂住。
    try:
        res = subprocess.run(argv, capture_output=True, text=True, env=env,
                             timeout=20, stdin=subprocess.DEVNULL)
        code = res.returncode
        err = (res.stderr or "").strip()
    except subprocess.TimeoutExpired:
        code = -1
        err = "连接超时（20 秒）"
    except FileNotFoundError as e:
        code = -1
        err = "找不到命令: %s" % e
    except OSError as e:
        code = -1
        err = str(e)
    ms = int((time.time() - t0) * 1000)
    ok = code == 0
    return {"ok": ok, "ms": ms, "code": code,
            "message": "连接成功（%d ms）" % ms if ok else (err or "连接失败")}
