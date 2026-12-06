from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

import app.core as core
from app.database import Base, engine, get_db, run_migrations
from app.routers import analytics, auth, lab, league, meta, parts, sparring, tournaments

Base.metadata.create_all(bind=engine)
run_migrations()

app = FastAPI(title="Beyblade X Turnuva & Kombo Tracker")
app.add_middleware(GZipMiddleware, minimum_size=500)

STATIC_DIR = core.BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

PUBLIC_PATHS = {
    "/login",
    "/logout",
    "/register",
    "/health",
    "/manifest.webmanifest",
    "/icon.svg",
    "/sw.js",
}


def _open_middleware_db():
    provider = app.dependency_overrides.get(get_db, get_db)
    gen = provider()
    db = next(gen)
    return db, gen


def _close_middleware_db(gen) -> None:
    try:
        next(gen)
    except StopIteration:
        pass


@app.middleware("http")
async def auth_and_headers_middleware(request: Request, call_next):
    path = request.url.path

    # CSRF Origin dogrulamasi (tarayici capraz-site POST engeli)
    if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
        origin = request.headers.get("origin", "").strip()
        if origin and origin.lower() != "null":
            origin_host = urlparse(origin).netloc.lower()
            expected_host = (
                request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
            ).split(",")[0].strip().lower()
            if origin_host and expected_host and origin_host != expected_host:
                return HTMLResponse("Geçersiz istek kaynağı (CSRF).", status_code=403)

    request.state.user_id = None
    request.state.user = None
    request.state.auth_enabled = bool(core.APP_PASSWORD)

    is_static = path.startswith("/static/")
    if not is_static:
        db, gen = _open_middleware_db()
        try:
            auth_enabled = core.has_auth_enabled(db)
            request.state.auth_enabled = auth_enabled
            cookie_val = request.cookies.get(core.AUTH_COOKIE_NAME, "")
            user = core.resolve_user_from_cookie(db, cookie_val)

            if user is None and not auth_enabled and path not in PUBLIC_PATHS:
                user = core.ensure_default_admin(db)

            if user is not None:
                request.state.user_id = user.id
                request.state.user = {
                    "id": user.id,
                    "username": user.username,
                    "display_name": user.display_name,
                    "tag": user.tag,
                    "color": user.color,
                    "is_admin": user.is_admin,
                }
            elif auth_enabled and path not in PUBLIC_PATHS:
                if request.headers.get("HX-Request"):
                    return HTMLResponse(status_code=401, headers={"HX-Redirect": "/login"})
                return RedirectResponse(url="/login", status_code=303)
        finally:
            _close_middleware_db(gen)

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if is_static:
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
