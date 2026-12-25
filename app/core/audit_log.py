"""Security and administration audit logging service."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta
import io
import json
import logging
from typing import Any

from flask import has_request_context, request as flask_request
import peewee as pw

from app.config import AUDIT_LOG_RETENTION_DAYS
from app.core.database_models import AuditLog
from app.core.login_protection import extract_client_ip

logger = logging.getLogger(__name__)

AUDIT_ACTIONS: tuple[dict[str, str], ...] = (
    {'code': 'auth.login', 'category': 'auth', 'label_zh': '登录认证', 'label_en': 'Sign In'},
    {'code': 'auth.login_rate_limited', 'category': 'auth', 'label_zh': '登录触发限流', 'label_en': 'Login Rate Limited'},
    {'code': 'auth.account_locked', 'category': 'auth', 'label_zh': '账号触发锁定', 'label_en': 'Account Locked'},
    {'code': 'auth.change_password', 'category': 'auth', 'label_zh': '修改密码', 'label_en': 'Password Changed'},
    {'code': 'user.create', 'category': 'user', 'label_zh': '创建用户', 'label_en': 'User Created'},
    {'code': 'user.update', 'category': 'user', 'label_zh': '更新用户', 'label_en': 'User Updated'},
    {'code': 'user.delete', 'category': 'user', 'label_zh': '删除用户', 'label_en': 'User Deleted'},
    {'code': 'user.unlock', 'category': 'user', 'label_zh': '解锁账号', 'label_en': 'Account Unlocked'},
    {'code': 'api_key.create', 'category': 'api_key', 'label_zh': '创建 API Key', 'label_en': 'API Key Created'},
    {'code': 'api_key.update', 'category': 'api_key', 'label_zh': '变更 API Key 状态', 'label_en': 'API Key Updated'},
    {'code': 'script.upload', 'category': 'script', 'label_zh': '上传算法脚本', 'label_en': 'Script Uploaded'},
    {'code': 'script.update', 'category': 'script', 'label_zh': '更新算法脚本', 'label_en': 'Script Updated'},
    {'code': 'script.delete', 'category': 'script', 'label_zh': '删除算法脚本', 'label_en': 'Script Deleted'},
    {'code': 'system_setting.update', 'category': 'system', 'label_zh': '修改系统配置', 'label_en': 'System Setting Updated'},
)

_SENSITIVE_KEY_TOKENS = (
    'password',
    'passwd',
    'secret',
    'token',
    'api_key',
    'apikey',
    'key_hash',
    'private_key',
    'authorization',
)

_CSV_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def _audit_table_available() -> bool:
    try:
        database = AuditLog._meta.database
        return bool(database and database.table_exists(AuditLog._meta.table_name))
    except Exception:
        return False


def sanitize_audit_details(value: Any) -> Any:
    """Recursively mask any sensitive fields before persisting audit details."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            lowered = key_str.lower()
            if any(tok in lowered for tok in _SENSITIVE_KEY_TOKENS):
                cleaned[key_str] = '***'
            else:
                cleaned[key_str] = sanitize_audit_details(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_audit_details(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def record_audit_log(
    action: str,
    *,
    status: str = 'success',
    actor_user_id: int | None = None,
    actor_username: str | None = None,
    actor_role: str | None = None,
    target_type: str = '',
    target_id: Any = '',
    target_name: str = '',
    details: dict[str, Any] | None = None,
    client_ip: str | None = None,
    user_agent: str | None = None,
    created_at: datetime | None = None,
) -> AuditLog | None:
    """Persist an audit log entry safely without breaking the caller on failure."""
    if not _audit_table_available():
        return None

    req_user = None
    if has_request_context():
        req_user = getattr(flask_request, 'user', None)
        if client_ip is None:
            client_ip = extract_client_ip(flask_request)
        if user_agent is None:
            user_agent = (flask_request.headers.get('User-Agent') or '').strip()

    if isinstance(req_user, dict):
        if actor_user_id is None:
            actor_user_id = req_user.get('user_id')
        if actor_username is None:
            actor_username = req_user.get('username')
        if actor_role is None:
            actor_role = req_user.get('role')

    normalized_status = 'failure' if str(status).lower() == 'failure' else 'success'
    sanitized_details = sanitize_audit_details(details or {})

    try:
        return AuditLog.create(
            created_at=created_at or datetime.now(),
            actor_user_id=actor_user_id,
            actor_username=(str(actor_username or 'anonymous').strip() or 'anonymous')[:100],
            actor_role=str(actor_role or '')[:32],
            action=str(action)[:64],
            target_type=str(target_type or '')[:64],
            target_id=str(target_id if target_id is not None else '')[:128],
            target_name=str(target_name or '')[:255],
            status=normalized_status,
            client_ip=str(client_ip or '')[:64],
            user_agent=str(user_agent or '')[:255],
            details_json=json.dumps(sanitized_details, ensure_ascii=False),
        )
    except Exception:
        logger.warning('Failed to persist audit log for action %s', action, exc_info=True)
        return None


def serialize_audit_log(row: AuditLog) -> dict[str, Any]:
    try:
        details = json.loads(row.details_json) if row.details_json else {}
    except Exception:
        details = {}
    return {
        'id': row.id,
        'created_at': row.created_at.isoformat() if row.created_at else None,
        'actor_user_id': row.actor_user_id,
        'actor_username': row.actor_username,
        'actor_role': row.actor_role,
        'action': row.action,
        'target_type': row.target_type,
        'target_id': row.target_id,
        'target_name': row.target_name,
        'status': row.status,
        'client_ip': row.client_ip,
        'user_agent': row.user_agent,
        'details': details,
    }


def parse_iso_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone().replace(tzinfo=None)
    return parsed


def build_audit_log_query(
    *,
    action: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
):
    query = AuditLog.select()
    if action:
        query = query.where(AuditLog.action == action.strip())
    if status in ('success', 'failure'):
        query = query.where(AuditLog.status == status)
    if keyword:
        kw = keyword.strip()
        if kw:
            like = f'%{kw}%'
            query = query.where(
                (AuditLog.actor_username ** like)
                | (AuditLog.target_name ** like)
                | (AuditLog.target_id ** like)
                | (AuditLog.client_ip ** like)
                | (AuditLog.action ** like)
            )
    if start_time is not None:
        query = query.where(AuditLog.created_at >= start_time)
    if end_time is not None:
        query = query.where(AuditLog.created_at <= end_time)
    return query


def query_audit_logs(
    *,
    page: int = 1,
    page_size: int = 20,
    action: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> dict[str, Any]:
    page = max(1, int(page))
    page_size = max(1, min(100, int(page_size)))

    base_query = build_audit_log_query(
        action=action,
        status=status,
        keyword=keyword,
        start_time=start_time,
        end_time=end_time,
    )
    total = base_query.count()
    rows = list(
        base_query
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .paginate(page, page_size)
    )

    # Summary counts respecting all filters except status so the user can see success/failure split.
    summary_base = build_audit_log_query(
        action=action,
        status=None,
        keyword=keyword,
        start_time=start_time,
        end_time=end_time,
    )
    success_count = summary_base.where(AuditLog.status == 'success').count()
    failure_count = summary_base.where(AuditLog.status == 'failure').count()

    return {
        'items': [serialize_audit_log(row) for row in rows],
        'total': total,
        'page': page,
        'page_size': page_size,
        'summary': {
            'total': success_count + failure_count,
            'success': success_count,
            'failure': failure_count,
        },
        'actions': list(AUDIT_ACTIONS),
    }


def _safe_csv_cell(value: Any) -> str:
    text = '' if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def render_audit_logs_csv(
    *,
    action: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    limit: int = 10000,
) -> str:
    query = (
        build_audit_log_query(
            action=action,
            status=status,
            keyword=keyword,
            start_time=start_time,
            end_time=end_time,
        )
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(max(1, min(50000, int(limit))))
    )

    buf = io.StringIO()
    buf.write('\ufeff')
    writer = csv.writer(buf)
    writer.writerow([
        'ID',
        'Time',
        'Actor',
        'Role',
        'Action',
        'Status',
        'Target Type',
        'Target ID',
        'Target Name',
        'Client IP',
        'User Agent',
        'Details',
    ])
    for row in query:
        writer.writerow([
            row.id,
            row.created_at.isoformat() if row.created_at else '',
            _safe_csv_cell(row.actor_username),
            _safe_csv_cell(row.actor_role),
            _safe_csv_cell(row.action),
            _safe_csv_cell(row.status),
            _safe_csv_cell(row.target_type),
            _safe_csv_cell(row.target_id),
            _safe_csv_cell(row.target_name),
            _safe_csv_cell(row.client_ip),
            _safe_csv_cell(row.user_agent),
            _safe_csv_cell(row.details_json),
        ])
    return buf.getvalue()


def cleanup_expired_audit_logs(retention_days: int | None = None) -> int:
    days = AUDIT_LOG_RETENTION_DAYS if retention_days is None else int(retention_days)
    if days <= 0 or not _audit_table_available():
        return 0
    cutoff = datetime.now() - timedelta(days=days)
    return AuditLog.delete().where(AuditLog.created_at < cutoff).execute()
