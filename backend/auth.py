"""Authentication, CSRF protection, session cookies, Bearer tokens, and rate limiting.

Implements SPEC §9.1–9.2:
- `hashlib.scrypt` passphrase verification
- `moci_session` HttpOnly cookie with `SameSite=Lax`, `Max-Age` + `Expires`, conditional `Secure`
- Bearer API token SHA-256 lookup + `hmac.compare_digest`
- Origin/Referer + Content-Type/X-Requested-With CSRF verification on cookie mutations
- Trusted-proxy client-IP sliding-window rate limiter
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from typing import Any, Callable, Literal
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, Response

from backend.config import get_settings
from backend.db import get_read_conn, now_ms, write_transaction

SESSION_COOKIE_NAME = "moci_session"

SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32


class ApiError(HTTPException):
    """HTTPException carrying the standard SPEC §5 error envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        body: dict[str, Any] = {"code": code, "message": message}
        if details is not None:
            body["details"] = details
        super().__init__(status_code=status_code, detail={"error": body})


@dataclass(frozen=True)
class AuthContext:
    authenticated: bool
    kind: Literal["disabled", "session_cookie", "api_token", "bootstrap_api_token"]
    token_hash: str | None = None
    label: str | None = None


def hash_passphrase(passphrase: str) -> str:
    """Hash a passphrase with `hashlib.scrypt` using a random 16-byte salt."""
    if not passphrase:
        raise ValueError("Passphrase must not be empty.")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${derived.hex()}"


def verify_passphrase(passphrase: str, stored_hash: str) -> bool:
    """Verify a passphrase against a stored `scrypt$n$r$p$salt$hash` string."""
    if not passphrase or not stored_hash:
        return False
    parts = stored_hash.strip().split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        derived = hashlib.scrypt(
            passphrase.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(derived, expected)


def generate_raw_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def should_set_secure_cookie(request: Request) -> bool:
    """Determine `Secure` cookie attribute from `MOCI_COOKIE_SECURE` or HTTPS/proxy proto."""
    settings = get_settings()
    if settings.cookie_secure is not None:
        return settings.cookie_secure
    if request.url.scheme == "https":
        return True
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https"


def set_session_cookie(
    response: Response,
    raw_token: str,
    request: Request,
    max_age_seconds: int | None = None,
) -> None:
    """Set `moci_session` cookie with `Max-Age` AND RFC1123 `Expires` (for older Kobo browsers)."""
    settings = get_settings()
    ttl = max_age_seconds if max_age_seconds is not None else settings.session_ttl_days * 86400
    expires_dt = datetime.now(timezone.utc) + timedelta(seconds=ttl)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=ttl,
        expires=format_datetime(expires_dt, usegmt=True),
        path="/",
        httponly=True,
        samesite="lax",
        secure=should_set_secure_cookie(request),
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    """Clear `moci_session` cookie across both modern and older browsers."""
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value="",
        max_age=0,
        expires="Thu, 01 Jan 1970 00:00:00 GMT",
        path="/",
        httponly=True,
        samesite="lax",
        secure=should_set_secure_cookie(request),
    )


def get_client_ip(request: Request) -> str:
    """Extract client IP using `MOCI_TRUSTED_PROXY_HEADER` if configured, else peer address."""
    settings = get_settings()
    header_name = settings.trusted_proxy_header
    if header_name:
        header_val = request.headers.get(header_name)
        if header_val:
            ip = header_val.split(",")[0].strip()
            if ip:
                return ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SlidingWindowRateLimiter:
    """In-process sliding-window rate limiter keyed by `(bucket, client_ip)`."""

    def __init__(self) -> None:
        self._events: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def _prune(self, key: tuple[str, str], window_seconds: int, now: float) -> deque[float]:
        dq = self._events[key]
        cutoff = now - window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        return dq

    def is_limited(self, bucket: str, ip: str, max_requests: int, window_seconds: int) -> bool:
        now = time.monotonic()
        dq = self._prune((bucket, ip), window_seconds, now)
        return len(dq) >= max_requests

    def record(self, bucket: str, ip: str, window_seconds: int) -> None:
        now = time.monotonic()
        dq = self._prune((bucket, ip), window_seconds, now)
        dq.append(now)

    def check_and_record(
        self, bucket: str, ip: str, max_requests: int, window_seconds: int
    ) -> bool:
        """Return True if allowed (and record attempt), False if rate limited."""
        now = time.monotonic()
        dq = self._prune((bucket, ip), window_seconds, now)
        if len(dq) >= max_requests:
            return False
        dq.append(now)
        return True

    def reset(self) -> None:
        self._events.clear()


_rate_limiter = SlidingWindowRateLimiter()


def reset_rate_limiter() -> None:
    """Clear all in-memory rate-limit counters (primarily for tests)."""
    _rate_limiter.reset()


def check_rate_limit(
    bucket: str,
    max_requests: int,
    window_seconds: int,
    request: Request,
    *,
    record: bool = True,
) -> None:
    """Enforce rate limit for `(bucket, client_ip)`; raises HTTP 429 on exhaustion."""
    ip = get_client_ip(request)
    if record:
        allowed = _rate_limiter.check_and_record(bucket, ip, max_requests, window_seconds)
    else:
        allowed = not _rate_limiter.is_limited(bucket, ip, max_requests, window_seconds)
    if not allowed:
        raise ApiError(
            status_code=429,
            code="RATE_LIMITED",
            message="Too many requests. Please try again later.",
            details={"bucket": bucket, "windowSeconds": window_seconds},
        )


def record_rate_limit_failure(bucket: str, window_seconds: int, request: Request) -> None:
    """Record a failed attempt (used by login lockout: 5 failed attempts / 15 min)."""
    ip = get_client_ip(request)
    _rate_limiter.record(bucket, ip, window_seconds)


def rate_limit_dep(bucket: str, max_requests: int, window_seconds: int) -> Callable[[Request], None]:
    """FastAPI dependency factory for route-level rate limiting."""
    def _dep(request: Request) -> None:
        check_rate_limit(bucket, max_requests, window_seconds, request, record=True)

    return _dep


async def verify_request_auth(request: Request) -> AuthContext | None:
    """Validate incoming request auth (Bearer API token or `moci_session` cookie)."""
    settings = get_settings()
    if not settings.auth_enabled:
        return AuthContext(authenticated=True, kind="disabled")

    now = now_ms()

    # 1. Bearer token auth
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        raw_token = auth_header[7:].strip()
        if raw_token:
            if settings.api_token and hmac.compare_digest(raw_token, settings.api_token):
                return AuthContext(
                    authenticated=True,
                    kind="bootstrap_api_token",
                    label="env:MOCI_API_TOKEN",
                )
            candidate_hash = hash_token(raw_token)
            async with get_read_conn() as conn:
                cur = await conn.execute(
                    "SELECT token_hash, label, expires_at, revoked_at "
                    "FROM auth_tokens "
                    "WHERE token_hash = ? AND kind = 'api_token'",
                    (candidate_hash,),
                )
                row = await cur.fetchone()
            if row is not None and hmac.compare_digest(str(row["token_hash"]), candidate_hash):
                if row["revoked_at"] is None and (
                    row["expires_at"] is None or int(row["expires_at"]) > now
                ):
                    # Best-effort last_used_at touch
                    try:
                        async with write_transaction() as wconn:
                            await wconn.execute(
                                "UPDATE auth_tokens SET last_used_at = ? WHERE token_hash = ?",
                                (now, candidate_hash),
                            )
                    except Exception:
                        pass
                    return AuthContext(
                        authenticated=True,
                        kind="api_token",
                        token_hash=candidate_hash,
                        label=row["label"],
                    )
        # Explicit invalid Bearer header fails auth immediately
        return None

    # 2. Session cookie auth
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    if cookie_val:
        candidate_hash = hash_token(cookie_val)
        async with get_read_conn() as conn:
            cur = await conn.execute(
                "SELECT token_hash, label, expires_at, revoked_at, last_used_at "
                "FROM auth_tokens "
                "WHERE token_hash = ? AND kind = 'session_cookie'",
                (candidate_hash,),
            )
            row = await cur.fetchone()
        if row is not None and hmac.compare_digest(str(row["token_hash"]), candidate_hash):
            if row["revoked_at"] is None and (
                row["expires_at"] is None or int(row["expires_at"]) > now
            ):
                # Refresh rolling last_used_at at most once per 10 minutes to avoid write amplification
                last_used = int(row["last_used_at"] or 0)
                if now - last_used > 10 * 60 * 1000:
                    try:
                        new_exp = now + settings.session_ttl_days * 86400 * 1000
                        async with write_transaction() as wconn:
                            await wconn.execute(
                                "UPDATE auth_tokens SET last_used_at = ?, expires_at = ? "
                                "WHERE token_hash = ?",
                                (now, new_exp, candidate_hash),
                            )
                    except Exception:
                        pass
                return AuthContext(
                    authenticated=True,
                    kind="session_cookie",
                    token_hash=candidate_hash,
                    label=row["label"],
                )

    return None


async def require_auth(request: Request) -> AuthContext:
    """FastAPI dependency requiring valid auth when `MOCI_AUTH_ENABLED=true`."""
    ctx = await verify_request_auth(request)
    if ctx is None:
        raise ApiError(
            status_code=401,
            code="UNAUTHORIZED",
            message="Authentication required.",
        )
    return ctx


def _normalize_host(host: str) -> str:
    h = host.strip().lower()
    if h.endswith(":80"):
        return h[:-3]
    if h.endswith(":443"):
        return h[:-4]
    return h


def _expected_hosts(request: Request) -> set[str]:
    hosts: set[str] = set()
    host_header = request.headers.get("host")
    if host_header:
        hosts.add(_normalize_host(host_header))
        hosts.add(host_header.strip().lower())
    if request.url.netloc:
        hosts.add(_normalize_host(request.url.netloc))
        hosts.add(request.url.netloc.strip().lower())
    xf_host = request.headers.get("x-forwarded-host")
    if xf_host:
        first = xf_host.split(",")[0].strip().lower()
        hosts.add(_normalize_host(first))
        hosts.add(first)
    return hosts


async def require_csrf(
    request: Request,
    auth: AuthContext = Depends(require_auth),
) -> AuthContext:
    """Enforce CSRF checks on cookie-authenticated mutations (SPEC §9.2).

    Validates:
    1. `Origin` (or `Referer` fallback) host matches server host.
    2. `Content-Type` is `application/json` OR `X-Requested-With: fetch` (or `XMLHttpRequest`).
    """
    if auth.kind != "session_cookie":
        return auth

    if request.method.upper() not in ("POST", "PUT", "PATCH", "DELETE"):
        return auth

    expected = _expected_hosts(request)
    origin = (request.headers.get("origin") or "").strip()
    referer = (request.headers.get("referer") or "").strip()

    source_url = origin or referer
    if not source_url:
        raise ApiError(
            status_code=403,
            code="CSRF_FAILED",
            message="Missing Origin or Referer header for cookie-authenticated request.",
        )

    parsed = urlsplit(source_url)
    source_host = parsed.netloc.strip().lower()
    if not source_host or (
        source_host not in expected and _normalize_host(source_host) not in expected
    ):
        raise ApiError(
            status_code=403,
            code="CSRF_FAILED",
            message="Cross-origin request rejected.",
        )

    content_type = (request.headers.get("content-type") or "").lower()
    x_requested_with = (request.headers.get("x-requested-with") or "").strip().lower()
    if not (
        content_type.startswith("application/json")
        or x_requested_with in ("fetch", "xmlhttprequest")
    ):
        raise ApiError(
            status_code=403,
            code="CSRF_FAILED",
            message="Cookie-authenticated mutations require application/json or X-Requested-With: fetch.",
        )

    return auth


async def cleanup_expired_auth_tokens() -> int:
    """Delete expired or revoked rows from `auth_tokens` (for daily scheduler task)."""
    now = now_ms()
    async with write_transaction() as conn:
        cur = await conn.execute(
            "DELETE FROM auth_tokens "
            "WHERE revoked_at IS NOT NULL OR (expires_at IS NOT NULL AND expires_at <= ?)",
            (now,),
        )
        return cur.rowcount or 0
