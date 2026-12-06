import hmac

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

import app.core as core
from app.database import Base, engine, run_migrations
from app.routers import analytics, auth, lab, league, meta, parts, sparring, tournaments

Base.metadata.create_all(bind=engine)
run_migrations()

app = FastAPI(title="Beyblade X Turnuva & Kombo Tracker")
app.add_middleware(GZipMiddleware, minimum_size=500)

STATIC_DIR = core.BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

PUBLIC_PATHS = {"/login", "/logout", "/health", "/manifest.webmanifest", "/icon.svg", "/sw.js"}


@app.middleware("http")
async def auth_and_headers_middleware(request: Request, call_next):
    request.state.auth_enabled = bool(core.APP_PASSWORD)
    path = request.url.path
    if core.APP_PASSWORD:
        if path not in PUBLIC_PATHS and not path.startswith("/static/"):
            cookie_val = request.cookies.get(core.AUTH_COOKIE_NAME, "")
            expected = core.compute_auth_token(core.APP_PASSWORD)
            if not hmac.compare_digest(cookie_val, expected):
                if request.headers.get("HX-Request"):
                    return HTMLResponse(status_code=401, headers={"HX-Redirect": "/login"})
                return RedirectResponse(url="/login", status_code=303)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "public, max-age=86400")
    return response


app.include_router(auth.router)
app.include_router(tournaments.router)
app.include_router(parts.router)
app.include_router(analytics.router)
app.include_router(meta.router)
app.include_router(sparring.router)
app.include_router(league.router)
app.include_router(lab.router)
