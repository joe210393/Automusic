"""
旋律／節奏收音分析：保留原始起音、間隔、停頓與強弱。
不補造缺失的音，不以預設鼓點取代現場節奏。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import soundfile as sf

ANALYSIS_VERSION = "layers-v1"


def layers_enabled() -> bool:
    import os

    return os.getenv("JOURNEY_RECORDING_LAYERS", "1").strip().lower() in ("1", "true", "yes")


def load_mono(path: str) -> Tuple[np.ndarray, int]:
    audio, sr = sf.read(path, always_2d=False)
    audio = np.asarray(audio, dtype=np.float32)
    if audio.ndim > 1:
        audio = np.mean(audio, axis=1)
    return audio, int(sr)


def _envelope(x: np.ndarray, sr: int, win_ms: float = 8.0) -> np.ndarray:
    win = max(1, int(sr * win_ms / 1000.0))
    kernel = np.ones(win, dtype=np.float32) / win
    return np.convolve(np.abs(x), kernel, mode="same")


def detect_rhythm_events(audio: np.ndarray, sr: int) -> Dict[str, Any]:
    """偵測敲擊起音、相對強度、衰減與底噪。合併同一擊回音，保留連擊與長停頓。"""
    x = np.asarray(audio, dtype=np.float32)
    if x.size == 0:
        return {"usable": False, "reason": "錄音是空的", "events": [], "noise_floor": 0.0}

    env = _envelope(x, sr)
    peak = float(np.max(env)) if env.size else 0.0
    if peak < 1e-4:
        return {"usable": False, "reason": "錄音接近靜音", "events": [], "noise_floor": peak}

    noise = float(np.percentile(env, 20))
    thresh = max(noise * 4.0, peak * 0.18, 0.01)
    min_gap = int(sr * 0.055)  # 合併回音，仍保留連擊
    events: List[Dict[str, float]] = []
    i = 1
    n = len(env)
    while i < n - 1:
        if env[i] >= thresh and env[i] >= env[i - 1] and env[i] >= env[i + 1]:
            start = i
            # 往前找起音點
            while start > 0 and env[start] > thresh * 0.45:
                start -= 1
            end = i
            decay_level = env[i] * 0.25
            while end < n - 1 and env[end] > decay_level:
                end += 1
            strength = float(env[i])
            rel = strength / peak
            if not events or (start - int(events[-1]["sample"])) >= min_gap:
                events.append(
                    {
                        "time": start / sr,
                        "sample": float(start),
                        "strength": strength,
                        "rel_strength": rel,
                        "decay_sec": max(0.02, (end - start) / sr),
                    }
                )
            elif strength > events[-1]["strength"]:
                events[-1] = {
                    "time": start / sr,
                    "sample": float(start),
                    "strength": strength,
                    "rel_strength": rel,
                    "decay_sec": max(0.02, (end - start) / sr),
                }
            i += min_gap
            continue
        i += 1

    if len(events) < 2:
        return {
            "usable": False,
            "reason": "敲擊太少或太不清楚，請再錄一段有停頓的節奏",
            "events": events,
            "noise_floor": noise,
        }

    # 語音／持續噪音：過長能量平台且起音少
    voiced_ratio = float(np.mean(env > thresh * 0.6))
    if voiced_ratio > 0.55 and len(events) < 4:
        return {
            "usable": False,
            "reason": "比較像持續說話或環境聲，不像清楚的敲擊",
            "events": events,
            "noise_floor": noise,
        }

    return {
        "usable": True,
        "reason": "",
        "events": events,
        "noise_floor": noise,
        "peak": peak,
        "duration": len(x) / sr,
    }


def _zero_crossing_rate(x: np.ndarray) -> float:
    if x.size < 2:
        return 0.0
    return float(np.mean(np.abs(np.diff(np.signbit(x).astype(np.float32)))))


def speech_risk(audio: np.ndarray, sr: int) -> Dict[str, Any]:
    """粗估是否夾雜可辨識談話。無法安全分離時應略過。"""
    x = np.asarray(audio, dtype=np.float32)
    if x.size < sr // 5:
        return {"risk": False, "score": 0.0}
    # 語音常有中等過零率與持續能量；敲擊過零率較不穩、能量較稀疏
    frame = int(sr * 0.03)
    hop = int(sr * 0.015)
    zcrs = []
    energies = []
    for i in range(0, max(1, len(x) - frame), hop):
        frag = x[i : i + frame]
        zcrs.append(_zero_crossing_rate(frag))
        energies.append(float(np.mean(frag ** 2)))
    z = np.array(zcrs)
    e = np.array(energies)
    floor = float(np.percentile(e, 10))
    peak_e = float(np.max(e)) if e.size else 0.0
    # 敲擊有明顯動態；持續談話能量接近持平，不能再用中位數倍數當活躍門檻
    if peak_e > max(floor * 8.0, 1e-5):
        active = e > max(floor * 4.0, peak_e * 0.08, 1e-5)
    else:
        active = e > max(floor * 0.55, 1e-5)
    if not np.any(active):
        return {"risk": False, "undetermined": False, "score": 0.0, "active_ratio": 0.0}
    z_act = z[active]
    # 談話：活躍段過零率集中在語音帶，且活躍比例高
    mid_z = float(np.mean((z_act > 0.04) & (z_act < 0.22)))
    active_ratio = float(np.mean(active))
    score = mid_z * 0.7 + min(1.0, active_ratio) * 0.3
    risk = score >= 0.62 and active_ratio >= 0.35
    # 無法判定時也預設略過，避免把談話放進成品
    undetermined = (not risk) and score >= 0.42 and active_ratio >= 0.22
    return {
        "risk": risk,
        "undetermined": undetermined,
        "score": score,
        "active_ratio": active_ratio,
    }


def speech_should_skip(speech: Optional[dict]) -> bool:
    info = speech or {}
    return bool(info.get("risk") or info.get("undetermined"))


def between_hit_gap_rms(audio: np.ndarray, sr: int, events: List[dict]) -> float:
    """敲擊空隙的 RMS。乾淨敲擊接近靜音；夾雜談話會明顯升高。"""
    x = np.asarray(audio, dtype=np.float32)
    if x.size == 0 or sr <= 0:
        return 0.0
    mask = np.ones(len(x), dtype=bool)
    for ev in events or []:
        center = int(float(ev.get("time") or 0) * sr)
        a = max(0, center - int(0.04 * sr))
        b = min(len(x), center + int(0.18 * sr))
        mask[a:b] = False
    gap = x[mask]
    if gap.size < sr // 8:
        return 0.0
    return float(np.sqrt(np.mean(gap ** 2)))


def detect_melody_phrase(audio: np.ndarray, sr: int) -> Dict[str, Any]:
    """選取連續、可辨認的短句。音高不穩或只有噪音時不猜旋律。"""
    from app.audio.extract_notes import extract_notes_from_audio
    import tempfile
    from pathlib import Path

    x = np.asarray(audio, dtype=np.float32)
    duration = len(x) / sr if sr else 0.0
    if duration < 0.4:
        return {"usable": False, "reason": "旋律太短", "notes": []}

    speech = speech_risk(x, sr)
    # 寫暫存給既有單音偵測
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    try:
        sf.write(tmp.name, x, sr)
        extracted = extract_notes_from_audio(tmp.name)
    finally:
        Path(tmp.name).unlink(missing_ok=True)

    notes = [n for n in extracted.get("notes") or [] if n["end"] - n["start"] >= 0.08]
    # extract_notes 在完全沒音時會塞一個預設 C4，必須擋掉
    if len(notes) == 1 and notes[0]["midi"] == 60 and notes[0]["start"] <= 0.02:
        rms = float(np.sqrt(np.mean(x ** 2)))
        if rms < 0.02:
            notes = []

    if len(notes) < 2:
        return {"usable": False, "reason": "沒有聽出清楚的音高起伏，請再錄一小段", "notes": notes}

    pitches = [n["midi"] for n in notes]
    span = max(pitches) - min(pitches)
    # 單音反覆且幾乎無起伏：不像旋律短句
    if span < 1 and len(notes) < 4:
        return {"usable": False, "reason": "音高太平，聽不出旋律走向", "notes": notes}

    # 相鄰音跳動過大且雜亂 → 不穩
    jumps = [abs(pitches[i] - pitches[i - 1]) for i in range(1, len(pitches))]
    if jumps and float(np.median(jumps)) > 9:
        return {"usable": False, "reason": "音高不穩，請再錄乾淨一點的短句", "notes": notes}

    start = float(notes[0]["start"])
    end = float(notes[-1]["end"])
    rest_count = 0
    for a, b in zip(notes, notes[1:]):
        if b["start"] - a["end"] >= 0.12:
            rest_count += 1

    if speech_should_skip(speech):
        reason = (
            "疑似夾雜談話，無法安全分離，已略過這段旋律"
            if speech.get("risk")
            else "無法判定是否夾雜談話，已先略過這段旋律"
        )
        return {
            "usable": False,
            "reason": reason,
            "notes": notes,
            "speech": speech,
        }

    return {
        "usable": True,
        "reason": "",
        "notes": notes,
        "start": max(0.0, start - 0.02),
        "end": min(duration, end + 0.04),
        "pitch_span": span,
        "rest_count": rest_count,
        "speech": speech,
        "duration": duration,
    }


def extract_clip(audio: np.ndarray, sr: int, start: float, end: float, fade_ms: float = 8.0) -> np.ndarray:
    a = max(0, int(start * sr))
    b = min(len(audio), int(end * sr))
    clip = np.array(audio[a:b], dtype=np.float32)
    if clip.size == 0:
        return clip
    fade = min(len(clip) // 3, max(1, int(sr * fade_ms / 1000.0)))
    ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
    clip[:fade] *= ramp
    clip[-fade:] *= ramp[::-1]
    return clip


def rhythm_clip_from_events(audio: np.ndarray, sr: int, events: List[dict]) -> Tuple[np.ndarray, float, float]:
    if not events:
        return np.zeros(0, dtype=np.float32), 0.0, 0.0
    start = max(0.0, events[0]["time"] - 0.012)
    last = events[-1]
    end = min(len(audio) / sr, last["time"] + max(0.08, last.get("decay_sec", 0.08)) + 0.02)
    return extract_clip(audio, sr, start, end), start, end


def estimate_phrase_scale(event_times: List[float], song_bpm: Optional[float]) -> Dict[str, Any]:
    """整句等比例對齊成品速度；估不到穩定速度則保留原間距。"""
    if len(event_times) < 3 or not song_bpm:
        return {"scale": 1.0, "reliable": False, "phrase_bpm": None}
    iois = np.diff(np.array(event_times, dtype=np.float64))
    iois = iois[iois > 0.05]
    if iois.size == 0:
        return {"scale": 1.0, "reliable": False, "phrase_bpm": None}
    med = float(np.median(iois))
    if med <= 0:
        return {"scale": 1.0, "reliable": False, "phrase_bpm": None}
    # 若間隔變異過大，視為自由節奏
    cv = float(np.std(iois) / med)
    phrase_bpm = 60.0 / med
    while phrase_bpm > 160:
        phrase_bpm /= 2.0
    while phrase_bpm < 55:
        phrase_bpm *= 2.0
    if cv > 0.38:
        return {"scale": 1.0, "reliable": False, "phrase_bpm": phrase_bpm, "cv": cv}
    scale = float(phrase_bpm / float(song_bpm))
    scale = max(0.72, min(1.35, scale))
    return {"scale": scale, "reliable": True, "phrase_bpm": phrase_bpm, "cv": cv}


def analyze_file(path: str, role: str) -> Dict[str, Any]:
    audio, sr = load_mono(path)
    speech = speech_risk(audio, sr)
    base = {
        "analysis_version": ANALYSIS_VERSION,
        "role": role,
        "sample_rate": sr,
        "duration": len(audio) / sr if sr else 0.0,
        "speech": speech,
    }
    if role == "rhythm":
        det = detect_rhythm_events(audio, sr)
        clip, start, end = rhythm_clip_from_events(audio, sr, det.get("events") or [])
        usable = bool(det.get("usable"))
        reason = det.get("reason") or ""
        gap_rms = between_hit_gap_rms(audio, sr, det.get("events") or [])
        speech = {**speech, "gap_rms": gap_rms}
        if usable and (speech_should_skip(speech) or gap_rms >= 0.025):
            usable = False
            if speech.get("risk") or gap_rms >= 0.025:
                reason = "疑似夾雜談話，無法安全分離，已略過這段節奏"
            else:
                reason = "無法判定是否夾雜談話，已先略過這段節奏"
        return {
            **base,
            **det,
            "speech": speech,
            "usable": usable,
            "reason": reason,
            "clip_start": start,
            "clip_end": end,
            "clip_samples": int(len(clip)),
        }
    if role == "melody":
        det = detect_melody_phrase(audio, sr)
        return {**base, **det, "clip_start": det.get("start"), "clip_end": det.get("end")}
    return {**base, "usable": False, "reason": "未知角色"}
