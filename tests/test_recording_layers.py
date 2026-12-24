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
from app.audio.recording_layers import analyze_file, detect_rhythm_events, load_mono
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
            melody_at = (info.get("melody") or {}).get("placed_at") or 0
            self.assertLess(rhythm_at, 6.5)
            self.assertLess(melody_at, 6.5)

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
