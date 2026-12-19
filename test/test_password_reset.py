from datetime import UTC, datetime, timedelta
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from supportops.auth import (
    generate_password_reset_token,
    hash_password_reset_token,
)
import supportops.models as models
import supportops.Routers.login as login_router
from test.conftest import create_user, login_user


# =========================================================================
# 1. Token Generation & Hashing Unit Tests
# =========================================================================

def test_generate_and_hash_password_reset_token():
    raw1 = generate_password_reset_token()
    raw2 = generate_password_reset_token()

    assert isinstance(raw1, str)
    assert len(raw1) >= 32
    assert raw1 != raw2

    # Deterministic SHA-256 hash
    hash1_a = hash_password_reset_token(raw1)
    hash1_b = hash_password_reset_token(raw1)
    assert hash1_a == hash1_b
    assert hash1_a != raw1
    assert len(hash1_a) == 64


# =========================================================================
# 2. Forgot Password & Reset Password Flow Tests
# =========================================================================

@pytest.mark.anyio
async def test_forgot_and_reset_password_success(
    client: AsyncClient,
    db_transaction: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    """Registered user requests reset, gets raw token emailed (hashed in DB), resets password once, and logs in."""
    sent_emails: list[dict] = []

    async def fake_send_reset_email(to_email: str, user_name: str, token: str):
        sent_emails.append({"to_email": to_email, "user_name": user_name, "token": token})

    monkeypatch.setattr(login_router, "send_password_reset_email", fake_send_reset_email)

    user = await create_user(
        client,
        username="reset_user_01",
        email="reset_user_01@example.com",
        password="OldPassword123",
    )

    # 1. Request password reset
    forgot_res = await client.post(
        "/api/auth/forgot-password",
        json={"email": "reset_user_01@example.com"},
    )
    assert forgot_res.status_code == 200
    assert "If the email is registered" in forgot_res.json()["message"]
    assert len(sent_emails) == 1
    raw_token = sent_emails[0]["token"]

    # Verify DB stores SHA-256 hash (never plaintext)
    db_rows = (
        await db_transaction.execute(
            select(models.PasswordReset).where(models.PasswordReset.user_id == user["id"])
        )
    ).scalars().all()
    assert len(db_rows) == 1
    assert db_rows[0].token == hash_password_reset_token(raw_token)
    assert db_rows[0].token != raw_token
    assert db_rows[0].used_at is None

    # 2. Reset password with the raw token
    reset_res = await client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "password": "NewSecurePassword456"},
    )
    assert reset_res.status_code == 200
    assert reset_res.json()["message"] == "Password has been reset successfully."

    # 3. Old password fails, new password succeeds
    old_login = await client.post(
        "/api/auth/token",
        data={"username": "reset_user_01", "password": "OldPassword123"},
    )
    assert old_login.status_code == 401

    new_login = await login_user(client, username="reset_user_01", password="NewSecurePassword456")
    assert "access_token" in new_login

    # 4. Reusing the same token must fail (single-use)
    reuse_res = await client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "password": "AnotherPassword789"},
    )
    assert reuse_res.status_code == 400
    assert "Invalid or expired" in reuse_res.json()["detail"]


@pytest.mark.anyio
async def test_forgot_password_unknown_email_returns_generic_200(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
):
    """Unknown email returns 200 with generic message and sends no email."""
    sent_emails: list[dict] = []

    async def fake_send_reset_email(to_email: str, user_name: str, token: str):
        sent_emails.append({"to_email": to_email, "user_name": user_name, "token": token})

    monkeypatch.setattr(login_router, "send_password_reset_email", fake_send_reset_email)

    res = await client.post(
        "/api/auth/forgot-password",
        json={"email": "nonexistent@example.com"},
    )
    assert res.status_code == 200
    assert "If the email is registered" in res.json()["message"]
    assert len(sent_emails) == 0


@pytest.mark.anyio
async def test_forgot_password_invalidates_previous_token(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
):
    """Requesting a second reset invalidates the first unused token."""
    tokens: list[str] = []

    async def fake_send_reset_email(to_email: str, user_name: str, token: str):
        tokens.append(token)

    monkeypatch.setattr(login_router, "send_password_reset_email", fake_send_reset_email)

    await create_user(client, username="multi_reset_user", email="multi_reset@example.com")

    await client.post("/api/auth/forgot-password", json={"email": "multi_reset@example.com"})
    await client.post("/api/auth/forgot-password", json={"email": "multi_reset@example.com"})
    assert len(tokens) == 2

    # First token should now be rejected
    first_try = await client.post(
        "/api/auth/reset-password",
        json={"token": tokens[0], "password": "NewPassword123"},
    )
    assert first_try.status_code == 400

    # Second token still works
    second_try = await client.post(
        "/api/auth/reset-password",
        json={"token": tokens[1], "password": "NewPassword123"},
    )
    assert second_try.status_code == 200


@pytest.mark.anyio
async def test_reset_password_rejects_expired_and_invalid_tokens(
    client: AsyncClient,
    db_transaction: AsyncSession,
):
    """Expired or invalid tokens must return 400 Bad Request."""
    user = await create_user(client, username="expired_reset_user", email="expired_reset@example.com")

    raw_token = generate_password_reset_token()
    expired_entry = models.PasswordReset(
        user_id=user["id"],
        token=hash_password_reset_token(raw_token),
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    db_transaction.add(expired_entry)
    await db_transaction.commit()

    exp_res = await client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "password": "NewPassword123"},
    )
    assert exp_res.status_code == 400

    bad_res = await client.post(
        "/api/auth/reset-password",
        json={"token": "completely-invalid-token", "password": "NewPassword123"},
    )
    assert bad_res.status_code == 400
