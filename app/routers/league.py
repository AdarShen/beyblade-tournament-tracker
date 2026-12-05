import re
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

import app.core as core
from app.database import get_db
from app.models import DeckCombo, Player, Round, Tournament

router = APIRouter()

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


@router.get("/league", response_class=HTMLResponse)
def league_page(
    request: Request,
    sort: str = "wins",
    msg: Optional[str] = None,
    db: Session = Depends(get_db),
):
    players = db.execute(select(Player).order_by(Player.name.asc())).scalars().all()
    tournaments = (
        db.execute(
            select(Tournament)
            .options(
                selectinload(Tournament.player),
                selectinload(Tournament.combos).selectinload(DeckCombo.scores),
                selectinload(Tournament.rounds).selectinload(Round.scores),
            )
            .order_by(Tournament.event_date.desc(), Tournament.id.desc())
        )
        .scalars()
        .all()
    )

    stats_by_pid: dict[int, dict] = {
        p.id: {
            "player": p,
            "tournaments": 0,
            "rounds": 0,
            "wins": 0,
            "losses": 0,
            "taken": 0,
            "given": 0,
            "first_places": 0,
            "podiums": 0,
            "combo_diffs": {},
        }
        for p in players
    }

    unassigned_count = 0
    club_combos: dict[str, dict] = {}

    for t in tournaments:
        t_wins = sum(1 for r in t.rounds if r.is_win)
        t_losses = sum(1 for r in t.rounds if not r.is_win)
        t_taken = sum(s.taken for r in t.rounds for s in r.scores)
        t_given = sum(s.given for r in t.rounds for s in r.scores)
        tier = core.get_placement_tier(t.placement)

        for c in t.combos:
            c_tk = sum(s.taken for s in c.scores)
            c_gv = sum(s.given for s in c.scores)
            cc = club_combos.setdefault(
                c.display_name,
                {"name": c.display_name, "taken": 0, "given": 0, "players": set(), "tournaments": 0},
            )
            cc["taken"] += c_tk
            cc["given"] += c_gv
            cc["tournaments"] += 1
            if t.player:
                cc["players"].add(t.player.name)

        if t.player_id is None or t.player_id not in stats_by_pid:
            unassigned_count += 1
            continue

        entry = stats_by_pid[t.player_id]
        entry["tournaments"] += 1
        entry["rounds"] += len(t.rounds)
        entry["wins"] += t_wins
        entry["losses"] += t_losses
        entry["taken"] += t_taken
        entry["given"] += t_given
        if tier == "gold":
            entry["first_places"] += 1
            entry["podiums"] += 1
        elif tier in {"silver", "bronze"}:
            entry["podiums"] += 1

        for c in t.combos:
            c_diff = sum(s.taken - s.given for s in c.scores)
            entry["combo_diffs"][c.display_name] = entry["combo_diffs"].get(c.display_name, 0) + c_diff

    leaderboard = []
    for e in stats_by_pid.values():
        diff = e["taken"] - e["given"]
        win_rate = round((e["wins"] / e["rounds"]) * 100, 1) if e["rounds"] > 0 else 0.0
        diff_per_round = round(diff / e["rounds"], 2) if e["rounds"] > 0 else 0.0
        sig_combo = None
        if e["combo_diffs"]:
            sig_combo = max(e["combo_diffs"].items(), key=lambda kv: kv[1])[0]
        leaderboard.append(
            {
                "player": e["player"],
                "tournaments": e["tournaments"],
                "rounds": e["rounds"],
                "wins": e["wins"],
                "losses": e["losses"],
                "win_rate": win_rate,
                "taken": e["taken"],
                "given": e["given"],
                "diff": diff,
                "diff_per_round": diff_per_round,
                "first_places": e["first_places"],
                "podiums": e["podiums"],
                "signature_combo": sig_combo,
            }
        )

    if sort == "diff":
        leaderboard.sort(key=lambda x: (x["diff"], x["wins"], x["win_rate"]), reverse=True)
    elif sort == "win_rate":
        leaderboard.sort(key=lambda x: (x["win_rate"], x["wins"], x["diff"]), reverse=True)
    elif sort == "titles":
        leaderboard.sort(key=lambda x: (x["first_places"], x["podiums"], x["wins"], x["diff"]), reverse=True)
    else:
        leaderboard.sort(key=lambda x: (x["wins"], x["diff"], x["win_rate"]), reverse=True)

    top_club_combos = sorted(
        [
            {
                "name": v["name"],
                "taken": v["taken"],
                "given": v["given"],
                "diff": v["taken"] - v["given"],
                "tournaments": v["tournaments"],
                "players": sorted(v["players"]),
            }
            for v in club_combos.values()
        ],
        key=lambda x: (x["diff"], x["taken"]),
        reverse=True,
    )[:8]

    return core.templates.TemplateResponse(
        request=request,
        name="league.html",
        context={
            "leaderboard": leaderboard,
            "players": players,
            "unassigned_count": unassigned_count,
            "top_club_combos": top_club_combos,
            "total_tournaments": len(tournaments),
            "selected_sort": sort,
            "msg": msg,
        },
    )


@router.post("/league/players")
def add_player(
    name: str = Form(...),
    tag: str = Form(""),
    color: str = Form("#76E600"),
    db: Session = Depends(get_db),
):
    cleaned = name.strip()
    if not cleaned:
        return RedirectResponse(url=f"/league?{urlencode({'msg': 'Oyuncu adı boş olamaz.'})}", status_code=303)

    existing = db.execute(
        select(Player).where(func.lower(Player.name) == cleaned.lower()).limit(1)
    ).scalar_one_or_none()
    if existing is not None:
        return RedirectResponse(url=f"/league?{urlencode({'msg': f'{cleaned} zaten kayıtlı.'})}", status_code=303)

    clean_tag = tag.strip().upper()[:6] or cleaned[:3].upper()
    clean_color = color.strip() if HEX_COLOR_RE.match(color.strip()) else "#76E600"

    db.add(Player(name=cleaned, tag=clean_tag, color=clean_color))
    db.commit()
    return RedirectResponse(url=f"/league?{urlencode({'msg': f'{cleaned} kulübe eklendi.'})}", status_code=303)


@router.post("/league/players/{player_id}/delete")
def delete_player(player_id: int, db: Session = Depends(get_db)):
    player = db.get(Player, player_id)
    if not player:
        raise HTTPException(status_code=404, detail="Oyuncu bulunamadı.")

    # Oyuncunun turnuvalarini silme, sadece baglantisini bosalt
    linked = db.execute(select(Tournament).where(Tournament.player_id == player_id)).scalars().all()
    for t in linked:
        t.player_id = None

    pname = player.name
    db.delete(player)
    db.commit()
    return RedirectResponse(url=f"/league?{urlencode({'msg': f'{pname} silindi (turnuva kayıtları korundu).'})}", status_code=303)


@router.post("/league/assign-unassigned")
def assign_unassigned_tournaments(
    player_id: int = Form(...),
    db: Session = Depends(get_db),
):
    player = db.get(Player, player_id)
    if not player:
        raise HTTPException(status_code=404, detail="Oyuncu bulunamadı.")

    unassigned = db.execute(select(Tournament).where(Tournament.player_id.is_(None))).scalars().all()
    for t in unassigned:
        t.player_id = player.id
    db.commit()
    msg = f"{len(unassigned)} atanmamış turnuva {player.name} profiline bağlandı."
    return RedirectResponse(url=f"/league?{urlencode({'msg': msg})}", status_code=303)
