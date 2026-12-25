"""Alphanumeric login CAPTCHA generation, storage, and single-use verification."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import io
import os
import secrets
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from app.core.database_models import AuthCaptcha

CAPTCHA_LENGTH = 4
CAPTCHA_EXPIRE_SECONDS = 300

# Omit visually ambiguous characters: 0/O, 1/I/L.
CAPTCHA_LETTERS = 'ABCDEFGHJKMNPQRSTUVWXYZ'
CAPTCHA_DIGITS = '23456789'
CAPTCHA_ALPHABET = CAPTCHA_LETTERS + CAPTCHA_DIGITS


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)

_CANDIDATE_FONT_PATHS = (
    '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
    '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
    '/usr/share/fonts/truetype/freefont/FreeSansBold.ttf',
    '/System/Library/Fonts/Supplemental/Arial Bold.ttf',
    '/System/Library/Fonts/Helvetica.ttc',
)

_CHAR_PALETTE = (
    (20, 32, 43),    # --app-text / ink
    (25, 88, 78),    # deep mint teal
    (36, 76, 98),    # slate blue
    (68, 52, 92),    # muted indigo
)


def _load_captcha_font(size: int = 28) -> ImageFont.ImageFont:
    for font_path in _CANDIDATE_FONT_PATHS:
        if os.path.exists(font_path):
            try:
                return ImageFont.truetype(font_path, size=size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - Pillow < 10.1 fallback
        return ImageFont.load_default()


def generate_captcha_code(length: int = CAPTCHA_LENGTH) -> str:
    """Generate an alphanumeric code containing at least one letter and one digit."""
    length = max(4, int(length))
    chars = [
        secrets.choice(CAPTCHA_LETTERS),
        secrets.choice(CAPTCHA_DIGITS),
    ]
    chars.extend(secrets.choice(CAPTCHA_ALPHABET) for _ in range(length - 2))
    secrets.SystemRandom().shuffle(chars)
    return ''.join(chars)


def render_captcha_png_base64(code: str, width: int = 136, height: int = 48) -> str:
    """Render a crisp, human-readable PNG CAPTCHA as a base64 data URI."""
    rng = secrets.SystemRandom()
    bg_color = (244, 248, 249)
    image = Image.new('RGB', (width, height), bg_color)
    draw = ImageDraw.Draw(image)

    # Subtle technical grid to match the console aesthetic without hurting legibility.
    grid_color = (232, 239, 242)
    for x in range(12, width, 16):
        draw.line([(x, 0), (x, height)], fill=grid_color, width=1)
    for y in range(12, height, 16):
        draw.line([(0, y), (width, y)], fill=grid_color, width=1)

    # Soft interference lines behind characters.
    for _ in range(4):
        line_color = (
            rng.randint(175, 205),
            rng.randint(195, 218),
            rng.randint(200, 222),
        )
        start = (rng.randint(0, width // 3), rng.randint(4, height - 4))
        end = (rng.randint(width * 2 // 3, width), rng.randint(4, height - 4))
        draw.line([start, end], fill=line_color, width=1)

    font = _load_captcha_font(28)
    slot_width = (width - 16) / max(len(code), 1)

    for index, ch in enumerate(code):
        tile = Image.new('RGBA', (44, 44), (0, 0, 0, 0))
        tile_draw = ImageDraw.Draw(tile)
        color = rng.choice(_CHAR_PALETTE)
        bbox = tile_draw.textbbox((0, 0), ch, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        tx = (44 - text_w) // 2 - bbox[0]
        ty = (44 - text_h) // 2 - bbox[1]
        tile_draw.text((tx, ty), ch, font=font, fill=(*color, 255))

        angle = rng.uniform(-18.0, 18.0)
        rotated = tile.rotate(angle, resample=Image.BICUBIC, expand=False)

        paste_x = int(8 + index * slot_width + (slot_width - 44) / 2 + rng.randint(-2, 2))
        paste_y = int((height - 44) / 2 + rng.randint(-3, 3))
        image.paste(rotated, (paste_x, paste_y), rotated)

    # Light foreground speckle noise + one thin stroke.
    for _ in range(45):
        px = rng.randint(2, width - 3)
        py = rng.randint(2, height - 3)
        dot_color = (
            rng.randint(155, 205),
            rng.randint(175, 215),
            rng.randint(180, 218),
        )
        draw.point((px, py), fill=dot_color)

    draw.arc(
        [rng.randint(-10, 12), rng.randint(4, 16), width - rng.randint(4, 16), height + rng.randint(4, 14)],
        start=rng.randint(190, 230),
        end=rng.randint(310, 350),
        fill=(145, 188, 182),
        width=1,
    )

    buffer = io.BytesIO()
    image.save(buffer, format='PNG', optimize=True)
    encoded = base64.b64encode(buffer.getvalue()).decode('ascii')
    return f'data:image/png;base64,{encoded}'


def compute_captcha_hash(captcha_id: str, code: str, secret: str) -> str:
    """Compute a keyed HMAC digest for a captcha challenge."""
    normalized = f'{captcha_id}:{code.strip().upper()}'.encode('utf-8')
    return hmac.new(secret.encode('utf-8'), normalized, hashlib.sha256).hexdigest()


def purge_expired_captchas(now: datetime | None = None) -> int:
    """Remove expired captcha challenges from the database."""
    cutoff = now or _utc_now_naive()
    return AuthCaptcha.delete().where(AuthCaptcha.expires_at < cutoff).execute()


def create_captcha_challenge(
    secret: str,
    *,
    expire_seconds: int = CAPTCHA_EXPIRE_SECONDS,
) -> dict[str, Any]:
    """Create and persist a new single-use alphanumeric captcha challenge."""
    now = _utc_now_naive()
    purge_expired_captchas(now)

    captcha_id = secrets.token_urlsafe(18)
    code = generate_captcha_code()
    answer_hash = compute_captcha_hash(captcha_id, code, secret)
    expires_at = now + timedelta(seconds=expire_seconds)

    AuthCaptcha.create(
        captcha_id=captcha_id,
        answer_hash=answer_hash,
        expires_at=expires_at,
        created_at=now,
    )

    return {
        'captcha_id': captcha_id,
        'image': render_captcha_png_base64(code),
        'expires_in': expire_seconds,
    }


def verify_and_consume_captcha(
    captcha_id: Any,
    captcha_code: Any,
    secret: str,
) -> tuple[bool, str | None, str | None]:
    """Validate and atomically consume a captcha challenge.

    Always consumes the stored challenge on the first verification attempt so a
    single CAPTCHA cannot be brute-forced or replayed.
    """
    cid = str(captcha_id or '').strip()
    code = str(captcha_code or '').strip()
    if not cid or not code:
        return False, 'CAPTCHA_REQUIRED', '请输入验证码'

    record = AuthCaptcha.select().where(AuthCaptcha.captcha_id == cid).first()
    if not record:
        return False, 'CAPTCHA_EXPIRED', '验证码已失效，请刷新后重试'

    deleted = AuthCaptcha.delete().where(AuthCaptcha.captcha_id == cid).execute()
    if deleted == 0:
        return False, 'CAPTCHA_EXPIRED', '验证码已失效，请刷新后重试'

    now = _utc_now_naive()
    if record.expires_at < now:
        return False, 'CAPTCHA_EXPIRED', '验证码已过期，请刷新后重试'

    expected_hash = compute_captcha_hash(cid, code, secret)
    if not hmac.compare_digest(record.answer_hash, expected_hash):
        return False, 'CAPTCHA_INVALID', '验证码错误，请重新输入'

    return True, None, None
