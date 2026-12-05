import csv
import io
import json
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

import app.core as core
from app.database import get_db
from app.models import DeckCombo, DeckComboPart, Part, Round, Tournament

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
    opp_acc: dict[str, dict] = {}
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
                        "weight": core.compute_combo_weight(combo)["total"],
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
                    p_entry = part_acc.setdefault(
                        p.id,
                        {
                            "id": p.id,
                            "name": p.name,
                            "category": p.category,
                            "category_label": core.CATEGORY_LABELS.get(p.category, p.category),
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
            "opponent_stats": opponent_stats,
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


@router.get("/export/json")
def export_backup_json(db: Session = Depends(get_db)):
    parts = db.execute(select(Part).order_by(Part.category.asc(), Part.name.asc())).scalars().all()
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

    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "parts": [
            {
                "id": p.id,
                "name": p.name,
                "category": p.category,
                "line": p.line,
                "weight_g": p.weight_g,
                "owned": p.owned,
                "source": p.source,
                "wiki_title": p.wiki_title,
                "image_url": p.image_url,
            }
            for p in parts
        ],
        "tournaments": [
            {
                "id": t.id,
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
    }

    filename = f"bx-ledger-backup-{date.today().isoformat()}.json"
    content = json.dumps(payload, ensure_ascii=False, indent=2)
    return Response(
        content=content,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export/csv")
def export_scores_csv(db: Session = Depends(get_db)):
    tournaments = (
        db.execute(
            select(Tournament)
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
