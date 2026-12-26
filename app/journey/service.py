"""
旅程編曲管線：直接呼叫現有引擎函式（不改引擎實作）。
"""
from __future__ import annotations

import os
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

from app.content.loader import auto_keywords, load_destination, resolve_engine_style, story_to_keywords
from app.journey import store
from app.journey.layers import (
    apply_layers_to_output,
    ensure_clean_base,
    material_for_compose,
    merge_live_layer_state,
    public_layer_status,
)


def _step(meta: dict, label: str) -> None:
    steps = meta.setdefault("compose_steps", [])
    if label not in steps:
        steps.append(label)


def primary_sound_path(meta: dict) -> Optional[Path]:
    preferred = material_for_compose(meta)
    if preferred:
        return preferred
    if meta.get("simple_flow"):
        return None
    sounds = meta.get("sounds") or []
    if not sounds:
        return None
    # 優先第一個槽，否則任意
    jid = meta["id"]
    for s in sounds:
        p = store.sounds_dir(jid) / s["filename"]
        if p.exists():
            return p
    return None


def build_sound_trace(meta: dict, destination: Optional[dict] = None) -> dict:
    """
    給旅人看的「收音 → 歌曲」對照：說明原音不會直接疊進成品，
    但調性／速度／輪廓／動機有寫進旋律與後續生成參數。
    """
    dest = destination or load_destination(meta.get("destination") or "suao") or {}
    route = None
    for r in dest.get("routes") or []:
        if r.get("id") == meta.get("route_id"):
            route = r
            break
    label_by_slot = {}
    for t in (route or {}).get("soundTasks") or []:
        if t.get("id"):
            label_by_slot[str(t["id"])] = t.get("label") or t["id"]

    collected = []
    for s in meta.get("sounds") or []:
        if not isinstance(s, dict):
            continue
        slot = str(s.get("slot") or "")
        collected.append(
            {
                "slot": slot,
                "label": s.get("label") or label_by_slot.get(slot) or slot or "旅行聲音",
            }
        )

    mat = meta.get("material") if isinstance(meta.get("material"), dict) else {}
    mood_label = None
    for m in dest.get("moodStyles") or []:
        if m.get("id") == meta.get("mood_id"):
            mood_label = m.get("label")
            break

    effects = []
    if mat.get("mood"):
        effects.append({"key": "明暗感覺", "value": str(mat["mood"])})
    if meta.get("key") or mat.get("root"):
        effects.append(
            {
                "key": "調性／主音",
                "value": str(meta.get("key") or mat.get("root") or "—"),
            }
        )
    if meta.get("bpm") is not None or mat.get("bpm") is not None:
        bpm = meta.get("bpm") if meta.get("bpm") is not None else mat.get("bpm")
        effects.append({"key": "速度", "value": f"{int(round(float(bpm)))} BPM"})
    if mat.get("contour"):
        energy = mat.get("energy")
        contour = str(mat["contour"])
        if energy is not None:
            contour = f"{contour}（能量約 {energy} 音/秒）"
        effects.append({"key": "旋律輪廓", "value": contour})
    if mat.get("num_material_notes"):
        effects.append(
            {
                "key": "寫進旋律的動機",
                "value": f"從錄音抓到 {int(mat['num_material_notes'])} 個聲音事件，編成主旋律片段",
            }
        )
    if mat.get("progression"):
        effects.append({"key": "和弦走向", "value": str(mat["progression"])})
    if mat.get("style") or meta.get("engine_style"):
        effects.append(
            {
                "key": "編曲風格",
                "value": str(mat.get("style") or meta.get("engine_style")),
            }
        )
    if mood_label:
        effects.append({"key": "你選的感覺", "value": str(mood_label)})

    return {
        "collected": collected,
        "effects": effects,
        "headline": "你收集的聲音，這樣變成歌",
        "summary": (
            "旋律與節奏會先擷取清楚片段；通過檢查的短句才會輕輕混進成品。"
            "未採用的素材會標原因，不會把整段環境聲或談話放進歌裡。"
            "同時仍分析明暗、速度、輪廓與動機，寫進旋律與歌詞。"
        ),
        "into_final": [
            "旋律調性與速度（BPM／Key）",
            "由錄音輪廓推導的主旋律走向",
            "通過檢查的節奏／旋律短句（若有採用）",
            "風格與感覺卡決定的編排語氣",
            "你的故事關鍵字寫成的歌詞",
        ],
        "layers": public_layer_status(meta),
    }


PREVIEW_ENABLED = os.getenv("JOURNEY_PREVIEW", "0").strip().lower() in ("1", "true", "yes")


def run_compose(journey_id: str) -> dict:
    """素材→旋律→歌詞→伴奏預覽。"""
    from app.bridge.common import client_enabled

    if client_enabled():
        from app.bridge.client import execute

        return execute(journey_id, "compose")
    meta = store.load_meta(journey_id)
    dest = load_destination(meta.get("destination") or "suao")
    if not dest:
        raise RuntimeError("找不到目的地內容包")

    sound = primary_sound_path(meta)
    if not sound:
        raise RuntimeError("請先收集至少一個旅行聲音")

    mood_id = meta.get("mood_id")
    engine_style = meta.get("engine_style") or resolve_engine_style(dest, mood_id or "")
    meta["engine_style"] = engine_style
    meta["status"] = "composing"
    meta["error"] = None
    meta["compose_steps"] = []
    store.save_meta(journey_id, meta)

    _step(meta, "整理旅行聲音")
    store.save_meta(journey_id, meta)

    # 1) 旋律
    from app.melody.from_audio import generate_melody_from_material

    _step(meta, "創作旋律")
    store.save_meta(journey_id, meta)
    seed = secrets.randbelow(10**9)
    melody = generate_melody_from_material(
        str(sound), style=engine_style, seed=seed
    )
    meta["notes"] = melody["notes"]
    meta["bpm"] = melody["bpm"]
    meta["key"] = melody["key"]
    meta["chords"] = melody.get("chords")
    meta["material"] = melody.get("material") or {}
    meta["compose_seed"] = seed
    style_id = (melody.get("material") or {}).get("style_id")
    if style_id:
        meta["engine_style"] = style_id
        engine_style = style_id
    meta["sound_trace"] = build_sound_trace(meta, dest)
    store.save_meta(journey_id, meta)

    # 2) 歌詞
    _step(meta, "完成歌詞")
    store.save_meta(journey_id, meta)
    story = {
        "keywords": meta.get("keywords") or [],
        "place": meta.get("place") or "",
        "companions": meta.get("companions") or "",
        "feeling": meta.get("feeling") or "",
        "memory": meta.get("memory") or "",
    }
    from app.journey import game_flow

    keywords = game_flow.lyric_keywords(meta, story, dest)
    lyrics = game_flow.lyrics_for_journey(meta, keywords, engine_style)
    llm_usage = lyrics.pop("llm_usage", None)
    meta["lyrics"] = lyrics
    if meta.get("game_flow"):
        game_flow.invalidate(meta)
        meta["lyrics_stale"] = False
        meta["title"] = str(lyrics.get("title") or "").strip()[:40]
    elif lyrics.get("title") and not str(meta.get("title") or "").strip():
        meta["title"] = str(lyrics["title"]).strip()[:40]
    if llm_usage:
        try:
            from app.ops import metering as ops_metering

            ops_metering.record_llm_usage(
                meta,
                journey_id=journey_id,
                kind="lyrics",
                usage=llm_usage,
                model=llm_usage.get("model"),
                save=False,
            )
        except Exception as e:
            print(f"[journey] llm metering skip: {e}")
    store.save_meta(journey_id, meta)

    # 3) 伴奏預覽（無人聲／真實樂器 SoundFont）；預設跳過，寫完詞直接選歌手
    if PREVIEW_ENABLED:
        _step(meta, "編排真實樂器伴奏")
        store.save_meta(journey_id, meta)
        meta["arrange_seed"] = secrets.randbelow(10**9)
        preview_path = _render_arrangement(meta, use_voiceprint=False)
        out_name = Path(preview_path).name
        dest_file = store.output_dir(journey_id) / out_name
        shutil.copyfile(preview_path, dest_file)
        meta["preview_file"] = out_name
        ensure_clean_base(store.output_dir(journey_id), out_name)
        merge_live_layer_state(meta)
        apply_layers_to_output(meta, out_name, kind="preview")
    else:
        meta["preview_file"] = None
    meta["status"] = "preview"
    _step(meta, "旅行歌曲誕生了")
    store.save_meta(journey_id, meta)
    try:
        from app.journey.layers import precompute_journey_layers

        precompute_journey_layers(meta)
    except Exception as e:
        print(f"[journey] recording precompute skip: {e}")
    return meta


def run_remake_preview(journey_id: str) -> dict:
    """同一旋律／歌詞，只重抽真實樂器編曲（不重跑 ACE、不重作詞）。"""
    from app.bridge.common import client_enabled

    if client_enabled():
        from app.bridge.client import execute

        return execute(journey_id, "remake_preview")
    meta = store.load_meta(journey_id)
    if not meta.get("notes") or not meta.get("lyrics"):
        raise RuntimeError("請先完成創作")

    meta["arrange_seed"] = secrets.randbelow(10**9)
    meta["error"] = None
    _step(meta, "換一版真實樂器伴奏")
    store.save_meta(journey_id, meta)

    preview_path = _render_arrangement(meta, use_voiceprint=False)
    out_name = Path(preview_path).name
    dest_file = store.output_dir(journey_id) / out_name
    if Path(preview_path).resolve() != dest_file.resolve():
        shutil.copyfile(preview_path, dest_file)
    # 新預覽是乾淨底檔，清掉舊 base 再混一次
    base = dest_file.with_name(f"{dest_file.stem}.base{dest_file.suffix}")
    if base.exists():
        base.unlink()
    meta["preview_file"] = out_name
    ensure_clean_base(store.output_dir(journey_id), out_name)
    merge_live_layer_state(meta)
    apply_layers_to_output(meta, out_name, kind="preview")
    if meta.get("status") not in ("done", "finalizing"):
        meta["status"] = "preview"
    store.save_meta(journey_id, meta)
    return meta


def _set_finalize_progress(meta: dict, pct: int, label: str) -> None:
    meta["finalize_progress"] = {
        "pct": max(0, min(100, int(pct))),
        "label": label,
    }
    _step(meta, label)
    store.save_meta(meta["id"], meta)


def run_finalize(journey_id: str) -> dict:
    """向後相容：等同 AI 版成品。"""
    return run_finalize_ai(journey_id)


def _candidate_id(index: int) -> str:
    return chr(ord("a") + index)


def _master_one_candidate(src: Path, out_dir: Path, cid: str) -> str:
    """把 ACE 的 lossless／mp3 做成 candidate_{id}.mp3，不覆蓋其他版本。"""
    from app.main import compress_to_mp3
    from app.audio.mastering import master_to_mp3

    mp3_name = f"candidate_{cid}.mp3"
    mp3_path = out_dir / mp3_name
    if src.suffix.lower() == ".mp3":
        if src.resolve() != mp3_path.resolve():
            shutil.copy2(src, mp3_path)
    else:
        mastered = master_to_mp3(str(src), out_mp3=str(mp3_path))
        from app.bridge.common import BridgeError, worker_enabled

        if worker_enabled() and (not mastered or not Path(mastered).exists()):
            raise BridgeError("本機母帶處理失敗，請稍後再試。")
        if not mastered or not Path(mastered).exists():
            converted = compress_to_mp3(str(src))
            if not converted or not Path(converted).exists():
                raise RuntimeError("成品轉檔失敗，請稍後再試")
            converted_p = Path(converted)
            if converted_p.resolve() != mp3_path.resolve():
                shutil.copy2(converted_p, mp3_path)
                if converted_p.parent == out_dir and converted_p.name != mp3_name:
                    try:
                        converted_p.unlink(missing_ok=True)
                    except OSError:
                        pass
        elif Path(mastered).resolve() != mp3_path.resolve():
            shutil.copy2(mastered, mp3_path)
    if src.suffix.lower() != ".mp3" and src.exists() and src.resolve() != mp3_path.resolve():
        try:
            src.unlink(missing_ok=True)
        except OSError:
            pass
    if not mp3_path.exists() or mp3_path.stat().st_size < 1000:
        raise RuntimeError("成品轉檔失敗，請稍後再試")
    return mp3_name


def _generate_one_take(meta: dict, out_dir: Path, cid: str, index: int) -> tuple[dict, dict]:
    """ACE 只做一首，寫成指定 candidate id。回傳 (candidate, ace_stats)。"""
    from app.voice import acestep as _ace

    ace_stats: dict = {}

    def _prog(pct: int, label: str) -> None:
        _set_finalize_progress(meta, pct, label)

    raw = _ace.generate_candidates(
        lyrics=meta["lyrics"],
        bpm=float(meta.get("bpm") or 100),
        key=meta.get("key"),
        singer_id=meta.get("ai_singer_id"),
        engine_style=meta.get("engine_style"),
        duration_sec=_ace.duration_for_lyrics(meta["lyrics"]),
        out_dir=out_dir,
        batch_size=1,
        audio_format=_ace.ACESTEP_AUDIO_FORMAT,
        progress=_prog,
        stats=ace_stats,
        material=meta.get("material") if isinstance(meta.get("material"), dict) else None,
        route_id=meta.get("route_id"),
    )
    if not raw:
        raise RuntimeError("AI 唱歌製作失敗，請稍後再試")
    src = Path(raw[0]["path"])
    _set_finalize_progress(meta, 90, "轉檔輸出")
    mp3_name = _master_one_candidate(src, out_dir, cid)
    candidate = {
        "id": cid,
        "file": mp3_name,
        "seed": raw[0].get("seed"),
        "label": f"第 {index + 1} 首",
        "mastered": True,
    }
    return candidate, ace_stats


def _remember_ace(meta: dict, ace_stats: dict, take_count: int) -> None:
    from app.voice import acestep as _ace

    if not ace_stats:
        return
    try:
        from app.ops.native_log import append_native_log

        append_native_log(
            {
                "engine": "ace_step",
                "ok": True,
                "journey_id": meta.get("id"),
                "model": ace_stats.get("model"),
                "lm_model": ace_stats.get("loaded_lm_model") or getattr(_ace, "ACESTEP_LM_MODEL", None),
                "via": ace_stats.get("via") or "local",
                "thinking": ace_stats.get("thinking"),
                "thinking_effective": ace_stats.get("thinking_effective"),
                "shift": ace_stats.get("shift"),
                "inference_steps": ace_stats.get("inference_steps"),
                "duration_sec": ace_stats.get("duration_sec"),
                "audio_format": ace_stats.get("audio_format"),
                "seed": ace_stats.get("seed"),
                "elapsed_ms": ace_stats.get("elapsed_ms"),
                "caption_mode": ace_stats.get("caption_mode"),
                "metas_mode": ace_stats.get("metas_mode"),
            }
        )
    except Exception as e:
        print(f"[journey] native ace log skip: {e}")
    meta["ace_params"] = {
        "model": ace_stats.get("model"),
        "shift": ace_stats.get("shift"),
        "thinking": ace_stats.get("thinking"),
        "thinking_effective": ace_stats.get("thinking_effective"),
        "loaded_lm_model": ace_stats.get("loaded_lm_model"),
        "inference_steps": ace_stats.get("inference_steps"),
        "production_caption": ace_stats.get("production_caption"),
        "caption_mode": ace_stats.get("caption_mode"),
        "metas_mode": ace_stats.get("metas_mode"),
        "caption_chars": ace_stats.get("caption_chars"),
        "result_bpm": ace_stats.get("result_bpm"),
        "result_key": ace_stats.get("result_key"),
        "duration_sec": ace_stats.get("duration_sec"),
        "batch_size": 1,
        "take_count": take_count,
        "audio_format": ace_stats.get("audio_format"),
        "seed": ace_stats.get("seed"),
        "seeds": ace_stats.get("seeds"),
        "elapsed_ms": ace_stats.get("elapsed_ms"),
        "mastered": True,
        "lm_model": getattr(_ace, "ACESTEP_LM_MODEL", None),
    }
    try:
        from app.ops import metering as ops_metering

        ops_metering.record_music_usage(
            meta,
            journey_id=meta.get("id"),
            kind="ai_finalize",
            duration_sec=float(ace_stats.get("duration_sec") or _ace.duration_for_lyrics(meta.get("lyrics"))),
            inference_steps=int(ace_stats.get("inference_steps") or 8),
            elapsed_ms=int(ace_stats.get("elapsed_ms") or 0),
            engine=str(ace_stats.get("engine") or "acestep"),
            model=ace_stats.get("model"),
            via=ace_stats.get("via"),
            shift=ace_stats.get("shift"),
            seed=ace_stats.get("seed"),
            batch_size=1,
            audio_format=ace_stats.get("audio_format"),
            save=False,
        )
    except Exception as e:
        print(f"[journey] music metering skip: {e}")


def run_finalize_ai(journey_id: str) -> dict:
    """一趟旅程只做一首 AI 成品；不喜歡請遊客重新走一趟（重新收音、寫詞）。"""
    from app.bridge.common import client_enabled

    if client_enabled():
        from app.bridge.client import execute

        return execute(journey_id, "finalize")
    from app.voice.singer_templates import get_template, is_valid_singer_id

    meta = store.load_meta(journey_id)
    if not meta.get("notes") or not meta.get("lyrics"):
        raise RuntimeError("請先完成創作")
    from app.journey import game_flow

    game_flow.require_confirmed(meta)
    if not is_valid_singer_id(meta.get("ai_singer_id")):
        raise RuntimeError("請先選擇 AI 歌手")

    meta["status"] = "finalizing"
    meta["error"] = None
    meta["compose_steps"] = []
    meta["finalize_progress"] = {"pct": 0, "label": "準備製作"}
    tpl = get_template(meta.get("ai_singer_id"))
    store.save_meta(journey_id, meta)
    _set_finalize_progress(meta, 8, "準備製作")

    from app.voice import acestep as _ace

    from app.ops.native_log import native_only

    ace_ready = _ace.local_available() if native_only() else _ace.is_available()
    if not ace_ready:
        raise RuntimeError("AI 唱歌引擎未連線，請確認本機 ACE-Step 已啟動後再試")

    out_dir = store.output_dir(journey_id)
    try:
        candidate, ace_stats = _generate_one_take(meta, out_dir, _candidate_id(0), 0)
    except Exception as e:
        print(f"[journey] ACE-Step failed: {e}")
        try:
            from app.ops.native_log import append_native_log

            append_native_log(
                {
                    "engine": "ace_step",
                    "ok": False,
                    "journey_id": journey_id,
                    "error": str(e)[:300],
                }
            )
        except Exception:
            pass
        from app.bridge.common import BridgeError

        if isinstance(e, BridgeError):
            raise e
        raise RuntimeError("AI 唱歌製作失敗，請稍後再試") from e

    game_flow.require_confirmed(meta)
    # 剛轉出的候選是乾淨底檔，先備份再混；同時改讀最新收音，避免舊工作覆寫重錄
    ensure_clean_base(out_dir, candidate["file"])
    merge_live_layer_state(meta)
    apply_layers_to_output(meta, candidate["file"], kind=f"candidate-{candidate['id']}")
    _publish_candidate_as_final(meta, out_dir, candidate["file"])
    _remember_ace(meta, ace_stats, 1)
    meta["final_candidates"] = [candidate]
    meta["final_file"] = "final.mp3"
    meta["final_engine"] = "acestep"
    meta["final_choice"] = candidate["id"]
    meta["share_public"] = True
    meta["ai_singer_label"] = tpl.get("label")
    meta["status"] = "done"
    _set_finalize_progress(meta, 100, "完成")
    merge_live_layer_state(meta)
    apply_layers_to_output(meta, "final.mp3", kind="final")
    store.save_meta(journey_id, meta)
    return meta


def _publish_candidate_as_final(meta: dict, out_dir: Path, candidate_file: str) -> None:
    """把候選發成 final，並帶上乾淨底檔，之後只從底檔混一次。"""
    src = out_dir / candidate_file
    dest = out_dir / "final.mp3"
    src_base = out_dir / f"{Path(candidate_file).stem}.base{Path(candidate_file).suffix}"
    dest_base = out_dir / "final.base.mp3"
    # 只採用該候選自己的乾淨底檔。沒有底檔時，僅在尚未混過的情況下把候選當乾淨來源。
    if not src_base.exists():
        cache = meta.get("layer_mix_cache") if isinstance(meta.get("layer_mix_cache"), dict) else {}
        already_mixed = any(str(k).startswith("candidate-") or k == "final" for k in cache)
        if already_mixed:
            raise RuntimeError("找不到這版的乾淨底檔，請重新製作")
        shutil.copy2(src, src_base)
    shutil.copy2(src_base, dest_base)
    shutil.copy2(src_base, dest)
    from app.ops.perf_settings import get as perf_get

    kind = f"candidate-{Path(candidate_file).stem[len('candidate_'):]}"
    previous_cache = meta.get("layer_mix_cache")
    previous_candidate = previous_cache.get(kind) if isinstance(previous_cache, dict) else None
    previous_report = meta.get("layer_mix_report")
    merge_live_layer_state(meta)
    from app.journey.layers import reuse_candidate_mix

    if perf_get().get("reuse_mix") and previous_candidate:
        # The candidate mix may not have been saved to disk yet.
        # reuse_candidate_mix still verifies it against the latest recordings.
        current_cache = meta.get("layer_mix_cache")
        current_cache = dict(current_cache) if isinstance(current_cache, dict) else {}
        if kind not in current_cache:
            current_cache[kind] = previous_candidate
            meta["layer_mix_cache"] = current_cache
            if not meta.get("layer_mix_report") and previous_report:
                meta["layer_mix_report"] = previous_report

    if not reuse_candidate_mix(meta, candidate_file):
        apply_layers_to_output(meta, "final.mp3", kind="final")


def pick_final_candidate(journey_id: str, choice: str) -> dict:
    """舊旅程（曾一次做多版）從候選中選定一首寫入 final.mp3。"""
    from app.bridge.common import client_enabled

    if client_enabled():
        from app.bridge.client import execute

        return execute(journey_id, "pick_final", args={"choice": choice})
    meta = store.load_meta(journey_id)
    cands = meta.get("final_candidates") or []
    if not cands:
        raise RuntimeError("尚無可選版本")
    choice = str(choice or "").strip().lower()
    picked = None
    for c in cands:
        if str(c.get("id")).lower() == choice:
            picked = c
            break
    if not picked and choice.isdigit():
        idx = int(choice)
        if 0 <= idx < len(cands):
            picked = cands[idx]
    if not picked:
        raise RuntimeError("請選擇有效的版本")
    src = store.output_dir(journey_id) / picked["file"]
    if not src.exists():
        raise RuntimeError("選中的音檔不存在")
    meta["final_candidates"] = cands
    merge_live_layer_state(meta)
    _publish_candidate_as_final(meta, store.output_dir(journey_id), picked["file"])
    meta["final_file"] = "final.mp3"
    meta["final_choice"] = picked["id"]
    meta["status"] = "done"
    meta["share_public"] = True
    meta["error"] = None
    store.save_meta(journey_id, meta)
    return meta


def run_finalize_voice(journey_id: str) -> dict:
    """在已有 AI 版的前提下，另存聲紋版（不覆蓋 final_file）。"""
    from app.bridge.common import client_enabled

    if client_enabled():
        from app.bridge.client import execute

        return execute(journey_id, "finalize_voice")
    meta = store.load_meta(journey_id)
    if not meta.get("notes") or not meta.get("lyrics"):
        raise RuntimeError("請先完成創作")
    if not meta.get("final_file"):
        raise RuntimeError("請先完成 AI 版本")
    consent = meta.get("voiceprint_consent") or {}
    if not consent.get("accepted"):
        raise RuntimeError("請先同意個資說明後再錄製自己的聲音")
    vp = store.load_voiceprint_manifest(journey_id)
    if len(vp.get("lines") or []) < 2:
        raise RuntimeError("請先錄下至少兩句你的聲音")

    meta["status"] = "finalizing"
    meta["error"] = None
    meta["compose_steps"] = []
    meta["finalize_progress"] = {"pct": 0, "label": "準備製作"}
    store.save_meta(journey_id, meta)
    _set_finalize_progress(meta, 8, "準備製作")

    final_path = _render_arrangement(meta, vocal_mode="voiceprint")
    out_name = "final-voice" + Path(final_path).suffix
    dest_file = store.output_dir(journey_id) / out_name
    shutil.copyfile(final_path, dest_file)
    base = dest_file.with_name(f"{dest_file.stem}.base{dest_file.suffix}")
    if base.exists():
        base.unlink()
    meta["final_voice_file"] = out_name
    ensure_clean_base(store.output_dir(journey_id), out_name)
    merge_live_layer_state(meta)
    apply_layers_to_output(meta, out_name, kind="final-voice")
    meta["status"] = "done"
    meta["share_public"] = True
    _set_finalize_progress(meta, 100, "完成")
    return meta


def _route_label(dest: dict, route_id: Optional[str]) -> str:
    for r in dest.get("routes", []):
        if r.get("id") == route_id:
            return r.get("label") or ""
    return ""


def _generate_lyrics(keywords: List[str], style: str, *, recipient: str = "", memory: str = "", strict: bool = False, personal: Optional[dict] = None) -> dict:
    """複用 LM／模板作詞邏輯（與 /generate-lyrics-ai 相同策略）。"""
    from app.bridge.common import BridgeError, client_enabled

    if client_enabled():
        raise BridgeError("請透過旅行網站使用本機 LM Studio 作詞。")
    import requests
    from app.lyrics.ai_writer import build_lyrics_prompts, parse_lyrics_from_message

    # 旅行語氣：在 keywords 已含地點／故事
    system_prompt, user_prompt = build_lyrics_prompts(keywords, style)
    system_prompt = (
        "你正在為一趟真實的蘇澳／台灣海岸旅行寫專屬歌曲。\n"
        "歌詞要像遊客會帶走的紀念，溫暖、有畫面，不要科技詞彙。\n\n"
        + system_prompt
    )

    if personal is not None:
        system_prompt = system_prompt.replace(
            "你正在為一趟真實的蘇澳／台灣海岸旅行寫專屬歌曲。\n"
            "歌詞要像遊客會帶走的紀念，溫暖、有畫面，不要科技詞彙。",
            "你正在為一位遊客寫專屬歌曲。\n"
            "歌詞要像遊客會帶走的紀念，溫暖、有畫面，不要科技詞彙。",
        ).replace("擅長把旅行關鍵字寫成", "擅長把個人關鍵字寫成")
        system_prompt += (
            "\n請以遊客提供的對象、心情、想說的話和關鍵字為主題。"
            "除非遊客自己提到，否則不要加入特定地名、景點或旅行路線。"
        )
        if personal.get("nickname"):
            user_prompt += f"\n創作這首歌的人：{personal['nickname']}"
        if personal.get("feelings"):
            user_prompt += f"\n今天的心情：{'、'.join(personal['feelings'])}"

    if recipient:
        user_prompt += f"\n這首歌想送給：{recipient}。請把這份心意自然寫進歌詞。"
    if memory:
        if personal is not None:
            user_prompt += f"\n遊客想說的話：{memory}"
        else:
            user_prompt += f"\n旅人留下的回憶：{memory}"

    from app.ops.native_log import append_native_log, native_only

    lm_urls = []
    if os.getenv("LM_STUDIO_URL"):
        lm_urls = [os.getenv("LM_STUDIO_URL")]
    elif os.getenv("LM_STUDIO_URLS"):
        lm_urls = [u.strip() for u in os.getenv("LM_STUDIO_URLS").split(",") if u.strip()]
    else:
        lm_urls = [
            "http://127.0.0.1:1234/v1/chat/completions",
            "https://tactually-venerable-inez.ngrok-free.dev/lm/v1/chat/completions",
        ]
    if native_only():
        lm_urls = [u for u in lm_urls if "127.0.0.1" in u or "localhost" in u]
        if not lm_urls:
            raise RuntimeError("原生驗收只允許本機 LM Studio，目前沒有本機網址")
    model = os.getenv("LM_STUDIO_MODEL", "google/gemma-3-12b")
    max_tokens = int(os.getenv("LM_STUDIO_MAX_TOKENS", "1024"))

    from app.lyrics.generator import generate_lyrics as gen_lyrics
    from app.lyrics.prosody import optimize_lyrics
    from app.ops.metering import extract_openai_usage

    partial = None
    last_error = ""
    started = __import__("time").time()
    for url in lm_urls:
        # 少了主歌二／橋段就會退回 45 秒短歌，同一網址多問一次
        for _attempt in range(2):
            try:
                resp = requests.post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "ngrok-skip-browser-warning": "1",
                        "X-Automusic-Lm-Token": os.getenv("LM_PROXY_TOKEN", ""),
                    },
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        "temperature": 0.9,
                        "max_tokens": max_tokens,
                    },
                    timeout=(4, 300),
                )
                if resp.status_code != 200:
                    last_error = f"HTTP {resp.status_code}"
                    break
                payload = resp.json()
                from app.bridge.common import BridgeError, worker_enabled

                if worker_enabled():
                    from app.bridge.worker import CURRENT_JOB, log

                    job = CURRENT_JOB.get() or {}
                    log({
                        "event": "lm_call",
                        "job": job.get("id"),
                        "journey_id": job.get("journey_id"),
                        "url": url,
                        "http_status": resp.status_code,
                        "model": payload.get("model"),
                        "response_id": payload.get("id"),
                        "usage": payload.get("usage"),
                        "elapsed_ms": int((__import__("time").time() - started) * 1000),
                    })
                    if payload.get("model") != "google/gemma-3-12b":
                        raise BridgeError("本機 LM Studio 回傳的模型與指定模型不符，已停止作詞。")
                parsed = parse_lyrics_from_message(payload["choices"][0]["message"])
                if not parsed:
                    last_error = "無法解析歌詞 JSON"
                    continue
                usage = extract_openai_usage(payload) or {}
                out = {**optimize_lyrics(parsed), "source": "lm_studio"}
                if usage:
                    out["llm_usage"] = {**usage, "model": model}
                if out.get("verse2") and out.get("bridge"):
                    append_native_log(
                        {
                            "engine": "lm_studio",
                            "ok": True,
                            "url": url,
                            "model": payload.get("model") or model,
                            "temperature": 0.9,
                            "max_tokens": max_tokens,
                            "elapsed_ms": int((__import__("time").time() - started) * 1000),
                            "usage": usage,
                            "source": "lm_studio",
                            "complete": True,
                        }
                    )
                    return out
                if partial is None:
                    partial = out
            except Exception as e:
                from app.bridge.common import BridgeError

                if isinstance(e, BridgeError):
                    raise
                last_error = str(e)
                print(f"[journey] lyrics LM fail ({url}): {e}")
                break
        if partial is not None:
            break

    if strict and not native_only():
        raise RuntimeError("本機 LM Studio 未能完成完整歌詞，請重試。")

    if native_only():
        append_native_log(
            {
                "engine": "lm_studio",
                "ok": False,
                "model": model,
                "temperature": 0.9,
                "max_tokens": max_tokens,
                "elapsed_ms": int((__import__("time").time() - started) * 1000),
                "error": last_error or "本機 LM Studio 沒有寫出完整主歌二與橋段",
                "source": "lm_studio",
            }
        )
        raise RuntimeError(
            "本機 LM Studio 作詞失敗，原生驗收不會改用模板歌詞。"
            + (f" {last_error}" if last_error else "")
        )

    if partial is not None:
        filler = gen_lyrics(keywords, "溫暖")
        for section in ("verse2", "bridge"):
            if not partial.get(section):
                partial[section] = filler[section]
        return partial

    result = gen_lyrics(keywords, "溫暖")
    polished = optimize_lyrics(
        {"title": (keywords[0] if keywords else "旅行") + "之歌", **result}
    )
    return {**polished, "source": "template"}


def _mix_vocal_into_acc(acc, vocal, apply_reverb):
    import numpy as np

    vocal = apply_reverb(vocal)
    acc_rms = float(np.sqrt(np.mean(acc ** 2)))
    voc_rms = float(np.sqrt(np.mean(vocal[vocal != 0] ** 2))) if np.any(vocal != 0) else 0.0
    if voc_rms > 1e-6:
        vocal = vocal * (acc_rms * 1.25 / voc_rms)
    mix = acc * 0.8
    mix[:, 0] += vocal
    mix[:, 1] += vocal
    m = float(np.max(np.abs(mix)))
    if m > 0.99:
        mix = mix * (0.99 / m)
    return mix


def _render_arrangement(meta: dict, *, use_voiceprint: bool = False, vocal_mode: Optional[str] = None) -> str:
    """
    呼叫與 /render-audio 相同的核心路徑。
    vocal_mode:
      None / 搭配 use_voiceprint=False → 僅伴奏預覽
      "ai" → AI 歌手模板
      "voiceprint" → 使用者聲紋
    """
    from app.main import (
        find_fluidsynth,
        find_soundfont,
        compress_to_mp3,
        _render_midi_via_remote,
        RENDER_REMOTE_URLS,
    )
    from app.midi.generate_midi import generate_full_midi, compute_song_structure
    from app.audio.soundfont_render import (
        can_render_acoustic_locally,
        render_midi_to_wav,
    )
    import soundfile as sf
    import numpy as np

    if vocal_mode is None:
        vocal_mode = "voiceprint" if use_voiceprint else "preview"

    lyrics = meta["lyrics"]
    notes = meta["notes"]
    bpm = float(meta["bpm"])
    key = meta["key"]
    style = meta.get("engine_style")
    if meta.get("arrange_seed") is not None:
        seed = int(meta["arrange_seed"]) % (10**9)
    else:
        seed = abs(hash(meta["id"] + f"-{vocal_mode}")) % (10**9)
    duration = 60
    # AI 版：完整編曲＋主旋律（暫不走 DiffSinger，避免鬼聲）
    # voiceprint 版：關主旋律 MIDI，改混入人聲
    with_user_vocals = vocal_mode == "voiceprint"
    is_ai_final = vocal_mode == "ai"

    fluidsynth_bin = find_fluidsynth()
    if not fluidsynth_bin:
        raise RuntimeError("製作服務暫時忙碌，請稍後再試")
    if not find_soundfont():
        raise RuntimeError("製作服務暫時忙碌，請稍後再試")

    notes_list = [
        {"start": n["start"], "end": n["end"], "midi": n["midi"], "velocity": n.get("velocity", 90)}
        for n in notes
    ]
    lyrics_obj = {"verse": lyrics["verse"], "chorus": lyrics["chorus"]}

    if is_ai_final or with_user_vocals:
        _set_finalize_progress(meta, 25, "編排伴奏")

    midi_path = generate_full_midi(
        notes=notes_list,
        bpm=bpm,
        key=key,
        lyrics=lyrics_obj,
        chord_overrides=meta.get("chords"),
        seed=seed,
        melody_gain=0.0 if with_user_vocals else 1.0,
        style=style,
        duration_seconds=duration,
    )

    wav_path = tempfile.mktemp(prefix="journey_render_", suffix=".wav")
    use_lead = not with_user_vocals
    if not can_render_acoustic_locally() and RENDER_REMOTE_URLS:
        remote = _render_midi_via_remote(midi_path, use_lead_overlay=use_lead)
        if remote:
            shutil.copyfile(remote, wav_path)
            try:
                os.unlink(remote)
            except OSError:
                pass
        else:
            render_midi_to_wav(fluidsynth_bin, midi_path, wav_path, use_lead_overlay=use_lead)
    else:
        render_midi_to_wav(fluidsynth_bin, midi_path, wav_path, use_lead_overlay=use_lead)

    if is_ai_final:
        from app.voice.singer_templates import apply_arrangement_color, get_template

        _set_finalize_progress(meta, 55, "套用演奏風格")
        singer_id = meta.get("ai_singer_id") or get_template(None)["id"]
        try:
            audio, sr = sf.read(wav_path)
            colored = apply_arrangement_color(audio, singer_id)
            sf.write(wav_path, colored, sr)
        except Exception as e:
            print(f"[journey] arrangement color skip: {e}")
        _set_finalize_progress(meta, 85, "輸出成品")
        mp3 = compress_to_mp3(wav_path)
        return mp3 or wav_path

    if not with_user_vocals:
        mp3 = compress_to_mp3(wav_path)
        return mp3 or wav_path

    from app.voice.sing import build_vocal_track, apply_reverb, load_mono
    from app.voice import neural_vc, svs
    from app.voice.singer_templates import DIFFSINGER_NATIVE_MIDI

    jid = meta["id"]
    vp_dir = store.voiceprint_dir(jid)
    manifest = store.load_voiceprint_manifest(jid)

    acc, _ = sf.read(wav_path)
    if acc.ndim == 1:
        acc = np.stack([acc, acc], axis=1)
    structure = compute_song_structure(notes_list, bpm, target_seconds=duration)

    _set_finalize_progress(meta, 40, "AI 底稿代唱")
    vocal = None
    speaker_midi = float(DIFFSINGER_NATIVE_MIDI)
    from app.voice.sing import estimate_speaker_midi
    est = estimate_speaker_midi(vp_dir, manifest)
    if est is not None:
        speaker_midi = float(max(58.0, min(70.0, est)))

    if svs.is_available() or svs.SVS_REMOTE_URLS:
        vocal = svs.build_svs_vocal_track(
            notes=notes_list,
            bpm=bpm,
            structure=structure,
            lyrics=lyrics_obj,
            total_samples=len(acc),
            speaker_midi=speaker_midi,
        )

    if vocal is None:
        vocal = build_vocal_track(
            notes=notes_list,
            bpm=bpm,
            structure=structure,
            voiceprint_dir=vp_dir,
            manifest=manifest,
            total_samples=len(acc),
            lyrics=lyrics_obj,
        )

    if vocal is None:
        raise RuntimeError("還無法唱出這首歌，請確認已錄完幾句聲音")

    _set_finalize_progress(meta, 60, "套用你的聲音")
    ref_path = neural_vc.build_reference_wav(vp_dir, manifest)
    if ref_path and (neural_vc.is_available() or neural_vc.VC_REMOTE_URLS):
        src_path = tempfile.mktemp(prefix="journey_vocal_", suffix=".wav")
        sf.write(src_path, vocal, 44100)
        converted = neural_vc.convert_voice(src_path, ref_path)
        if converted:
            v = load_mono(converted, 44100)
            if len(v) < len(vocal):
                v = np.pad(v, (0, len(vocal) - len(v)))
            vocal = v[: len(vocal)]

    _set_finalize_progress(meta, 80, "混音處理")
    mix = _mix_vocal_into_acc(acc, vocal, apply_reverb)

    _set_finalize_progress(meta, 92, "輸出成品")
    sung = tempfile.mktemp(prefix="journey_sung_", suffix=".wav")
    sf.write(sung, mix, 44100)
    mp3 = compress_to_mp3(sung)
    return mp3 or sung
