from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.core as core
from app.database import get_db
from app.models import DeckCombo, MetaCombo, SparringSession, Tournament, User

router = APIRouter()

FINISH_PTS = {"spin": 1, "over": 2, "burst": 2, "xtreme": 3}


def _session_summary(s: SparringSession) -> dict:
    a_pts = s.a_spin * 1 + s.a_over * 2 + s.a_burst * 2 + s.a_xtreme * 3
    b_pts = s.b_spin * 1 + s.b_over * 2 + s.b_burst * 2 + s.b_xtreme * 3
    a_wins = s.a_spin + s.a_over + s.a_burst + s.a_xtreme
    b_wins = s.b_spin + s.b_over + s.b_burst + s.b_xtreme
    total_matches = a_wins + b_wins
    a_win_pct = round((a_wins / total_matches) * 100, 1) if total_matches > 0 else 50.0
    return {
        "session": s,
        "a_pts": a_pts,
        "b_pts": b_pts,
        "a_wins": a_wins,
        "b_wins": b_wins,
        "total_matches": total_matches,
        "a_win_pct": a_win_pct,
        "b_win_pct": round(100.0 - a_win_pct, 1) if total_matches > 0 else 50.0,
    }


@router.get("/sparring", response_class=HTMLResponse)
def sparring_page(
    request: Request,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    sessions = (
        db.execute(
            select(SparringSession)
            .where(SparringSession.user_id == current_user.id)
            .order_by(SparringSession.created_at.desc(), SparringSession.id.desc())
        )
        .scalars()
        .all()
    )

    own_combos = list(
        dict.fromkeys(
            db.execute(
                select(DeckCombo.display_name)
                .join(Tournament, Tournament.id == DeckCombo.tournament_id)
                .where(Tournament.user_id == current_user.id)
                .order_by(DeckCombo.id.desc())
            )
            .scalars()
            .all()
        )
    )
    meta_names = (
        db.execute(select(MetaCombo.display_name).order_by(MetaCombo.rank.asc()).limit(40))
        .scalars()
        .all()
    )
    combo_suggestions = list(dict.fromkeys(own_combos + list(meta_names)))

    cards = [_session_summary(s) for s in sessions]
    total_matches_all = sum(c["total_matches"] for c in cards)

    return core.templates.TemplateResponse(
        request=request,
        name="sparring.html",
        context={
            "cards": cards,
            "total_sessions": len(cards),
            "total_matches_all": total_matches_all,
            "combo_suggestions": combo_suggestions,
        },
    )


@router.post("/sparring")
def create_sparring_session(
    combo_a: str = Form(...),
    combo_b: str = Form(...),
    notes: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    a_clean = combo_a.strip()
    b_clean = combo_b.strip()
    if not a_clean or not b_clean:
        raise HTTPException(status_code=400, detail="İki kombo adı da zorunludur.")

    s = SparringSession(
        user_id=current_user.id,
        combo_a=a_clean,
        combo_b=b_clean,
        notes=notes.strip() or None,
    )
    db.add(s)
    db.commit()
    return RedirectResponse(url="/sparring", status_code=303)


@router.post("/sparring/{session_id}/finish")
def update_sparring_finish(
    session_id: int,
    side: str = Form(...),
    finish_type: str = Form(...),
    delta: int = Form(1),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    if side not in {"a", "b"}:
        raise HTTPException(status_code=400, detail="Geçersiz taraf.")
    if finish_type not in {"spin", "over", "burst", "xtreme", "reset"}:
        raise HTTPException(status_code=400, detail="Geçersiz finish tipi.")
    if delta not in {-1, 1}:
        raise HTTPException(status_code=400, detail="Geçersiz delta.")

    s = db.get(SparringSession, session_id)
    if not s or s.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Test seansı bulunamadı.")

    if finish_type == "reset":
        for ft in FINISH_PTS:
            setattr(s, f"{side}_{ft}", 0)
    else:
        col = f"{side}_{finish_type}"
        setattr(s, col, max(0, getattr(s, col) + delta))

    db.commit()
    summary = _session_summary(s)

    return JSONResponse(
        {
            "id": s.id,
            "a": {"spin": s.a_spin, "over": s.a_over, "burst": s.a_burst, "xtreme": s.a_xtreme, "pts": summary["a_pts"], "wins": summary["a_wins"], "win_pct": summary["a_win_pct"]},
            "b": {"spin": s.b_spin, "over": s.b_over, "burst": s.b_burst, "xtreme": s.b_xtreme, "pts": summary["b_pts"], "wins": summary["b_wins"], "win_pct": summary["b_win_pct"]},
            "total_matches": summary["total_matches"],
        }
    )


@router.post("/sparring/{session_id}/delete")
def delete_sparring_session(
    session_id: int,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    s = db.get(SparringSession, session_id)
    if s and s.user_id == current_user.id:
        db.delete(s)
        db.commit()
    return RedirectResponse(url="/sparring", status_code=303)
