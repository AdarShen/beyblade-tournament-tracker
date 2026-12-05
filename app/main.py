from collections import defaultdict
import hashlib
import hmac
import html
import logging
import os
import time
from datetime import date
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode, urlparse

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.database import Base, engine, get_db, run_migrations
from app.models import DeckCombo, DeckComboPart, Part, Round, RoundScore, Tournament
from app.wiki_sync import sync_parts_from_wiki

Base.metadata.create_all(bind=engine)
run_migrations()

app = FastAPI(title="Beyblade X Turnuva & Kombo Tracker")
logger = logging.getLogger(__name__)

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


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    request.state.auth_enabled = bool(APP_PASSWORD)
    if APP_PASSWORD:
        path = request.url.path
        if path not in {"/login", "/logout", "/health"}:
            cookie_val = request.cookies.get(AUTH_COOKIE_NAME, "")
            expected = compute_auth_token(APP_PASSWORD)
            if not hmac.compare_digest(cookie_val, expected):
                if request.headers.get("HX-Request"):
                    return HTMLResponse(status_code=401, headers={"HX-Redirect": "/login"})
                return RedirectResponse(url="/login", status_code=303)
    return await call_next(request)


@app.get("/health")
def health():
    return JSONResponse({"status": "ok"})


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: Optional[str] = None):
    if not APP_PASSWORD:
        return RedirectResponse(url="/", status_code=303)
    return templates.TemplateResponse(request=request, name="login.html", context={"error": error})


@app.post("/login")
def login_submit(request: Request, password: str = Form(...)):
    if not APP_PASSWORD:
        return RedirectResponse(url="/", status_code=303)
    client_ip = get_client_ip(request)
    if is_rate_limited(client_ip):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Çok fazla hatalı deneme. Lütfen birkaç dakika sonra tekrar dene."},
            status_code=429,
        )
    if hmac.compare_digest(password.strip(), APP_PASSWORD):
        clear_login_failures(client_ip)
        resp = RedirectResponse(url="/", status_code=303)
        resp.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=compute_auth_token(APP_PASSWORD),
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
            max_age=60 * 60 * 24 * 30,
        )
        return resp
    record_login_failure(client_ip)
    return RedirectResponse(url=f"/login?{urlencode({'error': 'Hatalı şifre.'})}", status_code=303)


@app.post("/logout")
def logout(request: Request):
    resp = RedirectResponse(url="/login", status_code=303)
    resp.delete_cookie(
        AUTH_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
    )
    return resp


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


@app.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    tournaments = (
        db.execute(
            select(Tournament)
            .options(
                selectinload(Tournament.combos)
                .selectinload(DeckCombo.parts)
                .selectinload(DeckComboPart.part),
                selectinload(Tournament.rounds).selectinload(Round.scores),
            )
            .order_by(Tournament.event_date.desc(), Tournament.id.desc())
        )
        .scalars()
        .all()
    )

    tournament_cards = []
    career_rounds = 0
    career_wins = 0
    career_taken = 0
    career_given = 0

    for t in tournaments:
        wins = sum(1 for r in t.rounds if r.is_win)
        losses = sum(1 for r in t.rounds if not r.is_win)
        taken = sum(s.taken for r in t.rounds for s in r.scores)
        given = sum(s.given for r in t.rounds for s in r.scores)
        career_rounds += len(t.rounds)
        career_wins += wins
        career_taken += taken
        career_given += given
        tournament_cards.append(
            {
                "tournament": t,
                "wins": wins,
                "losses": losses,
                "taken": taken,
                "given": given,
                "diff": taken - given,
                "placement_tier": get_placement_tier(t.placement),
                "combo_thumbs": [
                    {"name": c.display_name, "image_url": get_combo_thumb(c)}
                    for c in t.combos
                ],
            }
        )

    combo_stats_rows = db.execute(
        select(
            DeckCombo.display_name,
            func.count(func.distinct(DeckCombo.tournament_id)).label("tournaments_used"),
            func.coalesce(func.sum(RoundScore.taken), 0).label("total_taken"),
            func.coalesce(func.sum(RoundScore.given), 0).label("total_given"),
        )
        .outerjoin(RoundScore, RoundScore.deck_combo_id == DeckCombo.id)
        .group_by(DeckCombo.display_name)
        .order_by((func.coalesce(func.sum(RoundScore.taken), 0) - func.coalesce(func.sum(RoundScore.given), 0)).desc())
        .limit(10)
    ).all()

    max_combo_abs_diff = max(
        (abs(row.total_taken - row.total_given) for row in combo_stats_rows),
        default=1,
    ) or 1

    mvp_name = combo_stats_rows[0].display_name if combo_stats_rows else None
    mvp_diff = (
        (combo_stats_rows[0].total_taken - combo_stats_rows[0].total_given)
        if combo_stats_rows
        else 0
    )

    career = {
        "tournaments": len(tournaments),
        "rounds": career_rounds,
        "wins": career_wins,
        "losses": career_rounds - career_wins,
        "win_rate": round((career_wins / career_rounds) * 100, 1) if career_rounds > 0 else 0.0,
        "taken": career_taken,
        "given": career_given,
        "diff": career_taken - career_given,
        "mvp_name": mvp_name,
        "mvp_diff": mvp_diff,
    }

    total_parts = db.execute(select(func.count(Part.id))).scalar_one()
    owned_parts = db.execute(select(func.count(Part.id)).where(Part.owned.is_(True))).scalar_one()

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "tournament_cards": tournament_cards,
            "combo_stats": combo_stats_rows,
            "max_combo_abs_diff": max_combo_abs_diff,
            "career": career,
            "total_parts": total_parts,
            "owned_parts": owned_parts,
            "today": date.today().isoformat(),
        },
    )


@app.post("/tournaments")
def create_tournament(
    name: str = Form(...),
    event_date: str = Form(...),
    format_type: str = Form("3on3"),
    placement: str = Form(""),
    notes: str = Form(""),
    db: Session = Depends(get_db),
):
    cleaned_name = name.strip()
    if not cleaned_name:
        raise HTTPException(status_code=400, detail="Turnuva adı boş olamaz.")
    try:
        parsed_date = date.fromisoformat(event_date.strip()) if event_date.strip() else date.today()
    except ValueError:
        raise HTTPException(status_code=400, detail="Geçersiz tarih formatı.")
    t = Tournament(
        name=cleaned_name,
        event_date=parsed_date,
        format_type=format_type.strip() or "3on3",
        placement=placement.strip() or None,
        notes=notes.strip() or None,
    )
    db.add(t)
    db.commit()
    db.refresh(t)
    return RedirectResponse(url=f"/tournaments/{t.id}", status_code=303)


@app.post("/tournaments/{tournament_id}/delete")
def delete_tournament(tournament_id: int, db: Session = Depends(get_db)):
    t = db.get(Tournament, tournament_id)
    if t:
        db.delete(t)
        db.commit()
    return RedirectResponse(url="/", status_code=303)


@app.get("/tournaments/{tournament_id}", response_class=HTMLResponse)
def tournament_detail(
    tournament_id: int,
    request: Request,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
):
    tournament = db.execute(
        select(Tournament)
        .where(Tournament.id == tournament_id)
        .options(
            selectinload(Tournament.combos)
            .selectinload(DeckCombo.parts)
            .selectinload(DeckComboPart.part),
            selectinload(Tournament.rounds).selectinload(Round.scores),
        )
    ).scalar_one_or_none()

    if not tournament:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    score_map: dict[tuple[int, int], RoundScore] = {}
    round_totals: dict[int, dict[str, int]] = {}
    combo_totals: dict[int, dict[str, int]] = {
        c.id: {"taken": 0, "given": 0, "diff": 0} for c in tournament.combos
    }
    combo_weights: dict[int, dict] = {c.id: compute_combo_weight(c) for c in tournament.combos}

    for r in tournament.rounds:
        r_taken = 0
        r_given = 0
        for s in r.scores:
            score_map[(r.id, s.deck_combo_id)] = s
            r_taken += s.taken
            r_given += s.given
            if s.deck_combo_id in combo_totals:
                combo_totals[s.deck_combo_id]["taken"] += s.taken
                combo_totals[s.deck_combo_id]["given"] += s.given
        round_totals[r.id] = {"taken": r_taken, "given": r_given}

    grand_taken = 0
    grand_given = 0
    for cid, tot in combo_totals.items():
        tot["diff"] = tot["taken"] - tot["given"]
        grand_taken += tot["taken"]
        grand_given += tot["given"]

    wins = sum(1 for r in tournament.rounds if r.is_win)
    losses = sum(1 for r in tournament.rounds if not r.is_win)
    total_r = wins + losses
    win_rate = round((wins / total_r) * 100, 1) if total_r > 0 else 0.0

    known_combo_weights = [
        cw["total"] for cw in combo_weights.values() if cw["total"] is not None
    ]
    avg_weight = round(sum(known_combo_weights) / len(known_combo_weights), 2) if known_combo_weights else None

    mvp_combo = None
    if tournament.combos:
        best_c = max(
            tournament.combos,
            key=lambda c: (combo_totals[c.id]["diff"], combo_totals[c.id]["taken"]),
        )
        mvp_combo = {
            "name": best_c.display_name,
            "diff": combo_totals[best_c.id]["diff"],
        }

    combo_thumbs = {c.id: get_combo_thumb(c) for c in tournament.combos}
    combo_part_chips = {
        c.id: [
            {
                "role": dp.role,
                "name": dp.part.name,
                "weight_g": dp.part.weight_g,
                "image_url": dp.part.image_url,
            }
            for dp in c.parts
            if dp.part
        ]
        for c in tournament.combos
    }

    all_parts = db.execute(select(Part).order_by(Part.name.asc())).scalars().all()
    parts_meta = [
        {
            "name": p.name,
            "category": p.category,
            "weight_g": p.weight_g,
            "owned": bool(p.owned),
            "image_url": p.image_url,
        }
        for p in all_parts
    ]
    owned_count = sum(1 for p in all_parts if p.owned)

    next_swiss = sum(1 for r in tournament.rounds if r.label.lower().startswith("swiss")) + 1

    return templates.TemplateResponse(
        request=request,
        name="tournament.html",
        context={
            "tournament": tournament,
            "placement_tier": get_placement_tier(tournament.placement),
            "score_map": score_map,
            "combo_totals": combo_totals,
            "combo_weights": combo_weights,
            "combo_thumbs": combo_thumbs,
            "combo_part_chips": combo_part_chips,
            "round_totals": round_totals,
            "grand_taken": grand_taken,
            "grand_given": grand_given,
            "grand_diff": grand_taken - grand_given,
            "wins": wins,
            "losses": losses,
            "win_rate": win_rate,
            "avg_weight": avg_weight,
            "mvp_combo": mvp_combo,
            "parts_meta": parts_meta,
            "owned_count": owned_count,
            "next_swiss": next_swiss,
            "error": error,
        },
    )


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


@app.post("/tournaments/{tournament_id}/combos")
def add_combo(
    tournament_id: int,
    line_type: str = Form("BX_UX"),
    blade_name: str = Form(""),
    lock_chip_name: str = Form(""),
    main_blade_name: str = Form(""),
    over_blade_name: str = Form(""),
    assist_blade_name: str = Form(""),
    ratchet_name: str = Form(""),
    bit_name: str = Form(""),
    db: Session = Depends(get_db),
):
    tournament = db.get(Tournament, tournament_id)
    if not tournament:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    selected_parts, err_msg = resolve_combo_parts(
        db=db,
        line_type=line_type,
        blade_name=blade_name,
        lock_chip_name=lock_chip_name,
        main_blade_name=main_blade_name,
        over_blade_name=over_blade_name,
        assist_blade_name=assist_blade_name,
        ratchet_name=ratchet_name,
        bit_name=bit_name,
    )
    if err_msg:
        return redirect_with_error(tournament_id, err_msg)

    display_name = " ".join(p.name for _, p in selected_parts)
    next_slot = (
        db.execute(
            select(func.coalesce(func.max(DeckCombo.slot_order), 0)).where(
                DeckCombo.tournament_id == tournament_id
            )
        ).scalar_one()
        + 1
    )

    combo = DeckCombo(
        tournament_id=tournament_id,
        slot_order=next_slot,
        line_type=line_type,
        display_name=display_name,
    )
    db.add(combo)
    db.flush()

    for role, part in selected_parts:
        db.add(DeckComboPart(deck_combo_id=combo.id, part_id=part.id, role=role))

    db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@app.post("/tournaments/{tournament_id}/combos/{combo_id}/edit")
def edit_combo(
    tournament_id: int,
    combo_id: int,
    line_type: str = Form("BX_UX"),
    blade_name: str = Form(""),
    lock_chip_name: str = Form(""),
    main_blade_name: str = Form(""),
    over_blade_name: str = Form(""),
    assist_blade_name: str = Form(""),
    ratchet_name: str = Form(""),
    bit_name: str = Form(""),
    db: Session = Depends(get_db),
):
    combo = db.execute(
        select(DeckCombo)
        .where(DeckCombo.id == combo_id, DeckCombo.tournament_id == tournament_id)
        .options(selectinload(DeckCombo.parts))
    ).scalar_one_or_none()
    if not combo:
        raise HTTPException(status_code=404, detail="Kombo bulunamadı.")

    selected_parts, err_msg = resolve_combo_parts(
        db=db,
        line_type=line_type,
        blade_name=blade_name,
        lock_chip_name=lock_chip_name,
        main_blade_name=main_blade_name,
        over_blade_name=over_blade_name,
        assist_blade_name=assist_blade_name,
        ratchet_name=ratchet_name,
        bit_name=bit_name,
    )
    if err_msg:
        return redirect_with_error(tournament_id, err_msg)

    combo.line_type = line_type
    combo.display_name = " ".join(p.name for _, p in selected_parts)

    for old_part in list(combo.parts):
        db.delete(old_part)
    db.flush()

    for role, part in selected_parts:
        db.add(DeckComboPart(deck_combo_id=combo.id, part_id=part.id, role=role))

    db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@app.post("/tournaments/{tournament_id}/combos/{combo_id}/delete")
def delete_combo(tournament_id: int, combo_id: int, db: Session = Depends(get_db)):
    combo = db.get(DeckCombo, combo_id)
    if combo and combo.tournament_id == tournament_id:
        db.delete(combo)
        db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@app.post("/tournaments/{tournament_id}/rounds")
def add_round(
    tournament_id: int,
    label: str = Form(...),
    result: str = Form("win"),
    opponent: str = Form(""),
    db: Session = Depends(get_db),
):
    tournament = db.get(Tournament, tournament_id)
    if not tournament:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    next_order = (
        db.execute(
            select(func.coalesce(func.max(Round.round_order), 0)).where(
                Round.tournament_id == tournament_id
            )
        ).scalar_one()
        + 1
    )

    r = Round(
        tournament_id=tournament_id,
        round_order=next_order,
        label=label.strip() or f"Tur {next_order}",
        is_win=(result == "win"),
        opponent=opponent.strip() or None,
    )
    db.add(r)
    db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@app.post("/tournaments/{tournament_id}/rounds/{round_id}/toggle", response_class=HTMLResponse)
def toggle_round_result(tournament_id: int, round_id: int, db: Session = Depends(get_db)):
    r = db.get(Round, round_id)
    if not r or r.tournament_id != tournament_id:
        raise HTTPException(status_code=404, detail="Tur bulunamadı.")

    r.is_win = not r.is_win
    db.commit()

    rounds = db.execute(select(Round).where(Round.tournament_id == tournament_id)).scalars().all()
    wins = sum(1 for item in rounds if item.is_win)
    losses = sum(1 for item in rounds if not item.is_win)
    win_rate = round((wins / len(rounds)) * 100, 1) if rounds else 0.0

    btn_class = (
        "bg-th-win hover:bg-th-win-hover text-white"
        if r.is_win
        else "bg-th-loss hover:bg-th-loss-hover text-white"
    )
    status_badge = "G" if r.is_win else "M"
    safe_label = html.escape(r.label)
    opp_html = (
        f'<div class="text-[10px] opacity-85 font-normal truncate max-w-[104px] mt-0.5">{html.escape(r.opponent)}</div>'
        if r.opponent
        else ""
    )

    return HTMLResponse(
        f"""
        <button
            hx-post="/tournaments/{tournament_id}/rounds/{r.id}/toggle"
            hx-swap="outerHTML"
            title="Galibiyet / Mağlubiyet değiştir"
            class="w-full px-2 py-1.5 rounded-[2px] font-medium text-xs transition cursor-pointer {btn_class}">
            <div class="flex items-center justify-center gap-1.5">
                <span>{safe_label}</span>
                <span class="font-mono text-[10px] opacity-80">{status_badge}</span>
            </div>
            {opp_html}
        </button>
        <span id="wl-record" hx-swap-oob="true" class="font-mono font-semibold text-th-text">{wins}G - {losses}M</span>
        <span id="kpi-win-rate" hx-swap-oob="true">%{win_rate}</span>
        <span id="kpi-wl-sub" hx-swap-oob="true" class="text-xs font-normal text-th-muted">({wins}G-{losses}M)</span>
        """
    )


@app.post("/tournaments/{tournament_id}/rounds/{round_id}/delete")
def delete_round(tournament_id: int, round_id: int, db: Session = Depends(get_db)):
    r = db.get(Round, round_id)
    if r and r.tournament_id == tournament_id:
        db.delete(r)
        db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@app.post("/tournaments/{tournament_id}/scores", response_class=HTMLResponse)
def update_score(
    tournament_id: int,
    round_id: int = Form(...),
    combo_id: int = Form(...),
    field: str = Form(...),
    value: str = Form("0"),
    db: Session = Depends(get_db),
):
    if field not in {"taken", "given"}:
        raise HTTPException(status_code=400, detail="Geçersiz alan.")

    round_obj = db.get(Round, round_id)
    combo_obj = db.get(DeckCombo, combo_id)
    if (
        not round_obj
        or round_obj.tournament_id != tournament_id
        or not combo_obj
        or combo_obj.tournament_id != tournament_id
    ):
        raise HTTPException(status_code=404, detail="Tur veya kombo bu turnuvaya ait değil.")

    cleaned = value.strip()
    numeric_val = int(cleaned) if cleaned.isdigit() else 0
    numeric_val = max(0, numeric_val)

    score = db.execute(
        select(RoundScore).where(
            RoundScore.round_id == round_id,
            RoundScore.deck_combo_id == combo_id,
        )
    ).scalar_one_or_none()

    if score is None:
        score = RoundScore(round_id=round_id, deck_combo_id=combo_id, taken=0, given=0)
        db.add(score)

    setattr(score, field, numeric_val)
    db.commit()

    c_taken, c_given = db.execute(
        select(
            func.coalesce(func.sum(RoundScore.taken), 0),
            func.coalesce(func.sum(RoundScore.given), 0),
        ).where(RoundScore.deck_combo_id == combo_id)
    ).one()
    c_diff = c_taken - c_given

    r_taken, r_given = db.execute(
        select(
            func.coalesce(func.sum(RoundScore.taken), 0),
            func.coalesce(func.sum(RoundScore.given), 0),
        ).where(RoundScore.round_id == round_id)
    ).one()

    g_taken, g_given = db.execute(
        select(
            func.coalesce(func.sum(RoundScore.taken), 0),
            func.coalesce(func.sum(RoundScore.given), 0),
        )
        .join(Round, Round.id == RoundScore.round_id)
        .where(Round.tournament_id == tournament_id)
    ).one()
    g_diff = g_taken - g_given

    combo_rows = db.execute(
        select(
            DeckCombo.display_name,
            func.coalesce(func.sum(RoundScore.taken), 0).label("tk"),
            func.coalesce(func.sum(RoundScore.given), 0).label("gv"),
        )
        .outerjoin(RoundScore, RoundScore.deck_combo_id == DeckCombo.id)
        .where(DeckCombo.tournament_id == tournament_id)
        .group_by(DeckCombo.id, DeckCombo.display_name)
    ).all()
    mvp_oob = ""
    if combo_rows:
        best = max(combo_rows, key=lambda row: (row.tk - row.gv, row.tk))
        best_diff = best.tk - best.gv
        mvp_oob = (
            f'<span id="kpi-mvp-name" hx-swap-oob="true" class="truncate">{html.escape(best.display_name)}</span>'
            f'<span id="kpi-mvp-diff" hx-swap-oob="true">{format_diff_badge(best_diff)}</span>'
        )

    return HTMLResponse(
        f"""
        <span id="combo-{combo_id}-taken" hx-swap-oob="true">{c_taken}</span>
        <span id="combo-{combo_id}-given" hx-swap-oob="true">{c_given}</span>
        <span id="combo-{combo_id}-diff" hx-swap-oob="true">{format_diff_badge(c_diff)}</span>
        <span id="round-{round_id}-taken" hx-swap-oob="true">{r_taken}</span>
        <span id="round-{round_id}-given" hx-swap-oob="true">{r_given}</span>
        <span id="grand-taken" hx-swap-oob="true">{g_taken}</span>
        <span id="grand-given" hx-swap-oob="true">{g_given}</span>
        <span id="grand-diff" hx-swap-oob="true">{format_diff_badge(g_diff)}</span>
        <span id="kpi-grand-diff" hx-swap-oob="true">{format_diff_badge(g_diff)}</span>
        <span id="kpi-grand-tg" hx-swap-oob="true" class="text-xs font-normal text-th-muted">({g_taken} / {g_given})</span>
        {mvp_oob}
        """
    )


# ----------------- PARCA KATALOGU & ENVANTER -----------------

@app.get("/parts", response_class=HTMLResponse)
def parts_catalog(
    request: Request,
    q: str = "",
    category: str = "",
    owned_only: str = "",
    msg: Optional[str] = None,
    db: Session = Depends(get_db),
):
    stmt = select(Part)
    if q.strip():
        stmt = stmt.where(Part.name.ilike(f"%{q.strip()}%"))
    cat = category.strip()
    if cat == "cx":
        stmt = stmt.where(Part.category.in_(list(CX_CATEGORIES)))
    elif cat == "bit":
        stmt = stmt.where(Part.category.in_(["bit", "ratchet_bit"]))
    elif cat:
        stmt = stmt.where(Part.category == cat)
    if owned_only == "1":
        stmt = stmt.where(Part.owned.is_(True))

    parts = db.execute(stmt.order_by(Part.owned.desc(), Part.category.asc(), Part.name.asc())).scalars().all()
    all_cat_rows = db.execute(select(Part.category, Part.owned)).all()
    total_all = len(all_cat_rows)
    total_owned = sum(1 for _, ow in all_cat_rows if ow)

    cat_counts: dict[str, dict[str, int]] = {
        "all": {"owned": total_owned, "total": total_all},
        "blade": {"owned": 0, "total": 0},
        "ratchet": {"owned": 0, "total": 0},
        "bit": {"owned": 0, "total": 0},
        "cx": {"owned": 0, "total": 0},
    }
    for c_key in CATEGORY_LABELS:
        cat_counts.setdefault(c_key, {"owned": 0, "total": 0})

    for c_name, ow in all_cat_rows:
        if c_name in cat_counts:
            cat_counts[c_name]["total"] += 1
            if ow:
                cat_counts[c_name]["owned"] += 1
        if c_name == "ratchet_bit":
            cat_counts["bit"]["total"] += 1
            if ow:
                cat_counts["bit"]["owned"] += 1
        if c_name in CX_CATEGORIES:
            cat_counts["cx"]["total"] += 1
            if ow:
                cat_counts["cx"]["owned"] += 1

    return templates.TemplateResponse(
        request=request,
        name="parts.html",
        context={
            "parts": parts,
            "q": q,
            "selected_category": cat,
            "owned_only": owned_only == "1",
            "total_owned": total_owned,
            "total_all": total_all,
            "cat_counts": cat_counts,
            "category_labels": CATEGORY_LABELS,
            "msg": msg,
        },
    )


@app.post("/parts")
def add_custom_part(
    name: str = Form(...),
    category: str = Form(...),
    line: str = Form("UNKNOWN"),
    weight_g: str = Form(""),
    image_url: str = Form(""),
    owned: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    cleaned = name.strip()
    if not cleaned or category not in CATEGORY_LABELS:
        msg = "Geçersiz parça adı veya kategori."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    cleaned_image_url = image_url.strip() or None
    if cleaned_image_url and not is_safe_http_url(cleaned_image_url):
        msg = "Görsel URL yalnızca http:// veya https:// ile başlayabilir."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    existing = find_part_by_name(db, cleaned, [category])
    if existing is not None:
        msg = f"'{cleaned}' bu kategoride zaten kayıtlı."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    weight_val = None
    if weight_g.strip():
        try:
            weight_val = max(0.0, round(float(weight_g.strip().replace(",", ".")), 2))
        except ValueError:
            weight_val = None

    db.add(
        Part(
            name=cleaned,
            category=category,
            line=line if line in {"BX", "UX", "CX", "UNKNOWN"} else "UNKNOWN",
            weight_g=weight_val,
            image_url=cleaned_image_url,
            owned=(owned == "1"),
            source="manual",
        )
    )
    db.commit()
    return RedirectResponse(url=f"/parts?{urlencode({'msg': f'{cleaned} eklendi.'})}", status_code=303)


@app.post("/parts/sync-wiki")
def trigger_wiki_sync(db: Session = Depends(get_db)):
    try:
        res = sync_parts_from_wiki(db)
        msg = f"Wiki senkronizasyonu tamamlandı: {res['found']} parça tarandı, {res['inserted']} yeni parça, {res.get('images', 0)} görsel eklendi."
    except Exception:
        logger.exception("Wiki senkronizasyon hatasi")
        msg = "Wiki senkronizasyonu sırasında bir hata oluştu. Lütfen daha sonra tekrar dene."
    return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)


@app.post("/parts/{part_id}/toggle-owned", response_class=HTMLResponse)
def toggle_part_owned(part_id: int, db: Session = Depends(get_db)):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    part.owned = not part.owned
    db.commit()

    total_owned = db.execute(select(func.count(Part.id)).where(Part.owned.is_(True))).scalar_one()

    if part.owned:
        btn_cls = "bg-th-accent hover:bg-th-accent-hover text-th-accent-fg border-th-accent font-semibold"
        btn_txt = "Elimde"
    else:
        btn_cls = "bg-th-surface hover:bg-th-surface3 text-th-muted border-th-border"
        btn_txt = "Yok"

    return HTMLResponse(
        f"""
        <button
            hx-post="/parts/{part.id}/toggle-owned"
            hx-swap="outerHTML"
            class="px-2.5 py-1 rounded-[2px] border text-xs font-medium transition cursor-pointer min-w-[68px] {btn_cls}">
            {btn_txt}
        </button>
        <span id="owned-total-badge" hx-swap-oob="true">{total_owned}</span>
        """
    )


@app.post("/parts/{part_id}/weight", response_class=HTMLResponse)
def update_part_weight(part_id: int, weight_g: str = Form(""), db: Session = Depends(get_db)):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    cleaned = weight_g.strip().replace(",", ".")
    if not cleaned:
        part.weight_g = None
    else:
        try:
            val = float(cleaned)
            if val < 0:
                val = 0.0
            part.weight_g = round(val, 2)
        except ValueError:
            return HTMLResponse(
                f'<span id="w-status-{part.id}" hx-swap-oob="true" class="font-mono text-[10px] text-th-neg">ERR</span>'
            )

    db.commit()
    return HTMLResponse(
        f'<span id="w-status-{part.id}" hx-swap-oob="true" class="font-mono text-[10px] text-th-pos">OK</span>'
    )


# ----------------- PARCA & KOMBO ANALITIGI -----------------

@app.get("/analytics", response_class=HTMLResponse)
def analytics_page(
    request: Request,
    category: str = "blade",
    tournament_id: str = "",
    db: Session = Depends(get_db),
):
    all_tournaments = (
        db.execute(select(Tournament).order_by(Tournament.event_date.desc(), Tournament.id.desc()))
        .scalars()
        .all()
    )

    selected_tid: Optional[int] = int(tournament_id) if tournament_id.isdigit() else None

    stmt = select(Tournament).options(
        selectinload(Tournament.combos)
        .selectinload(DeckCombo.parts)
        .selectinload(DeckComboPart.part),
        selectinload(Tournament.rounds).selectinload(Round.scores),
    )
    if selected_tid is not None:
        stmt = stmt.where(Tournament.id == selected_tid)

    tournaments = db.execute(stmt).scalars().all()

    total_rounds = 0
    total_wins = 0
    total_taken = 0
    total_given = 0

    part_acc: dict[int, dict] = {}
    combo_acc: dict[str, dict] = {}

    for t in tournaments:
        combo_by_id = {c.id: c for c in t.combos}

        for r in t.rounds:
            total_rounds += 1
            if r.is_win:
                total_wins += 1

            for s in r.scores:
                total_taken += s.taken
                total_given += s.given

                combo = combo_by_id.get(s.deck_combo_id)
                if not combo:
                    continue

                active = (s.taken > 0) or (s.given > 0)
                pos_round = 1 if s.taken > s.given else 0
                neg_round = 1 if s.given > s.taken else 0

                # Kombo istatistigi
                c_entry = combo_acc.setdefault(
                    combo.display_name,
                    {
                        "name": combo.display_name,
                        "tournaments": set(),
                        "active_rounds": 0,
                        "pos_rounds": 0,
                        "neg_rounds": 0,
                        "taken": 0,
                        "given": 0,
                        "weight": compute_combo_weight(combo)["total"],
                    },
                )
                c_entry["tournaments"].add(t.id)
                c_entry["taken"] += s.taken
                c_entry["given"] += s.given
                if active:
                    c_entry["active_rounds"] += 1
                    c_entry["pos_rounds"] += pos_round
                    c_entry["neg_rounds"] += neg_round

                # Parca istatistigi
                for dp in combo.parts:
                    p = dp.part
                    if not p:
                        continue
                    p_entry = part_acc.setdefault(
                        p.id,
                        {
                            "id": p.id,
                            "name": p.name,
                            "category": p.category,
                            "category_label": CATEGORY_LABELS.get(p.category, p.category),
                            "weight_g": p.weight_g,
                            "image_url": p.image_url,
                            "owned": p.owned,
                            "tournaments": set(),
                            "combos": set(),
                            "active_rounds": 0,
                            "pos_rounds": 0,
                            "neg_rounds": 0,
                            "taken": 0,
                            "given": 0,
                        },
                    )
                    p_entry["tournaments"].add(t.id)
                    p_entry["combos"].add(combo.display_name)
                    p_entry["taken"] += s.taken
                    p_entry["given"] += s.given
                    if active:
                        p_entry["active_rounds"] += 1
                        p_entry["pos_rounds"] += pos_round
                        p_entry["neg_rounds"] += neg_round

    def finalize_entry(e: dict) -> dict:
        diff = e["taken"] - e["given"]
        pts_total = e["taken"] + e["given"]
        decided = e["pos_rounds"] + e["neg_rounds"]
        return {
            **e,
            "tournaments_count": len(e["tournaments"]),
            "diff": diff,
            "diff_per_round": round(diff / e["active_rounds"], 2) if e["active_rounds"] > 0 else 0.0,
            "point_share": round((e["taken"] / pts_total) * 100, 1) if pts_total > 0 else 0.0,
            "win_rate": round((e["pos_rounds"] / decided) * 100, 1) if decided > 0 else 0.0,
        }

    all_part_stats = [finalize_entry(v) for v in part_acc.values()]
    combo_stats = sorted(
        [finalize_entry(v) for v in combo_acc.values()],
        key=lambda x: (x["diff"], x["point_share"], x["taken"]),
        reverse=True,
    )

    if category == "all":
        filtered_parts = all_part_stats
    elif category == "cx":
        filtered_parts = [p for p in all_part_stats if p["category"] in CX_CATEGORIES]
    elif category == "bit":
        filtered_parts = [p for p in all_part_stats if p["category"] in {"bit", "ratchet_bit"}]
    else:
        filtered_parts = [p for p in all_part_stats if p["category"] == category]

    filtered_parts.sort(key=lambda x: (x["diff"], x["point_share"], x["taken"]), reverse=True)

    chart_parts = filtered_parts[:12]
    chart_labels = [p["name"] for p in chart_parts]
    chart_diffs = [p["diff"] for p in chart_parts]
    chart_point_shares = [p["point_share"] for p in chart_parts]
    chart_superior_rates = [p["win_rate"] for p in chart_parts]

    sorted_tourneys = sorted(tournaments, key=lambda t: (t.event_date, t.id))
    tournament_trend = []
    for t in sorted_tourneys:
        t_rounds = len(t.rounds)
        t_wins = sum(1 for r in t.rounds if r.is_win)
        t_taken = sum(s.taken for r in t.rounds for s in r.scores)
        t_given = sum(s.given for r in t.rounds for s in r.scores)
        tournament_trend.append(
            {
                "label": t.name,
                "date": t.event_date.strftime("%d.%m"),
                "win_rate": round((t_wins / t_rounds) * 100, 1) if t_rounds > 0 else 0.0,
                "diff": t_taken - t_given,
                "wins": t_wins,
                "losses": t_rounds - t_wins,
            }
        )

    overall = {
        "tournaments": len(tournaments),
        "rounds": total_rounds,
        "wins": total_wins,
        "losses": total_rounds - total_wins,
        "win_rate": round((total_wins / total_rounds) * 100, 1) if total_rounds > 0 else 0.0,
        "taken": total_taken,
        "given": total_given,
        "diff": total_taken - total_given,
    }

    return templates.TemplateResponse(
        request=request,
        name="analytics.html",
        context={
            "overall": overall,
            "part_stats": filtered_parts,
            "combo_stats": combo_stats,
            "selected_category": category,
            "selected_tournament_id": selected_tid,
            "all_tournaments": all_tournaments,
            "chart_labels": chart_labels,
            "chart_diffs": chart_diffs,
            "chart_win_rates": chart_point_shares,
            "chart_point_shares": chart_point_shares,
            "chart_superior_rates": chart_superior_rates,
            "tournament_trend": tournament_trend,
        },
    )