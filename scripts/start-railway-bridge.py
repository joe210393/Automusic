#!/usr/bin/env python3
"""Start the dedicated, loopback-only Mac worker used by Railway."""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.getenv("AUTOMUSIC_BRIDGE_DATA", str(Path.home() / ".automusic-bridge")))


def main() -> None:
    os.umask(0o077)
    DATA.mkdir(parents=True, exist_ok=True)
    token_file = DATA / "token"
    if not token_file.is_file() or len(token_file.read_text().strip()) < 32:
        raise SystemExit(f"缺少回連密鑰：{token_file}")

    env = dict(os.environ)
    for key in ("AUTOMUSIC_BRIDGE_TOKEN", "LM_PROXY_TOKEN", "REVIEW_ACCESS_CODE", "REVIEW_SESSION_SECRET"):
        env.pop(key, None)
    env.update({
        "AUTOMUSIC_BRIDGE_MODE": "worker",
        "AUTOMUSIC_BRIDGE_DATA": str(DATA),
        "AUTOMUSIC_BRIDGE_TOKEN_FILE": str(token_file),
        "JOURNEYS_DIR": str(DATA / "journeys"),
        "ACCOUNTS_DIR": str(DATA / "accounts"),
        "OPS_DIR": str(DATA / "ops"),
        "CONTENT_DIR": str(DATA / "content"),
        "RECORDINGS_DIR": str(DATA / "recordings"),
        "VOICEPRINT_DIR": str(DATA / "voiceprint"),
        "JOURNEY_RECORDING_LAYERS": "1",
        "JOURNEY_PREVIEW": "0",
        "JOURNEY_NATIVE_ONLY": "1",
        "LM_STUDIO_URL": "http://127.0.0.1:1234/v1/chat/completions",
        "LM_STUDIO_URLS": "http://127.0.0.1:1234/v1/chat/completions",
        "LM_STUDIO_MODEL": "google/gemma-3-12b",
        "LM_STUDIO_MAX_TOKENS": "1024",
        "ACESTEP_URL": "http://127.0.0.1:8001",
        "ACESTEP_REMOTE_URLS": "",
        "RENDER_REMOTE_URLS": "",
        "ACESTEP_MODEL": "acestep-v15-xl-turbo",
        "ACESTEP_LM_MODEL": "acestep-5Hz-lm-4B",
        "ACESTEP_THINKING": "1",
        "ACESTEP_SHIFT": "3.0",
        "ACESTEP_PRODUCTION_CAPTION": "1",
        "ACESTEP_CAPTION_MODE": "v2",
        "ACESTEP_METAS_MODE": "clamped",
        "ACESTEP_INFERENCE_STEPS": "8",
        "ACESTEP_BATCH_SIZE": "1",
        "ACESTEP_FULL_DURATION_SEC": "180",
        "ACESTEP_AUDIO_FORMAT": "wav",
        "PYTHONUNBUFFERED": "1",
    })
    env["PATH"] = f"{Path.home()}/.lmstudio/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + env.get("PATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(ROOT), "/opt/homebrew/lib/python3.11/site-packages", env.get("PYTHONPATH", "")) if p
    )

    # Jobs are transient copies; Railway's persistent volume is authoritative.
    jobs = DATA / "jobs"
    if jobs.exists():
        shutil.rmtree(jobs)
    jobs.mkdir()
    (DATA / "active.json").write_text(json.dumps({"pid": os.getpid(), "active": []}))
    os.chdir(ROOT)
    python = str(ROOT / ".venv/bin/python3.11")
    os.execve(python, [
        python, "-m", "uvicorn", "app.bridge.worker:app",
        "--host", "127.0.0.1", "--port", "8794", "--no-access-log",
    ], env)


if __name__ == "__main__":
    sys.exit(main())
