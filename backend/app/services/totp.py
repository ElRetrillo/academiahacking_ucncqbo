"""Pure-stdlib RFC 6238 TOTP and backup-code helpers (HMAC-SHA1, 6 digits, 30s step)."""

import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
import urllib.parse
from typing import Optional


def generate_totp_secret(num_bytes: int = 20) -> str:
    """Generate a random base32-encoded TOTP secret (160-bit by default)."""
    raw = secrets.token_bytes(num_bytes)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def build_otpauth_uri(username: str, secret: str, issuer: str = "EclipSec CTF") -> str:
    """Build an otpauth://totp/ provisioning URI compatible with standard authenticator apps."""
    clean_issuer = issuer.strip() or "EclipSec CTF"
    clean_user = username.strip()
    label = f"{urllib.parse.quote(clean_issuer, safe='')}:{urllib.parse.quote(clean_user, safe='')}"
    params = urllib.parse.urlencode(
        {
            "secret": secret,
            "issuer": clean_issuer,
            "algorithm": "SHA1",
            "digits": "6",
            "period": "30",
        },
        quote_via=urllib.parse.quote,
    )
    return f"otpauth://totp/{label}?{params}"


def _decode_base32_secret(secret: str) -> bytes:
    cleaned = re.sub(r"\s+", "", secret).upper()
    if not cleaned:
        raise ValueError("Empty TOTP secret")
    padding = "=" * (-len(cleaned) % 8)
    return base64.b32decode(cleaned + padding, casefold=True)


def _hotp(key: bytes, counter: int, digits: int = 6) -> str:
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{code_int % (10 ** digits):0{digits}d}"


def verify_totp(secret: str, code: str, window: int = 1, for_time: Optional[int] = None) -> bool:
    """Verify a 6-digit TOTP code against `secret` within +/- `window` 30-second steps."""
    if not secret or not code:
        return False

    normalized_code = re.sub(r"[\s-]+", "", code)
    if len(normalized_code) != 6 or not normalized_code.isdigit():
        return False

    try:
        key = _decode_base32_secret(secret)
    except Exception:
        return False

    timestamp = int(time.time()) if for_time is None else int(for_time)
    current_counter = timestamp // 30

    matched = False
    for offset in range(-window, window + 1):
        candidate = _hotp(key, current_counter + offset, digits=6)
        if hmac.compare_digest(normalized_code, candidate):
            matched = True
    return matched


def generate_backup_codes(count: int = 8) -> list[str]:
    """Generate `count` single-use recovery codes formatted as XXXX-XXXX."""
    codes: list[str] = []
    for _ in range(count):
        token = secrets.token_hex(4).upper()
        codes.append(f"{token[:4]}-{token[4:]}")
    return codes


def hash_backup_code(code: str) -> str:
    """Normalize and SHA-256 hash a recovery code for storage and constant-time comparison."""
    normalized = re.sub(r"[\s-]+", "", (code or "")).upper()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
