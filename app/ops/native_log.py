"""原生驗收生成紀錄：只記本機 LM Studio 與 ACE-STEP 實際呼叫。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

from app.util.timeutil import now_iso

OPS_ROOT = Path(os.getenv("OPS_DIR", "ops_data"))
LOG_PATH = OPS_ROOT / "native-generation.jsonl"


def native_only() -> bool:
    return os.getenv("JOURNEY_NATIVE_ONLY", "0").strip().lower() in ("1", "true", "yes")


def append_native_log(entry: Dict[str, Any]) -> None:
    OPS_ROOT.mkdir(parents=True, exist_ok=True)
    row = {"at": now_iso(), **entry}
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_native_log(limit: int = 200) -> list:
    if not LOG_PATH.exists():
        return []
    rows = []
    for line in LOG_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows[-limit:]
