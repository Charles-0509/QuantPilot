"""Shared FastAPI dependency providers and Annotated type aliases."""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from .database import get_db
from .services.auth import AuthenticatedSession
from .services.broker_service import BrokerService
from .services.engine import TradingEngine
from .services.runtime import UserRuntime, UserRuntimeManager

DbSession = Annotated[Session, Depends(get_db)]


def require_session(request: Request) -> AuthenticatedSession:
    session = getattr(request.state, "auth_session", None)
    if session is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录")
    return session


AuthSession = Annotated[AuthenticatedSession, Depends(require_session)]


def require_admin(session: AuthSession) -> AuthenticatedSession:
    if session.user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅管理员可管理用户")
    return session


AdminSession = Annotated[AuthenticatedSession, Depends(require_admin)]


def current_user_id(session: AuthSession) -> int:
    return session.user.id


CurrentUserId = Annotated[int, Depends(current_user_id)]
OptionalCurrentUserId = Annotated[int | None, Depends(current_user_id)]


async def get_runtime(
    request: Request,
    session: AuthSession,
) -> UserRuntime:
    manager: UserRuntimeManager = request.app.state.runtime_manager
    return await manager.ensure(session.user.id)


ActiveRuntime = Annotated[UserRuntime, Depends(get_runtime)]
OptionalActiveRuntime = Annotated[UserRuntime | None, Depends(get_runtime)]


def get_alpaca(runtime: ActiveRuntime) -> BrokerService:
    return runtime.alpaca


AlpacaClient = Annotated[BrokerService, Depends(get_alpaca)]
OptionalAlpacaClient = Annotated[BrokerService | None, Depends(get_alpaca)]


def get_engine(runtime: ActiveRuntime) -> TradingEngine:
    return runtime.engine


ActiveEngine = Annotated[TradingEngine, Depends(get_engine)]
OptionalActiveEngine = Annotated[TradingEngine | None, Depends(get_engine)]
