from datetime import date
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

import app.core as core
from app.database import get_db
from app.models import (
    DeckCombo,
    DeckComboPart,
    MetaCombo,
    Part,
    Player,
    Tournament,
    User,
)
from app.routers.meta import (
    PartMatcher,
    _build_personal_stats_by_part_sig,
    _extract_meta_components,
    _recommend_best_3on3,
)

router = APIRouter()


def _sig_key(part_ids: list[int] | set[int] | frozenset[int]) -> str:
    return ",".join(str(i) for i in sorted(set(part_ids)))


def _build_part_personal_stats(db: Session, user_id: int) -> dict[str, dict]:
    combos = (
        db.execute(
            select(DeckCombo)
            .join(Tournament, Tournament.id == DeckCombo.tournament_id)
            .where(Tournament.user_id == user_id)
            .options(
                selectinload(DeckCombo.parts),
                selectinload(DeckCombo.scores),
            )
        )
        .scalars()
        .all()
    )
    acc: dict[int, dict] = {}
    for c in combos:
        tk = sum(s.taken for s in c.scores)
        gv = sum(s.given for s in c.scores)
        active = sum(1 for s in c.scores if s.taken > 0 or s.given > 0)
        if active == 0 and tk == 0 and gv == 0:
            continue
        for dp in c.parts:
            e = acc.setdefault(dp.part_id, {"taken": 0, "given": 0, "active_rounds": 0})
            e["taken"] += tk
            e["given"] += gv
            e["active_rounds"] += active

    out: dict[str, dict] = {}
    for pid, e in acc.items():
        diff = e["taken"] - e["given"]
        pts_tot = e["taken"] + e["given"]
        out[str(pid)] = {
            "diff": diff,
            "taken": e["taken"],
            "given": e["given"],
            "active_rounds": e["active_rounds"],
            "point_share": round((e["taken"] / pts_tot) * 100, 1) if pts_tot > 0 else 0.0,
        }
    return out


@router.get("/lab", response_class=HTMLResponse)
def combo_lab_page(
    request: Request,
    from_tournament: str = "",
    error: Optional[str] = None,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    eff_parts = core.get_effective_parts(db, current_user.id)
    eff_parts.sort(key=lambda p: (not p.owned, p.name.lower()))
    players = db.execute(select(Player).order_by(Player.name.asc())).scalars().all()
    tournaments = (
        db.execute(
            select(Tournament)
            .where(Tournament.user_id == current_user.id)
            .options(
                selectinload(Tournament.combos)
                .selectinload(DeckCombo.parts)
                .selectinload(DeckComboPart.part)
            )
            .order_by(Tournament.event_date.desc(), Tournament.id.desc())
            .limit(40)
        )
        .scalars()
        .all()
    )

    parts_payload = [
        {
            "id": p.id,
            "name": p.name,
            "category": p.category,
            "line": p.line,
            "weight_g": p.weight_g,
            "owned": bool(p.owned),
            "image_url": p.image_url or "",
        }
        for p in eff_parts
    ]

    personal_raw = _build_personal_stats_by_part_sig(db, current_user.id)
    personal_combos = {_sig_key(sig): stats for sig, stats in personal_raw.items()}
    part_stats = _build_part_personal_stats(db, current_user.id)

    matcher = PartMatcher(eff_parts)
    meta_rows = db.execute(select(MetaCombo).order_by(MetaCombo.rank.asc())).scalars().all()
    meta_by_sig: dict[str, dict] = {}
    evaluated_for_rec: list[dict] = []
    for mc in meta_rows:
        comps = _extract_meta_components(mc)
        matched_ids: list[int] = []
        matched_role_map: dict[str, str] = {}
        all_matched = True
        all_owned = True
        for role, _label, cats, names in comps:
            hit = matcher.find(cats, names)
            if hit:
                matched_ids.append(hit.id)
                matched_role_map[role] = hit.name
                if not hit.owned:
                    all_owned = False
            else:
                all_matched = False
                all_owned = False
        if all_matched and matched_ids:
            sk = _sig_key(matched_ids)
            if sk not in meta_by_sig:
                meta_by_sig[sk] = {
                    "display_name": mc.display_name,
                    "tier": mc.tier or "",
                    "rank": mc.rank,
                    "games": mc.games,
                    "wins": mc.wins,
                    "conversion": round(mc.conversion, 1),
                    "pick_rate": round(mc.pick_rate, 1),
                }
            if all_owned:
                evaluated_for_rec.append(
                    {
                        "combo": mc,
                        "readiness": "ready",
                        "part_ids": set(matched_ids),
                        "role_map": matched_role_map,
                    }
                )

    rec_items = _recommend_best_3on3(evaluated_for_rec)
    recommended_lab_slots = [
        {
            "line_type": item["combo"].line_type if item["combo"].line_type in {"BX_UX", "CX"} else "BX_UX",
            "parts": item["role_map"],
        }
        for item in rec_items[:3]
    ]

    initial_slots = [
        {"line_type": "BX_UX", "parts": {}},
        {"line_type": "BX_UX", "parts": {}},
        {"line_type": "BX_UX", "parts": {}},
    ]
    selected_from_tid: Optional[int] = int(from_tournament) if from_tournament.isdigit() else None
    if selected_from_tid is not None:
        src = next((t for t in tournaments if t.id == selected_from_tid), None)
        if src:
            for idx, combo in enumerate(src.combos[:3]):
                role_map = {dp.role: dp.part.name for dp in combo.parts if dp.part}
                initial_slots[idx] = {
                    "line_type": combo.line_type if combo.line_type in {"BX_UX", "CX"} else "BX_UX",
                    "parts": role_map,
                }

    return core.templates.TemplateResponse(
        request=request,
        name="lab.html",
        context={
            "parts_payload": parts_payload,
            "personal_combos": personal_combos,
            "part_stats": part_stats,
            "meta_by_sig": meta_by_sig,
            "recommended_lab_slots": recommended_lab_slots,
            "initial_slots": initial_slots,
            "tournaments": tournaments,
            "selected_from_tid": selected_from_tid,
            "players": players,
            "today": date.today().isoformat(),
            "error": error,
        },
    )


@router.post("/lab/create-tournament")
async def lab_create_tournament(
    request: Request,
    tournament_name: str = Form(...),
    event_date: str = Form(""),
    format_type: str = Form("3on3"),
    player_id: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    form = await request.form()
    cleaned_name = tournament_name.strip() or f"Lab 3on3 {date.today().strftime('%d.%m.%Y')}"
    try:
        parsed_date = date.fromisoformat(event_date.strip()) if event_date.strip() else date.today()
    except ValueError:
        parsed_date = date.today()

    pid: Optional[int] = int(player_id) if player_id.isdigit() else None
    if pid is not None and not db.get(Player, pid):
        pid = None
    if pid is None and current_user.password_hash:
        pid = core.ensure_player_for_user(db, current_user).id

    resolved_slots: list[tuple[str, list[tuple[str, Part]]]] = []
    for idx in (1, 2, 3):
        prefix = f"slot_{idx}_"
        line_type = str(form.get(prefix + "line_type", "BX_UX")).strip()
        blade = str(form.get(prefix + "blade", "")).strip()
        lock_chip = str(form.get(prefix + "lock_chip", "")).strip()
        main_blade = str(form.get(prefix + "main_blade", "")).strip()
        over_blade = str(form.get(prefix + "over_blade", "")).strip()
        assist_blade = str(form.get(prefix + "assist_blade", "")).strip()
        ratchet = str(form.get(prefix + "ratchet", "")).strip()
        bit = str(form.get(prefix + "bit", "")).strip()

        has_any = any([blade, lock_chip, main_blade, over_blade, assist_blade, ratchet, bit])
        if not has_any:
            continue

        selected_parts, err = core.resolve_combo_parts(
            db,
            line_type,
            blade,
            lock_chip,
            main_blade,
            over_blade,
            assist_blade,
            ratchet,
            bit,
        )
        if err:
            return RedirectResponse(
                url=f"/lab?{urlencode({'error': f'Slot {idx}: {err}'})}",
                status_code=303,
            )
        resolved_slots.append((line_type, selected_parts))

    if not resolved_slots:
        return RedirectResponse(
            url=f"/lab?{urlencode({'error': 'Turnuva oluşturmak için en az 1 eksiksiz kombo seçmelisin.'})}",
            status_code=303,
        )

    t = Tournament(
        user_id=current_user.id,
        player_id=pid,
        name=cleaned_name[:150],
        event_date=parsed_date,
        format_type=(format_type.strip() or "3on3")[:32],
    )
    db.add(t)
    db.flush()

    for slot_order, (line_type, selected_parts) in enumerate(resolved_slots, start=1):
        display_name = " ".join(p.name for _, p in selected_parts)
        combo = DeckCombo(
            tournament_id=t.id,
            slot_order=slot_order,
            line_type=line_type,
            display_name=display_name[:200],
        )
        db.add(combo)
        db.flush()
        for role, part in selected_parts:
            db.add(DeckComboPart(deck_combo_id=combo.id, part_id=part.id, role=role))

    db.commit()
    return RedirectResponse(url=f"/tournaments/{t.id}", status_code=303)
