"""Login brute-force protection: per-account lockout and per-IP sliding-window rate limiting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
from typing import Any

from app.config import (
    LOGIN_CAPTCHA_IP_MAX_REQUESTS,
    LOGIN_CAPTCHA_IP_WINDOW_SECONDS,
    LOGIN_IP_MAX_FAILURES,
    LOGIN_IP_RATE_WINDOW_SECONDS,
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_FAILED_ATTEMPTS,
)
from app.core.database_models import AuthRateLimitEvent, User

logger = logging.getLogger(__name__)

BUCKET_LOGIN_FAIL = 'login_fail'
BUCKET_CAPTCHA_REQ = 'captcha_req'


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def extract_client_ip(req: Any) -> str:
    """Extract a clean client IP from Flask request headers or remote_addr."""
    if req is None:
        return ''
    headers = getattr(req, 'headers', None)
    if headers:
        forwarded_for = (headers.get('X-Forwarded-For') or '').strip()
        if forwarded_for:
            first_hop = forwarded_for.split(',', 1)[0].strip()
            if first_hop:
                return first_hop[:64]
        real_ip = (headers.get('X-Real-IP') or '').strip()
        if real_ip:
            return real_ip[:64]
    remote_addr = (getattr(req, 'remote_addr', None) or '').strip()
    return (remote_addr or 'unknown')[:64]


def _rate_limit_table_available() -> bool:
    try:
        database = AuthRateLimitEvent._meta.database
        return bool(database and database.table_exists(AuthRateLimitEvent._meta.table_name))
    except Exception:
        return False


def purge_old_rate_limit_events(
    *,
    max_age_seconds: int | None = None,
    now: datetime | None = None,
) -> int:
    if not _rate_limit_table_available():
        return 0
    window = max_age_seconds or max(
        LOGIN_IP_RATE_WINDOW_SECONDS,
        LOGIN_CAPTCHA_IP_WINDOW_SECONDS,
    ) * 2
    cutoff = (now or _utc_now_naive()) - timedelta(seconds=max(60, int(window)))
    try:
        return AuthRateLimitEvent.delete().where(
            AuthRateLimitEvent.created_at < cutoff
        ).execute()
    except Exception:
        logger.debug('Failed to purge old auth rate limit events', exc_info=True)
        return 0


def check_ip_rate_limit(
    bucket: str,
    client_ip: str,
    *,
    max_requests: int,
    window_seconds: int,
    now: datetime | None = None,
) -> tuple[bool, int]:
    """Check whether ``client_ip`` is within ``max_requests`` in ``window_seconds``.

    Returns ``(allowed, retry_after_seconds)``.
    """
    if not client_ip or not _rate_limit_table_available():
        return True, 0

    current = now or _utc_now_naive()
    cutoff = current - timedelta(seconds=window_seconds)

    try:
        query = (
            AuthRateLimitEvent.select(AuthRateLimitEvent.created_at)
            .where(
                (AuthRateLimitEvent.bucket == bucket)
                & (AuthRateLimitEvent.client_ip == client_ip)
                & (AuthRateLimitEvent.created_at >= cutoff)
            )
            .order_by(AuthRateLimitEvent.created_at.asc())
        )
        rows = list(query)
    except Exception:
        logger.warning('Failed to query auth rate limit bucket %s', bucket, exc_info=True)
        return True, 0

    if len(rows) < max_requests:
        return True, 0

    # Time until the event that keeps the count at max_requests expires.
    oldest_blocking = rows[len(rows) - max_requests].created_at
    unlock_at = oldest_blocking + timedelta(seconds=window_seconds)
    retry_after = max(1, math.ceil((unlock_at - current).total_seconds()))
    return False, retry_after


def record_ip_rate_event(
    bucket: str,
    client_ip: str,
    *,
    now: datetime | None = None,
) -> None:
    if not client_ip or not _rate_limit_table_available():
        return
    current = now or _utc_now_naive()
    try:
        purge_old_rate_limit_events(now=current)
        AuthRateLimitEvent.create(
            bucket=bucket,
            client_ip=client_ip[:64],
            created_at=current,
        )
    except Exception:
        logger.warning('Failed to record auth rate limit event for %s', bucket, exc_info=True)


def check_login_ip_rate_limit(
    client_ip: str,
    *,
    max_failures: int | None = None,
    window_seconds: int | None = None,
    now: datetime | None = None,
) -> tuple[bool, int]:
    return check_ip_rate_limit(
        BUCKET_LOGIN_FAIL,
        client_ip,
        max_requests=max_failures if max_failures is not None else LOGIN_IP_MAX_FAILURES,
        window_seconds=window_seconds if window_seconds is not None else LOGIN_IP_RATE_WINDOW_SECONDS,
        now=now,
    )


def record_login_ip_failure(client_ip: str, *, now: datetime | None = None) -> None:
    record_ip_rate_event(BUCKET_LOGIN_FAIL, client_ip, now=now)


def check_and_record_captcha_ip_rate_limit(
    client_ip: str,
    *,
    max_requests: int | None = None,
    window_seconds: int | None = None,
    now: datetime | None = None,
) -> tuple[bool, int]:
    allowed, retry_after = check_ip_rate_limit(
        BUCKET_CAPTCHA_REQ,
        client_ip,
        max_requests=max_requests if max_requests is not None else LOGIN_CAPTCHA_IP_MAX_REQUESTS,
        window_seconds=window_seconds if window_seconds is not None else LOGIN_CAPTCHA_IP_WINDOW_SECONDS,
        now=now,
    )
    if allowed:
        record_ip_rate_event(BUCKET_CAPTCHA_REQ, client_ip, now=now)
    return allowed, retry_after


def get_account_lock_remaining_seconds(
    user: User,
    *,
    now: datetime | None = None,
) -> int:
    locked_until = getattr(user, 'locked_until', None)
    if not locked_until:
        return 0
    current = now or _utc_now_naive()
    remaining = (locked_until - current).total_seconds()
    return max(0, math.ceil(remaining))


def record_account_login_failure(
    user: User,
    *,
    max_attempts: int | None = None,
    lockout_seconds: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Increment consecutive failed login counter and lock account if threshold reached."""
    threshold = max_attempts if max_attempts is not None else LOGIN_MAX_FAILED_ATTEMPTS
    duration = lockout_seconds if lockout_seconds is not None else LOGIN_LOCKOUT_SECONDS
    current = now or _utc_now_naive()

    locked_until = getattr(user, 'locked_until', None)
    attempts = int(getattr(user, 'failed_login_attempts', 0) or 0)
    if locked_until and locked_until <= current:
        attempts = 0
        user.locked_until = None

    attempts += 1
    user.failed_login_attempts = attempts
    newly_locked = False
    if attempts >= threshold:
        user.locked_until = current + timedelta(seconds=duration)
        newly_locked = True
    user.save()

    return {
        'attempts': attempts,
        'max_attempts': threshold,
        'remaining_attempts': max(0, threshold - attempts),
        'locked': newly_locked or get_account_lock_remaining_seconds(user, now=current) > 0,
        'newly_locked': newly_locked,
        'lock_remaining_seconds': get_account_lock_remaining_seconds(user, now=current),
        'locked_until': user.locked_until,
    }


def clear_account_login_failures(user: User) -> bool:
    """Reset failed attempt counter and lift any active lockout on the user."""
    changed = bool(
        int(getattr(user, 'failed_login_attempts', 0) or 0) > 0
        or getattr(user, 'locked_until', None) is not None
    )
    user.failed_login_attempts = 0
    user.locked_until = None
    return changed


def format_wait_minutes(seconds: int) -> int:
    return max(1, math.ceil(max(1, int(seconds)) / 60))
