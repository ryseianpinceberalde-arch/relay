from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.authentication import client_key, rate_limiter
from backend.config import get_settings
from backend.database import initialize_database
from backend.routers import auth, devices, files, pc_control, phone_control, power, websocket

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    settings.validate_secrets()
    (Path.cwd() / "state").mkdir(parents=True, exist_ok=True)
    initialize_database()
    yield


app = FastAPI(
    title="BiDirectional Remote",
    description="Authenticated local network control for a Windows PC and ADB-paired Android devices.",
    version="1.0.0",
    openapi_url="/api/openapi.json",
    docs_url="/api/docs",
    redoc_url=None,
    lifespan=lifespan,
)


@app.middleware("http")
async def secure_headers_and_rate_limit(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        try:
            rate_limiter.check(f"api:{client_key(request)}", 240, 60)
        except HTTPException as exc:
            return JSONResponse(status_code=429, content={"detail": str(getattr(exc, "detail", "Too many requests."))})
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; connect-src 'self' ws: wss:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
    )
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


app.include_router(auth.router)
app.include_router(devices.router)
app.include_router(pc_control.router)
app.include_router(phone_control.router)
app.include_router(power.router)
app.include_router(files.router)
app.include_router(websocket.router)


@app.get("/healthz", include_in_schema=False)
def health():
    return {"ok": True, "time": time.time()}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(FRONTEND_DIR / "login.html")


app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")
