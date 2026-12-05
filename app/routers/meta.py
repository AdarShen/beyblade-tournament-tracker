import html
import re
import threading
import time
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import app.core as core
from app.database import SessionLocal, get_db
from app.meta_sync import sync_meta_from_beywatch
from app.models import DeckCombo, DeckComboPart, MetaCombo, MetaSyncInfo, Part, Tournament

router = APIRouter()

_meta_sync_lock = threading.Lock()
_meta_sync_state: dict = {
    "status": "idle",  # idle | running | done | error
    "message": "",
    "updated_at": 0.0,
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _strip_parens(text: str) -> str:
    return re.sub(r"\s*\([^)]*\)", "", text).strip()


def _word_key(text: str) -> tuple[str, ...]:
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    words = re.findall(r"[a-z0-9]+", spaced.lower())
    return tuple(sorted(words))


class PartMatcher:
    """Kullanicinin Part tablosu uzerinde hizli ve esnek eslestirme yapar."""

    def __init__(self, parts: list[Part]) -> None:
        self.by_cat_norm: dict[str, dict[str, Part]] = {}
        self.by_cat_words: dict[str, dict[tuple[str, ...], Part]] = {}

        # Owned parcalara oncelik ver
        ordered = sorted(parts, key=lambda p: (not p.owned, p.id))
        for p in ordered:
            cat = p.category
            norm_map = self.by_cat_norm.setdefault(cat, {})
            word_map = self.by_cat_words.setdefault(cat, {})

            n_full = _norm(p.name)
            n_stripped = _norm(_strip_parens(p.name))
            wk = _word_key(_strip_parens(p.name))

            norm_map.setdefault(n_full, p)
            if n_stripped:
                norm_map.setdefault(n_stripped, p)
            if wk:
                word_map.setdefault(wk, p)

    def find(self, categories: list[str], names: list[str]) -> Optional[Part]:
        clean_names = [n.strip() for n in names if n and n.strip()]
        if not clean_names:
            return None

        for cat in categories:
            norm_map = self.by_cat_norm.get(cat, {})
            for name in clean_names:
                hit = norm_map.get(_norm(name))
                if hit:
                    return hit
                hit = norm_map.get(_norm(_strip_parens(name)))
                if hit:
                    return hit

        for cat in categories:
            word_map = self.by_cat_words.get(cat, {})
            for name in clean_names:
                hit = word_map.get(_word_key(_strip_parens(name)))
                if hit:
                    return hit

        return None


def _extract_meta_components(mc: MetaCombo) -> list[tuple[str, str, list[str], list[str]]]:
    """(role, display_label, allowed_categories, candidate_names) listesi doner."""
    comps: list[tuple[str, str, list[str], list[str]]] = []
    if mc.line_type == "CX":
        if mc.lock_chip_name:
            comps.append(("lock_chip", mc.lock_chip_name, ["lock_chip"], [mc.lock_chip_name]))
        if mc.blade_name:
            names = [mc.blade_name] + ([mc.blade_alt_name] if mc.blade_alt_name else [])
            comps.append(("main_blade", mc.blade_name, ["main_blade", "blade"], names))
        if mc.over_blade_name:
            comps.append(("over_blade", mc.over_blade_name, ["over_blade"], [mc.over_blade_name]))
        if mc.assist_blade_name:
            comps.append(("assist_blade", mc.assist_blade_name, ["assist_blade", "over_blade"], [mc.assist_blade_name]))
    else:
        if mc.blade_name:
            names = [mc.blade_name] + ([mc.blade_alt_name] if mc.blade_alt_name else [])
            comps.append(("blade", mc.blade_name, ["blade"], names))

    if mc.ratchet_name:
        comps.append(("ratchet", mc.ratchet_name, ["ratchet"], [mc.ratchet_name]))
    if mc.bit_name:
        comps.append(("bit", mc.bit_name, ["bit", "ratchet_bit"], [mc.bit_name]))
    return comps


def _run_meta_sync_worker() -> None:
    db = SessionLocal()
    try:
        res = sync_meta_from_beywatch(db)
        msg = (
            f"WBO Meta senkronizasyonu tamamlandı: {res['tournaments']} turnuvadan "
            f"{res['total']} meta kombo güncellendi."
        )
        with _meta_sync_lock:
            _meta_sync_state["status"] = "done"
            _meta_sync_state["message"] = msg
            _meta_sync_state["updated_at"] = time.time()
    except Exception:
        core.logger.exception("WBO Meta senkronizasyon hatasi")
        with _meta_sync_lock:
            _meta_sync_state["status"] = "error"
            _meta_sync_state["message"] = "Meta verisi çekilirken bir hata oluştu. Lütfen daha sonra tekrar dene."
            _meta_sync_state["updated_at"] = time.time()
    finally:
        db.close()


def _render_meta_sync_banner() -> str:
    with _meta_sync_lock:
        status = _meta_sync_state["status"]
        msg = _meta_sync_state["message"]

    if status == "running":
        return """
        <div id="meta-sync-status"
             hx-get="/meta/sync/status"
             hx-trigger="every 2s"
             hx-swap="outerHTML"
             class="px-3 py-2 rounded-[2px] border border-th-border bg-th-surface2 font-mono text-xs text-th-text flex items-center gap-2">
            <svg class="w-3.5 h-3.5 animate-spin text-th-accent shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>
            <span>WBO / Beywatch meta verileri çekiliyor...</span>
        </div>
        """
    if status == "done":
        return f"""
        <div id="meta-sync-status"
             class="px-3 py-2 rounded-[2px] border border-th-border bg-th-surface2 text-xs text-th-pos flex flex-wrap items-center justify-between gap-2">
            <span>{html.escape(msg)}</span>
            <a href="/meta" class="font-mono underline font-semibold text-th-text hover:text-th-accent">Yenile</a>
        </div>
        """
    if status == "error":
        return f"""
        <div id="meta-sync-status"
             class="px-3 py-2 rounded-[2px] border border-th-neg-border bg-th-neg-bg text-xs text-th-neg">
            {html.escape(msg)}
        </div>
        """
    return '<div id="meta-sync-status"></div>'


@router.get("/meta", response_class=HTMLResponse)
def meta_page(
    request: Request,
    readiness: str = "all",
    tier: str = "",
    line: str = "",
    q: str = "",
    sort: str = "rank",
    msg: Optional[str] = None,
    db: Session = Depends(get_db),
):
    meta_combos = db.execute(select(MetaCombo).order_by(MetaCombo.rank.asc(), MetaCombo.wins.desc())).scalars().all()
    all_parts = db.execute(select(Part)).scalars().all()
    sync_info = db.get(MetaSyncInfo, 1)
    tournaments = (
        db.execute(select(Tournament).order_by(Tournament.event_date.desc(), Tournament.id.desc()))
        .scalars()
        .all()
    )

    matcher = PartMatcher(all_parts)
    evaluated: list[dict] = []
    ready_count = 0
    one_away_count = 0

    for mc in meta_combos:
        comps = _extract_meta_components(mc)
        parts_detail = []
        missing_labels = []
        weights = []

        for role, label, cats, candidates in comps:
            matched = matcher.find(cats, candidates)
            is_owned = bool(matched and matched.owned)
            if not is_owned:
                missing_labels.append(label)
            if matched and matched.weight_g is not None:
                weights.append(matched.weight_g)
            parts_detail.append(
                {
                    "role": role,
                    "label": label,
                    "owned": is_owned,
                    "matched_name": matched.name if matched else None,
                    "weight_g": matched.weight_g if matched else None,
                }
            )

        missing_cnt = len(missing_labels)
        if missing_cnt == 0 and len(parts_detail) > 0:
            status_key = "ready"
            ready_count += 1
        elif missing_cnt == 1:
            status_key = "one_away"
            one_away_count += 1
        else:
            status_key = "missing"

        est_weight = round(sum(weights), 2) if weights else None
        weight_complete = len(parts_detail) > 0 and len(weights) == len(parts_detail)

        evaluated.append(
            {
                "combo": mc,
                "parts": parts_detail,
                "missing": missing_labels,
                "missing_count": missing_cnt,
                "readiness": status_key,
                "est_weight": est_weight,
                "weight_complete": weight_complete,
            }
        )

    # Filtreleme
    filtered = evaluated
    if readiness == "ready":
        filtered = [e for e in filtered if e["readiness"] == "ready"]
    elif readiness == "one_away":
        filtered = [e for e in filtered if e["readiness"] == "one_away"]

    tier_clean = tier.strip().upper()
    if tier_clean in {"X", "S", "A", "B", "C"}:
        filtered = [e for e in filtered if (e["combo"].tier or "").upper() == tier_clean]

    line_clean = line.strip().upper()
    if line_clean in {"BX_UX", "CX"}:
        filtered = [e for e in filtered if e["combo"].line_type == line_clean]

    q_clean = q.strip().lower()
    if q_clean:
        filtered = [
            e
            for e in filtered
            if q_clean in e["combo"].display_name.lower()
            or q_clean in (e["combo"].blade_name or "").lower()
            or q_clean in (e["combo"].blade_alt_name or "").lower()
            or q_clean in (e["combo"].ratchet_name or "").lower()
            or q_clean in (e["combo"].bit_name or "").lower()
            or q_clean in (e["combo"].assist_blade_name or "").lower()
        ]

    if sort == "wins":
        filtered.sort(key=lambda e: (e["combo"].wins, e["combo"].games), reverse=True)
    elif sort == "games":
        filtered.sort(key=lambda e: (e["combo"].games, e["combo"].wins), reverse=True)
    elif sort == "conversion":
        filtered.sort(key=lambda e: (e["combo"].conversion, e["combo"].wins), reverse=True)
    else:
        filtered.sort(key=lambda e: (e["combo"].rank, -e["combo"].wins, -e["combo"].games))

    total_matched = len(filtered)
    shown = filtered[:120]

    with _meta_sync_lock:
        sync_running = _meta_sync_state["status"] == "running"

    return core.templates.TemplateResponse(
        request=request,
        name="meta.html",
        context={
            "items": shown,
            "total_matched": total_matched,
            "total_meta": len(meta_combos),
            "ready_count": ready_count,
            "one_away_count": one_away_count,
            "sync_info": sync_info,
            "sync_running": sync_running,
            "tournaments": tournaments,
            "selected_readiness": readiness,
            "selected_tier": tier_clean,
            "selected_line": line_clean,
            "selected_sort": sort,
            "q": q,
            "msg": msg,
        },
    )


@router.post("/meta/sync")
def trigger_meta_sync(request: Request):
    with _meta_sync_lock:
        if _meta_sync_state["status"] != "running":
            _meta_sync_state["status"] = "running"
            _meta_sync_state["message"] = ""
            _meta_sync_state["updated_at"] = time.time()
            thread = threading.Thread(target=_run_meta_sync_worker, daemon=True)
            thread.start()

    if request.headers.get("HX-Request"):
        return HTMLResponse(_render_meta_sync_banner())

    msg = "WBO Meta senkronizasyonu arka planda başlatıldı."
    return RedirectResponse(url=f"/meta?{urlencode({'msg': msg})}", status_code=303)


@router.get("/meta/sync/status", response_class=HTMLResponse)
def meta_sync_status():
    return HTMLResponse(_render_meta_sync_banner())


@router.post("/meta/{meta_id}/add-to-tournament")
def add_meta_combo_to_tournament(
    meta_id: int,
    tournament_id: int = Form(...),
    db: Session = Depends(get_db),
):
    mc = db.get(MetaCombo, meta_id)
    if not mc:
        raise HTTPException(status_code=404, detail="Meta kombo bulunamadı.")
    tournament = db.get(Tournament, tournament_id)
    if not tournament:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    all_parts = db.execute(select(Part)).scalars().all()
    matcher = PartMatcher(all_parts)
    comps = _extract_meta_components(mc)

    resolved: list[tuple[str, Part]] = []
    for role, label, cats, candidates in comps:
        part = matcher.find(cats, candidates)
        if part is None:
            # Parca henuz katalogda yoksa temizce ekle ki 1-tik aktarma hic kirilmasin
            default_cat = cats[0]
            part = Part(
                name=label,
                category=default_cat,
                line="CX" if default_cat in core.CX_CATEGORIES else "UNKNOWN",
                owned=False,
                source="meta",
                image_url=mc.image_url if role in {"blade", "main_blade"} else None,
            )
            db.add(part)
            db.flush()
        resolved.append((role, part))

    display_name = " ".join(p.name for _, p in resolved) if resolved else mc.display_name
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
        line_type=mc.line_type,
        display_name=display_name,
    )
    db.add(combo)
    db.flush()

    for role, part in resolved:
        db.add(DeckComboPart(deck_combo_id=combo.id, part_id=part.id, role=role))

    db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)
