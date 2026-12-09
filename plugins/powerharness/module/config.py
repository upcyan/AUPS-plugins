"""powerharness 插件配置：端口、数据目录、Node 路径、自动启动。

配置落盘在 ``config.plugin_dir("powerharness", "config")/config.json``，
与插件数据目录分开 —— 数据目录里放的是 DSH 自己的 DSH_HOME 与 node_modules，
体积大且可能被用户清空，配置不能被一起带走。
"""

import json
import os
from pathlib import Path

from ... import config as core_config

DEFAULTS = {
    "port": 0,              # 0 = 自动挑空闲端口
    "data_dir": "",         # 空 = <data>/dsh-home
    "node_bin": "",         # 空 = 自动探测
    "auto_start": True,
    "npm_registry": "",     # 空 = 用 npm 默认源
}


def _path():
    return Path(core_config.plugin_dir("powerharness", "config")) / "config.json"


def _ensure_dirs():
    core_config.ensure_panel_dirs("powerharness")


def read():
    """读配置，缺失字段用默认值补齐。"""
    _ensure_dirs()
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    cfg = dict(DEFAULTS)
    cfg.update({k: data[k] for k in DEFAULTS if k in data})
    cfg["port"] = int(cfg.get("port") or 0)
    cfg["auto_start"] = bool(cfg.get("auto_start"))
    return cfg


def write(patch):
    """合并写入（只覆盖传入的键），原子写 + 0600。"""
    _ensure_dirs()
    cfg = read()
    for key in DEFAULTS:
        if key in (patch or {}):
            cfg[key] = patch[key]
    cfg["port"] = int(cfg.get("port") or 0)
    cfg["auto_start"] = bool(cfg.get("auto_start"))

    path = _path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return cfg


def data_dir():
    """DSH_HOME。留空时落在插件 data 目录下的 dsh-home。"""
    cfg = read()
    explicit = (cfg.get("data_dir") or "").strip()
    if explicit:
        return explicit
    return os.path.join(core_config.plugin_dir("powerharness", "data"), "dsh-home")


def runtime_dir():
    """插件自带的 DSH 运行时装在这里（node_modules 约 700MB+）。"""
    return os.path.join(core_config.plugin_dir("powerharness", "data"), "runtime")
