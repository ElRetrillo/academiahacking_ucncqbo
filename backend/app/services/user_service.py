from typing import Optional, Union
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc

from app.models.user import User
from app.models.solve import Solve
from app.models.challenge import Challenge
from app.schemas.user import (
    UserProfileDetail,
    UserProfileSolvesBreakdown,
    RecentSolveDetail,
    UserBadge,
    parse_skills_json,
)


RANK_TIERS: list[tuple[int, str]] = [
    (0, "Noob"),
    (1, "Script Kiddie"),
    (500, "Hacker"),
    (1000, "Pro Hacker"),
    (2000, "Elite Hacker"),
    (4000, "Guru"),
    (8000, "Omniscient"),
]


class UserService:
    @staticmethod
    def get_rank_name(score: int) -> str:
        rank_name = "Noob"
        for threshold, title in RANK_TIERS:
            if score >= threshold:
                rank_name = title
        return rank_name

    @staticmethod
    def get_rank_progress(score: int) -> tuple[str, Optional[str], Optional[int]]:
        """Return (current_rank_name, next_rank_name, next_rank_points)."""
        current_title = "Noob"
        for idx, (threshold, title) in enumerate(RANK_TIERS):
            if score >= threshold:
                current_title = title
                next_tier = RANK_TIERS[idx + 1] if idx + 1 < len(RANK_TIERS) else None
            else:
                break
        if next_tier is None:
            return current_title, None, None
        return current_title, next_tier[1], next_tier[0]

    @staticmethod
    def compute_badges(
        user: User,
        solves_count: int,
        total_challenges: int,
        solves_by_category: list[UserProfileSolvesBreakdown],
        category_totals: dict[str, int],
        global_rank: Union[int, str],
    ) -> list[UserBadge]:
        badges: list[UserBadge] = []

        if solves_count >= 1:
            badges.append(
                UserBadge(
                    id="first_blood",
                    name="Primer Impacto",
                    description="Completó su primer reto en la academia.",
                    icon="flag",
                )
            )

        if solves_count >= 5:
            badges.append(
                UserBadge(
                    id="solver_5",
                    name="Operador Activo",
                    description="Resolvió 5 o más desafíos CTF.",
                    icon="zap",
                )
            )

        if len(solves_by_category) >= 3:
            badges.append(
                UserBadge(
                    id="polymath",
                    name="Polímata",
                    description="Resolvió retos en al menos 3 categorías distintas.",
                    icon="layers",
                )
            )

        for cat_entry in solves_by_category:
            total_in_cat = category_totals.get(cat_entry.category, 0)
            if total_in_cat > 0 and cat_entry.count >= total_in_cat:
                badges.append(
                    UserBadge(
                        id=f"master_{cat_entry.category}",
                        name=f"Maestro {cat_entry.category.upper()}",
                        description=f"Completó todos los retos activos de {cat_entry.category}.",
                        icon="award",
                    )
                )

        if total_challenges > 0 and solves_count >= total_challenges:
            badges.append(
                UserBadge(
                    id="completionist",
                    name="Academia 100%",
                    description="Completó todos los retos disponibles.",
                    icon="trophy",
                )
            )

        if user.mfa_enabled:
            badges.append(
                UserBadge(
                    id="mfa_guardian",
                    name="Guardián 2FA",
                    description="Protegió su cuenta con autenticación TOTP.",
                    icon="shield",
                )
            )

        if user.headline or user.bio or parse_skills_json(user.skills):
            badges.append(
                UserBadge(
                    id="operator_profile",
                    name="Perfil Completo",
                    description="Configuró su identidad de operador.",
                    icon="user-check",
                )
            )

        if isinstance(global_rank, int) and global_rank <= 3:
            badges.append(
                UserBadge(
                    id="podium",
                    name="Top 3 Global",
                    description="Alcanzó el podio del ranking global.",
                    icon="crown",
                )
            )

        return badges

    @staticmethod
    async def compute_global_rank(db: AsyncSession, user: User, solves_count: int) -> Union[int, str]:
        if user.role != "user" or user.score <= 0 or solves_count <= 0:
            return "Sin clasificar"

        active_solvers_subquery = (
            select(Solve.user_id)
            .group_by(Solve.user_id)
            .subquery()
        )
        rank_query = (
            select(User.id)
            .join(active_solvers_subquery, User.id == active_solvers_subquery.c.user_id)
            .where(User.is_active == True, User.role == "user", User.score > 0)
            .order_by(desc(User.score), User.created_at.asc())
        )
        rank_res = await db.execute(rank_query)
        ranked_user_ids = [row[0] for row in rank_res.all()]
        try:
            return ranked_user_ids.index(user.id) + 1
        except ValueError:
            return "Sin clasificar"

    @staticmethod
    async def get_user_profile_metrics(db: AsyncSession, user: User) -> dict:
        solves_count_res = await db.execute(
            select(func.count()).select_from(Solve).where(Solve.user_id == user.id)
        )
        solves_count = solves_count_res.scalar() or 0

        total_challenges_res = await db.execute(
            select(func.count()).select_from(Challenge).where(Challenge.is_active == True)
        )
        total_challenges = total_challenges_res.scalar() or 0

        cat_totals_res = await db.execute(
            select(Challenge.category, func.count(Challenge.id).label("cnt"))
            .where(Challenge.is_active == True)
            .group_by(Challenge.category)
        )
        category_totals = {row.category: row.cnt for row in cat_totals_res.all()}

        global_rank = await UserService.compute_global_rank(db, user, solves_count)
        rank_name, next_rank_name, next_rank_points = UserService.get_rank_progress(user.score)

        solves_by_category_query = (
            select(
                Challenge.category,
                func.count(Solve.id).label("count"),
                func.coalesce(func.sum(Solve.points_awarded), 0).label("points"),
            )
            .join(Solve, Solve.challenge_id == Challenge.id)
            .where(Solve.user_id == user.id)
            .group_by(Challenge.category)
        )
        solves_by_category_res = await db.execute(solves_by_category_query)
        solves_by_category = [
            UserProfileSolvesBreakdown(
                category=row.category,
                count=row.count,
                points=int(row.points or 0),
            )
            for row in solves_by_category_res.all()
        ]

        recent_solves_query = (
            select(
                Challenge.title,
                Challenge.category,
                Challenge.difficulty,
                Solve.points_awarded,
                Solve.solved_at,
            )
            .join(Solve, Solve.challenge_id == Challenge.id)
            .where(Solve.user_id == user.id)
            .order_by(Solve.solved_at.desc())
            .limit(10)
        )
        recent_solves_res = await db.execute(recent_solves_query)
        recent_solves = [
            RecentSolveDetail(
                challenge_title=row.title,
                challengeTitle=row.title,
                category=row.category,
                difficulty=row.difficulty,
                points_awarded=row.points_awarded,
                pointsAwarded=row.points_awarded,
                solved_at=row.solved_at,
                solvedAt=row.solved_at,
            )
            for row in recent_solves_res.all()
        ]

        badges = UserService.compute_badges(
            user=user,
            solves_count=solves_count,
            total_challenges=total_challenges,
            solves_by_category=solves_by_category,
            category_totals=category_totals,
            global_rank=global_rank,
        )

        return {
            "solves_count": solves_count,
            "total_challenges": total_challenges,
            "global_rank": global_rank,
            "rank_name": rank_name,
            "next_rank_name": next_rank_name,
            "next_rank_points": next_rank_points,
            "solves_by_category": solves_by_category,
            "recent_solves": recent_solves,
            "badges": badges,
        }

    @staticmethod
    async def get_user_profile_detail(db: AsyncSession, username: str) -> UserProfileDetail:
        query = select(User).where(User.username == username, User.is_active == True)
        result = await db.execute(query)
        user = result.scalar_one_or_none()

        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found.",
            )

        metrics = await UserService.get_user_profile_metrics(db, user)
        skills = parse_skills_json(user.skills)

        return UserProfileDetail(
            id=user.id,
            username=user.username,
            email=user.email,
            nationality=user.nationality,
            role=user.role,
            score=user.score,
            mfa_enabled=bool(user.mfa_enabled),
            mfaEnabled=bool(user.mfa_enabled),
            full_name=user.full_name,
            fullName=user.full_name,
            headline=user.headline,
            bio=user.bio,
            avatar_url=user.avatar_url,
            avatarUrl=user.avatar_url,
            skills=skills,
            github_url=user.github_url,
            githubUrl=user.github_url,
            linkedin_url=user.linkedin_url,
            linkedinUrl=user.linkedin_url,
            website_url=user.website_url,
            websiteUrl=user.website_url,
            global_rank=metrics["global_rank"],
            globalRank=metrics["global_rank"],
            rank_name=metrics["rank_name"],
            rankName=metrics["rank_name"],
            next_rank_name=metrics["next_rank_name"],
            nextRankName=metrics["next_rank_name"],
            next_rank_points=metrics["next_rank_points"],
            nextRankPoints=metrics["next_rank_points"],
            total_challenges=metrics["total_challenges"],
            totalChallenges=metrics["total_challenges"],
            badges=metrics["badges"],
            created_at=user.created_at,
            createdAt=user.created_at,
            last_connected_at=user.last_connected_at,
            lastConnectedAt=user.last_connected_at,
            is_active=user.is_active,
            isActive=user.is_active,
            solves_count=metrics["solves_count"],
            solvesCount=metrics["solves_count"],
            solves_by_category=metrics["solves_by_category"],
            solvesByCategory=metrics["solves_by_category"],
            recent_solves=metrics["recent_solves"],
            recentSolves=metrics["recent_solves"],
        )
