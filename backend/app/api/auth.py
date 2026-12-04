from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from pydantic import BaseModel

from app.core.security import (
    create_access_token,
    get_current_user,
    hash_password,
    password_problem,
    verify_password,
)
from app.services.audit import write_audit
from app.models.portal_ops import LoginHistory
from app.models.user import User
from app.schemas import LoginRequest, Token, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])


async def _record_login(
    db: AsyncSession,
    user_id: int,
    success: bool,
    request: Request | None,
    mfa_used: bool = False,
) -> None:
    """Login history is a record only: if it cannot be written (e.g. database full), sign-in still works."""
    from app.core.database import AsyncSessionLocal

    # Own session: a failed write must not roll back (and expire) the caller's user object.
    try:
        async with AsyncSessionLocal() as log_db:
            log_db.add(
                LoginHistory(
                    user_id=user_id,
                    success=success,
                    ip_address=request.client.host if request and request.client else None,
                    user_agent=(request.headers.get("user-agent")[:250] if request and request.headers.get("user-agent") else None),
                    mfa_used=mfa_used,
                )
            )
            await log_db.commit()
    except Exception as exc:  # noqa: BLE001
        print(f"Could not record login history: {exc}")


@router.post("/login", response_model=Token)
async def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: Annotated[AsyncSession, Depends(get_db)],
    request: Request,
):
    result = await db.execute(select(User).where(User.email == form_data.username))
    user = result.scalar_one_or_none()
    if not user or not verify_password(form_data.password, user.hashed_password):
        if user:
            await _record_login(db, user.id, False, request)
            await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account inactive")
    if user.mfa_enabled:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="MFA enabled — use /auth/login/json with mfa_pin",
        )
    token = create_access_token(str(user.id), user.role.value)
    await _record_login(db, user.id, True, request, False)
    await db.commit()
    return Token(
        access_token=token,
        role=user.role,
        user_id=user.id,
        full_name=user.full_name,
    )


@router.post("/login/json", response_model=Token)
async def login_json(
    body: LoginRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    request: Request,
):
    result = await db.execute(select(User).where(User.email == body.email))
    user = result.scalar_one_or_none()
    if not user or not verify_password(body.password, user.hashed_password):
        if user:
            await _record_login(db, user.id, False, request)
            await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account inactive")
    mfa_used = False
    if user.mfa_enabled:
        if not body.mfa_pin or not user.mfa_pin_hash or not verify_password(body.mfa_pin, user.mfa_pin_hash):
            await _record_login(db, user.id, False, request)
            await db.commit()
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="MFA PIN required or invalid")
        mfa_used = True
    token = create_access_token(str(user.id), user.role.value)
    await _record_login(db, user.id, True, request, mfa_used)
    await db.commit()
    return Token(
        access_token=token,
        role=user.role,
        user_id=user.id,
        full_name=user.full_name,
    )


@router.get("/me", response_model=UserOut)
async def me(user: Annotated[User, Depends(get_current_user)]):
    return user


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


@router.post("/change-password")
async def change_password(
    body: PasswordChange,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    """Any signed-in user can change their own password (current password required)."""
    if not verify_password(body.current_password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    problem = password_problem(body.new_password)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    if verify_password(body.new_password, user.hashed_password):
        raise HTTPException(status_code=400, detail="New password must be different from the current one")
    user.hashed_password = hash_password(body.new_password)
    db.add(user)
    await write_audit(db, actor_id=user.id, action="password_changed", entity_type="user", entity_id=str(user.id),
                      detail="Changed own password")
    await db.commit()
    return {"ok": True}


# ---- Forgot password -------------------------------------------------------------------------
# The emailed link carries a signed token (30 minutes). It holds a fingerprint of the current
# password hash, so it stops working once the password has been changed (single use).
# It uses "rst" instead of "sub", so it can never be used as a sign-in token.

_RESET_MINUTES = 30
_last_reset_mail: dict[str, float] = {}


def _pw_fingerprint(user: User) -> str:
    import hashlib

    return hashlib.sha256(user.hashed_password.encode()).hexdigest()[:16]


class ForgotPasswordBody(BaseModel):
    email: str


class ResetPasswordBody(BaseModel):
    token: str
    new_password: str


@router.post("/forgot-password")
async def forgot_password(body: ForgotPasswordBody, db: Annotated[AsyncSession, Depends(get_db)]):
    """Email a reset link. Always answers the same way, so it does not reveal which emails exist."""
    import time
    from datetime import datetime, timedelta, timezone
    from html import escape

    from jose import jwt

    from app.core.config import settings
    from app.services.mailer import mail_enabled, send_mail

    if not mail_enabled():
        raise HTTPException(status_code=503, detail="Password reset by email is not set up on this server")
    email = body.email.strip().lower()
    answer = {"ok": True, "detail": "If this email has an account, a reset link has been sent to it."}
    now = time.time()
    if now - _last_reset_mail.get(email, 0) < 60:
        return answer
    user = (await db.execute(select(User).where(User.email.ilike(email)))).scalar_one_or_none()
    if not user or not user.is_active:
        return answer
    _last_reset_mail[email] = now
    token = jwt.encode(
        {
            "rst": str(user.id),
            "fp": _pw_fingerprint(user),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=_RESET_MINUTES),
        },
        settings.secret_key,
        algorithm=settings.algorithm,
    )
    link = f"{settings.app_url.rstrip('/')}/reset-password?token={token}"
    name = user.full_name or "there"
    text = (
        f"Hello {name},\n\nWe received a request to reset your RoadService password.\n"
        f"Open this link to choose a new password (valid for {_RESET_MINUTES} minutes):\n\n{link}\n\n"
        "If you did not ask for this, ignore this email; your password stays the same.\n"
    )
    html = (
        f"<p>Hello {escape(name)},</p><p>We received a request to reset your RoadService password.</p>"
        f'<p><a href="{escape(link)}" style="background:#0f6cbd;color:#fff;padding:10px 18px;'
        f'border-radius:6px;text-decoration:none;display:inline-block">Choose a new password</a></p>'
        f"<p>The link is valid for {_RESET_MINUTES} minutes. If you did not ask for this, ignore this email; "
        "your password stays the same.</p>"
    )
    await send_mail(user.email, "Reset your RoadService password", text, html)
    await write_audit(db, actor_id=user.id, action="password_reset_requested", entity_type="user",
                      entity_id=str(user.id), detail="Reset link emailed")
    await db.commit()
    return answer


@router.post("/reset-password")
async def reset_password(body: ResetPasswordBody, db: Annotated[AsyncSession, Depends(get_db)]):
    from jose import JWTError, jwt

    from app.core.config import settings

    invalid = HTTPException(status_code=400, detail="This reset link is invalid or has expired. Ask for a new one.")
    try:
        payload = jwt.decode(body.token, settings.secret_key, algorithms=[settings.algorithm])
    except JWTError as exc:
        raise invalid from exc
    uid = payload.get("rst")
    if not uid:
        raise invalid
    user = (await db.execute(select(User).where(User.id == int(uid)))).scalar_one_or_none()
    if not user or not user.is_active or payload.get("fp") != _pw_fingerprint(user):
        raise invalid
    problem = password_problem(body.new_password)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    user.hashed_password = hash_password(body.new_password)
    db.add(user)
    await write_audit(db, actor_id=user.id, action="password_reset", entity_type="user", entity_id=str(user.id),
                      detail="Password reset from emailed link")
    await db.commit()
    return {"ok": True}
