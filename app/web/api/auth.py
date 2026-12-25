import os
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any

import jwt
import peewee as pw
from flask import Blueprint, jsonify, make_response, request

from app.core.audit_log import record_audit_log
from app.core.captcha import create_captcha_challenge, verify_and_consume_captcha
from app.core.database_models import User
from app.core.login_protection import (
    check_and_record_captcha_ip_rate_limit,
    check_login_ip_rate_limit,
    clear_account_login_failures,
    extract_client_ip,
    format_wait_minutes,
    get_account_lock_remaining_seconds,
    record_account_login_failure,
    record_login_ip_failure,
)
from app.core.password_security import (
    hash_password,
    validate_password_strength,
    verify_password,
)

auth_bp = Blueprint('auth', __name__, url_prefix='/api/auth')

SECRET_KEY = os.environ.get('JWT_SECRET', 'your-secret-key-change-in-production')
TOKEN_EXPIRE_HOURS = 24


def generate_token(user_id, username, role, token_version=None):
    payload = {
        'user_id': user_id,
        'username': username,
        'role': role,
        'exp': datetime.now(timezone.utc) + timedelta(hours=TOKEN_EXPIRE_HOURS),
    }
    if token_version is not None:
        payload['tv'] = int(token_version)
    return jwt.encode(payload, SECRET_KEY, algorithm='HS256')


def verify_token(token):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=['HS256'])
        return payload
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


def _serialize_user(user: User, *, include_admin_fields: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        'id': user.id,
        'username': user.username,
        'role': user.role,
        'must_change_password': bool(getattr(user, 'must_change_password', False)),
        'last_login': user.last_login.isoformat() if user.last_login else None,
        'password_changed_at': (
            user.password_changed_at.isoformat()
            if getattr(user, 'password_changed_at', None)
            else None
        ),
    }
    if include_admin_fields:
        lock_remaining = get_account_lock_remaining_seconds(user)
        locked_until = getattr(user, 'locked_until', None)
        data['enabled'] = bool(user.enabled)
        data['created_at'] = user.created_at.isoformat() if user.created_at else None
        data['failed_login_attempts'] = int(getattr(user, 'failed_login_attempts', 0) or 0)
        data['locked'] = lock_remaining > 0
        data['lock_remaining_seconds'] = lock_remaining
        data['locked_until'] = (
            locked_until.isoformat() if lock_remaining > 0 and locked_until else None
        )
    return data


def require_auth(f=None, *, allow_password_change_required: bool = False):
    def decorator(view_func):
        @wraps(view_func)
        def decorated(*args, **kwargs):
            auth_header = request.headers.get('Authorization')
            if not auth_header or not auth_header.startswith('Bearer '):
                return jsonify({'error': 'Unauthorized'}), 401

            token = auth_header.split(' ', 1)[1]
            payload = verify_token(token)
            if not payload:
                return jsonify({'error': 'Invalid token'}), 401

            try:
                user = User.get_by_id(payload['user_id'])
            except User.DoesNotExist:
                return jsonify({'error': 'Invalid token'}), 401

            if not user.enabled:
                return jsonify({'error': 'User disabled'}), 403

            current_tv = int(getattr(user, 'token_version', 1) or 1)
            token_tv = payload.get('tv')
            if token_tv is not None:
                if int(token_tv) != current_tv:
                    return jsonify({'error': 'Invalid token'}), 401
            elif current_tv > 1:
                return jsonify({'error': 'Invalid token'}), 401

            must_change = bool(getattr(user, 'must_change_password', False))
            if must_change and not allow_password_change_required:
                return jsonify({
                    'success': False,
                    'error': '首次登录请先修改密码',
                    'code': 'PASSWORD_CHANGE_REQUIRED',
                }), 403

            request.user = {
                'user_id': user.id,
                'username': user.username,
                'role': user.role,
                'must_change_password': must_change,
            }
            return view_func(*args, **kwargs)

        return decorated

    if f is not None:
        return decorator(f)
    return decorator


def require_admin(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if request.user.get('role') != 'admin':
            return jsonify({'error': 'Forbidden'}), 403
        return f(*args, **kwargs)
    return decorated


def forbidden(message='Forbidden'):
    return jsonify({'error': message}), 403


def is_admin_user() -> bool:
    return getattr(request, 'user', {}).get('role') == 'admin'


def current_username(default: str | None = None) -> str | None:
    return getattr(request, 'user', {}).get('username', default)


def resolve_owner_field(model_or_field: Any, owner_field: str = 'created_by'):
    if isinstance(model_or_field, pw.Field):
        return model_or_field
    return getattr(model_or_field, owner_field)


def apply_owner_scope(query, model_or_field: Any, owner_field: str = 'created_by'):
    if is_admin_user():
        return query

    owner = current_username()
    if not owner:
        return query.where(pw.SQL('1 = 0'))

    field = resolve_owner_field(model_or_field, owner_field=owner_field)
    return query.where(field == owner)


def ensure_resource_owner(resource: Any, owner_field: str = 'created_by') -> bool:
    if is_admin_user():
        return True
    return getattr(resource, owner_field, None) == current_username()


def require_resource_owner(resource: Any, owner_field: str = 'created_by'):
    if ensure_resource_owner(resource, owner_field=owner_field):
        return None
    return forbidden()


@auth_bp.route('/captcha', methods=['GET'])
def get_login_captcha():
    client_ip = extract_client_ip(request)
    allowed, retry_after = check_and_record_captcha_ip_rate_limit(client_ip)
    if not allowed:
        response = make_response(jsonify({
            'success': False,
            'error': '验证码请求过于频繁，请稍后重试',
            'code': 'CAPTCHA_RATE_LIMITED',
            'retry_after': retry_after,
        }), 429)
        response.headers['Retry-After'] = str(retry_after)
        return response

    challenge = create_captcha_challenge(SECRET_KEY)
    response = make_response(jsonify({
        'success': True,
        **challenge,
    }))
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    return response


@auth_bp.route('/login', methods=['POST'])
def login():
    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    captcha_id = data.get('captcha_id')
    captcha_code = data.get('captcha_code')
    client_ip = extract_client_ip(request)

    allowed, ip_retry_after = check_login_ip_rate_limit(client_ip)
    if not allowed:
        wait_min = format_wait_minutes(ip_retry_after)
        record_audit_log(
            'auth.login_rate_limited',
            status='failure',
            actor_username=username or 'anonymous',
            target_type='user',
            target_name=username,
            details={'reason': 'ip_rate_limited', 'retry_after': ip_retry_after},
            client_ip=client_ip,
        )
        response = make_response(jsonify({
            'success': False,
            'error': f'登录失败次数过多，当前 IP 已临时限流，请于 {wait_min} 分钟后重试',
            'code': 'LOGIN_RATE_LIMITED',
            'retry_after': ip_retry_after,
        }), 429)
        response.headers['Retry-After'] = str(ip_retry_after)
        return response

    if not username or not password:
        return jsonify({
            'success': False,
            'error': '用户名和密码不能为空',
            'code': 'CREDENTIALS_REQUIRED',
        }), 400

    captcha_ok, captcha_err_code, captcha_err_msg = verify_and_consume_captcha(
        captcha_id,
        captcha_code,
        SECRET_KEY,
    )
    if not captcha_ok:
        record_login_ip_failure(client_ip)
        record_audit_log(
            'auth.login',
            status='failure',
            actor_username=username,
            target_type='user',
            target_name=username,
            details={'reason': (captcha_err_code or 'CAPTCHA_INVALID').lower()},
            client_ip=client_ip,
        )
        return jsonify({
            'success': False,
            'error': captcha_err_msg,
            'code': captcha_err_code,
        }), 400

    user = User.select().where(User.username == username).first()
    if not user:
        record_login_ip_failure(client_ip)
        record_audit_log(
            'auth.login',
            status='failure',
            actor_username=username,
            target_type='user',
            target_name=username,
            details={'reason': 'invalid_credentials'},
            client_ip=client_ip,
        )
        return jsonify({
            'success': False,
            'error': '用户名或密码错误',
            'code': 'INVALID_CREDENTIALS',
        }), 401

    lock_remaining = get_account_lock_remaining_seconds(user)
    if lock_remaining > 0:
        wait_min = format_wait_minutes(lock_remaining)
        record_login_ip_failure(client_ip)
        record_audit_log(
            'auth.login',
            status='failure',
            actor_user_id=user.id,
            actor_username=user.username,
            actor_role=user.role,
            target_type='user',
            target_id=user.id,
            target_name=user.username,
            details={'reason': 'account_locked', 'retry_after': lock_remaining},
            client_ip=client_ip,
        )
        response = make_response(jsonify({
            'success': False,
            'error': f'账号因多次登录失败已临时锁定，请于 {wait_min} 分钟后重试或联系管理员解锁',
            'code': 'ACCOUNT_LOCKED',
            'retry_after': lock_remaining,
        }), 423)
        response.headers['Retry-After'] = str(lock_remaining)
        return response

    valid_password, needs_rehash = verify_password(user.password_hash, password)
    if not valid_password:
        record_login_ip_failure(client_ip)
        failure_state = record_account_login_failure(user)
        record_audit_log(
            'auth.login',
            status='failure',
            actor_user_id=user.id,
            actor_username=user.username,
            actor_role=user.role,
            target_type='user',
            target_id=user.id,
            target_name=user.username,
            details={
                'reason': 'invalid_credentials',
                'failed_attempts': failure_state['attempts'],
                'locked': failure_state['locked'],
            },
            client_ip=client_ip,
        )
        if failure_state['locked']:
            lock_secs = failure_state['lock_remaining_seconds']
            wait_min = format_wait_minutes(lock_secs)
            record_audit_log(
                'auth.account_locked',
                status='failure',
                actor_user_id=user.id,
                actor_username=user.username,
                actor_role=user.role,
                target_type='user',
                target_id=user.id,
                target_name=user.username,
                details={
                    'failed_attempts': failure_state['attempts'],
                    'lockout_seconds': lock_secs,
                },
                client_ip=client_ip,
            )
            response = make_response(jsonify({
                'success': False,
                'error': f'密码连续错误次数过多，账号已临时锁定 {wait_min} 分钟，请稍后重试或联系管理员解锁',
                'code': 'ACCOUNT_LOCKED',
                'retry_after': lock_secs,
            }), 423)
            response.headers['Retry-After'] = str(lock_secs)
            return response

        return jsonify({
            'success': False,
            'error': '用户名或密码错误',
            'code': 'INVALID_CREDENTIALS',
        }), 401

    if not user.enabled:
        record_audit_log(
            'auth.login',
            status='failure',
            actor_user_id=user.id,
            actor_username=user.username,
            actor_role=user.role,
            target_type='user',
            target_id=user.id,
            target_name=user.username,
            details={'reason': 'account_disabled'},
            client_ip=client_ip,
        )
        return jsonify({
            'success': False,
            'error': '用户已被禁用',
            'code': 'ACCOUNT_DISABLED',
        }), 403

    clear_account_login_failures(user)
    if needs_rehash:
        user.password_hash = hash_password(password)
    user.last_login = datetime.now()
    user.save()

    record_audit_log(
        'auth.login',
        status='success',
        actor_user_id=user.id,
        actor_username=user.username,
        actor_role=user.role,
        target_type='user',
        target_id=user.id,
        target_name=user.username,
        details={
            'must_change_password': bool(getattr(user, 'must_change_password', False)),
            'hash_upgraded': bool(needs_rehash),
        },
        client_ip=client_ip,
    )

    token = generate_token(
        user.id,
        user.username,
        user.role,
        token_version=int(getattr(user, 'token_version', 1) or 1),
    )

    return jsonify({
        'success': True,
        'token': token,
        'must_change_password': bool(getattr(user, 'must_change_password', False)),
        'user': _serialize_user(user),
    })


@auth_bp.route('/current', methods=['GET'])
@require_auth(allow_password_change_required=True)
def get_current_user():
    user_id = request.user['user_id']
    user = User.get_by_id(user_id)

    return jsonify({
        'success': True,
        'user': _serialize_user(user),
    })


@auth_bp.route('/change-password', methods=['POST'])
@require_auth(allow_password_change_required=True)
def change_password():
    data = request.get_json(silent=True) or {}
    current_password = data.get('current_password') or ''
    new_password = data.get('new_password') or ''
    confirm_password = data.get('confirm_password')

    if not current_password or not new_password:
        return jsonify({
            'success': False,
            'error': '当前密码和新密码不能为空',
            'code': 'PASSWORD_FIELDS_REQUIRED',
        }), 400

    if confirm_password is not None and confirm_password != new_password:
        return jsonify({
            'success': False,
            'error': '两次输入的新密码不一致',
            'code': 'PASSWORD_CONFIRM_MISMATCH',
        }), 400

    user = User.get_by_id(request.user['user_id'])
    was_first_login = bool(getattr(user, 'must_change_password', False))
    valid_current, _ = verify_password(user.password_hash, current_password)
    if not valid_current:
        record_audit_log(
            'auth.change_password',
            status='failure',
            target_type='user',
            target_id=user.id,
            target_name=user.username,
            details={'reason': 'invalid_current_password', 'was_first_login': was_first_login},
        )
        return jsonify({
            'success': False,
            'error': '当前密码不正确',
            'code': 'INVALID_CURRENT_PASSWORD',
        }), 400

    strength = validate_password_strength(
        new_password,
        username=user.username,
        current_password=current_password,
    )
    if not strength['valid']:
        record_audit_log(
            'auth.change_password',
            status='failure',
            target_type='user',
            target_id=user.id,
            target_name=user.username,
            details={
                'reason': 'weak_password',
                'rule_codes': [item['code'] for item in strength['errors']],
                'was_first_login': was_first_login,
            },
        )
        return jsonify({
            'success': False,
            'error': strength['message'],
            'code': 'WEAK_PASSWORD',
            'details': strength['errors'],
            'strength': strength,
        }), 400

    now = datetime.now()
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.password_changed_at = now
    user.token_version = int(getattr(user, 'token_version', 1) or 1) + 1
    clear_account_login_failures(user)
    user.save()

    record_audit_log(
        'auth.change_password',
        status='success',
        target_type='user',
        target_id=user.id,
        target_name=user.username,
        details={'was_first_login': was_first_login, 'strength_level': strength['level']},
    )

    new_token = generate_token(
        user.id,
        user.username,
        user.role,
        token_version=user.token_version,
    )

    return jsonify({
        'success': True,
        'token': new_token,
        'user': _serialize_user(user),
    })


@auth_bp.route('/users', methods=['GET'])
@require_auth
@require_admin
def list_users():
    users = User.select()
    return jsonify({
        'success': True,
        'users': [_serialize_user(u, include_admin_fields=True) for u in users],
    })


@auth_bp.route('/users', methods=['POST'])
@require_auth
@require_admin
def create_user():
    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    role = data.get('role', 'user')
    must_change_password = bool(data.get('must_change_password', True))

    if not username or not password:
        return jsonify({'success': False, 'error': '用户名和密码不能为空'}), 400

    if User.select().where(User.username == username).exists():
        return jsonify({'success': False, 'error': '用户名已存在'}), 400

    strength = validate_password_strength(password, username=username)
    if not strength['valid']:
        return jsonify({
            'success': False,
            'error': strength['message'],
            'code': 'WEAK_PASSWORD',
            'details': strength['errors'],
        }), 400

    user = User.create(
        username=username,
        password_hash=hash_password(password),
        role=role,
        created_at=datetime.now(),
        must_change_password=must_change_password,
        token_version=1,
    )

    record_audit_log(
        'user.create',
        status='success',
        target_type='user',
        target_id=user.id,
        target_name=user.username,
        details={'role': user.role, 'must_change_password': must_change_password},
    )

    return jsonify({
        'success': True,
        'user': _serialize_user(user, include_admin_fields=True),
    })


@auth_bp.route('/users/<int:user_id>', methods=['PUT'])
@require_auth
@require_admin
def update_user(user_id):
    data = request.get_json(silent=True) or {}
    try:
        user = User.get_by_id(user_id)
    except User.DoesNotExist:
        return jsonify({'success': False, 'error': '用户不存在'}), 404

    changed_fields: list[str] = []

    if 'password' in data and data['password']:
        new_password = data['password']
        strength = validate_password_strength(new_password, username=user.username)
        if not strength['valid']:
            return jsonify({
                'success': False,
                'error': strength['message'],
                'code': 'WEAK_PASSWORD',
                'details': strength['errors'],
            }), 400
        user.password_hash = hash_password(new_password)
        user.password_changed_at = datetime.now()
        user.token_version = int(getattr(user, 'token_version', 1) or 1) + 1
        clear_account_login_failures(user)
        changed_fields.append('password_reset')
        if user.id != request.user['user_id']:
            user.must_change_password = bool(data.get('must_change_password', True))
            changed_fields.append('must_change_password')
    elif 'must_change_password' in data and user.id != request.user['user_id']:
        user.must_change_password = bool(data['must_change_password'])
        changed_fields.append('must_change_password')

    if 'role' in data and data['role'] != user.role:
        user.role = data['role']
        changed_fields.append('role')

    if 'enabled' in data:
        next_enabled = bool(data['enabled'])
        if user.id == request.user['user_id'] and not next_enabled:
            return jsonify({'success': False, 'error': '不能禁用自己'}), 400
        if next_enabled != user.enabled:
            if not next_enabled and user.enabled:
                user.token_version = int(getattr(user, 'token_version', 1) or 1) + 1
            user.enabled = next_enabled
            changed_fields.append('enabled')

    user.save()

    record_audit_log(
        'user.update',
        status='success',
        target_type='user',
        target_id=user.id,
        target_name=user.username,
        details={
            'changed_fields': changed_fields,
            'role': user.role,
            'enabled': bool(user.enabled),
            'must_change_password': bool(user.must_change_password),
        },
    )

    return jsonify({
        'success': True,
        'user': _serialize_user(user, include_admin_fields=True),
    })


@auth_bp.route('/users/<int:user_id>/unlock', methods=['POST'])
@require_auth
@require_admin
def unlock_user(user_id):
    try:
        user = User.get_by_id(user_id)
    except User.DoesNotExist:
        return jsonify({'success': False, 'error': '用户不存在'}), 404

    previous_attempts = int(getattr(user, 'failed_login_attempts', 0) or 0)
    was_locked = get_account_lock_remaining_seconds(user) > 0
    clear_account_login_failures(user)
    user.save()

    record_audit_log(
        'user.unlock',
        status='success',
        target_type='user',
        target_id=user.id,
        target_name=user.username,
        details={'was_locked': was_locked, 'previous_failed_attempts': previous_attempts},
    )

    return jsonify({
        'success': True,
        'user': _serialize_user(user, include_admin_fields=True),
    })


@auth_bp.route('/users/<int:user_id>', methods=['DELETE'])
@require_auth
@require_admin
def delete_user(user_id):
    if user_id == request.user['user_id']:
        return jsonify({'success': False, 'error': '不能删除自己'}), 400

    try:
        user = User.get_by_id(user_id)
    except User.DoesNotExist:
        return jsonify({'success': False, 'error': '用户不存在'}), 404
    deleted_username = user.username
    deleted_role = user.role
    user.delete_instance()

    record_audit_log(
        'user.delete',
        status='success',
        target_type='user',
        target_id=user_id,
        target_name=deleted_username,
        details={'role': deleted_role},
    )

    return jsonify({'success': True})
