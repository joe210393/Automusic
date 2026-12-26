"""遊客旅程 API：/api/journey/* 、/api/destinations 、/s/{slug}"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Body, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.content.loader import list_destinations, load_destination, resolve_engine_style, split_keywords
from app.journey import game_flow
from app.journey import music_queue
from app.journey import store
from app.journey import service
from app.journey.layers import (
    VALID_ROLES,
    analyze_sound_entry,
    bump_layers_version,
    find_sound,
    remix_existing_outputs,
    replace_sound_entry,
    restore_base_outputs,
    skip_sound_role,
    sound_filename,
)
from app.audio.mix_layers import mix_settings
from app.ops import accounts as ops_accounts

router = APIRouter(tags=["journey"])

SAFE_SLOT = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _assert_sound_upload(filename: str, content: bytes) -> None:
    """檢查收音上傳的格式與時長。授權已由旅程擁有者檢查處理。"""
    import subprocess
    import tempfile

    name = (filename or "").lower()
    suffix = Path(name).suffix
    wav = content[:4] == b"RIFF" and content[8:12] == b"WAVE"
    mp3 = content[:3] == b"ID3" or (len(content) > 2 and content[0] == 0xFF and (content[1] & 0xE0) == 0xE0)
    if suffix not in (".wav", ".mp3") and not (wav or mp3):
        raise HTTPException(status_code=400, detail="只接受 WAV 或 MP3")
    if suffix == ".wav" and not wav:
        raise HTTPException(status_code=400, detail="這個 WAV 無法讀取")
    if suffix == ".mp3" and not mp3:
        raise HTTPException(status_code=400, detail="這個 MP3 無法讀取")
    probe_suffix = ".mp3" if (suffix == ".mp3" or (mp3 and not wav)) else ".wav"
    tmp = tempfile.NamedTemporaryFile(suffix=probe_suffix, delete=False)
    try:
        tmp.write(content)
        tmp.close()
        probed = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                tmp.name,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
        duration = float((probed.stdout or "0").strip() or 0)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="無法讀取這個音檔的時長")
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    if duration <= 0 or duration > 30:
        raise HTTPException(status_code=400, detail="錄音限 30 秒內")

# 避免同一旅程重複開工；Zeabur 閘道對長連線常 60s 左右 502，故 finalize 改非同步
_finalize_lock = threading.Lock()
_finalize_inflight: set[str] = set()


def _finalize_key(journey_id: str, kind: str) -> str:
    return f"{kind}:{journey_id}"


def _spawn_finalize(journey_id: str, kind: str, account_id: Optional[str], worker) -> None:
    key = _finalize_key(journey_id, kind)
    with _finalize_lock:
        if key in _finalize_inflight:
            return
        _finalize_inflight.add(key)

    def _run() -> None:
        try:
            worker()
        finally:
            with _finalize_lock:
                _finalize_inflight.discard(key)

    threading.Thread(target=_run, name=f"finalize-{kind}-{journey_id}", daemon=True).start()


class StoryBody(BaseModel):
    nickname: str = ""
    recipient: Optional[str] = None
    feelings: Optional[List[str]] = None
    keywords: List[str] = Field(default_factory=list)
    """使用者提供的作詞關鍵字（非系統預設）。"""
    companions: str = ""
    feeling: str = ""
    memory: str = ""
    place: str = ""
    route_id: Optional[str] = None


class MoodBody(BaseModel):
    mood_id: str


class SingerBody(BaseModel):
    singer_id: str


class ConsentBody(BaseModel):
    accepted: bool = True


class CreateBody(BaseModel):
    destination: str = "suao"
    game_flow: bool = False
    simple_flow: bool = False
    nickname: str = ""


class NicknameBody(BaseModel):
    nickname: str = Field(..., max_length=40)


class ConfirmLyricsBody(BaseModel):
    lyrics: dict


class AccountEmailBody(BaseModel):
    email: str
    display_name: str = ""


class PayStubBody(BaseModel):
    """開發用付費旗標（之後接金流 webhook）。"""
    paid: bool = True


class TitleBody(BaseModel):
    title: str


class PickFinalBody(BaseModel):
    choice: str = Field(..., description="candidate id：a / b，或 0 / 1")


class LayerMixBody(BaseModel):
    enabled: Optional[bool] = None
    rhythm_gain: Optional[float] = None
    melody_gain: Optional[float] = None
    rhythm_mute: Optional[bool] = None
    melody_mute: Optional[bool] = None
    rhythm_layout: Optional[str] = None


def _meta_or_404(journey_id: str) -> dict:
    try:
        return store.load_meta(journey_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="找不到這趟旅程")


LOGIN_REQUIRED = "請先註冊或登入，才能使用旅行作曲"


def _account_from_token(token: Optional[str]):
    if not token:
        return None
    return ops_accounts.get_by_token(token)


def _require_journey_owner(meta: dict, token: Optional[str]):
    acc = _account_from_token(token)
    if not acc:
        raise HTTPException(status_code=401, detail=LOGIN_REQUIRED)
    if meta.get("account_id") and meta.get("account_id") != acc["id"]:
        raise HTTPException(status_code=403, detail="這不是你的旅程")
    if not meta.get("account_id"):
        meta["account_id"] = acc["id"]
        store.save_meta(meta["id"], meta)
    return acc


def _friendly(err: Exception) -> str:
    from app.bridge.common import BridgeError

    if isinstance(err, BridgeError):
        return str(err)
    msg = str(err) or "製作暫時無法完成"
    low = msg.lower()
    if any(
        k in low
        for k in (
            "ngrok",
            "timeout",
            "connection",
            "fluidsynth",
            "soundfont",
            "bad gateway",
            "502",
            "gateway",
        )
    ):
        return "製作服務暫時繁忙，請稍後再試"
    return msg


def _finalize_result_payload(meta: dict) -> dict:
    jid = meta["id"]
    return {
        "ok": True,
        "status": meta.get("status"),
        "final_url": f"/api/journey/{jid}/audio/final" if meta.get("final_file") else None,
        "final_voice_url": (
            f"/api/journey/{jid}/audio/final-voice"
            if meta.get("final_voice_file")
            else None
        ),
        "share_path": f"/s/{meta['slug']}" if meta.get("slug") else None,
        "slug": meta.get("slug"),
        "lyrics": meta.get("lyrics"),
        "ai_singer_id": meta.get("ai_singer_id"),
        "ai_singer_label": meta.get("ai_singer_label"),
        "error": meta.get("error"),
    }


# ---------- 內容包 ----------

@router.get("/api/destinations")
def api_destinations():
    return {"destinations": list_destinations()}


@router.get("/api/destinations/{dest_id}")
def api_destination(dest_id: str):
    data = load_destination(dest_id)
    if not data or not data.get("enabled", True):
        raise HTTPException(status_code=404, detail="目的地尚未開放")
    return data


# ---------- 旅程 ----------

@router.post("/api/journey")
def create_journey(
    body: CreateBody = Body(default_factory=CreateBody),
    x_account_token: Optional[str] = Header(None),
):
    payload = body
    dest = load_destination(payload.destination)
    if not dest or not dest.get("enabled", True):
        raise HTTPException(status_code=400, detail="目的地尚未開放")
    acc = _account_from_token(x_account_token)
    if not acc:
        raise HTTPException(status_code=401, detail=LOGIN_REQUIRED)
    nickname = payload.nickname.strip()[:40]
    if payload.simple_flow and not nickname:
        raise HTTPException(400, "請輸入你的名字或暱稱")
    meta = store.create_journey(destination=payload.destination, account_id=acc["id"])
    if payload.game_flow or payload.simple_flow:
        meta["game_flow"] = True
        if payload.simple_flow:
            routes = dest.get("routes") or []
            meta.update({
                "simple_flow": True,
                "nickname": nickname,
                "route_id": routes[0]["id"] if routes else None,
                "status": "collecting",
                "feelings": [],
            })
        store.save_meta(meta["id"], meta)
    return meta


@router.post("/api/journey/{journey_id}/nickname")
def save_nickname(
    journey_id: str,
    body: NicknameBody,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    game_flow.editable(meta)
    nickname = body.nickname.strip()
    if not nickname:
        raise HTTPException(400, "請輸入你的名字或暱稱")
    meta["nickname"] = nickname
    if not meta.get("route_id"):
        dest = load_destination(meta.get("destination") or "suao") or {}
        routes = dest.get("routes") or []
        if routes:
            meta["route_id"] = routes[0]["id"]
        if meta.get("status") in ("created", "route"):
            meta["status"] = "collecting"
    store.save_meta(journey_id, meta)
    return {"ok": True, "meta": meta}


@router.get("/api/journey/{journey_id}")
def get_journey(
    journey_id: str,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    if meta.get("status") != "finalizing":
        return meta
    if music_queue.contains(journey_id):
        return {**meta, "queue": music_queue.status(journey_id)}
    busy_voice = _finalize_key(journey_id, "voice") in _finalize_inflight
    queued_at = float(meta.get("finalize_queued_at") or 0)
    if not busy_voice and time.time() - queued_at > 15:
        # 伺服器重啟會清掉記憶體裡的排隊，這趟不會再被做，改成可重按
        meta["status"] = "error"
        meta["error"] = "製作中斷了，請再按一次「製作 AI 唱歌版」"
        store.save_meta(journey_id, meta)
    return meta


@router.get("/api/journey/{journey_id}/library")
def journey_library_detail(
    journey_id: str,
    x_account_token: Optional[str] = Header(None),
):
    """使用者後台：單趟旅程詳情（錄音／歌詞／成品／封面）。"""
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    return store.account_journey_detail(meta)


@router.patch("/api/journey/{journey_id}/title")
def rename_journey(
    journey_id: str,
    body: TitleBody,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    title = (body.title or "").strip()[:40]
    if not title:
        raise HTTPException(status_code=400, detail="請填寫旅程名稱")
    meta["title"] = title
    store.save_meta(journey_id, meta)
    return {"ok": True, "title": title, "journey": store.account_journey_detail(meta)}


@router.post("/api/journey/{journey_id}/cover")
async def upload_cover(
    journey_id: str,
    file: UploadFile = File(...),
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    raw = await file.read()
    if len(raw) < 64:
        raise HTTPException(status_code=400, detail="圖片太小")
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="圖片請小於 5MB")
    name = (file.filename or "cover.jpg").lower()
    ext = Path(name).suffix
    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        # sniff
        if raw[:3] == b"\xff\xd8\xff":
            ext = ".jpg"
        elif raw[:8] == b"\x89PNG\r\n\x1a\n":
            ext = ".png"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            ext = ".webp"
        else:
            raise HTTPException(status_code=400, detail="僅支援 JPG／PNG／WebP")
    filename = f"cover{ext}"
    path = store.cover_dir(journey_id) / filename
    # 清掉舊封面
    for old in store.cover_dir(journey_id).glob("cover.*"):
        if old.name != filename:
            old.unlink(missing_ok=True)
    path.write_bytes(raw)
    meta["cover_file"] = filename  # 使用者自訂，覆蓋預設庫
    store.save_meta(journey_id, meta)
    detail = store.account_journey_detail(meta)
    return {
        "ok": True,
        "cover_url": detail.get("cover_url"),
        "cover_custom": True,
        "journey": detail,
    }


@router.get("/api/journey/{journey_id}/cover")
def get_cover(
    journey_id: str,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    ref = store.resolve_cover_ref(meta)
    # 預設庫封面可公開；自訂封面需擁有者或已公開分享
    if ref.startswith(store.STOCK_COVER_PREFIX):
        name = ref[len(store.STOCK_COVER_PREFIX):]
        path = store.stock_covers_dir() / name
        if not path.exists():
            raise HTTPException(status_code=404, detail="預設封面不存在")
        media = "image/webp" if path.suffix.lower() == ".webp" else "image/png"
        return FileResponse(path, media_type=media, filename=name)

    if not meta.get("share_public"):
        _require_journey_owner(meta, x_account_token)
    path = store.cover_dir(journey_id) / ref
    if not path.exists():
        raise HTTPException(status_code=404, detail="封面不存在")
    media = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media, filename=ref)


@router.get("/api/journey/{journey_id}/sounds/{filename}")
def get_journey_sound(
    journey_id: str,
    filename: str,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=400, detail="檔名無效")
    path = store.sounds_dir(journey_id) / filename
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="找不到錄音")
    media = "audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav"
    return FileResponse(path, media_type=media, filename=filename)


@router.get("/api/journey/{journey_id}/sounds/{filename}/extract")
def get_journey_sound_extract(
    journey_id: str,
    filename: str,
    x_account_token: Optional[str] = Header(None),
):
    """只回傳擷取後的短句，不公開整段原檔給分享頁。"""
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=400, detail="檔名無效")
    entry = next((s for s in (meta.get("sounds") or []) if s.get("filename") == filename), None)
    if not entry:
        raise HTTPException(status_code=404, detail="找不到錄音")
    src = store.sounds_dir(journey_id) / filename
    if not src.exists():
        raise HTTPException(status_code=404, detail="找不到錄音")
    start = entry.get("clip_start")
    end = entry.get("clip_end")
    if start is None or end is None or not entry.get("usable"):
        raise HTTPException(status_code=409, detail=entry.get("skip_reason") or "這段沒有可試聽的擷取結果")
    from app.audio.recording_layers import extract_clip, load_mono
    import soundfile as sf
    import tempfile

    audio, sr = load_mono(str(src))
    clip = extract_clip(audio, sr, float(start), float(end))
    extract_path = store.sounds_dir(journey_id) / f"extract-{filename}"
    sf.write(str(extract_path), clip, sr)
    return FileResponse(extract_path, media_type="audio/wav", filename=f"extract-{filename}")


@router.post("/api/journey/{journey_id}/route")
def set_route(journey_id: str, route_id: str = Form(...)):
    meta = _meta_or_404(journey_id)
    dest = load_destination(meta.get("destination") or "suao")
    routes = {r["id"]: r for r in (dest or {}).get("routes", [])}
    if route_id not in routes:
        raise HTTPException(status_code=400, detail="路線不存在")
    if meta.get("route_id") and meta.get("route_id") != route_id:
        bump_layers_version(meta)
    meta["route_id"] = route_id
    meta["status"] = "route"
    store.save_meta(journey_id, meta)
    return {"ok": True, "route": routes[route_id], "meta": meta}


@router.post("/api/journey/{journey_id}/sounds")
async def upload_sound(
    journey_id: str,
    file: UploadFile = File(...),
    slot: str = Form("sound"),
    role: Optional[str] = Form(None),
    label: Optional[str] = Form(None),
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    if not SAFE_SLOT.match(slot):
        raise HTTPException(status_code=400, detail="slot 不合法")
    role_val = (role or "").strip().lower() or None
    if role_val and role_val not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="role 只能是 melody 或 rhythm")
    content = await file.read()
    if len(content) < 2000:
        raise HTTPException(status_code=400, detail="錄音太短，請再試一次")
    if len(content) > 12 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="檔案太大，請小於 12MB")
    _assert_sound_upload(file.filename or "", content)

    filename = sound_filename(slot, role_val)
    sounds_dir = store.sounds_dir(journey_id)
    tmp_path = sounds_dir / f".{filename}.uploading"
    final_path = sounds_dir / filename
    tmp_path.write_bytes(content)

    entry = {
        "slot": slot,
        "filename": filename,
        "label": (label or slot)[:40],
        "role": role_val,
        "version": int(meta.get("layers_version") or 0) + 1,
        "source": "tourist-upload",
    }
    if role_val:
        from fastapi.concurrency import run_in_threadpool

        analyzed = await run_in_threadpool(
            analyze_sound_entry, journey_id, {**entry, "filename": tmp_path.name}
        )
        entry.update({k: analyzed.get(k) for k in ("analysis", "analysis_version", "usable", "status", "skip_reason", "clip_start", "clip_end")})

    # 上傳成功才替換舊檔；失敗則保留舊檔與舊分析
    os_replace = __import__("os").replace
    try:
        os_replace(tmp_path, final_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail="錄音保存失敗，已保留上一版")
    old = find_sound(meta, slot, role_val)
    if old and old.get("filename") and old.get("filename") != filename:
        try:
            (sounds_dir / old["filename"]).unlink(missing_ok=True)
        except Exception:
            pass
    replace_sound_entry(meta, entry)
    bump_layers_version(meta)
    if meta.get("final_file") or meta.get("preview_file") or meta.get("final_voice_file") or meta.get("final_candidates"):
        remix_existing_outputs(meta)
    meta["status"] = meta.get("status") if meta.get("status") in ("done", "preview", "choosing") else "collecting"
    store.save_meta(journey_id, meta)
    return {"ok": True, "sounds": meta.get("sounds") or [], "sound": entry}


@router.delete("/api/journey/{journey_id}/sounds/{slot}")
def delete_sound(
    journey_id: str,
    slot: str,
    role: Optional[str] = None,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    role_val = (role or "").strip().lower() or None
    if role_val and role_val not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="role 只能是 melody 或 rhythm")
    sounds = meta.get("sounds", [])
    keep = []
    for s in sounds:
        same_slot = s.get("slot") == slot
        same_role = (not role_val) or ((s.get("role") or None) == role_val)
        if same_slot and same_role:
            try:
                (store.sounds_dir(journey_id) / s["filename"]).unlink(missing_ok=True)
            except Exception:
                pass
        else:
            keep.append(s)
    meta["sounds"] = keep
    bump_layers_version(meta)
    if meta.get("final_file") or meta.get("preview_file") or meta.get("final_voice_file") or meta.get("final_candidates"):
        remix_existing_outputs(meta)
    store.save_meta(journey_id, meta)
    return {"ok": True, "sounds": keep}


@router.post("/api/journey/{journey_id}/sounds/{slot}/skip")
def skip_sound(
    journey_id: str,
    slot: str,
    role: Optional[str] = None,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    role_val = (role or "").strip().lower() or None
    if not role_val or role_val not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="請指定要略過的旋律或節奏")
    entry = skip_sound_role(meta, slot, role_val)
    if not entry:
        raise HTTPException(status_code=404, detail="找不到這軌錄音")
    if meta.get("final_file") or meta.get("preview_file") or meta.get("final_voice_file") or meta.get("final_candidates"):
        remix_existing_outputs(meta)
    store.save_meta(journey_id, meta)
    return {"ok": True, "sounds": meta.get("sounds") or [], "sound": entry}


@router.post("/api/journey/{journey_id}/layers/restore")
def restore_journey_layers(
    journey_id: str,
    x_account_token: Optional[str] = Header(None),
):
    """只還原這一趟旅程的對外成品到底檔，不批次處理其他旅程。"""
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    restore_base_outputs(meta)
    store.save_meta(journey_id, meta)
    return {"ok": True, "restored": True, "journey_id": journey_id}


@router.post("/api/journey/{journey_id}/layers/remix")
def remix_journey_layers(
    journey_id: str,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    remix_existing_outputs(meta)
    store.save_meta(journey_id, meta)
    return {"ok": True, "layer_status": meta.get("layer_status"), "report": meta.get("layer_mix_report")}


@router.post("/api/journey/{journey_id}/layers/settings")
def update_layer_settings(
    journey_id: str,
    body: LayerMixBody,
    x_account_token: Optional[str] = Header(None),
):
    """只改混音設定並重混，不重新生成歌曲。"""
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    current = mix_settings(meta)
    incoming = body.model_dump(exclude_none=True) if hasattr(body, "model_dump") else body.dict(exclude_none=True)
    if "rhythm_layout" in incoming and incoming["rhythm_layout"] not in ("intro", "background", "phrases"):
        raise HTTPException(status_code=400, detail="rhythm_layout 只能是 intro、background 或 phrases")
    current.update(incoming)
    meta["layer_mix"] = current
    bump_layers_version(meta)
    remix_existing_outputs(meta)
    store.save_meta(journey_id, meta)
    return {"ok": True, "mix": mix_settings(meta), "report": meta.get("layer_mix_report")}


@router.post("/api/journey/{journey_id}/story")
def save_story(journey_id: str, body: StoryBody):
    meta = _meta_or_404(journey_id)
    keywords: List[str] = []
    for k in body.keywords or []:
        s = str(k or "").strip()
        if s and s not in keywords:
            keywords.append(s[:24])
    # 也接受把關鍵字打成一個字串欄位的舊客戶端
    if not keywords and body.place:
        keywords = split_keywords(body.place)[:6]
    previous_story = {k: meta.get(k) for k in ("keywords", "companions", "feeling", "memory", "place", "recipient", "route_id")}
    if body.feelings is not None:
        feelings = list(dict.fromkeys(body.feelings))
        allowed = ("開心", "幸福", "感動", "想念", "放鬆", "充滿希望")
        if any(f not in allowed for f in feelings):
            raise HTTPException(400, "請選擇有效的心情")
        previous_story["feelings"] = meta.get("feelings") or []
        meta["feelings"] = feelings
    if meta.get("simple_flow") and not game_flow.has_usable_sound(meta):
        raise HTTPException(400, "請至少成功保存一種可用的聲音，才能繼續創作。")
    if meta.get("game_flow") or body.recipient is not None:
        meta["recipient"] = (body.recipient or "").strip()[:40]
    meta["nickname"] = (body.nickname or "")[:40]
    meta["keywords"] = keywords[:6]
    meta["companions"] = (body.companions or "")[:40]
    meta["feeling"] = (body.feeling or "")[:40]
    meta["memory"] = (body.memory or "")[:120]
    meta["place"] = (body.place or "")[:40]
    if body.route_id:
        meta["route_id"] = body.route_id
    if meta.get("game_flow"):
        if any((previous_story.get(k) or "") != (meta.get(k) or "") for k in previous_story):
            game_flow.invalidate(meta, stale=True)
    # 沒填關鍵字時先不取歌名，等 AI 寫完詞再用歌詞的歌名
    elif keywords and not str(meta.get("title") or "").strip():
        nick = meta["nickname"] or "旅人"
        meta["title"] = f"{nick}的{keywords[0]}"[:40]
    meta["status"] = "story"
    store.save_meta(journey_id, meta)
    return {"ok": True, "meta": meta}


@router.post("/api/journey/{journey_id}/mood")
def save_mood(journey_id: str, body: MoodBody):
    meta = _meta_or_404(journey_id)
    dest = load_destination(meta.get("destination") or "suao")
    if not dest:
        raise HTTPException(status_code=400, detail="目的地無效")
    moods = {m["id"]: m for m in dest.get("moodStyles", [])}
    if body.mood_id not in moods:
        raise HTTPException(status_code=400, detail="請選擇一種感覺")
    if meta.get("game_flow") and meta.get("mood_id") != body.mood_id:
        game_flow.invalidate(meta, stale=True)
    meta["mood_id"] = body.mood_id
    meta["engine_style"] = resolve_engine_style(dest, body.mood_id)
    meta["status"] = "style"
    store.save_meta(journey_id, meta)
    return {"ok": True, "engine_style": meta["engine_style"], "meta": meta}


@router.post("/api/journey/{journey_id}/compose")
def compose_journey(journey_id: str):
    current = _meta_or_404(journey_id)
    if current.get("game_flow"):
        if not current.get("sounds"):
            raise HTTPException(400, "請先收集至少一段旅行聲音")
        if current.get("simple_flow") and not game_flow.has_usable_sound(current):
            raise HTTPException(400, "請至少成功保存一種可用的聲音，才能繼續創作。")
        if not current.get("recipient"):
            raise HTTPException(400, "請選擇這首歌想送給誰")
        if not current.get("mood_id"):
            raise HTTPException(400, "請先選擇音樂風格")
        current["status"] = "composing"
        current["error"] = None
        game_flow.invalidate(current)
        store.save_meta(journey_id, current)
    try:
        meta = service.run_compose(journey_id)
        return {
            "ok": True,
            "status": meta["status"],
            "steps": meta.get("compose_steps"),
            "lyrics": meta.get("lyrics"),
            "preview_url": (
                f"/api/journey/{journey_id}/audio/preview" if meta.get("preview_file") else None
            ),
            "meta": meta,
        }
    except Exception as e:
        meta = store.load_meta(journey_id)
        meta["status"] = "error"
        meta["error"] = _friendly(e)
        store.save_meta(journey_id, meta)
        raise HTTPException(status_code=500, detail=_friendly(e))


@router.post("/api/journey/{journey_id}/preview/remake")
def remake_preview(journey_id: str):
    """同一旋律／歌詞，只重抽真實樂器伴奏。"""
    _meta_or_404(journey_id)
    try:
        meta = service.run_remake_preview(journey_id)
        return {
            "ok": True,
            "status": meta["status"],
            "preview_url": f"/api/journey/{journey_id}/audio/preview",
            "meta": meta,
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=_friendly(e))


@router.post("/api/journey/{journey_id}/lyrics/regenerate")
def regenerate_lyrics(journey_id: str):
    meta = _meta_or_404(journey_id)
    from app.bridge.common import BridgeError, client_enabled

    if client_enabled():
        from app.bridge.client import execute

        try:
            meta = execute(journey_id, "regenerate")
        except BridgeError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        return {"ok": True, "lyrics": meta["lyrics"]}
    dest = load_destination(meta.get("destination") or "suao")
    if not dest:
        raise HTTPException(status_code=400, detail="目的地無效")
    from app.content.loader import auto_keywords, story_to_keywords
    from app.journey.service import _generate_lyrics

    story = {
        "keywords": meta.get("keywords") or [],
        "place": meta.get("place") or "",
        "companions": meta.get("companions") or "",
        "feeling": meta.get("feeling") or "",
        "memory": meta.get("memory") or "",
    }
    keywords = game_flow.lyric_keywords(meta, story, dest)
    if meta.get("game_flow"):
        try:
            lyrics = game_flow.lyrics_for_journey(meta, keywords, meta.get("engine_style") or "pop")
        except Exception as e:
            raise HTTPException(503, _friendly(e)) from e
        if not game_flow.complete(lyrics) or lyrics.get("source") != "lm_studio":
            raise HTTPException(503, "本機 LM Studio 未能完成完整歌詞，請重試。")
    else:
        lyrics = _generate_lyrics(keywords, meta.get("engine_style") or "pop")
    llm_usage = lyrics.pop("llm_usage", None)
    meta["lyrics"] = lyrics
    if meta.get("game_flow"):
        game_flow.invalidate(meta)
        meta["lyrics_stale"] = False
        meta["title"] = str(lyrics["title"]).strip()[:40]
        meta["status"] = "preview"
        meta["error"] = None
    elif lyrics.get("title") and not str(meta.get("title") or "").strip():
        meta["title"] = str(lyrics["title"]).strip()[:40]
    if llm_usage:
        try:
            from app.ops import metering as ops_metering

            ops_metering.record_llm_usage(
                meta,
                journey_id=journey_id,
                kind="lyrics_regen",
                usage=llm_usage,
                model=llm_usage.get("model"),
                save=False,
            )
        except Exception as e:
            print(f"[journey] llm metering skip: {e}")
    store.save_meta(journey_id, meta)
    return {"ok": True, "lyrics": lyrics}


@router.post("/api/journey/{journey_id}/lyrics/confirm")
def confirm_lyrics(
    journey_id: str,
    body: ConfirmLyricsBody,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    if meta.get("status") == "composing":
        raise HTTPException(409, "歌詞仍在創作中，請稍候。")
    meta = game_flow.confirm(meta, body.lyrics)
    store.save_meta(journey_id, meta)
    return {"ok": True, "meta": meta}


@router.post("/api/journey/{journey_id}/voice-lines")
async def upload_voice_line(
    journey_id: str,
    file: UploadFile = File(...),
    section: str = Form(...),
    index: int = Form(...),
    text: str = Form(...),
):
    _meta_or_404(journey_id)
    if section not in ("verse", "chorus"):
        raise HTTPException(status_code=400, detail="section 無效")
    if not (0 <= index < 20):
        raise HTTPException(status_code=400, detail="index 超出範圍")
    content = await file.read()
    if len(content) < 2000:
        raise HTTPException(status_code=400, detail="錄音太短，請再試一次")
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="檔案太大")

    filename = f"{section}-{index:02d}.wav"
    (store.voiceprint_dir(journey_id) / filename).write_bytes(content)
    manifest = store.load_voiceprint_manifest(journey_id)
    manifest["lines"] = [
        l for l in manifest.get("lines", [])
        if not (l.get("section") == section and l.get("index") == index)
    ]
    manifest["lines"].append({
        "section": section,
        "index": index,
        "text": text.strip(),
        "filename": filename,
    })
    store.save_voiceprint_manifest(journey_id, manifest)
    meta = store.load_meta(journey_id)
    meta["status"] = "voicing"
    store.save_meta(journey_id, meta)
    return {"ok": True, "count": len(manifest["lines"]), "lines": manifest["lines"]}


@router.get("/api/journey/{journey_id}/voice-lines")
def voice_status(journey_id: str):
    _meta_or_404(journey_id)
    manifest = store.load_voiceprint_manifest(journey_id)
    lines = sorted(
        manifest.get("lines", []),
        key=lambda l: (0 if l.get("section") == "verse" else 1, l.get("index", 0)),
    )
    return {"count": len(lines), "lines": lines}


@router.get("/api/journey/{journey_id}/voice-lines/{filename}")
def get_voice_line_file(
    journey_id: str,
    filename: str,
    x_account_token: Optional[str] = Header(None),
):
    meta = _meta_or_404(journey_id)
    if meta.get("account_id"):
        _require_journey_owner(meta, x_account_token)
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=400, detail="檔名無效")
    if not filename.endswith(".wav"):
        raise HTTPException(status_code=400, detail="檔名無效")
    path = store.voiceprint_dir(journey_id) / filename
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="找不到這句錄音")
    return FileResponse(path, media_type="audio/wav", filename=filename)


@router.get("/api/singers")
def list_singers(gender: Optional[str] = None):
    from app.voice.singer_templates import list_templates

    if gender and gender not in ("female", "male"):
        raise HTTPException(status_code=400, detail="gender 無效")
    return {"singers": list_templates(gender)}


@router.post("/api/journey/{journey_id}/singer")
def set_singer(journey_id: str, body: SingerBody):
    from app.voice.singer_templates import get_template, is_valid_singer_id

    meta = _meta_or_404(journey_id)
    if meta.get("game_flow") and not game_flow.confirmed(meta):
        raise HTTPException(409, "請先閱讀並確認歌詞，再選擇歌手。")
    if not is_valid_singer_id(body.singer_id):
        raise HTTPException(status_code=400, detail="請選擇有效的 AI 歌手")
    tpl = get_template(body.singer_id)
    meta["ai_singer_id"] = body.singer_id
    meta["ai_singer_label"] = tpl.get("label")
    meta["status"] = "style"
    meta["finalize_progress"] = None
    store.save_meta(journey_id, meta)
    return {"ok": True, "singer": tpl, "meta": meta}


@router.post("/api/journey/{journey_id}/voiceprint/consent")
def voiceprint_consent(journey_id: str, body: ConsentBody):
    from app.util.timeutil import now_iso

    meta = _meta_or_404(journey_id)
    if not body.accepted:
        raise HTTPException(status_code=400, detail="需同意個資說明才能使用自己的聲音")
    if not meta.get("final_file"):
        raise HTTPException(status_code=400, detail="請先完成 AI 歌手版本")
    meta["voiceprint_consent"] = {
        "accepted": True,
        "at": now_iso(),
    }
    meta["status"] = "voicing"
    store.save_meta(journey_id, meta)
    return {"ok": True, "voiceprint_consent": meta["voiceprint_consent"]}


@router.post("/api/journey/{journey_id}/finalize")
def finalize_journey(
    journey_id: str,
    x_account_token: Optional[str] = Header(None),
):
    """
    非同步開工 AI 成品。立刻回 accepted，避免 Zeabur／ngrok 長連線 Bad Gateway。
    前端輪詢 GET /api/journey/{id}，直到 status=done 或 error。
    """
    meta = _meta_or_404(journey_id)
    if not _account_from_token(x_account_token):
        raise HTTPException(status_code=401, detail=LOGIN_REQUIRED)
    account_id = _require_journey_owner(meta, x_account_token)["id"]
    meta = store.load_meta(journey_id)

    if meta.get("status") == "done" and meta.get("final_file"):
        payload = _finalize_result_payload(meta)
        payload["accepted"] = True
        payload["quota"] = ops_accounts.check_finalize_quota(account_id)
        payload["final_candidates"] = meta.get("final_candidates")
        payload["final_choice"] = meta.get("final_choice")
        return payload

    if meta.get("status") == "choosing" and meta.get("final_candidates"):
        payload = _finalize_result_payload(meta)
        payload["accepted"] = True
        payload["status"] = "choosing"
        payload["final_candidates"] = meta.get("final_candidates")
        payload["final_choice"] = meta.get("final_choice")
        payload["quota"] = ops_accounts.check_finalize_quota(account_id)
        return payload

    quota = ops_accounts.check_finalize_quota(account_id)
    if not quota.get("allowed"):
        raise HTTPException(
            status_code=402,
            detail="本月成品次數已用完，升級後可繼續完成歌曲",
        )

    if meta.get("game_flow"):
        if meta.get("simple_flow") and not game_flow.has_usable_sound(meta):
            raise HTTPException(400, "請至少成功保存一種可用的聲音，才能繼續創作。")
        if not game_flow.confirmed(meta):
            raise HTTPException(409, "請先閱讀並確認歌詞，再選擇歌手。")
        from app.voice.singer_templates import is_valid_singer_id

        if not is_valid_singer_id(meta.get("ai_singer_id")):
            raise HTTPException(409, "請先選擇 AI 歌手")

    if music_queue.contains(journey_id):
        return {
            "ok": True,
            "accepted": True,
            "status": "finalizing",
            "finalize_progress": meta.get("finalize_progress"),
            "queue": music_queue.status(journey_id),
        }

    meta["status"] = "finalizing"
    meta["error"] = None
    meta["finalize_progress"] = {"pct": 4, "label": "排隊中"}
    meta["finalize_queued_at"] = time.time()
    store.save_meta(journey_id, meta)

    def _worker() -> None:
        try:
            done = service.run_finalize_ai(journey_id)
            ops_accounts.consume_finalize(
                account_id,
                journey_id=journey_id,
                meta=done,
                kind="ai_finalize",
            )
        except Exception as e:
            print(f"[journey] async finalize failed {journey_id}: {e}")
            try:
                m = store.load_meta(journey_id)
                m["status"] = "error"
                m["error"] = _friendly(e)
                store.save_meta(journey_id, m)
            except Exception as save_err:
                print(f"[journey] async finalize error save failed: {save_err}")

    music_queue.enqueue(journey_id, _worker)
    return {
        "ok": True,
        "accepted": True,
        "status": "finalizing",
        "finalize_progress": meta.get("finalize_progress"),
        "queue": music_queue.status(journey_id),
    }


@router.post("/api/journey/{journey_id}/pick-final")
def pick_final(
    journey_id: str,
    body: PickFinalBody,
    x_account_token: Optional[str] = Header(None),
):
    """從兩版候選中選定一首寫入 final.mp3（一次 finalize＝1 TOKEN，含兩版）。"""
    meta = _meta_or_404(journey_id)
    _require_journey_owner(meta, x_account_token)
    try:
        meta = service.pick_final_candidate(journey_id, body.choice)
    except Exception as e:
        raise HTTPException(status_code=400, detail=_friendly(e)) from e
    payload = _finalize_result_payload(meta)
    payload["final_candidates"] = meta.get("final_candidates")
    payload["final_choice"] = meta.get("final_choice")
    return payload


@router.post("/api/journey/{journey_id}/finalize/cancel")
def cancel_finalize(journey_id: str):
    """取消排隊（只限還沒開始做的）；不扣額度。"""
    meta = _meta_or_404(journey_id)
    if not music_queue.cancel(journey_id):
        if music_queue.contains(journey_id):
            raise HTTPException(status_code=409, detail="已經開始製作，無法取消，再等一下就好")
        raise HTTPException(status_code=400, detail="目前沒有在排隊")
    meta["status"] = "style"
    meta["error"] = None
    meta["finalize_progress"] = None
    store.save_meta(journey_id, meta)
    return {"ok": True, "status": meta["status"]}


@router.get("/api/music-queue")
def music_queue_status(local: int = 0):
    """遊客按製作前可看：前面有幾首、現在按下大約多久完成。"""
    info = music_queue.status()
    try:
        from app.ops.preflight import queue_summary
        from app.ops.perf_settings import get

        if not local and get().get("enabled"):
            shared = queue_summary()
            info = dict(info)
            running = max(shared["running"], int(info.get("running") or 0))
            waiting = max(shared["waiting"], int(info.get("waiting") or 0))
            total = max(shared["queued_total"], int(info.get("running") or 0) + int(info.get("waiting") or 0))
            info["shared_running"] = running
            info["shared_waiting"] = waiting
            info["shared_total"] = total
            info["shared_eta_new_sec"] = (
                shared["estimated_new_sec"] if total == shared["queued_total"]
                else round(shared["estimated_song_sec"] * (total + 1))
            )
    except Exception as e:
        print(f"[journey] shared queue skip: {e}")
    return info


_visitor_warm_lock = __import__("threading").Lock()
_visitor_warm_last = [0.0]


@router.post("/api/journey-prewarm")
def visitor_prewarm():
    """遊客填寫故事時預先熱機；只使用已載入的本機 Gemma。"""
    from app.bridge.common import client_enabled

    if client_enabled():
        from app.bridge.client import request

        try:
            r = request("POST", "/bridge/prewarm", timeout=(3, 5))
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        return {"ok": True, "skipped": "unavailable"}
    from app.ops.perf_settings import get

    if not get().get("visitor_prewarm"):
        return {"ok": True, "skipped": "disabled"}
    if not _visitor_warm_lock.acquire(blocking=False):
        return {"ok": True, "skipped": "running"}
    try:
        now = time.time()
        if now - _visitor_warm_last[0] < 180:
            return {"ok": True, "skipped": "recent"}
        from app.ops import preflight

        if preflight.busy_state()["busy"]:
            return {"ok": True, "skipped": "busy"}
        if not preflight.find_gemma(preflight.loaded_models()):
            return {"ok": True, "skipped": "not_loaded"}
        _visitor_warm_last[0] = now
    except Exception as e:
        _visitor_warm_lock.release()
        print(f"[journey] prewarm skip: {e}")
        return {"ok": True, "skipped": "unavailable"}

    def work():
        try:
            from app.ops import preflight

            if not preflight.busy_state()["busy"]:
                preflight.warm_gemma()
        except Exception as e:
            print(f"[journey] prewarm skip: {e}")
        finally:
            _visitor_warm_lock.release()

    __import__("threading").Thread(target=work, name="visitor-prewarm", daemon=True).start()
    return {"ok": True, "started": True}


@router.post("/api/journey/{journey_id}/finalize-voice")
def finalize_voice_journey(journey_id: str):
    """同旅程加值：非同步製作聲紋版（避免長連線 502）。"""
    meta = _meta_or_404(journey_id)
    account_id = meta.get("account_id")

    if not meta.get("final_choice") and (meta.get("final_candidates") or []):
        # 尚未選歌也可先用 provisional A 做聲紋；不強制
        pass

    if meta.get("final_voice_file") and meta.get("status") in ("done", "finalized"):
        payload = _finalize_result_payload(meta)
        payload["accepted"] = True
        return payload

    if _finalize_key(journey_id, "voice") in _finalize_inflight:
        return {
            "ok": True,
            "accepted": True,
            "status": "finalizing",
            "finalize_progress": meta.get("finalize_progress"),
        }

    meta["status"] = "finalizing"
    meta["error"] = None
    meta["finalize_progress"] = {"pct": 0, "label": "準備製作"}
    store.save_meta(journey_id, meta)

    def _worker() -> None:
        try:
            done = service.run_finalize_voice(journey_id)
            ops_accounts.consume_finalize(
                account_id,
                journey_id=journey_id,
                meta=done,
                kind="voice_finalize",
            )
        except Exception as e:
            print(f"[journey] async voice finalize failed {journey_id}: {e}")
            try:
                m = store.load_meta(journey_id)
                m["status"] = "error"
                m["error"] = _friendly(e)
                store.save_meta(journey_id, m)
            except Exception as save_err:
                print(f"[journey] async voice finalize error save failed: {save_err}")

    _spawn_finalize(journey_id, "voice", account_id, _worker)
    return {
        "ok": True,
        "accepted": True,
        "status": "finalizing",
        "finalize_progress": meta.get("finalize_progress"),
    }


@router.get("/api/journey/{journey_id}/audio/{kind}")
def get_audio(journey_id: str, kind: str):
    meta = _meta_or_404(journey_id)
    if kind == "preview":
        name = meta.get("preview_file")
    elif kind == "final":
        name = meta.get("final_file")
    elif kind in ("final-voice", "final_voice"):
        name = meta.get("final_voice_file")
    elif "base" in kind.lower() or "/" in kind or "\\" in kind:
        raise HTTPException(status_code=404, detail="無此音檔")
    elif kind.startswith("candidate-") or kind.startswith("candidate_"):
        cid = kind.split("-", 1)[-1] if "-" in kind else kind.split("_", 1)[-1]
        name = None
        for c in meta.get("final_candidates") or []:
            if str(c.get("id")) == cid:
                name = c.get("file")
                break
        if not name:
            name = f"candidate_{cid}.mp3"
    else:
        raise HTTPException(status_code=404, detail="無此音檔")
    if not name:
        raise HTTPException(status_code=404, detail="音檔尚未準備好")
    if ".base." in str(name) or str(name).endswith(".base.mp3"):
        raise HTTPException(status_code=404, detail="無此音檔")
    path = store.output_dir(journey_id) / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="音檔不存在")
    media = "audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav"
    return FileResponse(path, media_type=media, filename=f"{meta.get('slug', journey_id)}-{kind}{path.suffix}")


# ---------- 公開分享 ----------

@router.get("/api/share/{slug}")
def share_payload(slug: str):
    meta = store.find_by_slug(slug)
    if not meta:
        raise HTTPException(status_code=404, detail="找不到這首歌")
    dest = load_destination(meta.get("destination") or "suao") or {}
    brand = dest.get("brand", {})
    lyrics = game_flow.display_lyrics(meta)
    has_voice = bool(meta.get("final_voice_file"))
    return {
        "slug": slug,
        "title": lyrics.get("title") or meta.get("title") or "我的旅行歌曲",
        "nickname": meta.get("nickname") or "旅人",
        "place": brand.get("place") or meta.get("destination"),
        "destination": meta.get("destination"),
        "feeling": meta.get("feeling"),
        "memory": meta.get("memory"),
        "companions": meta.get("companions"),
        "route_id": meta.get("route_id"),
        "created": meta.get("created"),
        "verse": lyrics.get("verse"),
        "chorus": lyrics.get("chorus"),
        "recipient": meta.get("recipient") or "",
        "lyrics": {
            k: lyrics[k]
            for k in ("title", "verse", "prechorus", "pre_chorus", "chorus", "verse2", "bridge", "outro")
            if k in lyrics
        },
        "audio_url": f"/api/share/{slug}/audio",
        "audio_voice_url": f"/api/share/{slug}/audio-voice" if has_voice else None,
        "has_voice_final": has_voice,
        "ai_singer_label": meta.get("ai_singer_label"),
        "core_line": brand.get("coreLine"),
        "cta_path": "/",
    }


@router.get("/api/share/{slug}/audio")
def share_audio(slug: str):
    meta = store.find_by_slug(slug)
    if not meta:
        raise HTTPException(status_code=404, detail="找不到這首歌")
    name = meta.get("final_file") or meta.get("preview_file")
    if not name:
        raise HTTPException(status_code=404, detail="音檔尚未準備好")
    path = store.output_dir(meta["id"]) / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="音檔不存在")
    media = "audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav"
    return FileResponse(path, media_type=media, filename=f"{slug}{path.suffix}")


@router.get("/api/share/{slug}/audio-voice")
def share_audio_voice(slug: str):
    meta = store.find_by_slug(slug)
    if not meta:
        raise HTTPException(status_code=404, detail="找不到這首歌")
    name = meta.get("final_voice_file")
    if not name:
        raise HTTPException(status_code=404, detail="聲紋版尚未準備好")
    path = store.output_dir(meta["id"]) / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="音檔不存在")
    media = "audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav"
    return FileResponse(path, media_type=media, filename=f"{slug}-voice{path.suffix}")


# ---------- 帳號／額度（Phase 3） ----------

@router.post("/api/account/register")
def account_register(body: AccountEmailBody):
    """新帳號註冊。"""
    try:
        acc = ops_accounts.register_account(body.email, body.display_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "token": acc["token"],
        "account": ops_accounts.public_account_view(acc),
    }


@router.post("/api/account/login")
def account_login(body: AccountEmailBody):
    """以已註冊 email 登入並回傳 token。"""
    try:
        acc = ops_accounts.login_by_email(body.email)
        if body.display_name:
            acc["display_name"] = body.display_name[:40]
            ops_accounts.save_account(acc)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "token": acc["token"],
        "account": ops_accounts.public_account_view(acc),
    }


@router.get("/api/account/me")
def account_me(x_account_token: Optional[str] = Header(None)):
    if not x_account_token:
        raise HTTPException(status_code=401, detail="尚未登入")
    acc = ops_accounts.get_by_token(x_account_token)
    if not acc:
        raise HTTPException(status_code=401, detail="登入已失效")
    return {
        "account": ops_accounts.public_account_view(acc),
        "journeys": store.list_account_journeys(acc["id"]),
    }


@router.post("/api/account/pay-stub")
def account_pay_stub(
    body: PayStubBody,
    x_account_token: Optional[str] = Header(None),
):
    """開發用：標記付費。之後以金流 webhook 取代。"""
    if not x_account_token:
        raise HTTPException(status_code=401, detail="尚未登入")
    acc = ops_accounts.get_by_token(x_account_token)
    if not acc:
        raise HTTPException(status_code=401, detail="登入已失效")
    updated = ops_accounts.set_paid(acc["id"], body.paid)
    return {"account": ops_accounts.public_account_view(updated)}
