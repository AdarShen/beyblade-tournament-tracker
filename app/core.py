from collections import Counter, defaultdict
import hashlib
import hmac
import logging
import os
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode, urlparse

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import DeckCombo, Part

logger = logging.getLogger("bx_tracker")

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

APP_PASSWORD = os.getenv("APP_PASSWORD", "").strip()
AUTH_COOKIE_NAME = "bx_tracker_auth"
LOGIN_RATE_LIMIT_MAX = 10
LOGIN_RATE_LIMIT_WINDOW_SEC = 300
_login_failures: dict[str, list[float]] = defaultdict(list)

CATEGORY_LABELS = {
    "blade": "Blade (BX/UX)",
    "lock_chip": "Lock Chip (CX)",
    "main_blade": "Main Blade (CX)",
    "over_blade": "Over Blade (CX)",
    "assist_blade": "Assist Blade (CX)",
    "ratchet": "Ratchet",
    "bit": "Bit",
    "ratchet_bit": "Ratchet Integrated Bit",
}

CX_CATEGORIES = {"lock_chip", "main_blade", "over_blade", "assist_blade"}


def compute_auth_token(password: str) -> str:
    return hmac.new(password.encode("utf-8"), b"bx-tracker-session-v1", hashlib.sha256).hexdigest()


def is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if proto:
        return proto == "https"
    return request.url.scheme == "https"


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else "unknown"


def is_rate_limited(ip: str) -> bool:
    now = time.monotonic()
    cutoff = now - LOGIN_RATE_LIMIT_WINDOW_SEC
    attempts = [ts for ts in _login_failures.get(ip, []) if ts >= cutoff]
    if attempts:
        _login_failures[ip] = attempts
    else:
        _login_failures.pop(ip, None)
    return len(attempts) >= LOGIN_RATE_LIMIT_MAX


def record_login_failure(ip: str) -> None:
    _login_failures[ip].append(time.monotonic())


def clear_login_failures(ip: str) -> None:
    _login_failures.pop(ip, None)


def is_safe_http_url(raw_url: str) -> bool:
    parsed = urlparse(raw_url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def find_part_by_name(db: Session, name: str, categories: list[str]) -> Optional[Part]:
    cleaned = name.strip()
    if not cleaned:
        return None
    return db.execute(
        select(Part)
        .where(func.lower(Part.name) == cleaned.lower(), Part.category.in_(categories))
        .limit(1)
    ).scalar_one_or_none()


def redirect_with_error(tournament_id: int, message: str) -> RedirectResponse:
    return RedirectResponse(
        url=f"/tournaments/{tournament_id}?{urlencode({'error': message})}",
        status_code=303,
    )


def format_diff_badge(diff: int) -> str:
    if diff > 0:
        return f'<span class="font-mono font-semibold text-th-pos">+{diff}</span>'
    if diff < 0:
        return f'<span class="font-mono font-semibold text-th-neg">{diff}</span>'
    return '<span class="font-mono text-th-dim">0</span>'


def get_placement_tier(placement: Optional[str]) -> Optional[str]:
    if not placement:
        return None
    low = placement.strip().lower()
    if any(k in low for k in ("1.", "1st", "birinci", "şampiyon", "sampiyon", "winner")):
        return "gold"
    if any(k in low for k in ("2.", "2nd", "ikinci")):
        return "silver"
    if any(k in low for k in ("3.", "3rd", "üçüncü", "ucuncu")):
        return "bronze"
    if any(k in low for k in ("top", "final")):
        return "top"
    return "default"


def get_combo_thumb(combo: DeckCombo) -> Optional[str]:
    priority = ("blade", "main_blade", "lock_chip")
    for role in priority:
        for dp in combo.parts:
            if dp.role == role and dp.part and dp.part.image_url:
                return dp.part.image_url
    for dp in combo.parts:
        if dp.part and dp.part.image_url:
            return dp.part.image_url
    return None


def compute_combo_weight(combo: DeckCombo) -> dict:
    total_parts = len(combo.parts)
    weights = [dp.part.weight_g for dp in combo.parts if dp.part and dp.part.weight_g is not None]
    return {
        "total": round(sum(weights), 2) if weights else None,
        "known": len(weights),
        "total_parts": total_parts,
        "complete": total_parts > 0 and len(weights) == total_parts,
    }


def detect_duplicate_deck_parts(combos: list[DeckCombo]) -> list[dict]:
    """Aynı destede birden fazla komboda kullanılan parçaları döner."""
    counts: Counter[int] = Counter()
    part_info: dict[int, Part] = {}
    for c in combos:
        seen_in_combo: set[int] = set()
        for dp in c.parts:
            if dp.part and dp.part.id not in seen_in_combo:
                counts[dp.part.id] += 1
                part_info[dp.part.id] = dp.part
                seen_in_combo.add(dp.part.id)
    return [
        {
            "id": pid,
            "name": part_info[pid].name,
            "category": CATEGORY_LABELS.get(part_info[pid].category, part_info[pid].category),
            "count": cnt,
        }
        for pid, cnt in counts.items()
        if cnt > 1
    ]


def resolve_combo_parts(
    db: Session,
    line_type: str,
    blade_name: str,
    lock_chip_name: str,
    main_blade_name: str,
    over_blade_name: str,
    assist_blade_name: str,
    ratchet_name: str,
    bit_name: str,
) -> tuple[list[tuple[str, Part]], Optional[str]]:
    if line_type not in {"BX_UX", "CX"}:
        return [], "Geçersiz seri tipi."

    if line_type == "CX":
        fields = [
            ("lock_chip", lock_chip_name, ["lock_chip"], True),
            ("main_blade", main_blade_name, ["main_blade"], True),
            ("over_blade", over_blade_name, ["over_blade"], False),
            ("assist_blade", assist_blade_name, ["assist_blade"], True),
            ("ratchet", ratchet_name, ["ratchet"], False),
            ("bit", bit_name, ["bit", "ratchet_bit"], True),
        ]
    else:
        fields = [
            ("blade", blade_name, ["blade"], True),
            ("ratchet", ratchet_name, ["ratchet"], False),
            ("bit", bit_name, ["bit", "ratchet_bit"], True),
        ]

    selected_parts: list[tuple[str, Part]] = []
    missing: list[str] = []

    for role, raw_val, cats, required in fields:
        if not raw_val.strip():
            if required:
                missing.append(role)
            continue
        part = find_part_by_name(db, raw_val, cats)
        if not part:
            return [], f"Veritabanında parça bulunamadı: {raw_val.strip()}"
        selected_parts.append((role, part))

    if missing:
        return [], f"Zorunlu parça eksik: {', '.join(missing)}"

    return selected_parts, None
