"""
把已選旋律／節奏／環境素材混進乾淨底檔。
每次從底檔重混，不疊在已混音檔上。不呼叫歌曲生成服務。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import soundfile as sf

from app.audio.recording_layers import (
    classify_by_content,
    estimate_phrase_scale,
    extract_clip,
    layers_enabled,
    load_mono,
    mix_class_for,
    rhythm_clip_from_events,
)

DEFAULT_MIX = {
    "enabled": True,
    "profile": "natural",
    "rhythm_gain": 0.34,
    "melody_gain": 0.22,
    "environment_gain": 0.20,
    "rhythm_mute": False,
    "melody_mute": False,
    "environment_mute": False,
    # intro：只放一段；background：再放一次；phrases：樂句間重複 3～5 次，不整曲循環
    "rhythm_layout": "journey",
    "rhythm_repeats": 4,
    "environment_sections": 3,
    "hit_range_db": 12.0,
}

PROFILE_TARGETS = {
    "natural": {
        "rhythm_rms": 0.14,
        "melody_rms": 0.12,
        "env_sparse": 0.11,
        "env_vocal": 0.04,
        "overlay_peak": 0.22,
    },
    "presence": {
        "rhythm_rms": 0.22,
        "melody_rms": 0.18,
        "env_sparse": 0.18,
        "env_vocal": 0.065,
        "overlay_peak": 0.32,
    },
    "legacy": {
        "rhythm_rms": 0.10,
        "melody_rms": 0.08,
        "env_sparse": 0.06,
        "env_vocal": 0.025,
        "overlay_peak": 0.18,
    },
}


def mix_settings(meta: Optional[dict] = None) -> dict:
    raw = (meta or {}).get("layer_mix") if isinstance((meta or {}).get("layer_mix"), dict) else {}
    out = dict(DEFAULT_MIX)
    out.update({k: raw[k] for k in DEFAULT_MIX if k in raw})
    profile = str(out.get("profile") or "natural")
    if profile not in PROFILE_TARGETS:
        profile = "natural"
    out["profile"] = profile
    layout = str(out.get("rhythm_layout") or "journey")
    if layout not in ("intro", "background", "phrases", "journey"):
        layout = "journey"
    out["rhythm_layout"] = layout
    repeats = int(out.get("rhythm_repeats") or 4)
    out["rhythm_repeats"] = max(1, min(5, repeats))
    sections = int(out.get("environment_sections") or 3)
    out["environment_sections"] = max(2, min(4, sections))
    hit_range = float(out.get("hit_range_db") or 12.0)
    out["hit_range_db"] = max(10.0, min(14.0, hit_range))
    return out


def profile_targets(settings: dict) -> dict:
    return dict(PROFILE_TARGETS.get(str(settings.get("profile") or "natural"), PROFILE_TARGETS["natural"]))


def _ffmpeg() -> Optional[str]:
    from app.main import find_ffmpeg

    return find_ffmpeg()


def decode_audio(path: Path) -> Tuple[np.ndarray, int]:
    path = Path(path)
    if path.suffix.lower() == ".wav":
        audio, sr = sf.read(str(path), always_2d=True)
        return np.asarray(audio, dtype=np.float32), int(sr)
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        raise RuntimeError("需要 ffmpeg 才能讀取成品音檔")
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    try:
        subprocess.run(
            [ffmpeg, "-y", "-i", str(path), "-ac", "2", tmp.name],
            check=True,
            capture_output=True,
            timeout=120,
        )
        audio, sr = sf.read(tmp.name, always_2d=True)
        return np.asarray(audio, dtype=np.float32), int(sr)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def encode_mp3(wav_path: Path, mp3_path: Path, bitrate: str = "192k") -> Path:
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        raise RuntimeError("需要 ffmpeg 才能輸出 MP3")
    tmp = mp3_path.with_suffix(".tmp.mp3")
    subprocess.run(
        [ffmpeg, "-y", "-i", str(wav_path), "-codec:a", "libmp3lame", "-b:a", bitrate, str(tmp)],
        check=True,
        capture_output=True,
        timeout=120,
    )
    os.replace(tmp, mp3_path)
    return mp3_path


def _to_stereo(x: np.ndarray) -> np.ndarray:
    if x.ndim == 1:
        return np.stack([x, x], axis=1)
    if x.shape[1] == 1:
        return np.repeat(x, 2, axis=1)
    return x[:, :2]


def _rms(x: np.ndarray) -> float:
    if x.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(x.astype(np.float32)))))


def _rms_envelope(mono: np.ndarray, sr: int, hop_sec: float = 0.25) -> np.ndarray:
    hop = max(1, int(sr * hop_sec))
    n = int(np.ceil(len(mono) / hop))
    env = np.zeros(n, dtype=np.float32)
    for i in range(n):
        frag = mono[i * hop : (i + 1) * hop]
        env[i] = float(np.sqrt(np.mean(frag ** 2))) if frag.size else 0.0
    return env


def find_placement(base: np.ndarray, sr: int, clip_len: int, prefer: str) -> int:
    """依底檔能量找有空間的位置。旋律優先人聲較弱處，節奏可放其他段落。"""
    starts = find_repeat_placements(base, sr, clip_len, count=2 if prefer == "rhythm" else 1, prefer=prefer)
    return int(starts[0]) if starts else 0


def find_later_placement(base: np.ndarray, sr: int, clip_len: int, avoid_starts: List[int]) -> Optional[int]:
    """在主歌之後找第二個可聽位置。只多放一次，不整曲循環。"""
    starts = find_repeat_placements(
        base,
        sr,
        clip_len,
        count=2,
        prefer="rhythm",
        avoid_starts=avoid_starts,
        region=(0.38, 0.72),
    )
    for start in starts:
        if all(abs(start - prev) >= clip_len + int(sr * 0.6) for prev in avoid_starts):
            return int(start)
    return None


def find_repeat_placements(
    base: np.ndarray,
    sr: int,
    clip_len: int,
    *,
    count: int,
    prefer: str,
    avoid_starts: Optional[List[int]] = None,
    region: Optional[Tuple[float, float]] = None,
) -> List[int]:
    stereo = _to_stereo(base)
    mono = np.mean(stereo, axis=1)
    env = _rms_envelope(mono, sr)
    if env.size == 0 or clip_len <= 0 or count <= 0:
        return [0]
    hop = max(1, int(sr * 0.25))
    need = max(1, int(np.ceil(clip_len / hop)))
    max_start = max(0, len(mono) - clip_len - int(sr * 0.8))
    if max_start <= 0:
        return [0]
    lo_ratio, hi_ratio = region or (0.02, 0.86)
    lo = int(len(mono) * lo_ratio)
    hi = min(max_start, int(len(mono) * hi_ratio))
    avoid = list(avoid_starts or [])
    min_gap = clip_len + int(sr * (6.0 if prefer != "environment" else 4.0))
    windows: List[Tuple[float, int]] = []
    start_i = max(1, int(lo / hop))
    end_i = max(start_i + 1, min(len(env) - need, int(hi / hop) + 1))
    for i in range(start_i, end_i):
        start = i * hop
        if start > hi:
            break
        window = env[i : i + need]
        energy = float(np.mean(window)) if window.size else 0.0
        tail_penalty = 0.08 if start > len(mono) * 0.84 else 0.0
        intro_bonus = -0.02 if prefer in ("rhythm", "melody") and start < len(mono) * 0.18 else 0.0
        windows.append((energy + tail_penalty + intro_bonus, start))
    windows.sort()
    chosen: List[int] = []
    # 先把歌曲切成幾段，每段挑一個空隙，避免全部擠在同一處
    bands = max(1, count)
    span = max(1, hi - lo)
    for band in range(bands):
        band_lo = lo + int(span * band / bands)
        band_hi = lo + int(span * (band + 1) / bands)
        candidates = [
            (score, start)
            for score, start in windows
            if band_lo <= start <= max(band_lo, band_hi - clip_len)
        ]
        if prefer == "melody":
            candidates.sort()
        elif prefer == "environment":
            candidates.sort()
        else:
            candidates.sort()
        for _, start in candidates:
            if any(abs(start - prev) < min_gap for prev in chosen + avoid):
                continue
            chosen.append(int(start))
            break
    if not chosen:
        chosen = [int(min(max_start, windows[0][1] if windows else int(sr * 0.4)))]
    chosen.sort()
    return chosen[:count]


def _low_density_regions(base: np.ndarray, sr: int, thresh: float = 0.06) -> List[Tuple[int, int]]:
    dens = _density_curve(base, sr)
    win = max(1, int(sr * 0.4))
    hop = max(1, int(sr * 0.2))
    flags = []
    times = []
    for i in range(0, max(1, len(dens) - win), hop):
        flags.append(float(np.mean(dens[i : i + win])) <= thresh)
        times.append(i)
    regions: List[Tuple[int, int]] = []
    start = None
    for flag, t in zip(flags, times):
        if flag and start is None:
            start = t
        elif not flag and start is not None:
            regions.append((start, t))
            start = None
    if start is not None:
        regions.append((start, len(dens)))
    return regions


def find_journey_environment_placements(base: np.ndarray, sr: int, clip_len: int) -> List[int]:
    """前奏先給環境聲，尾奏再呼應；中段只在人聲疏處補一次。"""
    n = len(_to_stereo(base))
    max_start = max(0, n - clip_len - int(sr * 0.6))
    intro = min(max_start, int(sr * 0.18))
    regions = _low_density_regions(base, sr)
    outro = max_start
    for a, b in reversed(regions):
        if a > n * 0.72 and (b - a) >= int(sr * 2.5):
            outro = min(max_start, a)
            break
    starts = [intro]
    if outro - intro > clip_len + int(sr * 8):
        starts.append(int(outro))
    # 間奏留給節奏或旋律，環境聲不佔中段
    starts = sorted(set(starts))
    return starts[:2]


def find_journey_rhythm_placements(base: np.ndarray, sr: int, clip_len: int, count: int) -> List[int]:
    """間奏優先放完整節奏，其餘放在人聲較疏的段落。"""
    n = len(_to_stereo(base))
    max_start = max(0, n - clip_len - int(sr * 0.6))
    regions = _low_density_regions(base, sr, thresh=0.05)
    interludes = []
    for a, b in regions:
        if a < n * 0.22 or a > n * 0.78:
            continue
        if (b - a) >= int(sr * 2.8):
            interludes.append(a)
    starts: List[int] = []
    for pos in interludes:
        start = int(min(max_start, pos))
        if all(abs(start - prev) >= clip_len + int(sr * 5) for prev in starts):
            starts.append(start)
        if len(starts) >= count:
            break
    if len(starts) < count:
        extra = find_repeat_placements(
            base,
            sr,
            clip_len,
            count=count,
            prefer="rhythm",
            avoid_starts=starts,
            region=(0.18, 0.82),
        )
        for start in extra:
            if all(abs(start - prev) >= clip_len + int(sr * 5) for prev in starts):
                starts.append(int(start))
            if len(starts) >= count:
                break
    if not starts:
        starts = [min(max_start, int(sr * 0.4))]
    return sorted(starts)[:count]


def compress_hit_dynamics(
    clip: np.ndarray,
    sr: int,
    events: List[dict],
    source_start: float,
    target_db: float = 12.0,
) -> Tuple[np.ndarray, List[dict]]:
    """逐擊收斂動態：保留時間、停頓與強弱排序，只處理擊點窗，不抬空隙底噪。"""
    if clip.size == 0 or not events:
        return clip, []
    windows = []
    for idx, ev in enumerate(events):
        center = int((float(ev["time"]) - source_start) * sr)
        a = max(0, center - int(0.008 * sr))
        b = min(len(clip), center + int(max(0.07, float(ev.get("decay_sec") or 0.08)) * sr) + int(0.015 * sr))
        frag = clip[a:b]
        peak = float(np.max(np.abs(frag))) if frag.size else 0.0
        rms = float(np.sqrt(np.mean(frag ** 2))) if frag.size else 0.0
        windows.append({"index": idx + 1, "time": float(ev["time"]), "a": a, "b": b, "peak": peak, "rms": rms})
    peaks = [w["peak"] for w in windows if w["peak"] > 1e-5]
    if len(peaks) < 2:
        return clip, windows
    max_peak = max(peaks)
    min_peak = min(peaks)
    before_db = 20.0 * float(np.log10(max_peak / min_peak))
    rows = []
    out = np.array(clip, dtype=np.float32, copy=True)
    for w in windows:
        peak = w["peak"]
        before_rel = 20.0 * float(np.log10((peak / max_peak) + 1e-12))
        after_rel = before_rel
        gain = 1.0
        if before_db > target_db + 0.4 and peak > 1e-5:
            after_rel = before_rel * (target_db / before_db)
            desired = max_peak * (10 ** (after_rel / 20.0))
            gain = desired / peak
            # 弱擊最多抬 12 dB，避免把接近底噪的一下拉成爆音
            gain = float(np.clip(gain, 0.55, 4.0))
            a, b = w["a"], w["b"]
            fade = min((b - a) // 4, max(1, int(sr * 0.006)))
            env = np.ones(b - a, dtype=np.float32) * gain
            if fade > 1:
                ramp = np.linspace(1.0, gain, fade, dtype=np.float32)
                env[:fade] = ramp
                env[-fade:] = ramp[::-1]
            out[a:b] *= env
            after_peak = float(np.max(np.abs(out[a:b]))) if b > a else peak
            after_rel = 20.0 * float(np.log10((after_peak / max_peak) + 1e-12))
        rows.append(
            {
                "hit": w["index"],
                "time": round(w["time"], 3),
                "peak_before": round(peak, 5),
                "rms_before": round(w["rms"], 5),
                "rel_db_before": round(before_rel, 2),
                "gain": round(gain, 4),
                "rel_db_after": round(after_rel, 2),
            }
        )
    after_peaks = []
    for w in windows:
        frag = out[w["a"] : w["b"]]
        after_peaks.append(float(np.max(np.abs(frag))) if frag.size else 0.0)
    after_max = max(after_peaks) if after_peaks else 1.0
    after_min = min(p for p in after_peaks if p > 1e-5) if any(p > 1e-5 for p in after_peaks) else after_max
    after_db = 20.0 * float(np.log10(after_max / after_min)) if after_min > 0 else 0.0
    for row, peak in zip(rows, after_peaks):
        row["peak_after"] = round(peak, 5)
        row["range_db_before"] = round(before_db, 2)
        row["range_db_after"] = round(after_db, 2)
    return out, rows


def find_section_placements(base: np.ndarray, sr: int, clip_len: int, count: int, avoid_starts: Optional[List[int]] = None) -> List[int]:
    """環境聲放在前段、中段、後段，優先人聲較疏的位置。"""
    count = max(2, min(4, count))
    duration = len(_to_stereo(base)) / float(sr)
    if duration < 24:
        return find_repeat_placements(base, sr, clip_len, count=min(2, count), prefer="environment", avoid_starts=avoid_starts)
    anchors = {
        2: [(0.04, 0.22), (0.70, 0.90)],
        3: [(0.03, 0.18), (0.42, 0.58), (0.74, 0.92)],
        4: [(0.03, 0.16), (0.30, 0.44), (0.56, 0.70), (0.78, 0.93)],
    }[count]
    starts: List[int] = []
    for lo, hi in anchors:
        picked = find_repeat_placements(
            base,
            sr,
            clip_len,
            count=1,
            prefer="environment",
            avoid_starts=(avoid_starts or []) + starts,
            region=(lo, hi),
        )
        if picked:
            starts.extend(picked)
    return starts[:count]


def _time_scale(clip: np.ndarray, scale: float) -> np.ndarray:
    if abs(scale - 1.0) < 0.02 or clip.size < 8:
        return clip
    new_len = max(8, int(round(len(clip) / scale)))
    t_old = np.linspace(0.0, 1.0, len(clip), dtype=np.float32)
    t_new = np.linspace(0.0, 1.0, new_len, dtype=np.float32)
    return np.interp(t_new, t_old, clip).astype(np.float32)


def _fade(clip: np.ndarray, sr: int, fade_ms: float) -> np.ndarray:
    if clip.size == 0:
        return clip
    fade = min(len(clip) // 3, max(1, int(sr * fade_ms / 1000.0)))
    ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
    out = np.array(clip, dtype=np.float32, copy=True)
    out[:fade] *= ramp
    out[-fade:] *= ramp[::-1]
    return out


def _overlay(dst: np.ndarray, clip: np.ndarray, start: int, gain: float, duck: np.ndarray) -> None:
    if clip.size == 0 or gain <= 0:
        return
    end = min(len(dst), start + len(clip))
    n = end - start
    if n <= 0:
        return
    piece = clip[:n] * gain
    duck_seg = duck[start:end]
    for ch in range(dst.shape[1]):
        dst[start:end, ch] += piece * duck_seg


def _overlay_follow(
    dst: np.ndarray,
    clip: np.ndarray,
    start: int,
    base_rms: float,
    sparse_ratio: float,
    vocal_ratio: float,
    density: np.ndarray,
) -> float:
    """環境聲依底檔能量淡入淡出；人聲密時降低存在感。回傳實際平均增益。"""
    if clip.size == 0:
        return 0.0
    end = min(len(dst), start + len(clip))
    n = end - start
    if n <= 0:
        return 0.0
    clip_rms = _rms(clip[:n])
    if clip_rms < 1e-6 or base_rms < 1e-6:
        return 0.0
    dens = density[start:end]
    target = base_rms * (sparse_ratio * (1.0 - dens) + vocal_ratio * dens)
    gain_curve = np.clip(target / clip_rms, 0.0, 8.0).astype(np.float32)
    peak_cap = max(0.08, sparse_ratio * 1.8)
    piece_peak = float(np.max(np.abs(clip[:n] * gain_curve))) if n else 0.0
    if piece_peak > peak_cap:
        gain_curve *= peak_cap / piece_peak
    piece = clip[:n] * gain_curve
    for ch in range(dst.shape[1]):
        dst[start:end, ch] += piece
    return float(np.mean(gain_curve))


def _duck_curve(base: np.ndarray, sr: int) -> np.ndarray:
    """同期底檔較響（多半有人聲）時降低素材音量。"""
    mono = np.mean(_to_stereo(base), axis=1)
    env = _envelope_full(mono, sr)
    med = float(np.median(env) + 1e-6)
    curve = np.clip(1.15 - (env / (med * 2.4)), 0.42, 1.0)
    return curve.astype(np.float32)


def _density_curve(base: np.ndarray, sr: int) -> np.ndarray:
    mono = np.mean(_to_stereo(base), axis=1)
    env = _envelope_full(mono, sr)
    med = float(np.median(env) + 1e-6)
    dens = np.clip((env - med * 0.85) / (med * 1.6), 0.0, 1.0)
    return dens.astype(np.float32)


def _envelope_full(x: np.ndarray, sr: int) -> np.ndarray:
    win = max(1, int(sr * 0.03))
    kernel = np.ones(win, dtype=np.float32) / win
    return np.convolve(np.abs(x), kernel, mode="same")


def _limit(mix: np.ndarray) -> np.ndarray:
    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    if peak > 0.98:
        mix = mix * (0.98 / peak)
    return mix


def _protect_base(mix: np.ndarray, base: np.ndarray) -> np.ndarray:
    """只收斂疊加層，避免為了防爆音把整首乾淨底檔一起縮小。"""
    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    if peak <= 0.98:
        return mix
    added = mix - base
    lo, hi = 0.0, 1.0
    best = base.copy()
    for _ in range(12):
        mid = (lo + hi) / 2.0
        cand = base + added * mid
        if float(np.max(np.abs(cand))) <= 0.98:
            best = cand
            lo = mid
        else:
            hi = mid
    return best.astype(np.float32)


def _cap_clip_peak(clip: np.ndarray, peak_cap: float) -> np.ndarray:
    peak = float(np.max(np.abs(clip))) if clip.size else 0.0
    if peak <= peak_cap or peak < 1e-6:
        return clip
    return (clip * (peak_cap / peak)).astype(np.float32)


def _match_gain(clip: np.ndarray, base_rms: float, ratio: float, fallback: float) -> float:
    clip_rms = _rms(clip)
    if clip_rms < 1e-6 or base_rms < 1e-6:
        return float(fallback)
    return float(np.clip((base_rms * ratio) / clip_rms, 0.04, 6.0))


import copy as _copy
import functools as _functools
import inspect as _inspect
import threading as _threading
from collections import OrderedDict as _OrderedDict

_prepared_cache = _OrderedDict()
_prepared_lock = _threading.RLock()


def _cached_prepared(fn):
    sig = _inspect.signature(fn)

    @_functools.wraps(fn)
    def wrapped(*args, **kwargs):
        from app.ops.perf_settings import get

        if not get().get("cache_analysis"):
            return fn(*args, **kwargs)
        try:
            from app.audio.recording_layers import _file_digest

            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            values = dict(bound.arguments)
            path = values.pop("path")
            digest = _file_digest(path)
            key = (fn.__name__, digest, json.dumps(values, sort_keys=True, ensure_ascii=False, default=str))
        except (OSError, TypeError, ValueError):
            return fn(*args, **kwargs)
        with _prepared_lock:
            if key in _prepared_cache:
                _prepared_cache.move_to_end(key)
                return _copy.deepcopy(_prepared_cache[key])
        result = fn(*args, **kwargs)
        try:
            unchanged = _file_digest(path) == digest
        except OSError:
            unchanged = False
        size = int(result[0].nbytes)
        if unchanged and size <= 16 * 1024**2:
            with _prepared_lock:
                _prepared_cache[key] = _copy.deepcopy(result)
                while len(_prepared_cache) > 32 or sum(int(v[0].nbytes) for v in _prepared_cache.values()) > 64 * 1024**2:
                    _prepared_cache.popitem(last=False)
        return result

    return wrapped


def precompute_recording(path: str) -> None:
    """在遊客收音或送出作詞前，先完成與成品無關的收音分析。"""
    from app.ops.perf_settings import get

    if not get().get("cache_analysis") or not Path(path).exists():
        return
    classified = classify_by_content(path)
    analysis = classified.get("analysis") or {}
    kind = classified.get("content_class")
    if not classified.get("usable"):
        return
    if kind == "environment":
        prepare_environment_layer(path, analysis)
    # Rhythm and melody depend on the song's BPM/key, which are known after composing.


@_cached_prepared
def prepare_rhythm_layer(path: str, analysis: dict, song_bpm: Optional[float]) -> Tuple[np.ndarray, dict]:
    audio, sr = load_mono(path)
    events = analysis.get("events") or []
    if analysis.get("source_kind") == "continuous" or (not events and analysis.get("clip_start") is not None):
        start = float(analysis.get("clip_start") or 0.0)
        end = float(analysis.get("clip_end") or (len(audio) / sr))
        clip = extract_clip(audio, sr, start, end, fade_ms=40.0)
        return clip, {
            "source_start": start,
            "source_end": end,
            "scale": {"scale": 1.0, "reliable": False},
            "hit_count": 0,
            "sr": sr,
            "source_kind": "continuous",
        }
    clip, start, end = rhythm_clip_from_events(audio, sr, events)
    times = [e["time"] for e in events]
    scale_info = estimate_phrase_scale(times, song_bpm)
    # 節奏型保留原始間隔與停頓；只有速度估計可靠時才整句微調
    work_events = events
    if scale_info.get("reliable"):
        clip = _time_scale(clip, scale_info["scale"])
        scale = float(scale_info["scale"] or 1.0)
        work_events = [{**ev, "time": start + (float(ev["time"]) - start) / scale} for ev in events]
    clip, hit_rows = compress_hit_dynamics(clip, sr, work_events, start, target_db=12.0)
    return clip, {
        "source_start": start,
        "source_end": end,
        "scale": scale_info,
        "hit_count": len(events),
        "hit_dynamics": hit_rows,
        "sr": sr,
    }


@_cached_prepared
def prepare_melody_layer(path: str, analysis: dict, song_key: Optional[str] = None) -> Tuple[np.ndarray, dict]:
    audio, sr = load_mono(path)
    start = float(analysis.get("clip_start") or analysis.get("start") or 0.0)
    end = float(analysis.get("clip_end") or analysis.get("end") or (len(audio) / sr))
    fade_ms = 40.0 if analysis.get("source_kind") == "continuous" else 8.0
    clip = extract_clip(audio, sr, start, end, fade_ms=fade_ms)
    shift = 0
    notes = analysis.get("notes") or []
    if analysis.get("source_kind") == "continuous":
        notes = []
    if notes and song_key:
        mid = int(np.median([n["midi"] for n in notes]))
        target = _key_tonic(song_key)
        while mid + shift - target > 6:
            shift -= 12
        while target - (mid + shift) > 6:
            shift += 12
        if shift:
            clip = _pitch_shift(clip, shift)
    return clip, {"source_start": start, "source_end": end, "transpose": shift, "sr": sr}


@_cached_prepared
def prepare_environment_layer(path: str, analysis: dict) -> Tuple[np.ndarray, dict]:
    audio, sr = load_mono(path)
    duration = len(audio) / sr if sr else 0.0
    start = 0.12 if duration > 1.2 else 0.0
    end = max(start + 0.8, duration - 0.08)
    # 環境聲保留較長的自然起伏，不再只取 2.4 秒
    if end - start > 8.5:
        mid = (start + end) / 2.0
        start = max(0.0, mid - 4.0)
        end = min(duration, start + 8.0)
    clip = extract_clip(audio, sr, start, end, fade_ms=700.0)
    return clip, {"source_start": start, "source_end": end, "sr": sr, "source_kind": "continuous"}


def _key_tonic(key: str) -> int:
    names = {"C": 60, "C#": 61, "Db": 61, "D": 62, "Eb": 63, "E": 64, "F": 65, "F#": 66, "G": 67, "Ab": 68, "A": 69, "Bb": 70, "B": 71}
    token = str(key or "C").strip().split()[0]
    token = token.replace("min", "").replace("maj", "").replace("m", "")
    return names.get(token, 60)


def _pitch_shift(clip: np.ndarray, semitones: int) -> np.ndarray:
    if semitones == 0 or clip.size < 8:
        return clip
    factor = 2 ** (semitones / 12.0)
    new_len = max(8, int(round(len(clip) / factor)))
    t_old = np.linspace(0.0, 1.0, len(clip), dtype=np.float32)
    t_new = np.linspace(0.0, 1.0, new_len, dtype=np.float32)
    return np.interp(t_new, t_old, clip).astype(np.float32)


def _content_sha(path: Optional[str]) -> str:
    if not path or not Path(path).exists():
        return ""
    h = hashlib.sha256()
    h.update(Path(path).read_bytes())
    return h.hexdigest()


def _as_material(item: Optional[dict], role: str) -> Optional[dict]:
    if not item or not item.get("path"):
        return None
    analysis = dict(item.get("analysis") or {})
    path = item["path"]
    if Path(path).exists():
        classified = classify_by_content(path)
        analysis = {
            **analysis,
            **(classified.get("analysis") or {}),
            "content_class": classified.get("content_class"),
            "usable": classified.get("usable"),
            "reason": classified.get("reason") or analysis.get("reason") or "",
        }
    return {
        "path": path,
        "role": item.get("role") or role,
        "analysis": analysis,
        "mix_class": mix_class_for(item.get("role") or role, analysis),
        "filename": item.get("filename") or Path(path).name,
    }


def mix_layers_onto_base(
    base_path: Path,
    *,
    rhythm: Optional[dict] = None,
    melody: Optional[dict] = None,
    materials: Optional[List[dict]] = None,
    song_bpm: Optional[float] = None,
    song_key: Optional[str] = None,
    settings: Optional[dict] = None,
    collect_stems: bool = False,
) -> Tuple[np.ndarray, int, dict]:
    """
    rhythm/melody: {"path": str, "analysis": dict}
    回傳混音、取樣率、使用紀錄。
    """
    settings = mix_settings({"layer_mix": settings} if settings else None)
    base, sr = decode_audio(Path(base_path))
    base = _to_stereo(base)
    report: Dict[str, Any] = {
        "rhythm": None,
        "melody": None,
        "environment": None,
        "settings": settings,
        "placements": [],
    }

    if not settings.get("enabled", True) or not layers_enabled():
        return base, sr, {**report, "bypassed": True}

    mix = np.array(base, dtype=np.float32, copy=True)
    from app.ops.perf_settings import get as _perf_get

    keep_stems = collect_stems or not _perf_get().get("reuse_mix")
    stems = {
        "rhythm": np.zeros_like(base) if keep_stems else None,
        "environment": np.zeros_like(base) if keep_stems else None,
        "melody": np.zeros_like(base) if keep_stems else None,
    }
    duck = _duck_curve(base, sr)
    density = _density_curve(base, sr)
    base_rms = _rms(np.mean(base, axis=1))
    targets = profile_targets(settings)
    occupied: List[int] = []

    collected: List[dict] = []
    if materials:
        for item in materials:
            role = str(item.get("role") or "")
            prepared = _as_material(item, role or "melody")
            if prepared:
                collected.append(prepared)
    else:
        for item, role in ((melody, "melody"), (rhythm, "rhythm")):
            prepared = _as_material(item, role)
            if prepared:
                collected.append(prepared)

    seen_sha = set()
    unique: List[dict] = []
    for item in collected:
        sha = _content_sha(item.get("path"))
        if sha and sha in seen_sha:
            report.setdefault("skipped", []).append(
                {"filename": item.get("filename"), "reason": "同一段錄音已用在另一軌，避免重複疊放"}
            )
            if item.get("role") == "melody":
                report["melody"] = {"used": False, "reason": "同一段錄音已用在另一軌，避免重複疊放"}
            continue
        if sha:
            seen_sha.add(sha)
        unique.append(item)

    env_items = [m for m in unique if m.get("mix_class") == "environment"]
    melody_items = [m for m in unique if m.get("mix_class") == "melody"]
    rhythm_items = [m for m in unique if m.get("mix_class") == "rhythm"]

    env_sections_left = int(settings.get("environment_sections") or 3)
    env_reports = []
    if not settings.get("environment_mute"):
        for item in env_items:
            analysis = item.get("analysis") or {}
            if analysis.get("usable") is False:
                env_reports.append({"used": False, "reason": analysis.get("reason") or "環境聲未採用", "filename": item.get("filename")})
                continue
            clip, info = prepare_environment_layer(item["path"], analysis)
            if info["sr"] != sr and clip.size:
                clip = _resample(clip, info["sr"], sr)
            clip = _cap_clip_peak(clip, float(targets.get("overlay_peak") or 0.22) / 0.35)
            layout = str(settings.get("rhythm_layout") or "journey")
            if layout == "journey":
                starts = find_journey_environment_placements(base, sr, len(clip))
            else:
                count = env_sections_left if len(env_items) == 1 else max(2, env_sections_left // max(1, len(env_items)))
                starts = find_section_placements(base, sr, len(clip), count, occupied)
            gains = []
            placements = []
            for start in starts:
                gain = _overlay_follow(
                    mix,
                    clip,
                    start,
                    base_rms,
                    float(targets["env_sparse"]),
                    float(targets["env_vocal"]),
                    density,
                )
                if keep_stems:
                    _overlay_follow(
                        stems["environment"],
                        clip,
                        start,
                        base_rms,
                        float(targets["env_sparse"]),
                        float(targets["env_vocal"]),
                        density,
                    )
                gains.append(gain)
                rec = {
                    "class": "environment",
                    "filename": item.get("filename"),
                    "start_sec": round(start / sr, 3),
                    "end_sec": round((start + len(clip)) / sr, 3),
                    "gain": round(gain, 4),
                    "fade_ms": 700,
                }
                placements.append(rec)
                report["placements"].append(rec)
                occupied.append(start)
            env_sections_left = max(0, env_sections_left - len(starts))
            env_reports.append(
                {
                    **info,
                    "filename": item.get("filename"),
                    "used": bool(starts),
                    "placements": placements,
                    "placed_at": placements[0]["start_sec"] if placements else None,
                    "gain": round(float(np.mean(gains)), 4) if gains else 0.0,
                    "class": "environment",
                }
            )
    report["environment"] = env_reports[0] if len(env_reports) == 1 else (env_reports or None)

    melody_start = None
    if melody_items and not settings.get("melody_mute"):
        item = melody_items[0]
        analysis = item.get("analysis") or {}
        if analysis.get("usable"):
            clip, info = prepare_melody_layer(item["path"], analysis, song_key)
            if info["sr"] != sr and clip.size:
                clip = _resample(clip, info["sr"], sr)
            clip = _cap_clip_peak(clip, 0.9)
            starts = find_section_placements(base, sr, len(clip), 3, occupied)
            gain = _match_gain(clip, base_rms, float(targets["melody_rms"]), float(settings.get("melody_gain") or 0.22))
            clip = _cap_clip_peak(clip * gain, float(targets.get("overlay_peak") or 0.22))
            gain = 1.0
            placements = []
            for start in starts:
                _overlay(mix, clip, start, gain, duck)
                if keep_stems:
                    _overlay(stems["melody"], clip, start, gain, duck)
                rec = {
                    "class": "melody",
                    "filename": item.get("filename"),
                    "start_sec": round(start / sr, 3),
                    "end_sec": round((start + len(clip)) / sr, 3),
                "gain": round(float(np.max(np.abs(clip))) if clip.size else 0.0, 4),
            }
            placements.append(rec)
            report["placements"].append(rec)
            occupied.append(start)
            melody_start = starts[0] if starts else None
            report["melody"] = {
                **info,
                "filename": item.get("filename"),
                "placed_at": placements[0]["start_sec"] if placements else None,
                "placements": placements,
                "gain": round(float(np.max(np.abs(clip))) if clip.size else 0.0, 4),
                "used": True,
                "class": "melody",
            }
        else:
            report["melody"] = {"used": False, "reason": analysis.get("reason") or "旋律未採用"}

    if rhythm_items and not settings.get("rhythm_mute"):
        item = rhythm_items[0]
        analysis = item.get("analysis") or {}
        if analysis.get("usable"):
            clip, info = prepare_rhythm_layer(item["path"], analysis, song_bpm)
            if info["sr"] != sr and clip.size:
                clip = _resample(clip, info["sr"], sr)
            clip = _cap_clip_peak(clip, 0.9)
            layout = str(settings.get("rhythm_layout") or "journey")
            if layout == "intro":
                count = 1
            elif layout == "background":
                count = 2
            else:
                count = int(settings.get("rhythm_repeats") or 4)
            melody_avoid = []
            for rec in report.get("placements") or []:
                if rec.get("class") == "melody":
                    melody_avoid.append(int(float(rec["start_sec"]) * sr))
            if layout == "journey":
                starts = find_journey_rhythm_placements(base, sr, len(clip), count)
            else:
                starts = find_repeat_placements(
                    base,
                    sr,
                    len(clip),
                    count=count,
                    prefer="rhythm",
                    avoid_starts=melody_avoid,
                )
            gain = _match_gain(clip, base_rms, float(targets["rhythm_rms"]), float(settings.get("rhythm_gain") or 0.34))
            clip = _cap_clip_peak(clip * gain, float(targets.get("overlay_peak") or 0.22))
            gain = 1.0
            placements = []
            for start in starts:
                _overlay(mix, clip, start, gain, duck)
                if keep_stems:
                    _overlay(stems["rhythm"], clip, start, gain, duck)
                rec = {
                    "class": "rhythm",
                    "filename": item.get("filename"),
                    "start_sec": round(start / sr, 3),
                    "end_sec": round((start + len(clip)) / sr, 3),
                "gain": round(float(np.max(np.abs(clip))) if clip.size else 0.0, 4),
                "hit_count": info.get("hit_count"),
                }
                placements.append(rec)
                report["placements"].append(rec)
            report["rhythm"] = {
                **info,
                "filename": item.get("filename"),
                "placed_at": starts[0] / sr,
                "placements": [s / sr for s in starts],
                "placement_detail": placements,
                "layout": layout,
                "gain": round(float(np.max(np.abs(clip))) if clip.size else 0.0, 4),
                "used": True,
                "class": "rhythm",
            }
        else:
            report["rhythm"] = {"used": False, "reason": analysis.get("reason") or "節奏未採用"}

    mix = _protect_base(mix, base)
    if collect_stems:
        report["_stems"] = stems
    return mix, sr, report


def _resample(clip: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or clip.size == 0:
        return clip
    new_len = max(1, int(round(len(clip) * dst_sr / src_sr)))
    t_old = np.linspace(0.0, 1.0, len(clip), dtype=np.float32)
    t_new = np.linspace(0.0, 1.0, new_len, dtype=np.float32)
    return np.interp(t_new, t_old, clip).astype(np.float32)


def mix_key(base_path: Path, materials: List[dict], settings: dict) -> str:
    h = hashlib.sha256()
    h.update(str(base_path).encode())
    if Path(base_path).exists():
        st = Path(base_path).stat()
        h.update(f"{st.st_mtime_ns}:{st.st_size}".encode())
    h.update(json.dumps(settings, sort_keys=True).encode())
    for m in materials:
        h.update(json.dumps({k: m.get(k) for k in ("slot", "role", "filename", "version")}, sort_keys=True).encode())
    return h.hexdigest()[:16]


def write_mix_atomic(mix: np.ndarray, sr: int, dest_mp3: Path) -> Path:
    dest_mp3 = Path(dest_mp3)
    dest_mp3.parent.mkdir(parents=True, exist_ok=True)
    tmp_wav = dest_mp3.with_suffix(".mix.tmp.wav")
    sf.write(str(tmp_wav), mix, sr)
    try:
        encode_mp3(tmp_wav, dest_mp3)
    finally:
        tmp_wav.unlink(missing_ok=True)
    return dest_mp3
