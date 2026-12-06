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
from app.models import DeckComboPart, Part, RoundScore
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
    db: Session = Depends(get_db),
):
    stmt = select(Part)
    if q.strip():
        stmt = stmt.where(Part.name.ilike(f"%{q.strip()}%"))
    cat = category.strip()
    if cat == "cx":
        stmt = stmt.where(Part.category.in_(list(core.CX_CATEGORIES)))
    elif cat == "bit":
        stmt = stmt.where(Part.category.in_(["bit", "ratchet_bit"]))
    elif cat:
        stmt = stmt.where(Part.category == cat)
    if owned_only == "1":
        stmt = stmt.where(Part.owned.is_(True))
    if unweighed == "1":
        stmt = stmt.where(Part.weight_g.is_(None))
    if wishlist == "1":
        stmt = stmt.where(Part.wishlist.is_(True))

    parts = db.execute(
        stmt.order_by(Part.owned.desc(), Part.wishlist.desc(), Part.category.asc(), Part.name.asc())
    ).scalars().all()
    all_cat_rows = db.execute(select(Part.category, Part.owned, Part.weight_g, Part.wishlist)).all()
    total_all = len(all_cat_rows)
    total_owned = sum(1 for _, ow, _, _ in all_cat_rows if ow)
    total_wishlist = sum(1 for _, _, _, wl in all_cat_rows if wl)
    owned_weighed = sum(1 for _, ow, wg, _ in all_cat_rows if ow and wg is not None)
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

    for c_name, ow, _, _ in all_cat_rows:
        if c_name in cat_counts:
            cat_counts[c_name]["total"] += 1
            if ow:
                cat_counts[c_name]["owned"] += 1
        if c_name == "ratchet_bit":
            cat_counts["bit"]["total"] += 1
            if ow:
                cat_counts["bit"]["owned"] += 1
        if c_name in core.CX_CATEGORIES:
            cat_counts["cx"]["total"] += 1
            if ow:
                cat_counts["cx"]["owned"] += 1

    with _sync_lock:
        sync_running = _sync_state["status"] == "running"

    used_part_ids = set(db.execute(select(DeckComboPart.part_id)).scalars().all())
    usage_rows = db.execute(
        select(DeckComboPart.part_id, func.count(RoundScore.id))
        .join(RoundScore, RoundScore.deck_combo_id == DeckComboPart.deck_combo_id)
        .where((RoundScore.taken > 0) | (RoundScore.given > 0))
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
    db: Session = Depends(get_db),
):
    cleaned = name.strip()
    if not cleaned or category not in core.CATEGORY_LABELS:
        msg = "Geçersiz parça adı veya kategori."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    cleaned_image_url = image_url.strip() or None
    if cleaned_image_url and not core.is_safe_http_url(cleaned_image_url):
        msg = "Görsel URL yalnızca http:// veya https:// ile başlayabilir."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    existing = core.find_part_by_name(db, cleaned, [category])
    if existing is not None:
        msg = f"'{cleaned}' bu kategoride zaten kayıtlı."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    weight_val = None
    if weight_g.strip():
        try:
            weight_val = max(0.0, round(float(weight_g.strip().replace(",", ".")), 2))
        except ValueError:
            weight_val = None

    db.add(
        Part(
            name=cleaned,
            category=category,
            line=line if line in {"BX", "UX", "CX", "UNKNOWN"} else "UNKNOWN",
            weight_g=weight_val,
            image_url=cleaned_image_url,
            owned=(owned == "1"),
            source="manual",
        )
    )
    db.commit()
    return RedirectResponse(url=f"/parts?{urlencode({'msg': f'{cleaned} eklendi.'})}", status_code=303)


@router.post("/parts/sync-wiki")
def trigger_wiki_sync(request: Request):
    with _sync_lock:
        already_running = _sync_state["status"] == "running"
        if not already_running:
            _sync_state["status"] = "running"
            _sync_state["message"] = ""
            _sync_state["updated_at"] = time.time()
            thread = threading.Thread(target=_run_wiki_sync_worker, daemon=True)
            thread.start()

    if request.headers.get("HX-Request"):
        return HTMLResponse(_render_sync_status_banner())

    msg = "Wiki senkronizasyonu arka planda başlatıldı. Birkaç saniye içinde tamamlanacaktır."
    return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)


@router.get("/parts/sync-wiki/status", response_class=HTMLResponse)
def wiki_sync_status():
    return HTMLResponse(_render_sync_status_banner())


@router.post("/parts/{part_id}/edit")
def edit_part(
    part_id: int,
    name: str = Form(...),
    category: str = Form(...),
    line: str = Form("UNKNOWN"),
    weight_g: str = Form(""),
    image_url: str = Form(""),
    db: Session = Depends(get_db),
):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    cleaned = name.strip()
    if not cleaned or category not in core.CATEGORY_LABELS:
        msg = "Geçersiz parça adı veya kategori."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    cleaned_image_url = image_url.strip() or None
    if cleaned_image_url and not core.is_safe_http_url(cleaned_image_url):
        msg = "Görsel URL yalnızca http:// veya https:// ile başlayabilir."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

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
        msg = f"'{cleaned}' bu kategoride zaten kayıtlı."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    weight_val = None
    if weight_g.strip():
        try:
            weight_val = max(0.0, round(float(weight_g.strip().replace(",", ".")), 2))
        except ValueError:
            msg = "Geçersiz ağırlık değeri."
            return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    part.name = cleaned
    part.category = category
    part.line = line if line in {"BX", "UX", "CX", "UNKNOWN"} else "UNKNOWN"
    part.weight_g = weight_val
    part.image_url = cleaned_image_url
    db.commit()
    return RedirectResponse(url=f"/parts?{urlencode({'msg': f'{cleaned} güncellendi.'})}", status_code=303)


@router.post("/parts/{part_id}/delete")
def delete_part(part_id: int, db: Session = Depends(get_db)):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    in_use = db.execute(
        select(DeckComboPart.id).where(DeckComboPart.part_id == part_id).limit(1)
    ).scalar_one_or_none()
    if in_use is not None:
        msg = f"'{part.name}' turnuva kombolarında kullanıldığı için silinemez."
        return RedirectResponse(url=f"/parts?{urlencode({'msg': msg})}", status_code=303)

    deleted_name = part.name
    db.delete(part)
    db.commit()
    return RedirectResponse(url=f"/parts?{urlencode({'msg': f'{deleted_name} silindi.'})}", status_code=303)


@router.post("/parts/{part_id}/toggle-owned", response_class=HTMLResponse)
def toggle_part_owned(
    part_id: int,
    compact: str = Form(""),
    db: Session = Depends(get_db),
):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    part.owned = not part.owned
    if part.owned and part.wishlist:
        part.wishlist = False
    db.commit()

    total_owned = db.execute(select(func.count(Part.id)).where(Part.owned.is_(True))).scalar_one()
    total_wishlist = db.execute(select(func.count(Part.id)).where(Part.wishlist.is_(True))).scalar_one()

    if part.owned:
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
            data-owned-state="{'1' if part.owned else '0'}"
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
    db: Session = Depends(get_db),
):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    part.wishlist = not part.wishlist
    db.commit()

    total_wishlist = db.execute(select(func.count(Part.id)).where(Part.wishlist.is_(True))).scalar_one()
    is_compact = compact == "1"
    hx_vals_attr = 'hx-vals=\'{"compact": "1"}\'' if is_compact else ""
    cls = "text-th-warn" if part.wishlist else "text-th-dim hover:text-th-warn"
    pad = "p-0.5" if is_compact else "p-1"
    star = "★" if part.wishlist else "☆"
    title = "Alınacaklar listesinde (çıkar)" if part.wishlist else "Alınacaklar listesine ekle"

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
def update_part_weight(part_id: int, weight_g: str = Form(""), db: Session = Depends(get_db)):
    part = db.get(Part, part_id)
    if not part:
        raise HTTPException(status_code=404, detail="Parça bulunamadı.")

    cleaned = weight_g.strip().replace(",", ".")
    if not cleaned:
        part.weight_g = None
    else:
        try:
            val = float(cleaned)
            if val < 0:
                val = 0.0
            part.weight_g = round(val, 2)
        except ValueError:
            return HTMLResponse(
                f'<span id="w-status-{part.id}" hx-swap-oob="true" class="font-mono text-[10px] text-th-neg">ERR</span>'
            )

    db.commit()
    return HTMLResponse(
        f'<span id="w-status-{part.id}" hx-swap-oob="true" class="font-mono text-[10px] text-th-pos">OK</span>'
    )
