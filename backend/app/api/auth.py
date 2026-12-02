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
