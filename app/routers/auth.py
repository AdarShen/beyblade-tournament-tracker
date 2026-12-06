import hmac
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import app.core as core
from app.database import get_db
from app.models import Player, Tournament, User, UserPart

router = APIRouter()

PWA_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <rect width="512" height="512" rx="64" fill="#0A0B0A"/>
  <rect x="20" y="20" width="472" height="472" rx="48" fill="none" stroke="#2B322B" stroke-width="10"/>
  <rect x="20" y="20" width="472" height="16" fill="#76E600"/>
  <circle cx="256" cy="240" r="108" fill="none" stroke="#76E600" stroke-width="18"/>
  <path d="M256 132 L284 212 L364 240 L284 268 L256 348 L228 268 L148 240 L228 212 Z" fill="#76E600" opacity="0.22"/>
  <circle cx="256" cy="240" r="28" fill="#76E600"/>
  <text x="256" y="428" text-anchor="middle" font-family="monospace" font-size="68" font-weight="700" fill="#ECEEEB" letter-spacing="6">BX//L</text>
</svg>
"""


def _set_auth_cookie(resp: Response, request: Request, user: User, remember: bool = True) -> None:
    kwargs = {
        "key": core.AUTH_COOKIE_NAME,
        "value": core.make_session_token(user),
        "httponly": True,
        "samesite": "lax",
        "secure": core.is_https_request(request),
    }
    if remember:
        kwargs["max_age"] = 60 * 60 * 24 * 30
    resp.set_cookie(**kwargs)


def _build_sw_js(asset_ver: str) -> str:
    return f"""const CACHE_NAME = 'bx-ledger-{asset_ver}';
const PRECACHE_URLS = [
  '/static/app.css?v={asset_ver}',
  '/static/tournament.js?v={asset_ver}',
  '/static/vendor/htmx.min.js',
  '/static/vendor/chart.umd.min.js',
  '/icon.svg',
  '/manifest.webmanifest'
];

self.addEventListener('install', (event) => {{
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS)).then(() => self.skipWaiting())
  );
}});

self.addEventListener('activate', (event) => {{
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
}});

self.addEventListener('fetch', (event) => {{
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname === '/login' || url.pathname === '/logout' || url.pathname === '/register' || url.pathname.startsWith('/export/')) return;

  if (url.pathname.startsWith('/static/') || url.pathname === '/icon.svg' || url.pathname === '/manifest.webmanifest') {{
    event.respondWith(
      caches.open(CACHE_NAME).then((cache) =>
        cache.match(req).then((cached) => {{
          const networkFetch = fetch(req).then((resp) => {{
            if (resp && resp.ok) cache.put(req, resp.clone());
            return resp;
          }}).catch(() => cached);
          return cached || networkFetch;
        }})
      )
    );
    return;
  }}

  if (req.headers.get('accept') && req.headers.get('accept').includes('text/html')) {{
    event.respondWith(
      fetch(req)
        .then((resp) => {{
          if (resp && resp.ok) {{
            const copy = resp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }}
          return resp;
        }})
        .catch(() => caches.match(req))
    );
  }}
}});
"""


@router.get("/health")
def health():
    return JSONResponse({"status": "ok"})


@router.get("/manifest.webmanifest")
def pwa_manifest():
    manifest = {
        "name": "BX // LEDGER — Beyblade X Tracker",
        "short_name": "BX Ledger",
        "description": "Beyblade X Turnuva, Skor Matrisi, Envanter ve Analitik Defteri",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0A0B0A",
        "theme_color": "#0A0B0A",
        "icons": [
            {
                "src": "/icon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any maskable",
            }
        ],
    }
    return JSONResponse(manifest, media_type="application/manifest+json")


@router.get("/icon.svg")
def pwa_icon():
    return Response(
        content=PWA_ICON_SVG,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/sw.js")
def service_worker():
    return Response(
        content=_build_sw_js(core.get_asset_version()),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(
    request: Request,
    error: Optional[str] = None,
    msg: Optional[str] = None,
    db: Session = Depends(get_db),
):
    if not core.has_auth_enabled(db):
        return RedirectResponse(url="/", status_code=303)
    can_register = bool(core.INVITE_CODE)
    return core.templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "error": error,
            "msg": msg,
            "can_register": can_register,
            "default_username": core.ADMIN_USERNAME,
        },
    )


@router.post("/login")
def login_submit(
    request: Request,
    password: str = Form(...),
    username: str = Form(""),
    remember: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    if not core.has_auth_enabled(db):
        return RedirectResponse(url="/", status_code=303)

    client_ip = core.get_client_ip(request)
    if core.is_rate_limited(client_ip):
        return core.templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "error": "Çok fazla hatalı deneme. Lütfen birkaç dakika sonra tekrar dene.",
                "can_register": bool(core.INVITE_CODE),
                "default_username": core.ADMIN_USERNAME,
            },
            status_code=429,
        )

    # Varsayilan admin hesabi hazir olsun
    if core.APP_PASSWORD:
        core.ensure_default_admin(db)

    uname = username.strip().lower() or core.ADMIN_USERNAME
    pw_raw = password.strip()

    user = db.execute(select(User).where(User.username == uname).limit(1)).scalar_one_or_none()
    auth_ok = False
    if user and user.is_active:
        if core.verify_password(pw_raw, user.password_hash):
            auth_ok = True
        elif user.is_admin and core.APP_PASSWORD and hmac.compare_digest(pw_raw, core.APP_PASSWORD):
            # Render'da APP_PASSWORD degistiyse admin sifresini guncelle
            user.password_hash = core.hash_password(pw_raw)
            db.commit()
            auth_ok = True

    if auth_ok and user is not None:
        core.clear_login_failures(client_ip)
        core.ensure_player_for_user(db, user)
        db.commit()
        resp = RedirectResponse(url="/", status_code=303)
        _set_auth_cookie(resp, request, user, remember=(remember == "1"))
        return resp

    core.record_login_failure(client_ip)
    return RedirectResponse(
        url=f"/login?{urlencode({'error': 'Kullanıcı adı veya şifre hatalı.'})}",
        status_code=303,
    )


@router.get("/register", response_class=HTMLResponse)
def register_page(
    request: Request,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
):
    has_pw_users = core.has_auth_enabled(db)
    require_invite = bool(core.INVITE_CODE) or has_pw_users
    registration_open = bool(core.INVITE_CODE) or not has_pw_users
    return core.templates.TemplateResponse(
        request=request,
        name="register.html",
        context={
            "error": error,
            "require_invite": require_invite,
            "registration_open": registration_open,
        },
    )


@router.post("/register")
def register_submit(
    request: Request,
    username: str = Form(...),
    display_name: str = Form(...),
    password: str = Form(...),
    invite_code: str = Form(""),
    tag: str = Form(""),
    color: str = Form("#76E600"),
    db: Session = Depends(get_db),
):
    client_ip = core.get_client_ip(request)
    if core.is_rate_limited(client_ip):
        return RedirectResponse(
            url=f"/register?{urlencode({'error': 'Çok fazla deneme. Biraz bekleyip tekrar dene.'})}",
            status_code=303,
        )

    has_pw_users = core.has_auth_enabled(db)
    if core.INVITE_CODE:
        if not hmac.compare_digest(invite_code.strip(), core.INVITE_CODE):
            core.record_login_failure(client_ip)
            return RedirectResponse(
                url=f"/register?{urlencode({'error': 'Davet kodu geçersiz.'})}",
                status_code=303,
            )
    elif has_pw_users:
        return RedirectResponse(
            url=f"/register?{urlencode({'error': 'Kayıt şu an kapalı. Yöneticiden davet kodu veya hesap iste.'})}",
            status_code=303,
        )

    uname = username.strip().lower()
    dname = display_name.strip()
    pw = password.strip()

    if not core.USERNAME_RE.match(uname):
        return RedirectResponse(
            url=f"/register?{urlencode({'error': 'Kullanıcı adı 3–32 karakter (a-z, 0-9, ., _, -) olmalı.'})}",
            status_code=303,
        )
    if not dname:
        return RedirectResponse(
            url=f"/register?{urlencode({'error': 'Görünen ad boş olamaz.'})}",
            status_code=303,
        )
    if len(pw) < 6:
        return RedirectResponse(
            url=f"/register?{urlencode({'error': 'Şifre en az 6 karakter olmalı.'})}",
            status_code=303,
        )

    existing = db.execute(select(User.id).where(User.username == uname).limit(1)).scalar_one_or_none()
    if existing is not None:
        return RedirectResponse(
            url=f"/register?{urlencode({'error': f'{uname} kullanıcı adı zaten alınmış.'})}",
            status_code=303,
        )

    clean_tag = tag.strip().upper()[:6] or dname[:3].upper()
    clean_color = color.strip() if core.HEX_COLOR_RE.match(color.strip()) else "#76E600"

    is_first_real_user = not has_pw_users
    new_user = User(
        username=uname,
        display_name=dname[:80],
        tag=clean_tag,
        color=clean_color,
        password_hash=core.hash_password(pw),
        is_admin=is_first_real_user,
        is_active=True,
    )
    db.add(new_user)
    db.flush()
    core.ensure_player_for_user(db, new_user)
    if is_first_real_user:
        core.migrate_unowned_records_to_user(db, new_user)
    db.commit()

    resp = RedirectResponse(url="/", status_code=303)
    _set_auth_cookie(resp, request, new_user)
    return resp


@router.post("/logout")
def logout(request: Request):
    resp = RedirectResponse(url="/login", status_code=303)
    resp.delete_cookie(
        core.AUTH_COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=core.is_https_request(request),
    )
    return resp


@router.get("/account", response_class=HTMLResponse)
def account_page(
    request: Request,
    msg: Optional[str] = None,
    error: Optional[str] = None,
    current_user: User = Depends(core.get_current_user),
):
    return core.templates.TemplateResponse(
        request=request,
        name="account.html",
        context={
            "user": current_user,
            "msg": msg,
            "error": error,
        },
    )


@router.post("/account/profile")
def update_account_profile(
    display_name: str = Form(...),
    tag: str = Form(""),
    color: str = Form("#76E600"),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    dname = display_name.strip()
    if not dname:
        return RedirectResponse(url=f"/account?{urlencode({'error': 'Görünen ad boş olamaz.'})}", status_code=303)

    current_user.display_name = dname[:80]
    current_user.tag = tag.strip().upper()[:6] or dname[:3].upper()
    current_user.color = color.strip() if core.HEX_COLOR_RE.match(color.strip()) else current_user.color

    linked_player = db.execute(select(Player).where(Player.user_id == current_user.id).limit(1)).scalar_one_or_none()
    if linked_player is not None:
        clash = db.execute(
            select(Player.id).where(func.lower(Player.name) == dname.lower(), Player.id != linked_player.id).limit(1)
        ).scalar_one_or_none()
        if clash is None:
            linked_player.name = dname[:80]
        linked_player.tag = current_user.tag
        linked_player.color = current_user.color

    db.commit()
    return RedirectResponse(url=f"/account?{urlencode({'msg': 'Profil bilgilerin güncellendi.'})}", status_code=303)


@router.post("/account/password")
def update_account_password(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(...),
    current_user: User = Depends(core.get_current_user),
    db: Session = Depends(get_db),
):
    if current_user.password_hash:
        if not core.verify_password(current_password.strip(), current_user.password_hash):
            return RedirectResponse(url=f"/account?{urlencode({'error': 'Mevcut şifre hatalı.'})}", status_code=303)
    new_pw = new_password.strip()
    if len(new_pw) < 6:
        return RedirectResponse(url=f"/account?{urlencode({'error': 'Yeni şifre en az 6 karakter olmalı.'})}", status_code=303)

    current_user.password_hash = core.hash_password(new_pw)
    db.commit()

    resp = RedirectResponse(url=f"/account?{urlencode({'msg': 'Şifren güncellendi.'})}", status_code=303)
    _set_auth_cookie(resp, request, current_user)
    return resp


@router.get("/admin", response_class=HTMLResponse)
def admin_page(
    request: Request,
    msg: Optional[str] = None,
    error: Optional[str] = None,
    admin_user: User = Depends(core.require_admin),
    db: Session = Depends(get_db),
):
    users = db.execute(select(User).order_by(User.is_admin.desc(), User.created_at.asc())).scalars().all()
    t_counts = dict(
        db.execute(select(Tournament.user_id, func.count(Tournament.id)).group_by(Tournament.user_id)).all()
    )
    p_counts = dict(
        db.execute(
            select(UserPart.user_id, func.count(UserPart.id))
            .where(UserPart.owned.is_(True))
            .group_by(UserPart.user_id)
        ).all()
    )

    user_rows = [
        {
            "user": u,
            "tournaments": int(t_counts.get(u.id, 0)),
            "owned_parts": int(p_counts.get(u.id, 0)),
        }
        for u in users
    ]

    return core.templates.TemplateResponse(
        request=request,
        name="admin.html",
        context={
            "admin_user": admin_user,
            "user_rows": user_rows,
            "invite_code_set": bool(core.INVITE_CODE),
            "msg": msg,
            "error": error,
        },
    )


@router.post("/admin/users")
def admin_create_user(
    username: str = Form(...),
    display_name: str = Form(...),
    password: str = Form(...),
    tag: str = Form(""),
    color: str = Form("#00D4FF"),
    is_admin: Optional[str] = Form(None),
    _admin: User = Depends(core.require_admin),
    db: Session = Depends(get_db),
):
    uname = username.strip().lower()
    dname = display_name.strip()
    pw = password.strip()

    if not core.USERNAME_RE.match(uname):
        return RedirectResponse(
            url=f"/admin?{urlencode({'error': 'Kullanıcı adı 3–32 karakter (a-z, 0-9, ., _, -) olmalı.'})}",
            status_code=303,
        )
    if not dname or len(pw) < 6:
        return RedirectResponse(
            url=f"/admin?{urlencode({'error': 'Görünen ad zorunlu, şifre en az 6 karakter olmalı.'})}",
            status_code=303,
        )
    if db.execute(select(User.id).where(User.username == uname).limit(1)).scalar_one_or_none():
        return RedirectResponse(
            url=f"/admin?{urlencode({'error': f'{uname} zaten kayıtlı.'})}",
            status_code=303,
        )

    new_u = User(
        username=uname,
        display_name=dname[:80],
        tag=(tag.strip().upper()[:6] or dname[:3].upper()),
        color=color.strip() if core.HEX_COLOR_RE.match(color.strip()) else "#00D4FF",
        password_hash=core.hash_password(pw),
        is_admin=(is_admin == "1"),
        is_active=True,
    )
    db.add(new_u)
    db.flush()
    core.ensure_player_for_user(db, new_u)
    db.commit()
    return RedirectResponse(url=f"/admin?{urlencode({'msg': f'{dname} (@{uname}) hesabı oluşturuldu.'})}", status_code=303)


@router.post("/admin/users/{user_id}/reset-password")
def admin_reset_password(
    user_id: int,
    new_password: str = Form(...),
    _admin: User = Depends(core.require_admin),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı.")
    pw = new_password.strip()
    if len(pw) < 6:
        return RedirectResponse(url=f"/admin?{urlencode({'error': 'Yeni şifre en az 6 karakter olmalı.'})}", status_code=303)
    target.password_hash = core.hash_password(pw)
    db.commit()
    return RedirectResponse(
        url=f"/admin?{urlencode({'msg': f'{target.display_name} şifresi güncellendi.'})}",
        status_code=303,
    )


@router.post("/admin/users/{user_id}/toggle-active")
def admin_toggle_active(
    user_id: int,
    admin_user: User = Depends(core.require_admin),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı.")
    if target.id == admin_user.id:
        return RedirectResponse(url=f"/admin?{urlencode({'error': 'Kendi hesabını pasife alamazsın.'})}", status_code=303)
    target.is_active = not target.is_active
    db.commit()
    state = "aktif" if target.is_active else "pasif"
    return RedirectResponse(url=f"/admin?{urlencode({'msg': f'{target.display_name} artık {state}.'})}", status_code=303)
