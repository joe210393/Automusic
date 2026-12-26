"""本機音樂服務模式：活動、一般、休眠。只綁本機管理使用。"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

STATE_PATH = Path.home() / ".automusic-qa" / "music-mode.json"
ACE_HEALTH = "http://127.0.0.1:8001/health"
PROD_QUEUE = "http://127.0.0.1:8080/api/music-queue?local=1"
NATIVE_QUEUE = "http://127.0.0.1:8790/api/music-queue?local=1"
LM_MODELS = "http://127.0.0.1:1234/v1/models"
GEMMA = "google/gemma-3-12b"
PROD_JOURNEYS = Path("/Users/hung-weichen/Automusic/journeys")
NATIVE_JOURNEYS = Path("/tmp/automusic-v1-native/journeys")
BUSY_STATUSES = {"composing", "finalizing", "queued"}
STALE_BUSY_SEC = 2 * 3600


def _run(cmd: List[str], timeout: float = 20.0) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _http_json(url: str, timeout: float = 2.5) -> Optional[dict]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError):
        return None


def _lms_ps() -> List[dict]:
    try:
        proc = _run(["lms", "ps"], timeout=8)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] != "IDENTIFIER":
            rows.append({"id": parts[0], "model": parts[1], "status": parts[2], "size": parts[3] if len(parts) > 3 else ""})
    return rows


def _ace_pids() -> List[int]:
    try:
        proc = _run(["lsof", "-nP", "-iTCP:8001", "-sTCP:LISTEN", "-t"], timeout=5)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    pids = []
    for line in (proc.stdout or "").splitlines():
        if line.strip().isdigit():
            pids.append(int(line.strip()))
    return pids


def _rss_mb(pid: int) -> Optional[float]:
    try:
        proc = _run(["ps", "-o", "rss=", "-p", str(pid)], timeout=4)
        raw = (proc.stdout or "").strip()
        if raw.isdigit():
            return round(int(raw) / 1024.0, 1)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return None


def _memory() -> dict:
    info: Dict[str, Any] = {"sampler": "sysctl+ps", "note": "程序 RSS 會低估 ACE；請同時看系統壓力與 swap。"}
    try:
        proc = _run(["sysctl", "-n", "hw.memsize"], timeout=3)
        info["mem_bytes"] = int((proc.stdout or "0").strip() or 0)
    except Exception:
        info["mem_bytes"] = None
    try:
        proc = _run(["sysctl", "vm.swapusage"], timeout=3)
        info["swap"] = (proc.stdout or "").strip()
    except Exception:
        info["swap"] = None
    try:
        proc = _run(["memory_pressure"], timeout=5)
        text = proc.stdout or ""
        free = None
        for line in text.splitlines():
            if "System-wide memory free percentage" in line:
                free = line.split(":")[-1].strip()
        info["memory_free"] = free
    except Exception:
        info["memory_free"] = None
    ace = []
    for pid in _ace_pids():
        ace.append({"pid": pid, "rss_mb": _rss_mb(pid)})
    info["ace_processes"] = ace
    lm_rss = 0.0
    try:
        proc = _run(["ps", "-axo", "rss=,command="], timeout=5)
        for line in (proc.stdout or "").splitlines():
            if "LM Studio" in line or "llmworker" in line.lower() or "lms" in line:
                rss = line.strip().split(None, 1)[0]
                if rss.isdigit():
                    lm_rss += int(rss) / 1024.0
    except Exception:
        pass
    info["lm_rss_mb_sum"] = round(lm_rss, 1)
    return info


def _busy_journeys(root: Path) -> List[dict]:
    found = []
    if not root.exists():
        return found
    for meta_path in root.glob("*/meta.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        status = str(meta.get("status") or "")
        if status not in BUSY_STATUSES:
            continue
        updated = str(meta.get("updated") or meta.get("created") or "")
        stale = False
        if updated:
            try:
                stamp = datetime.fromisoformat(updated.replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                stale = (datetime.now(timezone.utc) - stamp).total_seconds() > STALE_BUSY_SEC
            except ValueError:
                stale = False
        if stale:
            continue
        found.append({"id": meta.get("id"), "status": status})
    return found


def bridge_jobs() -> List[dict]:
    path = Path(os.getenv("AUTOMUSIC_BRIDGE_DATA", str(Path.home() / ".automusic-bridge"))) / "active.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
        if pid <= 0:
            return []
        os.kill(pid, 0)
        return list(data.get("active") or [])
    except (OSError, ValueError, TypeError):
        return []


def job_state() -> dict:
    prod_q = _http_json(PROD_QUEUE) or {}
    native_q = _http_json(NATIVE_QUEUE) or {}
    prod_busy = _busy_journeys(PROD_JOURNEYS)
    native_busy = _busy_journeys(NATIVE_JOURNEYS)
    remote = bridge_jobs()
    busy = bool(
        int(prod_q.get("running") or 0)
        or int(prod_q.get("waiting") or 0)
        or int(native_q.get("running") or 0)
        or int(native_q.get("waiting") or 0)
        or prod_busy
        or native_busy
        or remote
    )
    return {
        "busy": busy,
        "railway": remote,
        "production": {"queue": prod_q, "journeys": prod_busy, "reachable": bool(prod_q)},
        "native": {"queue": native_q, "journeys": native_busy, "reachable": bool(native_q)},
    }


def current_mode() -> str:
    if STATE_PATH.exists():
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            mode = str(data.get("mode") or "")
            if mode in ("activity", "general", "sleep"):
                return mode
        except Exception:
            pass
    ace_up = bool(_http_json(ACE_HEALTH))
    loaded = any(row.get("model") == GEMMA or row.get("id") == GEMMA for row in _lms_ps())
    if ace_up and loaded:
        return "activity"
    if ace_up and not loaded:
        return "general"
    return "sleep"


def _save_mode(mode: str, detail: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps({"mode": mode, "updated": time.time(), **detail}, ensure_ascii=False, indent=2), encoding="utf-8")


def status() -> dict:
    ace = _http_json(ACE_HEALTH) or {}
    ace_data = ace.get("data") if isinstance(ace.get("data"), dict) else ace
    models = _lms_ps()
    gemma = next((row for row in models if GEMMA in (row.get("id"), row.get("model"))), None)
    jobs = job_state()
    return {
        "mode": current_mode(),
        "ace": {
            "up": bool(ace),
            "model": (ace_data or {}).get("loaded_model"),
            "lm": (ace_data or {}).get("loaded_lm_model"),
            "ready": bool((ace_data or {}).get("models_initialized")),
        },
        "gemma": {
            "loaded": bool(gemma),
            "status": (gemma or {}).get("status"),
            "size": (gemma or {}).get("size"),
        },
        "lm_models": models,
        "memory": _memory(),
        "jobs": jobs,
        "sleep_blocked": jobs["busy"],
        "shared_ace": True,
    }


def _wait_ace(timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = _http_json(ACE_HEALTH) or {}
        payload = data.get("data") if isinstance(data.get("data"), dict) else data
        if payload.get("models_initialized") and payload.get("loaded_model") == "acestep-v15-xl-turbo":
            return True
        time.sleep(1)
    return False


def switch_mode(target: str) -> dict:
    if target not in ("activity", "general", "sleep"):
        raise ValueError("模式只能是 activity、general 或 sleep")
    jobs = job_state()
    if target == "sleep" and jobs["busy"]:
        return {"ok": False, "error": "正式站或驗收站仍有生成工作，不能休眠。", "jobs": jobs, "status": status()}
    uid = os.getuid()
    plist = str(Path.home() / "Library/LaunchAgents/com.automusic.acestep.plist")
    log: List[str] = []
    if target == "activity":
        ace_now = _http_json(ACE_HEALTH) or {}
        ace_payload = ace_now.get("data") if isinstance(ace_now.get("data"), dict) else ace_now
        ace_ready = bool(ace_payload.get("models_initialized") and ace_payload.get("loaded_model") == "acestep-v15-xl-turbo")
        if not ace_ready:
            _run(["launchctl", "load", "-w", plist], timeout=10)
            _run(["launchctl", "kickstart", f"gui/{uid}/com.automusic.acestep"], timeout=10)
        loaded = any(GEMMA in (row.get("id"), row.get("model")) for row in _lms_ps())
        if not loaded:
            from app.ops.perf_settings import get as perf_get

            perf = perf_get()
            if perf.get("enabled"):
                from app.ops.preflight import load_gemma

                try:
                    load_gemma()
                    log.append("Gemma 12B 已載入")
                except Exception as e:
                    return {"ok": False, "error": str(e), "log": log, "status": status()}
            else:
                load = _run(["lms", "load", GEMMA, "--parallel", "4", "-y"], timeout=180)
                log.append((load.stdout or load.stderr or "").strip())
        ready = _wait_ace()
        if not ready:
            return {"ok": False, "error": "ACE 尚未就緒", "log": log, "status": status()}
        _save_mode("activity", {"ace": True, "gemma": True})
    elif target == "general":
        if jobs["busy"]:
            return {"ok": False, "error": "生成進行中，先保持模型熱機。", "jobs": jobs, "status": status()}
        unload = _run(["lms", "unload", GEMMA], timeout=60)
        log.append((unload.stdout or unload.stderr or "").strip())
        if not _http_json(ACE_HEALTH):
            _run(["launchctl", "load", "-w", plist], timeout=10)
            _run(["launchctl", "kickstart", "-k", f"gui/{uid}/com.automusic.acestep"], timeout=10)
            if not _wait_ace():
                return {"ok": False, "error": "一般模式需要 ACE 保持熱機，但 ACE 尚未就緒", "log": log, "status": status()}
        _save_mode("general", {"ace": True, "gemma": False})
    else:
        _run(["lms", "unload", GEMMA], timeout=60)
        _run(["launchctl", "bootout", f"gui/{uid}/com.automusic.acestep"], timeout=15)
        time.sleep(1)
        _save_mode("sleep", {"ace": False, "gemma": False})
    return {"ok": True, "mode": target, "log": log, "status": status()}
