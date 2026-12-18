"""FastAPI application factory: database per request, authentication, error handling."""

from __future__ import annotations

import logging
import re
import secrets
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from .api.routes import router as api_router
from .config import Config, load_config
from .db import Database, check_sqlite_limits, current_user_id
from .migrations import migrate
from .services.auth import (
    API_KEY_TYPE_SPECIAL_PURPOSE_CALENDAR_ICAL,
    SESSION_COOKIE_ACCESS,
    SESSION_COOKIE_REMEMBER_ME,
    SESSION_TOKEN_TYPE_ACCESS,
    SESSION_TOKEN_TYPE_REMEMBER_ME,
    ApiKeyService,
    SessionService,
)
from .services.users import UsersService, resolve_user_setting
from .util import GrocyError

log = logging.getLogger(__name__)

PUBLIC_PATHS = {"/", "/login", "/favicon.ico", "/manifest"}
BASE_PATH_RE = re.compile(r"^(/[A-Za-z0-9._~%!$&'()*+,;=:@-]+)*$")
STATIC_DIR = Path(__file__).parent / "web" / "static"


def open_db(cfg: Config) -> Database:
    return Database(str(cfg.db_path), lambda db, uid, key: resolve_user_setting(db, cfg, uid, key))


def base_path_of(request: Request, cfg: Config) -> str:
    """URL prefix the app is served under: from the configured header, else ``base_path``."""
    base = cfg.base_path
    if cfg.base_path_header:
        header = request.headers.get(cfg.base_path_header)
        if header:
            base = header
    base = base.rstrip("/")
    if not BASE_PATH_RE.match(base):
        log.warning("Ignoring invalid base path %r", base)
        return ""
    return base


def with_base(location: str, base: str) -> str:
    """Prefix an app-absolute URL ("/x", not "//host/x") with the base path."""
    if base and location.startswith("/") and not location.startswith("//"):
        return base + location
    return location


def reverse_proxy_user(request: Request, db: Database, cfg: Config):
    """The user named by the reverse proxy auth header, created on first use."""
    if not cfg.reverse_proxy_auth_header:
        return None
    username = (request.headers.get(cfg.reverse_proxy_auth_header) or "").strip()
    if not username:
        return None
    user = db.fetchone("SELECT * FROM users WHERE username = ?", (username,))
    if user is None:
        log.info("Creating user %r from the reverse proxy auth header", username)
        UsersService(db, cfg).create_user(username, "", "", secrets.token_urlsafe(32))
        user = db.fetchone("SELECT * FROM users WHERE username = ?", (username,))
    return user


def authenticate(request: Request, db: Database, cfg: Config):
    """Returns (user, cookie_to_set) or (None, None)."""
    sessions = SessionService(db, cfg)
    if cfg.mode in ("dev", "demo") or cfg.disable_auth:
        return sessions.get_default_user(), None

    user = reverse_proxy_user(request, db, cfg)
    if user is not None:
        return user, None

    user = sessions.get_user_by_valid_token(SESSION_TOKEN_TYPE_ACCESS, request.cookies.get(SESSION_COOKIE_ACCESS))
    if user is not None:
        return user, None

    # A valid "remember me" token creates a new access session
    remember = request.cookies.get(SESSION_COOKIE_REMEMBER_ME)
    user = sessions.get_user_by_valid_token(SESSION_TOKEN_TYPE_REMEMBER_ME, remember)
    if user is not None:
        token = sessions.create_token(SESSION_TOKEN_TYPE_ACCESS, user["id"], request.headers.get("user-agent", ""))
        return user, token

    if request.url.path.startswith("/api/"):
        keys = ApiKeyService(db, cfg)
        header = cfg.api_key_header_name
        for candidate in (request.headers.get(header), request.query_params.get(header)):
            if candidate and keys.is_valid_api_key(candidate):
                return keys.get_user_by_api_key(candidate), None
        if request.url.path == "/api/calendar/ical":
            secret = request.query_params.get("secret")
            if secret and keys.is_valid_api_key(secret, API_KEY_TYPE_SPECIAL_PURPOSE_CALENDAR_ICAL):
                return keys.get_user_by_api_key(secret), None
    return None, None


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or load_config()
    Path(cfg.data_path).mkdir(parents=True, exist_ok=True)
    cfg.files_path.mkdir(parents=True, exist_ok=True)

    db = open_db(cfg)
    try:
        warning = check_sqlite_limits(db.conn)
        if warning:
            log.warning(warning)
        migrate(db, cfg)
    finally:
        db.close()

    app = FastAPI(title="Grocy", docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
    app.state.cfg = cfg

    @app.middleware("http")
    async def context_middleware(request: Request, call_next):
        path = request.url.path
        is_api = path.startswith("/api/")
        if path.startswith("/static/") or (is_api and request.method == "OPTIONS"):
            return await call_next(request)

        base = base_path_of(request, cfg)
        request.state.base = base
        db = open_db(cfg)
        request.state.db = db
        request.state.user = None
        token_cookie = None
        try:
            public = path in PUBLIC_PATHS or path in ("/api/docs", "/api/openapi.json")
            user, token_cookie = authenticate(request, db, cfg)
            if user is None and not public:
                if is_api:
                    return Response(status_code=401)
                return RedirectResponse(base + "/login", status_code=302)
            request.state.user = user
            reset = current_user_id.set(user["id"] if user else None)
            try:
                response = await call_next(request)
            finally:
                current_user_id.reset(reset)
            location = response.headers.get("location")
            if location:
                response.headers["location"] = with_base(location, base)
            if token_cookie:
                response.set_cookie(SESSION_COOKIE_ACCESS, token_cookie, httponly=True, samesite="lax", path="/")
            return response
        finally:
            db.close()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.exception_handler(GrocyError)
    async def grocy_error_handler(request: Request, exc: GrocyError):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error_message": str(exc)}, status_code=exc.status)
        from .web.routes import render_error

        return render_error(request, str(exc), exc.status)

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception):
        log.exception("Unhandled error")
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error_message": str(exc)}, status_code=400)
        from .web.routes import render_error

        return render_error(request, str(exc), 500)

    from .web.routes import router as web_router

    app.include_router(api_router)
    app.include_router(web_router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
