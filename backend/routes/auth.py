"""Authentication routes supporting JSON and Kobo HTML form login (SPEC §5.3, §9.1)."""

from __future__ import annotations

import html
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from backend.auth import (
    ApiError,
    AuthContext,
    check_rate_limit,
    clear_session_cookie,
    generate_raw_token,
    hash_token,
    record_rate_limit_failure,
    require_csrf,
    set_session_cookie,
    verify_passphrase,
    verify_request_auth,
)
from backend.config import get_settings
from backend.db import now_ms, write_transaction

router = APIRouter(prefix="/api/auth", tags=["auth"])

LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60


def _validate_next_url(next_url: str | None) -> str:
    """Allow only safe relative paths starting with single `/` (preserving `?eink=1`)."""
    if not next_url:
        return "/"
    candidate = next_url.strip()
    if not candidate.startswith("/") or candidate.startswith("//") or "\\" in candidate:
        return "/"
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return "/"
    return candidate


@router.get("/me")
async def auth_me(request: Request) -> dict[str, Any]:
    """Return current authentication state without failing 401."""
    settings = get_settings()
    ctx = await verify_request_auth(request)
    return {
        "authenticated": ctx is not None,
        "authRequired": settings.auth_enabled,
    }


@router.post("/login")
async def auth_login(request: Request) -> Response:
    """Authenticate via passphrase (supports BOTH JSON and `application/x-www-form-urlencoded`)."""
    settings = get_settings()

    # Check 5-failed-attempts / 15-min lockout before verifying passphrase
    check_rate_limit("auth_login", LOGIN_MAX_FAILURES, LOGIN_WINDOW_SECONDS, request, record=False)

    content_type = (request.headers.get("content-type") or "").lower()
    is_form = "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type

    passphrase = ""
    next_url: str | None = None
    label = "Browser Session"

    if is_form:
        raw_body = (await request.body()).decode("utf-8", errors="replace")
        if "multipart/form-data" in content_type:
            form = await request.form()
            passphrase = str(form.get("passphrase") or "")
            next_val = form.get("next")
            next_url = str(next_val) if next_val is not None else None
            label = str(form.get("label") or "Browser Session")[:64]
        else:
            parsed = parse_qs(raw_body, keep_blank_values=True)
            passphrase = (parsed.get("passphrase") or [""])[0]
            next_url = (parsed.get("next") or [None])[0]
            label = ((parsed.get("label") or ["Browser Session"])[0] or "Browser Session")[:64]
    else:
        try:
            payload = await request.json()
        except Exception as exc:
            raise ApiError(400, "INVALID_JSON", "Request body must be valid JSON.") from exc
        if not isinstance(payload, dict):
            raise ApiError(400, "VALIDATION_ERROR", "Expected JSON object.")
        passphrase = str(payload.get("passphrase") or "")
        next_url = payload.get("next") if isinstance(payload.get("next"), str) else None
        label = str(payload.get("label") or "Browser Session")[:64]

    safe_next = _validate_next_url(next_url)

    if not settings.auth_enabled:
        if is_form:
            return RedirectResponse(url=safe_next, status_code=303)
        return JSONResponse({"authenticated": True, "authRequired": False})

    if not verify_passphrase(passphrase, settings.passphrase_hash):
        record_rate_limit_failure("auth_login", LOGIN_WINDOW_SECONDS, request)
        accept = (request.headers.get("accept") or "").lower()
        if is_form and "text/html" in accept and "application/json" not in accept:
            escaped_next = html.escape(safe_next, quote=True)
            body = (
                "<!doctype html><html><head><meta charset='utf-8'>"
                "<title>MoCi Login Failed</title>"
                "<style>body{font-family:sans-serif;background:#fff;color:#000;padding:24px;}"
                "a{color:#000;border:2px solid #000;padding:8px 14px;display:inline-block;text-decoration:none;}</style>"
                "</head><body><h1>Invalid passphrase</h1>"
                "<p>Please check your passphrase and try again.</p>"
                f"<p><a href='{escaped_next}'>Back to Login</a></p></body></html>"
            )
            return HTMLResponse(content=body, status_code=401)
        raise ApiError(401, "INVALID_CREDENTIALS", "Invalid passphrase.")

    raw_token = generate_raw_token()
    token_hash = hash_token(raw_token)
    now = now_ms()
    ttl_seconds = settings.session_ttl_days * 86400
    expires_at = now + ttl_seconds * 1000

    async with write_transaction() as conn:
        await conn.execute(
            "INSERT INTO auth_tokens (token_hash, kind, label, created_at, last_used_at, expires_at) "
            "VALUES (?, 'session_cookie', ?, ?, ?, ?)",
            (token_hash, label, now, now, expires_at),
        )

    if is_form:
        resp: Response = RedirectResponse(url=safe_next, status_code=303)
    else:
        resp = JSONResponse({"authenticated": True, "authRequired": True})
    set_session_cookie(resp, raw_token, request, max_age_seconds=ttl_seconds)
    return resp


@router.post("/logout")
async def auth_logout(
    request: Request,
    auth: AuthContext = Depends(require_csrf),
) -> Response:
    """Revoke current browser session and clear cookie."""
    if auth.kind == "session_cookie" and auth.token_hash:
        now = now_ms()
        async with write_transaction() as conn:
            await conn.execute(
                "UPDATE auth_tokens SET revoked_at = ? WHERE token_hash = ?",
                (now, auth.token_hash),
            )
    resp = JSONResponse({"authenticated": False})
    clear_session_cookie(resp, request)
    return resp


@router.post("/logout-all")
async def auth_logout_all(
    request: Request,
    _auth: AuthContext = Depends(require_csrf),
) -> Response:
    """Revoke all browser sessions and clear cookie."""
    now = now_ms()
    async with write_transaction() as conn:
        cur = await conn.execute(
            "UPDATE auth_tokens SET revoked_at = ? "
            "WHERE kind = 'session_cookie' AND revoked_at IS NULL",
            (now,),
        )
        revoked_count = cur.rowcount or 0
    resp = JSONResponse({"authenticated": False, "revokedAll": True, "revokedCount": revoked_count})
    clear_session_cookie(resp, request)
    return resp
