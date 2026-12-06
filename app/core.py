from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode, urlparse

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import DeckCombo, Part, Player, SparringSession, Tournament, User, UserPart

logger = logging.getLogger("bx_tracker")

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

APP_PASSWORD = os.getenv("APP_PASSWORD", "").strip()
INVITE_CODE = os.getenv("INVITE_CODE", "").strip()
SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip()
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin").strip().lower() or "admin"
ADMIN_DISPLAY_NAME = os.getenv("ADMIN_DISPLAY_NAME", "Admin").strip() or "Admin"
AUTH_COOKIE_NAME = "bx_tracker_auth"

LOGIN_RATE_LIMIT_MAX = 10
LOGIN_RATE_LIMIT_WINDOW_SEC = 300
LOGIN_RATE_LIMIT_MAX_IPS = 1000
_login_failures: dict[str, list[float]] = defaultdict(list)

USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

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


@dataclass
class EffectivePart:
    """Ortak Part katalogu + kullaniciya ozel UserPart durumunun birlesimi."""

    id: int
    name: str
    category: str
    line: str
    spin: Optional[str]
    weight_g: Optional[float]
    owned: bool
    wishlist: bool
    source: str
    wiki_title: Optional[str]
    image_url: Optional[str]


def get_asset_version() -> str:
    """Static CSS/JS degistiginde otomatik guncellenen kisa SHA-256 hash."""
    h = hashlib.sha256()
    for rel in ("static/app.css", "static/tournament.js"):
        fpath = BASE_DIR / rel
        if fpath.exists():
            h.update(fpath.read_bytes())
    return h.hexdigest()[:8] or "v1"


templates.env.globals["asset_ver"] = get_asset_version


def _effective_secret() -> bytes:
    raw = SESSION_SECRET or APP_PASSWORD or "bx-ledger-local-dev-secret"
    return raw.encode("utf-8")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or not stored_hash.startswith("scrypt$"):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3:
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(actual, expected)


def compute_auth_token(password: str) -> str:
    """Legacy tek-sifre uyumluluk tokeni."""
    return hmac.new(password.encode("utf-8"), b"bx-tracker-session-v1", hashlib.sha256).hexdigest()


def make_session_token(user: User) -> str:
    """Kullanici ID + sifre imzasi ile guvenli oturum cerezi uretir."""
    pw_tag = (user.password_hash or "")[:24]
    payload = f"u:{user.id}:{pw_tag}".encode("utf-8")
    sig = hmac.new(_effective_secret(), payload, hashlib.sha256).hexdigest()
    return f"u{user.id}.{sig}"


def resolve_user_from_cookie(db: Session, cookie_val: str) -> Optional[User]:
    if not cookie_val:
        return None
    if cookie_val.startswith("u") and "." in cookie_val:
        prefix, sig = cookie_val.split(".", 1)
        uid_str = prefix[1:]
        if not uid_str.isdigit():
            return None
        user = db.get(User, int(uid_str))
        if not user or not user.is_active:
            return None
        expected = make_session_token(user).split(".", 1)[1]
        if hmac.compare_digest(sig, expected):
            return user
        return None

    # Eski tek-sifre cerezi varsa admin kullaniciya sorunsuz gecis
    if APP_PASSWORD and hmac.compare_digest(cookie_val, compute_auth_token(APP_PASSWORD)):
        return ensure_default_admin(db)
    return None


def has_auth_enabled(db: Session) -> bool:
    if APP_PASSWORD:
        return True
    pw_user = db.execute(
        select(User.id).where(User.password_hash != "", User.is_active.is_(True)).limit(1)
    ).scalar_one_or_none()
    return pw_user is not None


def ensure_player_for_user(db: Session, user: User) -> Player:
    """Kullanicinin kulup liginde otomatik bir Player profili olmasini saglar."""
    existing = db.execute(select(Player).where(Player.user_id == user.id).limit(1)).scalar_one_or_none()
    if existing is not None:
        return existing

    by_name = db.execute(
        select(Player).where(func.lower(Player.name) == user.display_name.lower(), Player.user_id.is_(None)).limit(1)
    ).scalar_one_or_none()
    if by_name is not None:
        by_name.user_id = user.id
        by_name.tag = user.tag or by_name.tag
        by_name.color = user.color or by_name.color
        db.flush()
        return by_name

    # Isim cakismasini onle
    candidate = user.display_name
    suffix = 2
    while db.execute(select(Player.id).where(func.lower(Player.name) == candidate.lower()).limit(1)).scalar_one_or_none():
        candidate = f"{user.display_name} ({user.username})" if suffix == 2 else f"{user.display_name} {suffix}"
        suffix += 1

    player = Player(
        user_id=user.id,
        name=candidate[:80],
        tag=(user.tag or user.display_name[:3].upper())[:6],
        color=user.color if HEX_COLOR_RE.match(user.color or "") else "#76E600",
    )
    db.add(player)
    db.flush()
    return player


def migrate_unowned_records_to_user(db: Session, user: User) -> None:
    """Coklu kullanici oncesi olusturulmus verileri kayipsiz olarak ilk admin hesabina baglar."""
    changed = False
    orphan_t = db.execute(select(Tournament).where(Tournament.user_id.is_(None))).scalars().all()
    if orphan_t:
        for t in orphan_t:
            t.user_id = user.id
        changed = True

    orphan_sp = db.execute(select(SparringSession).where(SparringSession.user_id.is_(None))).scalars().all()
    if orphan_sp:
        for sp in orphan_sp:
            sp.user_id = user.id
        changed = True

    # Eski Part.owned / wishlist / weight_g degerlerini UserPart tablosuna tasi (sadece hic UserPart yoksa)
    has_up = db.execute(select(UserPart.id).where(UserPart.user_id == user.id).limit(1)).scalar_one_or_none()
    if has_up is None:
        legacy_parts = (
            db.execute(
                select(Part).where(
                    (Part.owned.is_(True)) | (Part.wishlist.is_(True)) | (Part.weight_g.is_not(None))
                )
            )
            .scalars()
            .all()
        )
        if legacy_parts:
            for p in legacy_parts:
                db.add(
                    UserPart(
                        user_id=user.id,
                        part_id=p.id,
                        owned=bool(p.owned),
                        wishlist=bool(p.wishlist),
                        weight_g=p.weight_g,
                    )
                )
            changed = True

    if changed:
        db.commit()


def ensure_default_admin(db: Session) -> User:
    """Gerektiginde varsayilan admin / yerel kullaniciyi olusturur ve eski verileri tasir."""
    if APP_PASSWORD:
        admin = db.execute(
            select(User).where(User.is_admin.is_(True), User.password_hash != "").order_by(User.id.asc()).limit(1)
        ).scalar_one_or_none()
        if admin is None:
            # Eger daha once 'local' kullanici olusmussa onu gercek admin hesabina yukselt
            local_u = db.execute(select(User).where(User.username == "local").limit(1)).scalar_one_or_none()
            if local_u is not None:
                local_u.username = ADMIN_USERNAME
                local_u.display_name = ADMIN_DISPLAY_NAME
                local_u.password_hash = hash_password(APP_PASSWORD)
                local_u.is_admin = True
                local_u.is_active = True
                db.commit()
                admin = local_u
            else:
                admin = User(
                    username=ADMIN_USERNAME,
                    display_name=ADMIN_DISPLAY_NAME,
                    tag=ADMIN_DISPLAY_NAME[:3].upper(),
                    color="#76E600",
                    password_hash=hash_password(APP_PASSWORD),
                    is_admin=True,
                    is_active=True,
                )
                db.add(admin)
                db.commit()
                db.refresh(admin)
        migrate_unowned_records_to_user(db, admin)
        return admin

    # APP_PASSWORD bos ve hic sifre korumali kullanici yok -> yerel tek-kullanici modu
    local_u = db.execute(select(User).order_by(User.id.asc()).limit(1)).scalar_one_or_none()
    if local_u is None:
        local_u = User(
            username="local",
            display_name="Yerel Kullanıcı",
            tag="LCL",
            color="#76E600",
            password_hash="",
            is_admin=True,
            is_active=True,
        )
        db.add(local_u)
        db.commit()
        db.refresh(local_u)
    migrate_unowned_records_to_user(db, local_u)
    return local_u


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    uid = getattr(request.state, "user_id", None)
    if uid is not None:
        u = db.get(User, uid)
        if u and u.is_active:
            return u
    if not has_auth_enabled(db):
        return ensure_default_admin(db)
    raise HTTPException(status_code=401, detail="Oturum gerekli.")


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Bu işlem için yönetici yetkisi gerekli.")
    return current_user


def get_user_parts_map(db: Session, user_id: int) -> dict[int, UserPart]:
    rows = db.execute(select(UserPart).where(UserPart.user_id == user_id)).scalars().all()
    return {up.part_id: up for up in rows}


def get_effective_parts(db: Session, user_id: int, parts: Optional[list[Part]] = None) -> list[EffectivePart]:
    if parts is None:
        parts = db.execute(select(Part).order_by(Part.name.asc())).scalars().all()
    up_map = get_user_parts_map(db, user_id)
    out: list[EffectivePart] = []
    for p in parts:
        up = up_map.get(p.id)
        out.append(
            EffectivePart(
                id=p.id,
                name=p.name,
                category=p.category,
                line=p.line,
                spin=p.spin,
                weight_g=up.weight_g if up is not None else None,
                owned=bool(up.owned) if up is not None else False,
                wishlist=bool(up.wishlist) if up is not None else False,
                source=p.source,
                wiki_title=p.wiki_title,
                image_url=p.image_url,
            )
        )
    return out


def upsert_user_part(
    db: Session,
    user_id: int,
    part_id: int,
    *,
    owned: Optional[bool] = None,
    wishlist: Optional[bool] = None,
    weight_g: Optional[float] = None,
    set_weight: bool = False,
) -> UserPart:
    up = db.execute(
        select(UserPart).where(UserPart.user_id == user_id, UserPart.part_id == part_id).limit(1)
    ).scalar_one_or_none()
    if up is None:
        up = UserPart(user_id=user_id, part_id=part_id, owned=False, wishlist=False, weight_g=None)
        db.add(up)
    if owned is not None:
        up.owned = owned
    if wishlist is not None:
        up.wishlist = wishlist
    if set_weight:
        up.weight_g = weight_g
    return up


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


def _prune_login_failures(now: float) -> None:
    cutoff = now - LOGIN_RATE_LIMIT_WINDOW_SEC
    stale_ips = [ip for ip, ts_list in _login_failures.items() if not any(ts >= cutoff for ts in ts_list)]
    for ip in stale_ips:
        _login_failures.pop(ip, None)
    if len(_login_failures) > LOGIN_RATE_LIMIT_MAX_IPS:
        # En eski son denemeye sahip IP'leri temizle (RAM tasmasi onleme)
        oldest = sorted(_login_failures.items(), key=lambda kv: max(kv[1]) if kv[1] else 0.0)
        for ip, _ in oldest[: len(_login_failures) - LOGIN_RATE_LIMIT_MAX_IPS]:
            _login_failures.pop(ip, None)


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
    now = time.monotonic()
    if len(_login_failures) >= LOGIN_RATE_LIMIT_MAX_IPS:
        _prune_login_failures(now)
    _login_failures[ip].append(now)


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


def compute_combo_weight(combo: DeckCombo, user_parts_map: Optional[dict[int, UserPart]] = None) -> dict:
    total_parts = len(combo.parts)
    weights = []
    for dp in combo.parts:
        if not dp.part:
            continue
        if user_parts_map is not None:
            up = user_parts_map.get(dp.part.id)
            w = up.weight_g if up is not None else None
        else:
            w = dp.part.weight_g
        if w is not None:
            weights.append(w)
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
