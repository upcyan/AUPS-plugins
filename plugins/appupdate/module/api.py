"""appupdate 插件 Web API 路由。

重要：FastAPI 按注册顺序匹配路由。静态路由必须在参数化路由之前，
否则 POST /apps/caddy 会被 GET /apps/{name} 吃掉 → 405 Method Not Allowed。
"""

import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse

from ...web.websec import require_auth
from ...errors import AppError
from . import apps as A
from . import storage as S
from . import users as U
from . import downloads as D

router = APIRouter()


# ==================== 静态路由（必须在 /{name} 之前）====================

# ---------- 应用管理 ----------
@router.get("/apps")
def apps_list(auth=Depends(require_auth)):
    from ... import config
    return {"apps": A.list_apps(), "total_quota_mb": A.get_total_quota(),
            "base_dir": config.BASE_DIR}


@router.post("/apps")
def apps_create(body: dict = None, auth=Depends(require_auth)):
    b = body or {}
    return A.add_app(b.get("name", ""), b.get("dir"), b.get("comment", ""))


@router.post("/apps/validate-domain")
def validate_domain(body: dict = None, auth=Depends(require_auth)):
    b = body or {}
    return A.validate_domain(b.get("domain", ""), b.get("workdir", ""), b.get("name", ""))


@router.get("/apps/proxy-list")
def proxy_list(auth=Depends(require_auth)):
    from ... import registry
    return {"proxies": registry.capability_providers("proxy")}


@router.get("/apps/proxy/backends")
def proxy_backends(auth=Depends(require_auth)):
    """反代后端概览：当前后端 + 各后端能力（download_route/clear_routes）。"""
    return A.backend_list()


@router.post("/apps/proxy/switch")
def proxy_switch(body: dict = None, auth=Depends(require_auth)):
    """切换默认反代后端并迁移下载路由/应用站点（migrate=False 时保留旧后端路由）。"""
    b = body or {}
    return A.switch_backend(b.get("backend"), migrate=bool(b.get("migrate", True)),
                            reload=bool(b.get("reload", True)))


@router.post("/apps/caddy")
def apps_caddy(body: dict = None, auth=Depends(require_auth)):
    """同步反代路由：刷新下载数据块 + 应用站点块 + 短链重定向（含 latest）并 reload。

    通过核心 rproxy 转发，支持任意反代插件；反代无变化时自动跳过写盘与 reload。

    任一步失败都向调用方报错：此前只在三项结果全空时才抛，于是站点块同步成功
    但路由注入失败时（如站点块缺 AUPS APPS 托管标记区）仍静默返回 ok，前端谎报
    「反代路由已更新」，而短链实际从未生效。
    """
    result = A.sync_proxy_routes(reload=bool((body or {}).get("reload", True)))
    if result["errors"]:
        raise AppError("；".join(result["errors"]))
    return {"ok": True, **result}


# ---------- CI 推送通知 / 待注册新项目 / 目录监听 ----------

@router.get("/apps/ci/token")
def ci_token_get(auth=Depends(require_auth)):
    import os
    tok = A.ci_token()
    return {"token": tok,
            "curl": ("curl -sk -X POST {url}/api/apps/ci/notify "
                     "-H 'Content-Type: application/json' "
                     "-d '{{\"token\":\"{tok}\"}}'").format(
                         url=os.environ.get("AUP_PUBLIC_URL", "https://<面板地址>"), tok=tok)}


@router.post("/apps/ci/token/reset")
def ci_token_reset(auth=Depends(require_auth)):
    return {"token": A.ci_token(reset=True)}


@router.post("/apps/ci/notify")
def ci_notify(body: dict = None):
    """CI 流水线推送后回调（令牌鉴权，不走面板会话）：立即同步下载路由。

    令牌在面板「应用管理 → CI 推送通知」查看/重置，或 CLI `ci token`。
    """
    import hmac
    from fastapi import HTTPException
    b = body or {}
    supplied = str(b.get("token") or "")
    if not supplied or not hmac.compare_digest(supplied, A.ci_token()):
        raise HTTPException(status_code=403, detail="CI 通知令牌无效")
    return A.ci_notify(b.get("app"))


@router.get("/apps/pending")
def pending_list(auth=Depends(require_auth)):
    """未注册的新项目目录（监听触发或打开页面时实时扫描）。"""
    return A.pending_apps()


@router.post("/apps/pending/register")
def pending_register(body: dict = None, auth=Depends(require_auth)):
    """批量注册勾选的新项目目录（支持部分/全选）。"""
    b = body or {}
    names = b.get("names") or []
    if not names:
        raise AppError("未选择要注册的项目")
    return A.register_apps(names)


@router.get("/apps/watch")
def watch_get(auth=Depends(require_auth)):
    return A.watch_status()


@router.post("/apps/watch")
def watch_set(body: dict = None, auth=Depends(require_auth)):
    """启用/停用 BASE_DIR 新目录监听（systemd path unit）。"""
    b = body or {}
    return A.watch_enable() if b.get("enable") else A.watch_disable()


@router.get("/apps/discover")
def apps_discover(auth=Depends(require_auth)):
    return A.discover()


# ==================== 参数化路由（静态路由之后）====================

@router.delete("/apps/{name}")
def apps_delete(name: str, auth=Depends(require_auth)):
    return A.remove_app(name)


@router.get("/apps/{name}")
def apps_get(name: str, auth=Depends(require_auth)):
    return A.get_app(name)


@router.get("/apps/{name}/versions")
def apps_versions(name: str, auth=Depends(require_auth)):
    vs = A.list_versions(name)
    logs = A.list_changelogs(name)
    # 版本号与渠道一一对应（CI 约定）：update.json 已发布的渠道是权威值，
    # 文件名识别（扫描）结果只在其缺位时兜底。
    integ = A.update_integrity_status(name)
    published = {integ["version"]: integ["channel"]} \
        if integ.get("status") in ("verified", "missing", "mismatch") and integ.get("version") \
        else {}
    for v in vs:
        v["has_changelog"] = v["version"] in logs
        v["channel"] = published.get(v["version"], v["channel"])
    latest = A.latest_version(name)
    counts = {}
    for v in vs:
        counts[v["channel"]] = counts.get(v["channel"], 0) + 1
    return {"name": name, "versions": vs, "latest": latest,
            "channels": counts, "published_channel": integ.get("channel"),
            "integrity": integ}


@router.get("/apps/{name}/changelog/{version}")
def app_changelog_get(name: str, version: str, auth=Depends(require_auth)):
    return {"name": name, "version": version, "changelog": A.get_changelog(name, version)}


@router.post("/apps/{name}/changelog/{version}")
def app_changelog_set(name: str, version: str, body: dict = None, auth=Depends(require_auth)):
    return A.set_changelog(name, version, (body or {}).get("text", ""))


@router.post("/apps/{name}/versions/{version}/lock")
def app_version_lock(name: str, version: str, auth=Depends(require_auth)):
    return A.lock_version(name, version)


@router.get("/apps/{name}/checksum")
def app_file_checksum(name: str, rel: str = "", auth=Depends(require_auth)):
    """计算应用目录内文件的 MD5/SHA1/SHA256（?rel= 相对路径）。"""
    if not rel:
        raise AppError("缺少 rel 参数")
    return A.file_checksums(name, rel)


@router.get("/apps/{name}/download")
def app_file_download(name: str, rel: str = "", auth=Depends(require_auth)):
    """下发应用目录内的安装包（版本页下载按钮）。

    复用 file_checksums 的路径校验（app_dir realPath 约束 + rel 规范化），
    流式下发不整包进内存；Content-Disposition 强制保存。注意本端点挂在
    /api 下走面板鉴权（require_auth），浏览器直接点击会 401——前端用
    fetch+blob 带 cookie 凭据取流后本地保存。
    """
    from fastapi.responses import StreamingResponse
    from urllib.parse import quote as _q
    if not rel:
        raise AppError("缺少 rel 参数")
    path = A.download_file_path(name, rel)      # 路径校验，不算哈希
    size = os.path.getsize(path)
    filename = os.path.basename(path)
    def _stream():
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
    return StreamingResponse(_stream(), media_type="application/octet-stream",
        headers={"Content-Length": str(size),
                 "Content-Disposition": f"attachment; filename*=UTF-8''{_q(filename)}"})


@router.post("/apps/{name}/versions/{version}/unlock")
def app_version_unlock(name: str, version: str, auth=Depends(require_auth)):
    return A.unlock_version(name, version)


@router.post("/apps/{name}/quota")
def app_quota_set(name: str, body: dict = None, auth=Depends(require_auth)):
    return A.set_quota(name, (body or {}).get("mb", 0))


@router.get("/apps/{name}/deploy")
def deploy_get(name: str, auth=Depends(require_auth)):
    return A.get_deploy(name)


@router.post("/apps/{name}/deploy")
def deploy_set(name: str, body: dict = None, auth=Depends(require_auth)):
    b = body or {}
    # workdir 为空时使用应用默认目录
    if not b.get("workdir"):
        app = A.get_app(name)
        b["workdir"] = app.get("dir", "")
    ci_user = (b.get("ci_user") or "").strip()
    workdir = (b.get("workdir") or "").strip()
    apk_dir = None
    if ci_user and workdir:
        import os
        workdir = U.ensure_dir(workdir)
        apk_dir = U.ensure_dir(os.path.join(workdir, "apk"))
        b["workdir"] = workdir
    result = A.set_deploy(name, **{k: v for k, v in b.items()
                                   if k in ("domain", "ssl", "port", "workdir", "user",
                                            "ci_user", "ssh_key", "comment", "proxy")})
    # CI 用户目录授权由后端统一完成，确保默认工作目录和 apk 子目录均存在且有 ACL。
    if ci_user and workdir:
        U.grant_dir(ci_user, workdir)
        U.grant_dir(ci_user, apk_dir)
        result["acl_dirs"] = [workdir, apk_dir]
    # 保存后自动同步反代：应用站点块 + 下载路由短链（latest 按文件日期）
    try:
        result["sync"] = A.sync_proxy_routes()
    except Exception:
        pass  # 反代更新失败不阻断保存
    return result


@router.get("/apps/{name}/deploy/domain")
def deploy_domain(name: str, auth=Depends(require_auth)):
    return A.request_domain(name)


@router.get("/apps/{name}/deploy/ssl")
def deploy_ssl(name: str, auth=Depends(require_auth)):
    return A.request_ssl(name)


@router.get("/apps/{name}/deploy/port")
def deploy_port(name: str, auth=Depends(require_auth)):
    return A.request_port(name)


@router.get("/apps/{name}/deploy/workdir")
def deploy_workdir(name: str, auth=Depends(require_auth)):
    return A.request_workdir(name)


@router.get("/apps/{name}/deploy/user")
def deploy_user(name: str, auth=Depends(require_auth)):
    return A.request_user(name)


@router.get("/apps/{name}/deploy/sshkey")
def deploy_sshkey(name: str, auth=Depends(require_auth)):
    return A.request_ssh_key(name)


# ==================== 存储管理 ====================

@router.get("/storage/usage")
def storage_usage(auth=Depends(require_auth)):
    return S.usage()


@router.get("/storage/apks")
def storage_apks(auth=Depends(require_auth)):
    return S.apks()


@router.post("/storage/delete")
def storage_delete(body: dict = None, auth=Depends(require_auth)):
    return S.delete_apk((body or {}).get("paths", []))


@router.get("/storage/quota")
def storage_quota(auth=Depends(require_auth)):
    return S.quota_status()


@router.post("/storage/quota")
def storage_quota_set(body: dict = None, auth=Depends(require_auth)):
    return {"total_quota_mb": A.set_total_quota((body or {}).get("total_mb", 0))}


@router.post("/storage/enforce")
def storage_enforce(auth=Depends(require_auth)):
    return A.enforce_quota()


# ==================== CI 用户 ====================

@router.get("/users")
def users_list(auth=Depends(require_auth)):
    return {"users": U.list_users()}


@router.post("/users")
def users_create(body: dict = None, auth=Depends(require_auth)):
    b = body or {}
    return U.create_user(b.get("name", ""), b.get("comment", ""), b.get("key", ""))


@router.delete("/users/{name}")
def users_delete(name: str, auth=Depends(require_auth)):
    return U.remove_user(name)


@router.get("/users/{name}/dirs")
def users_dirs(name: str, auth=Depends(require_auth)):
    return {"user": name, "dirs": U.list_dir_access(name)}


@router.post("/users/{name}/dirs")
def users_dirs_add(name: str, body: dict = None, auth=Depends(require_auth)):
    return U.grant_dir(name, (body or {}).get("path", ""))


@router.post("/users/{name}/dirs/remove")
def users_dirs_remove(name: str, body: dict = None, auth=Depends(require_auth)):
    return U.revoke_dir(name, (body or {}).get("path", ""))


# ==================== SSH 公钥 ====================

@router.get("/ssh/{user}")
def ssh_list(user: str, auth=Depends(require_auth)):
    return {"user": user, "keys": U.list_keys(user)}


@router.post("/ssh/{user}")
def ssh_add(user: str, body: dict = None, auth=Depends(require_auth)):
    return U.add_key(user, (body or {}).get("key", ""))


@router.delete("/ssh/{user}/{index}")
def ssh_remove(user: str, index: int, auth=Depends(require_auth)):
    return U.remove_key(user, index)


# ==================== 统计 ====================

@router.get("/stats/downloads")
def stats_downloads(auth=Depends(require_auth)):
    return D.downloads()


# ==================== 公开下载页（无需登录） ====================
# 面向外立面：/api/d/ 应用门户、/api/d/{app} 应用下载页、/api/d/{app}/{version} 直链、
# /api/d/{app}/qr.svg 二维码。公开内容仅限应用名/备注/版本/大小/时间/更新日志——
# 与 Caddy 静态直链同等的公开面（deploy 域名/CI 用户等管理数据不出页）。

import html as _html

_CHANNEL_LABELS = {"release": "正式版", "pr": "预览版", "beta": "公测版", "canary": "金丝雀版"}
_LANDING_MAX_VERSIONS = 50


def _esc(s):
    return _html.escape(str(s if s is not None else ""), quote=True)


def _fmt_size(n):
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return (f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B")
        n /= 1024


def _fmt_ts(ts):
    try:
        import time as _t
        return _t.strftime("%Y-%m-%d", _t.localtime(int(ts)))
    except (TypeError, ValueError, OSError):
        return "—"


_LANDING_CSS = """
:root{--bg:#0f172a;--card:#1e293b;--line:#334155;--fg:#e2e8f0;--mut:#94a3b8;
  --acc:#22d3ee;--onacc:#083344;--ok:#22c55e}
@media (prefers-color-scheme: light){:root{--bg:#f1f5f9;--card:#fff;--line:#e2e8f0;
  --fg:#0f172a;--mut:#64748b;--acc:#06b6d4;--onacc:#083344;--ok:#16a34a}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);line-height:1.6;
  font-family:system-ui,-apple-system,"Segoe UI",sans-serif;font-size:15px}
.wrap{max-width:760px;margin:0 auto;padding:32px 18px 48px}
.brand{font-size:12px;color:var(--mut);letter-spacing:.06em;text-transform:uppercase;margin-bottom:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:24px;margin-bottom:16px}
.app-name{font-size:24px;font-weight:700;letter-spacing:-.02em;overflow-wrap:anywhere}
.app-comment{color:var(--mut);margin-top:2px;overflow-wrap:anywhere}
.ver-badge{display:inline-block;margin-top:14px;padding:2px 12px;border-radius:999px;font-size:13px;
  font-weight:600;background:color-mix(in srgb,var(--acc) 14%,transparent);color:var(--acc)}
.ver-meta{color:var(--mut);font-size:13px;margin-top:6px}
a.dl{display:inline-flex;align-items:center;gap:8px;margin-top:16px;padding:11px 26px;border-radius:10px;
  background:var(--acc);color:var(--onacc);font-weight:700;font-size:15px;text-decoration:none}
a.dl:hover{filter:brightness(1.07)}
a.dl-sm{display:inline-flex;padding:6px 14px;border-radius:8px;background:transparent;color:var(--acc);
  border:1px solid var(--line);font-weight:600;font-size:13px;text-decoration:none;white-space:nowrap}
a.dl-sm:hover{border-color:var(--acc)}
.chan-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:12px;font-size:13px}
.chan-row .lbl{color:var(--mut)}
.hero{display:flex;gap:20px;align-items:stretch;flex-wrap:wrap}
.hero-main{flex:1;min-width:240px}
.qrbox{flex:none;text-align:center}
.qrbox img{width:124px;height:124px;border-radius:10px;background:#fff;padding:6px;border:1px solid var(--line)}
.qrbox .qr-url{font-size:11px;color:var(--mut);max-width:140px;margin-top:6px;overflow-wrap:anywhere;
  word-break:break-all;max-height:4.6em;overflow:hidden}
h2{font-size:15px;margin:22px 0 10px;letter-spacing:-.01em}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--mut);font-size:11px;text-transform:uppercase;letter-spacing:.04em}
td .log{color:var(--mut);font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere;display:block;
  max-height:5.6em;overflow:hidden}
.badge{display:inline-block;padding:0 8px;border-radius:999px;font-size:11px;line-height:19px;
  background:color-mix(in srgb,var(--acc) 12%,transparent);color:var(--acc);white-space:nowrap}
.empty{text-align:center;color:var(--mut);padding:26px 0}
.foot{color:var(--mut);font-size:12px;text-align:center;margin-top:26px}
@media (max-width:560px){.card{padding:18px}.app-name{font-size:20px}th,td{padding:7px 8px}}
"""


def _page_shell(title, body_html):
    return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<meta name=\"robots\" content=\"noindex\">"
            f"<title>{_esc(title)}</title>"
            f"<style>{_LANDING_CSS}</style></head><body><div class=\"wrap\">"
            "<div class=\"brand\">APK 应用下载</div>"
            f"{body_html}</div></body></html>")


def _version_row(app, v, logs):
    ch = v.get("channel") or "release"
    log = logs.get(str(v.get("version")), "")
    return ("<tr><td><b>" + _esc(v.get("version")) + "</b>"
            + ("" if ch == "release" else f' <span class="badge">{_esc(_CHANNEL_LABELS.get(ch, ch))}</span>')
            + (f'<span class="log">{_esc(log[:400])}</span>' if log else "")
            + "</td>"
            f"<td class=\"mut\">{_fmt_size(v.get('size_bytes'))}<br><span style=\"font-size:11px\">{_fmt_ts(v.get('mtime'))}</span></td>"
            f"<td><a class=\"dl-sm\" href=\"{_esc(v.get('version'))}\">下载</a></td></tr>")


@router.get("/d")
def d_index():
    """公开应用门户：全部已注册应用的下载页入口。"""
    apps = A.list_apps()
    cards = []
    for a in apps:
        try:
            vs = A.list_versions(a["name"])
        except Exception:
            vs = []
        latest = vs[0] if vs else None
        sub = ("最新 " + _esc(latest["version"]) + " · " + _fmt_size(latest.get("size_bytes"))
               if latest else "暂无版本")
        cards.append(
            f"<a class=\"card appcard\" href=\"{_esc(a['name'])}\" style=\"display:block;text-decoration:none;color:inherit\">"
            f"<div class=\"app-name\" style=\"font-size:17px\">{_esc(a['name'])}</div>"
            f"<div class=\"app-comment\">{_esc(a.get('comment'))}</div>"
            f"<div class=\"chan-row\"><span class=\"lbl\">{sub}</span>"
            f"<span class=\"lbl\">· {_fmt_size(latest.get('size_bytes')) if latest else ''}</span></div></a>")
    body = "".join(cards) or "<div class=\"card empty\">暂无已注册应用</div>"
    return HTMLResponse(_page_shell("应用下载", body))


@router.get("/d/{app}/qr.svg")
def d_qr(app: str, request: Request, u: str = ""):
    """应用下载页二维码。内容限本应用的落地页 URL（scheme/host/路径三重校验，
    防止被当作任意 URL 的二维码生成器滥用）。"""
    if not A.app_exists(app):
        raise HTTPException(status_code=404, detail="应用不存在")
    app_path = f"/api/d/{app}"
    if u:
        from urllib.parse import urlsplit as _us
        p = _us(str(u))
        if p.scheme not in ("http", "https"):
            raise HTTPException(status_code=404, detail="非法 URL")
        # 主机必须与当前请求一致（防止被当作任意 URL 的二维码生成器）
        req_host = (request.headers.get("x-forwarded-host")
                    or request.headers.get("host") or "").split(",")[0].strip().lower()
        if not req_host or (p.hostname or "").lower() != req_host.split(":")[0]:
            raise HTTPException(status_code=404, detail="URL 与本面板不属于同一主机")
        # 路径必须就是本应用的落地页（允许安全入口等前缀，不允许任意路径）
        path = p.path or ""
        if path != app_path and not path.endswith(app_path):
            raise HTTPException(status_code=404, detail="URL 与本应用下载页不符")
        url = f"{p.scheme}://{p.netloc}{path}"
    else:
        # 无 u 参数：按请求自身推导（raw_path 保留安全入口前缀）
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
        raw = request.scope.get("raw_path") or b""
        path = raw.decode("utf-8", "replace") if raw else request.url.path
        if path.endswith("/qr.svg"):
            path = path[:-len("/qr.svg")]
        url = f"{proto}://{host}{path}"
    try:
        import qrcode
        from qrcode.image.svg import SvgPathImage
    except ImportError:
        raise HTTPException(status_code=404, detail="服务端未安装 qrcode 库，二维码不可用")
    qr = qrcode.QRCode(border=2, box_size=8,
                       error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(url)
    qr.make(fit=True)
    svg = qr.make_image(image_factory=SvgPathImage).to_string()
    return Response(svg, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=3600"})


@router.get("/d/{app}/{version}")
def d_file(app: str, version: str):
    """版本直链（公开）：version 可为 latest 或确切版本号。只放行已被版本解析
    识别的安装包文件（realPath 约束在应用目录内），不接受任意路径。
    latest = 最新正式版（无正式版时取版本号最高者）。"""
    if not A.app_exists(app):
        raise HTTPException(status_code=404, detail="应用不存在")
    vs = A.list_versions(app)
    if version == "latest":
        v = next((x for x in vs if (x.get("channel") or "release") == "release"), None) \
            or (vs[0] if vs else None)
    else:
        v = next((x for x in vs if x["version"] == version), None)
    if not v:
        raise HTTPException(status_code=404, detail="版本不存在")
    path = A.download_file_path(app, v["rel"])  # 复用面板同款路径校验
    size = os.path.getsize(path)
    filename = os.path.basename(path)
    from urllib.parse import quote as _q
    def _stream():
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
    media = ("application/vnd.android.package-archive"
             if filename.lower().endswith(".apk") else "application/octet-stream")
    return StreamingResponse(_stream(), media_type=media,
        headers={"Content-Length": str(size),
                 "Content-Disposition": f"attachment; filename*=UTF-8''{_q(filename)}",
                 "Cache-Control": "no-store"})


@router.get("/d/{app}")
def d_landing(app: str):
    """应用公开下载页：最新版大按钮 + 渠道入口 + 历史版本表 + 二维码。"""
    if not A.app_exists(app):
        raise HTTPException(status_code=404, detail="应用不存在")
    meta = A.get_app(app)
    vs = A.list_versions(app)
    try:
        logs = A.list_changelogs(app)
    except Exception:
        logs = {}
    name = meta.get("name") or app
    comment = meta.get("comment") or ""
    if not vs:
        body = (f"<div class=\"card\"><div class=\"app-name\">{_esc(name)}</div>"
                f"<div class=\"app-comment\">{_esc(comment)}</div>"
                "<div class=\"empty\">暂无可下载的版本</div></div>")
        return HTMLResponse(_page_shell(f"{name} · APK 下载", body))
    latest = vs[0]
    # 主按钮优先正式版渠道（无正式版才取版本号最高者），其余渠道列出直达链接
    hero = next((x for x in vs if (x.get("channel") or "release") == "release"), None) or latest
    hero_ch = hero.get("channel") or "release"
    ch_badge = "" if hero_ch == "release" else \
        f' <span class="badge">{_esc(_CHANNEL_LABELS.get(hero_ch, hero_ch))}</span>'
    channels = {}
    for v in vs:
        channels.setdefault(v.get("channel") or "release", v)
    chan_rows = ""
    for ch, v in channels.items():
        if ch == hero_ch:
            continue
        chan_rows += (f"<span class=\"lbl\">{_esc(_CHANNEL_LABELS.get(ch, ch))}</span>"
                      f"<a class=\"dl-sm\" href=\"{_esc(v['version'])}\">{_esc(v['version'])}</a>")
    shown = vs[:_LANDING_MAX_VERSIONS]
    more_note = (f"<div class=\"mut\" style=\"color:var(--mut);font-size:12px;margin-top:8px\">"
                 f"仅显示最近 {_LANDING_MAX_VERSIONS} 个版本（共 {len(vs)} 个）</div>") if len(vs) > _LANDING_MAX_VERSIONS else ""
    history = "".join(_version_row(name, v, logs) for v in shown) or \
        "<tr><td colspan=\"3\" class=\"empty\">无历史版本</td></tr>"
    body = f"""
<div class="card hero">
  <div class="hero-main">
    <div class="app-name">{_esc(name)}</div>
    <div class="app-comment">{_esc(comment)}</div>
    <div><span class="ver-badge">最新 {_esc(hero['version'])}{ch_badge}</span></div>
    <div class="ver-meta">{_fmt_size(hero.get('size_bytes'))} · 上传 {_fmt_ts(hero.get('mtime'))}</div>
    <a class="dl" href="latest">⬇ 下载 APK</a>
    {f'<div class="chan-row">{chan_rows}</div>' if chan_rows else ''}
  </div>
  <div class="qrbox" id="qrBox" hidden>
    <img id="qr" alt="扫码打开下载页">
    <div class="qr-url" id="qrUrl"></div>
  </div>
</div>
<div class="card">
  <h2 style="margin:0 0 8px">历史版本</h2>
  <table><tr><th>版本 / 更新日志</th><th>大小 / 上传</th><th></th></tr>{history}</table>
  {more_note}
</div>
<div class="foot">由 AUPS 面板提供应用分发 · {_fmt_ts(hero.get('mtime'))} 更新</div>
<script>
(function(){{
  try {{
    var u = location.origin + location.pathname;
    var box = document.getElementById('qrBox');
    if (box) {{
      box.hidden = false;
      var img = document.getElementById('qr');
      var urlEl = document.getElementById('qrUrl');
      if (urlEl) urlEl.textContent = u;
      if (img) {{
        img.onerror = function() {{ box.hidden = true; }};
        img.src = 'qr.svg?u=' + encodeURIComponent(u);
      }}
    }}
  }} catch(e) {{}}
}})();
</script>"""
    return HTMLResponse(_page_shell(f"{name} · APK 下载", body))
