"""雙軌收音：節奏事件、旋律短句、混音不疊加。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.audio.mix_layers import mix_layers_onto_base, write_mix_atomic
from app.audio.recording_layers import analyze_file, classify_by_content, detect_rhythm_events, load_mono
from app.audio.mix_layers import compress_hit_dynamics
from app.journey.layers import sound_filename, sound_key


def _write_wav(path: Path, audio: np.ndarray, sr: int = 44100) -> None:
    sf.write(str(path), audio.astype(np.float32), sr)


def synth_rhythm(sr: int = 44100) -> np.ndarray:
    """兩下、停一下、再三下。"""
    dur = 2.4
    x = np.zeros(int(sr * dur), dtype=np.float32)
    times = [0.20, 0.42, 1.15, 1.36, 1.58]
    strengths = [0.9, 0.55, 0.85, 0.5, 0.8]
    for t, s in zip(times, strengths):
        i = int(t * sr)
        n = int(0.045 * sr)
        env = np.hanning(n).astype(np.float32) * s
        click = env * np.sin(2 * np.pi * 1800 * np.arange(n) / sr).astype(np.float32)
        x[i : i + n] += click[: max(0, min(n, len(x) - i))]
    return x


def synth_melody(sr: int = 44100) -> np.ndarray:
    notes = [(392.00, 0.28), (0, 0.16), (493.88, 0.32), (440.00, 0.30)]  # G B A with rest
    parts = []
    for freq, dur in notes:
        n = int(sr * dur)
        t = np.arange(n) / sr
        if freq <= 0:
            parts.append(np.zeros(n, dtype=np.float32))
        else:
            env = np.linspace(0, 1, int(0.02 * sr)).tolist() + [1] * max(0, n - int(0.04 * sr))
            env = np.array(env + list(np.linspace(1, 0, n - len(env))), dtype=np.float32)[:n]
            parts.append((0.35 * env * np.sin(2 * np.pi * freq * t)).astype(np.float32))
    return np.concatenate(parts)


def synth_base(sr: int = 44100, seconds: float = 8.0) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    tone = 0.12 * np.sin(2 * np.pi * 220 * t)
    stereo = np.stack([tone, tone], axis=1).astype(np.float32)
    return stereo


class RecordingLayerTests(unittest.TestCase):
    def test_slot_role_keys_stable(self):
        self.assertEqual(sound_filename("wave", "melody"), "wave-melody.wav")
        self.assertEqual(sound_filename("wave", None), "wave.wav")
        self.assertNotEqual(sound_key("wave", "melody"), sound_key("wave", "rhythm"))

    def test_rhythm_keeps_five_hits_and_pause(self):
        audio = synth_rhythm()
        det = detect_rhythm_events(audio, 44100)
        self.assertTrue(det["usable"], det.get("reason"))
        times = [e["time"] for e in det["events"]]
        self.assertEqual(len(times), 5, times)
        expected = [0.20, 0.42, 1.15, 1.36, 1.58]
        for got, exp in zip(times, expected):
            self.assertLessEqual(abs(got - exp), 0.06, (got, exp, times))
        gaps = np.diff(times)
        self.assertGreater(gaps[1], 0.55)  # 長停頓還在

    def test_silence_rejected(self):
        audio = np.zeros(44100, dtype=np.float32)
        det = detect_rhythm_events(audio, 44100)
        self.assertFalse(det["usable"])

    def test_melody_phrase_detects_notes(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "mel.wav"
            _write_wav(path, synth_melody())
            result = analyze_file(str(path), "melody")
            self.assertTrue(result["usable"], result.get("reason"))
            self.assertGreaterEqual(len(result.get("notes") or []), 2)

    def test_mix_does_not_get_louder_when_repeated(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            base = td / "base.wav"
            rhythm = td / "rhythm.wav"
            melody = td / "melody.wav"
            _write_wav(base, synth_base())
            _write_wav(rhythm, synth_rhythm())
            _write_wav(melody, synth_melody())
            r_an = analyze_file(str(rhythm), "rhythm")
            m_an = analyze_file(str(melody), "melody")
            settings = {"enabled": True, "rhythm_gain": 0.3, "melody_gain": 0.28, "rhythm_mute": False, "melody_mute": False}
            mix1, sr, _ = mix_layers_onto_base(
                base,
                rhythm={"path": str(rhythm), "analysis": r_an},
                melody={"path": str(melody), "analysis": m_an},
                song_bpm=100,
                song_key="A",
                settings=settings,
            )
            out1 = td / "mix1.wav"
            sf.write(str(out1), mix1, sr)
            mix2, _, _ = mix_layers_onto_base(
                base,
                rhythm={"path": str(rhythm), "analysis": r_an},
                melody={"path": str(melody), "analysis": m_an},
                song_bpm=100,
                song_key="A",
                settings=settings,
            )
            rms1 = float(np.sqrt(np.mean(mix1 ** 2)))
            rms2 = float(np.sqrt(np.mean(mix2 ** 2)))
            self.assertAlmostEqual(rms1, rms2, places=5)
            base_audio, _ = load_mono(str(base))
            self.assertGreater(rms1, float(np.sqrt(np.mean(base_audio ** 2))) * 0.9)
            _, _, info = mix_layers_onto_base(
                base,
                rhythm={"path": str(rhythm), "analysis": r_an},
                melody={"path": str(melody), "analysis": m_an},
                song_bpm=100,
                song_key="A",
                settings=settings,
            )
            rhythm_at = (info.get("rhythm") or {}).get("placed_at") or 0
            melody_places = (info.get("melody") or {}).get("placements") or []
            self.assertLess(rhythm_at, 6.5)
            self.assertTrue(melody_places)
            self.assertLess(melody_places[0]["start_sec"], 6.5)
            self.assertGreaterEqual(len((info.get("rhythm") or {}).get("placements") or []), 1)

    def test_weak_hits_keep_pause_without_echo_doubles(self):
        audio = synth_rhythm()
        # 在長停頓中加一下較弱敲擊
        sr = 44100
        t = 0.78
        i = int(t * sr)
        n = int(0.04 * sr)
        env = np.hanning(n).astype(np.float32) * 0.22
        audio[i : i + n] += env * np.sin(2 * np.pi * 1700 * np.arange(n) / sr).astype(np.float32)
        det = detect_rhythm_events(audio, sr)
        times = [e["time"] for e in det["events"]]
        self.assertTrue(det["usable"], det.get("reason"))
        self.assertGreaterEqual(len(times), 6, times)
        self.assertTrue(any(abs(x - 0.78) < 0.06 for x in times), times)
        gaps = np.diff(times)
        self.assertTrue(np.all(gaps >= 0.08), times)

    def test_continuous_water_like_is_not_dense_rhythm(self):
        sr = 44100
        rng = np.random.default_rng(3)
        noise = rng.normal(0, 0.03, int(sr * 3.2)).astype(np.float32)
        # 簡單低通，做成持續流水感
        kernel = np.ones(24, dtype=np.float32) / 24
        audio = np.convolve(noise, kernel, mode="same")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "water.wav"
            _write_wav(path, audio, sr)
            rhythm = analyze_file(str(path), "rhythm")
            melody = analyze_file(str(path), "melody")
        self.assertEqual(rhythm.get("texture"), "continuous")
        self.assertEqual(rhythm.get("source_kind"), "continuous")
        self.assertLessEqual((rhythm.get("clip_end") or 0) - (rhythm.get("clip_start") or 0), 2.5)
        self.assertEqual(melody.get("source_kind"), "continuous")
        self.assertFalse(rhythm.get("events"))
        from app.audio.recording_layers import mix_class_for
        self.assertEqual(mix_class_for("melody", melody), "environment")
        self.assertEqual(mix_class_for("rhythm", rhythm), "environment")

    def test_same_recording_not_stacked_on_both_tracks(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            base = td / "base.wav"
            clip = td / "same.wav"
            _write_wav(base, synth_base())
            _write_wav(clip, synth_rhythm())
            analysis = analyze_file(str(clip), "rhythm")
            _, _, report = mix_layers_onto_base(
                base,
                rhythm={"path": str(clip), "analysis": {**analysis, "usable": True}},
                melody={"path": str(clip), "analysis": {**analysis, "usable": True, "clip_start": analysis.get("clip_start"), "clip_end": analysis.get("clip_end")}},
                settings={"enabled": True, "rhythm_gain": 0.26, "melody_gain": 0.16, "rhythm_mute": False, "melody_mute": False},
            )
            rhythm_used = bool((report.get("rhythm") or {}).get("used"))
            melody_used = bool((report.get("melody") or {}).get("used"))
            env = report.get("environment")
            env_used = bool(env.get("used")) if isinstance(env, dict) else False
            self.assertEqual(sum([rhythm_used, melody_used, env_used]), 1)

    def test_environment_and_rhythm_repeat_without_full_loop(self):
        sr = 44100
        water_src = Path("/Users/hung-weichen/.automusic-qa/2026-12-24/mix-src/05/water-melody.wav")
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            base = td / "base.wav"
            rhythm = td / "rhythm.wav"
            env = td / "water.wav"
            _write_wav(base, synth_base(seconds=48.0), sr)
            _write_wav(rhythm, synth_rhythm(), sr)
            if water_src.exists():
                env.write_bytes(water_src.read_bytes())
            else:
                t = np.arange(int(sr * 3.2)) / sr
                water = (0.04 * np.sin(2 * np.pi * 180 * t) + 0.02 * np.sin(2 * np.pi * 420 * t)).astype(np.float32)
                _write_wav(env, water, sr)
            _, _, report = mix_layers_onto_base(
                base,
                materials=[
                    {"path": str(rhythm), "role": "rhythm", "filename": "rhythm.wav", "analysis": analyze_file(str(rhythm), "rhythm")},
                    {"path": str(env), "role": "melody", "filename": "water.wav", "analysis": analyze_file(str(env), "melody")},
                ],
                song_bpm=100,
                song_key="A",
                settings={"enabled": True, "profile": "natural", "rhythm_layout": "phrases", "rhythm_repeats": 4, "environment_sections": 3},
            )
            rhythm_places = (report.get("rhythm") or {}).get("placements") or []
            env_info = report.get("environment") or {}
            env_places = env_info.get("placements") or []
            self.assertGreaterEqual(len(rhythm_places), 3)
            self.assertLessEqual(len(rhythm_places), 5)
            self.assertGreaterEqual(len(env_places), 2)
            self.assertLessEqual(len(env_places), 4)
            self.assertFalse((report.get("melody") or {}).get("used"))
            span = rhythm_places[-1] - rhythm_places[0]
            self.assertGreater(span, 12.0)
            self.assertLess(span, 46.0)

    def test_hit_dynamics_keep_order_and_timing(self):
        audio = synth_rhythm()
        # 把其中幾下故意做得很小聲
        sr = 44100
        audio[int(0.42 * sr) : int(0.48 * sr)] *= 0.12
        audio[int(1.36 * sr) : int(1.42 * sr)] *= 0.10
        events = detect_rhythm_events(audio, sr)["events"]
        clip = audio.copy()
        compressed, rows = compress_hit_dynamics(clip, sr, events, 0.0, target_db=12.0)
        self.assertEqual(len(rows), len(events))
        before = [r["rel_db_before"] for r in rows]
        after = [r["rel_db_after"] for r in rows]
        self.assertEqual(sorted(range(len(before)), key=lambda i: before[i]), sorted(range(len(after)), key=lambda i: after[i]))
        self.assertLessEqual(rows[0]["range_db_after"], 14.5)
        self.assertGreaterEqual(rows[0]["range_db_after"], 8.0)
        self.assertAlmostEqual(rows[0]["time"], events[0]["time"], places=3)
        gap = compressed[int(0.70 * sr) : int(0.90 * sr)]
        self.assertLess(float(np.max(np.abs(gap))), 0.05)

    def test_content_classification_ignores_filename_and_role_hint(self):
        desk = Path("/Users/hung-weichen/Downloads/Desk.wav")
        bird = Path("/Users/hung-weichen/Downloads/Bird.wav")
        water = Path("/Users/hung-weichen/Downloads/Water.wav")
        mixed = Path("/Users/hung-weichen/Downloads/Mixed.wav")
        if not all(p.exists() for p in (desk, bird, water, mixed)):
            self.skipTest("缺少既有授權測試素材")
        self.assertEqual(classify_by_content(str(desk))["content_class"], "rhythm")
        self.assertEqual(classify_by_content(str(bird))["content_class"], "melody")
        self.assertEqual(classify_by_content(str(water))["content_class"], "environment")
        self.assertEqual(classify_by_content(str(mixed))["content_class"], "skip")

    def test_feature_flag_off_returns_base(self):
        os.environ["JOURNEY_RECORDING_LAYERS"] = "0"
        try:
            with tempfile.TemporaryDirectory() as td:
                td = Path(td)
                base = td / "base.wav"
                rhythm = td / "rhythm.wav"
                _write_wav(base, synth_base())
                _write_wav(rhythm, synth_rhythm())
                mix, _, report = mix_layers_onto_base(
                    base,
                    rhythm={"path": str(rhythm), "analysis": analyze_file(str(rhythm), "rhythm")},
                    settings={"enabled": True, "rhythm_gain": 0.4, "melody_gain": 0.3, "rhythm_mute": False, "melody_mute": False},
                )
                self.assertTrue(report.get("bypassed"))
                decoded, _ = sf.read(str(base), always_2d=True)
                self.assertEqual(mix.shape[0], decoded.shape[0])
        finally:
            os.environ["JOURNEY_RECORDING_LAYERS"] = "1"


if __name__ == "__main__":
    unittest.main()
