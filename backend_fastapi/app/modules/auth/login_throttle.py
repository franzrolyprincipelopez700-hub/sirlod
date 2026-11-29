import hmac
import re
from datetime import timedelta
from math import ceil
from uuid import UUID, uuid4

from fastapi import Request, Response
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utc_now
from app.core.config import settings
from app.models import LoginThrottle

COOKIE = "sirlod_login_device"
MAX_FAILURES = 5
LOCKOUT = timedelta(minutes=3)


def _signature(browser_id: str) -> str:
    payload = f"sirlod:login-browser:{browser_id}".encode()
    return hmac.digest(settings.jwt_secret.encode(), payload, "sha256").hex()


def browser_id(request: Request, response: Response) -> UUID:
    raw, _, signature = request.cookies.get(COOKIE, "").partition(".")
    if re.fullmatch(r"[0-9a-f]{32}", raw) and re.fullmatch(r"[0-9a-f]{64}", signature):
        if hmac.compare_digest(_signature(raw), signature):
            return UUID(hex=raw)
    device = uuid4()
    response.set_cookie(
        COOKIE, f"{device.hex}.{_signature(device.hex)}", max_age=30 * 24 * 60 * 60,
        httponly=True, secure=settings.is_production, samesite="lax",
    )
    return device


async def lock_browser(db: AsyncSession, device: UUID) -> LoginThrottle | None:
    # The advisory lock also serializes the first failure, before a row exists.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"sirlod:login-browser:{device}"},
    )
    return await db.get(LoginThrottle, device, with_for_update=True)


def retry_after(record: LoginThrottle | None) -> int:
    if record is None or record.failures < MAX_FAILURES:
        return 0
    return max(0, ceil((record.expires_at - utc_now()).total_seconds()))


async def record_failure(db: AsyncSession, device: UUID, record: LoginThrottle | None) -> int:
    now = utc_now()
    if record is None:
        record = LoginThrottle(browser_id=device, failures=0, expires_at=now)
        db.add(record)
    if record.expires_at <= now:
        record.failures = 0
    record.failures += 1
    record.expires_at = now + LOCKOUT

    # Reclaim expired rows without waiting for another browser's login.
    expired = (
        select(LoginThrottle.browser_id)
        .where(LoginThrottle.expires_at <= now, LoginThrottle.browser_id != device)
        .order_by(LoginThrottle.expires_at)
        .limit(32)
        .with_for_update(skip_locked=True)
    )
    await db.execute(delete(LoginThrottle).where(LoginThrottle.browser_id.in_(expired)))
    return retry_after(record)
