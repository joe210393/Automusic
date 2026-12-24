#!/usr/bin/env python3
"""用既有成品底檔產出 A/B/C/D 私有試聽檔。不提交音檔。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.audio.mix_layers import mix_layers_onto_base, write_mix_atomic
from app.audio.recording_layers import analyze_file
from tests.test_recording_layers import synth_melody, synth_rhythm


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True, help="乾淨底檔 mp3/wav")
    parser.add_argument("--out", required=True, help="輸出目錄（勿提交 Git）")
    parser.add_argument("--bpm", type=float, default=74)
    parser.add_argument("--key", default="A")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rhythm_path = out / "src-rhythm.wav"
    melody_path = out / "src-melody.wav"
    sf.write(str(rhythm_path), synth_rhythm(), 44100)
    sf.write(str(melody_path), synth_melody(), 44100)
    r_an = analyze_file(str(rhythm_path), "rhythm")
    m_an = analyze_file(str(melody_path), "melody")

    base = Path(args.base)
    settings = {
        "enabled": True,
        "rhythm_gain": 0.26,
        "melody_gain": 0.16,
        "rhythm_mute": False,
        "melody_mute": False,
        "rhythm_layout": "intro",
    }
    background = {**settings, "rhythm_layout": "background"}

    # A：原版複製
    a_path = out / "A-original.mp3"
    if base.suffix.lower() == ".mp3":
        a_path.write_bytes(base.read_bytes())
    else:
        write_mix_atomic(sf.read(str(base), always_2d=True)[0], 44100, a_path)

    variants = {
        "B-rhythm": {"rhythm": {"path": str(rhythm_path), "analysis": r_an}, "melody": None},
        "C-melody": {"rhythm": None, "melody": {"path": str(melody_path), "analysis": m_an}},
        "D-both": {
            "rhythm": {"path": str(rhythm_path), "analysis": r_an},
            "melody": {"path": str(melody_path), "analysis": m_an},
        },
        "B-rhythm-background": {"rhythm": {"path": str(rhythm_path), "analysis": r_an}, "melody": None, "settings": background},
        "D-both-background": {
            "rhythm": {"path": str(rhythm_path), "analysis": r_an},
            "melody": {"path": str(melody_path), "analysis": m_an},
            "settings": background,
        },
    }
    report = {
        "base": str(base),
        "rhythm_analysis_usable": r_an.get("usable"),
        "melody_analysis_usable": m_an.get("usable"),
        "settings": settings,
        "files": {"A": str(a_path)},
        "listen_points": {},
    }
    for name, mats in variants.items():
        use = mats.get("settings") or settings
        mix, sr, info = mix_layers_onto_base(
            base,
            rhythm=mats["rhythm"],
            melody=mats["melody"],
            song_bpm=args.bpm,
            song_key=args.key,
            settings=use,
        )
        dest = out / f"{name}.mp3"
        write_mix_atomic(mix, sr, dest)
        report["files"][name] = str(dest)
        report["listen_points"][name] = {
            "rhythm_at": (info.get("rhythm") or {}).get("placed_at"),
            "rhythm_placements": (info.get("rhythm") or {}).get("placements"),
            "melody_at": (info.get("melody") or {}).get("placed_at"),
            "rhythm_gain": use["rhythm_gain"],
            "melody_gain": use["melody_gain"],
            "rhythm_layout": use.get("rhythm_layout"),
            "note": "合成素材比較用，非正式真人驗收；音量維持 0.26／0.16",
        }

    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
