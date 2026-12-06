import html
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

import app.core as core
from app.database import get_db
from app.models import DeckCombo, DeckComboPart, Part, Player, Round, RoundScore, Tournament, User, UserPart

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    q: str = "",
    fmt: str = "",
    player_id: str = "",
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    players = db.execute(select(Player).order_by(Player.name.asc())).scalars().all()
    selected_pid: Optional[int] = int(player_id) if player_id.isdigit() else None

    tournaments = (
        db.execute(
            select(Tournament)
            .where(Tournament.user_id == current_user.id)
            .options(
                selectinload(Tournament.player),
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

    all_cards = []
    career_rounds = 0
    career_wins = 0
    career_taken = 0
    career_given = 0

    for t in tournaments:
        wins = sum(1 for r in t.rounds if r.is_win)
        losses = sum(1 for r in t.rounds if not r.is_win)
        taken = sum(s.taken for r in t.rounds for s in r.scores)
        given = sum(s.given for r in t.rounds for s in r.scores)
        if selected_pid is None or t.player_id == selected_pid:
            career_rounds += len(t.rounds)
            career_wins += wins
            career_taken += taken
            career_given += given
        all_cards.append(
            {
                "tournament": t,
                "wins": wins,
                "losses": losses,
                "taken": taken,
                "given": given,
                "diff": taken - given,
                "placement_tier": core.get_placement_tier(t.placement),
                "combo_thumbs": [
                    {"name": c.display_name, "image_url": core.get_combo_thumb(c)}
                    for c in t.combos
                ],
            }
        )

    fmt_clean = fmt.strip()
    q_clean = q.strip().lower()
    tournament_cards = all_cards
    if selected_pid is not None:
        tournament_cards = [c for c in tournament_cards if c["tournament"].player_id == selected_pid]
    if fmt_clean:
        tournament_cards = [
            c for c in tournament_cards if c["tournament"].format_type.lower() == fmt_clean.lower()
        ]
    if q_clean:
        tournament_cards = [
            c
            for c in tournament_cards
            if q_clean in c["tournament"].name.lower()
            or q_clean in (c["tournament"].placement or "").lower()
            or (c["tournament"].player and q_clean in c["tournament"].player.name.lower())
            or any(q_clean in ct["name"].lower() for ct in c["combo_thumbs"])
        ]

    combo_stmt = (
        select(
            DeckCombo.display_name,
            func.count(func.distinct(DeckCombo.tournament_id)).label("tournaments_used"),
            func.coalesce(func.sum(RoundScore.taken), 0).label("total_taken"),
            func.coalesce(func.sum(RoundScore.given), 0).label("total_given"),
        )
        .join(Tournament, Tournament.id == DeckCombo.tournament_id)
        .outerjoin(RoundScore, RoundScore.deck_combo_id == DeckCombo.id)
        .where(Tournament.user_id == current_user.id)
    )
    if selected_pid is not None:
        combo_stmt = combo_stmt.where(Tournament.player_id == selected_pid)
    combo_stats_rows = db.execute(
        combo_stmt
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

    career_t_count = (
        sum(1 for t in tournaments if t.player_id == selected_pid)
        if selected_pid is not None
        else len(tournaments)
    )
    career = {
        "tournaments": career_t_count,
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
    owned_parts = db.execute(
        select(func.count(UserPart.id)).where(UserPart.user_id == current_user.id, UserPart.owned.is_(True))
    ).scalar_one()

    return core.templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "tournament_cards": tournament_cards,
            "total_tournaments_count": career_t_count,
            "all_tournaments_count": len(all_cards),
            "combo_stats": combo_stats_rows,
            "max_combo_abs_diff": max_combo_abs_diff,
            "career": career,
            "players": players,
            "selected_player_id": selected_pid,
            "total_parts": total_parts,
            "owned_parts": owned_parts,
            "q": q,
            "selected_fmt": fmt_clean,
            "today": date.today().isoformat(),
        },
    )


@router.post("/tournaments")
def create_tournament(
    name: str = Form(...),
    event_date: str = Form(...),
    format_type: str = Form("3on3"),
    placement: str = Form(""),
    notes: str = Form(""),
    player_id: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    cleaned_name = name.strip()
    if not cleaned_name:
        raise HTTPException(status_code=400, detail="Turnuva adı boş olamaz.")
    try:
        parsed_date = date.fromisoformat(event_date.strip()) if event_date.strip() else date.today()
    except ValueError:
        raise HTTPException(status_code=400, detail="Geçersiz tarih formatı.")

    resolved_pid: Optional[int] = None
    if player_id.strip().isdigit():
        p = db.get(Player, int(player_id.strip()))
        if p:
            resolved_pid = p.id
    elif current_user.password_hash:
        resolved_pid = core.ensure_player_for_user(db, current_user).id

    t = Tournament(
        user_id=current_user.id,
        player_id=resolved_pid,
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


@router.post("/tournaments/{tournament_id}/edit")
def edit_tournament(
    tournament_id: int,
    name: str = Form(...),
    event_date: str = Form(...),
    format_type: str = Form("3on3"),
    placement: str = Form(""),
    notes: str = Form(""),
    player_id: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    t = db.get(Tournament, tournament_id)
    if not t or t.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    cleaned_name = name.strip()
    if not cleaned_name:
        return core.redirect_with_error(tournament_id, "Turnuva adı boş olamaz.")
    try:
        parsed_date = date.fromisoformat(event_date.strip()) if event_date.strip() else t.event_date
    except ValueError:
        return core.redirect_with_error(tournament_id, "Geçersiz tarih formatı.")

    resolved_pid: Optional[int] = None
    if player_id.strip().isdigit():
        p = db.get(Player, int(player_id.strip()))
        if p:
            resolved_pid = p.id

    t.player_id = resolved_pid
    t.name = cleaned_name
    t.event_date = parsed_date
    t.format_type = format_type.strip() or "3on3"
    t.placement = placement.strip() or None
    t.notes = notes.strip() or None
    db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@router.post("/tournaments/{tournament_id}/delete")
def delete_tournament(
    tournament_id: int,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    t = db.get(Tournament, tournament_id)
    if t and t.user_id == current_user.id:
        db.delete(t)
        db.commit()
    return RedirectResponse(url="/", status_code=303)


@router.get("/tournaments/{tournament_id}", response_class=HTMLResponse)
def tournament_detail(
    tournament_id: int,
    request: Request,
    error: Optional[str] = None,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    tournament = db.execute(
        select(Tournament)
        .where(Tournament.id == tournament_id, Tournament.user_id == current_user.id)
        .options(
            selectinload(Tournament.player),
            selectinload(Tournament.combos)
            .selectinload(DeckCombo.parts)
            .selectinload(DeckComboPart.part),
            selectinload(Tournament.rounds).selectinload(Round.scores),
        )
    ).scalar_one_or_none()

    if not tournament:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    up_map = core.get_user_parts_map(db, current_user.id)
    score_map: dict[tuple[int, int], RoundScore] = {}
    round_totals: dict[int, dict[str, int]] = {}
    combo_totals: dict[int, dict[str, int]] = {
        c.id: {"taken": 0, "given": 0, "diff": 0} for c in tournament.combos
    }
    combo_weights: dict[int, dict] = {c.id: core.compute_combo_weight(c, up_map) for c in tournament.combos}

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

    combo_thumbs = {c.id: core.get_combo_thumb(c) for c in tournament.combos}
    combo_part_chips = {
        c.id: [
            {
                "role": dp.role,
                "name": dp.part.name,
                "weight_g": up_map[dp.part.id].weight_g if dp.part.id in up_map else None,
                "image_url": dp.part.image_url,
            }
            for dp in c.parts
            if dp.part
        ]
        for c in tournament.combos
    }

    duplicate_parts = (
        core.detect_duplicate_deck_parts(tournament.combos)
        if tournament.format_type.lower() == "3on3"
        else []
    )

    copyable_tournaments = (
        db.execute(
            select(Tournament)
            .where(Tournament.id != tournament_id, Tournament.user_id == current_user.id)
            .options(selectinload(Tournament.combos))
            .order_by(Tournament.event_date.desc(), Tournament.id.desc())
        )
        .scalars()
        .all()
    )
    copyable_tournaments = [t for t in copyable_tournaments if len(t.combos) > 0]

    players = db.execute(select(Player).order_by(Player.name.asc())).scalars().all()
    all_parts = core.get_effective_parts(db, current_user.id)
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

    share_payload = {
        "name": tournament.name,
        "date": tournament.event_date.strftime("%d.%m.%Y"),
        "format": tournament.format_type,
        "placement": tournament.placement or "",
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
        "taken": grand_taken,
        "given": grand_given,
        "diff": grand_taken - grand_given,
        "combos": [
            {
                "id": c.id,
                "name": c.display_name,
                "line": c.line_type.replace("_", "/"),
                "weight": combo_weights[c.id]["total"],
                "taken": combo_totals[c.id]["taken"],
                "given": combo_totals[c.id]["given"],
                "diff": combo_totals[c.id]["diff"],
            }
            for c in tournament.combos
        ],
    }

    return core.templates.TemplateResponse(
        request=request,
        name="tournament.html",
        context={
            "tournament": tournament,
            "players": players,
            "placement_tier": core.get_placement_tier(tournament.placement),
            "score_map": score_map,
            "combo_totals": combo_totals,
            "combo_weights": combo_weights,
            "combo_thumbs": combo_thumbs,
            "combo_part_chips": combo_part_chips,
            "duplicate_parts": duplicate_parts,
            "copyable_tournaments": copyable_tournaments,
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
            "share_payload": share_payload,
            "error": error,
        },
    )


@router.post("/tournaments/{tournament_id}/copy-deck")
def copy_deck_from_tournament(
    tournament_id: int,
    source_tournament_id: int = Form(...),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    if source_tournament_id == tournament_id:
        return core.redirect_with_error(tournament_id, "Aynı turnuvadan deste kopyalanamaz.")

    target = db.get(Tournament, tournament_id)
    if not target or target.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    source = db.execute(
        select(Tournament)
        .where(Tournament.id == source_tournament_id, Tournament.user_id == current_user.id)
        .options(selectinload(Tournament.combos).selectinload(DeckCombo.parts))
    ).scalar_one_or_none()
    if not source or not source.combos:
        return core.redirect_with_error(tournament_id, "Kopyalanacak kaynak deste bulunamadı.")

    next_slot = (
        db.execute(
            select(func.coalesce(func.max(DeckCombo.slot_order), 0)).where(
                DeckCombo.tournament_id == tournament_id
            )
        ).scalar_one()
        + 1
    )

    for src_combo in source.combos:
        new_combo = DeckCombo(
            tournament_id=tournament_id,
            slot_order=next_slot,
            line_type=src_combo.line_type,
            display_name=src_combo.display_name,
        )
        db.add(new_combo)
        db.flush()
        for dp in src_combo.parts:
            db.add(DeckComboPart(deck_combo_id=new_combo.id, part_id=dp.part_id, role=dp.role))
        next_slot += 1

    db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@router.post("/tournaments/{tournament_id}/combos")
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
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    tournament = db.get(Tournament, tournament_id)
    if not tournament or tournament.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    selected_parts, err_msg = core.resolve_combo_parts(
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
        return core.redirect_with_error(tournament_id, err_msg)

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


@router.post("/tournaments/{tournament_id}/combos/{combo_id}/edit")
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
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    t = db.get(Tournament, tournament_id)
    if not t or t.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")
    combo = db.execute(
        select(DeckCombo)
        .where(DeckCombo.id == combo_id, DeckCombo.tournament_id == tournament_id)
        .options(selectinload(DeckCombo.parts))
    ).scalar_one_or_none()
    if not combo:
        raise HTTPException(status_code=404, detail="Kombo bulunamadı.")

    selected_parts, err_msg = core.resolve_combo_parts(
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
        return core.redirect_with_error(tournament_id, err_msg)

    combo.line_type = line_type
    combo.display_name = " ".join(p.name for _, p in selected_parts)

    for old_part in list(combo.parts):
        db.delete(old_part)
    db.flush()

    for role, part in selected_parts:
        db.add(DeckComboPart(deck_combo_id=combo.id, part_id=part.id, role=role))

    db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@router.post("/tournaments/{tournament_id}/combos/{combo_id}/move")
def move_combo(
    tournament_id: int,
    combo_id: int,
    direction: str = Form(...),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    if direction not in {"up", "down"}:
        raise HTTPException(status_code=400, detail="Geçersiz yön.")
    t = db.get(Tournament, tournament_id)
    if not t or t.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    combos = (
        db.execute(
            select(DeckCombo)
            .where(DeckCombo.tournament_id == tournament_id)
            .order_by(DeckCombo.slot_order.asc(), DeckCombo.id.asc())
        )
        .scalars()
        .all()
    )
    idx = next((i for i, c in enumerate(combos) if c.id == combo_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail="Kombo bulunamadı.")

    swap_idx = idx - 1 if direction == "up" else idx + 1
    if 0 <= swap_idx < len(combos):
        # Normalize orders first so swapping always changes relative order
        for pos, c in enumerate(combos, start=1):
            c.slot_order = pos
        combos[idx].slot_order, combos[swap_idx].slot_order = (
            combos[swap_idx].slot_order,
            combos[idx].slot_order,
        )
        db.commit()

    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@router.post("/tournaments/{tournament_id}/combos/{combo_id}/delete")
def delete_combo(
    tournament_id: int,
    combo_id: int,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    t = db.get(Tournament, tournament_id)
    if not t or t.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")
    combo = db.get(DeckCombo, combo_id)
    if combo and combo.tournament_id == tournament_id:
        db.delete(combo)
        db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@router.post("/tournaments/{tournament_id}/rounds")
def add_round(
    tournament_id: int,
    label: str = Form(...),
    result: str = Form("win"),
    opponent: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    tournament = db.get(Tournament, tournament_id)
    if not tournament or tournament.user_id != current_user.id:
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


@router.post("/tournaments/{tournament_id}/rounds/{round_id}/toggle", response_class=HTMLResponse)
def toggle_round_result(
    tournament_id: int,
    round_id: int,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    t = db.get(Tournament, tournament_id)
    if not t or t.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")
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


@router.post("/tournaments/{tournament_id}/rounds/{round_id}/edit")
def edit_round(
    tournament_id: int,
    round_id: int,
    label: str = Form(...),
    opponent: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    t = db.get(Tournament, tournament_id)
    if not t or t.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")
    r = db.get(Round, round_id)
    if not r or r.tournament_id != tournament_id:
        raise HTTPException(status_code=404, detail="Tur bulunamadı.")

    cleaned_label = label.strip()
    if not cleaned_label:
        return core.redirect_with_error(tournament_id, "Tur adı boş olamaz.")

    r.label = cleaned_label
    r.opponent = opponent.strip() or None
    db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


@router.post("/tournaments/{tournament_id}/rounds/{round_id}/delete")
def delete_round(
    tournament_id: int,
    round_id: int,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    t = db.get(Tournament, tournament_id)
    if not t or t.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")
    r = db.get(Round, round_id)
    if r and r.tournament_id == tournament_id:
        db.delete(r)
        db.commit()
    return RedirectResponse(url=f"/tournaments/{tournament_id}", status_code=303)


FINISH_POINTS = {"spin": 1, "over": 2, "burst": 2, "xtreme": 3}


def _compute_score_totals(db: Session, tournament_id: int, round_id: int, combo_id: int) -> dict:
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

    mvp_name = None
    mvp_diff = 0
    if combo_rows:
        best = max(combo_rows, key=lambda row: (row.tk - row.gv, row.tk))
        mvp_name = best.display_name
        mvp_diff = best.tk - best.gv

    return {
        "c_taken": c_taken,
        "c_given": c_given,
        "c_diff": c_diff,
        "r_taken": r_taken,
        "r_given": r_given,
        "g_taken": g_taken,
        "g_given": g_given,
        "g_diff": g_diff,
        "mvp_name": mvp_name,
        "mvp_diff": mvp_diff,
    }


@router.post("/tournaments/{tournament_id}/scores", response_class=HTMLResponse)
def update_score(
    tournament_id: int,
    round_id: int = Form(...),
    combo_id: int = Form(...),
    field: str = Form(...),
    value: str = Form("0"),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    if field not in {"taken", "given"}:
        raise HTTPException(status_code=400, detail="Geçersiz alan.")

    t = db.get(Tournament, tournament_id)
    if not t or t.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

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
    numeric_val = min(999, max(0, numeric_val))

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
    finish_sum = sum((getattr(score, f"{ft}_{field}") or 0) * pts for ft, pts in FINISH_POINTS.items())
    if numeric_val != finish_sum:
        for ft in FINISH_POINTS:
            setattr(score, f"{ft}_{field}", 0)
    db.commit()

    tot = _compute_score_totals(db, tournament_id, round_id, combo_id)
    mvp_oob = ""
    if tot["mvp_name"] is not None:
        mvp_oob = (
            f'<span id="kpi-mvp-name" hx-swap-oob="true" class="truncate">{html.escape(tot["mvp_name"])}</span>'
            f'<span id="kpi-mvp-diff" hx-swap-oob="true">{core.format_diff_badge(tot["mvp_diff"])}</span>'
        )

    return HTMLResponse(
        f"""
        <span id="combo-{combo_id}-taken" hx-swap-oob="true">{tot["c_taken"]}</span>
        <span id="combo-{combo_id}-given" hx-swap-oob="true">{tot["c_given"]}</span>
        <span id="combo-{combo_id}-diff" hx-swap-oob="true">{core.format_diff_badge(tot["c_diff"])}</span>
        <span id="round-{round_id}-taken" hx-swap-oob="true">{tot["r_taken"]}</span>
        <span id="round-{round_id}-given" hx-swap-oob="true">{tot["r_given"]}</span>
        <span id="grand-taken" hx-swap-oob="true">{tot["g_taken"]}</span>
        <span id="grand-given" hx-swap-oob="true">{tot["g_given"]}</span>
        <span id="grand-diff" hx-swap-oob="true">{core.format_diff_badge(tot["g_diff"])}</span>
        <span id="kpi-grand-diff" hx-swap-oob="true">{core.format_diff_badge(tot["g_diff"])}</span>
        <span id="kpi-grand-tg" hx-swap-oob="true" class="text-xs font-normal text-th-muted">({tot["g_taken"]} / {tot["g_given"]})</span>
        {mvp_oob}
        """
    )


@router.post("/tournaments/{tournament_id}/scores/finish")
def update_score_finish(
    tournament_id: int,
    round_id: int = Form(...),
    combo_id: int = Form(...),
    side: str = Form(...),
    finish_type: str = Form(...),
    delta: int = Form(1),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    if side not in {"taken", "given"}:
        raise HTTPException(status_code=400, detail="Geçersiz taraf.")
    if finish_type not in {"spin", "over", "burst", "xtreme", "reset"}:
        raise HTTPException(status_code=400, detail="Geçersiz finish tipi.")
    if delta not in {-1, 1}:
        raise HTTPException(status_code=400, detail="Geçersiz delta.")

    t = db.get(Tournament, tournament_id)
    if not t or t.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Turnuva bulunamadı.")

    round_obj = db.get(Round, round_id)
    combo_obj = db.get(DeckCombo, combo_id)
    if (
        not round_obj
        or round_obj.tournament_id != tournament_id
        or not combo_obj
        or combo_obj.tournament_id != tournament_id
    ):
        raise HTTPException(status_code=404, detail="Tur veya kombo bu turnuvaya ait değil.")

    score = db.execute(
        select(RoundScore).where(
            RoundScore.round_id == round_id,
            RoundScore.deck_combo_id == combo_id,
        )
    ).scalar_one_or_none()

    if score is None:
        score = RoundScore(round_id=round_id, deck_combo_id=combo_id, taken=0, given=0)
        db.add(score)
        db.flush()

    if finish_type == "reset":
        for ft in FINISH_POINTS:
            setattr(score, f"{ft}_{side}", 0)
        setattr(score, side, 0)
    else:
        col = f"{finish_type}_{side}"
        cur_cnt = getattr(score, col)
        new_cnt = max(0, cur_cnt + delta)
        applied_delta = new_cnt - cur_cnt
        setattr(score, col, new_cnt)
        cur_pts = getattr(score, side)
        setattr(score, side, max(0, cur_pts + applied_delta * FINISH_POINTS[finish_type]))

    db.commit()

    tot = _compute_score_totals(db, tournament_id, round_id, combo_id)
    finishes = {ft: getattr(score, f"{ft}_{side}") for ft in FINISH_POINTS}

    return JSONResponse(
        {
            "round_id": round_id,
            "combo_id": combo_id,
            "side": side,
            "value": getattr(score, side),
            "finishes": finishes,
            "totals": {
                "c_taken": tot["c_taken"],
                "c_given": tot["c_given"],
                "c_diff_html": core.format_diff_badge(tot["c_diff"]),
                "r_taken": tot["r_taken"],
                "r_given": tot["r_given"],
                "g_taken": tot["g_taken"],
                "g_given": tot["g_given"],
                "g_diff_html": core.format_diff_badge(tot["g_diff"]),
                "mvp_name": tot["mvp_name"],
                "mvp_diff_html": core.format_diff_badge(tot["mvp_diff"]) if tot["mvp_name"] is not None else "",
            },
        }
    )
