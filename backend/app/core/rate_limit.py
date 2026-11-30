"""Shared API request limiting by client IP, authenticated user, and guest session."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
import uuid

from fastapi import Request
from fastapi.responses import JSONResponse
from jose import JWTError, jwt

from app.cache.redis import get_redis_client
from app.core.config import settings
from app.core.logging import logger

_fallback_lock = threading.Lock()
_fallback_counts: dict[str, tuple[int, int]] = {}
_redis_warning_logged = False


def _key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _client_ip(request: Request) -> str:
    client = request.client.host if request.client else "unknown"
    if settings.TRUST_PROXY_HEADERS and settings.CLOUDFLARE_ORIGIN_VERIFY_SECRET:
        # Only enable behind a proxy that removes/replaces client supplied
        # forwarding headers. Cloudflare sets CF-Connecting-IP itself.
        forwarded = request.headers.get("cf-connecting-ip")
        if not forwarded:
            forwarded = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
        if forwarded:
            return forwarded
    return client


def _user_id(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        return None
    try:
        subject = jwt.decode(
            authorization[7:].strip(),
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
        ).get("sub")
        return str(subject) if subject is not None else None
    except (JWTError, ValueError, TypeError):
        return None


def _increment(key: str, window: int) -> int:
    global _redis_warning_logged
    try:
        client = get_redis_client()
        count = int(client.incr(key))
        if count == 1:
            client.expire(key, window)
        return count
    except Exception as exc:
        if not _redis_warning_logged:
            logger.warning("Rate limiter using per-process fallback because Redis is unavailable: %s", exc)
            _redis_warning_logged = True

    # Keep the API available during Redis outages. This fallback is local to
    # each process; configure Redis for limits shared across replicas.
    now = int(time.time())
    with _fallback_lock:
        count, expires = _fallback_counts.get(key, (0, now + window))
        if expires <= now:
            count, expires = 0, now + window
        count += 1
        _fallback_counts[key] = (count, expires)
        if len(_fallback_counts) > 10000:
            for stale_key, (_, stale_expiry) in list(_fallback_counts.items()):
                if stale_expiry <= now:
                    _fallback_counts.pop(stale_key, None)
        return count


async def enforce_api_rate_limit(request: Request, call_next):
    if not request.url.path.startswith("/api/"):
        return await call_next(request)

    origin_secret = settings.CLOUDFLARE_ORIGIN_VERIFY_SECRET
    if origin_secret and not hmac.compare_digest(
        request.headers.get("x-origin-verify", ""), origin_secret
    ):
        return JSONResponse(status_code=403, content={"detail": "Forbidden"})

    window = max(1, settings.RATE_LIMIT_WINDOW_SECONDS)
    now = int(time.time())
    buckets = [
        ("ip", _key(_client_ip(request)), settings.RATE_LIMIT_PER_IP),
    ]
    user_id = _user_id(request)
    guest_session = request.cookies.get("guest_session") or request.headers.get("x-guest-session")
    if user_id:
        buckets.append(("user", _key(user_id), settings.RATE_LIMIT_PER_USER))
    else:
        if not guest_session:
            guest_session = str(uuid.uuid4())
            request.state.new_guest_session = guest_session
        buckets.append(("guest", _key(guest_session), settings.RATE_LIMIT_PER_GUEST_SESSION))

    for scope, identifier, limit in buckets:
        limit = max(1, limit)
        bucket = now // window
        count = _increment(f"api-rate:{scope}:{identifier}:{bucket}", window + 1)
        if count > limit:
            response = JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please try again shortly."},
                headers={"Retry-After": str(window - now % window)},
            )
            _set_guest_cookie(request, response)
            return response

    response = await call_next(request)
    _set_guest_cookie(request, response)
    return response


def _set_guest_cookie(request: Request, response) -> None:
    session = getattr(request.state, "new_guest_session", None)
    if session:
        response.set_cookie(
            "guest_session",
            session,
            max_age=60 * 60 * 24 * 30,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="none" if request.url.scheme == "https" else "lax",
            path="/",
        )
