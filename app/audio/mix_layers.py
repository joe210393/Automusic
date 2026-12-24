"""
把已選旋律／節奏素材混進乾淨底檔。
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
    estimate_phrase_scale,
    extract_clip,
    layers_enabled,
    load_mono,
    rhythm_clip_from_events,
)

DEFAULT_MIX = {
    "enabled": True,
    "rhythm_gain": 0.26,
    "melody_gain": 0.16,
    "rhythm_mute": False,
    "melody_mute": False,
    # intro：只放一段，方便對照；background：片頭＋主歌後再放一次，避免整曲密鋪
    "rhythm_layout": "intro",
}


def mix_settings(meta: Optional[dict] = None) -> dict:
    raw = (meta or {}).get("layer_mix") if isinstance((meta or {}).get("layer_mix"), dict) else {}
    out = dict(DEFAULT_MIX)
    out.update({k: raw[k] for k in DEFAULT_MIX if k in raw})
    return out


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
            [ffmpeg, "-y", "-i", str(path), "-ac", "2", "-ar", "44100", tmp.name],
            check=True,
            capture_output=True,
            timeout=120,
        )
        audio, sr = sf.read(tmp.name, always_2d=True)
        return np.asarray(audio, dtype=np.float32), int(sr)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def encode_mp3(wav_path: Path, mp3_path: Path) -> Path:
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        raise RuntimeError("需要 ffmpeg 才能輸出 MP3")
    tmp = mp3_path.with_suffix(".tmp.mp3")
    subprocess.run(
        [ffmpeg, "-y", "-i", str(wav_path), "-codec:a", "libmp3lame", "-b:a", "160k", str(tmp)],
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
    stereo = _to_stereo(base)
    mono = np.mean(stereo, axis=1)
    env = _rms_envelope(mono, sr)
    if env.size == 0 or clip_len <= 0:
        return 0
    hop = max(1, int(sr * 0.25))
    need = max(1, int(np.ceil(clip_len / hop)))
    # 整段都要比歌短，並預留尾端 0.8 秒，避免只剩尾巴聽不到
    max_start = max(0, len(mono) - clip_len - int(sr * 0.8))
    if need >= len(env) or max_start <= 0:
        return min(max_start, int(sr * 0.4))
    start_i = 1
    end_i = max(start_i + 1, min(len(env) - need, int(max_start / hop) + 1))
    scores = []
    for i in range(start_i, end_i):
        start = i * hop
        if start > max_start:
            break
        window = env[i : i + need]
        energy = float(np.mean(window))
        # 尾端淡出通常較靜，但不能因此把素材丟到聽不到的尾巴
        tail_penalty = 0.0
        if start > len(mono) * 0.82:
            tail_penalty = 0.08
        intro_bonus = -0.015 if prefer == "rhythm" and start < len(mono) * 0.22 else 0.0
        scores.append((energy + tail_penalty + intro_bonus, start))
    if not scores:
        return min(max_start, int(sr * 0.6))
    scores.sort()
    if prefer == "melody":
        return int(scores[0][1])
    # 節奏取次佳，避免和旋律搶同一空隙
    pick = scores[min(1, len(scores) - 1)][1]
    return int(min(max_start, pick))


def find_later_placement(base: np.ndarray, sr: int, clip_len: int, avoid_starts: List[int]) -> Optional[int]:
    """在主歌之後找第二個可聽位置。只多放一次，不整曲循環。"""
    stereo = _to_stereo(base)
    mono = np.mean(stereo, axis=1)
    env = _rms_envelope(mono, sr)
    if env.size == 0 or clip_len <= 0:
        return None
    hop = max(1, int(sr * 0.25))
    need = max(1, int(np.ceil(clip_len / hop)))
    max_start = max(0, len(mono) - clip_len - int(sr * 0.8))
    lo = int(len(mono) * 0.38)
    hi = min(max_start, int(len(mono) * 0.72))
    if hi <= lo:
        return None
    start_i = max(1, int(lo / hop))
    end_i = max(start_i + 1, min(len(env) - need, int(hi / hop) + 1))
    scores = []
    for i in range(start_i, end_i):
        start = i * hop
        if start > hi:
            break
        if any(abs(start - prev) < clip_len + int(sr * 0.6) for prev in avoid_starts):
            continue
        window = env[i : i + need]
        scores.append((float(np.mean(window)), start))
    if not scores:
        return None
    scores.sort()
    return int(scores[0][1])


def _time_scale(clip: np.ndarray, scale: float) -> np.ndarray:
    if abs(scale - 1.0) < 0.02 or clip.size < 8:
        return clip
    new_len = max(8, int(round(len(clip) / scale)))
    t_old = np.linspace(0.0, 1.0, len(clip), dtype=np.float32)
    t_new = np.linspace(0.0, 1.0, new_len, dtype=np.float32)
    return np.interp(t_new, t_old, clip).astype(np.float32)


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


def _duck_curve(base: np.ndarray, sr: int) -> np.ndarray:
    """同期底檔較響（多半有人聲）時降低素材音量。"""
    mono = np.mean(_to_stereo(base), axis=1)
    env = _envelope_full(mono, sr)
    med = float(np.median(env) + 1e-6)
    # 響的地方把素材壓到約 45%
    curve = np.clip(1.15 - (env / (med * 2.4)), 0.42, 1.0)
    return curve.astype(np.float32)


def _envelope_full(x: np.ndarray, sr: int) -> np.ndarray:
    win = max(1, int(sr * 0.03))
    kernel = np.ones(win, dtype=np.float32) / win
    return np.convolve(np.abs(x), kernel, mode="same")


def _limit(mix: np.ndarray) -> np.ndarray:
    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    if peak > 0.98:
        mix = mix * (0.98 / peak)
    return mix


def prepare_rhythm_layer(path: str, analysis: dict, song_bpm: Optional[float]) -> Tuple[np.ndarray, dict]:
    audio, sr = load_mono(path)
    events = analysis.get("events") or []
    clip, start, end = rhythm_clip_from_events(audio, sr, events)
    times = [e["time"] for e in events]
    scale_info = estimate_phrase_scale(times, song_bpm)
    clip = _time_scale(clip, scale_info["scale"])
    peak = float(np.max(np.abs(clip))) if clip.size else 0.0
    if peak > 1e-6:
        clip = clip / peak * 0.9
    info = {
        "source_start": start,
        "source_end": end,
        "scale": scale_info,
        "hit_count": len(events),
        "sr": sr,
    }
    return clip, info


def prepare_melody_layer(path: str, analysis: dict, song_key: Optional[str] = None) -> Tuple[np.ndarray, dict]:
    audio, sr = load_mono(path)
    start = float(analysis.get("clip_start") or analysis.get("start") or 0.0)
    end = float(analysis.get("clip_end") or analysis.get("end") or (len(audio) / sr))
    clip = extract_clip(audio, sr, start, end)
    peak = float(np.max(np.abs(clip))) if clip.size else 0.0
    if peak > 1e-6:
        clip = clip / peak * 0.88
    # 必要時整句移調：僅在有明確調名且素材中位音高距離過大時
    shift = 0
    notes = analysis.get("notes") or []
    if notes and song_key:
        mid = int(np.median([n["midi"] for n in notes]))
        target = _key_tonic(song_key)
        # 拉到鄰近八度，避免整句離調太遠；不做逐音修正
        while mid + shift - target > 6:
            shift -= 12
        while target - (mid + shift) > 6:
            shift += 12
        if shift:
            clip = _pitch_shift(clip, shift)
    return clip, {"source_start": start, "source_end": end, "transpose": shift, "sr": sr}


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


def mix_layers_onto_base(
    base_path: Path,
    *,
    rhythm: Optional[dict] = None,
    melody: Optional[dict] = None,
    song_bpm: Optional[float] = None,
    song_key: Optional[str] = None,
    settings: Optional[dict] = None,
) -> Tuple[np.ndarray, int, dict]:
    """
    rhythm/melody: {"path": str, "analysis": dict}
    回傳混音、取樣率、使用紀錄。
    """
    settings = settings or DEFAULT_MIX
    base, sr = decode_audio(Path(base_path))
    base = _to_stereo(base)
    report: Dict[str, Any] = {"rhythm": None, "melody": None, "settings": settings}

    if not settings.get("enabled", True) or not layers_enabled():
        return base, sr, {**report, "bypassed": True}

    mix = np.array(base, dtype=np.float32, copy=True)
    duck = _duck_curve(base, sr)
    melody_start = None

    if melody and not settings.get("melody_mute") and melody.get("path"):
        analysis = melody.get("analysis") or {}
        if analysis.get("usable"):
            clip, info = prepare_melody_layer(melody["path"], analysis, song_key)
            if info["sr"] != sr and clip.size:
                clip = _resample(clip, info["sr"], sr)
            start = find_placement(base, sr, len(clip), "melody")
            _overlay(mix, clip, start, float(settings.get("melody_gain") or 0.3), duck)
            melody_start = start
            report["melody"] = {
                **info,
                "placed_at": start / sr,
                "gain": settings.get("melody_gain"),
                "used": True,
            }
        else:
            report["melody"] = {"used": False, "reason": analysis.get("reason") or "旋律未採用"}

    if rhythm and not settings.get("rhythm_mute") and rhythm.get("path"):
        analysis = rhythm.get("analysis") or {}
        if analysis.get("usable"):
            clip, info = prepare_rhythm_layer(rhythm["path"], analysis, song_bpm)
            if info["sr"] != sr and clip.size:
                clip = _resample(clip, info["sr"], sr)
            start = find_placement(base, sr, len(clip), "rhythm")
            if melody_start is not None and abs(start - melody_start) < sr * 1.2:
                start = min(len(base) - len(clip) - 1, melody_start + int(sr * 2.4))
                start = max(0, start)
            gain = float(settings.get("rhythm_gain") or 0.34)
            starts = [start]
            layout = str(settings.get("rhythm_layout") or "intro")
            if layout == "background":
                later = find_later_placement(base, sr, len(clip), starts + ([melody_start] if melody_start is not None else []))
                if later is not None:
                    starts.append(later)
            for placed in starts:
                _overlay(mix, clip, placed, gain, duck)
            report["rhythm"] = {
                **info,
                "placed_at": starts[0] / sr,
                "placements": [s / sr for s in starts],
                "layout": layout,
                "gain": settings.get("rhythm_gain"),
                "used": True,
            }
        else:
            report["rhythm"] = {"used": False, "reason": analysis.get("reason") or "節奏未採用"}

    mix = _limit(mix)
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
