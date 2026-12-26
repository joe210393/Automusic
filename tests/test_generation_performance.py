import json
import shutil
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf


@pytest.fixture
def perf(tmp_path, monkeypatch):
    from app.ops import perf_settings

    p = tmp_path / "settings.json"
    monkeypatch.setattr(perf_settings, "SETTINGS", p)

    def set_values(**kw):
        p.write_text(json.dumps(kw))

    set_values(enabled=True, reuse_mix=True, cache_analysis=True, fast_poll=True, visitor_prewarm=True)
    return set_values


@pytest.fixture
def journey(tmp_path, monkeypatch):
    from app.journey import layers, store

    monkeypatch.setattr(store, "JOURNEYS_ROOT", tmp_path / "journeys")
    meta = store.create_journey()
    jid = meta["id"]
    sound = store.sounds_dir(jid) / "water-rhythm.wav"
    sf.write(sound, np.zeros(4800, dtype=np.float32), 48000)
    meta["sounds"] = [{"slot": "water", "role": "rhythm", "filename": sound.name, "version": 1, "usable": True}]
    meta["bpm"] = 90
    meta["key"] = "C"
    out = store.output_dir(jid)
    (out / "candidate_a.mp3").write_bytes(b"clean-base")
    store.save_meta(jid, meta)
    calls = []

    def fake_mix(base, **kw):
        calls.append(str(base))
        return np.zeros((10, 2), dtype=np.float32), 48000, {"rhythm": {"used": True}}

    def fake_write(mix, sr, dest):
        Path(dest).write_bytes(f"mixed-{len(calls)}".encode())
        return dest

    monkeypatch.setattr(layers, "mix_layers_onto_base", fake_mix)
    monkeypatch.setattr(layers, "write_mix_atomic", fake_write)
    return meta, out, calls


def test_publish_reuses_identical_mix(perf, journey):
    from app.journey import layers, service

    meta, out, calls = journey
    layers.ensure_clean_base(out, "candidate_a.mp3")
    layers.apply_layers_to_output(meta, "candidate_a.mp3", kind="candidate-a")
    service._publish_candidate_as_final(meta, out, "candidate_a.mp3")
    layers.apply_layers_to_output(meta, "final.mp3", kind="final")
    assert len(calls) == 1
    assert (out / "final.mp3").read_bytes() == (out / "candidate_a.mp3").read_bytes()
    assert (out / "final.base.mp3").read_bytes() == b"clean-base"


def test_publish_remixes_when_recording_changed(perf, journey):
    from app.journey import layers, service, store

    meta, out, calls = journey
    layers.ensure_clean_base(out, "candidate_a.mp3")
    layers.apply_layers_to_output(meta, "candidate_a.mp3", kind="candidate-a")
    changed = store.load_meta(meta["id"])
    changed["sounds"][0]["version"] = 2
    store.save_meta(meta["id"], changed)
    service._publish_candidate_as_final(meta, out, "candidate_a.mp3")
    assert len(calls) == 2


def test_publish_original_behavior_when_disabled(perf, journey):
    from app.journey import layers, service

    perf(enabled=False, reuse_mix=True)
    meta, out, calls = journey
    layers.ensure_clean_base(out, "candidate_a.mp3")
    layers.apply_layers_to_output(meta, "candidate_a.mp3", kind="candidate-a")
    service._publish_candidate_as_final(meta, out, "candidate_a.mp3")
    assert len(calls) == 2


def test_analysis_cache_follows_content_and_returns_copies(perf, tmp_path):
    from app.audio import recording_layers as r

    calls = []

    @r._cached_analysis
    def analyze(path):
        calls.append(path)
        return {"values": [len(calls)]}

    a = tmp_path / "a.wav"
    b = tmp_path / "b.wav"
    a.write_bytes(b"one")
    first = analyze(str(a))
    first["values"].append(99)
    shutil.copy2(a, b)
    assert analyze(str(b)) == {"values": [1]}
    b.write_bytes(b"two")
    assert analyze(str(b)) == {"values": [2]}
    perf(enabled=False)
    analyze(str(a))
    assert len(calls) == 3


def test_preflight_busy_does_not_change_models(perf, monkeypatch):
    from app.ops import preflight

    monkeypatch.setattr(preflight, "busy_state", lambda: {"busy": True, "jobs": {}, "perf_queue": {}})
    monkeypatch.setattr(preflight.mm, "_http_json", lambda url, timeout=2.5: {"data": {}})
    monkeypatch.setattr(preflight, "loaded_models", lambda: [])
    monkeypatch.setattr(preflight, "_website", lambda url: (True, "HTTP 200"))
    monkeypatch.setattr(preflight, "queue_summary", lambda: {
        "running": 1, "waiting": 2, "queued_total": 3, "composing": 0,
        "estimated_song_sec": 180, "estimated_new_sec": 720,
    })

    def forbidden(*a, **kw):
        raise AssertionError("busy preflight must not change models")

    monkeypatch.setattr(preflight, "load_gemma", forbidden)
    monkeypatch.setattr(preflight, "warm_gemma", forbidden)
    monkeypatch.setattr(preflight.mm, "_run", lambda cmd, timeout=20: (
        __import__("subprocess").CompletedProcess(cmd, 0, "1", "")
        if cmd[0] == "sysctl" else forbidden(cmd)
    ))
    result = preflight.prepare()
    assert result["busy"] is True
    assert result["queue"]["queued_total"] == 3


def test_publish_reuses_mix_not_yet_saved_to_disk(perf, journey):
    from app.journey import layers, service, store

    meta, out, calls = journey
    store.save_meta(meta["id"], meta)
    layers.ensure_clean_base(out, "candidate_a.mp3")
    layers.apply_layers_to_output(meta, "candidate_a.mp3", kind="candidate-a")
    service._publish_candidate_as_final(meta, out, "candidate_a.mp3")
    layers.apply_layers_to_output(meta, "final.mp3", kind="final")
    assert len(calls) == 1
    assert (out / "final.mp3").read_bytes() == (out / "candidate_a.mp3").read_bytes()
    assert meta.get("layer_mix_report")
