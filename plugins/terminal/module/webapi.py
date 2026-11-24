"""远程终端插件 Web 路由：主机 CRUD、会话管理、WebSocket 终端通道。

WebSocket 鉴权：浏览器 <script>/WebSocket 无法带自定义请求头，因此沿用核心
约定用 query 参数 token（面板会话令牌）校验，并用返回的用户名做会话隔离。
"""

import asyncio
import json
import os

from fastapi import APIRouter, Depends, Request, WebSocket
from fastapi.responses import Response

from ... import webusers as WU
from ...errors import AppError
from ...web.websec import require_auth, require_admin
from . import api as A
from . import term as T

router = APIRouter()

_ASSET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
_ASSET_TYPES = {".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".map": "application/json; charset=utf-8"}


def _who(ws):
    """WebSocket 握手鉴权：返回 (用户名, 是否管理员)；失败返回 (None, False)。"""
    token = ws.query_params.get("token") or ""
    sess = WU.verify_session(token) if token else None
    if not sess:
        return None, False
    name = sess[0]
    role = WU.user_role(name)
    return name, role == "admin"


# ---------------- 主机 ----------------

@router.get("/terminal/hosts")
def hosts_list(auth=Depends(require_auth)):
    return A.list_hosts()


@router.post("/terminal/hosts")
def hosts_add(body: dict = None, auth=Depends(require_admin)):
    return A.add_host(body or {})


@router.put("/terminal/hosts/{hid}")
def hosts_update(hid: str, body: dict = None, auth=Depends(require_admin)):
    return A.update_host(hid, body or {})


@router.delete("/terminal/hosts/{hid}")
def hosts_delete(hid: str, auth=Depends(require_admin)):
    return A.delete_host(hid)


@router.post("/terminal/hosts/{hid}/test")
def hosts_test(hid: str, auth=Depends(require_auth)):
    return A.test_host(hid)


# ---------------- 设置 ----------------

@router.get("/terminal/settings")
def settings_get(auth=Depends(require_auth)):
    return {"settings": A.get_settings()}


@router.post("/terminal/settings")
def settings_set(body: dict = None, auth=Depends(require_admin)):
    return A.set_settings(body or {})


# ---------------- 会话 ----------------

@router.get("/terminal/sessions")
def sessions_list(request: Request, auth=Depends(require_auth)):
    name = _request_user(request)
    return {"sessions": T.manager().list(name)}


@router.delete("/terminal/sessions/{sid}")
def sessions_kill(sid: str, request: Request, auth=Depends(require_auth)):
    name = _request_user(request)
    sess = T.manager().get(sid)
    if not sess or sess.owner != name:
        raise AppError("会话不存在或不属于当前用户")
    T.manager().kill(sid)
    return {"killed": sid}


def _request_user(request):
    """从请求头/查询参数解析当前面板用户名（已通过 require_auth 校验）。"""
    token = request.headers.get("X-Auth-Token") or request.query_params.get("token") or ""
    sess = WU.verify_session(token) if token else None
    if sess:
        return sess[0]
    user = request.headers.get("X-Auth-User") or request.query_params.get("user") or ""
    return user or "admin"


# ---------------- 静态资源（xterm.js 等，无敏感内容，供 <script>/<link> 直接引用） ----------------

@router.get("/terminal/assets/{name}")
def assets(name: str):
    if not name.replace(".", "").replace("-", "").isalnum():
        return Response(status_code=404)
    path = os.path.join(_ASSET_DIR, name)
    if not os.path.isfile(path):
        return Response(status_code=404)
    ext = os.path.splitext(name)[1].lower()
    return Response(open(path, "rb").read(),
                    media_type=_ASSET_TYPES.get(ext, "application/octet-stream"),
                    headers={"Cache-Control": "no-cache"})


# ---------------- WebSocket 终端 ----------------

class Client:
    """一个 WS 连接的输出缓冲：同步侧（PTY 读回调）只入队，异步侧负责发送。"""

    MAX_BUFFER = 4 * 1024 * 1024

    def __init__(self):
        self.queue = asyncio.Queue()
        self.buffered = 0
        self.dropped = 0
        self.closed = False

    def send_bytes_sync(self, data):
        if self.closed:
            return
        self._push(("b", data))

    def send_control(self, obj):
        if self.closed:
            return
        self._push(("t", obj))

    def _push(self, item):
        if self.buffered > self.MAX_BUFFER:
            # 客户端消费不过来：丢弃并告知（不无限占用内存）
            self.dropped += 1
            if self.dropped == 1:
                try:
                    self.queue.put_nowait(("t", {"type": "slow",
                                                 "message": "输出过快，已丢弃部分内容"}))
                except asyncio.QueueFull:
                    pass
            return
        self.buffered += len(item[1]) if item[0] == "b" else 64
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            pass


@router.websocket("/terminal/ws")
async def terminal_ws(ws: WebSocket):
    user, is_admin = _who(ws)
    if not user:
        await ws.close(code=4401)
        return
    cfg = A.get_settings()
    if cfg.get("admin_only") and not is_admin:
        await ws.accept()
        await ws.send_text('{"type":"error","message":"仅管理员可使用远程终端"}')
        await ws.close(code=4403)
        return

    sid = ws.query_params.get("session") or ""
    host = ws.query_params.get("host") or ""
    try:
        cols = int(ws.query_params.get("cols") or 120)
        rows = int(ws.query_params.get("rows") or 32)
    except ValueError:
        cols, rows = 120, 32
    shell = ws.query_params.get("shell") or ""

    mgr = T.manager()
    session = None
    if sid:
        try:
            session = mgr.require(sid, user)
        except AppError:
            session = None
    if session is None:
        try:
            session = mgr.create(user, kind="local" if host in ("", "local") else "host",
                                 host_id=host, cols=cols, rows=rows, shell=shell)
        except AppError as e:
            await ws.accept()
            await ws.send_text('{"type":"error","message":%s}' % _j(str(e)))
            await ws.close(code=4000)
            return
        except Exception as e:  # pty/进程启动失败
            await ws.accept()
            await ws.send_text('{"type":"error","message":%s}' % _j("终端启动失败: %s" % e))
            await ws.close(code=4000)
            return

    await ws.accept()
    client = Client()
    session.attach(client)

    # 回放历史：附着时清屏由前端完成，这里从最新历史的起点补发
    if session.hist:
        client.send_control({"type": "ready", "id": session.sid,
                             "title": session.title, "replay": len(session.hist)})
        client.send_bytes_sync(bytes(session.hist))
    else:
        client.send_control({"type": "ready", "id": session.sid,
                             "title": session.title, "replay": 0})
    if sid:
        session.force_redraw()

    async def pump_out():
        try:
            while True:
                kind, payload = await client.queue.get()
                if kind == "b":
                    await ws.send_bytes(payload)
                    client.buffered -= len(payload)
                else:
                    await ws.send_text(_json(payload))
                    client.buffered -= 64
        except Exception:
            pass

    async def pump_in():
        try:
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                data = msg.get("bytes")
                if data:
                    session.feed(data)
                    continue
                text = msg.get("text") or ""
                if not text:
                    continue
                _handle_control(session, text)
        except Exception:
            pass

    out_task = asyncio.ensure_future(pump_out())
    in_task = asyncio.ensure_future(pump_in())
    try:
        await asyncio.wait({out_task, in_task}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        client.closed = True
        for t in (out_task, in_task):
            t.cancel()
        session.detach_ws(client)
        if not cfg.get("persist") and session.ws is None:
            mgr.kill(session.sid, force=True)
        try:
            await ws.close()
        except Exception:
            pass


def _handle_control(session, text):
    try:
        msg = json.loads(text)
    except ValueError:
        return
    t = msg.get("type")
    if t == "resize":
        try:
            session.resize(msg.get("cols"), msg.get("rows"))
        except (TypeError, ValueError):
            pass
    elif t == "ping":
        ws = session.ws
        if ws is not None:
            ws.send_control({"type": "pong"})
    elif t == "redraw":
        session.force_redraw()


def _json(obj):
    return json.dumps(obj, ensure_ascii=False)


def _j(s):
    return _json(s)
