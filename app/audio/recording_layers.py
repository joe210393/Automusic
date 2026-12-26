"""
旋律／節奏收音分析：保留原始起音、間隔、停頓與強弱。
不補造缺失的音，不以預設鼓點取代現場節奏。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import soundfile as sf

ANALYSIS_VERSION = "layers-v2"

import copy
import functools
import os
import threading
from collections import OrderedDict

_analysis_cache = OrderedDict()
_analysis_lock = threading.RLock()
_ANALYSIS_CACHE_MAX = 64


def _file_digest(path):
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _cached_analysis(fn):
    @functools.wraps(fn)
    def wrapped(path, *args, **kwargs):
        from app.ops.perf_settings import get

        if not get().get("cache_analysis"):
            return fn(path, *args, **kwargs)
        try:
            # Content-based key survives moving an uploaded temporary file.
            digest = _file_digest(path)
            key = (fn.__name__, digest, args, tuple(sorted(kwargs.items())))
        except (OSError, TypeError):
            return fn(path, *args, **kwargs)
        with _analysis_lock:
            if key in _analysis_cache:
                _analysis_cache.move_to_end(key)
                return copy.deepcopy(_analysis_cache[key])
        result = fn(path, *args, **kwargs)
        try:
            unchanged = _file_digest(path) == digest
        except OSError:
            unchanged = False
        if unchanged:
            with _analysis_lock:
                _analysis_cache[key] = copy.deepcopy(result)
                _analysis_cache.move_to_end(key)
                while len(_analysis_cache) > _ANALYSIS_CACHE_MAX:
                    _analysis_cache.popitem(last=False)
        return result
    return wrapped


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
    # 全域門檻保留強擊；弱擊改看局部峰值，避免只抓到最大的幾下
    thresh = max(noise * 3.2, peak * 0.05, 0.008)
    min_gap = int(sr * 0.09)  # 合併回音，仍保留連擊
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
            # 局部突起不夠明顯的，多半是桌面回音或底噪
            local_floor = float(np.median(env[max(0, i - int(sr * 0.08)) : i + 1]))
            if strength < max(thresh, local_floor * 1.8) and rel < 0.12:
                i += 1
                continue
            if not events or (start - int(events[-1]["sample"])) >= min_gap:
                events.append(
                    {
                        "time": start / sr,
                        "sample": float(start),
                        "strength": strength,
                        "rel_strength": rel,
                        "weak": rel < 0.18,
                        "decay_sec": max(0.02, (end - start) / sr),
                    }
                )
            elif strength > events[-1]["strength"]:
                events[-1] = {
                    "time": start / sr,
                    "sample": float(start),
                    "strength": strength,
                    "rel_strength": rel,
                    "weak": rel < 0.18,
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
        high = extract_high_notes(x, sr)
        if len(high) >= 2:
            notes = high
        else:
            return {"usable": False, "reason": "沒有聽出清楚的音高起伏，請再錄一小段", "notes": notes or high}

    pitches = [n["midi"] for n in notes]
    span = max(pitches) - min(pitches)
    # 單音反覆且幾乎無起伏：不像旋律短句
    if span < 1 and len(notes) < 4:
        return {"usable": False, "reason": "音高太平，聽不出旋律走向", "notes": notes}

    rhythm = detect_rhythm_events(x, sr)
    rhythm_times = [float(e["time"]) for e in (rhythm.get("events") or [])]
    durations = [float(n["end"]) - float(n["start"]) for n in notes]
    near_hits = 0
    for n in notes:
        if any(abs(float(n["start"]) - t) <= 0.12 for t in rhythm_times):
            near_hits += 1
    if (
        len(rhythm_times) >= 3
        and notes
        and near_hits >= max(2, int(0.6 * len(notes)))
        and float(np.median(durations)) < 0.20
        and span <= 3
    ):
        return {
            "usable": False,
            "reason": "比較像敲擊，不像有音高起伏的旋律短句",
            "notes": notes,
            "speech": speech,
        }

    # 長停頓切成句子，只取較清楚的一句，避免把整段空白選進去
    phrases = [[notes[0]]]
    for prev, cur in zip(notes, notes[1:]):
        if float(cur["start"]) - float(prev["end"]) >= 0.8:
            phrases.append([cur])
        else:
            phrases[-1].append(cur)
    phrase_count = len(phrases)
    if phrase_count > 1:
        def _phrase_score(group):
            a = int(float(group[0]["start"]) * sr)
            b = min(len(x), int(float(group[-1]["end"]) * sr))
            energy = float(np.sqrt(np.mean(x[a:b] ** 2))) if b > a else 0.0
            return (len(group), energy)
        notes = max(phrases, key=_phrase_score)
        pitches = [n["midi"] for n in notes]
        span = max(pitches) - min(pitches)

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
        "phrase_count": phrase_count,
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
    clip = extract_clip(audio, sr, start, end)
    # 保留間距，但把擊點窗外的空隙壓低，避免把空隙談話一起帶入
    if clip.size and events:
        mask = np.zeros(len(clip), dtype=np.float32)
        for ev in events:
            center = int((float(ev["time"]) - start) * sr)
            a = max(0, center - int(0.012 * sr))
            b = min(len(clip), center + int(max(0.08, float(ev.get("decay_sec") or 0.08)) * sr) + int(0.02 * sr))
            mask[a:b] = 1.0
        # 短淡化，避免硬切
        fade = max(1, int(sr * 0.008))
        kernel = np.ones(fade, dtype=np.float32) / fade
        mask = np.convolve(mask, kernel, mode="same")
        clip = clip * np.clip(mask, 0.0, 1.0)
    return clip, start, end


def _spectral_flatness(audio: np.ndarray, sr: int) -> float:
    x = np.asarray(audio, dtype=np.float32)
    frame = 2048
    hop = 1024
    if len(x) < frame or sr <= 0:
        return 0.0
    window = np.hanning(frame).astype(np.float32)
    vals = []
    for i in range(0, len(x) - frame + 1, hop):
        mag = np.abs(np.fft.rfft(x[i : i + frame] * window)) + 1e-12
        vals.append(float(np.exp(np.mean(np.log(mag))) / np.mean(mag)))
    return float(np.median(vals)) if vals else 0.0


def texture_kind(audio: np.ndarray, sr: int) -> str:
    """分辨敲擊、連續環境聲與其他。不依檔名。"""
    x = np.asarray(audio, dtype=np.float32)
    if x.size < sr // 4:
        return "unknown"
    env = _envelope(x, sr)
    peak = float(np.max(env)) if env.size else 0.0
    if peak < 1e-4:
        return "silence"
    active = float(np.mean(env > peak * 0.18))
    sustain = float(np.mean(env) / peak)
    flat = _spectral_flatness(x, sr)
    # 流水／環境底噪：有持續能量、偏雜訊；旋律純音平坦度接近 0，不會被當成流水
    if sustain >= 0.10 and active >= 0.15 and flat >= 0.25:
        return "continuous"
    return "percussive"


def continuous_clip_bounds(audio: np.ndarray, sr: int, max_sec: float = 2.4) -> Tuple[float, float]:
    """連續聲只取一小段自然起伏，不整檔疊進歌曲。"""
    x = np.asarray(audio, dtype=np.float32)
    duration = len(x) / sr if sr else 0.0
    if duration <= max_sec:
        return 0.0, duration
    win = int(max_sec * sr)
    hop = max(1, int(0.2 * sr))
    best_i = 0
    best_score = -1.0
    for i in range(0, max(1, len(x) - win), hop):
        frag = x[i : i + win]
        rms = float(np.sqrt(np.mean(frag ** 2)))
        # 偏好有起伏、但不要爆音的一段
        score = rms * (1.0 + float(np.std(frag)))
        if score > best_score:
            best_score = score
            best_i = i
    start = best_i / sr
    return start, min(duration, start + max_sec)


def extract_high_notes(audio: np.ndarray, sr: int) -> List[dict]:
    """補抓高於舊上限的短音，例如鳥鳴。沒把握就回空。"""
    x = np.asarray(audio, dtype=np.float32)
    frame = 2048
    hop = 512
    if len(x) < frame:
        return []
    window = np.hanning(frame).astype(np.float32)
    freqs = np.fft.rfftfreq(frame, d=1.0 / sr)
    notes = []
    current = None
    start_t = 0.0
    last_t = 0.0
    for i in range(0, len(x) - frame, hop):
        frag = x[i : i + frame] * window
        mag = np.abs(np.fft.rfft(frag))
        # 鳥鳴常在 1.5kHz 以上
        band = (freqs >= 1200) & (freqs <= 8000)
        if not np.any(band):
            continue
        idx = int(np.argmax(mag[band]))
        freq = float(freqs[band][idx])
        energy = float(np.mean(frag ** 2))
        t = i / sr
        midi = int(round(69 + 12 * np.log2(freq / 440.0))) if freq > 0 else 0
        voiced = energy > 1e-5 and 72 <= midi <= 108
        if voiced:
            if current is None:
                current = midi
                start_t = t
            elif abs(midi - current) >= 2:
                if t - start_t >= 0.06:
                    notes.append({"start": start_t, "end": t, "midi": current, "velocity": 80})
                current = midi
                start_t = t
            last_t = t + frame / sr
        elif current is not None:
            if last_t - start_t >= 0.06:
                notes.append({"start": start_t, "end": last_t, "midi": current, "velocity": 80})
            current = None
    if current is not None and last_t - start_t >= 0.06:
        notes.append({"start": start_t, "end": last_t, "midi": current, "velocity": 80})
    return notes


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


def mix_class_for(role: Optional[str], analysis: Optional[dict]) -> str:
    """把收音分成節奏、旋律、環境三類。優先看聲音內容，不看檔名。"""
    info = analysis or {}
    content = info.get("content_class")
    if content in ("rhythm", "melody", "environment", "skip"):
        return "environment" if content == "skip" else content
    if info.get("source_kind") == "continuous" or info.get("texture") == "continuous":
        return "environment"
    if role == "rhythm":
        return "rhythm"
    if role == "melody":
        return "melody"
    return "environment"


@_cached_analysis
def classify_by_content(path: str) -> Dict[str, Any]:
    """只依實際聲音內容分類，不看上傳欄位或檔名。"""
    audio, sr = load_mono(path)
    speech = speech_risk(audio, sr)
    texture = texture_kind(audio, sr)
    rhythm = analyze_file(path, "rhythm")
    melody = analyze_file(path, "melody")
    notes = melody.get("notes") or []
    pitches = [int(n["midi"]) for n in notes if n.get("midi") is not None]
    span = (max(pitches) - min(pitches)) if pitches else 0
    median_midi = int(np.median(pitches)) if pitches else 0
    durations = [float(n["end"]) - float(n["start"]) for n in notes if n.get("end") and n.get("start")]
    mean_dur = float(np.mean(durations)) if durations else 0.0
    reason = ""
    usable = True
    if speech_should_skip(speech) or speech_should_skip(rhythm.get("speech")) or speech_should_skip(melody.get("speech")):
        content = "skip"
        usable = False
        reason = "疑似夾雜談話，無法安全分離，已略過"
    elif texture == "continuous" or rhythm.get("source_kind") == "continuous" or melody.get("source_kind") == "continuous":
        content = "environment"
        usable = bool(rhythm.get("usable") or melody.get("usable"))
        reason = "" if usable else (rhythm.get("reason") or melody.get("reason") or "環境聲未採用")
    elif melody.get("usable") and (span >= 3 or median_midi >= 84 or mean_dur >= 0.12):
        content = "melody"
    elif rhythm.get("usable"):
        content = "rhythm"
    elif melody.get("usable"):
        content = "melody"
    else:
        content = "skip"
        usable = False
        reason = rhythm.get("reason") or melody.get("reason") or "無法依聲音內容分類"
    chosen = melody if content == "melody" else rhythm if content in ("rhythm", "environment") else melody
    return {
        "content_class": content,
        "usable": usable and content != "skip",
        "reason": reason,
        "speech": speech,
        "texture": texture,
        "rhythm": rhythm,
        "melody": melody,
        "analysis": {**chosen, "content_class": content, "usable": usable and content != "skip", "reason": reason or chosen.get("reason") or ""},
        "sample_rate": sr,
        "duration": len(audio) / sr if sr else 0.0,
        "pitch_span": span,
        "median_midi": median_midi,
    }


@_cached_analysis
def analyze_file(path: str, role: str) -> Dict[str, Any]:
    audio, sr = load_mono(path)
    speech = speech_risk(audio, sr)
    texture = texture_kind(audio, sr)
    base = {
        "analysis_version": ANALYSIS_VERSION,
        "role": role,
        "sample_rate": sr,
        "duration": len(audio) / sr if sr else 0.0,
        "speech": speech,
        "texture": texture,
    }
    if texture == "continuous" and role in ("rhythm", "melody"):
        start, end = continuous_clip_bounds(audio, sr)
        usable = not speech_should_skip(speech)
        reason = ""
        if speech_should_skip(speech):
            reason = "疑似夾雜談話或干擾，無法安全分離，已略過這段連續聲"
        elif end - start < 0.6:
            usable = False
            reason = "連續聲太短，沒有可用片段"
        return {
            **base,
            "usable": usable,
            "reason": reason,
            "events": [],
            "notes": [],
            "clip_start": start,
            "clip_end": end,
            "source_kind": "continuous",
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
