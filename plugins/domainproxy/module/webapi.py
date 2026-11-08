from fastapi import APIRouter, Depends
from ...web.websec import require_auth
from . import service

router = APIRouter()


@router.get("/domainproxy/status")
def status(auth=Depends(require_auth)):
    return service.status()


@router.post("/domainproxy/config")
def configure(body: dict = None, auth=Depends(require_auth)):
    return service.configure(**(body or {}))


@router.post("/domainproxy/start")
def start(auth=Depends(require_auth)):
    return service.start()


@router.post("/domainproxy/stop")
def stop(auth=Depends(require_auth)):
    return service.stop()


@router.post("/domainproxy/auth/reset")
def auth_reset(auth=Depends(require_auth)):
    """生成随机强访问密码。"""
    return service.auth_reset()


@router.get("/domainproxy/presets")
def presets(auth=Depends(require_auth)):
    """站点策略预设说明（前端下拉提示用）。"""
    return service.presets()


@router.get("/domainproxy/sites")
def sites(auth=Depends(require_auth)):
    return {"sites": service.read_config()["sites"]}


@router.post("/domainproxy/sites")
def site_add(body: dict = None, auth=Depends(require_auth)):
    return service.site_add(**(body or {}))


@router.put("/domainproxy/sites/{host}")
def site_update(host: str, body: dict = None, auth=Depends(require_auth)):
    return service.site_update(host=host, **(body or {}))


@router.delete("/domainproxy/sites/{host}")
def site_delete(host: str, auth=Depends(require_auth)):
    return service.site_delete(host=host)
