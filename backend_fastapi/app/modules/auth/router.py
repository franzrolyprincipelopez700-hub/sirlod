from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Cookie, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import DBSession
from app.core.exceptions import AppError
from app.modules.auth import login_throttle, service
from app.modules.auth.schemas import (
    ForgotPasswordIn,
    LoginResult,
    LoginTrabajadorIn,
    LoginUsuarioIn,
    ResetPasswordIn,
)

router = APIRouter(prefix="/auth", tags=["Autenticación"])


def _set_auth_cookies(response: Response, access: str, refresh: str) -> None:
    same_site: Literal["lax", "strict"] = "strict" if settings.is_production else "lax"
    response.set_cookie(
        "accessToken",
        access,
        max_age=settings.access_token_ttl_minutes * 60,
        httponly=True,
        secure=settings.is_production,
        samesite=same_site,
        path="/",
    )
    response.set_cookie(
        "refreshToken",
        refresh,
        max_age=settings.refresh_token_ttl_days * 86400,
        httponly=True,
        secure=settings.is_production,
        samesite=same_site,
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie("accessToken", path="/")
    response.delete_cookie("refreshToken", path="/")
    response.delete_cookie("refreshToken", path="/api/auth")


Authenticate = Callable[[AsyncSession, str, str, str | None, str | None], Awaitable[LoginResult]]


def _locked_response(response: Response, wait: int) -> dict[str, str]:
    response.status_code = 429
    response.headers["Retry-After"] = str(wait)
    return {
        "message": "5 intentos fallidos. Espera hasta 3 minutos para volver a entrar desde este navegador.",
        "code": "LOGIN_RATE_LIMITED",
    }


async def _login(
    request: Request, response: Response, db: AsyncSession, identifier: str, password: str,
    authenticate: Authenticate,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    device = login_throttle.browser_id(request, response)
    async with db.begin():
        attempts = await login_throttle.lock_browser(db, device)
        wait = login_throttle.retry_after(attempts)
        if wait:
            return _locked_response(response, wait)
        try:
            result = await authenticate(
                db, identifier, password, request.headers.get("user-agent"),
                request.client.host if request.client else None,
            )
        except AppError as error:
            if error.status_code != 401:
                raise
            wait = await login_throttle.record_failure(db, device, attempts)
            if wait:
                return _locked_response(response, wait)
            response.status_code = 401
            return {"message": error.message}
        if attempts is not None:
            await db.delete(attempts)
    _set_auth_cookies(response, result.access_token, result.refresh_token)
    return {
        "message": "Login exitoso",
        "expiresIn": result.expires_in,
        "user": result.user.model_dump(exclude_none=True),
    }


@router.post("/login/usuario")
async def login_usuario(
    payload: LoginUsuarioIn, request: Request, response: Response, db: DBSession
) -> dict[str, Any]:
    return await _login(request, response, db, payload.codigo, payload.password, service.login_usuario)


@router.post("/login/trabajador")
async def login_trabajador(
    payload: LoginTrabajadorIn, request: Request, response: Response, db: DBSession
) -> dict[str, Any]:
    return await _login(request, response, db, str(payload.email), payload.password, service.login_trabajador)


@router.post("/refresh")
async def refresh_token(
    request: Request,
    response: Response,
    db: DBSession,
    refresh_token: Annotated[str | None, Cookie(alias="refreshToken")] = None,
) -> dict[str, Any]:
    result = await service.refresh(
        db, refresh_token, request.headers.get("user-agent"), request.client.host if request.client else None
    )
    _set_auth_cookies(response, result.access_token, result.refresh_token)
    return {"message": "Tokens renovados", "expiresIn": result.expires_in}


@router.post("/logout")
async def logout(
    response: Response,
    db: DBSession,
    refresh_token: Annotated[str | None, Cookie(alias="refreshToken")] = None,
) -> dict[str, str]:
    await service.logout(db, refresh_token)
    _clear_auth_cookies(response)
    return {"message": "Sesión cerrada exitosamente"}


@router.post("/forgot-password")
async def forgot_password(payload: ForgotPasswordIn, db: DBSession) -> dict[str, str]:
    await service.forgot_password(db, payload.identifier)
    return {"message": "Si el usuario existe, recibirás un correo con las instrucciones."}


@router.post("/reset-password")
async def reset_password(payload: ResetPasswordIn, db: DBSession) -> dict[str, str]:
    await service.reset_password(db, payload.token, payload.newPassword)
    return {"message": "Contraseña actualizada exitosamente. Vuelve a iniciar sesión."}
