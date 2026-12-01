from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import declarative_base
from sqlalchemy import inspect, text
from app.config import settings

# Engine configuration
connect_args = {}
if settings.DATABASE_URL.startswith("sqlite"):
    connect_args["check_same_thread"] = False

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=(settings.ENVIRONMENT == "development"),
    connect_args=connect_args,
    future=True,
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

Base = declarative_base()


async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()


def _missing_columns(sync_conn, table: str, columns: set) -> set:
    """Return the subset of `columns` not present on `table` (empty if no table)."""
    inspector = inspect(sync_conn)
    if table not in inspector.get_table_names():
        return set()
    existing = {col["name"] for col in inspector.get_columns(table)}
    return columns - existing


async def run_lightweight_migrations():
    """Additive, idempotent schema patches for tables that predate new columns.

    There is no Alembic; create_all never ALTERs an existing table. This adds new
    columns to `challenges` and `users` tables that were created by an older
    version, so deployed databases pick them up without a manual migration.
    Only ADD COLUMN is used, so it is safe and non-destructive.
    """
    is_postgres = engine.dialect.name == "postgresql"
    ts_type = "TIMESTAMP WITH TIME ZONE" if is_postgres else "TIMESTAMP"
    challenge_wanted = {"version", "repository", "path", "updated_at"}
    user_wanted = {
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

    async with engine.begin() as conn:
        missing_challenges = await conn.run_sync(_missing_columns, "challenges", challenge_wanted)
        if missing_challenges:
            challenge_ddl = {
                "version": "ALTER TABLE challenges ADD COLUMN version VARCHAR(20)",
                "repository": "ALTER TABLE challenges ADD COLUMN repository VARCHAR(255)",
                "path": "ALTER TABLE challenges ADD COLUMN path VARCHAR(255)",
                "updated_at": f"ALTER TABLE challenges ADD COLUMN updated_at {ts_type}",
            }
            for col in ("version", "repository", "path", "updated_at"):
                if col in missing_challenges:
                    await conn.execute(text(challenge_ddl[col]))
            # Backfill so NOT NULL expectations hold for existing rows.
            if "version" in missing_challenges:
                await conn.execute(text("UPDATE challenges SET version = '1.0' WHERE version IS NULL"))
            if "updated_at" in missing_challenges:
                await conn.execute(text("UPDATE challenges SET updated_at = created_at WHERE updated_at IS NULL"))

        missing_users = await conn.run_sync(_missing_columns, "users", user_wanted)
        if missing_users:
            user_ddl = {
                "mfa_enabled": "ALTER TABLE users ADD COLUMN mfa_enabled BOOLEAN DEFAULT FALSE",
                "mfa_secret": "ALTER TABLE users ADD COLUMN mfa_secret VARCHAR(64)",
                "mfa_pending_secret": "ALTER TABLE users ADD COLUMN mfa_pending_secret VARCHAR(64)",
                "mfa_backup_codes": "ALTER TABLE users ADD COLUMN mfa_backup_codes TEXT",
                "full_name": "ALTER TABLE users ADD COLUMN full_name VARCHAR(100)",
                "headline": "ALTER TABLE users ADD COLUMN headline VARCHAR(120)",
                "bio": "ALTER TABLE users ADD COLUMN bio TEXT",
                "avatar_url": "ALTER TABLE users ADD COLUMN avatar_url TEXT",
                "skills": "ALTER TABLE users ADD COLUMN skills TEXT",
                "github_url": "ALTER TABLE users ADD COLUMN github_url VARCHAR(255)",
                "linkedin_url": "ALTER TABLE users ADD COLUMN linkedin_url VARCHAR(255)",
                "website_url": "ALTER TABLE users ADD COLUMN website_url VARCHAR(255)",
            }
            for col in (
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
            ):
                if col in missing_users:
                    await conn.execute(text(user_ddl[col]))
            if "mfa_enabled" in missing_users:
                await conn.execute(text("UPDATE users SET mfa_enabled = FALSE WHERE mfa_enabled IS NULL"))


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await run_lightweight_migrations()
