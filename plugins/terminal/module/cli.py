"""terminal 插件 CLI：主机清单、连通性测试与会话概览。

核心 aups plugins terminal <命令> 自动装载本模块。只读命令免 root。
"""

from ...util import print_json
from . import api as A
from . import term as T

READ_ONLY = {"terminal": {"list", "show", "sessions", "settings"}}


def build(sub):
    p = sub.add_parser("terminal", help="远程终端：主机清单与会话")
    s = p.add_subparsers(dest="action", required=True)
    s.add_parser("list", help="列出已配置主机").add_argument("--json", action="store_true")
    show = s.add_parser("show", help="查看主机详情")
    show.add_argument("id")
    add = s.add_parser("add", help="新增主机（密钥认证）")
    add.add_argument("name")
    add.add_argument("host")
    add.add_argument("--user", default="root")
    add.add_argument("--port", type=int, default=22)
    add.add_argument("--key", required=True, help="私钥路径（须在允许目录内）")
    add.add_argument("--note", default="")
    rm = s.add_parser("remove", help="删除主机")
    rm.add_argument("id")
    test = s.add_parser("test", help="测试主机连通性")
    test.add_argument("id")
    s.add_parser("sessions", help="列出活动会话").add_argument("--json", action="store_true")
    s.add_parser("settings", help="查看插件设置").add_argument("--json", action="store_true")


def run(a):
    if a.pcmd != "terminal":
        return
    act = a.action
    if act == "list":
        d = A.list_hosts()
        if getattr(a, "json", False):
            print_json(d)
            return
        hosts = d.get("hosts") or []
        if not hosts:
            print("暂无主机。用 aups plugins terminal add <名称> <地址> --key <私钥> 添加。")
            return
        print("%-12s %-24s %-6s %-10s %s" % ("ID", "名称", "端口", "用户", "认证"))
        for h in hosts:
            print("%-12s %-24s %-6s %-10s %s" % (
                h["id"], h["name"], h["port"], h["user"],
                "密钥" if h["auth_type"] == "key" else "密码"))
    elif act == "show":
        print_json(A.get_host(a.id))
    elif act == "add":
        print_json(A.add_host({"name": a.name, "host": a.host, "user": a.user,
                               "port": a.port, "auth_type": "key", "key_path": a.key,
                               "note": a.note}))
    elif act == "remove":
        print_json(A.delete_host(a.id))
    elif act == "test":
        print_json(A.test_host(a.id))
    elif act == "sessions":
        ss = _all_sessions()
        if getattr(a, "json", False):
            print_json({"sessions": ss})
            return
        if not ss:
            print("暂无活动会话")
            return
        for s in ss:
            print("%-16s %-10s %-16s %s" % (s["id"], s["kind"], s["title"],
                                            "已附着" if s["attached"] else "脱离 %ds" % s["detached_for"]))
    elif act == "settings":
        print_json(A.get_settings())


def _all_sessions():
    """跨用户列出全部会话（CLI 以 root 运行，需要运维视角）。"""
    return T.manager().all_sessions()
