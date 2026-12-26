"""
總經理臨時驗收閘道。
只綁 loopback，只開放單一測試旅程的登入、上傳、試聽、刪除與比較下載。
不轉送管理後台、目錄列表、其他旅程或正式作品。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.audio.mix_layers import mix_settings
from app.audio.recording_layers import extract_clip, load_mono
from app.journey import store
from app.journey.layers import (
    VALID_ROLES,
    analyze_sound_entry,
    bump_layers_version,
    find_sound,
    remix_existing_outputs,
    replace_sound_entry,
    skip_sound_role,
    sound_filename,
)

ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = Path(__file__).resolve().parent / "static"
RUNTIME_DIR = Path(os.getenv("REVIEW_RUNTIME_DIR", "/tmp/automusic-v1-review"))
SAMPLES_DIR = Path(os.getenv("REVIEW_SAMPLES_DIR", str(RUNTIME_DIR / "samples")))
JOURNEY_ID = os.getenv("REVIEW_JOURNEY_ID", "").strip()
ACCESS_CODE = os.getenv("REVIEW_ACCESS_CODE", "").strip()
SESSION_SECRET = os.getenv("REVIEW_SESSION_SECRET", "").strip() or secrets.token_hex(16)
EXPIRES_AT = float(os.getenv("REVIEW_EXPIRES_AT", "0") or 0)
MAX_UPLOAD_BYTES = 12 * 1024 * 1024
MAX_DURATION_SEC = 30.0
SAFE_SLOT = __import__("re").compile(r"^[A-Za-z0-9_-]{1,32}$")
SAMPLE_NAMES = ("Desk", "Water", "Bird", "Mixed")

app = FastAPI(title="Automusic V1 Review", docs_url=None, redoc_url=None, openapi_url=None)
_sessions: dict[str, float] = {}
_rate: dict[str, deque] = defaultdict(deque)


class LoginBody(BaseModel):
    code: str


class LoadSampleBody(BaseModel):
    sample: str
    role: str
    slot: str = "sound1"


class MixBody(BaseModel):
    rhythm_layout: str = "background"
    rhythm_gain: float = 0.26
    melody_gain: float = 0.16
    rhythm_mute: bool = False
    melody_mute: bool = False


def _now() -> float:
    return time.time()


def _expired() -> bool:
    return bool(EXPIRES_AT) and _now() > EXPIRES_AT


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_rate(request: Request, limit: int = 40, window: float = 60.0) -> None:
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


def _require_session(request: Request) -> None:
    if _expired():
        raise HTTPException(status_code=410, detail="驗收通道已到期")
    if not _session_ok(request.cookies.get("review_session")):
        raise HTTPException(status_code=401, detail="請先輸入驗證碼")


def _journey() -> dict:
    if not JOURNEY_ID:
        raise HTTPException(status_code=500, detail="測試旅程尚未建立")
    try:
        return store.load_meta(JOURNEY_ID)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="找不到測試旅程")


def _ffmpeg() -> str:
    found = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    if not Path(found).exists():
        raise HTTPException(status_code=500, detail="伺服器缺少 ffmpeg")
    return found


def _decode_upload(raw: bytes, suffix: str) -> Path:
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="檔案太大，請小於 12MB")
    if len(raw) < 200:
        raise HTTPException(status_code=400, detail="檔案太短")
    tmp_in = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    tmp_in.write(raw)
    tmp_in.close()
    wav_path = Path(tempfile.mkstemp(suffix=".wav")[1])
    try:
        subprocess.run(
            [_ffmpeg(), "-y", "-i", tmp_in.name, "-ac", "1", "-ar", "48000", str(wav_path)],
            check=True,
            capture_output=True,
            timeout=40,
        )
    except Exception:
        Path(tmp_in.name).unlink(missing_ok=True)
        wav_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="無法解碼這個音檔")
    Path(tmp_in.name).unlink(missing_ok=True)
    try:
        import soundfile as sf

        info = sf.info(str(wav_path))
        if info.duration > MAX_DURATION_SEC:
            wav_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail="音檔超過 30 秒，請改用較短片段")
        if info.duration < 0.3:
            wav_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail="音檔太短")
    except HTTPException:
        raise
    except Exception:
        wav_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="無法讀取解碼後的音檔")
    return wav_path


def _save_analyzed(meta: dict, slot: str, role: str, wav_path: Path, label: str) -> dict:
    filename = sound_filename(slot, role)
    sounds_dir = store.sounds_dir(meta["id"])
    final_path = sounds_dir / filename
    shutil.copy2(wav_path, final_path)
    content_sha = hashlib.sha256(final_path.read_bytes()).hexdigest()
    entry = {
        "slot": slot,
        "filename": filename,
        "label": label[:40],
        "role": role,
        "version": int(meta.get("layers_version") or 0) + 1,
        "source": "review-upload",
        "content_sha256": content_sha,
    }
    analyzed = analyze_sound_entry(meta["id"], entry)
    entry.update(
        {
            k: analyzed.get(k)
            for k in (
                "analysis",
                "analysis_version",
                "usable",
                "status",
                "skip_reason",
                "clip_start",
                "clip_end",
            )
        }
    )
    duplicate = next(
        (
            s
            for s in (meta.get("sounds") or [])
            if isinstance(s, dict)
            and s.get("content_sha256") == content_sha
            and (s.get("role") or None) != role
            and s.get("usable")
        ),
        None,
    )
    if duplicate and entry.get("usable"):
        entry["usable"] = False
        entry["status"] = "skipped"
        entry["skip_reason"] = "同一段錄音已用在另一軌，避免重複疊放"
        analysis = entry.get("analysis") if isinstance(entry.get("analysis"), dict) else {}
        analysis["usable"] = False
        analysis["reason"] = entry["skip_reason"]
        entry["analysis"] = analysis
    replace_sound_entry(meta, entry)
    bump_layers_version(meta)
    remix_existing_outputs(meta)
    store.save_meta(meta["id"], meta)
    return entry


def _public_sound(entry: dict) -> dict:
    analysis = entry.get("analysis") if isinstance(entry.get("analysis"), dict) else {}
    return {
        "slot": entry.get("slot"),
        "role": entry.get("role"),
        "filename": entry.get("filename"),
        "label": entry.get("label"),
        "usable": entry.get("usable"),
        "status": entry.get("status"),
        "skip_reason": entry.get("skip_reason") or "",
        "clip_start": entry.get("clip_start"),
        "clip_end": entry.get("clip_end"),
        "events": analysis.get("events"),
        "notes": analysis.get("notes"),
        "speech": analysis.get("speech"),
        "texture": analysis.get("texture"),
        "source_kind": analysis.get("source_kind"),
        "sample_rate": analysis.get("sample_rate") or analysis.get("sr"),
        "duration": analysis.get("duration"),
        "content_sha256": entry.get("content_sha256"),
    }


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    blocked_prefixes = ("/admin", "/web", "/lm", "/v1", "/docs", "/redoc", "/openapi")
    if path.startswith(blocked_prefixes) or path.startswith("/api/admin"):
        return JSONResponse({"detail": "此通道不提供這個入口"}, status_code=404)
    if _expired() and path not in ("/", "/review.css", "/review.js"):
        return JSONResponse({"detail": "驗收通道已到期"}, status_code=410)
    return await call_next(request)


@app.get("/", response_class=HTMLResponse)
def review_home():
    page = STATIC_DIR / "index.html"
    return HTMLResponse(page.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


@app.post("/api/review/login")
def review_login(body: LoginBody, request: Request, response: Response):
    _check_rate(request, limit=12)
    if _expired():
        raise HTTPException(status_code=410, detail="驗收通道已到期")
    if not ACCESS_CODE or not hmac.compare_digest(body.code.strip(), ACCESS_CODE):
        raise HTTPException(status_code=401, detail="驗證碼不正確")
    cookie = _issue_session()
    forwarded = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
    response = JSONResponse({"ok": True, "expires_at": EXPIRES_AT})
    response.set_cookie(
        "review_session",
        cookie,
        httponly=True,
        secure=forwarded == "https",
        samesite="lax",
        max_age=2 * 3600,
    )
    return response


@app.post("/api/review/logout")
def review_logout(response: Response):
    response = JSONResponse({"ok": True})
    response.delete_cookie("review_session")
    return response


@app.get("/api/review/session")
def review_session(request: Request):
    _require_session(request)
    meta = _journey()
    return {
        "ok": True,
        "expires_at": EXPIRES_AT,
        "journey": {
            "sounds": [_public_sound(s) for s in (meta.get("sounds") or []) if isinstance(s, dict)],
            "layer_status": meta.get("layer_status"),
            "layer_mix": mix_settings(meta),
            "layer_mix_report": meta.get("layer_mix_report"),
            "final_file": bool(meta.get("final_file")),
        },
        "samples": [
            {"id": name, "label": name, "available": (SAMPLES_DIR / f"{name}.wav").exists()}
            for name in SAMPLE_NAMES
        ],
        "limits": {"max_bytes": MAX_UPLOAD_BYTES, "max_duration_sec": MAX_DURATION_SEC, "formats": ["wav", "mp3"]},
    }


@app.post("/api/review/load-sample")
def load_sample(body: LoadSampleBody, request: Request):
    _require_session(request)
    _check_rate(request)
    sample = (body.sample or "").strip()
    role = (body.role or "").strip().lower()
    slot = (body.slot or "sound1").strip()
    if sample not in SAMPLE_NAMES:
        raise HTTPException(status_code=400, detail="沒有這個測試素材")
    if role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="role 只能是 melody 或 rhythm")
    if not SAFE_SLOT.match(slot):
        raise HTTPException(status_code=400, detail="slot 不合法")
    src = SAMPLES_DIR / f"{sample}.wav"
    if not src.exists():
        raise HTTPException(status_code=404, detail="測試素材尚未放上")
    wav_path = _decode_upload(src.read_bytes(), ".wav")
    try:
        meta = _journey()
        entry = _save_analyzed(meta, slot, role, wav_path, f"{sample}・{role}")
    finally:
        wav_path.unlink(missing_ok=True)
    return {"ok": True, "sound": _public_sound(entry), "sounds": [_public_sound(s) for s in meta.get("sounds") or []]}


@app.post("/api/review/upload")
async def review_upload(
    request: Request,
    file: UploadFile = File(...),
    slot: str = Form("sound1"),
    role: str = Form(...),
):
    _require_session(request)
    _check_rate(request)
    role_val = (role or "").strip().lower()
    if role_val not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="role 只能是 melody 或 rhythm")
    if not SAFE_SLOT.match(slot):
        raise HTTPException(status_code=400, detail="slot 不合法")
    name = (file.filename or "upload.wav").lower()
    suffix = Path(name).suffix
    if suffix not in (".wav", ".mp3"):
        raise HTTPException(status_code=400, detail="只接受 WAV 或 MP3")
    raw = await file.read()
    wav_path = _decode_upload(raw, suffix)
    try:
        meta = _journey()
        entry = _save_analyzed(meta, slot, role_val, wav_path, f"上傳・{role_val}")
    finally:
        wav_path.unlink(missing_ok=True)
    return {"ok": True, "sound": _public_sound(entry), "sounds": [_public_sound(s) for s in meta.get("sounds") or []]}


@app.get("/api/review/sounds/{filename}")
def review_sound(filename: str, request: Request):
    _require_session(request)
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=400, detail="檔名無效")
    path = store.sounds_dir(JOURNEY_ID) / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="找不到錄音")
    return FileResponse(path, media_type="audio/wav", filename=filename)


@app.get("/api/review/sounds/{filename}/extract")
def review_extract(filename: str, request: Request):
    _require_session(request)
    meta = _journey()
    entry = next((s for s in (meta.get("sounds") or []) if s.get("filename") == filename), None)
    if not entry:
        raise HTTPException(status_code=404, detail="找不到錄音")
    src = store.sounds_dir(JOURNEY_ID) / filename
    if not src.exists():
        raise HTTPException(status_code=404, detail="找不到錄音")
    start = entry.get("clip_start")
    end = entry.get("clip_end")
    if start is None or end is None:
        raise HTTPException(status_code=409, detail=entry.get("skip_reason") or "這段沒有可試聽的擷取結果")
    import soundfile as sf

    audio, sr = load_mono(str(src))
    clip = extract_clip(audio, sr, float(start), float(end))
    extract_path = store.sounds_dir(JOURNEY_ID) / f"extract-{filename}"
    sf.write(str(extract_path), clip, sr)
    return FileResponse(extract_path, media_type="audio/wav", filename=f"extract-{filename}")


@app.post("/api/review/sounds/{slot}/skip")
def review_skip(slot: str, request: Request, role: str):
    _require_session(request)
    role_val = (role or "").strip().lower()
    if role_val not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="請指定旋律或節奏")
    meta = _journey()
    entry = skip_sound_role(meta, slot, role_val)
    if not entry:
        raise HTTPException(status_code=404, detail="找不到這軌錄音")
    remix_existing_outputs(meta)
    store.save_meta(meta["id"], meta)
    return {"ok": True, "sound": _public_sound(entry), "sounds": [_public_sound(s) for s in meta.get("sounds") or []]}


@app.delete("/api/review/sounds/{slot}")
def review_delete(slot: str, request: Request, role: Optional[str] = None):
    _require_session(request)
    role_val = (role or "").strip().lower() or None
    if role_val and role_val not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="role 只能是 melody 或 rhythm")
    meta = _journey()
    keep = []
    for s in meta.get("sounds") or []:
        same_slot = s.get("slot") == slot
        same_role = (not role_val) or ((s.get("role") or None) == role_val)
        if same_slot and same_role:
            try:
                (store.sounds_dir(JOURNEY_ID) / s["filename"]).unlink(missing_ok=True)
            except Exception:
                pass
        else:
            keep.append(s)
    meta["sounds"] = keep
    bump_layers_version(meta)
    remix_existing_outputs(meta)
    store.save_meta(meta["id"], meta)
    return {"ok": True, "sounds": [_public_sound(s) for s in keep]}


@app.post("/api/review/remix")
def review_remix(body: MixBody, request: Request):
    _require_session(request)
    if body.rhythm_layout not in ("intro", "background", "phrases"):
        raise HTTPException(status_code=400, detail="rhythm_layout 只能是 intro、background 或 phrases")
    meta = _journey()
    meta["layer_mix"] = {
        "enabled": True,
        "rhythm_gain": float(body.rhythm_gain),
        "melody_gain": float(body.melody_gain),
        "rhythm_mute": bool(body.rhythm_mute),
        "melody_mute": bool(body.melody_mute),
        "rhythm_layout": body.rhythm_layout,
    }
    bump_layers_version(meta)
    remix_existing_outputs(meta)
    store.save_meta(meta["id"], meta)
    return {
        "ok": True,
        "mix": mix_settings(meta),
        "report": meta.get("layer_mix_report"),
        "status": meta.get("layer_status"),
    }


@app.get("/api/review/audio/{kind}")
def review_audio(kind: str, request: Request):
    _require_session(request)
    mapping = {
        "base": "final.base.mp3",
        "final": "final.mp3",
        "intro": "compare-intro.mp3",
        "background": "compare-background.mp3",
    }
    name = mapping.get(kind)
    if not name:
        raise HTTPException(status_code=404, detail="無此音檔")
    path = store.output_dir(JOURNEY_ID) / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="音檔尚未準備好")
    return FileResponse(path, media_type="audio/mpeg", filename=name)


@app.post("/api/review/prepare-compare")
def prepare_compare(request: Request):
    """用目前素材產出片頭版與片頭＋中段版，不改正式預設。"""
    _require_session(request)
    from app.audio.mix_layers import mix_layers_onto_base, write_mix_atomic
    from app.journey.layers import pick_role_material

    meta = _journey()
    out = store.output_dir(JOURNEY_ID)
    base = out / "final.base.mp3"
    if not base.exists():
        raise HTTPException(status_code=404, detail="乾淨底檔尚未準備好")
    rhythm_s = pick_role_material(meta, "rhythm")
    melody_s = pick_role_material(meta, "melody")
    rhythm = None
    melody = None
    if rhythm_s:
        rhythm = {
            "path": str(store.sounds_dir(JOURNEY_ID) / rhythm_s["filename"]),
            "analysis": {**(rhythm_s.get("analysis") or {}), "usable": rhythm_s.get("usable")},
        }
    if melody_s:
        melody = {
            "path": str(store.sounds_dir(JOURNEY_ID) / melody_s["filename"]),
            "analysis": {**(melody_s.get("analysis") or {}), "usable": melody_s.get("usable")},
        }
    reports = {}
    for layout, filename in (("intro", "compare-intro.mp3"), ("background", "compare-background.mp3")):
        settings = {
            "enabled": True,
            "rhythm_gain": 0.26,
            "melody_gain": 0.16,
            "rhythm_mute": False,
            "melody_mute": False,
            "rhythm_layout": layout,
        }
        mix, sr, report = mix_layers_onto_base(
            base,
            rhythm=rhythm,
            melody=melody,
            song_bpm=meta.get("bpm") or 74,
            song_key=meta.get("key") or "A",
            settings=settings,
        )
        write_mix_atomic(mix, sr, out / filename)
        reports[layout] = report
    meta["review_compare"] = reports
    store.save_meta(meta["id"], meta)
    return {"ok": True, "reports": reports}


if STATIC_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(STATIC_DIR)), name="review_assets")
