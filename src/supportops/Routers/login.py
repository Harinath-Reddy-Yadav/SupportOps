from datetime import UTC, datetime, timedelta
from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from supportops.config import settings
from supportops.constants import RoleEnum
from supportops.email_utils import send_password_reset_email

from supportops.auth import (
    create_access_token,
    hash_password,
    hash_password_reset_token,
    verify_password,
    get_current_user,
    generate_password_reset_token,
    verify_password_reset_token_user
)
from supportops.database import get_db
import supportops.models as models
from supportops.schemas import Token, UserResponse, PasswordResetRequest, PasswordResetConfirm, PasswordResetResponse

router = APIRouter()


# ----------------- 1. Login / Token -----------------
@router.post("/token", response_model=Token, summary="Login and obtain access token")
async def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    if not form_data.username or not form_data.password:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Allow login by username OR email
    result = await db.execute(
        select(models.User)
        .options(selectinload(models.User.role))
        .where(
            or_(
                models.User.username == form_data.username,
                models.User.email == form_data.username,
            )
        )
    )
    user = result.scalar_one_or_none()

    if user is None or not verify_password(form_data.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Your account is not active. Please contact your manager or admin.",
        )

    role_name = user.role.name.lower() if user.role else RoleEnum.USER.value

    access_token = create_access_token(
        data={"sub": str(user.id), "role": role_name},
        expires_delta=timedelta(minutes=30),
    )
    return Token(access_token=access_token, token_type="bearer")


# ----------------- 2. Current User (/me) -----------------
@router.get("/me", response_model=UserResponse, summary="Get current logged in user")
async def get_current_user_route(
    current_user: Annotated[models.User, Depends(get_current_user)]
):
    return current_user

#-----------------3. Password Reset (/forgot-password, /reset-password) -----------------
@router.post("/forgot-password", response_model=PasswordResetResponse, summary="Request password reset")
async def forgot_password(
    request: PasswordResetRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
):
    result = await db.execute(
        select(models.User).where(
            models.User.email == request.email,
            models.User.deleted_at.is_(None),
            models.User.is_active == True,
        )
    )
    user = result.scalar_one_or_none()
    generic_message = "If the email is registered, a password reset link has been sent."

    if not user:
        return PasswordResetResponse(message=generic_message)

    now = datetime.now(UTC)
    # Invalidate any previously issued unused reset tokens for this user
    await db.execute(
        update(models.PasswordReset)
        .where(
            models.PasswordReset.user_id == user.id,
            models.PasswordReset.used_at.is_(None),
        )
        .values(used_at=now)
    )

    raw_token = generate_password_reset_token()
    reset_entry = models.PasswordReset(
        user_id=user.id,
        token=hash_password_reset_token(raw_token),
        expires_at=now + timedelta(minutes=settings.reset_token_expire_minutes),
    )
    db.add(reset_entry)
    await db.commit()

    await send_password_reset_email(to_email=user.email, user_name=user.full_name, token=raw_token)
    return PasswordResetResponse(message=generic_message)


@router.post("/reset-password", response_model=PasswordResetResponse, summary="Reset password")
async def reset_password(
    request: PasswordResetConfirm,
    db: Annotated[AsyncSession, Depends(get_db)],
):
    user = await verify_password_reset_token_user(request.token, db)
    user.password_hash = hash_password(request.password)
    await db.commit()
    return PasswordResetResponse(message="Password has been reset successfully.")