"""本機音樂服務管理介面。只綁 127.0.0.1，不經驗收通道公開。"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.ops.music_modes import status, switch_mode

STATIC = Path(__file__).resolve().parent / "local_static"
app = FastAPI(title="Automusic Local Manager", docs_url=None, redoc_url=None, openapi_url=None)


class ModeBody(BaseModel):
    mode: str


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/api/status")
def api_status():
    return status()


@app.get("/api/preflight/queue")
def api_preflight_queue():
    from app.ops.preflight import queue_summary

    return queue_summary()


@app.post("/api/preflight")
def api_preflight(request: Request):
    from app.ops.preflight import prepare

    origin = request.headers.get("origin")
    if origin and origin not in ("http://127.0.0.1:8793", "http://localhost:8793"):
        raise HTTPException(status_code=403, detail="只允許本機管理頁操作")
    return prepare(warm=True)


@app.post("/api/mode")
def api_mode(body: ModeBody, request: Request):
    origin = request.headers.get("origin")
    if origin and origin not in ("http://127.0.0.1:8793", "http://localhost:8793"):
        raise HTTPException(status_code=403, detail="只允許本機管理頁操作")
    from app.ops.preflight import _lock, busy_state

    if not _lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="活動前準備正在執行，請稍後再試")
    try:
        if busy_state()["busy"]:
            raise HTTPException(status_code=409, detail="目前有生成工作，不會重啟、載入或卸載模型")
        result = switch_mode(body.mode)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        _lock.release()
    if not result.get("ok"):

        raise HTTPException(status_code=409, detail=result.get("error") or "切換失敗")
    return result
