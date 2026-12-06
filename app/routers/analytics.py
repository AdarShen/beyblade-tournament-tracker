import csv
import io
import json
from datetime import date, datetime, timezone
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

import app.core as core
from app.database import get_db
from app.models import (
    ClubEvent,
    ClubEventParticipant,
    ClubMatch,
    DeckCombo,
    DeckComboPart,
    Part,
    Player,
    Round,
    RoundScore,
    SparringSession,
    Tournament,
    User,
)

router = APIRouter()

FINISH_WEIGHTS = {"spin": 1, "over": 2, "burst": 2, "xtreme": 3}


def _empty_finish_bucket() -> dict:
    return {
        "taken": {"spin": 0, "over": 0, "burst": 0, "xtreme": 0},
        "given": {"spin": 0, "over": 0, "burst": 0, "xtreme": 0},
    }


def _add_score_finishes(bucket: dict, s) -> None:
    bucket["taken"]["spin"] += s.spin_taken
    bucket["taken"]["over"] += s.over_taken
    bucket["taken"]["burst"] += s.burst_taken
    bucket["taken"]["xtreme"] += s.xtreme_taken
    bucket["given"]["spin"] += s.spin_given
    bucket["given"]["over"] += s.over_given
    bucket["given"]["burst"] += s.burst_given
    bucket["given"]["xtreme"] += s.xtreme_given


def _summarize_finishes(bucket: dict) -> dict:
    out = {}
    for side in ("taken", "given"):
        counts = bucket[side]
        pts = {k: counts[k] * FINISH_WEIGHTS[k] for k in FINISH_WEIGHTS}
        pts_total = sum(pts.values())
        cnt_total = sum(counts.values())
        pct = {
            k: round((pts[k] / pts_total) * 100, 1) if pts_total > 0 else 0.0
            for k in FINISH_WEIGHTS
        }
        dominant = max(FINISH_WEIGHTS, key=lambda k: (pts[k], counts[k])) if pts_total > 0 else None
        out[side] = {
            **counts,
            "pts": pts,
            "pts_total": pts_total,
            "count_total": cnt_total,
            "pct": pct,
            "dominant": dominant,
        }
    out["has_data"] = (out["taken"]["count_total"] + out["given"]["count_total"]) > 0
    return out


@router.get("/analytics", response_class=HTMLResponse)
def analytics_page(
    request: Request,
    category: str = "blade",
    tournament_id: str = "",
    player_id: str = "",
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    players = db.execute(select(Player).order_by(Player.name.asc())).scalars().all()
    selected_pid: Optional[int] = int(player_id) if player_id.isdigit() else None
    up_map = core.get_user_parts_map(db, current_user.id)

    all_t_stmt = (
        select(Tournament)
        .where(Tournament.user_id == current_user.id)
        .order_by(Tournament.event_date.desc(), Tournament.id.desc())
    )
    if selected_pid is not None:
        all_t_stmt = all_t_stmt.where(Tournament.player_id == selected_pid)
    all_tournaments = db.execute(all_t_stmt).scalars().all()

    selected_tid: Optional[int] = int(tournament_id) if tournament_id.isdigit() else None

    stmt = (
        select(Tournament)
        .where(Tournament.user_id == current_user.id)
        .options(
            selectinload(Tournament.combos)
            .selectinload(DeckCombo.parts)
            .selectinload(DeckComboPart.part),
            selectinload(Tournament.rounds).selectinload(Round.scores),
        )
    )
    if selected_tid is not None:
        stmt = stmt.where(Tournament.id == selected_tid)
    elif selected_pid is not None:
        stmt = stmt.where(Tournament.player_id == selected_pid)

    tournaments = db.execute(stmt).scalars().all()

    total_rounds = 0
    total_wins = 0
    total_taken = 0
    total_given = 0

    part_acc: dict[int, dict] = {}
    combo_acc: dict[str, dict] = {}
    opp_acc: dict[str, dict] = {}
    blade_bit_acc: dict[tuple[str, str], dict] = {}
    ratchet_bit_acc: dict[tuple[str, str], dict] = {}
    overall_finishes_raw = _empty_finish_bucket()

    for t in tournaments:
        combo_by_id = {c.id: c for c in t.combos}

        for r in t.rounds:
            total_rounds += 1
            if r.is_win:
                total_wins += 1

            r_taken = sum(s.taken for s in r.scores)
            r_given = sum(s.given for s in r.scores)

            opp_clean = (r.opponent or "").strip()
            if opp_clean:
                opp_key = opp_clean.lower()
                o_entry = opp_acc.setdefault(
                    opp_key,
                    {
                        "name": opp_clean,
                        "matches": 0,
                        "wins": 0,
                        "losses": 0,
                        "taken": 0,
                        "given": 0,
                        "tournaments": set(),
                        "last_date": t.event_date,
                    },
                )
                if t.event_date >= o_entry["last_date"]:
                    o_entry["name"] = opp_clean
                    o_entry["last_date"] = t.event_date
                o_entry["matches"] += 1
                if r.is_win:
                    o_entry["wins"] += 1
                else:
                    o_entry["losses"] += 1
                o_entry["taken"] += r_taken
                o_entry["given"] += r_given
                o_entry["tournaments"].add(t.id)

            for s in r.scores:
                total_taken += s.taken
                total_given += s.given
                _add_score_finishes(overall_finishes_raw, s)

                combo = combo_by_id.get(s.deck_combo_id)
                if not combo:
                    continue

                active = (s.taken > 0) or (s.given > 0)
                pos_round = 1 if s.taken > s.given else 0
                neg_round = 1 if s.given > s.taken else 0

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
                        "weight": core.compute_combo_weight(combo, up_map)["total"],
                        "finishes_raw": _empty_finish_bucket(),
                    },
                )
                c_entry["tournaments"].add(t.id)
                c_entry["taken"] += s.taken
                c_entry["given"] += s.given
                _add_score_finishes(c_entry["finishes_raw"], s)
                if active:
                    c_entry["active_rounds"] += 1
                    c_entry["pos_rounds"] += pos_round
                    c_entry["neg_rounds"] += neg_round

                for dp in combo.parts:
                    p = dp.part
                    if not p:
                        continue
                    up = up_map.get(p.id)
                    p_entry = part_acc.setdefault(
                        p.id,
                        {
                            "id": p.id,
                            "name": p.name,
                            "category": p.category,
                            "category_label": core.CATEGORY_LABELS.get(p.category, p.category),
                            "weight_g": up.weight_g if up is not None else None,
                            "image_url": p.image_url,
                            "owned": bool(up.owned) if up is not None else False,
                            "tournaments": set(),
                            "combos": set(),
                            "active_rounds": 0,
                            "pos_rounds": 0,
                            "neg_rounds": 0,
                            "taken": 0,
                            "given": 0,
                            "finishes_raw": _empty_finish_bucket(),
                        },
                    )
                    p_entry["tournaments"].add(t.id)
                    p_entry["combos"].add(combo.display_name)
                    p_entry["taken"] += s.taken
                    p_entry["given"] += s.given
                    _add_score_finishes(p_entry["finishes_raw"], s)
                    if active:
                        p_entry["active_rounds"] += 1
                        p_entry["pos_rounds"] += pos_round
                        p_entry["neg_rounds"] += neg_round

                # Parca Sinerji (Blade + Bit ve Ratchet + Bit)
                role_parts = {dp.role: dp.part for dp in combo.parts if dp.part}
                b_part = role_parts.get("blade") or role_parts.get("main_blade")
                r_part = role_parts.get("ratchet")
                bit_part = role_parts.get("bit")
                if b_part and bit_part:
                    s_key = (b_part.name, bit_part.name)
                    sy = blade_bit_acc.setdefault(
                        s_key,
                        {"left": b_part.name, "right": bit_part.name, "taken": 0, "given": 0, "active_rounds": 0},
                    )
                    sy["taken"] += s.taken
                    sy["given"] += s.given
                    if active:
                        sy["active_rounds"] += 1
                if r_part and bit_part:
                    s_key = (r_part.name, bit_part.name)
                    sy = ratchet_bit_acc.setdefault(
                        s_key,
                        {"left": r_part.name, "right": bit_part.name, "taken": 0, "given": 0, "active_rounds": 0},
                    )
                    sy["taken"] += s.taken
                    sy["given"] += s.given
                    if active:
                        sy["active_rounds"] += 1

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
            "finishes": _summarize_finishes(e["finishes_raw"]),
        }

    opponent_stats = sorted(
        [
            {
                "name": o["name"],
                "matches": o["matches"],
                "tournaments_count": len(o["tournaments"]),
                "wins": o["wins"],
                "losses": o["losses"],
                "win_rate": round((o["wins"] / o["matches"]) * 100, 1) if o["matches"] > 0 else 0.0,
                "taken": o["taken"],
                "given": o["given"],
                "diff": o["taken"] - o["given"],
                "last_date": o["last_date"].strftime("%d.%m.%Y"),
            }
            for o in opp_acc.values()
        ],
        key=lambda x: (x["matches"], x["diff"], x["win_rate"]),
        reverse=True,
    )
    overall_finishes = _summarize_finishes(overall_finishes_raw)

    def _finalize_synergies(acc_map: dict[tuple[str, str], dict]) -> list[dict]:
        rows = []
        for e in acc_map.values():
            diff = e["taken"] - e["given"]
            pts_tot = e["taken"] + e["given"]
            rows.append(
                {
                    "left": e["left"],
                    "right": e["right"],
                    "pair": f"{e['left']} + {e['right']}",
                    "taken": e["taken"],
                    "given": e["given"],
                    "diff": diff,
                    "active_rounds": e["active_rounds"],
                    "diff_per_round": round(diff / e["active_rounds"], 2) if e["active_rounds"] > 0 else 0.0,
                    "point_share": round((e["taken"] / pts_tot) * 100, 1) if pts_tot > 0 else 0.0,
                }
            )
        rows.sort(key=lambda x: (x["diff"], x["point_share"], x["taken"]), reverse=True)
        return rows[:8]

    blade_bit_synergies = _finalize_synergies(blade_bit_acc)
    ratchet_bit_synergies = _finalize_synergies(ratchet_bit_acc)

    all_part_stats = [finalize_entry(v) for v in part_acc.values()]
    combo_stats = sorted(
        [finalize_entry(v) for v in combo_acc.values()],
        key=lambda x: (x["diff"], x["point_share"], x["taken"]),
        reverse=True,
    )

    if category == "all":
        filtered_parts = all_part_stats
    elif category == "cx":
        filtered_parts = [p for p in all_part_stats if p["category"] in core.CX_CATEGORIES]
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

    return core.templates.TemplateResponse(
        request=request,
        name="analytics.html",
        context={
            "overall": overall,
            "overall_finishes": overall_finishes,
            "part_stats": filtered_parts,
            "combo_stats": combo_stats,
            "blade_bit_synergies": blade_bit_synergies,
            "ratchet_bit_synergies": ratchet_bit_synergies,
            "opponent_stats": opponent_stats,
            "selected_category": category,
            "selected_tournament_id": selected_tid,
            "selected_player_id": selected_pid,
            "players": players,
            "all_tournaments": all_tournaments,
            "chart_labels": chart_labels,
            "chart_diffs": chart_diffs,
            "chart_win_rates": chart_point_shares,
            "chart_point_shares": chart_point_shares,
            "chart_superior_rates": chart_superior_rates,
            "tournament_trend": tournament_trend,
        },
    )


@router.get("/export/json")
def export_backup_json(
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    parts = core.get_effective_parts(db, current_user.id)
    parts.sort(key=lambda p: (p.category, p.name.lower()))
    players = db.execute(select(Player).order_by(Player.name.asc())).scalars().all()
    sparring_sessions = (
        db.execute(
            select(SparringSession)
            .where(SparringSession.user_id == current_user.id)
            .order_by(SparringSession.created_at.desc(), SparringSession.id.desc())
        )
        .scalars()
        .all()
    )
    club_events = (
        db.execute(
            select(ClubEvent)
            .options(
                selectinload(ClubEvent.participants),
                selectinload(ClubEvent.matches),
            )
            .order_by(ClubEvent.event_date.desc(), ClubEvent.id.desc())
        )
        .scalars()
        .all()
    )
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

    payload = {
        "schema_version": 3,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "players": [
            {
                "id": pl.id,
                "name": pl.name,
                "tag": pl.tag,
                "color": pl.color,
            }
            for pl in players
        ],
        "parts": [
            {
                "id": p.id,
                "name": p.name,
                "category": p.category,
                "line": p.line,
                "weight_g": p.weight_g,
                "owned": p.owned,
                "wishlist": p.wishlist,
                "source": p.source,
                "wiki_title": p.wiki_title,
                "image_url": p.image_url,
            }
            for p in parts
        ],
        "tournaments": [
            {
                "id": t.id,
                "player_name": t.player.name if t.player else None,
                "name": t.name,
                "event_date": t.event_date.isoformat(),
                "format_type": t.format_type,
                "placement": t.placement,
                "notes": t.notes,
                "combos": [
                    {
                        "id": c.id,
                        "slot_order": c.slot_order,
                        "line_type": c.line_type,
                        "display_name": c.display_name,
                        "parts": [
                            {"role": dp.role, "part_name": dp.part.name if dp.part else None}
                            for dp in c.parts
                        ],
                    }
                    for c in t.combos
                ],
                "rounds": [
                    {
                        "id": r.id,
                        "round_order": r.round_order,
                        "label": r.label,
                        "is_win": r.is_win,
                        "opponent": r.opponent,
                        "scores": [
                            {
                                "deck_combo_id": s.deck_combo_id,
                                "taken": s.taken,
                                "given": s.given,
                                "spin_taken": s.spin_taken,
                                "over_taken": s.over_taken,
                                "burst_taken": s.burst_taken,
                                "xtreme_taken": s.xtreme_taken,
                                "spin_given": s.spin_given,
                                "over_given": s.over_given,
                                "burst_given": s.burst_given,
                                "xtreme_given": s.xtreme_given,
                            }
                            for s in r.scores
                        ],
                    }
                    for r in t.rounds
                ],
            }
            for t in tournaments
        ],
        "sparring_sessions": [
            {
                "combo_a": sp.combo_a,
                "combo_b": sp.combo_b,
                "notes": sp.notes,
                "a_spin": sp.a_spin,
                "a_over": sp.a_over,
                "a_burst": sp.a_burst,
                "a_xtreme": sp.a_xtreme,
                "b_spin": sp.b_spin,
                "b_over": sp.b_over,
                "b_burst": sp.b_burst,
                "b_xtreme": sp.b_xtreme,
            }
            for sp in sparring_sessions
        ],
        "club_events": [
            {
                "name": ev.name,
                "event_date": ev.event_date.isoformat(),
                "format_type": ev.format_type,
                "points_to_win": ev.points_to_win,
                "status": ev.status,
                "participants": [
                    {
                        "id": pt.id,
                        "player_name": pt.player_name,
                        "player_color": pt.player_color,
                        "seed": pt.seed,
                    }
                    for pt in ev.participants
                ],
                "matches": [
                    {
                        "round_num": m.round_num,
                        "table_num": m.table_num,
                        "participant_a_id": m.participant_a_id,
                        "participant_b_id": m.participant_b_id,
                        "score_a": m.score_a,
                        "score_b": m.score_b,
                        "winner_id": m.winner_id,
                        "is_bye": m.is_bye,
                        "completed": m.completed,
                    }
                    for m in ev.matches
                ],
            }
            for ev in club_events
        ],
    }

    filename = f"bx-ledger-backup-{date.today().isoformat()}.json"
    content = json.dumps(payload, ensure_ascii=False, indent=2)
    return Response(
        content=content,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export/csv")
def export_scores_csv(
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    tournaments = (
        db.execute(
            select(Tournament)
            .where(Tournament.user_id == current_user.id)
            .options(
                selectinload(Tournament.combos),
                selectinload(Tournament.rounds).selectinload(Round.scores),
            )
            .order_by(Tournament.event_date.desc(), Tournament.id.desc())
        )
        .scalars()
        .all()
    )

    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM for Excel Turkish character compatibility
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Turnuva",
            "Tarih",
            "Format",
            "Derece",
            "Tur",
            "Sonuc",
            "Rakip",
            "Kombo",
            "Taken",
            "Given",
            "Diff",
        ]
    )

    for t in tournaments:
        combo_map = {c.id: c.display_name for c in t.combos}
        for r in t.rounds:
            if not r.scores:
                writer.writerow(
                    [
                        t.name,
                        t.event_date.isoformat(),
                        t.format_type,
                        t.placement or "",
                        r.label,
                        "G" if r.is_win else "M",
                        r.opponent or "",
                        "",
                        0,
                        0,
                        0,
                    ]
                )
            for s in r.scores:
                writer.writerow(
                    [
                        t.name,
                        t.event_date.isoformat(),
                        t.format_type,
                        t.placement or "",
                        r.label,
                        "G" if r.is_win else "M",
                        r.opponent or "",
                        combo_map.get(s.deck_combo_id, ""),
                        s.taken,
                        s.given,
                        s.taken - s.given,
                    ]
                )

    filename = f"bx-ledger-scores-{date.today().isoformat()}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/import/json")
async def import_backup_json(
    backup_file: UploadFile = File(...),
    include_tournaments: Optional[str] = Form(None),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    raw_bytes = await backup_file.read()
    if len(raw_bytes) > 10 * 1024 * 1024:
        msg = "Yedek dosyası çok büyük (maks. 10 MB)."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Kök nesne sözlük değil.")
    except Exception:
        msg = "Geçersiz JSON yedek dosyası."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    existing_parts = {
        (p.name.lower(), p.category): p
        for p in db.execute(select(Part)).scalars().all()
    }
    parts_by_lower_name: dict[str, Part] = {
        p.name.lower(): p for p in existing_parts.values()
    }

    parts_updated = 0
    parts_created = 0

    for item in payload.get("parts") or []:
        if not isinstance(item, dict):
            continue
        name = (item.get("name") or "").strip()
        cat = (item.get("category") or "").strip()
        if not name or cat not in core.CATEGORY_LABELS:
            continue

        img_raw = (item.get("image_url") or "").strip() or None
        if img_raw and not core.is_safe_http_url(img_raw):
            img_raw = None

        weight_val = item.get("weight_g")
        if weight_val is not None:
            try:
                weight_val = max(0.0, round(float(weight_val), 2))
            except (TypeError, ValueError):
                weight_val = None

        key = (name.lower(), cat)
        existing = existing_parts.get(key)
        if existing is not None:
            changed = False
            up = core.upsert_user_part(db, current_user.id, existing.id)
            if "owned" in item and bool(item["owned"]) != up.owned:
                up.owned = bool(item["owned"])
                changed = True
            if "wishlist" in item and bool(item["wishlist"]) != up.wishlist:
                up.wishlist = bool(item["wishlist"])
                changed = True
            if weight_val is not None and up.weight_g != weight_val:
                up.weight_g = weight_val
                changed = True
            if img_raw and not existing.image_url:
                existing.image_url = img_raw
                changed = True
            if changed:
                parts_updated += 1
        else:
            new_part = Part(
                name=name,
                category=cat,
                line=item.get("line") if item.get("line") in {"BX", "UX", "CX", "UNKNOWN"} else "UNKNOWN",
                weight_g=None,
                owned=False,
                wishlist=False,
                source=(item.get("source") or "import")[:32],
                wiki_title=(item.get("wiki_title") or None),
                image_url=img_raw,
            )
            db.add(new_part)
            db.flush()
            core.upsert_user_part(
                db,
                current_user.id,
                new_part.id,
                owned=bool(item.get("owned", False)),
                wishlist=bool(item.get("wishlist", False)),
                weight_g=weight_val,
                set_weight=True,
            )
            existing_parts[key] = new_part
            parts_by_lower_name.setdefault(name.lower(), new_part)
            parts_created += 1

    existing_players: dict[str, Player] = {
        pl.name.lower(): pl for pl in db.execute(select(Player)).scalars().all()
    }
    players_created = 0
    for pl_item in payload.get("players") or []:
        if not isinstance(pl_item, dict):
            continue
        pl_name = (pl_item.get("name") or "").strip()[:80]
        if not pl_name or pl_name.lower() in existing_players:
            continue
        pl_tag = (pl_item.get("tag") or "").strip().upper()[:6] or pl_name[:3].upper()
        pl_color = (pl_item.get("color") or "#76E600").strip()
        if not (len(pl_color) == 7 and pl_color.startswith("#")):
            pl_color = "#76E600"
        new_pl = Player(name=pl_name, tag=pl_tag, color=pl_color)
        db.add(new_pl)
        db.flush()
        existing_players[pl_name.lower()] = new_pl
        players_created += 1

    tournaments_created = 0
    sparring_created = 0
    club_events_created = 0
    if include_tournaments == "1":
        existing_tourneys = {
            (t.name.lower(), t.event_date.isoformat())
            for t in db.execute(select(Tournament).where(Tournament.user_id == current_user.id)).scalars().all()
        }
        role_default_cat = {
            "blade": "blade",
            "lock_chip": "lock_chip",
            "main_blade": "main_blade",
            "over_blade": "over_blade",
            "assist_blade": "assist_blade",
            "ratchet": "ratchet",
            "bit": "bit",
        }

        for t_item in payload.get("tournaments") or []:
            if not isinstance(t_item, dict):
                continue
            t_name = (t_item.get("name") or "").strip()
            t_date_str = (t_item.get("event_date") or "").strip()
            if not t_name:
                continue
            try:
                t_date = date.fromisoformat(t_date_str) if t_date_str else date.today()
            except ValueError:
                t_date = date.today()

            t_key = (t_name.lower(), t_date.isoformat())
            if t_key in existing_tourneys:
                continue

            linked_player_id: Optional[int] = None
            pl_ref = (t_item.get("player_name") or "").strip()
            if pl_ref:
                pl_obj = existing_players.get(pl_ref.lower())
                if pl_obj is None:
                    pl_obj = Player(name=pl_ref[:80], tag=pl_ref[:3].upper(), color="#76E600")
                    db.add(pl_obj)
                    db.flush()
                    existing_players[pl_ref.lower()] = pl_obj
                    players_created += 1
                linked_player_id = pl_obj.id

            new_t = Tournament(
                user_id=current_user.id,
                player_id=linked_player_id,
                name=t_name,
                event_date=t_date,
                format_type=(t_item.get("format_type") or "3on3")[:32],
                placement=(t_item.get("placement") or None),
                notes=(t_item.get("notes") or None),
            )
            db.add(new_t)
            db.flush()
            existing_tourneys.add(t_key)
            tournaments_created += 1

            combo_id_map: dict[int, int] = {}
            for idx, c_item in enumerate(t_item.get("combos") or [], start=1):
                if not isinstance(c_item, dict):
                    continue
                new_c = DeckCombo(
                    tournament_id=new_t.id,
                    slot_order=int(c_item.get("slot_order") or idx),
                    line_type=c_item.get("line_type") if c_item.get("line_type") in {"BX_UX", "CX"} else "BX_UX",
                    display_name=(c_item.get("display_name") or f"Kombo {idx}")[:200],
                )
                db.add(new_c)
                db.flush()
                if c_item.get("id") is not None:
                    combo_id_map[int(c_item["id"])] = new_c.id

                seen_roles: set[str] = set()
                for dp_item in c_item.get("parts") or []:
                    if not isinstance(dp_item, dict):
                        continue
                    role = (dp_item.get("role") or "").strip()
                    p_name = (dp_item.get("part_name") or "").strip()
                    if not role or not p_name or role in seen_roles:
                        continue
                    seen_roles.add(role)
                    cat = role_default_cat.get(role, "blade")
                    p_obj = existing_parts.get((p_name.lower(), cat)) or parts_by_lower_name.get(p_name.lower())
                    if p_obj is None:
                        p_obj = Part(name=p_name, category=cat, owned=False, source="import")
                        db.add(p_obj)
                        db.flush()
                        existing_parts[(p_name.lower(), cat)] = p_obj
                        parts_by_lower_name[p_name.lower()] = p_obj
                    db.add(DeckComboPart(deck_combo_id=new_c.id, part_id=p_obj.id, role=role))

            for r_idx, r_item in enumerate(t_item.get("rounds") or [], start=1):
                if not isinstance(r_item, dict):
                    continue
                new_r = Round(
                    tournament_id=new_t.id,
                    round_order=int(r_item.get("round_order") or r_idx),
                    label=(r_item.get("label") or f"Tur {r_idx}")[:64],
                    is_win=bool(r_item.get("is_win", True)),
                    opponent=(r_item.get("opponent") or None),
                )
                db.add(new_r)
                db.flush()
                for s_item in r_item.get("scores") or []:
                    if not isinstance(s_item, dict):
                        continue
                    old_cid = s_item.get("deck_combo_id")
                    mapped_cid = combo_id_map.get(int(old_cid)) if old_cid is not None else None
                    if not mapped_cid:
                        continue
                    db.add(
                        RoundScore(
                            round_id=new_r.id,
                            deck_combo_id=mapped_cid,
                            taken=max(0, int(s_item.get("taken") or 0)),
                            given=max(0, int(s_item.get("given") or 0)),
                            spin_taken=max(0, int(s_item.get("spin_taken") or 0)),
                            over_taken=max(0, int(s_item.get("over_taken") or 0)),
                            burst_taken=max(0, int(s_item.get("burst_taken") or 0)),
                            xtreme_taken=max(0, int(s_item.get("xtreme_taken") or 0)),
                            spin_given=max(0, int(s_item.get("spin_given") or 0)),
                            over_given=max(0, int(s_item.get("over_given") or 0)),
                            burst_given=max(0, int(s_item.get("burst_given") or 0)),
                            xtreme_given=max(0, int(s_item.get("xtreme_given") or 0)),
                        )
                    )

        existing_sparring = {
            (
                sp.combo_a.lower(),
                sp.combo_b.lower(),
                sp.a_spin,
                sp.a_over,
                sp.a_burst,
                sp.a_xtreme,
                sp.b_spin,
                sp.b_over,
                sp.b_burst,
                sp.b_xtreme,
            )
            for sp in db.execute(select(SparringSession).where(SparringSession.user_id == current_user.id)).scalars().all()
        }
        for sp_item in payload.get("sparring_sessions") or []:
            if not isinstance(sp_item, dict):
                continue
            ca = (sp_item.get("combo_a") or "").strip()[:200]
            cb = (sp_item.get("combo_b") or "").strip()[:200]
            if not ca or not cb:
                continue
            vals = (
                max(0, int(sp_item.get("a_spin") or 0)),
                max(0, int(sp_item.get("a_over") or 0)),
                max(0, int(sp_item.get("a_burst") or 0)),
                max(0, int(sp_item.get("a_xtreme") or 0)),
                max(0, int(sp_item.get("b_spin") or 0)),
                max(0, int(sp_item.get("b_over") or 0)),
                max(0, int(sp_item.get("b_burst") or 0)),
                max(0, int(sp_item.get("b_xtreme") or 0)),
            )
            sp_key = (ca.lower(), cb.lower(), *vals)
            if sp_key in existing_sparring:
                continue
            db.add(
                SparringSession(
                    user_id=current_user.id,
                    combo_a=ca,
                    combo_b=cb,
                    notes=(sp_item.get("notes") or None),
                    a_spin=vals[0],
                    a_over=vals[1],
                    a_burst=vals[2],
                    a_xtreme=vals[3],
                    b_spin=vals[4],
                    b_over=vals[5],
                    b_burst=vals[6],
                    b_xtreme=vals[7],
                )
            )
            existing_sparring.add(sp_key)
            sparring_created += 1

        existing_events = {
            (ev.name.lower(), ev.event_date.isoformat())
            for ev in db.execute(select(ClubEvent)).scalars().all()
        }
        for ev_item in payload.get("club_events") or []:
            if not isinstance(ev_item, dict):
                continue
            ev_name = (ev_item.get("name") or "").strip()[:150]
            if not ev_name:
                continue
            ev_date_str = (ev_item.get("event_date") or "").strip()
            try:
                ev_date = date.fromisoformat(ev_date_str) if ev_date_str else date.today()
            except ValueError:
                ev_date = date.today()
            ev_key = (ev_name.lower(), ev_date.isoformat())
            if ev_key in existing_events:
                continue

            new_ev = ClubEvent(
                name=ev_name,
                event_date=ev_date,
                format_type=ev_item.get("format_type") if ev_item.get("format_type") in {"swiss", "round_robin"} else "swiss",
                points_to_win=max(1, min(20, int(ev_item.get("points_to_win") or 4))),
                status=ev_item.get("status") if ev_item.get("status") in {"active", "completed"} else "active",
            )
            db.add(new_ev)
            db.flush()
            existing_events.add(ev_key)
            club_events_created += 1

            pt_id_map: dict[int, int] = {}
            for s_idx, pt_item in enumerate(ev_item.get("participants") or [], start=1):
                if not isinstance(pt_item, dict):
                    continue
                pt_name = (pt_item.get("player_name") or "").strip()[:80]
                if not pt_name:
                    continue
                pl_match = existing_players.get(pt_name.lower())
                pt_col = (pt_item.get("player_color") or "#76E600").strip()
                if not (len(pt_col) == 7 and pt_col.startswith("#")):
                    pt_col = "#76E600"
                new_pt = ClubEventParticipant(
                    event_id=new_ev.id,
                    player_id=pl_match.id if pl_match else None,
                    player_name=pt_name,
                    player_color=pt_col,
                    seed=int(pt_item.get("seed") or s_idx),
                )
                db.add(new_pt)
                db.flush()
                if pt_item.get("id") is not None:
                    pt_id_map[int(pt_item["id"])] = new_pt.id

            for m_item in ev_item.get("matches") or []:
                if not isinstance(m_item, dict):
                    continue
                old_a = m_item.get("participant_a_id")
                old_b = m_item.get("participant_b_id")
                old_w = m_item.get("winner_id")
                new_a = pt_id_map.get(int(old_a)) if old_a is not None else None
                new_b = pt_id_map.get(int(old_b)) if old_b is not None else None
                new_w = pt_id_map.get(int(old_w)) if old_w is not None else None
                if new_a is None:
                    continue
                db.add(
                    ClubMatch(
                        event_id=new_ev.id,
                        round_num=max(1, int(m_item.get("round_num") or 1)),
                        table_num=max(1, int(m_item.get("table_num") or 1)),
                        participant_a_id=new_a,
                        participant_b_id=new_b,
                        score_a=max(0, int(m_item.get("score_a") or 0)),
                        score_b=max(0, int(m_item.get("score_b") or 0)),
                        winner_id=new_w,
                        is_bye=bool(m_item.get("is_bye", False)),
                        completed=bool(m_item.get("completed", False)),
                    )
                )

    db.commit()
    extra_parts = []
    if players_created:
        extra_parts.append(f"{players_created} oyuncu")
    if sparring_created:
        extra_parts.append(f"{sparring_created} test maçı")
    if club_events_created:
        extra_parts.append(f"{club_events_created} kulüp turnuvası")
    extra_str = (", " + ", ".join(extra_parts)) if extra_parts else ""
    msg = (
        f"Yedek geri yüklendi: {parts_updated} parça güncellendi, "
        f"{parts_created} yeni parça, {tournaments_created} yeni turnuva{extra_str} eklendi."
    )
    return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)
