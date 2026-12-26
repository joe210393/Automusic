#!/usr/bin/env python3
"""一鍵回復 2026-12-26 效能優化前的生成設定；保留歌曲、模型與 E 版混音。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

from app.ops import music_modes as mm
from app.ops import perf_settings, preflight


def main() -> int:
    if preflight.busy_state()["busy"]:
        print("目前有生成工作，未回復任何設定。請等歌曲完成後再執行。")
        return 1

    perf_settings.ROOT.mkdir(parents=True, exist_ok=True)
    perf_settings.SETTINGS.write_text(
        json.dumps(perf_settings.DEFAULTS, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    qa = Path.home() / ".automusic-qa" / "2026-12-26"
    enabled = qa / "profile-enabled"
    had_profile = enabled.exists()
    if had_profile:
        enabled.replace(qa / f"profile-disabled-{int(time.time())}")
    (qa / "control.json").write_text(json.dumps({"sync": True}) + "\n", encoding="utf-8")

    backup = qa / "backup" / "start-acestep-api.sh"
    if backup.exists():
        shutil.copy2(backup, ROOT / "scripts" / "start-acestep-api.sh")

    gemma = preflight.find_gemma(preflight.loaded_models())
    needs_reload = not gemma or any(
        g.get("contextLength") != 131072 or g.get("parallel") != 4 for g in gemma
    )
    if needs_reload:
        if any(str(g.get("status") or "idle").lower() != "idle" for g in gemma):
            print("Gemma 忙碌中，未卸載。")
            return 1
        for g in gemma:
            if g.get("identifier") == mm.GEMMA:
                subprocess.run([preflight.lms_bin(), "unload", mm.GEMMA], check=True, timeout=60)
        if not preflight.find_gemma(preflight.loaded_models()):
            subprocess.run(
                [preflight.lms_bin(), "load", mm.GEMMA, "--identifier", mm.GEMMA,
                 "-c", "131072", "--parallel", "4", "-y"],
                check=True, timeout=180,
            )

    if had_profile or "--restart-ace" in sys.argv:
        if preflight.busy_state()["busy"]:
            print("設定已回復；目前有生成工作，ACE 將在下次重啟時完全回復。")
            return 1
        subprocess.run(
            ["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/com.automusic.acestep"],
            check=True, timeout=20,
        )
        time.sleep(3)
        if not mm._wait_ace(timeout=180):
            print("設定已回復，但 ACE 尚未完成啟動，請稍後檢查。")
            return 1

    print("已回復原本的生成設定。歌曲、模型與 E 版混音均保留。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
