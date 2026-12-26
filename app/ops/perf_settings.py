"""可回退的本機效能設定。未設定時維持原始行為。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path.home() / ".automusic-qa" / "performance"
SETTINGS = ROOT / "settings.json"

DEFAULTS = {
    "enabled": False,
    "reuse_mix": False,
    "cache_analysis": False,
    "fast_poll": False,
    "visitor_prewarm": False,
    "gemma_policy": "resident",
    "context_length": 131072,
    "parallel": 4,
    "gpu": None,
}


def get() -> dict:
    out = dict(DEFAULTS)
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if isinstance(data, dict):
        out.update({k: v for k, v in data.items() if k in DEFAULTS})
    if not out.get("enabled"):
        return dict(DEFAULTS)
    return out
