import hmac
import json
from datetime import datetime, timedelta, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, func
from fastapi import HTTPException, status

from app.models.user import User
from app.models.solve import Solve
from app.schemas.auth import (
    RegisterRequest,
    LoginRequest,
    TokenResponse,
    MfaVerifyRequest,
    MfaSetupResponse,
    MfaEnableRequest,
    MfaEnableResponse,
    MfaDisableRequest,
    MfaDisableResponse,
)
from app.schemas.user import (
    UserProfile,
    UserUpdate,
    parse_skills_json,
    validate_avatar_url,
    validate_profile_url,
    normalize_skills,
)
from app.services.security import (
    hash_password,
    verify_password,
    create_access_token,
    decode_token,
)
from app.services.totp import (
    generate_totp_secret,
    build_otpauth_uri,
    verify_totp,
    generate_backup_codes,
    hash_backup_code,
)


def _consume_backup_code(user: User, code: str) -> bool:
    """Check `code` against stored SHA-256 backup code hashes; consume on match."""
    if not user.mfa_backup_codes or not code:
        return False
    try:
        stored_hashes = json.loads(user.mfa_backup_codes)
    except (ValueError, TypeError):
        return False
    if not isinstance(stored_hashes, list) or not stored_hashes:
        return False

    candidate_hash = hash_backup_code(code)
    matched_idx = -1
    for idx, stored in enumerate(stored_hashes):
        if isinstance(stored, str) and hmac.compare_digest(candidate_hash, stored):
            matched_idx = idx
    if matched_idx == -1:
        return False

    remaining = [h for i, h in enumerate(stored_hashes) if i != matched_idx]
    user.mfa_backup_codes = json.dumps(remaining)
    return True


def _verify_mfa_or_backup(user: User, code: str) -> bool:
    if user.mfa_secret and verify_totp(user.mfa_secret, code):
        return True
    return _consume_backup_code(user, code)


class AuthService:
    @staticmethod
    def to_user_profile(user: User, solves_count: int = 0) -> UserProfile:
        return UserProfile(
            id=user.id,
            username=user.username,
            email=user.email,
            nationality=user.nationality,
            role=user.role,
            score=user.score,
            created_at=user.created_at,
            last_connected_at=user.last_connected_at,
            is_active=user.is_active,
            solves_count=solves_count,
            mfa_enabled=bool(user.mfa_enabled),
            full_name=user.full_name,
            headline=user.headline,
            bio=user.bio,
            avatar_url=user.avatar_url,
            skills=parse_skills_json(user.skills),
            github_url=user.github_url,
            linkedin_url=user.linkedin_url,
            website_url=user.website_url,
        )

    @staticmethod
    async def register_user(db: AsyncSession, req: RegisterRequest) -> User:
        # Check if username or email already exists
        query = select(User).where(or_(User.username == req.username, User.email == req.email))
        result = await db.execute(query)
        existing_user = result.scalar_one_or_none()

        if existing_user:
            if existing_user.username == req.username:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Username is already registered.",
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email is already registered.",
            )

        # Assign "admin" to the first user, and "user" to everyone else
        count_query = select(func.count()).select_from(User)
        count_res = await db.execute(count_query)
        user_count = count_res.scalar() or 0
        role = "admin" if user_count == 0 else "user"

        new_user = User(
            username=req.username,
            email=req.email,
            hashed_password=hash_password(req.password),
            nationality=req.nationality.upper(),
            role=role,
            score=0,
            is_active=True,
            mfa_enabled=False,
            created_at=datetime.now(timezone.utc),
            last_connected_at=datetime.now(timezone.utc),
        )
        db.add(new_user)
        await db.commit()
        await db.refresh(new_user)
        return new_user

    @staticmethod
    async def authenticate_user(db: AsyncSession, req: LoginRequest) -> TokenResponse:
        query = select(User).where(
            or_(User.username == req.username_or_email, User.email == req.username_or_email)
        )
        result = await db.execute(query)
        user = result.scalar_one_or_none()

        if not user or not verify_password(req.password, user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials.",
                headers={"WWW-Authenticate": "Bearer"},
            )

        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is deactivated.",
            )

        if user.mfa_enabled:
            mfa_token = create_access_token(
                subject=user.id,
                expires_delta=timedelta(minutes=5),
                scope="mfa_challenge",
            )
            return TokenResponse(
                access_token=None,
                token_type="mfa_challenge",
                user=None,
                mfa_required=True,
                mfa_token=mfa_token,
            )

        # Update last connected timestamp
        user.last_connected_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(user)

        user_profile = await AuthService.get_user_profile(db, user)
        access_token = create_access_token(subject=user.id, scope="access")
        return TokenResponse(
            access_token=access_token,
            token_type="bearer",
            user=user_profile,
            mfa_required=False,
            mfa_token=None,
        )

    @staticmethod
    async def verify_mfa_login(db: AsyncSession, req: MfaVerifyRequest) -> TokenResponse:
        user_id = decode_token(req.mfa_token, expected_scope="mfa_challenge")
        if not user_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired MFA challenge token.",
                headers={"WWW-Authenticate": "Bearer"},
            )

        result = await db.execute(
            select(User).where(User.id == user_id, User.is_active == True)
        )
        user = result.scalar_one_or_none()
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found or account is deactivated.",
            )

        if not user.mfa_enabled or not user.mfa_secret:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="MFA is not enabled for this account.",
            )

        if not _verify_mfa_or_backup(user, req.code):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid MFA verification code.",
            )

        user.last_connected_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(user)

        user_profile = await AuthService.get_user_profile(db, user)
        access_token = create_access_token(subject=user.id, scope="access")
        return TokenResponse(
            access_token=access_token,
            token_type="bearer",
            user=user_profile,
            mfa_required=False,
            mfa_token=None,
        )

    @staticmethod
    async def setup_mfa(db: AsyncSession, user: User) -> MfaSetupResponse:
        secret = generate_totp_secret()
        user.mfa_pending_secret = secret
        await db.commit()
        await db.refresh(user)
        otpauth_uri = build_otpauth_uri(user.username, secret, issuer="EclipSec CTF")
        return MfaSetupResponse(secret=secret, otpauth_uri=otpauth_uri)

    @staticmethod
    async def enable_mfa(db: AsyncSession, user: User, req: MfaEnableRequest) -> MfaEnableResponse:
        if not user.mfa_pending_secret:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No pending MFA setup found. Call setup first.",
            )

        if not verify_totp(user.mfa_pending_secret, req.code):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid TOTP verification code.",
            )

        backup_codes = generate_backup_codes(8)
        user.mfa_secret = user.mfa_pending_secret
        user.mfa_pending_secret = None
        user.mfa_enabled = True
        user.mfa_backup_codes = json.dumps([hash_backup_code(c) for c in backup_codes])
        await db.commit()
        await db.refresh(user)
        return MfaEnableResponse(mfa_enabled=True, backup_codes=backup_codes)

    @staticmethod
    async def disable_mfa(db: AsyncSession, user: User, req: MfaDisableRequest) -> MfaDisableResponse:
        if not verify_password(req.password, user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current password does not match.",
            )

        if not user.mfa_enabled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="MFA is not enabled.",
            )

        if req.code and req.code.strip():
            if not _verify_mfa_or_backup(user, req.code):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid MFA verification code.",
                )

        user.mfa_enabled = False
        user.mfa_secret = None
        user.mfa_pending_secret = None
        user.mfa_backup_codes = None
        await db.commit()
        await db.refresh(user)
        return MfaDisableResponse(mfa_enabled=False)

    @staticmethod
    async def get_user_profile(db: AsyncSession, user: User) -> UserProfile:
        solves_count_query = select(func.count()).select_from(Solve).where(Solve.user_id == user.id)
        solves_res = await db.execute(solves_count_query)
        solves_count = solves_res.scalar() or 0
        return AuthService.to_user_profile(user, solves_count=solves_count)

    @staticmethod
    async def update_profile(db: AsyncSession, user: User, req: UserUpdate) -> UserProfile:
        fields = req.model_fields_set

        if "nationality" in fields and req.nationality:
            user.nationality = req.nationality.strip().upper()

        if "full_name" in fields:
            user.full_name = (req.full_name or "").strip()[:100] or None

        if "headline" in fields:
            user.headline = (req.headline or "").strip()[:120] or None

        if "bio" in fields:
            user.bio = (req.bio or "").strip()[:2000] or None

        if "avatar_url" in fields:
            try:
                user.avatar_url = validate_avatar_url(req.avatar_url)
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

        if "skills" in fields:
            user.skills = json.dumps(normalize_skills(req.skills) or [])

        for url_field in ("github_url", "linkedin_url", "website_url"):
            if url_field in fields:
                try:
                    setattr(user, url_field, validate_profile_url(getattr(req, url_field)))
                except ValueError as exc:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

        if req.new_password:
            if not req.current_password or not verify_password(req.current_password, user.hashed_password):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Current password does not match.",
                )
            user.hashed_password = hash_password(req.new_password)

        await db.commit()
        await db.refresh(user)
        return await AuthService.get_user_profile(db, user)
