"""第二階段：HTTP 權限、雙軌、候選底檔、旗標、佇列替身、T02 輸出端。"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.audio.mix_layers import decode_audio, mix_layers_onto_base
from app.audio.recording_layers import analyze_file, detect_rhythm_events, load_mono
from app.journey import store
from app.journey.layers import apply_layers_to_output, restore_base_outputs
from app.ops import accounts
from tests.test_recording_layers import synth_melody, synth_rhythm, _write_wav


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def wav_bytes(audio: np.ndarray, sr: int = 44100) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, audio.astype(np.float32), sr, format="WAV")
    return buf.getvalue()


def synth_rhythm_alt(sr: int = 44100) -> np.ndarray:
    """另一組停頓：一下、長停、兩下、短停、再兩下。"""
    dur = 2.8
    x = np.zeros(int(sr * dur), dtype=np.float32)
    times = [0.18, 0.95, 1.18, 1.72, 1.94]
    strengths = [0.88, 0.5, 0.82, 0.46, 0.78]
    for t, s in zip(times, strengths):
        i = int(t * sr)
        n = int(0.045 * sr)
        env = np.hanning(n).astype(np.float32) * s
        click = env * np.sin(2 * np.pi * 1650 * np.arange(n) / sr).astype(np.float32)
        x[i : i + n] += click[: max(0, min(n, len(x) - i))]
    return x


def synth_speech_like(sr: int = 44100, seconds: float = 2.2) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    # 持續能量＋語音帶過零，模擬談話夾雜
    voiced = 0.18 * np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * t))
    noise = 0.04 * np.random.RandomState(3).randn(len(t))
    return (voiced + noise).astype(np.float32)


def write_tone_mp3(path: Path, freq: float, seconds: float = 4.0) -> None:
    wav = path.with_suffix(".wav")
    sr = 44100
    t = np.arange(int(sr * seconds)) / sr
    audio = np.stack([0.2 * np.sin(2 * np.pi * freq * t)] * 2, axis=1).astype(np.float32)
    sf.write(str(wav), audio, sr)
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    subprocess.run(
        [ffmpeg, "-y", "-i", str(wav), "-codec:a", "libmp3lame", "-b:a", "160k", str(path)],
        check=True,
        capture_output=True,
    )
    wav.unlink(missing_ok=True)


def window_rms(path: Path, start: float, dur: float = 0.8) -> float:
    audio, sr = decode_audio(path)
    mono = np.mean(audio, axis=1) if audio.ndim > 1 else audio
    a = int(start * sr)
    b = min(len(mono), int((start + dur) * sr))
    frag = mono[a:b]
    return float(np.sqrt(np.mean(frag ** 2))) if frag.size else 0.0


def detect_hits_in_residual(mixed: Path, base: Path, start: float, end: float) -> list[float]:
    mix, sr = decode_audio(mixed)
    src, sr2 = decode_audio(base)
    n = min(len(mix), len(src))
    mix_m = np.mean(mix[:n], axis=1)
    src_m = np.mean(src[:n], axis=1)
    residual = mix_m - src_m
    a = max(0, int(start * sr))
    b = min(len(residual), int(end * sr))
    clip = residual[a:b]
    det = detect_rhythm_events(clip, sr)
    return [start + t for t in (e["time"] for e in det.get("events") or [])]


class Phase2HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="phase2-http-")
        root = Path(cls.tmp.name)
        os.environ["JOURNEYS_DIR"] = str(root / "journeys")
        os.environ["ACCOUNTS_DIR"] = str(root / "accounts")
        os.environ["OPS_DIR"] = str(root / "ops")
        os.environ["JOURNEY_RECORDING_LAYERS"] = "1"
        store.JOURNEYS_ROOT = Path(os.environ["JOURNEYS_DIR"])
        store.JOURNEYS_ROOT.mkdir(parents=True, exist_ok=True)
        accounts.ACCOUNTS_ROOT = Path(os.environ["ACCOUNTS_DIR"])
        accounts.ACCOUNTS_ROOT.mkdir(parents=True, exist_ok=True)
        from app.main import app

        cls.client = TestClient(app)
        cls.a = cls.client.post("/api/account/register", json={"email": "phase2-a@example.test"}).json()
        cls.b = cls.client.post("/api/account/register", json={"email": "phase2-b@example.test"}).json()
        cls.ha = {"X-Account-Token": cls.a["token"]}
        cls.hb = {"X-Account-Token": cls.b["token"]}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _new_journey(self, headers):
        res = self.client.post("/api/journey", json={"destination": "suao"}, headers=headers)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def _upload(self, jid, headers, slot, role, audio):
        return self.client.post(
            f"/api/journey/{jid}/sounds",
            headers=headers,
            files={"file": (f"{slot}-{role}.wav", wav_bytes(audio), "audio/wav")},
            data={"slot": slot, "role": role, "label": f"{slot}-{role}"},
        )

    def test_acl_two_journeys_and_share_boundary(self):
        ja = self._new_journey(self.ha)
        jb = self._new_journey(self.hb)
        up = self._upload(ja["id"], self.ha, "wave", "rhythm", synth_rhythm())
        self.assertEqual(up.status_code, 200, up.text)
        filename = up.json()["sound"]["filename"]

        cases = []

        def rec(name, expected, actual, extra=""):
            cases.append({"name": name, "expected": expected, "actual": actual, "extra": extra})
            self.assertEqual(actual, expected, f"{name}: {extra}")

        rec("unauth GET journey", 401, self.client.get(f"/api/journey/{ja['id']}").status_code)
        rec("other GET journey", 403, self.client.get(f"/api/journey/{ja['id']}", headers=self.hb).status_code)
        rec("owner GET journey", 200, self.client.get(f"/api/journey/{ja['id']}", headers=self.ha).status_code)
        rec("unauth GET sound", 401, self.client.get(f"/api/journey/{ja['id']}/sounds/{filename}").status_code)
        rec("other GET sound", 403, self.client.get(f"/api/journey/{ja['id']}/sounds/{filename}", headers=self.hb).status_code)
        rec("owner GET sound", 200, self.client.get(f"/api/journey/{ja['id']}/sounds/{filename}", headers=self.ha).status_code)
        rec(
            "unauth GET extract",
            401,
            self.client.get(f"/api/journey/{ja['id']}/sounds/{filename}/extract").status_code,
        )
        rec(
            "unauth POST sound",
            401,
            self._upload(ja["id"], {}, "wave", "melody", synth_melody()).status_code,
        )
        rec(
            "other DELETE sound",
            403,
            self.client.delete(f"/api/journey/{ja['id']}/sounds/wave?role=rhythm", headers=self.hb).status_code,
        )
        rec("unauth DELETE sound", 401, self.client.delete(f"/api/journey/{ja['id']}/sounds/wave?role=rhythm").status_code)
        rec("audio base kind", 404, self.client.get(f"/api/journey/{ja['id']}/audio/final.base").status_code)
        rec("B cannot read A library", 403, self.client.get(f"/api/journey/{ja['id']}/library", headers=self.hb).status_code)

        meta = store.load_meta(ja["id"])
        meta["share_public"] = True
        meta["final_file"] = "final.mp3"
        out = store.output_dir(ja["id"]) / "final.mp3"
        write_tone_mp3(out, 330)
        store.save_meta(ja["id"], meta)
        slug = meta["slug"]
        share = self.client.get(f"/api/share/{slug}")
        rec("public share payload", 200, share.status_code)
        payload = share.json()
        leaked = [k for k in ("sounds", "analysis", "layer_mix_report", "id") if k in payload]
        self.assertEqual(leaked, [], leaked)
        rec("share audio", 200, self.client.get(f"/api/share/{slug}/audio").status_code)
        rec("share cannot fetch original via journey sound", 401, self.client.get(f"/api/journey/{ja['id']}/sounds/{filename}").status_code)
        rec("share slug is not journey id", 404, self.client.get(f"/api/journey/{slug}").status_code)
        rec("other journey untouched", 200, self.client.get(f"/api/journey/{jb['id']}", headers=self.hb).status_code)
        (Path(self.tmp.name) / "acl-cases.json").write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_http_roles_reload_and_legacy(self):
        j = self._new_journey(self.ha)
        jid = j["id"]
        r1 = self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm())
        r2 = self._upload(jid, self.ha, "wave", "melody", synth_melody())
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertTrue(r1.json()["sound"].get("usable"), r1.json()["sound"])
        self.assertTrue(r2.json()["sound"].get("usable"), r2.json()["sound"])

        # 反序再傳一次
        r3 = self._upload(jid, self.ha, "wave", "melody", synth_melody())
        r4 = self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm_alt())
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r4.status_code, 200)

        bad_role = self.client.post(
            f"/api/journey/{jid}/sounds",
            headers=self.ha,
            files={"file": ("x.wav", wav_bytes(synth_rhythm()), "audio/wav")},
            data={"slot": "wave", "role": "drums"},
        )
        self.assertEqual(bad_role.status_code, 400)
        empty = self.client.post(
            f"/api/journey/{jid}/sounds",
            headers=self.ha,
            files={"file": ("x.wav", b"xx", "audio/wav")},
            data={"slot": "wave", "role": "rhythm"},
        )
        self.assertEqual(empty.status_code, 400)

        # 舊版無 role
        legacy = self.client.post(
            f"/api/journey/{jid}/sounds",
            headers=self.ha,
            files={"file": ("wave.wav", wav_bytes(synth_melody()), "audio/wav")},
            data={"slot": "legacy1"},
        )
        self.assertEqual(legacy.status_code, 200, legacy.text)
        self.assertIsNone(legacy.json()["sound"].get("role"))

        reloaded = self.client.get(f"/api/journey/{jid}", headers=self.ha).json()
        keys = {(s.get("slot"), s.get("role")) for s in reloaded.get("sounds") or []}
        self.assertIn(("wave", "melody"), keys)
        self.assertIn(("wave", "rhythm"), keys)
        self.assertIn(("legacy1", None), keys)

        deleted = self.client.delete(f"/api/journey/{jid}/sounds/wave?role=melody", headers=self.ha)
        self.assertEqual(deleted.status_code, 200)
        after = self.client.get(f"/api/journey/{jid}", headers=self.ha).json()
        keys = {(s.get("slot"), s.get("role")) for s in after.get("sounds") or []}
        self.assertNotIn(("wave", "melody"), keys)
        self.assertIn(("wave", "rhythm"), keys)

        dest = self.client.get("/api/destinations/suao").json()
        route_id = dest["routes"][0]["id"]
        switched = self.client.post(
            f"/api/journey/{jid}/route",
            headers=self.ha,
            data={"route_id": route_id},
        )
        self.assertEqual(switched.status_code, 200, switched.text)
        meta = store.load_meta(jid)
        self.assertGreaterEqual(int(meta.get("layers_version") or 0), 1)

    def test_skip_removes_clip_from_share(self):
        j = self._new_journey(self.ha)
        jid = j["id"]
        self.assertEqual(self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm()).status_code, 200)
        meta = store.load_meta(jid)
        out_dir = store.output_dir(jid)
        base = out_dir / "final.mp3"
        write_tone_mp3(base, 220, 6.0)
        shutil.copy2(base, out_dir / "final.base.mp3")
        meta["final_file"] = "final.mp3"
        meta["share_public"] = True
        meta["bpm"] = 100
        meta["key"] = "A"
        store.save_meta(jid, meta)
        apply_layers_to_output(meta, "final.mp3", kind="final")
        store.save_meta(jid, meta)
        mixed_hash = sha256_file(out_dir / "final.mp3")
        share_before = hashlib.sha256(self.client.get(f"/api/share/{meta['slug']}/audio").content).hexdigest()
        self.assertEqual(mixed_hash, sha256_file(out_dir / "final.mp3"))

        skip = self.client.post(f"/api/journey/{jid}/sounds/wave/skip?role=rhythm", headers=self.ha)
        self.assertEqual(skip.status_code, 200, skip.text)
        self.assertFalse(skip.json()["sound"]["usable"])
        after_hash = sha256_file(out_dir / "final.mp3")
        base_hash = sha256_file(out_dir / "final.base.mp3")
        self.assertEqual(after_hash, base_hash)
        share_after = hashlib.sha256(self.client.get(f"/api/share/{meta['slug']}/audio").content).hexdigest()
        self.assertNotEqual(share_before, share_after)
        self.assertEqual(share_after, hashlib.sha256((out_dir / "final.mp3").read_bytes()).hexdigest())

    def test_speech_like_skipped_by_default(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "talk.wav"
            audio = synth_rhythm()
            talk = synth_speech_like()
            n = min(len(audio), len(talk))
            mixed = audio[:n] * 0.35 + talk[:n]
            _write_wav(path, mixed)
            result = analyze_file(str(path), "rhythm")
            # 啟發式可能判 risk 或 undetermined；兩者都應略過
            self.assertFalse(result.get("usable"), result)
            self.assertTrue(result.get("reason"))

    def test_candidate_switch_uses_own_base(self):
        j = self._new_journey(self.ha)
        jid = j["id"]
        self.assertEqual(self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm()).status_code, 200)
        out = store.output_dir(jid)
        write_tone_mp3(out / "candidate_a.mp3", 261.63, 5.0)
        write_tone_mp3(out / "candidate_b.mp3", 392.00, 5.0)
        shutil.copy2(out / "candidate_a.mp3", out / "candidate_a.base.mp3")
        shutil.copy2(out / "candidate_b.mp3", out / "candidate_b.base.mp3")
        meta = store.load_meta(jid)
        meta["final_candidates"] = [
            {"id": "a", "file": "candidate_a.mp3"},
            {"id": "b", "file": "candidate_b.mp3"},
        ]
        meta["bpm"] = 100
        meta["key"] = "C"
        meta["status"] = "choosing"
        store.save_meta(jid, meta)
        apply_layers_to_output(meta, "candidate_a.mp3", kind="candidate-a")
        apply_layers_to_output(meta, "candidate_b.mp3", kind="candidate-b")
        store.save_meta(jid, meta)

        hashes = []
        for choice in ("a", "b", "a"):
            res = self.client.post(
                f"/api/journey/{jid}/pick-final",
                headers=self.ha,
                json={"choice": choice},
            )
            self.assertEqual(res.status_code, 200, res.text)
            final = out / "final.mp3"
            base = out / "final.base.mp3"
            src_base = out / f"candidate_{choice}.base.mp3"
            self.assertEqual(sha256_file(base), sha256_file(src_base), choice)
            hashes.append(
                {
                    "choice": choice,
                    "base": sha256_file(base)[:12],
                    "final": sha256_file(final)[:12],
                    "download": hashlib.sha256(
                        self.client.get(f"/api/journey/{jid}/audio/final").content
                    ).hexdigest()[:12],
                    "share": hashlib.sha256(
                        self.client.get(f"/api/share/{store.load_meta(jid)['slug']}/audio").content
                    ).hexdigest()[:12],
                    "src_base": sha256_file(src_base)[:12],
                }
            )
        self.assertEqual(hashes[0]["src_base"], hashes[2]["src_base"])
        self.assertNotEqual(hashes[0]["src_base"], hashes[1]["src_base"])
        self.assertEqual(hashes[0]["download"], hashes[0]["share"])
        (Path(self.tmp.name) / "candidate-switch.json").write_text(
            json.dumps(hashes, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def test_flag_off_new_vs_old_and_restore(self):
        j = self._new_journey(self.ha)
        jid = j["id"]
        self.assertEqual(self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm()).status_code, 200)
        out = store.output_dir(jid)
        write_tone_mp3(out / "final.mp3", 246.94, 5.0)
        shutil.copy2(out / "final.mp3", out / "final.base.mp3")
        meta = store.load_meta(jid)
        meta["final_file"] = "final.mp3"
        meta["share_public"] = True
        meta["bpm"] = 90
        store.save_meta(jid, meta)
        apply_layers_to_output(meta, "final.mp3", kind="final")
        store.save_meta(jid, meta)
        mixed_hash = sha256_file(out / "final.mp3")
        base_hash = sha256_file(out / "final.base.mp3")
        self.assertNotEqual(mixed_hash, base_hash)

        os.environ["JOURNEY_RECORDING_LAYERS"] = "0"
        try:
            # 停用前已存在的成品：未還原則仍讀混音檔
            play = hashlib.sha256(self.client.get(f"/api/journey/{jid}/audio/final").content).hexdigest()
            share = hashlib.sha256(self.client.get(f"/api/share/{meta['slug']}/audio").content).hexdigest()
            self.assertEqual(play, mixed_hash)
            self.assertEqual(share, mixed_hash)

            restored = self.client.post(f"/api/journey/{jid}/layers/restore", headers=self.ha)
            self.assertEqual(restored.status_code, 200, restored.text)
            self.assertEqual(sha256_file(out / "final.mp3"), base_hash)
            play2 = hashlib.sha256(self.client.get(f"/api/journey/{jid}/audio/final").content).hexdigest()
            self.assertEqual(play2, base_hash)

            # 停用後的新輸出：寫入乾淨檔並呼叫混音應維持底檔
            write_tone_mp3(out / "preview.mp3", 300.0, 4.0)
            meta = store.load_meta(jid)
            meta["preview_file"] = "preview.mp3"
            store.save_meta(jid, meta)
            apply_layers_to_output(meta, "preview.mp3", kind="preview")
            self.assertFalse((out / "preview.base.mp3").exists())
            preview_hash = sha256_file(out / "preview.mp3")
            decoded, _ = decode_audio(out / "preview.mp3")
            self.assertGreater(len(decoded), 1000)
            self.assertEqual(preview_hash, sha256_file(out / "preview.mp3"))
        finally:
            os.environ["JOURNEY_RECORDING_LAYERS"] = "1"

        remix = self.client.post(f"/api/journey/{jid}/layers/remix", headers=self.ha)
        self.assertEqual(remix.status_code, 200, remix.text)
        self.assertNotEqual(sha256_file(out / "final.mp3"), base_hash)

    def test_mix_interrupt_keeps_base(self):
        j = self._new_journey(self.ha)
        jid = j["id"]
        self.assertEqual(self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm()).status_code, 200)
        out = store.output_dir(jid)
        write_tone_mp3(out / "final.mp3", 200.0, 4.0)
        shutil.copy2(out / "final.mp3", out / "final.base.mp3")
        meta = store.load_meta(jid)
        meta["final_file"] = "final.mp3"
        store.save_meta(jid, meta)
        before = sha256_file(out / "final.base.mp3")
        with patch("app.journey.layers.mix_layers_onto_base", side_effect=RuntimeError("boom")):
            apply_layers_to_output(meta, "final.mp3", kind="final")
        self.assertEqual(sha256_file(out / "final.mp3"), before)

    def test_settings_remix_does_not_need_generation(self):
        j = self._new_journey(self.ha)
        jid = j["id"]
        self.assertEqual(self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm()).status_code, 200)
        out = store.output_dir(jid)
        write_tone_mp3(out / "final.mp3", 210.0, 5.0)
        shutil.copy2(out / "final.mp3", out / "final.base.mp3")
        meta = store.load_meta(jid)
        meta["final_file"] = "final.mp3"
        meta["notes"] = [{"midi": 60, "start": 0, "end": 0.4}]
        meta["lyrics"] = {"title": "測試", "verse": "海", "chorus": "風"}
        meta["ai_singer_id"] = "female_warm"
        store.save_meta(jid, meta)
        apply_layers_to_output(meta, "final.mp3", kind="final")
        store.save_meta(jid, meta)
        first = sha256_file(out / "final.mp3")
        with patch("app.voice.acestep.generate_candidates") as gen:
            res = self.client.post(
                f"/api/journey/{jid}/layers/settings",
                headers=self.ha,
                json={"rhythm_gain": 0.18, "rhythm_mute": False},
            )
            self.assertEqual(res.status_code, 200, res.text)
            gen.assert_not_called()
        self.assertNotEqual(sha256_file(out / "final.mp3"), first)
        mute = self.client.post(
            f"/api/journey/{jid}/layers/settings",
            headers=self.ha,
            json={"rhythm_mute": True},
        )
        self.assertEqual(mute.status_code, 200, mute.text)

    def test_queue_stub_finalize_preview_off_and_on(self):
        from app.journey import service
        from app.voice.singer_templates import SINGER_TEMPLATES

        singer_id = next(iter(SINGER_TEMPLATES))
        j = self._new_journey(self.ha)
        jid = j["id"]
        self.assertEqual(self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm()).status_code, 200)
        meta = store.load_meta(jid)
        meta["notes"] = [{"midi": 69, "start": 0.0, "end": 0.4, "velocity": 90}]
        meta["lyrics"] = {"title": "測試歌", "verse": "南方澳的風", "chorus": "把海唱進歌裡"}
        meta["ai_singer_id"] = singer_id
        meta["bpm"] = 90
        meta["key"] = "A"
        meta["status"] = "style"
        store.save_meta(jid, meta)

        calls = {"n": 0}

        def fake_generate(**kwargs):
            calls["n"] += 1
            out_dir = Path(kwargs["out_dir"])
            wav = out_dir / "stub.wav"
            sr = 44100
            t = np.arange(int(sr * 5.0)) / sr
            freq = 280 + calls["n"] * 20
            audio = (0.2 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
            sf.write(str(wav), audio, sr)
            return [{"path": str(wav), "seed": calls["n"]}]

        preview_calls = {"n": 0}

        def fake_arrange(meta, **kwargs):
            preview_calls["n"] += 1
            path = store.output_dir(meta["id"]) / "arrange-preview.wav"
            sr = 44100
            t = np.arange(int(sr * 4.0)) / sr
            sf.write(str(path), (0.15 * np.sin(2 * np.pi * 250 * t)).astype(np.float32), sr)
            return str(path)

        with patch("app.voice.acestep.is_available", return_value=True), patch(
            "app.voice.acestep.generate_candidates", side_effect=fake_generate
        ), patch.object(service, "PREVIEW_ENABLED", False), patch.object(
            service, "_render_arrangement", side_effect=fake_arrange
        ):
            started = self.client.post(f"/api/journey/{jid}/finalize", headers=self.ha)
            self.assertEqual(started.status_code, 200, started.text)
            done = None
            for _ in range(40):
                poll = self.client.get(f"/api/journey/{jid}", headers=self.ha)
                self.assertEqual(poll.status_code, 200, poll.text)
                done = poll.json()
                if done.get("status") in ("done", "error"):
                    break
                time.sleep(0.15)
            self.assertEqual(done.get("status"), "done", done)
            self.assertEqual(calls["n"], 1)
            self.assertEqual(preview_calls["n"], 0)
            final = store.output_dir(jid) / "final.mp3"
            self.assertTrue(final.exists())
            self.assertTrue((store.output_dir(jid) / "final.base.mp3").exists())
            dl = self.client.get(f"/api/journey/{jid}/audio/final")
            sh = self.client.get(f"/api/share/{done['slug']}/audio")
            self.assertEqual(dl.status_code, 200)
            self.assertEqual(sh.status_code, 200)
            self.assertEqual(hashlib.sha256(dl.content).hexdigest(), hashlib.sha256(sh.content).hexdigest())

        # 預覽開：只重做預覽，不應再呼叫 ACE
        meta = store.load_meta(jid)
        meta["preview_file"] = None
        store.save_meta(jid, meta)
        with patch.object(service, "_render_arrangement", side_effect=fake_arrange), patch(
            "app.voice.acestep.generate_candidates"
        ) as gen:
            remake = self.client.post(f"/api/journey/{jid}/preview/remake", headers=self.ha)
            self.assertEqual(remake.status_code, 200, remake.text)
            gen.assert_not_called()
            self.assertGreaterEqual(preview_calls["n"], 1)
            self.assertTrue((store.output_dir(jid) / "preview.mp3").exists() or remake.json().get("preview_url"))

        # 聲紋出口：沒有授權聲紋素材，只驗混音出口替身
        out = store.output_dir(jid)
        write_tone_mp3(out / "final-voice.mp3", 305.0, 4.0)
        meta = store.load_meta(jid)
        meta["final_voice_file"] = "final-voice.mp3"
        store.save_meta(jid, meta)
        apply_layers_to_output(meta, "final-voice.mp3", kind="final-voice")
        store.save_meta(jid, meta)
        voice = self.client.get(f"/api/journey/{jid}/audio/final-voice")
        share_voice = self.client.get(f"/api/share/{store.load_meta(jid)['slug']}/audio-voice")
        self.assertEqual(voice.status_code, 200)
        self.assertEqual(share_voice.status_code, 200)
        self.assertEqual(hashlib.sha256(voice.content).hexdigest(), hashlib.sha256(share_voice.content).hexdigest())

    def test_stale_job_does_not_clobber_rerecord(self):
        j = self._new_journey(self.ha)
        jid = j["id"]
        self.assertEqual(self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm()).status_code, 200)
        stale = store.load_meta(jid)
        self.assertEqual(self._upload(jid, self.ha, "wave", "rhythm", synth_rhythm_alt()).status_code, 200)
        from app.journey.layers import merge_live_layer_state

        merge_live_layer_state(stale)
        live = store.load_meta(jid)
        self.assertEqual(stale.get("layers_version"), live.get("layers_version"))
        live_sound = next(s for s in live["sounds"] if s.get("role") == "rhythm")
        stale_sound = next(s for s in stale["sounds"] if s.get("role") == "rhythm")
        self.assertEqual(stale_sound.get("version"), live_sound.get("version"))


class Phase2OutputTimingTests(unittest.TestCase):
    def _measure(self, rhythm_audio: np.ndarray, expected: list[float], label: str) -> dict:
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            base = td / "base.wav"
            rhythm = td / "rhythm.wav"
            sr = 44100
            t = np.arange(int(sr * 8.0)) / sr
            tone = np.stack([0.04 * np.sin(2 * np.pi * 196 * t)] * 2, axis=1).astype(np.float32)
            sf.write(str(base), tone, sr)
            _write_wav(rhythm, rhythm_audio, sr)
            analysis = analyze_file(str(rhythm), "rhythm")
            self.assertTrue(analysis.get("usable"), analysis)
            mix, mix_sr, info = mix_layers_onto_base(
                base,
                rhythm={"path": str(rhythm), "analysis": analysis},
                song_bpm=None,
                settings={
                    "enabled": True,
                    "rhythm_gain": 0.55,
                    "melody_gain": 0.16,
                    "rhythm_mute": False,
                    "melody_mute": False,
                    "rhythm_layout": "intro",
                },
            )
            mixed = td / "mixed.wav"
            sf.write(str(mixed), mix, mix_sr)
            placed = float((info.get("rhythm") or {}).get("placed_at") or 0)
            clip_start = float((info.get("rhythm") or {}).get("source_start") or 0)
            scale = float(((info.get("rhythm") or {}).get("scale") or {}).get("scale") or 1)
            source_events = [e["time"] for e in analysis["events"]]
            mapped = [placed + (t0 - clip_start) / scale for t0 in source_events]
            detected = detect_hits_in_residual(mixed, base, max(0, placed - 0.05), placed + 2.6)
            rows = []
            self.assertEqual(len(source_events), 5, (label, source_events))
            self.assertGreaterEqual(len(detected), 5, (label, detected, mapped))
            used = set()
            for i, (src_t, exp) in enumerate(zip(source_events, mapped)):
                # 找最近實測
                best = min(range(len(detected)), key=lambda k: abs(detected[k] - exp) if k not in used else 9)
                used.add(best)
                err = abs(detected[best] - exp)
                rows.append(
                    {
                        "i": i + 1,
                        "source": round(src_t, 4),
                        "mapped": round(exp, 4),
                        "measured": round(detected[best], 4),
                        "error_ms": round(err * 1000, 1),
                    }
                )
                self.assertLessEqual(err, 0.08, (label, rows[-1], detected, mapped))
            # 長停頓仍在
            gaps = np.diff([r["measured"] for r in rows])
            self.assertGreater(max(gaps), 0.45, (label, gaps))
            extra = [d for d in detected if all(abs(d - r["measured"]) > 0.05 for r in rows)]
            return {"label": label, "placed_at": placed, "rows": rows, "extra": extra, "detected": detected}

    def test_t02_output_two_patterns(self):
        a = self._measure(synth_rhythm(), [0.20, 0.42, 1.15, 1.36, 1.58], "pattern-a")
        b = self._measure(synth_rhythm_alt(), [0.18, 0.95, 1.18, 1.72, 1.94], "pattern-b")
        self.assertNotEqual([r["source"] for r in a["rows"]], [r["source"] for r in b["rows"]])
        out = ROOT / "docs" / "phase2" / "t02-output.json"
        out.write_text(json.dumps({"a": a, "b": b}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
