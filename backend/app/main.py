from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, update

from . import __version__
from .api import AssetMetadataCache, router, websocket_endpoint
from .auth_api import router as auth_router
from .broker_api import router as broker_router
from .config import get_settings
from .database import SessionLocal, init_db
from .models import AuthUser, BacktestRun, EngineState, ResearchStudy, WatchlistItem, utcnow
from .services.auth import (
    SESSION_COOKIE,
    authenticate_raw_token,
    authenticate_request,
    validate_csrf,
)
from .services.market_cache import MarketCache
from .services.runtime import UserRuntimeManager, build_alpaca
from .templates import seed_templates, seed_user_defaults
from .users_api import router as users_router

settings = get_settings()
logger = logging.getLogger(__name__)
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)


def market_data_client():
    """A dedicated Alpaca data client (first active user with keys) for the shared market cache."""
    with SessionLocal() as db:
        user_ids = db.scalars(
            select(AuthUser.id).where(AuthUser.is_active.is_(True)).order_by(AuthUser.id)
        ).all()
    for user_id in user_ids:
        client = build_alpaca(settings, user_id)
        if client.configured:
            return client
    return None


def watchlist_symbols() -> list[str]:
    with SessionLocal() as db:
        return sorted(set(db.scalars(select(WatchlistItem.symbol)).all()))


def recover_interrupted_studies(db) -> None:
    # SQL NULL and JSON null both deserialize to None. A saved report is final.
    recovery = {"preparing": "failed", "training": "exploring", "evaluating": "frozen"}
    for study in db.scalars(select(ResearchStudy).where(ResearchStudy.status.in_(recovery))):
        if study.report is not None:
            study.status, study.error = "evaluated", None
        else:
            study.status = recovery[study.status]
            study.error = "服务重启，研究计算中断，请核对后重试"


def _bootstrap_database() -> None:
    init_db()
    with SessionLocal() as db:
        seed_templates(db)
        users = db.scalars(select(AuthUser)).all()
        for user in users:
            seed_user_defaults(db, user.id)
        recover_interrupted_studies(db)
        db.execute(
            update(BacktestRun)
            .where(BacktestRun.status.in_(["queued", "running"]))
            .values(
                status="failed",
                error="服务重启导致回测中断，请重新运行",
                completed_at=utcnow(),
            )
        )
        if db.get(AuthUser, 1) is not None:
            engine_state = db.scalar(select(EngineState).where(EngineState.user_id == 1))
            if engine_state is not None and engine_state.reason == "首次启动，等待用户开启":
                engine_state.reason = "等待用户开启交易引擎"
        db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(_bootstrap_database)
    runtime_manager = UserRuntimeManager(settings)
    app.state.runtime_manager = runtime_manager
    await runtime_manager.start()
    db_path = Path(settings.investor_db_path)
    market_cache = MarketCache(
        market_data_client,
        (db_path if db_path.is_absolute() else Path.cwd() / db_path).parent / "market-cache",
    )
    app.state.market_cache = market_cache
    app.state.asset_metadata_cache = AssetMetadataCache()
    market_cache.start(watchlist_symbols)
    yield
    await market_cache.shutdown()
    await runtime_manager.shutdown()
    from .services.alerts import alert_dispatcher

    await alert_dispatcher.shutdown()


app = FastAPI(
    title="QuantPilot",
    description="支持 Alpaca Paper 与 IBKR 的自托管量化交易平台，默认模拟环境",
    version=__version__,
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/status",
    "/api/auth/setup",
    "/api/auth/token",
}
PROTECTED_DOC_PATHS = {"/docs", "/docs/", "/redoc", "/redoc/", "/openapi.json"}


async def _authenticated_request(request: Request, call_next):
    path = request.url.path
    protected = (
        path.startswith("/api/") and path not in PUBLIC_API_PATHS
    ) or path in PROTECTED_DOC_PATHS
    if protected:

        def _authenticate():
            with SessionLocal() as db:
                auth_session = authenticate_request(db, request)
                if auth_session is None:
                    return None, True
                if request.method in {"POST", "PUT", "PATCH", "DELETE"} and not validate_csrf(
                    request, auth_session
                ):
                    return auth_session, False
                return auth_session, True

        auth_session, csrf_ok = await asyncio.to_thread(_authenticate)
        if auth_session is None:
            return JSONResponse(
                status_code=401,
                content={"detail": "请先登录"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not csrf_ok:
            return JSONResponse(
                status_code=403, content={"detail": "CSRF 校验失败，请刷新页面后重试"}
            )
        request.state.auth_session = auth_session
    return await call_next(request)


@app.middleware("http")
async def oauth_session_auth(request: Request, call_next):
    started = time.monotonic()
    request_id = uuid.uuid4().hex[:16]
    path = request.url.path
    try:
        response = await _authenticated_request(request, call_next)
    except Exception as exc:
        if not path.startswith("/api/"):
            raise
        # No query strings, broker responses, request payloads or credentials in logs.
        logger.error("API request=%s error=%s", request_id, type(exc).__name__)
        response = JSONResponse(
            status_code=500, content={"detail": "服务处理失败，请凭请求编号核查"}
        )
    if path.startswith("/api/"):
        duration = round((time.monotonic() - started) * 1000)
        response.headers["X-Request-ID"] = request_id
        response.headers["Server-Timing"] = f"app;dur={duration}"
        response.headers.setdefault("Cache-Control", "private, no-store")
        if duration > 3000 or response.status_code >= 500:
            route = getattr(request.scope.get("route"), "path", "unknown")
            logger.warning(
                "API request=%s route=%s status=%s duration_ms=%s",
                request_id,
                route,
                response.status_code,
                duration,
            )
    return response


app.include_router(auth_router)
app.include_router(users_router)
app.include_router(broker_router)
app.include_router(router)


def protected_openapi() -> dict:
    """Describe the OAuth2 password flow already enforced by middleware."""
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    security_schemes = schema.setdefault("components", {}).setdefault("securitySchemes", {})
    security_schemes["OAuth2PasswordBearer"] = {
        "type": "oauth2",
        "flows": {
            "password": {
                "tokenUrl": "/api/auth/token",
                "scopes": {
                    "user": "QuantPilot 用户访问权限",
                    "admin": "QuantPilot 管理员访问权限",
                },
            }
        },
    }
    for path, operations in schema.get("paths", {}).items():
        if path in PUBLIC_API_PATHS:
            continue
        for method, operation in operations.items():
            if method.lower() in {"get", "post", "put", "patch", "delete", "options", "head"}:
                operation["security"] = [{"OAuth2PasswordBearer": ["user"]}]
    app.openapi_schema = schema
    return schema


app_any: Any = app
app_any.openapi = protected_openapi


@app.websocket("/ws/events")
async def events_socket(websocket: WebSocket) -> None:
    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host")
    if not origin or not host or origin.split("://", 1)[-1].rstrip("/") != host:
        await websocket.close(code=4403)
        return
    raw_token = websocket.cookies.get(SESSION_COOKIE)

    def _authenticate_ws() -> int | None:
        with SessionLocal() as db:
            auth_session = authenticate_raw_token(
                db,
                raw_token,
                via_cookie=True,
            )
            return auth_session.user.id if auth_session is not None else None

    user_id = await asyncio.to_thread(_authenticate_ws)
    if user_id is None:
        await websocket.close(code=4401)
        return
    await websocket_endpoint(websocket, user_id)


frontend_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
assets_dir = frontend_dist / "assets"
if assets_dir.exists():
    app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")


@app.get("/{full_path:path}", include_in_schema=False)
async def spa(full_path: str):
    index = frontend_dist / "index.html"
    if index.exists():
        return FileResponse(index)
    return JSONResponse(
        {
            "name": "QuantPilot API",
            "default_mode": "paper",
            "message": "前端尚未构建；开发模式请运行 Vite，或执行 Docker 构建。",
        }
    )
