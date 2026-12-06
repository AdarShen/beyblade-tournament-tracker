import hmac
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

import app.core as core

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


SW_JS = """const CACHE_NAME = 'bx-ledger-v3';
const PRECACHE_URLS = [
  '/static/app.css?v=3',
  '/static/vendor/htmx.min.js',
  '/static/vendor/chart.umd.min.js',
  '/icon.svg',
  '/manifest.webmanifest'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname === '/login' || url.pathname === '/logout' || url.pathname.startsWith('/export/')) return;

  // Statik dosyalar: Stale-While-Revalidate (aninda acilis + arka planda guncelleme)
  if (url.pathname.startsWith('/static/') || url.pathname === '/icon.svg' || url.pathname === '/manifest.webmanifest') {
    event.respondWith(
      caches.open(CACHE_NAME).then((cache) =>
        cache.match(req).then((cached) => {
          const networkFetch = fetch(req).then((resp) => {
            if (resp && resp.ok) cache.put(req, resp.clone());
            return resp;
          }).catch(() => cached);
          return cached || networkFetch;
        })
      )
    );
    return;
  }

  // HTML sayfalari: Network-First, internet yoksa cache fallback
  if (req.headers.get('accept') && req.headers.get('accept').includes('text/html')) {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp && resp.ok) {
            const copy = resp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }
          return resp;
        })
        .catch(() => caches.match(req))
    );
  }
});
"""


@router.get("/sw.js")
def service_worker():
    return Response(
        content=SW_JS,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: Optional[str] = None):
    if not core.APP_PASSWORD:
        return RedirectResponse(url="/", status_code=303)
    return core.templates.TemplateResponse(request=request, name="login.html", context={"error": error})


@router.post("/login")
def login_submit(request: Request, password: str = Form(...)):
    if not core.APP_PASSWORD:
        return RedirectResponse(url="/", status_code=303)
    client_ip = core.get_client_ip(request)
    if core.is_rate_limited(client_ip):
        return core.templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Çok fazla hatalı deneme. Lütfen birkaç dakika sonra tekrar dene."},
            status_code=429,
        )
    if hmac.compare_digest(password.strip(), core.APP_PASSWORD):
        core.clear_login_failures(client_ip)
        resp = RedirectResponse(url="/", status_code=303)
        resp.set_cookie(
            key=core.AUTH_COOKIE_NAME,
            value=core.compute_auth_token(core.APP_PASSWORD),
            httponly=True,
            samesite="lax",
            secure=core.is_https_request(request),
            max_age=60 * 60 * 24 * 30,
        )
        return resp
    core.record_login_failure(client_ip)
    return RedirectResponse(url=f"/login?{urlencode({'error': 'Hatalı şifre.'})}", status_code=303)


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
