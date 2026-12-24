"""雙軌上傳資料層：同任務旋律／節奏互不覆蓋；舊 slot 行為保留。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.journey import store
from app.journey.layers import (
    analyze_sound_entry,
    bump_layers_version,
    find_sound,
    replace_sound_entry,
    sound_filename,
)


def write_tone(path: Path, freq: float, seconds: float = 0.7) -> None:
    sr = 44100
    t = np.arange(int(sr * seconds)) / sr
    audio = (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    sf.write(str(path), audio, sr)


class JourneySoundRoleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store.JOURNEYS_ROOT = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_legacy_and_dual_roles_do_not_clobber(self):
        meta = store.create_journey(destination="suao", account_id="tester")
        jid = meta["id"]
        sounds_dir = store.sounds_dir(jid)

        # 舊素材：無 role
        legacy = sounds_dir / "wave.wav"
        write_tone(legacy, 220)
        meta["sounds"] = [{"slot": "wave", "filename": "wave.wav", "label": "wave"}]
        store.save_meta(jid, meta)

        for role, freq in (("melody", 392.0), ("rhythm", 180.0)):
            filename = sound_filename("wave", role)
            write_tone(sounds_dir / filename, freq)
            entry = {
                "slot": "wave",
                "filename": filename,
                "label": f"海浪・{role}",
                "role": role,
                "version": 1,
            }
            analyze_sound_entry(jid, entry)
            replace_sound_entry(meta, entry)
        bump_layers_version(meta)
        store.save_meta(jid, meta)

        meta = store.load_meta(jid)
        keys = {(s.get("slot"), s.get("role")) for s in meta["sounds"]}
        self.assertIn(("wave", None), keys)
        self.assertIn(("wave", "melody"), keys)
        self.assertIn(("wave", "rhythm"), keys)

        # 重錄旋律，節奏與舊檔仍在
        write_tone(sounds_dir / "wave-melody.wav", 349.0, 0.8)
        melody = find_sound(meta, "wave", "melody")
        analyze_sound_entry(jid, melody)
        replace_sound_entry(meta, melody)
        store.save_meta(jid, meta)
        meta = store.load_meta(jid)
        self.assertIsNotNone(find_sound(meta, "wave", "rhythm"))
        self.assertTrue((sounds_dir / "wave.wav").exists())
        self.assertTrue((sounds_dir / "wave-rhythm.wav").exists())

        # 刪旋律
        keep = [s for s in meta["sounds"] if not (s.get("slot") == "wave" and s.get("role") == "melody")]
        (sounds_dir / "wave-melody.wav").unlink()
        meta["sounds"] = keep
        bump_layers_version(meta)
        store.save_meta(jid, meta)
        meta = store.load_meta(jid)
        self.assertIsNone(find_sound(meta, "wave", "melody"))
        self.assertIsNotNone(find_sound(meta, "wave", "rhythm"))
        self.assertTrue(any(not s.get("role") for s in meta["sounds"]))


if __name__ == "__main__":
    unittest.main()
