import json
import re
import urllib.parse
from datetime import datetime
from typing import Optional, Union
from pydantic import BaseModel, EmailStr, Field, ConfigDict, field_validator


MAX_AVATAR_URL_LENGTH = 250_000
_DATA_IMAGE_RE = re.compile(
    r"^data:image/(png|jpeg|jpg|webp|svg\+xml);base64,[A-Za-z0-9+/=]+$",
    re.IGNORECASE,
)


def validate_avatar_url(value: Optional[str]) -> Optional[str]:
    """Validate avatar_url: allow empty/None, https:// URLs, or base64 data:image/* URIs up to 250k chars."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > MAX_AVATAR_URL_LENGTH:
        raise ValueError("avatar_url exceeds maximum length of 250,000 characters.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("avatar_url must not contain whitespace.")
    if _DATA_IMAGE_RE.match(cleaned):
        return cleaned
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() == "https" and bool(parsed.netloc):
        return cleaned
    raise ValueError(
        "Invalid avatar_url: must be empty, an https:// URL, or a base64 data:image/(png|jpeg|jpg|webp|svg+xml) URI."
    )


def validate_profile_url(value: Optional[str]) -> Optional[str]:
    """Validate optional social/website URLs to allow only empty/None or http(s):// URLs."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > 255:
        raise ValueError("URL must not exceed 255 characters.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("URL must not contain whitespace.")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() in ("https", "http") and bool(parsed.netloc):
        return cleaned
    raise ValueError("Invalid URL: must start with https:// or http://.")


def normalize_skills(value: Optional[Union[list[str], str]]) -> Optional[list[str]]:
    """Normalize skills from either a list of strings or a comma-separated string."""
    if value is None:
        return None
    raw_items = value.split(",") if isinstance(value, str) else value
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw_items:
        tag = str(item).strip()
        if not tag:
            continue
        if len(tag) > 50:
            tag = tag[:50]
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(tag)
        if len(cleaned) >= 20:
            break
    return cleaned


def parse_skills_json(raw: Optional[str]) -> list[str]:
    """Safely deserialize the JSON-encoded skills list stored on User."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(s).strip() for s in parsed if str(s).strip()]
    except (ValueError, TypeError):
        pass
    return []


class UserBase(BaseModel):
    username: str
    email: EmailStr
    nationality: str
    role: str
    score: int
    created_at: datetime  # Registration / start date
    last_connected_at: datetime  # Last active telemetry
    is_active: bool


class UserProfile(BaseModel):
    id: str
    username: str
    email: EmailStr
    nationality: str
    role: str
    score: int
    created_at: datetime
    last_connected_at: datetime
    is_active: bool
    solves_count: Optional[int] = 0
    mfa_enabled: bool = False
    full_name: Optional[str] = None
    headline: Optional[str] = None
    bio: Optional[str] = None
    avatar_url: Optional[str] = None
    skills: list[str] = Field(default_factory=list)
    github_url: Optional[str] = None
    linkedin_url: Optional[str] = None
    website_url: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class UserUpdate(BaseModel):
    nationality: Optional[str] = Field(None, min_length=2, max_length=10)
    full_name: Optional[str] = Field(None, max_length=100)
    headline: Optional[str] = Field(None, max_length=120)
    bio: Optional[str] = Field(None, max_length=2000)
    avatar_url: Optional[str] = None
    skills: Optional[Union[list[str], str]] = None
    github_url: Optional[str] = Field(None, max_length=255)
    linkedin_url: Optional[str] = Field(None, max_length=255)
    website_url: Optional[str] = Field(None, max_length=255)
    current_password: Optional[str] = None
    new_password: Optional[str] = Field(None, min_length=6, max_length=100)

    @field_validator("avatar_url")
    @classmethod
    def check_avatar_url(cls, v: Optional[str]) -> Optional[str]:
        return validate_avatar_url(v)

    @field_validator("github_url", "linkedin_url", "website_url")
    @classmethod
    def check_social_url(cls, v: Optional[str]) -> Optional[str]:
        return validate_profile_url(v)

    @field_validator("skills")
    @classmethod
    def check_skills(cls, v: Optional[Union[list[str], str]]) -> Optional[list[str]]:
        return normalize_skills(v)


class UserAdminUpdate(BaseModel):
    role: Optional[str] = None  # "user" | "admin"
    is_active: Optional[bool] = None
    nationality: Optional[str] = None
    score: Optional[int] = None


class UserProfileSolvesBreakdown(BaseModel):
    category: str
    count: int
    points: int = 0

    model_config = ConfigDict(from_attributes=True)


class RecentSolveDetail(BaseModel):
    challenge_title: str
    challengeTitle: Optional[str] = None
    category: str
    difficulty: str
    points_awarded: int
    pointsAwarded: Optional[int] = None
    solved_at: datetime
    solvedAt: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class UserBadge(BaseModel):
    id: str
    name: str
    description: str
    icon: str
    earned: bool = True


class UserProfileDetail(BaseModel):
    id: str
    username: str
    email: EmailStr
    nationality: str
    role: str
    score: int
    mfa_enabled: bool = False
    mfaEnabled: Optional[bool] = None
    full_name: Optional[str] = None
    fullName: Optional[str] = None
    headline: Optional[str] = None
    bio: Optional[str] = None
    avatar_url: Optional[str] = None
    avatarUrl: Optional[str] = None
    skills: list[str] = Field(default_factory=list)
    github_url: Optional[str] = None
    githubUrl: Optional[str] = None
    linkedin_url: Optional[str] = None
    linkedinUrl: Optional[str] = None
    website_url: Optional[str] = None
    websiteUrl: Optional[str] = None
    global_rank: Optional[Union[int, str]] = None
    globalRank: Optional[Union[int, str]] = None
    rank_name: str
    rankName: Optional[str] = None
    next_rank_name: Optional[str] = None
    nextRankName: Optional[str] = None
    next_rank_points: Optional[int] = None
    nextRankPoints: Optional[int] = None
    total_challenges: int = 0
    totalChallenges: Optional[int] = None
    badges: list[UserBadge] = Field(default_factory=list)
    created_at: datetime
    createdAt: Optional[datetime] = None
    last_connected_at: datetime
    lastConnectedAt: Optional[datetime] = None
    is_active: bool
    isActive: Optional[bool] = None
    solves_count: int
    solvesCount: Optional[int] = None
    solves_by_category: list[UserProfileSolvesBreakdown] = Field(default_factory=list)
    solvesByCategory: list[UserProfileSolvesBreakdown] = Field(default_factory=list)
    recent_solves: list[RecentSolveDetail] = Field(default_factory=list)
    recentSolves: list[RecentSolveDetail] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)
