import html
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
from app.models import DeckCombo, DeckComboPart, Part, RoundScore, Tournament, User, UserPart
from app.wiki_sync import sync_parts_from_wiki

router = APIRouter()

_sync_lock = threading.Lock()
_sync_state: dict = {
    "status": "idle",  # idle | running | done | error
    "message": "",
    "updated_at": 0.0,
}


def _run_wiki_sync_worker() -> None:
    db = SessionLocal()
    try:
        res = sync_parts_from_wiki(db)
        msg = (
            f"Wiki senkronizasyonu tamamlandı: {res['found']} parça tarandı, "
            f"{res['inserted']} yeni parça, {res.get('images', 0)} görsel eklendi."
        )
        with _sync_lock:
            _sync_state["status"] = "done"
            _sync_state["message"] = msg
            _sync_state["updated_at"] = time.time()
    except Exception:
        core.logger.exception("Wiki senkronizasyon hatasi")
        with _sync_lock:
            _sync_state["status"] = "error"
            _sync_state["message"] = "Wiki senkronizasyonu sırasında bir hata oluştu. Lütfen daha sonra tekrar dene."
            _sync_state["updated_at"] = time.time()
    finally:
        db.close()


def _render_sync_status_banner() -> str:
    with _sync_lock:
        status = _sync_state["status"]
        msg = _sync_state["message"]

    if status == "running":
        return """
        <div id="wiki-sync-status"
             hx-get="/parts/sync-wiki/status"
             hx-trigger="every 2s"
             hx-swap="outerHTML"
             class="px-3 py-2 rounded-[2px] border border-th-border bg-th-surface2 font-mono text-xs text-th-text flex items-center gap-2">
            <svg class="w-3.5 h-3.5 animate-spin text-th-accent shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>
            <span>Wiki taranıyor (arka planda çalışıyor)...</span>
        </div>
        """
    if status == "done":
        return f"""
        <div id="wiki-sync-status"
             class="px-3 py-2 rounded-[2px] border border-th-border bg-th-surface2 text-xs text-th-pos flex flex-wrap items-center justify-between gap-2">
            <span>{html.escape(msg)}</span>
            <a href="/parts" class="font-mono underline font-semibold text-th-text hover:text-th-accent">Yenile</a>
        </div>
        """
    if status == "error":
        return f"""
        <div id="wiki-sync-status"
             class="px-3 py-2 rounded-[2px] border border-th-neg-border bg-th-neg-bg text-xs text-th-neg">
            {html.escape(msg)}
        </div>
        """
    return '<div id="wiki-sync-status"></div>'


@router.get("/parts", response_class=HTMLResponse)
def parts_catalog(
    request: Request,
    q: str = "",
    category: str = "",
    owned_only: str = "",
    unweighed: str = "",
    wishlist: str = "",
    msg: Optional[str] = None,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    all_eff = core.get_effective_parts(db, current_user.id)

    total_all = len(all_eff)
    total_owned = sum(1 for p in all_eff if p.owned)
    total_wishlist = sum(1 for p in all_eff if p.wishlist)
    owned_weighed = sum(1 for p in all_eff if p.owned and p.weight_g is not None)
    owned_weigh_pct = round((owned_weighed / total_owned) * 100, 1) if total_owned > 0 else 0.0

    cat_counts: dict[str, dict[str, int]] = {
        "all": {"owned": total_owned, "total": total_all},
        "blade": {"owned": 0, "total": 0},
        "ratchet": {"owned": 0, "total": 0},
        "bit": {"owned": 0, "total": 0},
        "cx": {"owned": 0, "total": 0},
    }
    for c_key in core.CATEGORY_LABELS:
        cat_counts.setdefault(c_key, {"owned": 0, "total": 0})

    for p in all_eff:
        if p.category in cat_counts:
            cat_counts[p.category]["total"] += 1
            if p.owned:
                cat_counts[p.category]["owned"] += 1
        if p.category == "ratchet_bit":
            cat_counts["bit"]["total"] += 1
            if p.owned:
                cat_counts["bit"]["owned"] += 1
        if p.category in core.CX_CATEGORIES:
            cat_counts["cx"]["total"] += 1
            if p.owned:
                cat_counts["cx"]["owned"] += 1

    q_low = q.strip().lower()
    cat = category.strip()
    parts = all_eff
    if q_low:
        parts = [p for p in parts if q_low in p.name.lower()]
    if cat == "cx":
        parts = [p for p in parts if p.category in core.CX_CATEGORIES]
    elif cat == "bit":
        parts = [p for p in parts if p.category in {"bit", "ratchet_bit"}]
    elif cat:
        parts = [p for p in parts if p.category == cat]
    if owned_only == "1":
        parts = [p for p in parts if p.owned]
    if unweighed == "1":
        parts = [p for p in parts if p.weight_g is None]
    if wishlist == "1":
        parts = [p for p in parts if p.wishlist]

    parts.sort(key=lambda p: (not p.owned, not p.wishlist, p.category, p.name.lower()))

    with _sync_lock:
        sync_running = _sync_state["status"] == "running"

    used_part_ids = set(db.execute(select(DeckComboPart.part_id)).scalars().all())
    usage_rows = db.execute(
        select(DeckComboPart.part_id, func.count(RoundScore.id))
        .join(DeckCombo, DeckCombo.id == DeckComboPart.deck_combo_id)
        .join(Tournament, Tournament.id == DeckCombo.tournament_id)
        .join(RoundScore, RoundScore.deck_combo_id == DeckComboPart.deck_combo_id)
        .where(
            Tournament.user_id == current_user.id,
            (RoundScore.taken > 0) | (RoundScore.given > 0),
        )
        .group_by(DeckComboPart.part_id)
    ).all()
    part_usage_counts = {pid: int(cnt) for pid, cnt in usage_rows}

    return core.templates.TemplateResponse(
        request=request,
        name="parts.html",
        context={
            "parts": parts,
            "q": q,
            "selected_category": cat,
            "owned_only": owned_only == "1",
            "unweighed": unweighed == "1",
            "wishlist_only": wishlist == "1",
            "total_owned": total_owned,
            "total_wishlist": total_wishlist,
            "total_all": total_all,
            "owned_weighed": owned_weighed,
            "owned_weigh_pct": owned_weigh_pct,
            "cat_counts": cat_counts,
            "category_labels": core.CATEGORY_LABELS,
            "used_part_ids": used_part_ids,
            "part_usage_counts": part_usage_counts,
            "sync_running": sync_running,
            "sync_banner_html": _render_sync_status_banner(),
            "msg": msg,
        },
    )


@router.post("/parts")
def add_custom_part(
    name: str = Form(...),
    category: str = Form(...),
    line: str = Form("UNKNOWN"),
    weight_g: str = Form(""),
    image_url: str = Form(""),
    owned: Optional[str] = Form(None),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    cleaned = name.strip()
    if not cleaned:
        return RedirectResponse(url=f"/parts?{urlencode({'msg': 'Parça adı boş olamaz.'})}", status_code=303)
    if category not in core.CATEGORY_LABELS:
        return RedirectResponse(url=f"/parts?{urlencode({'msg': 'Geçersiz parça kategorisi.'})}", status_code=303)

    img_clean = image_url.strip() or None
    if img_clean and not core.is_safe_http_url(img_clean):
        return RedirectResponse(
            url=f"/parts?{urlencode({'msg': 'Görsel linki http:// veya https:// ile başlamalı.'})}",
            status_code=303,
        )

    parsed_weight: Optional[float] = None
    w_clean = weight_g.strip().replace(",", ".")
    if w_clean:
        try:
            parsed_weight = max(0.0, round(float(w_clean), 2))
        except ValueError:
            parsed_weight = None

    existing = db.execute(
        select(Part)
        .where(func.lower(Part.name) == cleaned.lower(), Part.category == category)
        .limit(1)
    ).scalar_one_or_none()
    if existing is not None:
        return RedirectResponse(url=f"/parts?{urlencode({'msg': f'{cleaned} zaten kayıtlı.'})}", status_code=303)

    part = Part(
        name=cleaned,
        category=category,
        line=line if line in {"BX", "UX", "CX", "UNKNOWN"} else "UNKNOWN",
        weight_g=None,
        owned=False,
        image_url=img_clean,
        source="custom",
    )
    db.add(part)
    db.flush()
    core.upsert_user_part(
        db,
        current_user.id,
        part.id,
        owned=(owned == "1"),
        weight_g=parsed_weight,
        set_weight=True,
    )
    db.commit()
    return RedirectResponse(url=f"/parts?{urlencode({'msg': f'{cleaned} eklendi.'})}", status_code=303)


@router.post("/parts/sync-wiki", response_class=HTMLResponse)
def trigger_wiki_sync(
    request: Request,
    _current_user: User = Depends(core.get_current_user),
):
    with _sync_lock:
        if _sync_state["status"] != "running":
            _sync_state["status"] = "running"
            _sync_state["message"] = ""
            _sync_state["updated_at"] = time.time()
            thread = threading.Thread(target=_run_wiki_sync_worker, daemon=True)
            thread.start()

    if request.headers.get("HX-Request"):
        return HTMLResponse(_render_sync_status_banner())
    return RedirectResponse(
        url=f"/parts?{urlencode({'msg': 'Wiki senkronizasyonu arka planda başlatıldı.'})}",
        status_code=303,
    )


@router.get("/parts/sync-wiki/status", response_class=HTMLResponse)
def wiki_sync_status(_current_user: User = Depends(core.get_current_user)):
    return HTMLResponse(_render_sync_status_banner())


@router.post("/parts/{part_id}/edit")
def edit_part(
    part_id: int,
    name: str = Form(...),
    category: str = Form(...),
    line: str = Form("UNKNOWN"),
    weight_g: str = Form(""),
    image_url: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    parsed_weight: Optional[float] = None
    w_clean = weight_g.strip().replace(",", ".")
    if w_clean:
        try:
            parsed_weight = max(0.0, round(float(w_clean), 2))
        except ValueError:
            parsed_weight = None

    # Kisisel gramaji her kullanici kendi UserPart kaydinda gunceller
    core.upsert_user_part(db, current_user.id, part.id, weight_g=parsed_weight, set_weight=True)

    # Ortak katalog alanlari (isim, kategori, gorsel) sadece Admin tarafindan degistirilir
    if current_user.is_admin:
        cleaned = name.strip()
        if not cleaned:
            return RedirectResponse(url=f"/parts?{urlencode({'msg': 'Parça adı boş olamaz.'})}", status_code=303)
        if category not in core.CATEGORY_LABELS:
            return RedirectResponse(url=f"/parts?{urlencode({'msg': 'Geçersiz parça kategorisi.'})}", status_code=303)

        img_clean = image_url.strip() or None
        if img_clean and not core.is_safe_http_url(img_clean):
            return RedirectResponse(
                url=f"/parts?{urlencode({'msg': 'Görsel linki http:// veya https:// ile başlamalı.'})}",
                status_code=303,
            )

        duplicate = db.execute(
            select(Part)
            .where(
                func.lower(Part.name) == cleaned.lower(),
                Part.category == category,
                Part.id != part_id,
            )
            .limit(1)
        ).scalar_one_or_none()
        if duplicate is not None:
            return RedirectResponse(
                url=f"/parts?{urlencode({'msg': f'{cleaned} bu kategoride zaten kayıtlı.'})}",
                status_code=303,
            )

        part.name = cleaned
        part.category = category
        part.line = line if line in {"BX", "UX", "CX", "UNKNOWN"} else "UNKNOWN"
        part.image_url = img_clean

    db.commit()
    return RedirectResponse(url=f"/parts?{urlencode({'msg': f'{part.name} güncellendi.'})}", status_code=303)


@router.post("/parts/{part_id}/delete")
def delete_part(
    part_id: int,
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user.is_admin:
        return RedirectResponse(
            url=f"/parts?{urlencode({'msg': 'Ortak katalogdan parça silmek için yönetici yetkisi gerekli.'})}",
            status_code=303,
        )
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    in_use = db.execute(
        select(DeckComboPart.id).where(DeckComboPart.part_id == part_id).limit(1)
    ).scalar_one_or_none()
    if in_use is not None:
        msg = f"'{part.name}' turnuva kombolarında kullanıldığı için silinemez."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    db.query(UserPart).filter_by(part_id=part_id).delete()
    deleted_name = part.name
    db.delete(part)
    db.commit()
    return RedirectResponse(url=f"/parts?{urlencode({'msg': f'{deleted_name} silindi.'})}", status_code=303)


@router.post("/parts/{part_id}/toggle-owned", response_class=HTMLResponse)
def toggle_part_owned(
    part_id: int,
    compact: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    up = core.upsert_user_part(db, current_user.id, part.id)
    up.owned = not up.owned
    if up.owned and up.wishlist:
        up.wishlist = False
    db.commit()

    total_owned = db.execute(
        select(func.count(UserPart.id)).where(UserPart.user_id == current_user.id, UserPart.owned.is_(True))
    ).scalar_one()
    total_wishlist = db.execute(
        select(func.count(UserPart.id)).where(UserPart.user_id == current_user.id, UserPart.wishlist.is_(True))
    ).scalar_one()

    if up.owned:
        btn_cls = "bg-th-accent hover:bg-th-accent-hover text-th-accent-fg border-th-accent font-semibold"
        btn_txt = "Elimde"
    else:
        btn_cls = "bg-th-surface hover:bg-th-surface3 text-th-muted border-th-border"
        btn_txt = "Yok"

    is_compact = compact == "1"
    size_cls = "px-2 py-0.5 text-[11px]" if is_compact else "px-2.5 py-1 text-xs min-w-[68px]"
    hx_vals_attr = 'hx-vals=\'{"compact": "1"}\'' if is_compact else ""

    return HTMLResponse(
        f"""
        <button
            hx-post="/parts/{part.id}/toggle-owned"
            {hx_vals_attr}
            hx-swap="outerHTML"
            data-owned-state="{'1' if up.owned else '0'}"
            class="{size_cls} rounded-[2px] border font-medium transition cursor-pointer {btn_cls}">
            {btn_txt}
        </button>
        <span id="owned-total-badge" hx-swap-oob="true">{total_owned}</span>
        <span id="wishlist-total-badge" hx-swap-oob="true">{total_wishlist}</span>
        """
    )


@router.post("/parts/{part_id}/toggle-wishlist", response_class=HTMLResponse)
def toggle_part_wishlist(
    part_id: int,
    compact: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    up = core.upsert_user_part(db, current_user.id, part.id)
    up.wishlist = not up.wishlist
    db.commit()

    total_wishlist = db.execute(
        select(func.count(UserPart.id)).where(UserPart.user_id == current_user.id, UserPart.wishlist.is_(True))
    ).scalar_one()
    is_compact = compact == "1"
    hx_vals_attr = 'hx-vals=\'{"compact": "1"}\'' if is_compact else ""
    cls = "text-th-warn" if up.wishlist else "text-th-dim hover:text-th-warn"
    pad = "p-0.5" if is_compact else "p-1"
    star = "★" if up.wishlist else "☆"
    title = "Alınacaklar listesinde (çıkar)" if up.wishlist else "Alınacaklar listesine ekle"

    return HTMLResponse(
        f"""
        <button type="button"
            hx-post="/parts/{part.id}/toggle-wishlist"
            {hx_vals_attr}
            hx-swap="outerHTML"
            title="{title}"
            aria-label="{title}"
            class="{pad} text-sm leading-none transition cursor-pointer {cls}">
            {star}
        </button>
        <span id="wishlist-total-badge" hx-swap-oob="true">{total_wishlist}</span>
        """
    )


@router.post("/parts/{part_id}/weight", response_class=HTMLResponse)
def update_part_weight(
    part_id: int,
    weight_g: str = Form(""),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    cleaned = weight_g.strip().replace(",", ".")
    parsed: Optional[float]
    if not cleaned:
        parsed = None
    else:
        try:
            val = float(cleaned)
            if val < 0:
                val = 0.0
            parsed = round(val, 2)
        except ValueError:
            return HTMLResponse(
                f'<span id="w-status-{part.id}" hx-swap-oob="true" class="font-mono text-[10px] text-th-neg">ERR</span>'
            )

    core.upsert_user_part(db, current_user.id, part.id, weight_g=parsed, set_weight=True)
    db.commit()
    return HTMLResponse(
        f'<span id="w-status-{part.id}" hx-swap-oob="true" class="font-mono text-[10px] text-th-pos">OK</span>'
    )
