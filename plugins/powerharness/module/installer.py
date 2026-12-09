"""powerharness 运行时安装：把 @deepseek-ai/dsh 装到插件自己的 data/runtime。

为什么必须独立安装而不能复用别处的 node_modules：
  - 面板没有 fnOS 那种 ``install_dep_apps`` 复用机制；
  - 复用 dsh-fnos 等应用的运行时，会随对方升级/卸载直接断掉，
    版本也被别人锁死。

代价是体积大（实测完整依赖 700MB+），所以放后台线程跑、前端轮询进度，
并且失败原因要原样透出 —— 用户不该面对「装完了但打不开」。
"""

import os
import subprocess
import threading

from . import config as ph_config
from . import instance

_state = {
    "running": False,
    "ok": None,
    "message": "",
    "tail": [],
}
_lock = threading.Lock()

PACKAGE = "@deepseek-ai/dsh"


def state():
    with _lock:
        return dict(_state)


def _set(**kw):
    with _lock:
        _state.update(kw)


def _append(line):
    with _lock:
        tail = _state["tail"]
        tail.append(line)
        if len(tail) > 60:
            del tail[:-60]


def _run_install(registry):
    node = instance.find_node()
    if not node:
        _set(running=False, ok=False,
             message="未找到 Node.js。请先安装 Node 18+，或在「设置」里指定 node 路径。")
        return

    node_dir = os.path.dirname(node)
    npm = os.path.join(node_dir, "npm")
    if not os.path.isfile(npm):
        npm = "npm"

    runtime = ph_config.runtime_dir()
    os.makedirs(runtime, exist_ok=True)

    if not os.path.isfile(os.path.join(runtime, "package.json")):
        with open(os.path.join(runtime, "package.json"), "w", encoding="utf-8") as f:
            f.write('{\n  "name": "powerharness-runtime",\n  "private": true\n}\n')

    cmd = [npm, "install", "--no-audit", "--no-fund", "--loglevel=error", PACKAGE]
    if registry:
        cmd[3:3] = ["--registry", registry]

    _append("$ " + " ".join(cmd))
    env = dict(os.environ)
    env["npm_config_update_notifier"] = "false"

    try:
        proc = subprocess.Popen(
            cmd, cwd=runtime, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as e:
        _set(running=False, ok=False, message=f"无法启动 npm：{e}")
        return

    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").rstrip()
        if line:
            _append(line)

    code = proc.wait()
    if code == 0 and instance.installed():
        _set(running=False, ok=True, message="安装完成")
        _append("[ph] 安装完成")
    else:
        _set(running=False, ok=False,
             message=f"安装失败（npm 退出码 {code}）。常见原因：网络不通、磁盘空间不足。"
                     "详情见下方输出。")
        _append(f"[ph] 安装失败，退出码 {code}")


def start_install():
    """启动安装（幂等：已在跑则直接返回当前状态）。"""
    with _lock:
        if _state["running"]:
            return dict(_state)
        _state.update({"running": True, "ok": None, "message": "安装中…", "tail": []})

    cfg = ph_config.read()
    registry = (cfg.get("npm_registry") or "").strip()

    threading.Thread(target=_run_install, args=(registry,), daemon=True).start()
    return state()
