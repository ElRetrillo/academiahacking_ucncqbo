from pydantic import BaseModel, EmailStr, Field
from typing import Optional
from app.schemas.user import UserProfile


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_-]+$")
    email: EmailStr
    password: str = Field(..., min_length=6, max_length=100)
    nationality: str = Field(default="CL", min_length=2, max_length=10)


class LoginRequest(BaseModel):
    username_or_email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=1)


class TokenResponse(BaseModel):
    access_token: Optional[str] = None
    token_type: str = "bearer"
    user: Optional[UserProfile] = None
    mfa_required: bool = False
    mfa_token: Optional[str] = None


class MfaVerifyRequest(BaseModel):
    mfa_token: str = Field(..., min_length=1)
    code: str = Field(..., min_length=4, max_length=32)


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MfaEnableRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=16)


class MfaEnableResponse(BaseModel):
    mfa_enabled: bool = True
    backup_codes: list[str]


class MfaDisableRequest(BaseModel):
    password: str = Field(..., min_length=1)
    code: Optional[str] = None


class MfaDisableResponse(BaseModel):
    mfa_enabled: bool = False
