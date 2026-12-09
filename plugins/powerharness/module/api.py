"""powerharness Web API：实例管理 + 内嵌网关（由核心自动挂载，前缀 /api）。

两组路由：
- 管理面 ``/api/powerharness/*``：挂 require_auth，面板登录态访问；
- 网关 ``/api/powerharness/frame/*`` 与 ``/api/powerharness/ws``：也要求登录态，
  因为它们直接代理到 DSH 实例（那是个有全部工具权限的 agent）。

WS 握手不能带自定义 Header，所以 WS 端点的鉴权走 query token，做法与核心
容器终端（/api/containers/{rt}/{cid}/terminal）一致。
"""

import anyio
import json
import socket

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket
from websockets.asyncio.client import connect

from ... import webusers as WU
from ...web.websec import require_auth
from . import config as ph_config
from . import gateway as gw
from . import instance

router = APIRouter()

FRAME_PREFIX = "/api/powerharness/frame"


# ── 管理面 ──────────────────────────────────────────────────────────────


@router.get("/powerharness/status")
def ph_status(auth=Depends(require_auth)):
    st = instance.status()
    st["logs"] = instance.logs(60)
    return st


@router.post("/powerharness/start")
def ph_start(auth=Depends(require_auth)):
    gw.forget_cookie()
    try:
        return instance.start()
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/powerharness/stop")
def ph_stop(auth=Depends(require_auth)):
    st = instance.stop()
    gw.forget_cookie()
    return st


@router.post("/powerharness/restart")
def ph_restart(auth=Depends(require_auth)):
    gw.forget_cookie()
    try:
        return instance.restart()
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/powerharness/settings")
def ph_settings_get(auth=Depends(require_auth)):
    return ph_config.read()


@router.post("/powerharness/settings")
def ph_settings_set(body: dict = None, auth=Depends(require_auth)):
    return ph_config.write(body or {})


@router.get("/powerharness/logs")
def ph_logs(limit: int = 200, auth=Depends(require_auth)):
    return {"lines": instance.logs(limit)}


@router.post("/powerharness/install")
def ph_install(auth=Depends(require_auth)):
    """安装 DSH 运行时（npm i 到插件 data/runtime）。

    体积很大（实测完整依赖约 700MB+），所以放在后台线程跑，前端靠 status 轮询。
    """
    from . import installer
    return installer.start_install()


@router.get("/powerharness/install")
def ph_install_status(auth=Depends(require_auth)):
    from . import installer
    return installer.state()


# ── 网关（HTTP） ────────────────────────────────────────────────────────


@router.api_route("/powerharness/frame", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
@router.api_route("/powerharness/frame/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def ph_frame(request: Request, path: str = ""):
    """把面板前缀下的请求代理给 DSH 实例。

    鉴权用面板登录态（不占 require_auth，因为它读 Header 且我们需要在
    代理前完成 cookie 交换）。
    """
    _require_panel_auth(request)

    port = instance.port()
    if port is None:
        return Response(
            content=json.dumps({"detail": "PowerHarness 实例未运行"}),
            status_code=503, media_type="application/json")

    target = "/" + path if path else "/"
    if request.url.query:
        target += "?" + request.url.query

    token = instance.launch_token()
    host_header = request.headers.get("host", "127.0.0.1")
    cookie = gw.exchange_cookie(token, port, host_header)
    if cookie is None:
        return Response(
            content=json.dumps({"detail": "无法取得实例会话凭据，请重启实例"}),
            status_code=502, media_type="application/json")

    body = await request.body()
    headers = gw.forward_headers(
        [(k.encode("latin-1"), v.encode("latin-1")) for k, v in request.headers.items()], cookie)
    headers.append((b"content-length", str(len(body)).encode("latin-1")))

    status, raw_headers, payload = await anyio.to_thread.run_sync(
        _proxy_http, port, request.method, target, headers, body)

    out_headers = {}
    content_type = ""
    for k, v in raw_headers:
        lk = k.lower()
        if lk in ("set-cookie",):
            out_headers.setdefault("set-cookie", []).append(gw.sanitize_set_cookie(v))
            continue
        if lk in ("content-length", "transfer-encoding", "content-encoding",
                  "connection", "keep-alive"):
            continue
        if lk == "content-type":
            content_type = v
        out_headers[k] = v

    if content_type.startswith("text/html") and payload:
        payload = gw.rewrite_html(payload, FRAME_PREFIX)

    response = Response(content=payload, status_code=status)
    for k, v in out_headers.items():
        if k == "set-cookie":
            for item in v:
                response.headers.append("set-cookie", item)
        else:
            response.headers[k] = v
    return response


def _proxy_http(port, method, target, headers, body):
    """最简 HTTP/1.1 转发。

    用 socket 手写而不是 http.client：需要精确控制头顺序与连接生命周期，
    且要能透传任意状态码（包括 101 之外的边缘情况）。
    """
    lines = [f"{method} {target} HTTP/1.1"]
    for k, v in headers:
        lines.append(f"{k.decode('latin-1')}: {v.decode('latin-1')}")
    lines.append("Connection: close")
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body

    with socket.create_connection(("127.0.0.1", port), timeout=60) as sock:
        sock.sendall(raw)
        chunks = []
        while True:
            part = sock.recv(65536)
            if not part:
                break
            chunks.append(part)

    data = b"".join(chunks)
    head, _, payload = data.partition(b"\r\n\r\n")
    head_lines = head.split(b"\r\n")
    status_code = 502
    if head_lines and b" " in head_lines[0]:
        try:
            status_code = int(head_lines[0].split(b" ")[1])
        except (IndexError, ValueError):
            pass

    parsed = []
    for line in head_lines[1:]:
        if b":" not in line:
            continue
        name, _, value = line.partition(b":")
        parsed.append((name.decode("latin-1").lower(), value.decode("latin-1").strip()))
    return status_code, parsed, payload


def _require_panel_auth(request):
    """面板登录态校验（供不能直接用 Depends 的场景复用）。"""
    token = request.headers.get("x-auth-token") or request.query_params.get("token")
    if not token:
        raise HTTPException(status_code=401, detail="未授权：缺少面板会话 token")
    sess = WU.verify_session(token)
    if not sess:
        raise HTTPException(status_code=401, detail="未授权：会话无效或已过期")
    return True


# ── 网关（WebSocket） ───────────────────────────────────────────────────


@router.websocket("/powerharness/ws")
async def ph_ws(ws: WebSocket):
    """把面板前缀下的 WS 隧道到实例的 /api/remote.mux。

    上游客户端用 websockets 库而不是手写帧：DSH 的 WS 是长连接 + 分片 + 心跳
    并存的，手写裸帧解析（不支持分片、不处理 ping/pong）在真实会话里会断。

    DSH 的三条硬规则（实测）：
      - 必须带会话 cookie，否则 401；
      - Origin 必须与 Host 同源，否则 403 —— 所以 Origin 如实透传，不伪造；
      - 不能改 Host：cookie 的 authority 由它派生。
    """
    token = ws.query_params.get("token") or ""
    if not WU.verify_session(token):
        await ws.close(code=4401)
        return

    port = instance.port()
    if port is None:
        await ws.close(code=1013)
        return

    launch = instance.launch_token()
    host_header = ws.headers.get("host", "127.0.0.1")
    cookie = gw.exchange_cookie(launch, port, host_header)
    if cookie is None:
        await ws.close(code=1011)
        return

    origin = ws.headers.get("origin") or f"http://{host_header}"
    subprotocols = None
    raw_proto = ws.headers.get("sec-websocket-protocol")
    if raw_proto:
        subprotocols = [p.strip() for p in raw_proto.split(",") if p.strip()]

    await ws.accept(subprotocol=(subprotocols[0] if subprotocols else None))

    try:
        async with connect(
            f"ws://127.0.0.1:{port}/api/remote.mux",
            origin=origin,
            additional_headers={"Cookie": cookie, "Host": host_header},
            subprotocols=subprotocols,
            open_timeout=15,
            ping_interval=None,   # 心跳交给 DSH 自己发，网关不插手中断
        ) as upstream:
            async with anyio.create_task_group() as tg:
                await _wait_closed(ws, upstream, tg)
    except BaseException:
        # 连接已断/被取消都走这里。收尾时不再调 ws.close()：对端已经断开时
        # starlette 会抛 WebSocketDisconnect（Exception 子类），而任务组取消
        # 传的是 CancelledError（BaseException），两者都不能漏。
        pass



async def _pump_to_upstream(ws, upstream):
    try:
        while True:
            message = await ws.receive()
            kind = message.get("type")
            if kind == "websocket.disconnect":
                return
            if kind != "websocket.receive":
                continue
            if message.get("bytes") is not None:
                await upstream.send(message["bytes"])
            elif message.get("text") is not None:
                await upstream.send(message["text"])
    except Exception:
        return


async def _pump_to_browser(upstream, ws):
    try:
        async for message in upstream:
            if isinstance(message, bytes):
                await ws.send_bytes(message)
            else:
                await ws.send_text(message)
    except Exception:
        return


async def _wait_closed(ws, upstream, tg):
    """任一侧结束后取消另一侧。

    不用轮询 client_state：它只是枚举名，连接异常断开时可能停在 CONNECTED，
    导致任务组永不退出、WS 连接挂住。这里改成等两个 pump 之一真正返回。
    """
    done = anyio.Event()

    async def _watch(fn, *args):
        try:
            await fn(*args)
        finally:
            done.set()

    tg.start_soon(_watch, _pump_to_upstream, ws, upstream)
    tg.start_soon(_watch, _pump_to_browser, upstream, ws)
    await done.wait()
    tg.cancel_scope.cancel()
