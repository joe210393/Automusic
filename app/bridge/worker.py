"""Dedicated Mac worker. Only authenticated Railway jobs are accepted."""
from __future__ import annotations

import contextvars
import json
import os
import shutil
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response

from app.bridge.common import (
    JOB_ID,
    MAX_BYTES,
    BridgeError,
    authorized,
    configured_token,
    pack,
    restore_caches,
    unpack,
    valid_caches,
    worker_enabled,
)

if not worker_enabled():
    raise RuntimeError("AUTOMUSIC_BRIDGE_MODE=worker is required")
if not configured_token():
    raise RuntimeError("A private bridge token of at least 32 characters is required")

from app.journey import layers, service, store  # noqa: E402

ROOT = Path(os.environ["AUTOMUSIC_BRIDGE_DATA"])
JOBS = ROOT / "jobs"
JOBS.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Automusic Bridge", docs_url=None, redoc_url=None, openapi_url=None)
_lock = threading.RLock()
_jobs: dict[str, dict] = {}
_lyrics = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bridge-lyrics")
_audio = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bridge-audio")
_analysis = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bridge-analysis")
_log_lock = threading.Lock()
CURRENT_JOB: contextvars.ContextVar[dict | None] = contextvars.ContextVar("bridge_current_job", default=None)

OPERATIONS = {
    "compose", "regenerate", "finalize", "finalize_voice",
    "remix", "restore", "remake_preview", "pick_final", "analyze",
}


def publish_state() -> None:
    with _lock:
        active = [
            {"job": k, "journey_id": j["journey_id"], "operation": j["operation"], "state": j["state"]}
            for k, j in _jobs.items() if j["state"] in ("queued", "running")
        ]
        path = ROOT / "active.json"
        tmp = ROOT / "active.json.tmp"
        tmp.write_text(json.dumps({"pid": os.getpid(), "active": active}), encoding="utf-8")
        os.replace(tmp, path)


def log(event: dict) -> None:
    if event.get("event") in ("started", "done", "failed", "queued"):
        publish_state()
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}
    with _log_lock:
        with (ROOT / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


@app.middleware("http")
async def guard(request: Request, call_next):
    if not authorized(request.headers.get("authorization", "")):
        return JSONResponse({"detail": "未授權"}, status_code=401, headers={"Cache-Control": "no-store"})
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


def model_status() -> dict:
    from app.voice import acestep as ace

    lm = {"ok": False, "model": "google/gemma-3-12b", "error": "本機 LM Studio 的 google/gemma-3-12b 目前離線，請稍後再試。"}
    try:
        r = requests.get("http://127.0.0.1:1234/api/v0/models/google/gemma-3-12b", timeout=4)
        if r.status_code == 200:
            d = r.json()
            if d.get("id") == "google/gemma-3-12b" and d.get("state") == "loaded":
                lm = {"ok": True, "model": "google/gemma-3-12b", "error": None}
    except (requests.RequestException, ValueError):
        pass

    s = ace.local_status(timeout=4)
    ace_ok = bool(
        s.get("ok")
        and s.get("models_initialized")
        and s.get("loaded_model") == "acestep-v15-xl-turbo"
        and s.get("llm_initialized")
        and s.get("loaded_lm_model") == "acestep-5Hz-lm-4B"
        and s.get("thinking_effective")
    )
    return {
        "service": "automusic-bridge",
        "ok": bool(lm["ok"] and ace_ok),
        "lm_studio": lm,
        "acestep": {
            "ok": ace_ok,
            "model": s.get("loaded_model"),
            "lm_model": s.get("loaded_lm_model"),
            "thinking": s.get("thinking_effective"),
            "error": None if ace_ok else "本機 ACE-STEP 指定模型目前離線或尚未就緒，請稍後再試。",
        },
    }


@app.get("/bridge/health")
def health():
    data = model_status()
    with _lock:
        active = [j for j in _jobs.values() if j["state"] in ("queued", "running")]
        data["queue"] = {
            "running": sum(j["state"] == "running" and j["operation"] == "finalize" for j in active),
            "waiting": sum(j["state"] == "queued" and j["operation"] == "finalize" for j in active),
            "active": len(active),
        }
    return data


def _cleanup() -> None:
    now = time.time()
    with _lock:
        expired = [
            key for key, j in _jobs.items()
            if j["state"] in ("done", "failed") and now - j.get("finished", now) > 3600
        ]
    for key in expired:
        _remove(key)


def _remove(key: str) -> None:
    with _lock:
        j = _jobs.get(key)
        if not j or j["state"] in ("queued", "running"):
            return
        _jobs.pop(key, None)

    def remove():
        thread = j.get("precompute")
        if thread is not None:
            thread.join(timeout=120)
        shutil.rmtree(j["dir"], ignore_errors=True)

    threading.Thread(target=remove, daemon=True).start()


def _wait_for_other_services(jid: str) -> None:
    from app.ops import music_modes as mm

    deadline = time.monotonic() + 1800
    while True:
        prod_q = mm._http_json(mm.PROD_QUEUE, timeout=1) or {}
        native_q = mm._http_json(mm.NATIVE_QUEUE, timeout=1) or {}
        busy = any(int(q.get("running") or 0) or int(q.get("waiting") or 0) for q in (prod_q, native_q))
        if not busy:
            return
        if time.monotonic() > deadline:
            raise BridgeError("本機音樂製作服務仍在處理其他作品，請稍後再試。")
        meta = store.load_meta(jid)
        meta["finalize_progress"] = {"pct": 5, "label": "等待本機完成前一首歌曲"}
        store.save_meta(jid, meta)
        time.sleep(2)


def _check_models(operation: str) -> None:
    if operation not in ("compose", "regenerate", "finalize"):
        return
    s = model_status()
    key = "acestep" if operation == "finalize" else "lm_studio"
    if not s[key]["ok"]:
        raise BridgeError(s[key]["error"])


def _check_lyrics(meta: dict) -> None:
    ly = meta.get("lyrics") or {}
    if ly.get("source") != "lm_studio" or not ly.get("verse2") or not ly.get("bridge"):
        raise BridgeError("本機 LM Studio 未完成指定的歌詞，請重新作詞。")


def _run(key: str) -> None:
    j = _jobs[key]
    jid = j["journey_id"]
    operation = j["operation"]
    root_token = store.JOB_ROOT.set(j["dir"] / "journeys")
    from app.content import loader

    dest_token = loader.JOB_DESTINATION.set(j.get("destination"))
    current_token = CURRENT_JOB.set(j)
    started = time.time()
    try:
        with _lock:
            j["state"] = "running"
            j["started"] = started
        log({"event": "started", "job": key, "journey_id": jid, "operation": operation})
        if operation == "finalize":
            _wait_for_other_services(jid)
        _check_models(operation)
        meta = store.load_meta(jid)
        analysis = None

        if operation == "compose":
            meta = service.run_compose(jid)
            _check_lyrics(meta)
        elif operation == "regenerate":
            dest = loader.load_destination(meta.get("destination") or "suao")
            if not dest:
                raise BridgeError("找不到目的地內容包")
            story = {k: meta.get(k) or ([] if k == "keywords" else "") for k in
                     ("keywords", "place", "companions", "feeling", "memory")}
            keywords = loader.story_to_keywords(story, dest) or loader.auto_keywords(meta, dest)
            from app.journey import game_flow

            lyrics = game_flow.lyrics_for_journey(meta, keywords, meta.get("engine_style") or "pop")
            usage = lyrics.pop("llm_usage", None)
            meta["lyrics"] = lyrics
            _check_lyrics(meta)
            if meta.get("game_flow"):
                if not game_flow.complete(lyrics):
                    raise BridgeError("本機 LM Studio 未完成完整歌詞，請重新作詞。")
                game_flow.invalidate(meta)
                meta["lyrics_stale"] = False
                meta["title"] = str(lyrics["title"]).strip()[:40]
                meta["status"] = "preview"
                meta["error"] = None
            elif lyrics.get("title") and not str(meta.get("title") or "").strip():
                meta["title"] = str(lyrics["title"]).strip()[:40]
            if usage:
                from app.ops import metering

                metering.record_llm_usage(meta, journey_id=jid, kind="lyrics_regen",
                                          usage=usage, model=usage.get("model"), save=False)
            store.save_meta(jid, meta)
        elif operation == "finalize":
            _check_lyrics(meta)
            from app.journey import game_flow

            game_flow.require_confirmed(meta)
            meta.pop("layer_mix_error", None)
            store.save_meta(jid, meta)
            meta = service.run_finalize_ai(jid)
            game_flow.require_confirmed(store.load_meta(jid))
            a = meta.get("ace_params") or {}
            expected = {
                "model": "acestep-v15-xl-turbo",
                "loaded_lm_model": "acestep-5Hz-lm-4B",
                "thinking": True,
                "thinking_effective": True,
                "inference_steps": 8,
                "shift": 3.0,
                "duration_sec": 180.0,
                "batch_size": 1,
                "audio_format": "wav",
            }
            if any(a.get(k) != v for k, v in expected.items()):
                raise BridgeError("本機 ACE-STEP 回傳的生成參數與指定設定不符，未發布作品。")
            if not (store.output_dir(jid) / "final.mp3").is_file():
                raise BridgeError("本機未傳回完成的 MP3，請稍後再試。")
        elif operation == "finalize_voice":
            meta = service.run_finalize_voice(jid)
        elif operation == "remake_preview":
            meta = service.run_remake_preview(jid)
        elif operation == "pick_final":
            meta = service.pick_final_candidate(jid, str(j["args"].get("choice") or ""))
        elif operation == "remix":
            meta.pop("layer_mix_error", None)
            layers.remix_existing_outputs(meta)
            store.save_meta(jid, meta)
        elif operation == "restore":
            layers.restore_base_outputs(meta)
            store.save_meta(jid, meta)
        elif operation == "analyze":
            analysis = layers.analyze_sound_entry(jid, dict(j["args"]["entry"]))

        meta = store.load_meta(jid)
        if operation in ("finalize", "remix", "finalize_voice", "remake_preview", "pick_final"):
            if meta.get("layer_mix_error"):
                raise BridgeError("本機 E 版混音失敗，請稍後再試。")

        elapsed = round(time.time() - started, 2)
        record = {
            "job": key,
            "operation": operation,
            "started": started,
            "finished": time.time(),
            "elapsed_sec": elapsed,
            "location": "mac",
        }
        if operation != "analyze":
            history = list(meta.get("bridge_runs") or [])
            history.append(record)
            meta["bridge_runs"] = history[-20:]

        result, _ = pack(
            store.journey_dir(jid),
            {"meta": meta, "analysis": analysis, "valid_caches": valid_caches(meta)},
            skip=j["input_files"],
        )
        (j["dir"] / "result.zip").write_bytes(result)
        event = {"event": "done", "journey_id": jid, **record}
        if operation in ("compose", "regenerate"):
            event["lyrics"] = {
                "source": (meta.get("lyrics") or {}).get("source"),
                "title": (meta.get("lyrics") or {}).get("title"),
                "model": "google/gemma-3-12b",
            }
        if operation == "finalize":
            event["ace"] = meta.get("ace_params")
        if operation in ("finalize", "remix"):
            from app.audio.mix_layers import mix_settings

            event["mix"] = {
                "settings": mix_settings(meta),
                "report": meta.get("layer_mix_report"),
                "status": meta.get("layer_status"),
            }
        log(event)
        with _lock:
            j["state"] = "done"
            j["finished"] = time.time()
            publish_state()
    except Exception as e:
        traceback.print_exc()
        message = str(e) if isinstance(e, (BridgeError, RuntimeError, ValueError)) else "本機音樂製作失敗，請稍後再試。"
        log({"event": "failed", "job": key, "journey_id": jid, "operation": operation,
             "elapsed_sec": round(time.time() - started, 2), "error": message[:500]})
        with _lock:
            j["state"] = "failed"
            j["error"] = message[:500]
            j["finished"] = time.time()
            publish_state()
    finally:
        CURRENT_JOB.reset(current_token)
        loader.JOB_DESTINATION.reset(dest_token)
        store.JOB_ROOT.reset(root_token)


@app.put("/bridge/jobs/{key}")
async def submit(key: str, request: Request):
    if not JOB_ID.fullmatch(key):
        raise HTTPException(400, "invalid job id")
    with _lock:
        if key in _jobs:
            return JSONResponse({"ok": True, "job": key}, status_code=202)
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BYTES:
            raise HTTPException(413, "archive too large")
        chunks.append(chunk)
    data = b"".join(chunks)
    return await run_in_threadpool(_accept, key, data)


def _accept(key: str, data: bytes):
    _cleanup()
    directory = Path(tempfile.mkdtemp(prefix="job-", dir=JOBS))
    try:
        extracted = directory / "input"
        extracted.mkdir()
        manifest = unpack(data, extracted)
        operation = manifest.get("operation")
        meta = manifest.get("meta")
        if operation not in OPERATIONS or not isinstance(meta, dict):
            raise ValueError("invalid operation")
        jid = str(meta.get("id") or "")
        if not store.SAFE_ID_RE.fullmatch(jid):
            raise ValueError("invalid journey id")
        destination = manifest.get("destination")
        if destination is not None and not isinstance(destination, dict):
            raise ValueError("invalid destination")
        args = manifest.get("args") or {}
        if not isinstance(args, dict):
            raise ValueError("invalid arguments")
        root = directory / "journeys"
        root.mkdir()
        extracted.rename(root / jid)
        token = store.JOB_ROOT.set(root)
        try:
            store.ensure_layout(jid)
            restore_caches(meta, manifest.get("valid_caches") or [])
            store.save_meta(jid, meta)
        finally:
            store.JOB_ROOT.reset(token)
        with _lock:
            if key in _jobs:
                shutil.rmtree(directory, ignore_errors=True)
                return JSONResponse({"ok": True, "job": key}, status_code=202)
            if sum(j["state"] in ("queued", "running") for j in _jobs.values()) >= 30:
                raise HTTPException(503, "本機音樂製作服務目前忙碌，請稍後再試。")
            if any(j["journey_id"] == jid and j["state"] in ("queued", "running") for j in _jobs.values()):
                raise HTTPException(409, "這趟旅程正在製作中，請稍候再試。")
            _jobs[key] = {
                "id": key,
                "dir": directory,
                "journey_id": jid,
                "operation": operation,
                "args": args,
                "destination": destination,
                "input_files": manifest["files"],
                "state": "queued",
                "created": time.time(),
            }
            pool = _lyrics if operation in ("compose", "regenerate") else _analysis if operation == "analyze" else _audio
            log({"event": "queued", "job": key, "journey_id": jid, "operation": operation})
            pool.submit(_run, key)
        return JSONResponse({"ok": True, "job": key}, status_code=202)
    except HTTPException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    except Exception as e:
        traceback.print_exc()
        shutil.rmtree(directory, ignore_errors=True)
        raise HTTPException(400, "無法讀取製作資料") from e


def _get(key: str) -> dict:
    with _lock:
        j = _jobs.get(key)
    if not j:
        raise HTTPException(404, "job not found")
    return j


@app.get("/bridge/jobs/{key}")
def job_status(key: str):
    j = _get(key)
    progress = {}
    path = j["dir"] / "journeys" / j["journey_id"] / "meta.json"
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
        progress = {k: meta[k] for k in ("compose_steps", "finalize_progress") if k in meta}
    except (OSError, ValueError):
        pass
    return {"state": j["state"], "error": j.get("error"), "progress": progress}


@app.get("/bridge/jobs/{key}/result")
def job_result(key: str):
    j = _get(key)
    if j["state"] != "done":
        raise HTTPException(409, "job not complete")
    return Response((j["dir"] / "result.zip").read_bytes(), media_type="application/zip")


@app.delete("/bridge/jobs/{key}")
def acknowledge(key: str):
    _remove(key)
    return {"ok": True}


@app.get("/bridge/migration")
def migration():
    path = ROOT / "migration" / "railway-data.tgz"
    if not path.is_file():
        raise HTTPException(404, "migration backup unavailable")
    return FileResponse(path, media_type="application/gzip")


_warm_lock = threading.Lock()
_warm_last = [0.0]


@app.post("/bridge/prewarm")
def prewarm():
    from app.ops.perf_settings import get

    if not get().get("visitor_prewarm"):
        return {"ok": True, "skipped": "disabled"}
    if not _warm_lock.acquire(blocking=False):
        return {"ok": True, "skipped": "running"}
    try:
        now = time.time()
        if now - _warm_last[0] < 180:
            _warm_lock.release()
            return {"ok": True, "skipped": "recent"}
        from app.ops import preflight

        if preflight.busy_state()["busy"]:
            _warm_lock.release()
            return {"ok": True, "skipped": "busy"}
        if not model_status()["lm_studio"]["ok"]:
            _warm_lock.release()
            return {"ok": True, "skipped": "not_loaded"}
        _warm_last[0] = now
    except Exception:
        _warm_lock.release()
        return {"ok": True, "skipped": "unavailable"}

    def work():
        try:
            from app.ops import preflight

            preflight.warm_gemma()
        except Exception as e:
            print(f"[bridge] prewarm skip: {type(e).__name__}")
        finally:
            _warm_lock.release()

    threading.Thread(target=work, name="bridge-prewarm", daemon=True).start()
    return {"ok": True, "started": True}
