"""FastAPI 入口: 装配五层组件, 托管 Web 控制台, 启动站点模拟器."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.api import photo_router, router
from app.api.auth import auth_backend, fastapi_users, init_auth
from app.context import build_context
from app.core.config import settings

BASE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = BASE_DIR / "templates"

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ctx = build_context()
    app.state.ctx = ctx
    # 认证默认关闭: 不再在启动时建表/加载 Casbin/哈希种子账号;
    # 运行期首次真正鉴权时由 get_session() / require_permission() 按需补做
    if settings.auth_enabled:
        await init_auth()
    if settings.frame_source == "rtsp":
        ctx.streams.start_all()
    elif settings.sim_enabled:
        ctx.simulator.start()
    # SIM_ENABLED=0 + 非 RTSP 是纯手动送帧模式, 保持无任何后台线程 (测试可复现)
    if settings.frame_source == "rtsp" or settings.sim_enabled:
        ctx.scheduler.start()
    yield
    ctx.simulator.stop()
    ctx.streams.stop_all()
    if ctx.scheduler.running:
        ctx.scheduler.shutdown(wait=False)


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        description=(
            "边缘感知—智能识别—研判—分级预警—闭环处置 五层架构 demo。\n\n"
            "- 感知层：站点摄像头取帧（模拟器 / 上传画面）\n"
            "- 边缘层：可替换的 Detector 适配器 + 断网缓存补传\n"
            "- 智能层：事件规则引擎状态机 + VLM 二次研判\n"
            "- 应用层：分级推送、接单、拍照回传、自动核销\n"
            "- 调度层：满溢趋势预测（EMA+最小二乘）+ OR-Tools 清运路线优化（CVRPTW）"
        ),
        lifespan=lifespan,
    )
    # 控制台 2.5s 轮询的 overview/metrics JSON 动辄几十 KB, gzip 后约剩 1/5~1/10;
    # 公网中转部署下流量就是成本. 1KB 以下小响应不值得压缩
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    # 小程序 H5 原型等跨域前端联调; 后注册=最外层, preflight 在进入 gzip/路由前短路.
    # 认证走 Bearer 头不用 Cookie, allow_credentials 保持 False.
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    static_dir = BASE_DIR / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    app.include_router(photo_router)
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
    app.include_router(router, prefix=settings.api_prefix)
    # fastapi-users: JWT 登录/登出 (用户 CRUD 不暴露, 账号由 seed/管理端创建)
    app.include_router(
        fastapi_users.get_auth_router(auth_backend), prefix="/api/v1/auth/jwt", tags=["认证"]
    )

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        # 异常细节只进服务端日志, 不回客户端 (str(exc) 可能含路径/SQL 等内部信息)
        logger.exception("未处理异常：%s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "detail": "服务器内部错误，请查看服务端日志"},
        )

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def console() -> str:
        return (TEMPLATE_DIR / "console.html").read_text(encoding="utf-8")

    @app.get("/console", response_class=HTMLResponse, include_in_schema=False)
    def console_alt() -> str:
        return (TEMPLATE_DIR / "console.html").read_text(encoding="utf-8")

    @app.get("/live", response_class=HTMLResponse, include_in_schema=False)
    def live_view() -> str:
        """手机端实时识别页: 浏览器调摄像头, 逐帧请求 /live/detect 并叠加检测框."""
        return (TEMPLATE_DIR / "live.html").read_text(encoding="utf-8")

    return app


app = create_app()


def main() -> None:
    import os

    import uvicorn

    # 默认只监听回环; 手机接入时用 HUITONG_HOST=0.0.0.0 或 start.ps1 -Lan 暴露到局域网
    host = os.environ.get("HUITONG_HOST", "127.0.0.1")
    port = int(os.environ.get("HUITONG_PORT", "8020"))
    uvicorn.run("app.main:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
