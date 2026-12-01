import base64
import time
import pytest
from httpx import AsyncClient
from jose import jwt
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from app import database as database_module
from app.config import settings
from app.database import _missing_columns, run_lightweight_migrations
from app.models.challenge import Challenge
from app.models.solve import Solve
from app.models.user import User
from app.services.security import create_access_token, decode_token
from app.services.totp import (
    _decode_base32_secret,
    _hotp,
    build_otpauth_uri,
    generate_backup_codes,
    generate_totp_secret,
    hash_backup_code,
    verify_totp,
)
from seed import seed


def current_totp(secret: str, offset_steps: int = 0) -> str:
    counter = int(time.time()) // 30 + offset_steps
    return _hotp(_decode_base32_secret(secret), counter)


# ─────────────────────────────────────────────────────────────────────────────
# 1. 4-hour JWT & Scope Security
# ─────────────────────────────────────────────────────────────────────────────

def test_access_token_four_hour_expiration_and_scope():
    assert settings.ACCESS_TOKEN_EXPIRE_MINUTES == 240

    token = create_access_token(subject="user-123")
    payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    assert payload["sub"] == "user-123"
    assert payload["scope"] == "access"
    assert 14390 <= (payload["exp"] - payload["iat"]) <= 14410

    assert decode_token(token, expected_scope="access") == "user-123"
    assert decode_token(token, expected_scope="mfa_challenge") is None

    mfa_token = create_access_token(subject="user-123", scope="mfa_challenge")
    assert decode_token(mfa_token, expected_scope="mfa_challenge") == "user-123"
    assert decode_token(mfa_token, expected_scope="access") is None


@pytest.mark.asyncio
async def test_mfa_challenge_token_rejected_on_protected_endpoints(
    client: AsyncClient, regular_user: User
):
    mfa_token = create_access_token(subject=regular_user.id, scope="mfa_challenge")
    headers = {"Authorization": f"Bearer {mfa_token}"}

    me_resp = await client.get("/api/v1/auth/me", headers=headers)
    assert me_resp.status_code == 401

    put_resp = await client.put("/api/v1/auth/me", json={"headline": "Hacked"}, headers=headers)
    assert put_resp.status_code == 401

    academy_resp = await client.post(
        "/api/ctf-academy",
        json={"action": "update_profile", "headline": "Hacked"},
        headers=headers,
    )
    assert academy_resp.status_code == 401


# ─────────────────────────────────────────────────────────────────────────────
# 2. TOTP Service Unit Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_totp_service_rfc6238_and_backup_codes():
    secret = generate_totp_secret()
    assert len(secret) == 32

    uri = build_otpauth_uri("neo", secret, issuer="EclipSec CTF")
    assert uri.startswith("otpauth://totp/EclipSec%20CTF:neo?")
    assert f"secret={secret}" in uri
    assert "digits=6" in uri
    assert "period=30" in uri

    fixed_ts = 1_700_000_000
    code_now = _hotp(_decode_base32_secret(secret), fixed_ts // 30)
    code_prev = _hotp(_decode_base32_secret(secret), fixed_ts // 30 - 1)
    code_old = _hotp(_decode_base32_secret(secret), fixed_ts // 30 - 3)

    assert verify_totp(secret, code_now, window=1, for_time=fixed_ts) is True
    assert verify_totp(secret, code_prev, window=1, for_time=fixed_ts) is True
    assert verify_totp(secret, code_old, window=1, for_time=fixed_ts) is False
    assert verify_totp(secret, "abcdef", window=1, for_time=fixed_ts) is False

    codes = generate_backup_codes(8)
    assert len(codes) == 8
    assert len(set(codes)) == 8
    assert hash_backup_code(codes[0]) == hash_backup_code(codes[0].replace("-", "").lower())


# ─────────────────────────────────────────────────────────────────────────────
# 3. Full MFA Flow (/api/v1/auth & /api/ctf-academy)
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_mfa_full_lifecycle_rest_api(
    client: AsyncClient, regular_user: User, user_token: str
):
    auth_headers = {"Authorization": f"Bearer {user_token}"}

    # Setup MFA
    setup_resp = await client.post("/api/v1/auth/mfa/setup", headers=auth_headers)
    assert setup_resp.status_code == 200
    secret = setup_resp.json()["secret"]
    assert setup_resp.json()["otpauth_uri"].startswith("otpauth://totp/")

    # Enable with wrong code fails
    bad_enable = await client.post(
        "/api/v1/auth/mfa/enable", json={"code": "000000"}, headers=auth_headers
    )
    if current_totp(secret) != "000000":
        assert bad_enable.status_code == 400

    # Enable with valid TOTP code succeeds
    enable_resp = await client.post(
        "/api/v1/auth/mfa/enable",
        json={"code": current_totp(secret)},
        headers=auth_headers,
    )
    assert enable_resp.status_code == 200
    enable_data = enable_resp.json()
    assert enable_data["mfa_enabled"] is True
    backup_codes = enable_data["backup_codes"]
    assert len(backup_codes) == 8

    # Login now requires MFA challenge
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"username_or_email": regular_user.username, "password": "playerpass123"},
    )
    assert login_resp.status_code == 200
    login_data = login_resp.json()
    assert login_data["mfa_required"] is True
    assert login_data["access_token"] is None
    assert login_data["token_type"] == "mfa_challenge"
    assert login_data["user"] is None
    mfa_token = login_data["mfa_token"]
    assert mfa_token

    # mfa_token must NOT work on /auth/me
    rejected_me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {mfa_token}"}
    )
    assert rejected_me.status_code == 401

    # Verify with TOTP code
    verify_resp = await client.post(
        "/api/v1/auth/mfa/verify",
        json={"mfa_token": mfa_token, "code": current_totp(secret)},
    )
    assert verify_resp.status_code == 200
    verified = verify_resp.json()
    assert verified["mfa_required"] is False
    assert verified["access_token"]
    assert verified["user"]["mfa_enabled"] is True

    # Verify with single-use backup code
    backup_verify = await client.post(
        "/api/v1/auth/mfa/verify",
        json={"mfa_token": mfa_token, "code": backup_codes[0]},
    )
    assert backup_verify.status_code == 200
    assert backup_verify.json()["access_token"]

    # Reusing the same backup code fails
    reuse_verify = await client.post(
        "/api/v1/auth/mfa/verify",
        json={"mfa_token": mfa_token, "code": backup_codes[0]},
    )
    assert reuse_verify.status_code == 401

    # Disable MFA with wrong password fails
    bad_disable = await client.post(
        "/api/v1/auth/mfa/disable",
        json={"password": "wrongpassword"},
        headers=auth_headers,
    )
    assert bad_disable.status_code == 400

    # Disable MFA with valid password & TOTP succeeds
    disable_resp = await client.post(
        "/api/v1/auth/mfa/disable",
        json={"password": "playerpass123", "code": current_totp(secret)},
        headers=auth_headers,
    )
    assert disable_resp.status_code == 200
    assert disable_resp.json()["mfa_enabled"] is False

    # Login now returns bearer token directly
    direct_login = await client.post(
        "/api/v1/auth/login",
        json={"username_or_email": regular_user.username, "password": "playerpass123"},
    )
    assert direct_login.status_code == 200
    assert direct_login.json()["mfa_required"] is False
    assert direct_login.json()["access_token"]


@pytest.mark.asyncio
async def test_mfa_and_profile_via_ctf_academy_endpoint(
    client: AsyncClient, regular_user: User, user_token: str
):
    headers = {"Authorization": f"Bearer {user_token}"}

    # mfa_setup
    setup_r = await client.post(
        "/api/ctf-academy", json={"action": "mfa_setup"}, headers=headers
    )
    assert setup_r.status_code == 200
    secret = setup_r.json()["secret"]

    # mfa_enable
    enable_r = await client.post(
        "/api/ctf-academy",
        json={"action": "mfa_enable", "code": current_totp(secret)},
        headers=headers,
    )
    assert enable_r.status_code == 200
    assert len(enable_r.json()["backupCodes"]) == 8
    assert enable_r.json()["data"]["currentUser"]["mfaEnabled"] is True

    # login triggers MFA challenge
    login_r = await client.post(
        "/api/ctf-academy",
        json={"action": "login", "username": regular_user.username, "password": "playerpass123"},
    )
    assert login_r.status_code == 200
    assert login_r.json()["mfaRequired"] is True
    mfa_token = login_r.json()["mfaToken"]

    # verify_mfa
    verify_r = await client.post(
        "/api/ctf-academy",
        json={"action": "verify_mfa", "mfaToken": mfa_token, "code": current_totp(secret)},
    )
    assert verify_r.status_code == 200
    assert verify_r.json()["token"]
    assert verify_r.json()["data"]["currentUser"]["mfaEnabled"] is True

    # update_profile via ctf-academy
    upd_r = await client.post(
        "/api/ctf-academy",
        json={
            "action": "update_profile",
            "full_name": "Neo Anderson",
            "headline": "Red Team Operator",
            "bio": "Web & Pwn researcher",
            "skills": ["Web", "Pwn", "Crypto"],
            "github_url": "https://github.com/neo",
            "avatar_url": "https://example.com/avatar.png",
        },
        headers=headers,
    )
    assert upd_r.status_code == 200
    cu = upd_r.json()["data"]["currentUser"]
    assert cu["fullName"] == "Neo Anderson"
    assert cu["headline"] == "Red Team Operator"
    assert cu["skills"] == ["Web", "Pwn", "Crypto"]
    assert cu["avatarUrl"] == "https://example.com/avatar.png"

    # mfa_disable
    dis_r = await client.post(
        "/api/ctf-academy",
        json={"action": "mfa_disable", "password": "playerpass123"},
        headers=headers,
    )
    assert dis_r.status_code == 200
    assert dis_r.json()["data"]["currentUser"]["mfaEnabled"] is False


# ─────────────────────────────────────────────────────────────────────────────
# 4. Extended Profile Fields, Avatar Validation & Badges
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_profile_update_avatar_validation_and_detail_metrics(
    client: AsyncClient,
    db_session: AsyncSession,
    regular_user: User,
    user_token: str,
    sample_challenge: Challenge,
):
    headers = {"Authorization": f"Bearer {user_token}"}

    # Valid base64 PNG data URI
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
    data_uri = f"data:image/png;base64,{png_b64}"

    ok_resp = await client.put(
        "/api/v1/auth/me",
        json={
            "nationality": "AR",
            "full_name": "Ada Lovelace",
            "headline": "Exploit Developer",
            "bio": "Breaking binaries since 1843.",
            "avatar_url": data_uri,
            "skills": ["Reverse Engineering", "Pwn", "Web"],
            "github_url": "https://github.com/ada",
            "linkedin_url": "https://linkedin.com/in/ada",
            "website_url": "https://ada.sec",
        },
        headers=headers,
    )
    assert ok_resp.status_code == 200
    prof = ok_resp.json()
    assert prof["full_name"] == "Ada Lovelace"
    assert prof["avatar_url"] == data_uri
    assert prof["skills"] == ["Reverse Engineering", "Pwn", "Web"]

    # Reject dangerous or oversized avatar URLs
    for bad_avatar in [
        "javascript:alert(1)",
        "http://insecure.example.com/a.png",
        "data:text/html;base64,PHNjcmlwdD4=",
        "https://example.com/" + ("a" * 250_005),
    ]:
        bad_resp = await client.put(
            "/api/v1/auth/me", json={"avatar_url": bad_avatar}, headers=headers
        )
        assert bad_resp.status_code == 422

    # Solve a challenge and check UserProfileDetail metrics & badges
    db_session.add(
        Solve(
            user_id=regular_user.id,
            challenge_id=sample_challenge.id,
            points_awarded=sample_challenge.points,
        )
    )
    regular_user.score += sample_challenge.points
    await db_session.commit()

    detail_resp = await client.get(f"/api/v1/users/{regular_user.username}/profile")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["full_name"] == "Ada Lovelace"
    assert detail["headline"] == "Exploit Developer"
    assert detail["avatar_url"] == data_uri
    assert detail["next_rank_name"] == "Hacker"
    assert detail["next_rank_points"] == 500
    assert detail["total_challenges"] == 1
    assert detail["solves_by_category"][0]["points"] == sample_challenge.points
    badge_ids = {b["id"] for b in detail["badges"]}
    assert "first_blood" in badge_ids
    assert "operator_profile" in badge_ids


# ─────────────────────────────────────────────────────────────────────────────
# 5. Idempotent Seeding of All 20 Local Challenges
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_seed_20_local_challenges_idempotent(db_session: AsyncSession):
    await seed(db=db_session)
    await seed(db=db_session)

    res = await db_session.execute(select(Challenge))
    all_challenges = res.scalars().all()
    local = [c for c in all_challenges if c.repository == "ElRetrillo/retos_ctf"]

    assert len(local) == 20
    # Ensure no duplicates from second seed run
    assert len({c.slug for c in all_challenges}) == len(all_challenges)

    by_category: dict[str, list[Challenge]] = {}
    for ch in local:
        by_category.setdefault(ch.category, []).append(ch)
        assert ch.path
        assert ch.flag.startswith("EclipSec{")

    assert set(by_category.keys()) == {"web", "crypto", "forensics", "pwn", "misc"}
    for cat, items in by_category.items():
        assert len(items) == 4, f"Expected 4 local challenges in {cat}, got {len(items)}"


# ─────────────────────────────────────────────────────────────────────────────
# 6. Lightweight User Migration Idempotency
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_lightweight_migration_adds_missing_user_columns(monkeypatch):
    iso_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(database_module, "engine", iso_engine)

    async with iso_engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE users (
                    id VARCHAR(36) PRIMARY KEY,
                    username VARCHAR(50) NOT NULL,
                    email VARCHAR(100) NOT NULL,
                    hashed_password VARCHAR(255) NOT NULL,
                    role VARCHAR(20) NOT NULL,
                    nationality VARCHAR(10) NOT NULL,
                    score INTEGER NOT NULL,
                    created_at TIMESTAMP NOT NULL,
                    last_connected_at TIMESTAMP NOT NULL,
                    is_active BOOLEAN NOT NULL
                )
                """
            )
        )
        await conn.execute(
            text(
                """
                INSERT INTO users (id, username, email, hashed_password, role, nationality, score, created_at, last_connected_at, is_active)
                VALUES ('u1', 'legacy', 'legacy@test.com', 'hash', 'user', 'CL', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)
                """
            )
        )

    await run_lightweight_migrations()
    # Second call must remain idempotent
    await run_lightweight_migrations()

    wanted = {
        "mfa_enabled",
        "mfa_secret",
        "mfa_pending_secret",
        "mfa_backup_codes",
        "full_name",
        "headline",
        "bio",
        "avatar_url",
        "skills",
        "github_url",
        "linkedin_url",
        "website_url",
    }
    async with iso_engine.begin() as conn:
        missing_after = await conn.run_sync(_missing_columns, "users", wanted)
        assert missing_after == set()

        row = (await conn.execute(text("SELECT mfa_enabled FROM users WHERE id = 'u1'"))).first()
        assert row is not None and bool(row[0]) is False

    await iso_engine.dispose()
