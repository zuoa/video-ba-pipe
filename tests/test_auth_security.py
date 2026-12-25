from datetime import datetime, timedelta, timezone
import base64
import hashlib

from flask import Flask, jsonify
import peewee as pw
import pytest

from app.core import audit_log as audit_module
from app.core import captcha as captcha_module
from app.core import login_protection as protection_module
from app.core.database_models import AuditLog, AuthCaptcha, AuthRateLimitEvent, User
from app.core.password_security import (
    LEGACY_DEFAULT_ADMIN_HASH,
    hash_password,
    validate_password_strength,
    verify_password,
)
from app.web.api import auth as auth_module
from app.web.api.audit_logs import audit_logs_bp
from app.web.api.auth import auth_bp, generate_token, require_auth


@pytest.fixture()
def auth_client(tmp_path):
    test_db = pw.SqliteDatabase(str(tmp_path / 'auth_security.db'))
    models = [User, AuthCaptcha, AuthRateLimitEvent, AuditLog]
    original_db = User._meta.database

    test_db.bind(models, bind_refs=False, bind_backrefs=False)
    test_db.connect(reuse_if_open=True)
    test_db.create_tables(models)

    app = Flask(__name__)
    app.register_blueprint(auth_bp)
    app.register_blueprint(audit_logs_bp)

    @app.route('/api/protected-ping', methods=['GET'])
    @require_auth
    def protected_ping():
        return jsonify({'success': True, 'user': auth_module.current_username()})

    try:
        yield app.test_client(), test_db
    finally:
        test_db.drop_tables(models)
        test_db.close()
        original_db.bind(models, bind_refs=False, bind_backrefs=False)


def _issue_captcha_with_known_code(client, monkeypatch, code='A7K3'):
    monkeypatch.setattr(captcha_module, 'generate_captcha_code', lambda length=4: code)
    resp = client.get('/api/auth/captcha')
    assert resp.status_code == 200
    assert 'no-store' in resp.headers.get('Cache-Control', '')
    data = resp.get_json()
    assert data['success'] is True
    assert data['captcha_id']
    assert data['image'].startswith('data:image/png;base64,')
    raw_png = base64.b64decode(data['image'].split(',', 1)[1])
    assert raw_png.startswith(b'\x89PNG\r\n\x1a\n')
    return data['captcha_id'], code


def test_captcha_code_contains_letters_and_digits_without_ambiguous_chars():
    ambiguous = set('0O1IL')
    for _ in range(50):
        code = captcha_module.generate_captcha_code()
        assert len(code) == 4
        assert any(c.isalpha() for c in code)
        assert any(c.isdigit() for c in code)
        assert not (set(code) & ambiguous)


@pytest.mark.parametrize(
    ('password', 'username', 'current_password', 'expected_code'),
    [
        ('', 'alice', None, 'PASSWORD_REQUIRED'),
        ('Ab1!', 'alice', None, 'PASSWORD_TOO_SHORT'),
        ('A' * 65 + 'b1!', 'alice', None, 'PASSWORD_TOO_LONG'),
        ('Ab1! efgh', 'alice', None, 'PASSWORD_CONTAINS_WHITESPACE'),
        ('abcdefgh12', 'alice', None, 'PASSWORD_COMPLEXITY'),
        ('MyAlice#99', 'alice', None, 'PASSWORD_CONTAINS_USERNAME'),
        ('MyEcila#99', 'alice', None, 'PASSWORD_CONTAINS_USERNAME'),
        ('Vbp#2026!Safe', 'alice', 'Vbp#2026!Safe', 'PASSWORD_SAME_AS_CURRENT'),
        ('Admin@123', 'operator', None, 'PASSWORD_COMMON_WEAK'),
        ('P@ssw0rd', 'operator', None, 'PASSWORD_COMMON_WEAK'),
        ('Aaaa#9021', 'operator', None, 'PASSWORD_REPEATED_CHARS'),
        ('Safe1234!K', 'operator', None, 'PASSWORD_SEQUENTIAL_PATTERN'),
        ('Qwer#9021', 'operator', None, 'PASSWORD_SEQUENTIAL_PATTERN'),
        ('Dcba#9021', 'operator', None, 'PASSWORD_SEQUENTIAL_PATTERN'),
    ],
)
def test_weak_password_detection_rejects_weak_inputs(
    password,
    username,
    current_password,
    expected_code,
):
    result = validate_password_strength(
        password,
        username=username,
        current_password=current_password,
    )
    assert result['valid'] is False
    codes = {item['code'] for item in result['errors']}
    assert expected_code in codes


def test_weak_password_detection_accepts_strong_passwords():
    for candidate in ('Vbp#2026!Safe', 'Secur9$OpsK', 'K9m#Px72!Qr'):
        result = validate_password_strength(candidate, username='admin', current_password='Old#Pass99')
        assert result['valid'] is True
        assert result['level'] in ('medium', 'strong')
        assert result['errors'] == []


def test_login_requires_single_use_case_insensitive_captcha_and_migrates_legacy_hash(
    auth_client,
    monkeypatch,
):
    client, _ = auth_client
    legacy_user = User.create(
        username='legacy_admin',
        password_hash=hashlib.sha256(b'LegacyPass!9').hexdigest(),
        role='admin',
        created_at=datetime.now(),
        must_change_password=False,
    )

    # Missing captcha is rejected.
    resp = client.post('/api/auth/login', json={
        'username': 'legacy_admin',
        'password': 'LegacyPass!9',
    })
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'CAPTCHA_REQUIRED'

    # Wrong captcha consumes the challenge so it cannot be brute-forced.
    cid, code = _issue_captcha_with_known_code(client, monkeypatch, 'B8N4')
    resp = client.post('/api/auth/login', json={
        'username': 'legacy_admin',
        'password': 'LegacyPass!9',
        'captcha_id': cid,
        'captcha_code': 'ZZZZ',
    })
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'CAPTCHA_INVALID'

    # Re-trying the same captcha_id even with the correct code fails because it was consumed.
    resp = client.post('/api/auth/login', json={
        'username': 'legacy_admin',
        'password': 'LegacyPass!9',
        'captcha_id': cid,
        'captcha_code': code,
    })
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'CAPTCHA_EXPIRED'

    # Expired captcha is rejected.
    expired_cid, expired_code = _issue_captcha_with_known_code(client, monkeypatch, 'C9M5')
    AuthCaptcha.update(
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=10)
    ).where(AuthCaptcha.captcha_id == expired_cid).execute()
    resp = client.post('/api/auth/login', json={
        'username': 'legacy_admin',
        'password': 'LegacyPass!9',
        'captcha_id': expired_cid,
        'captcha_code': expired_code,
    })
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 'CAPTCHA_EXPIRED'

    # Valid lowercase captcha succeeds and transparently upgrades legacy SHA-256 hash.
    good_cid, good_code = _issue_captcha_with_known_code(client, monkeypatch, 'D4P7')
    resp = client.post('/api/auth/login', json={
        'username': 'legacy_admin',
        'password': 'LegacyPass!9',
        'captcha_id': good_cid,
        'captcha_code': good_code.lower(),
    })
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload['success'] is True
    assert payload['token']
    assert payload['must_change_password'] is False

    refreshed = User.get_by_id(legacy_user.id)
    assert refreshed.password_hash.startswith('pbkdf2:sha256:600000$')
    ok, needs_rehash = verify_password(refreshed.password_hash, 'LegacyPass!9')
    assert ok is True
    assert needs_rehash is False

    # Replaying a used captcha is rejected.
    replay = client.post('/api/auth/login', json={
        'username': 'legacy_admin',
        'password': 'LegacyPass!9',
        'captcha_id': good_cid,
        'captcha_code': good_code,
    })
    assert replay.status_code == 400
    assert replay.get_json()['code'] == 'CAPTCHA_EXPIRED'


def test_first_login_enforces_password_change_and_rotates_token(
    auth_client,
    monkeypatch,
):
    client, _ = auth_client
    User.create(
        username='admin',
        password_hash=hash_password('admin123'),
        role='admin',
        created_at=datetime.now(),
        must_change_password=True,
    )

    cid, code = _issue_captcha_with_known_code(client, monkeypatch, 'F6Q2')
    login_resp = client.post('/api/auth/login', json={
        'username': 'admin',
        'password': 'admin123',
        'captcha_id': cid,
        'captcha_code': code,
    })
    assert login_resp.status_code == 200
    login_data = login_resp.get_json()
    assert login_data['must_change_password'] is True
    assert login_data['user']['must_change_password'] is True
    first_token = login_data['token']
    headers = {'Authorization': f'Bearer {first_token}'}

    # Regular protected endpoints are blocked until password is changed.
    blocked = client.get('/api/protected-ping', headers=headers)
    assert blocked.status_code == 403
    assert blocked.get_json()['code'] == 'PASSWORD_CHANGE_REQUIRED'

    # /api/auth/current remains accessible so the UI can render the forced change gate.
    current_resp = client.get('/api/auth/current', headers=headers)
    assert current_resp.status_code == 200
    assert current_resp.get_json()['user']['must_change_password'] is True

    # Wrong current password is rejected.
    wrong_cur = client.post('/api/auth/change-password', headers=headers, json={
        'current_password': 'wrong-password',
        'new_password': 'Vbp#2026!Safe',
        'confirm_password': 'Vbp#2026!Safe',
    })
    assert wrong_cur.status_code == 400
    assert wrong_cur.get_json()['code'] == 'INVALID_CURRENT_PASSWORD'

    # Weak new password is rejected.
    weak_new = client.post('/api/auth/change-password', headers=headers, json={
        'current_password': 'admin123',
        'new_password': 'Admin@123',
        'confirm_password': 'Admin@123',
    })
    assert weak_new.status_code == 400
    assert weak_new.get_json()['code'] == 'WEAK_PASSWORD'
    assert weak_new.get_json()['details']

    # Strong new password succeeds, clears must_change_password, and issues a fresh token.
    change_resp = client.post('/api/auth/change-password', headers=headers, json={
        'current_password': 'admin123',
        'new_password': 'Vbp#2026!Safe',
        'confirm_password': 'Vbp#2026!Safe',
    })
    assert change_resp.status_code == 200
    change_data = change_resp.get_json()
    assert change_data['success'] is True
    assert change_data['user']['must_change_password'] is False
    new_token = change_data['token']
    assert new_token != first_token

    # Old token issued before password change is immediately invalidated.
    old_token_resp = client.get('/api/protected-ping', headers=headers)
    assert old_token_resp.status_code == 401

    # Fresh token accesses protected endpoints normally.
    new_headers = {'Authorization': f'Bearer {new_token}'}
    ok_resp = client.get('/api/protected-ping', headers=new_headers)
    assert ok_resp.status_code == 200
    assert ok_resp.get_json()['user'] == 'admin'


def test_admin_user_management_enforces_password_strength_and_first_login_flag(auth_client):
    client, _ = auth_client
    admin = User.create(
        username='admin',
        password_hash=hash_password('Vbp#2026!Safe'),
        role='admin',
        created_at=datetime.now(),
        must_change_password=False,
    )
    admin_headers = {'Authorization': f'Bearer {generate_token(admin.id, admin.username, admin.role, token_version=1)}'}

    # Weak initial password is rejected.
    weak_create = client.post('/api/auth/users', headers=admin_headers, json={
        'username': 'operator1',
        'password': 'password123',
        'role': 'user',
    })
    assert weak_create.status_code == 400
    assert weak_create.get_json()['code'] == 'WEAK_PASSWORD'

    # Strong initial password succeeds and marks user for first-login password change by default.
    good_create = client.post('/api/auth/users', headers=admin_headers, json={
        'username': 'operator1',
        'password': 'Init#2026!Op',
        'role': 'user',
    })
    assert good_create.status_code == 200
    created_user = good_create.get_json()['user']
    assert created_user['must_change_password'] is True

    # Admin resetting another user's password validates strength and revokes prior tokens.
    op_row = User.get_by_id(created_user['id'])
    op_row.must_change_password = False
    op_row.save()
    old_op_token = generate_token(op_row.id, op_row.username, op_row.role, token_version=op_row.token_version)

    reset_resp = client.put(f"/api/auth/users/{op_row.id}", headers=admin_headers, json={
        'password': 'Reset#2026!Op',
    })
    assert reset_resp.status_code == 200
    assert reset_resp.get_json()['user']['must_change_password'] is True

    # Old operator token is invalidated after admin reset.
    assert client.get('/api/protected-ping', headers={'Authorization': f'Bearer {old_op_token}'}).status_code == 401


def test_legacy_user_table_migration_backfills_first_login_flag(tmp_path, monkeypatch):
    from app import setup_database as setup_module

    legacy_db = pw.SqliteDatabase(str(tmp_path / 'legacy_users.db'))
    legacy_db.connect(reuse_if_open=True)
    legacy_db.execute_sql(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username VARCHAR(50) UNIQUE NOT NULL,
            password_hash VARCHAR(255) NOT NULL,
            role VARCHAR(20) NOT NULL DEFAULT 'user',
            created_at DATETIME NOT NULL,
            last_login DATETIME NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    now = datetime.now().isoformat()
    # 1. Default admin who logged in before but still uses default admin123 -> must change!
    legacy_db.execute_sql(
        "INSERT INTO users (username, password_hash, role, created_at, last_login, enabled) VALUES (?, ?, ?, ?, ?, ?)",
        ('admin', LEGACY_DEFAULT_ADMIN_HASH, 'admin', now, now, 1),
    )
    # 2. Brand-new user who never logged in -> must change!
    legacy_db.execute_sql(
        "INSERT INTO users (username, password_hash, role, created_at, last_login, enabled) VALUES (?, ?, ?, ?, ?, ?)",
        ('new_op', hashlib.sha256(b'Custom#9988').hexdigest(), 'user', now, None, 1),
    )
    # 3. Existing active user who already logged in with custom password -> keep False!
    legacy_db.execute_sql(
        "INSERT INTO users (username, password_hash, role, created_at, last_login, enabled) VALUES (?, ?, ?, ?, ?, ?)",
        ('active_op', hashlib.sha256(b'Custom#9988').hexdigest(), 'user', now, now, 1),
    )

    monkeypatch.setattr(setup_module, 'db', legacy_db)
    try:
        setup_module._ensure_user_columns()
        rows = {
            row[0]: (bool(row[1]), row[2], row[3], row[4])
            for row in legacy_db.execute_sql(
                "SELECT username, must_change_password, token_version, failed_login_attempts, locked_until FROM users"
            ).fetchall()
        }
        assert rows['admin'] == (True, 1, 0, None)
        assert rows['new_op'] == (True, 1, 0, None)
        assert rows['active_op'] == (False, 1, 0, None)
    finally:
        legacy_db.close()


def test_account_lockout_and_admin_unlock_flow(auth_client, monkeypatch):
    client, _ = auth_client
    monkeypatch.setattr(protection_module, 'LOGIN_MAX_FAILED_ATTEMPTS', 3)
    monkeypatch.setattr(protection_module, 'LOGIN_LOCKOUT_SECONDS', 600)

    admin = User.create(
        username='admin',
        password_hash=hash_password('Vbp#2026!Safe'),
        role='admin',
        created_at=datetime.now(),
        must_change_password=False,
    )
    target = User.create(
        username='operator_lock',
        password_hash=hash_password('Oper#2026!Safe'),
        role='user',
        created_at=datetime.now(),
        must_change_password=False,
    )

    # First two bad passwords return 401; third triggers 423 ACCOUNT_LOCKED.
    for attempt in range(3):
        cid, code = _issue_captcha_with_known_code(client, monkeypatch, f'A{attempt + 2}K3')
        resp = client.post(
            '/api/auth/login',
            json={
                'username': 'operator_lock',
                'password': 'WrongPassword!1',
                'captcha_id': cid,
                'captcha_code': code,
            },
            headers={'X-Real-IP': '10.0.0.21'},
        )
        if attempt < 2:
            assert resp.status_code == 401
        else:
            assert resp.status_code == 423
            assert resp.get_json()['code'] == 'ACCOUNT_LOCKED'
            assert int(resp.headers.get('Retry-After', '0')) > 0

    # Even with the correct password, locked account cannot sign in.
    cid, code = _issue_captcha_with_known_code(client, monkeypatch, 'M7N8')
    locked_resp = client.post(
        '/api/auth/login',
        json={
            'username': 'operator_lock',
            'password': 'Oper#2026!Safe',
            'captcha_id': cid,
            'captcha_code': code,
        },
        headers={'X-Real-IP': '10.0.0.21'},
    )
    assert locked_resp.status_code == 423
    assert locked_resp.get_json()['code'] == 'ACCOUNT_LOCKED'

    # Admin sees locked=True and can unlock the account.
    admin_headers = {
        'Authorization': f'Bearer {generate_token(admin.id, admin.username, admin.role, token_version=1)}'
    }
    list_resp = client.get('/api/auth/users', headers=admin_headers)
    assert list_resp.status_code == 200
    target_row = next(u for u in list_resp.get_json()['users'] if u['id'] == target.id)
    assert target_row['locked'] is True
    assert target_row['failed_login_attempts'] == 3

    unlock_resp = client.post(f'/api/auth/users/{target.id}/unlock', headers=admin_headers)
    assert unlock_resp.status_code == 200
    assert unlock_resp.get_json()['user']['locked'] is False
    assert unlock_resp.get_json()['user']['failed_login_attempts'] == 0

    # User can now sign in normally.
    cid, code = _issue_captcha_with_known_code(client, monkeypatch, 'P5Q9')
    ok_resp = client.post(
        '/api/auth/login',
        json={
            'username': 'operator_lock',
            'password': 'Oper#2026!Safe',
            'captcha_id': cid,
            'captcha_code': code,
        },
        headers={'X-Real-IP': '10.0.0.21'},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.get_json()['success'] is True

    # Audit log recorded lockout and admin unlock events.
    actions = [row.action for row in AuditLog.select().order_by(AuditLog.id.asc())]
    assert 'auth.account_locked' in actions
    assert 'user.unlock' in actions


def test_ip_rate_limiting_blocks_login_and_captcha_flood(auth_client, monkeypatch):
    client, _ = auth_client
    monkeypatch.setattr(protection_module, 'LOGIN_IP_MAX_FAILURES', 3)
    monkeypatch.setattr(protection_module, 'LOGIN_IP_RATE_WINDOW_SECONDS', 300)
    monkeypatch.setattr(protection_module, 'LOGIN_CAPTCHA_IP_MAX_REQUESTS', 5)
    monkeypatch.setattr(protection_module, 'LOGIN_CAPTCHA_IP_WINDOW_SECONDS', 60)

    # Trigger 3 failed login attempts from the same IP.
    for i in range(3):
        cid, _code = _issue_captcha_with_known_code(client, monkeypatch, f'K{i + 2}M4')
        resp = client.post(
            '/api/auth/login',
            json={
                'username': 'ghost',
                'password': 'bad',
                'captcha_id': cid,
                'captcha_code': 'ZZZZ',
            },
            headers={'X-Forwarded-For': '192.168.10.55, 10.0.0.1'},
        )
        assert resp.status_code == 400

    # 4th login attempt from the same IP is rate limited with 429.
    rate_limited = client.post(
        '/api/auth/login',
        json={'username': 'ghost', 'password': 'bad', 'captcha_id': 'x', 'captcha_code': 'AAAA'},
        headers={'X-Forwarded-For': '192.168.10.55'},
    )
    assert rate_limited.status_code == 429
    assert rate_limited.get_json()['code'] == 'LOGIN_RATE_LIMITED'
    assert int(rate_limited.headers.get('Retry-After', '0')) > 0

    # Captcha endpoint rate limit from a separate IP.
    for _ in range(5):
        r = client.get('/api/auth/captcha', headers={'X-Real-IP': '192.168.10.99'})
        assert r.status_code == 200
    r6 = client.get('/api/auth/captcha', headers={'X-Real-IP': '192.168.10.99'})
    assert r6.status_code == 429
    assert r6.get_json()['code'] == 'CAPTCHA_RATE_LIMITED'


def test_audit_log_api_filtering_redaction_and_safe_csv_export(auth_client):
    client, _ = auth_client
    admin = User.create(
        username='admin',
        password_hash=hash_password('Vbp#2026!Safe'),
        role='admin',
        created_at=datetime.now(),
        must_change_password=False,
    )
    operator = User.create(
        username='operator',
        password_hash=hash_password('Oper#2026!Safe'),
        role='user',
        created_at=datetime.now(),
        must_change_password=False,
    )

    admin_headers = {
        'Authorization': f'Bearer {generate_token(admin.id, admin.username, admin.role, token_version=1)}'
    }
    op_headers = {
        'Authorization': f'Bearer {generate_token(operator.id, operator.username, operator.role, token_version=1)}'
    }

    # Sensitive keys are masked automatically.
    audit_module.record_audit_log(
        'user.create',
        status='success',
        actor_user_id=admin.id,
        actor_username='admin',
        actor_role='admin',
        target_type='user',
        target_id='99',
        target_name='=HYPERLINK("http://evil")',
        details={'password': 'plain-secret-value', 'nested': {'api_key': 'sk-12345'}, 'role': 'user'},
        client_ip='10.1.2.3',
        user_agent='pytest-agent',
    )
    audit_module.record_audit_log(
        'auth.login',
        status='failure',
        actor_username='mallory',
        target_type='user',
        target_name='mallory',
        details={'reason': 'invalid_credentials'},
        client_ip='10.9.9.9',
    )

    # Non-admin users cannot access audit logs.
    assert client.get('/api/audit-logs', headers=op_headers).status_code == 403
    assert client.get('/api/audit-logs/export', headers=op_headers).status_code == 403

    # Admin queries and filters audit logs.
    resp = client.get('/api/audit-logs?action=user.create&status=success&q=10.1.2.3', headers=admin_headers)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['success'] is True
    assert data['total'] == 1
    item = data['items'][0]
    assert item['details']['password'] == '***'
    assert item['details']['nested']['api_key'] == '***'
    assert item['details']['role'] == 'user'
    assert data['summary']['success'] == 1

    # CSV export includes UTF-8 BOM and neutralizes CSV formula injection.
    csv_resp = client.get('/api/audit-logs/export', headers=admin_headers)
    assert csv_resp.status_code == 200
    assert 'text/csv' in csv_resp.headers['Content-Type']
    csv_text = csv_resp.get_data(as_text=True)
    assert csv_text.startswith('\ufeffID,Time,Actor')
    assert "'=HYPERLINK" in csv_text
    assert 'plain-secret-value' not in csv_text

