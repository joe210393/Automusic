"""旅程雙軌素材：角色、分析快取、混音套用。"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.audio.mix_layers import mix_key, mix_layers_onto_base, mix_settings, write_mix_atomic
from app.audio.recording_layers import ANALYSIS_VERSION, analyze_file, classify_by_content, layers_enabled
from app.journey import store

ROLE_MELODY = "melody"
ROLE_RHYTHM = "rhythm"
ROLE_ENVIRONMENT = "environment"
VALID_ROLES = {ROLE_MELODY, ROLE_RHYTHM, ROLE_ENVIRONMENT}


def sound_filename(slot: str, role: Optional[str]) -> str:
    if role in VALID_ROLES:
        return f"{slot}-{role}.wav"
    return f"{slot}.wav"


def sound_key(slot: str, role: Optional[str]) -> Tuple[str, str]:
    return str(slot), str(role or "")


def find_sound(meta: dict, slot: str, role: Optional[str] = None) -> Optional[dict]:
    want = sound_key(slot, role)
    for s in meta.get("sounds") or []:
        if not isinstance(s, dict):
            continue
        if sound_key(s.get("slot"), s.get("role")) == want:
            return s
    return None


def replace_sound_entry(meta: dict, entry: dict) -> None:
    key = sound_key(entry.get("slot"), entry.get("role"))
    keep = []
    for s in meta.get("sounds") or []:
        if not isinstance(s, dict):
            continue
        if sound_key(s.get("slot"), s.get("role")) == key:
            continue
        keep.append(s)
    keep.append(entry)
    meta["sounds"] = keep


def bump_layers_version(meta: dict) -> int:
    ver = int(meta.get("layers_version") or 0) + 1
    meta["layers_version"] = ver
    meta["layer_mix_cache"] = None
    return ver


def analyze_sound_entry(journey_id: str, entry: dict) -> dict:
    role = entry.get("role")
    path = store.sounds_dir(journey_id) / entry["filename"]
    from app.bridge.common import BridgeError, client_enabled

    if client_enabled() and role in VALID_ROLES and path.exists():
        from fastapi import HTTPException
        from app.bridge.client import execute

        try:
            return execute(journey_id, "analyze", args={"entry": entry}, save=False)
        except BridgeError as e:
            if path.name.endswith(".uploading"):
                path.unlink(missing_ok=True)
            raise HTTPException(status_code=503, detail=str(e)) from e
    if role not in VALID_ROLES:
        entry["usable"] = True
        entry["status"] = "legacy"
        entry["skip_reason"] = ""
        return entry
    if not path.exists():
        entry["usable"] = False
        entry["status"] = "missing"
        entry["skip_reason"] = "找不到錄音檔"
        return entry
    try:
        analysis = analyze_file(str(path), ROLE_RHYTHM if role == ROLE_ENVIRONMENT else role)
        if role == ROLE_ENVIRONMENT:
            classified_env = classify_by_content(str(path))
            analysis = {**analysis, **(classified_env.get("analysis") or {})}
    except Exception as e:
        entry["usable"] = False
        entry["status"] = "error"
        entry["skip_reason"] = "分析失敗，已保留原錄音"
        entry["analysis_error"] = str(e)[:200]
        return entry
    entry["analysis"] = {
        "analysis_version": analysis.get("analysis_version"),
        "usable": analysis.get("usable"),
        "reason": analysis.get("reason") or "",
        "clip_start": analysis.get("clip_start"),
        "clip_end": analysis.get("clip_end"),
        "events": [
            {
                "time": ev.get("time"),
                "rel_strength": ev.get("rel_strength"),
                "decay_sec": ev.get("decay_sec"),
                "weak": ev.get("weak"),
            }
            for ev in (analysis.get("events") or [])
        ]
        if role == ROLE_RHYTHM
        else None,
        "notes": analysis.get("notes") if role == ROLE_MELODY else None,
        "speech": analysis.get("speech"),
        "texture": analysis.get("texture"),
        "source_kind": analysis.get("source_kind"),
        "content_class": analysis.get("content_class"),
        "sample_rate": analysis.get("sample_rate"),
        "duration": analysis.get("duration"),
        "rest_count": analysis.get("rest_count"),
        "phrase_count": analysis.get("phrase_count"),
        "pitch_span": analysis.get("pitch_span"),
    }
    entry["analysis_version"] = ANALYSIS_VERSION
    entry["usable"] = bool(analysis.get("usable"))
    entry["status"] = "ready" if entry["usable"] else "skipped"
    entry["skip_reason"] = "" if entry["usable"] else (analysis.get("reason") or "未採用")
    entry["clip_start"] = analysis.get("clip_start")
    entry["clip_end"] = analysis.get("clip_end")
    try:
        classified = classify_by_content(str(path))
        entry["content_class"] = classified.get("content_class")
        entry["analysis"]["content_class"] = classified.get("content_class")
        if classified.get("content_class") == "skip":
            entry["usable"] = False
            entry["status"] = "skipped"
            entry["skip_reason"] = classified.get("reason") or entry.get("skip_reason") or "未採用"
    except Exception:
        entry["content_class"] = None
    return entry


def pick_role_material(meta: dict, role: str) -> Optional[dict]:
    chosen = None
    chosen_ver = -1
    for s in meta.get("sounds") or []:
        if not isinstance(s, dict):
            continue
        if s.get("role") != role:
            continue
        if s.get("usable") is False:
            continue
        path = store.sounds_dir(meta["id"]) / s.get("filename", "")
        if not path.exists():
            continue
        ver = int(s.get("version") or 0)
        if ver >= chosen_ver:
            chosen = s
            chosen_ver = ver
    return chosen


def skip_sound_role(meta: dict, slot: str, role: str) -> Optional[dict]:
    entry = find_sound(meta, slot, role)
    if not entry:
        return None
    entry["usable"] = False
    entry["status"] = "skipped"
    entry["user_excluded"] = True
    entry["skip_reason"] = "已依你的選擇略過這軌，不會放進歌曲"
    bump_layers_version(meta)
    return entry


def merge_live_layer_state(meta: dict) -> dict:
    """背景工作結束前改讀磁碟上最新收音，避免舊工作覆寫重錄結果。"""
    try:
        disk = store.load_meta(meta["id"])
    except (FileNotFoundError, ValueError):
        return meta
    for key in ("sounds", "layers_version", "layer_mix", "layer_mix_cache", "layer_mix_report", "layer_status"):
        if key in disk:
            meta[key] = disk[key]
    return meta


def ensure_clean_base(out_dir: Path, mixed_name: str) -> Path:
    """只在尚未有底檔時，把目前檔視為乾淨來源備份。呼叫端必須保證此時尚未混音。"""
    mixed_path = Path(out_dir) / mixed_name
    base_path = Path(out_dir) / f"{mixed_path.stem}.base{mixed_path.suffix}"
    if mixed_path.exists() and not base_path.exists():
        shutil.copy2(mixed_path, base_path)
    return base_path


def material_for_compose(meta: dict) -> Optional[Path]:
    """旋律生成優先用旋律軌，否則舊素材，再否則節奏軌。"""
    jid = meta["id"]
    order = []
    for s in meta.get("sounds") or []:
        if isinstance(s, dict) and s.get("role") == ROLE_MELODY:
            order.append(s)
    for s in meta.get("sounds") or []:
        if isinstance(s, dict) and not s.get("role"):
            order.append(s)
    for s in meta.get("sounds") or []:
        if isinstance(s, dict) and s.get("role") == ROLE_RHYTHM:
            order.append(s)
    for s in meta.get("sounds") or []:
        if isinstance(s, dict) and s.get("role") == ROLE_ENVIRONMENT:
            order.append(s)
    if meta.get("simple_flow"):
        order = [s for s in order if s.get("usable") is not False and not s.get("user_excluded")]
    for s in order:
        p = store.sounds_dir(jid) / s.get("filename", "")
        if p.exists():
            return p
    return None


def public_layer_status(meta: dict) -> dict:
    rhythm = pick_role_material(meta, ROLE_RHYTHM)
    melody = pick_role_material(meta, ROLE_MELODY)
    skipped = []
    for s in meta.get("sounds") or []:
        if isinstance(s, dict) and s.get("role") in VALID_ROLES and not s.get("usable"):
            skipped.append(
                {
                    "slot": s.get("slot"),
                    "role": s.get("role"),
                    "reason": s.get("skip_reason") or "未採用",
                }
            )
    report = meta.get("layer_mix_report") if isinstance(meta.get("layer_mix_report"), dict) else {}
    settings = mix_settings(meta)

    def _role_state(role: str, material: Optional[dict]) -> str:
        has_any = any(isinstance(x, dict) and x.get("role") == role for x in (meta.get("sounds") or []))
        if not layers_enabled() or not settings.get("enabled", True):
            return "未啟用"
        if settings.get(f"{role}_mute"):
            return "已靜音"
        if meta.get("layer_mix_error"):
            return "混音失敗"
        used = (report.get(role) or {}).get("used")
        if used:
            return "已加入"
        if material:
            return "可用"
        if has_any:
            return "未採用"
        return "未錄"

    return {
        "enabled": layers_enabled(),
        "rhythm": _role_state("rhythm", rhythm),
        "melody": _role_state("melody", melody),
        "skipped": skipped,
        "mix": settings,
    }


def precompute_journey_layers(meta: dict) -> None:
    """作詞完成後、遊客選歌手期間，先處理收音；ACE 忙碌時不執行。"""
    from app.ops.perf_settings import get

    if not get().get("cache_analysis") or not layers_enabled():
        return
    import threading

    jid = meta.get("id")
    entries = [dict(s) for s in (meta.get("sounds") or []) if isinstance(s, dict)]
    bpm, key = meta.get("bpm"), meta.get("key")

    def work() -> None:
        try:
            from app.audio import mix_layers
            from app.ops.preflight import busy_state

            if busy_state()["busy"]:
                return
            for entry in entries:
                role = entry.get("role")
                if role not in VALID_ROLES or entry.get("usable") is False:
                    continue
                path = store.sounds_dir(jid) / str(entry.get("filename") or "")
                if not path.exists():
                    continue
                item = mix_layers._as_material(
                    {"path": str(path), "role": role, "filename": path.name, "analysis": entry.get("analysis") or {}},
                    role,
                )
                if not item:
                    continue
                analysis = item.get("analysis") or {}
                kind = item.get("mix_class")
                if kind == "environment":
                    mix_layers.prepare_environment_layer(str(path), analysis)
                elif analysis.get("usable") and kind == "rhythm":
                    mix_layers.prepare_rhythm_layer(str(path), analysis, bpm)
                elif analysis.get("usable") and kind == "melody":
                    mix_layers.prepare_melody_layer(str(path), analysis, key)
        except Exception as e:
            print(f"[journey] recording precompute skip: {e}")

    import contextvars

    ctx = contextvars.copy_context()
    thread = threading.Thread(target=ctx.run, args=(work,), name="recording-precompute", daemon=True)
    from app.bridge.common import worker_enabled

    if worker_enabled():
        from app.bridge.worker import CURRENT_JOB

        job = CURRENT_JOB.get()
        if job is not None:
            job["precompute"] = thread
    thread.start()
    return thread


def apply_layers_to_output(meta: dict, mixed_name: str, *, kind: str) -> dict:
    """
    從乾淨底檔混一次。mixed_name 是對外檔名（如 final.mp3）。
    底檔存成 {stem}.base{suffix}。
    """
    if not layers_enabled() or not mix_settings(meta).get("enabled", True):
        return meta

    out_dir = store.output_dir(meta["id"])
    mixed_path = out_dir / mixed_name
    if not mixed_path.exists():
        return meta

    stem = mixed_path.stem
    suffix = mixed_path.suffix
    base_name = f"{stem}.base{suffix}"
    base_path = out_dir / base_name

    cache = meta.get("layer_mix_cache") if isinstance(meta.get("layer_mix_cache"), dict) else {}
    settings = mix_settings(meta)
    rhythm_s = pick_role_material(meta, ROLE_RHYTHM)
    melody_s = pick_role_material(meta, ROLE_MELODY)
    environment_s = pick_role_material(meta, ROLE_ENVIRONMENT)
    materials = [m for m in (rhythm_s, melody_s, environment_s) if m]

    # 若混音功能開但沒有可用雙軌：有底檔就還原，避免略過後仍留舊混音
    if not materials:
        if base_path.exists():
            shutil.copy2(base_path, mixed_path)
        elif mixed_path.exists():
            shutil.copy2(mixed_path, base_path)
        cache.pop(kind, None)
        meta["layer_mix_cache"] = cache or None
        meta["layer_status"] = public_layer_status(meta)
        return meta

    # 第一次：目前檔就是乾淨底檔。若已混過卻沒有底檔，拒絕把混音檔當來源。
    if not base_path.exists():
        if cache.get(kind):
            print("[journey] missing clean base after mix; keep current file")
            meta["layer_mix_error"] = "找不到乾淨底檔，已保留目前成品"
            return meta
        shutil.copy2(mixed_path, base_path)

    key = mix_key(
        base_path,
        [
            {
                "slot": m.get("slot"),
                "role": m.get("role"),
                "filename": m.get("filename"),
                "version": m.get("version"),
                "usable": m.get("usable"),
                "clip_start": m.get("clip_start"),
                "clip_end": m.get("clip_end"),
                "user_excluded": m.get("user_excluded"),
            }
            for m in materials
        ],
        settings,
    )
    cache_id = f"{kind}:{key}"
    if cache.get(kind) == cache_id and mixed_path.exists():
        return meta

    packed = []
    for entry in (melody_s, rhythm_s, environment_s):
        if not entry:
            continue
        analysis = entry.get("analysis") or {"usable": entry.get("usable")}
        if entry.get("analysis"):
            analysis = {**entry["analysis"], "usable": entry.get("usable")}
        packed.append(
            {
                "path": str(store.sounds_dir(meta["id"]) / entry["filename"]),
                "role": entry.get("role"),
                "filename": entry.get("filename"),
                "analysis": analysis,
            }
        )

    try:
        mix, sr, report = mix_layers_onto_base(
            base_path,
            materials=packed,
            song_bpm=meta.get("bpm"),
            song_key=meta.get("key"),
            settings=settings,
        )
        write_mix_atomic(mix, sr, mixed_path)
        cache[kind] = cache_id
        meta["layer_mix_cache"] = cache
        meta["layer_mix_report"] = report
        meta["layer_status"] = public_layer_status(meta)
    except Exception as e:
        print(f"[journey] layer mix failed, keep base: {e}")
        shutil.copy2(base_path, mixed_path)
        meta["layer_mix_error"] = "後製未完成，已保留原版"
        meta["layer_status"] = {**public_layer_status(meta), "error": "後製未完成，已保留原版"}
    return meta


def _current_mix_key(meta: dict, base_path: Path) -> Optional[str]:
    materials = [m for m in (pick_role_material(meta, ROLE_RHYTHM), pick_role_material(meta, ROLE_MELODY), pick_role_material(meta, ROLE_ENVIRONMENT)) if m]
    if not materials or not base_path.exists():
        return None
    return mix_key(
        base_path,
        [
            {
                "slot": m.get("slot"),
                "role": m.get("role"),
                "filename": m.get("filename"),
                "version": m.get("version"),
                "usable": m.get("usable"),
                "clip_start": m.get("clip_start"),
                "clip_end": m.get("clip_end"),
                "user_excluded": m.get("user_excluded"),
            }
            for m in materials
        ],
        mix_settings(meta),
    )


def reuse_candidate_mix(meta: dict, candidate_file: str) -> bool:
    """候選與成品的底檔及收音相同時，直接複製已完成的 E 版混音。"""
    from app.ops.perf_settings import get

    if not get().get("reuse_mix"):
        return False
    if not layers_enabled() or not mix_settings(meta).get("enabled", True):
        return False
    if meta.get("layer_mix_error"):
        return False
    out_dir = store.output_dir(meta["id"])
    src = out_dir / candidate_file
    dest = out_dir / "final.mp3"
    src_base = out_dir / f"{src.stem}.base{src.suffix}"
    dest_base = out_dir / "final.base.mp3"
    cache = meta.get("layer_mix_cache") if isinstance(meta.get("layer_mix_cache"), dict) else {}
    kind = f"candidate-{src.stem[len('candidate_'):]}" if src.stem.startswith("candidate_") else ""
    if not kind or not src.exists() or not src_base.exists() or not dest_base.exists():
        return False
    src_key = _current_mix_key(meta, src_base)
    dest_key = _current_mix_key(meta, dest_base)
    if not src_key or cache.get(kind) != f"{kind}:{src_key}":
        return False
    if _content_sha_file(src_base) != _content_sha_file(dest_base):
        return False
    shutil.copy2(src, dest)
    cache["final"] = f"final:{dest_key}"
    meta["layer_mix_cache"] = cache
    meta["layer_status"] = public_layer_status(meta)
    return True


def _content_sha_file(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _remote_layer_operation(meta: dict, operation: str) -> dict:
    from fastapi import HTTPException
    from app.bridge.client import execute
    from app.bridge.common import BridgeError

    try:
        result = execute(meta["id"], operation, meta=meta, save=False)
    except BridgeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    meta.clear()
    meta.update(result)
    return meta


def restore_base_outputs(meta: dict) -> dict:
    """關閉功能或重混前，把對外檔還原成底檔。"""
    from app.bridge.common import client_enabled

    if client_enabled():
        return _remote_layer_operation(meta, "restore")
    out_dir = store.output_dir(meta["id"])
    for name in filter(None, [meta.get("preview_file"), meta.get("final_file"), meta.get("final_voice_file")]):
        mixed = out_dir / name
        base = out_dir / f"{Path(name).stem}.base{Path(name).suffix}"
        if base.exists():
            shutil.copy2(base, mixed)
    for c in meta.get("final_candidates") or []:
        name = c.get("file")
        if not name:
            continue
        mixed = out_dir / name
        base = out_dir / f"{Path(name).stem}.base{Path(name).suffix}"
        if base.exists():
            shutil.copy2(base, mixed)
    meta["layer_mix_cache"] = None
    return meta


def remix_existing_outputs(meta: dict) -> dict:
    from app.bridge.common import client_enabled

    if client_enabled():
        return _remote_layer_operation(meta, "remix")
    if meta.get("preview_file"):
        apply_layers_to_output(meta, meta["preview_file"], kind="preview")
    for c in meta.get("final_candidates") or []:
        if c.get("file"):
            apply_layers_to_output(meta, c["file"], kind=f"candidate-{c.get('id')}")
    if meta.get("final_file"):
        # 若 final 是某候選的複本，仍從自己的 base 混，避免疊兩次：final.base 應在第一次混前備份
        apply_layers_to_output(meta, meta["final_file"], kind="final")
    if meta.get("final_voice_file"):
        apply_layers_to_output(meta, meta["final_voice_file"], kind="final-voice")
    return meta
