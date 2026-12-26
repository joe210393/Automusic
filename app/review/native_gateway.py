"""
完整遊客流程的原生驗收閘道。
只綁 loopback，登入後轉送 Automusic 遊客站。
不公開 LM Studio、ACE-STEP、後台或工程實驗室。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from app.journey import store
from app.ops.native_log import read_native_log

STATIC_DIR = Path(__file__).resolve().parent / "native_static"
BACKEND = os.getenv("NATIVE_BACKEND", "http://127.0.0.1:8790").rstrip("/")
QA_ZIP = Path(os.getenv("REVIEW_QA_ZIP", "")).expanduser()
ACCESS_CODE = os.getenv("REVIEW_ACCESS_CODE", "").strip()
SESSION_SECRET = os.getenv("REVIEW_SESSION_SECRET", "").strip() or secrets.token_hex(16)
EXPIRES_AT = float(os.getenv("REVIEW_EXPIRES_AT", "0") or 0)
BLOCKED_PREFIXES = (
    "/admin",
    "/admin-assets",
    "/web",
    "/lm",
    "/v1",
    "/acestep",
    "/docs",
    "/redoc",
    "/openapi",
    "/render-midi",
    "/svs",
    "/vc",
)

app = FastAPI(title="Automusic Native Review", docs_url=None, redoc_url=None, openapi_url=None)
_sessions: dict[str, float] = {}
_rate: dict[str, deque] = defaultdict(deque)


class LoginBody(BaseModel):
    code: str


def _now() -> float:
    return time.time()


def _expired() -> bool:
    return bool(EXPIRES_AT) and _now() > EXPIRES_AT


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_rate(request: Request, limit: int = 30, window: float = 60.0) -> None:
    ip = _client_ip(request)
    q = _rate[ip]
    now = _now()
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(status_code=429, detail="操作太頻繁，請稍後再試")
    q.append(now)


def _sign(token: str) -> str:
    return hmac.new(SESSION_SECRET.encode(), token.encode(), hashlib.sha256).hexdigest()


def _issue_session() -> str:
    token = secrets.token_urlsafe(24)
    _sessions[token] = _now() + 2 * 3600
    return f"{token}.{_sign(token)}"


def _session_ok(raw: Optional[str]) -> bool:
    if not raw or "." not in raw:
        return False
    token, sig = raw.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(token)):
        return False
    exp = _sessions.get(token)
    if not exp or exp < _now():
        _sessions.pop(token, None)
        return False
    return True


def _authed(request: Request) -> bool:
    return _session_ok(request.cookies.get("native_review_session"))


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if any(path == p or path.startswith(p + "/") for p in BLOCKED_PREFIXES):
        return JSONResponse({"detail": "此通道不提供這個入口"}, status_code=404)
    if _expired() and path not in ("/review-login", "/api/review/login"):
        return JSONResponse({"detail": "驗收通道已到期"}, status_code=410)
    public = path in ("/review-login", "/api/review/login", "/favicon.ico")
    if not public and not _authed(request):
        if path.startswith("/api/"):
            return JSONResponse({"detail": "請先輸入驗證碼"}, status_code=401)
        return HTMLResponse((STATIC_DIR / "login.html").read_text(encoding="utf-8"), status_code=401)
    return await call_next(request)


@app.get("/review-login", response_class=HTMLResponse)
def review_login_page():
    return HTMLResponse((STATIC_DIR / "login.html").read_text(encoding="utf-8"))


@app.post("/api/review/login")
def review_login(body: LoginBody, request: Request):
    _check_rate(request, limit=12)
    if _expired():
        raise HTTPException(status_code=410, detail="驗收通道已到期")
    if not ACCESS_CODE or not hmac.compare_digest(body.code.strip(), ACCESS_CODE):
        raise HTTPException(status_code=401, detail="驗證碼不正確")
    cookie = _issue_session()
    forwarded = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
    response = JSONResponse({"ok": True, "expires_at": EXPIRES_AT})
    response.set_cookie(
        "native_review_session",
        cookie,
        httponly=True,
        secure=forwarded == "https",
        samesite="lax",
        max_age=2 * 3600,
    )
    return response


@app.get("/review-log", response_class=HTMLResponse)
def review_log_page():
    return HTMLResponse((STATIC_DIR / "log.html").read_text(encoding="utf-8"))


@app.get("/review-qa", response_class=HTMLResponse)
def review_qa_page():
    return HTMLResponse((STATIC_DIR / "qa.html").read_text(encoding="utf-8"))


@app.get("/api/review/qa-zip")
def review_qa_zip():
    if not QA_ZIP.is_file() or QA_ZIP.is_symlink():
        raise HTTPException(status_code=404, detail="驗收音檔尚未準備好")
    return FileResponse(
        QA_ZIP,
        media_type="application/zip",
        filename="Automusic-E.zip",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/review/generation-log")
def generation_log():
    journeys = []
    root = store.JOURNEYS_ROOT
    if root.exists():
        for meta_path in sorted(root.glob("*/meta.json")):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            lyrics = meta.get("lyrics") if isinstance(meta.get("lyrics"), dict) else {}
            journeys.append(
                {
                    "id": meta.get("id"),
                    "status": meta.get("status"),
                    "created": meta.get("created"),
                    "updated": meta.get("updated"),
                    "keywords": meta.get("keywords"),
                    "engine_style": meta.get("engine_style"),
                    "lyrics_source": lyrics.get("source"),
                    "lyrics_title": lyrics.get("title"),
                    "ace_params": meta.get("ace_params"),
                    "final_engine": meta.get("final_engine"),
                    "error": meta.get("error"),
                }
            )
    return {
        "ok": True,
        "expires_at": EXPIRES_AT,
        "native_only": True,
        "calls": read_native_log(),
        "journeys": journeys,
    }


@app.api_route("/", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def proxy(request: Request, path: str = ""):
    url = f"{BACKEND}/{path}"
    if request.url.query:
        url = f"{url}?{request.url.query}"
    headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in {"host", "content-length"}
    }
    body = await request.body()
    timeout = httpx.Timeout(1800.0, connect=10.0)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            upstream = await client.request(request.method, url, headers=headers, content=body)
            content = upstream.content
            status = upstream.status_code
            excluded = {"content-encoding", "transfer-encoding", "connection", "content-length"}
            out_headers = {k: v for k, v in upstream.headers.items() if k.lower() not in excluded}
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"本機 Automusic 無回應：{e}")
    media = upstream.headers.get("content-type")
    if path in ("",) and content and b"<html" in content[:200].lower():
        text = content.decode("utf-8")
        text = text.replace("<html lang=\"zh-Hant\">", "<html lang=\"zh-Hant\" data-review-import=\"1\">", 1)
        text = text.replace('src="/trip/app.js"', 'src="/trip/app.js?v=native-import-1"', 1)
        content = text.encode("utf-8")
        out_headers["cache-control"] = "no-store"
    elif path.startswith("trip/app.js") or path.startswith("trip/styles.css"):
        out_headers["cache-control"] = "no-store"
    return Response(content=content, status_code=status, headers=out_headers, media_type=media)
