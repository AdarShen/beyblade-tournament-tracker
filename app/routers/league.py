import math
import re
from datetime import date
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

import app.core as core
from app.database import get_db
from app.models import (
    ClubEvent,
    ClubEventParticipant,
    ClubMatch,
    DeckCombo,
    Player,
    Round,
    Tournament,
    User,
)

router = APIRouter()

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _compute_event_standings(event: ClubEvent) -> list[dict]:
    """Swiss & Round-Robin puan tablosu: 3G / 1B / 0M + Buchholz (SOS) + Averaj."""
    stats: dict[int, dict] = {}
    for pt in event.participants:
        stats[pt.id] = {
            "participant": pt,
            "played": 0,
            "wins": 0,
            "draws": 0,
            "losses": 0,
            "match_points": 0,
            "score_for": 0,
            "score_against": 0,
            "diff": 0,
            "buchholz": 0,
            "had_bye": False,
            "opponents": [],
        }

    for m in event.matches:
        if not m.completed:
            continue
        sa = stats.get(m.participant_a_id)
        if not sa:
            continue
        if m.is_bye or m.participant_b_id is None:
            sa["played"] += 1
            sa["wins"] += 1
            sa["match_points"] += 3
            sa["score_for"] += m.score_a
            sa["had_bye"] = True
            continue

        sb = stats.get(m.participant_b_id)
        if not sb:
            continue

        sa["played"] += 1
        sb["played"] += 1
        sa["score_for"] += m.score_a
        sa["score_against"] += m.score_b
        sb["score_for"] += m.score_b
        sb["score_against"] += m.score_a
        sa["opponents"].append(sb["participant"].id)
        sb["opponents"].append(sa["participant"].id)

        if m.winner_id == sa["participant"].id:
            sa["wins"] += 1
            sa["match_points"] += 3
            sb["losses"] += 1
        elif m.winner_id == sb["participant"].id:
            sb["wins"] += 1
            sb["match_points"] += 3
            sa["losses"] += 1
        else:
            sa["draws"] += 1
            sb["draws"] += 1
            sa["match_points"] += 1
            sb["match_points"] += 1

    for row in stats.values():
        row["diff"] = row["score_for"] - row["score_against"]
        row["buchholz"] = sum(stats[oid]["match_points"] for oid in row["opponents"] if oid in stats)

    ordered = sorted(
        stats.values(),
        key=lambda r: (
            r["match_points"],
            r["buchholz"],
            r["diff"],
            r["score_for"],
            -r["participant"].seed,
        ),
        reverse=True,
    )
    return ordered


def _generate_round_robin_schedule(participants: list[ClubEventParticipant]) -> list[list[tuple[Optional[int], Optional[int]]]]:
    """Berger / daire rotasyonu ile tum Round-Robin turlarini uretir."""
    ids: list[Optional[int]] = [p.id for p in participants]
    if len(ids) % 2 == 1:
        ids.append(None)

    n = len(ids)
    rounds: list[list[tuple[Optional[int], Optional[int]]]] = []
    arr = list(ids)
    for _ in range(n - 1):
        pairings: list[tuple[Optional[int], Optional[int]]] = []
        for i in range(n // 2):
            a, b = arr[i], arr[n - 1 - i]
            if a is None and b is not None:
                pairings.append((b, None))
            elif b is None and a is not None:
                pairings.append((a, None))
            elif a is not None and b is not None:
                pairings.append((a, b))
        rounds.append(pairings)
        arr = [arr[0]] + [arr[-1]] + arr[1:-1]
    return rounds


def _pair_swiss_ids(ordered_ids: list[int], played_pairs: set[frozenset[int]]) -> list[tuple[int, int]]:
    """Tekrar eslesmeden (rematch-free) en yakin puanli Swiss eslestirmesini bulur."""
    n = len(ordered_ids)
    if n < 2:
        return []

    # Kucuk/orta kuluplerde (<= 20 kisi) geri izlemeli (backtracking) kesin cozum
    if n <= 20:
        memo_dead: set[tuple[int, ...]] = set()

        def backtrack(rem: tuple[int, ...]) -> Optional[list[tuple[int, int]]]:
            if not rem:
                return []
            if rem in memo_dead:
                return None
            first = rem[0]
            rest = rem[1:]
            for idx, cand in enumerate(rest):
                if frozenset((first, cand)) in played_pairs:
                    continue
                next_rem = rest[:idx] + rest[idx + 1 :]
                sub = backtrack(next_rem)
                if sub is not None:
                    return [(first, cand)] + sub
            memo_dead.add(rem)
            return None

        exact = backtrack(tuple(ordered_ids))
        if exact is not None:
            return exact

    # Tum kombinasyonlar tükendiyse en yakin siradakilerle eslestir (rematch fallback)
    pool = list(ordered_ids)
    pairs: list[tuple[int, int]] = []
    while len(pool) >= 2:
        a = pool.pop(0)
        chosen_idx = 0
        for idx, b in enumerate(pool):
            if frozenset((a, b)) not in played_pairs:
                chosen_idx = idx
                break
        b = pool.pop(chosen_idx)
        pairs.append((a, b))
    return pairs


def _create_next_swiss_round(db: Session, event: ClubEvent) -> int:
    standings = _compute_event_standings(event)
    next_round = max((m.round_num for m in event.matches), default=0) + 1

    played_pairs: set[frozenset[int]] = set()
    for m in event.matches:
        if not m.is_bye and m.participant_b_id is not None:
            played_pairs.add(frozenset((m.participant_a_id, m.participant_b_id)))

    ordered_ids = [row["participant"].id for row in standings]
    bye_pid: Optional[int] = None
    if len(ordered_ids) % 2 == 1:
        # Daha once BYE almamis en alt siradaki oyuncuya BYE ver
        for row in reversed(standings):
            if not row["had_bye"]:
                bye_pid = row["participant"].id
                break
        if bye_pid is None:
            bye_pid = ordered_ids[-1]
        ordered_ids = [pid for pid in ordered_ids if pid != bye_pid]

    pairings = _pair_swiss_ids(ordered_ids, played_pairs)
    table_no = 1
    for pa, pb in pairings:
        db.add(
            ClubMatch(
                event_id=event.id,
                round_num=next_round,
                table_num=table_no,
                participant_a_id=pa,
                participant_b_id=pb,
                is_bye=False,
                completed=False,
            )
        )
        table_no += 1

    if bye_pid is not None:
        db.add(
            ClubMatch(
                event_id=event.id,
                round_num=next_round,
                table_num=table_no,
                participant_a_id=bye_pid,
                participant_b_id=None,
                score_a=event.points_to_win,
                score_b=0,
                winner_id=bye_pid,
                is_bye=True,
                completed=True,
            )
        )

    return next_round


@router.get("/league", response_class=HTMLResponse)
def league_page(
    request: Request,
    sort: str = "wins",
    msg: Optional[str] = None,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    # Sifre korumali aktif hesaplarin otomatik kulup profili olsun
    real_users = (
        db.execute(select(User).where(User.password_hash != "", User.is_active.is_(True)))
        .scalars()
        .all()
    )
    if real_users:
        for u in real_users:
            core.ensure_player_for_user(db, u)
        db.commit()

    players = db.execute(select(Player).order_by(Player.name.asc())).scalars().all()
    player_id_by_user_id = {p.user_id: p.id for p in players if p.user_id is not None}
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
    club_events_raw = (
        db.execute(
            select(ClubEvent)
            .options(
                selectinload(ClubEvent.participants),
                selectinload(ClubEvent.matches),
            )
            .order_by(ClubEvent.event_date.desc(), ClubEvent.id.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )

    club_events = []
    for ev in club_events_raw:
        standings = _compute_event_standings(ev)
        total_m = len(ev.matches)
        done_m = sum(1 for m in ev.matches if m.completed)
        max_round = max((m.round_num for m in ev.matches), default=0)
        leader = standings[0]["participant"].player_name if standings and done_m > 0 else None
        club_events.append(
            {
                "event": ev,
                "player_count": len(ev.participants),
                "rounds_count": max_round,
                "matches_done": done_m,
                "matches_total": total_m,
                "leader": leader,
            }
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

        resolved_pid = t.player_id
        if resolved_pid is None and t.user_id is not None:
            resolved_pid = player_id_by_user_id.get(t.user_id)

        if resolved_pid is None or resolved_pid not in stats_by_pid:
            unassigned_count += 1
            continue

        entry = stats_by_pid[resolved_pid]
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
            "club_events": club_events,
            "total_tournaments": len(tournaments),
            "selected_sort": sort,
            "today": date.today().isoformat(),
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

    linked = db.execute(select(Tournament).where(Tournament.player_id == player_id)).scalars().all()
    for t in linked:
        t.player_id = None

    linked_pts = db.execute(
        select(ClubEventParticipant).where(ClubEventParticipant.player_id == player_id)
    ).scalars().all()
    for pt in linked_pts:
        pt.player_id = None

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


@router.post("/league/events")
async def create_club_event(
    request: Request,
    name: str = Form(...),
    event_date: str = Form(""),
    format_type: str = Form("swiss"),
    points_to_win: int = Form(4),
    db: Session = Depends(get_db),
):
    form = await request.form()
    raw_pids = form.getlist("player_ids")
    pids = [int(x) for x in raw_pids if str(x).isdigit()]

    cleaned_name = name.strip()
    if not cleaned_name:
        return RedirectResponse(url=f"/league?{urlencode({'msg': 'Etkinlik adı boş olamaz.'})}", status_code=303)

    if len(pids) < 2:
        return RedirectResponse(
            url=f"/league?{urlencode({'msg': 'Mini turnuva için en az 2 kulüp oyuncusu seçmelisin.'})}",
            status_code=303,
        )

    selected_players = db.execute(
        select(Player).where(Player.id.in_(pids)).order_by(Player.name.asc())
    ).scalars().all()
    if len(selected_players) < 2:
        return RedirectResponse(
            url=f"/league?{urlencode({'msg': 'Geçerli en az 2 oyuncu bulunamadı.'})}",
            status_code=303,
        )

    try:
        parsed_date = date.fromisoformat(event_date.strip()) if event_date.strip() else date.today()
    except ValueError:
        parsed_date = date.today()

    fmt = format_type.strip().lower()
    if fmt not in {"swiss", "round_robin"}:
        fmt = "swiss"
    pts_win = max(1, min(20, int(points_to_win or 4)))

    event = ClubEvent(
        name=cleaned_name[:150],
        event_date=parsed_date,
        format_type=fmt,
        points_to_win=pts_win,
        status="active",
    )
    db.add(event)
    db.flush()

    participants: list[ClubEventParticipant] = []
    for seed_idx, pl in enumerate(selected_players, start=1):
        pt = ClubEventParticipant(
            event_id=event.id,
            player_id=pl.id,
            player_name=pl.name,
            player_color=pl.color,
            seed=seed_idx,
        )
        db.add(pt)
        participants.append(pt)
    db.flush()

    if fmt == "round_robin":
        schedule = _generate_round_robin_schedule(participants)
        for r_idx, pairings in enumerate(schedule, start=1):
            for t_idx, (pa, pb) in enumerate(pairings, start=1):
                if pa is None:
                    continue
                if pb is None:
                    db.add(
                        ClubMatch(
                            event_id=event.id,
                            round_num=r_idx,
                            table_num=t_idx,
                            participant_a_id=pa,
                            participant_b_id=None,
                            score_a=pts_win,
                            score_b=0,
                            winner_id=pa,
                            is_bye=True,
                            completed=True,
                        )
                    )
                else:
                    db.add(
                        ClubMatch(
                            event_id=event.id,
                            round_num=r_idx,
                            table_num=t_idx,
                            participant_a_id=pa,
                            participant_b_id=pb,
                            is_bye=False,
                            completed=False,
                        )
                    )
    else:
        # Swiss Tur 1
        db.refresh(event, attribute_names=["participants", "matches"])
        _create_next_swiss_round(db, event)

    db.commit()
    return RedirectResponse(url=f"/league/events/{event.id}", status_code=303)


@router.get("/league/events/{event_id}", response_class=HTMLResponse)
def club_event_detail(
    request: Request,
    event_id: int,
    msg: Optional[str] = None,
    db: Session = Depends(get_db),
):
    event = (
        db.execute(
            select(ClubEvent)
            .where(ClubEvent.id == event_id)
            .options(
                selectinload(ClubEvent.participants),
                selectinload(ClubEvent.matches),
            )
        )
        .scalar_one_or_none()
    )
    if not event:
        raise HTTPException(status_code=404, detail="Kulüp turnuvası bulunamadı.")

    standings = _compute_event_standings(event)
    pt_map = {pt.id: pt for pt in event.participants}

    rounds_grouped: dict[int, list[dict]] = {}
    for m in event.matches:
        rounds_grouped.setdefault(m.round_num, []).append(
            {
                "match": m,
                "player_a": pt_map.get(m.participant_a_id),
                "player_b": pt_map.get(m.participant_b_id) if m.participant_b_id else None,
            }
        )

    rounds_list = [
        {
            "round_num": rnum,
            "matches": mlist,
            "all_done": all(item["match"].completed for item in mlist),
        }
        for rnum, mlist in sorted(rounds_grouped.items(), reverse=True)
    ]

    latest_round = max(rounds_grouped.keys(), default=0)
    latest_done = all(item["match"].completed for item in rounds_grouped.get(latest_round, [])) if latest_round else True
    recommended_swiss_rounds = max(1, math.ceil(math.log2(max(2, len(event.participants)))))

    return core.templates.TemplateResponse(
        request=request,
        name="club_event.html",
        context={
            "event": event,
            "standings": standings,
            "rounds_list": rounds_list,
            "latest_round": latest_round,
            "latest_done": latest_done,
            "recommended_swiss_rounds": recommended_swiss_rounds,
            "msg": msg,
        },
    )


@router.post("/league/events/{event_id}/matches/{match_id}")
def update_club_match(
    event_id: int,
    match_id: int,
    score_a: int = Form(0),
    score_b: int = Form(0),
    reset: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    match = db.execute(
        select(ClubMatch).where(ClubMatch.id == match_id, ClubMatch.event_id == event_id)
    ).scalar_one_or_none()
    if not match:
        raise HTTPException(status_code=404, detail="Maç bulunamadı.")
    if match.is_bye:
        return RedirectResponse(url=f"/league/events/{event_id}", status_code=303)

    if reset == "1":
        match.score_a = 0
        match.score_b = 0
        match.winner_id = None
        match.completed = False
    else:
        sa = max(0, min(99, int(score_a)))
        sb = max(0, min(99, int(score_b)))
        match.score_a = sa
        match.score_b = sb
        if sa > sb:
            match.winner_id = match.participant_a_id
        elif sb > sa:
            match.winner_id = match.participant_b_id
        else:
            match.winner_id = None
        match.completed = True

    db.commit()
    return RedirectResponse(url=f"/league/events/{event_id}#round-{match.round_num}", status_code=303)


@router.post("/league/events/{event_id}/next-round")
def generate_next_club_round(event_id: int, db: Session = Depends(get_db)):
    event = (
        db.execute(
            select(ClubEvent)
            .where(ClubEvent.id == event_id)
            .options(
                selectinload(ClubEvent.participants),
                selectinload(ClubEvent.matches),
            )
        )
        .scalar_one_or_none()
    )
    if not event:
        raise HTTPException(status_code=404, detail="Kulüp turnuvası bulunamadı.")

    if event.format_type != "swiss":
        return RedirectResponse(
            url=f"/league/events/{event_id}?{urlencode({'msg': 'Round-Robin tüm turları başlangıçta oluşturur.'})}",
            status_code=303,
        )
    if event.status == "completed":
        return RedirectResponse(
            url=f"/league/events/{event_id}?{urlencode({'msg': 'Tamamlanmış turnuvaya yeni tur eklenemez.'})}",
            status_code=303,
        )

    latest_round = max((m.round_num for m in event.matches), default=0)
    if latest_round > 0 and any(not m.completed for m in event.matches if m.round_num == latest_round):
        return RedirectResponse(
            url=f"/league/events/{event_id}?{urlencode({'msg': f'Tur {latest_round} maçlarının tamamı girilmeden yeni tur eşleştirilemez.'})}",
            status_code=303,
        )

    new_round = _create_next_swiss_round(db, event)
    db.commit()
    return RedirectResponse(
        url=f"/league/events/{event_id}?{urlencode({'msg': f'Swiss Tur {new_round} eşleştirmeleri oluşturuldu.'})}#round-{new_round}",
        status_code=303,
    )


@router.post("/league/events/{event_id}/toggle-status")
def toggle_club_event_status(event_id: int, db: Session = Depends(get_db)):
    event = db.get(ClubEvent, event_id)
    if not event:
        raise HTTPException(status_code=404, detail="Kulüp turnuvası bulunamadı.")
    event.status = "completed" if event.status == "active" else "active"
    db.commit()
    msg = "Turnuva tamamlandı olarak işaretlendi." if event.status == "completed" else "Turnuva yeniden aktif edildi."
    return RedirectResponse(url=f"/league/events/{event_id}?{urlencode({'msg': msg})}", status_code=303)


@router.post("/league/events/{event_id}/delete")
def delete_club_event(event_id: int, db: Session = Depends(get_db)):
    event = db.get(ClubEvent, event_id)
    if not event:
        raise HTTPException(status_code=404, detail="Kulüp turnuvası bulunamadı.")
    ev_name = event.name
    db.delete(event)
    db.commit()
    return RedirectResponse(url=f"/league?{urlencode({'msg': f'{ev_name} silindi.'})}", status_code=303)
