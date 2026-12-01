"""
Adapter endpoint: POST /api/ctf-academy

Implements the action-based contract consumed by the EclipSec frontend.

Request:  { action: str, username?, password?, challengeId?, flag?, ... }
Response: { ok: bool, message: str, token?: str, data?: CtfAcademyData }
"""

from datetime import datetime, timezone
from typing import Any, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.solve import Solve
from app.models.user import User
from app.schemas.auth import (
    LoginRequest,
    RegisterRequest,
    MfaVerifyRequest,
    MfaEnableRequest,
    MfaDisableRequest,
)
from app.schemas.user import UserUpdate, parse_skills_json
from app.services.auth_service import AuthService
from app.services.challenge_service import ChallengeService
from app.services.user_service import UserService
from app.services.security import decode_token, create_access_token

router = APIRouter(tags=["CTF Academy"])


# ─────────────────────────────────────────────────────────────────────────────
# Pydantic request model
# ─────────────────────────────────────────────────────────────────────────────

class CtfAcademyRequest(BaseModel):
    action: str = Field(..., description="Action: login | verify_mfa | mfa_setup | mfa_enable | mfa_disable | register | logout | state | complete | update_profile")
    username: Optional[str] = None
    password: Optional[str] = None
    challengeId: Optional[str] = None
    flag: Optional[str] = None
    mfaToken: Optional[str] = None
    mfa_token: Optional[str] = None
    code: Optional[str] = None
    full_name: Optional[str] = None
    fullName: Optional[str] = None
    headline: Optional[str] = None
    bio: Optional[str] = None
    avatar_url: Optional[str] = None
    avatarUrl: Optional[str] = None
    nationality: Optional[str] = None
    skills: Optional[Union[list[str], str]] = None
    github_url: Optional[str] = None
    githubUrl: Optional[str] = None
    linkedin_url: Optional[str] = None
    linkedinUrl: Optional[str] = None
    website_url: Optional[str] = None
    websiteUrl: Optional[str] = None
    current_password: Optional[str] = None
    currentPassword: Optional[str] = None
    new_password: Optional[str] = None
    newPassword: Optional[str] = None


# ─────────────────────────────────────────────────────────────────────────────
# Response helpers
# ─────────────────────────────────────────────────────────────────────────────

def ok_resp(message: str, token: Optional[str] = None, data: Optional[Any] = None) -> dict:
    payload: dict = {"ok": True, "message": message}
    if token is not None:
        payload["token"] = token
    if data is not None:
        payload["data"] = data
    return payload


def err_resp(message: str) -> dict:
    return {"ok": False, "message": message}


def r(status_code: int, body: dict) -> JSONResponse:
    """Shorthand to avoid arg-order mistakes with JSONResponse."""
    return JSONResponse(status_code=status_code, content=body)


# ─────────────────────────────────────────────────────────────────────────────
# Academy state builder
# ─────────────────────────────────────────────────────────────────────────────

async def build_academy_state(db: AsyncSession, user: Optional[User]) -> dict:
    """Build the CtfAcademyData envelope the EclipSec frontend expects."""

    # Leaderboard: top 50 active players, score desc then join date asc
    lb_result = await db.execute(
        select(User.username, User.score, User.created_at)
        .where(User.is_active.is_(True), User.role == "user")
        .order_by(User.score.desc(), User.created_at.asc())
        .limit(50)
    )
    leaderboard = [
        {
            "username": row.username,
            "score": row.score,
            "durationMs": 0,
            "completedAt": int(row.created_at.timestamp() * 1000),
        }
        for row in lb_result.all()
    ]

    # Participant count
    count_res = await db.execute(
        select(func.count())
        .select_from(User)
        .where(User.is_active.is_(True), User.role == "user")
    )
    participants: int = count_res.scalar() or 0

    current_user_data = None
    session_data = None

    if user:
        solves_res = await db.execute(
            select(Solve.challenge_id, Solve.solved_at)
            .where(Solve.user_id == user.id)
            .order_by(Solve.solved_at.asc())
        )
        solves = solves_res.all()
        completed_ids = [str(s.challenge_id) for s in solves]
        completion_times = {str(s.challenge_id): int(s.solved_at.timestamp() * 1000) for s in solves}

        metrics = await UserService.get_user_profile_metrics(db, user)
        total_challenges: int = metrics["total_challenges"]
        completed_at_ts = None
        if total_challenges > 0 and len(completed_ids) >= total_challenges and solves:
            completed_at_ts = int(solves[-1].solved_at.timestamp() * 1000)

        global_rank = metrics["global_rank"]
        rank_name = metrics["rank_name"]
        next_rank_name = metrics["next_rank_name"]
        next_rank_points = metrics["next_rank_points"]
        skills = parse_skills_json(user.skills)
        solves_by_category = [item.model_dump() for item in metrics["solves_by_category"]]
        recent_solves = [
            {
                "challenge_title": item.challenge_title,
                "challengeTitle": item.challenge_title,
                "category": item.category,
                "difficulty": item.difficulty,
                "points_awarded": item.points_awarded,
                "pointsAwarded": item.points_awarded,
                "solved_at": int(item.solved_at.timestamp() * 1000),
                "solvedAt": int(item.solved_at.timestamp() * 1000),
            }
            for item in metrics["recent_solves"]
        ]
        badges = [item.model_dump() for item in metrics["badges"]]
        created_ms = int(user.created_at.timestamp() * 1000)
        last_conn_ms = int(user.last_connected_at.timestamp() * 1000)

        current_user_data = {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "role": user.role,
            "nationality": user.nationality,
            "score": user.score,
            "mfaEnabled": bool(user.mfa_enabled),
            "mfa_enabled": bool(user.mfa_enabled),
            "fullName": user.full_name,
            "full_name": user.full_name,
            "headline": user.headline,
            "bio": user.bio,
            "avatarUrl": user.avatar_url,
            "avatar_url": user.avatar_url,
            "skills": skills,
            "githubUrl": user.github_url,
            "github_url": user.github_url,
            "linkedinUrl": user.linkedin_url,
            "linkedin_url": user.linkedin_url,
            "websiteUrl": user.website_url,
            "website_url": user.website_url,
            "rankName": rank_name,
            "rank_name": rank_name,
            "nextRankName": next_rank_name,
            "next_rank_name": next_rank_name,
            "nextRankPoints": next_rank_points,
            "next_rank_points": next_rank_points,
            "totalChallenges": total_challenges,
            "total_challenges": total_challenges,
            "globalRank": global_rank,
            "global_rank": global_rank,
            "createdAt": created_ms,
            "created_at": created_ms,
            "lastConnectedAt": last_conn_ms,
            "last_connected_at": last_conn_ms,
            "startedAt": created_ms,
            "completedChallengeIds": completed_ids,
            "completionTimes": completion_times,
            "solvesCount": len(completed_ids),
            "solves_count": len(completed_ids),
            "solvesByCategory": solves_by_category,
            "solves_by_category": solves_by_category,
            "recentSolves": recent_solves,
            "recent_solves": recent_solves,
            "badges": badges,
            **({"completedAt": completed_at_ts} if completed_at_ts else {}),
        }
        session_data = {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "role": user.role,
            "nationality": user.nationality,
            "score": user.score,
            "mfaEnabled": bool(user.mfa_enabled),
            "mfa_enabled": bool(user.mfa_enabled),
            "avatarUrl": user.avatar_url,
            "avatar_url": user.avatar_url,
            "isLoggedIn": True,
            "is_logged_in": True,
            "user": current_user_data,
        }

    return {
        "session": session_data,
        "currentUser": current_user_data,
        "leaderboard": leaderboard,
        "participants": participants,
    }


def extract_bearer_token(request: Request) -> Optional[str]:
    auth = request.headers.get("Authorization", "")
    return auth[7:] if auth.startswith("Bearer ") else None


async def get_user_from_token(token: str, db: AsyncSession) -> Optional[User]:
    user_id = decode_token(token, expected_scope="access")
    if not user_id:
        return None
    result = await db.execute(
        select(User).where(User.id == user_id, User.is_active.is_(True))
    )
    user = result.scalar_one_or_none()
    if user:
        user.last_connected_at = datetime.now(timezone.utc)
        await db.commit()
    return user


def _build_user_update(body: CtfAcademyRequest) -> UserUpdate:
    fields = body.model_fields_set
    kwargs: dict[str, Any] = {}

    alias_pairs = [
        ("full_name", "fullName"),
        ("avatar_url", "avatarUrl"),
        ("github_url", "githubUrl"),
        ("linkedin_url", "linkedinUrl"),
        ("website_url", "websiteUrl"),
        ("current_password", "currentPassword"),
        ("new_password", "newPassword"),
    ]
    for snake, camel in alias_pairs:
        if snake in fields:
            kwargs[snake] = getattr(body, snake)
        elif camel in fields:
            kwargs[snake] = getattr(body, camel)

    for plain in ("nationality", "headline", "bio", "skills"):
        if plain in fields:
            kwargs[plain] = getattr(body, plain)

    return UserUpdate(**kwargs)


# ─────────────────────────────────────────────────────────────────────────────
# Main handler
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/api/ctf-academy")
async def ctf_academy_handler(
    body: CtfAcademyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    action = body.action.strip().lower()
    token = extract_bearer_token(request)

    # ── register ──────────────────────────────────────────────────────────────
    if action == "register":
        username = (body.username or "").strip()
        password = body.password or ""

        if len(username) < 3:
            return r(400, err_resp("El usuario debe tener al menos 3 caracteres."))
        if len(password) < 4:
            return r(400, err_resp("La contraseña debe tener al menos 4 caracteres."))

        req = RegisterRequest(
            username=username,
            email=f"{username}@ctf.eclipsec.cl",
            password=password,
            nationality="CL",
        )
        try:
            user = await AuthService.register_user(db, req)
        except Exception as exc:
            msg = str(exc).lower()
            if any(k in msg for k in ("already", "exist", "registered")):
                return r(409, err_resp("Ese usuario ya existe."))
            return r(500, err_resp("Error interno al registrar."))

        new_token = create_access_token(subject=user.id, scope="access")
        data = await build_academy_state(db, user)
        return r(200, ok_resp("Usuario creado. ¡Bienvenido a la Academia!", token=new_token, data=data))

    # ── login ─────────────────────────────────────────────────────────────────
    if action == "login":
        username = (body.username or "").strip()
        password = body.password or ""

        if not username or not password:
            return r(400, err_resp("Usuario y contraseña son requeridos."))

        try:
            token_resp = await AuthService.authenticate_user(
                db, LoginRequest(username_or_email=username, password=password)
            )
        except Exception as exc:
            msg = str(exc).lower()
            if "deactivated" in msg or "403" in msg:
                return r(403, err_resp("Tu cuenta está suspendida."))
            return r(401, err_resp("Usuario o contraseña incorrectos."))

        if token_resp.mfa_required:
            return r(
                200,
                {
                    "ok": True,
                    "message": "Se requiere código MFA.",
                    "mfaRequired": True,
                    "mfaToken": token_resp.mfa_token,
                },
            )

        user_id = decode_token(token_resp.access_token or "", expected_scope="access")
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        data = await build_academy_state(db, user)
        return r(200, ok_resp("Sesión iniciada.", token=token_resp.access_token, data=data))

    # ── verify_mfa ────────────────────────────────────────────────────────────
    if action == "verify_mfa":
        mfa_token = (body.mfaToken or body.mfa_token or "").strip()
        code = (body.code or "").strip()
        if not mfa_token or not code:
            return r(400, err_resp("Token MFA y código son requeridos."))

        try:
            token_resp = await AuthService.verify_mfa_login(
                db, MfaVerifyRequest(mfa_token=mfa_token, code=code)
            )
        except HTTPException as exc:
            return r(exc.status_code, err_resp(str(exc.detail)))

        user_id = decode_token(token_resp.access_token or "", expected_scope="access")
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        data = await build_academy_state(db, user)
        return r(200, ok_resp("Sesión iniciada con MFA.", token=token_resp.access_token, data=data))

    # ── mfa_setup ─────────────────────────────────────────────────────────────
    if action == "mfa_setup":
        user = await get_user_from_token(token, db) if token else None
        if not user:
            return r(401, err_resp("Debes iniciar sesión."))

        setup_resp = await AuthService.setup_mfa(db, user)
        return r(
            200,
            {
                "ok": True,
                "message": "Secreto MFA generado.",
                "secret": setup_resp.secret,
                "otpauthUri": setup_resp.otpauth_uri,
                "otpauth_uri": setup_resp.otpauth_uri,
            },
        )

    # ── mfa_enable ────────────────────────────────────────────────────────────
    if action == "mfa_enable":
        user = await get_user_from_token(token, db) if token else None
        if not user:
            return r(401, err_resp("Debes iniciar sesión."))

        code = (body.code or "").strip()
        if not code:
            return r(400, err_resp("Código TOTP requerido."))

        try:
            enable_resp = await AuthService.enable_mfa(db, user, MfaEnableRequest(code=code))
        except HTTPException as exc:
            return r(exc.status_code, err_resp(str(exc.detail)))

        data = await build_academy_state(db, user)
        return r(
            200,
            {
                "ok": True,
                "message": "MFA activado.",
                "backupCodes": enable_resp.backup_codes,
                "backup_codes": enable_resp.backup_codes,
                "data": data,
            },
        )

    # ── mfa_disable ───────────────────────────────────────────────────────────
    if action == "mfa_disable":
        user = await get_user_from_token(token, db) if token else None
        if not user:
            return r(401, err_resp("Debes iniciar sesión."))

        password = body.password or ""
        if not password:
            return r(400, err_resp("Contraseña actual requerida."))

        code = body.code.strip() if body.code else None
        try:
            await AuthService.disable_mfa(db, user, MfaDisableRequest(password=password, code=code))
        except HTTPException as exc:
            return r(exc.status_code, err_resp(str(exc.detail)))

        data = await build_academy_state(db, user)
        return r(200, ok_resp("MFA desactivado.", data=data))

    # ── update_profile ────────────────────────────────────────────────────────
    if action == "update_profile":
        user = await get_user_from_token(token, db) if token else None
        if not user:
            return r(401, err_resp("Debes iniciar sesión."))

        try:
            update_req = _build_user_update(body)
            await AuthService.update_profile(db, user, update_req)
        except ValidationError as exc:
            first_msg = exc.errors()[0].get("msg", "Datos inválidos.") if exc.errors() else "Datos inválidos."
            return r(400, err_resp(first_msg))
        except HTTPException as exc:
            return r(exc.status_code, err_resp(str(exc.detail)))

        data = await build_academy_state(db, user)
        return r(200, ok_resp("Perfil actualizado.", data=data))

    # ── logout ────────────────────────────────────────────────────────────────
    if action == "logout":
        return r(200, ok_resp("Sesión cerrada."))

    # ── state ─────────────────────────────────────────────────────────────────
    if action == "state":
        user = await get_user_from_token(token, db) if token else None
        data = await build_academy_state(db, user)
        return r(200, ok_resp("Estado cargado.", data=data))

    # ── complete (flag submission) ────────────────────────────────────────────
    if action == "complete":
        if not token:
            return r(403, err_resp("Debes iniciar sesión."))

        user = await get_user_from_token(token, db)
        if not user:
            return r(403, err_resp("Sesión inválida."))

        challenge_id = (body.challengeId or "").strip()
        submitted_flag = (body.flag or "").strip()

        if not challenge_id or not submitted_flag:
            return r(400, err_resp("challengeId y flag son requeridos."))

        try:
            result = await ChallengeService.submit_flag(
                db=db,
                challenge_id_or_slug=challenge_id,
                submitted_flag=submitted_flag,
                user=user,
            )
        except Exception as exc:
            msg = str(exc).lower()
            if "404" in msg or "not found" in msg:
                return r(404, err_resp("Reto no encontrado."))
            return r(400, err_resp(str(exc)))

        if not result.is_correct:
            return r(401, err_resp("Flag incorrecta."))

        data = await build_academy_state(db, user)
        return r(200, ok_resp(result.message, data=data))

    # ── unknown action ────────────────────────────────────────────────────────
    return r(400, err_resp(f"Acción desconocida: '{action}'."))
