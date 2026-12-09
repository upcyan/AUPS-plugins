"""powerharness 实例进程管理：拉起独立的 DSH 实例、解析 ready 行拿 launch token。

为什么必须独立实例：面板里可能同时装着 dsh-fnos 这类 fnOS 原生应用，那个实例
有自己的 DSH_HOME 与会话存储。共用会让两边的会话、凭据互相覆盖，也会让任一方
升级/卸载直接打断另一方。

DSH 的启动方式（``dsh web --no-open --host 127.0.0.1 --port N``）会在 stdout
打印一行 ``dsh web: http://127.0.0.1:<port>/?token=<launch>``，launch token 就是
后续换 cookie 的凭据，必须从这里抓。
"""

import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time

from . import config as ph_config

# ready 行形如：dsh web: http://127.0.0.1:3081/?token=xxxx
_READY_RE = re.compile(r"dsh web:\s*(http://[^\s]+)")
_TOKEN_RE = re.compile(r"[?&]token=([A-Za-z0-9_\-]+)")

_READY_TIMEOUT = 60.0

_state = {
    "proc": None,
    "port": None,
    "token": None,
    "started_at": None,
    "error": None,
    "log": [],
}
_lock = threading.Lock()


def _log(line):
    """保留最近 400 行，供「运行状态」页展示。"""
    line = str(line).rstrip()
    if not line:
        return
    with _lock:
        buf = _state["log"]
        buf.append(line)
        if len(buf) > 400:
            del buf[:-400]


def free_port():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def find_node():
    """找一个可用的 node。

    面板没有 fnOS 那种 ``install_dep_apps`` 机制，必须自己探测：
    先看用户配置，再看 PATH，最后扫应用中心的 nodejs_v*。
    """
    cfg = ph_config.read()
    explicit = (cfg.get("node_bin") or "").strip()
    if explicit and os.path.isfile(explicit) and os.access(explicit, os.X_OK):
        return explicit
    found = shutil.which("node")
    if found:
        return found
    base = "/var/apps"
    try:
        for name in sorted(os.listdir(base), reverse=True):
            if not name.startswith("nodejs_v"):
                continue
            cand = os.path.join(base, name, "target", "bin", "node")
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    except OSError:
        pass
    return ""


def dsh_entry():
    """插件自带运行时的 dsh 入口；没装返回空串。"""
    return os.path.join(ph_config.runtime_dir(), "node_modules",
                        "@deepseek-ai", "dsh", "lib", "bin.js")


def installed():
    return os.path.isfile(dsh_entry())


def _port_open(port, host="127.0.0.1", timeout=0.5):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def status():
    """当前实例状态。不触发任何启动动作。"""
    with _lock:
        proc = _state["proc"]
        alive = proc is not None and proc.poll() is None
        return {
            "running": alive,
            "port": _state["port"] if alive else None,
            "started_at": _state["started_at"] if alive else None,
            "error": _state["error"],
            "pid": proc.pid if alive else None,
            "installed": installed(),
            "node": find_node(),
            "data_dir": ph_config.data_dir(),
            "runtime_dir": ph_config.runtime_dir(),
        }


def logs(limit=200):
    with _lock:
        return list(_state["log"][-limit:])


def start():
    """启动实例。已在运行则直接返回现有状态。"""
    with _lock:
        proc = _state["proc"]
        if proc is not None and proc.poll() is None:
            return status()

    if not installed():
        raise RuntimeError("PowerHarness 运行时尚未安装，请先在「运行状态」页执行安装")

    node = find_node()
    if not node:
        raise RuntimeError("未找到 Node.js，请安装 Node 18+ 或在设置里指定 node 路径")

    cfg = ph_config.read()
    port = cfg.get("port") or free_port()
    if _port_open(port):
        raise RuntimeError(f"端口 {port} 已被占用，请在设置里换一个")

    home = ph_config.data_dir()
    os.makedirs(home, exist_ok=True)

    env = dict(os.environ)
    env["DSH_HOME"] = home
    # 面板以 root 跑；DSH 自己起的子进程不该再继承更高权限上下文之外的东西，
    # 这里只做最小必要设置，不改 uid（改了会读不到 root 装的 node_modules）。
    env.setdefault("NODE_ENV", "production")

    cmd = [node, dsh_entry(), "web", "--no-open",
           "--host", "127.0.0.1", "--port", str(port)]
    _log(f"[ph] 启动：端口 {port}，DSH_HOME={home}")

    proc = subprocess.Popen(
        cmd, cwd=home, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=True,
    )

    token = None
    deadline = time.time() + _READY_TIMEOUT
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            continue
        text = line.decode("utf-8", "replace")
        _log(text)
        m = _READY_RE.search(text)
        if m:
            tm = _TOKEN_RE.search(m.group(1))
            if tm:
                token = tm.group(1)
                break

    if token is None:
        try:
            proc.terminate()
        except OSError:
            pass
        msg = "实例启动超时或退出，未能取得 launch token"
        with _lock:
            _state["error"] = msg
        raise RuntimeError(msg)

    with _lock:
        _state.update({
            "proc": proc,
            "port": port,
            "token": token,
            "started_at": int(time.time()),
            "error": None,
        })
    _log("[ph] 就绪")

    # 继续排空 stdout，否则管道写满会让子进程阻塞
    threading.Thread(target=_pump, args=(proc,), daemon=True).start()

    ph_config.write({"port": port})
    return status()


def _pump(proc):
    try:
        for line in proc.stdout:
            _log(line.decode("utf-8", "replace"))
    except (OSError, ValueError):
        pass
    finally:
        with _lock:
            if _state["proc"] is proc:
                _state["proc"] = None
                _state["port"] = None
                _state["token"] = None
        _log("[ph] 实例已退出")


def stop():
    """停止实例。整个进程组一起收，避免 DSH 的子进程变孤儿。"""
    with _lock:
        proc = _state["proc"]
    if proc is None or proc.poll() is not None:
        with _lock:
            _state.update({"proc": None, "port": None, "token": None})
        return status()

    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        try:
            proc.terminate()
        except OSError:
            pass

    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass

    with _lock:
        _state.update({"proc": None, "port": None, "token": None})
    _log("[ph] 已停止")
    return status()


def restart():
    stop()
    return start()


def launch_token():
    """供网关换取 cookie 用。"""
    with _lock:
        proc = _state["proc"]
        if proc is None or proc.poll() is not None:
            return None
        return _state["token"]


def port():
    with _lock:
        proc = _state["proc"]
        if proc is None or proc.poll() is not None:
            return None
        return _state["port"]
