import html
import json
from datetime import date
import re
import threading
import time
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

import app.core as core
from app.database import SessionLocal, get_db
from app.meta_sync import sync_meta_from_beywatch
from app.models import DeckCombo, DeckComboPart, MetaCombo, MetaSyncInfo, Part, RoundScore, Tournament, User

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
            self.register(p)

    def register(self, p: Part) -> None:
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


TIER_WEIGHTS = {"X": 500.0, "S": 350.0, "A": 200.0, "B": 100.0, "C": 50.0}
TIER_IMPACT = {"X": 5, "S": 3, "A": 2, "B": 1, "C": 1}
ROLE_SHORT_LABELS = {
    "blade": "Blade",
    "main_blade": "Main Blade",
    "lock_chip": "Lock Chip",
    "over_blade": "Over Blade",
    "assist_blade": "Assist Blade",
    "ratchet": "Ratchet",
    "bit": "Bit",
}


def _combo_quality_score(item: dict) -> float:
    mc: MetaCombo = item["combo"]
    tier_pts = TIER_WEIGHTS.get((mc.tier or "").upper(), 25.0)
    return tier_pts + (mc.conversion * 4.0) + min(mc.wins, 300) * 0.5 - min(mc.rank, 500) * 0.4


def _recommend_best_3on3(evaluated: list[dict]) -> list[dict]:
    """Elindeki %100 Hazir meta kombolardan parca cakismasi olmayan en guclu 3on3 desteyi secer."""
    ready_pool = [e for e in evaluated if e["readiness"] == "ready" and e["part_ids"]]
    if not ready_pool:
        return []

    ready_pool.sort(key=_combo_quality_score, reverse=True)
    candidates = ready_pool[:40]
    scores = [_combo_quality_score(c) for c in candidates]
    n = len(candidates)

    best_trio: tuple[int, ...] = ()
    best_score = -1.0

    # Once 3'lu cakismayan en iyi komboyu ara
    for i in range(n):
        p_i = candidates[i]["part_ids"]
        for j in range(i + 1, n):
            p_j = candidates[j]["part_ids"]
            if p_i & p_j:
                continue
            p_ij = p_i | p_j
            for k in range(j + 1, n):
                if p_ij & candidates[k]["part_ids"]:
                    continue
                total_sc = scores[i] + scores[j] + scores[k]
                if total_sc > best_score:
                    best_score = total_sc
                    best_trio = (i, j, k)
                break  # candidates skora gore sirali oldugundan ilk gecerli k bu (i, j) icin en iyidir

    if best_trio:
        return [candidates[idx] for idx in best_trio]

    # 3'lu cikmiyorsa 2'li cakismayan en iyi cifti don
    for i in range(n):
        for j in range(i + 1, n):
            if candidates[i]["part_ids"] & candidates[j]["part_ids"]:
                continue
            total_sc = scores[i] + scores[j]
            if total_sc > best_score:
                best_score = total_sc
                best_trio = (i, j)
            break

    if best_trio:
        return [candidates[idx] for idx in best_trio]

    return [candidates[0]]


ROLE_TO_CATS = {
    "blade": ["blade"],
    "main_blade": ["main_blade", "blade"],
    "lock_chip": ["lock_chip"],
    "over_blade": ["over_blade"],
    "assist_blade": ["assist_blade", "over_blade"],
    "ratchet": ["ratchet"],
    "bit": ["bit", "ratchet_bit"],
}


def _compute_upgrade_suggestions(evaluated: list[dict], matcher: Optional[PartMatcher] = None) -> list[dict]:
    """1 parca eksik olan meta kombolari gruplayip en yuksek getirili eksik parcalari siralar."""
    buckets: dict[tuple[str, str], dict] = {}
    for e in evaluated:
        if e["readiness"] != "one_away":
            continue
        missing_part = next((p for p in e["parts"] if not p["owned"]), None)
        if not missing_part:
            continue
        mc: MetaCombo = e["combo"]
        tier_up = (mc.tier or "").upper()
        key = (missing_part["role"], _norm(missing_part["label"]))
        if key not in buckets:
            in_wishlist = False
            if matcher is not None:
                cats = ROLE_TO_CATS.get(missing_part["role"], ["blade"])
                matched = matcher.find(cats, [missing_part["label"]])
                in_wishlist = bool(matched and matched.wishlist)
            buckets[key] = {
                "label": missing_part["label"],
                "role": missing_part["role"],
                "role_label": ROLE_SHORT_LABELS.get(missing_part["role"], missing_part["role"]),
                "in_wishlist": in_wishlist,
                "total_unlocks": 0,
                "top_tier_unlocks": 0,
                "impact_score": 0,
                "samples": [],
            }
        entry = buckets[key]
        entry["total_unlocks"] += 1
        if tier_up in {"X", "S"}:
            entry["top_tier_unlocks"] += 1
        entry["impact_score"] += TIER_IMPACT.get(tier_up, 1)
        if len(entry["samples"]) < 3:
            entry["samples"].append(mc.display_name)

    ranked = sorted(
        buckets.values(),
        key=lambda x: (x["top_tier_unlocks"], x["impact_score"], x["total_unlocks"]),
        reverse=True,
    )
    return ranked[:6]


def _build_personal_stats_by_part_sig(db: Session, user_id: Optional[int] = None) -> dict[frozenset[int], dict]:
    """Kullanicinin kendi turnuva kombo performansini parca-ID imzasina gore toplar."""
    stmt = select(DeckCombo).options(
        selectinload(DeckCombo.parts),
        selectinload(DeckCombo.scores),
    )
    if user_id is not None:
        stmt = stmt.join(Tournament, Tournament.id == DeckCombo.tournament_id).where(Tournament.user_id == user_id)
    combos = db.execute(stmt).scalars().all()
    acc: dict[frozenset[int], dict] = {}
    for c in combos:
        sig = frozenset(dp.part_id for dp in c.parts)
        if not sig:
            continue
        tk = sum(s.taken for s in c.scores)
        gv = sum(s.given for s in c.scores)
        active = sum(1 for s in c.scores if s.taken > 0 or s.given > 0)
        if active == 0 and tk == 0 and gv == 0:
            continue
        entry = acc.setdefault(
            sig,
            {"taken": 0, "given": 0, "active_rounds": 0, "tournaments": set()},
        )
        entry["taken"] += tk
        entry["given"] += gv
        entry["active_rounds"] += active
        entry["tournaments"].add(c.tournament_id)

    result: dict[frozenset[int], dict] = {}
    for sig, e in acc.items():
        result[sig] = {
            "taken": e["taken"],
            "given": e["given"],
            "diff": e["taken"] - e["given"],
            "active_rounds": e["active_rounds"],
            "tournaments_count": len(e["tournaments"]),
        }
    return result


def _insert_meta_combo_into_tournament(
    db: Session,
    mc: MetaCombo,
    tournament_id: int,
    matcher: PartMatcher,
    slot_order: int,
) -> DeckCombo:
    comps = _extract_meta_components(mc)
    resolved: list[tuple[str, Part]] = []
    for role, label, cats, candidates in comps:
        part = matcher.find(cats, candidates)
        if part is None:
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
            matcher.register(part)
        resolved.append((role, part))

    display_name = " ".join(p.name for _, p in resolved) if resolved else mc.display_name
    combo = DeckCombo(
        tournament_id=tournament_id,
        slot_order=slot_order,
        line_type=mc.line_type,
        display_name=display_name,
    )
    db.add(combo)
    db.flush()
    for role, part in resolved:
        db.add(DeckComboPart(deck_combo_id=combo.id, part_id=part.id, role=role))
    return combo


@router.get("/meta", response_class=HTMLResponse)
def meta_page(
    request: Request,
    readiness: str = "all",
    tier: str = "",
    line: str = "",
    q: str = "",
    sort: str = "rank",
    msg: Optional[str] = None,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    meta_combos = db.execute(select(MetaCombo).order_by(MetaCombo.rank.asc(), MetaCombo.wins.desc())).scalars().all()
    all_parts = core.get_effective_parts(db, current_user.id)
    sync_info = db.get(MetaSyncInfo, 1)
    tournaments = (
        db.execute(
            select(Tournament)
            .where(Tournament.user_id == current_user.id)
            .order_by(Tournament.event_date.desc(), Tournament.id.desc())
        )
        .scalars()
        .all()
    )
    personal_by_sig = _build_personal_stats_by_part_sig(db, current_user.id)

    matcher = PartMatcher(all_parts)
    evaluated: list[dict] = []
    ready_count = 0
    one_away_count = 0

    for mc in meta_combos:
        comps = _extract_meta_components(mc)
        parts_detail = []
        missing_labels = []
        weights = []
        matched_ids: list[int] = []
        all_matched = True

        for role, label, cats, candidates in comps:
            matched = matcher.find(cats, candidates)
            is_owned = bool(matched and matched.owned)
            if matched:
                matched_ids.append(matched.id)
            else:
                all_matched = False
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

        part_sig = frozenset(matched_ids) if (all_matched and matched_ids) else frozenset()
        personal = personal_by_sig.get(part_sig) if part_sig else None

        est_weight = round(sum(weights), 2) if weights else None
        weight_complete = len(parts_detail) > 0 and len(weights) == len(parts_detail)

        evaluated.append(
            {
                "combo": mc,
                "parts": parts_detail,
                "part_ids": part_sig,
                "missing": missing_labels,
                "missing_count": missing_cnt,
                "readiness": status_key,
                "est_weight": est_weight,
                "weight_complete": weight_complete,
                "personal": personal,
            }
        )

    recommended_3on3 = _recommend_best_3on3(evaluated)
    upgrade_suggestions = _compute_upgrade_suggestions(evaluated, matcher)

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
            "recommended_3on3": recommended_3on3,
            "upgrade_suggestions": upgrade_suggestions,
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


@router.post("/meta/create-recommended-deck")
def create_tournament_from_recommended_deck(
    meta_ids: list[int] = Form(...),
    tournament_name: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    clean_ids = list(dict.fromkeys(meta_ids))[:3]
    if not clean_ids:
        return RedirectResponse(url="/meta", status_code=303)

    meta_combos = (
        db.execute(select(MetaCombo).where(MetaCombo.id.in_(clean_ids))).scalars().all()
    )
    by_id = {mc.id: mc for mc in meta_combos}
    ordered = [by_id[mid] for mid in clean_ids if mid in by_id]
    if not ordered:
        return RedirectResponse(url="/meta", status_code=303)

    t_name = tournament_name.strip() or f"Meta 3on3 ({date.today().strftime('%d.%m.%Y')})"
    pid = core.ensure_player_for_user(db, current_user).id if current_user.password_hash else None
    t = Tournament(
        user_id=current_user.id,
        player_id=pid,
        name=t_name,
        event_date=date.today(),
        format_type="3on3",
    )
    db.add(t)
    db.flush()

    all_parts = db.execute(select(Part)).scalars().all()
    matcher = PartMatcher(all_parts)
    for slot, mc in enumerate(ordered, start=1):
        _insert_meta_combo_into_tournament(db, mc, t.id, matcher, slot)

    db.commit()
    return RedirectResponse(url=f"/tournaments/{t.id}", status_code=303)


@router.post("/meta/wishlist-part")
def toggle_meta_wishlist_part(
    request: Request,
    name: str = Form(...),
    role: str = Form("blade"),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Parça adı boş olamaz.")

    cats = ROLE_TO_CATS.get(role.strip(), ["blade"])
    all_parts = db.execute(select(Part)).scalars().all()
    matcher = PartMatcher(all_parts)
    part = matcher.find(cats, [clean_name])

    if part is None:
        default_cat = cats[0]
        part = Part(
            name=clean_name[:120],
            category=default_cat,
            line="CX" if default_cat in core.CX_CATEGORIES else "UNKNOWN",
            owned=False,
            wishlist=False,
            source="meta",
        )
        db.add(part)
        db.flush()
        up = core.upsert_user_part(db, current_user.id, part.id, wishlist=True)
    else:
        up = core.upsert_user_part(db, current_user.id, part.id)
        up.wishlist = not up.wishlist

    db.commit()

    if request.headers.get("HX-Request"):
        vals_json = html.escape(json.dumps({"name": clean_name, "role": role.strip()}, ensure_ascii=False))
        if up.wishlist:
            cls = "border-th-warn bg-th-surface2 text-th-warn"
            label = "★ Listede"
        else:
            cls = "border-th-border bg-th-surface hover:bg-th-surface3 text-th-muted hover:text-th-text"
            label = "+ Alınacak"
        return HTMLResponse(
            f"""
            <button type="button"
                hx-post="/meta/wishlist-part"
                hx-vals="{vals_json}"
                hx-swap="outerHTML"
                title="Alınacaklar listesine ekle / çıkar"
                class="px-2 py-1 rounded-[2px] border text-[10px] font-semibold transition cursor-pointer {cls}">
                {label}
            </button>
            """
        )

    return RedirectResponse(url="/meta", status_code=303)


@router.post("/meta/{meta_id}/add-to-tournament")
def add_meta_combo_to_tournament(
    meta_id: int,
    tournament_id: int = Form(...),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    mc = db.get(MetaCombo, meta_id)
    if not mc:
        raise HTTPException(status_code=404, detail="Meta kombo bulunamadı.")
    tournament = db.get(Tournament, tournament_id)
    if not tournament or tournament.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    all_parts = db.execute(select(Part)).scalars().all()
    matcher = PartMatcher(all_parts)
    next_slot = (
        db.execute(
            select(func.coalesce(func.max(DeckCombo.slot_order), 0)).where(
                DeckCombo.tournament_id == tournament_id
            )
        ).scalar_one()
        + 1
    )
    _insert_meta_combo_into_tournament(db, mc, tournament_id, matcher, next_slot)
    db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)
