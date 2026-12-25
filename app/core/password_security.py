"""Password hashing, migration, and weak-password detection."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash

PASSWORD_HASH_METHOD = 'pbkdf2:sha256:600000'
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 64
PASSWORD_MIN_CATEGORIES = 3

LEGACY_DEFAULT_ADMIN_HASH = hashlib.sha256(b'admin123').hexdigest()

_COMMON_WEAK_PASSWORDS = frozenset({
    'admin',
    'admin123',
    'admin1234',
    'admin12345',
    'admin@123',
    'admin@1234',
    'admin#123',
    'admin!123',
    'administrator',
    'root123',
    'root1234',
    'root@123',
    'root@1234',
    'password',
    'password1',
    'password12',
    'password123',
    'password@123',
    'passw0rd',
    'p@ssword',
    'p@ssw0rd',
    'p@ssw0rd1',
    'qwerty',
    'qwerty123',
    'qwerty1234',
    'qwertyuiop',
    '12345678',
    '123456789',
    '1234567890',
    '87654321',
    '987654321',
    '00000000',
    '11111111',
    '88888888',
    'abc12345',
    'abc123456',
    'abcd1234',
    'abcd@1234',
    'a1b2c3d4',
    '1q2w3e4r',
    '1q2w3e4r5t',
    '1qaz2wsx',
    '1qaz@wsx',
    'qazwsxedc',
    'zxcvbnm1',
    'zxcvbnm123',
    'welcome1',
    'welcome123',
    'welcome@123',
    'changeme',
    'changeme1',
    'changeme123',
    'letmein1',
    'letmein123',
    'iloveyou',
    'iloveyou1',
    'test1234',
    'test@123',
    'test@1234',
    'user1234',
    'user@123',
    'guest123',
    'guest1234',
    'video123',
    'video1234',
    'videoba123',
    'maquan123',
    'maquan@123',
    'default123',
    'system123',
    'operator123',
})

_LEET_TABLE = str.maketrans({
    '@': 'a',
    '4': 'a',
    '0': 'o',
    '1': 'i',
    '!': 'i',
    '3': 'e',
    '$': 's',
    '5': 's',
    '7': 't',
})

_KEYBOARD_ROWS = (
    'qwertyuiop',
    'asdfghjkl',
    'zxcvbnm',
    '1qaz2wsx3edc4rfv5tgb6yhn7ujm',
    '0p;/9ol.8ik,7ujm',
)

_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')


def hash_password(password: str) -> str:
    """Hash a plaintext password using salted PBKDF2-HMAC-SHA256."""
    return generate_password_hash(
        password,
        method=PASSWORD_HASH_METHOD,
        salt_length=16,
    )


def verify_password(stored_hash: str, password: str) -> tuple[bool, bool]:
    """Verify a password against a stored hash.

    Returns ``(is_valid, needs_rehash)``. Supports transparent migration from
    legacy unsalted SHA-256 hashes to PBKDF2-HMAC-SHA256.
    """
    if not stored_hash or not isinstance(password, str):
        return False, False

    if ':' in stored_hash and (
        stored_hash.startswith('pbkdf2:') or stored_hash.startswith('scrypt:')
    ):
        is_valid = check_password_hash(stored_hash, password)
        needs_rehash = is_valid and not stored_hash.startswith(f'{PASSWORD_HASH_METHOD}$')
        return is_valid, needs_rehash

    if _HEX64_RE.match(stored_hash):
        candidate = hashlib.sha256(password.encode('utf-8')).hexdigest()
        is_valid = hmac.compare_digest(stored_hash, candidate)
        return is_valid, is_valid

    return False, False


def _has_repeated_run(password: str, run_length: int = 4) -> bool:
    if len(password) < run_length:
        return False
    count = 1
    for idx in range(1, len(password)):
        if password[idx].lower() == password[idx - 1].lower():
            count += 1
            if count >= run_length:
                return True
        else:
            count = 1
    return False


def _has_sequential_run(password: str, run_length: int = 4) -> bool:
    lowered = password.lower()
    if len(lowered) < run_length:
        return False

    # Check ascending/descending alphanumeric runs (e.g. 1234, 4321, abcd, dcba).
    for idx in range(len(lowered) - run_length + 1):
        segment = lowered[idx:idx + run_length]
        if segment.isdigit() or segment.isalpha():
            diffs = [ord(segment[i + 1]) - ord(segment[i]) for i in range(run_length - 1)]
            if all(d == 1 for d in diffs) or all(d == -1 for d in diffs):
                return True

    # Check common keyboard adjacency runs of length >= 4 (forward or reverse).
    for row in _KEYBOARD_ROWS:
        reversed_row = row[::-1]
        for idx in range(len(lowered) - run_length + 1):
            segment = lowered[idx:idx + run_length]
            if segment in row or segment in reversed_row:
                return True

    return False


def _is_common_weak_password(password: str) -> bool:
    lowered = password.lower()
    if lowered in _COMMON_WEAK_PASSWORDS:
        return True
    stripped_edges = re.sub(r'^[^a-z0-9]+|[^a-z0-9]+$', '', lowered)
    if stripped_edges in _COMMON_WEAK_PASSWORDS:
        return True
    leet_normalized = lowered.translate(_LEET_TABLE)
    if leet_normalized in _COMMON_WEAK_PASSWORDS:
        return True
    return False


def validate_password_strength(
    password: Any,
    *,
    username: str | None = None,
    current_password: str | None = None,
) -> dict[str, Any]:
    """Validate password strength and return structured weak-password diagnostics."""
    errors: list[dict[str, str]] = []

    if not isinstance(password, str) or not password:
        return {
            'valid': False,
            'score': 0,
            'level': 'weak',
            'errors': [{'code': 'PASSWORD_REQUIRED', 'message': '新密码不能为空'}],
            'message': '新密码不能为空',
        }

    length = len(password)
    if length < PASSWORD_MIN_LENGTH:
        errors.append({
            'code': 'PASSWORD_TOO_SHORT',
            'message': f'密码长度不能少于 {PASSWORD_MIN_LENGTH} 位',
        })
    elif length > PASSWORD_MAX_LENGTH:
        errors.append({
            'code': 'PASSWORD_TOO_LONG',
            'message': f'密码长度不能超过 {PASSWORD_MAX_LENGTH} 位',
        })

    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in password):
        errors.append({
            'code': 'PASSWORD_CONTAINS_WHITESPACE',
            'message': '密码不能包含空格或控制字符',
        })

    has_upper = any('A' <= ch <= 'Z' for ch in password)
    has_lower = any('a' <= ch <= 'z' for ch in password)
    has_digit = any('0' <= ch <= '9' for ch in password)
    has_special = any(
        not ch.isalnum() and not ch.isspace() and 32 < ord(ch) < 127
        for ch in password
    )
    categories = int(has_upper) + int(has_lower) + int(has_digit) + int(has_special)

    if categories < PASSWORD_MIN_CATEGORIES:
        errors.append({
            'code': 'PASSWORD_COMPLEXITY',
            'message': '密码须至少包含大写字母、小写字母、数字和特殊字符中的 3 种',
        })

    normalized_user = (username or '').strip().lower()
    if len(normalized_user) >= 3:
        lowered = password.lower()
        if normalized_user in lowered or normalized_user[::-1] in lowered:
            errors.append({
                'code': 'PASSWORD_CONTAINS_USERNAME',
                'message': '密码不能包含用户名或其倒序',
            })

    if current_password is not None and password == current_password:
        errors.append({
            'code': 'PASSWORD_SAME_AS_CURRENT',
            'message': '新密码不能与当前密码相同',
        })

    if _is_common_weak_password(password):
        errors.append({
            'code': 'PASSWORD_COMMON_WEAK',
            'message': '密码过于常见，属于弱密码，请更换更复杂的密码',
        })

    if _has_repeated_run(password):
        errors.append({
            'code': 'PASSWORD_REPEATED_CHARS',
            'message': '密码不能包含 4 位及以上连续重复字符',
        })

    if _has_sequential_run(password):
        errors.append({
            'code': 'PASSWORD_SEQUENTIAL_PATTERN',
            'message': '密码不能包含 4 位及以上连续数字、字母或键盘序列',
        })

    # Compute an intuitive 0-4 strength score.
    score = 0
    if length >= PASSWORD_MIN_LENGTH:
        score += 1
    if categories >= PASSWORD_MIN_CATEGORIES:
        score += 1
    if length >= 12 and categories >= 3:
        score += 1
    if categories == 4 and length >= 10:
        score += 1
    if errors:
        score = min(score, 1)

    if score >= 3 and not errors:
        level = 'strong'
    elif score >= 2 and not errors:
        level = 'medium'
    else:
        level = 'weak'

    return {
        'valid': len(errors) == 0,
        'score': score,
        'level': level,
        'errors': errors,
        'message': errors[0]['message'] if errors else '',
    }
