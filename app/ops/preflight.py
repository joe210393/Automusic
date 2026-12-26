"""活動前一鍵準備。忙碌時只檢查，不載入、不重啟、不卸載模型。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

from app.ops import music_modes as mm

ROOT = Path(__file__).resolve().parents[2]
PERF_ROOT = Path.home() / ".automusic-qa" / "performance"
SETTINGS = PERF_ROOT / "settings.json"
_lock = threading.Lock()


def settings() -> dict:
    from app.ops.perf_settings import get

    return get()


def lms_bin() -> str:
    found = shutil.which("lms")
    if found:
        return found
    return str(Path.home() / ".lmstudio" / "bin" / "lms")


def loaded_models() -> List[dict]:
    p = subprocess.run([lms_bin(), "ps", "--json"], capture_output=True, text=True, timeout=15)
    if p.returncode:
        raise RuntimeError("無法讀取 LM Studio 模型狀態")
    data = json.loads(p.stdout or "[]")
    if not isinstance(data, list):
        raise RuntimeError("LM Studio 回傳格式不正確")
    return data


def find_gemma(models: List[dict]) -> List[dict]:
    return [m for m in models if m.get("identifier") == mm.GEMMA or m.get("modelKey") == mm.GEMMA]


def load_gemma() -> None:
    cfg = settings()
    args = [
        lms_bin(), "load", mm.GEMMA, "--identifier", mm.GEMMA,
        "-c", str(int(cfg["context_length"])),
        "--parallel", str(int(cfg["parallel"])), "-y",
    ]
    if cfg.get("gpu"):
        args += ["--gpu", str(cfg["gpu"])]
    p = subprocess.run(args, capture_output=True, text=True, timeout=180)
    if p.returncode:
        raise RuntimeError("Gemma 12B 載入失敗")


def busy_state() -> dict:
    jobs = mm.job_state()
    perf_q = mm._http_json("http://127.0.0.1:8792/api/music-queue") or {}
    perf_jobs = mm._busy_journeys(Path("/tmp/automusic-perf/journeys"))
    isolated = Path.home() / ".automusic-qa" / "2026-12-26" / "isolated" / "journeys"
    isolated_jobs = mm._busy_journeys(isolated)
    benchmark = False
    try:
        p = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True, timeout=5)
        benchmark = any(
            "2026-12-26/bench.py" in line or line.strip().endswith("bench.py") or " bench.py " in line
            or any(line.strip().endswith(name) or f" {name} " in line for name in ("e2e.py", "lm_bench.py", "restart_ace.py"))
            for line in p.stdout.splitlines()
        )
    except Exception:
        pass
    lm_busy = False
    try:
        for m in loaded_models():
            st = str(m.get("status") or "idle").lower()
            if st != "idle" or int(m.get("queued") or 0) > 0:
                lm_busy = True
    except Exception:
        pass
    busy = bool(
        jobs["busy"] or perf_q.get("running") or perf_q.get("waiting")
        or perf_jobs or isolated_jobs or benchmark or lm_busy
    )
    return {"busy": busy, "jobs": jobs, "perf_queue": perf_q}


def queue_summary() -> dict:
    jobs = mm.job_state()
    running = waiting = 0
    estimates = []
    composing = 0
    for side in ("production", "native"):
        q = jobs[side]["queue"]
        running += int(q.get("running") or 0)
        waiting += int(q.get("waiting") or 0)
        if q.get("song_sec"):
            estimates.append(float(q["song_sec"]))
        composing += sum(1 for j in jobs[side]["journeys"] if j.get("status") == "composing")
    for job in jobs.get("railway", []):
        if job.get("operation") == "finalize":
            if job.get("state") == "running":
                running += 1
            else:
                waiting += 1
        elif job.get("operation") in ("compose", "regenerate"):
            composing += 1
    perf_q = mm._http_json("http://127.0.0.1:8792/api/music-queue?local=1", timeout=0.5) or {}
    running += int(perf_q.get("running") or 0)
    waiting += int(perf_q.get("waiting") or 0)
    measured = None
    try:
        report = json.loads((PERF_ROOT / "estimate.json").read_text(encoding="utf-8"))
        measured = float(report["full_sec"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # Use the slower observed backend estimate when available.
    estimate = measured or (max(estimates) if estimates else 240.0)
    return {
        "running": running,
        "waiting": waiting,
        "queued_total": running + waiting,
        "composing": composing,
        "estimated_song_sec": round(estimate),
        "estimated_new_sec": round(estimate * (running + waiting + 1)),
        "estimate_source": "measured" if measured else "queue",
    }


def _website(url: str) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            return 200 <= r.status < 400, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:
        return False, type(e).__name__


def warm_gemma() -> float:
    from app.lyrics.ai_writer import build_lyrics_prompts

    system, _ = build_lyrics_prompts(["蘇澳"], "ballad")
    system = (
        "你正在為一趟真實的蘇澳／台灣海岸旅行寫專屬歌曲。\n"
        "歌詞要像遊客會帶走的紀念，溫暖、有畫面，不要科技詞彙。\n\n" + system
    )
    body = {
        "model": mm.GEMMA,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": "請回覆：好"},
        ],
        "temperature": 0,
        "max_tokens": 1,
    }
    req = urllib.request.Request(
        "http://127.0.0.1:1234/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t = time.time()
    with urllib.request.urlopen(req, timeout=120) as r:
        json.loads(r.read().decode())
    return time.time() - t


def _check_mixing() -> str:
    import numpy as np
    import soundfile as sf
    from app.audio.mastering import find_ffmpeg, master_to_mp3
    from app.audio.mix_layers import mix_layers_onto_base, mix_settings, write_mix_atomic

    if not find_ffmpeg():
        raise RuntimeError("找不到 ffmpeg")
    with tempfile.TemporaryDirectory(prefix="automusic-preflight-") as d:
        d = Path(d)
        sr = 48000
        t = np.arange(sr * 2, dtype=np.float32) / sr
        wave = 0.1 * np.sin(2 * np.pi * 220 * t)
        src = d / "test.wav"
        sf.write(src, np.stack([wave, wave], axis=1), sr)
        base = master_to_mp3(str(src), out_mp3=str(d / "base.mp3"))
        if not base:
            raise RuntimeError("母帶測試失敗")
        cfg = mix_settings({})
        mix, out_sr, _ = mix_layers_onto_base(Path(base), materials=[], settings=cfg)
        if not np.isfinite(mix).all():
            raise RuntimeError("混音輸出含有無效數值")
        out = write_mix_atomic(mix, out_sr, d / "mix.mp3")
        if not out.exists() or out.stat().st_size < 1000:
            raise RuntimeError("混音 MP3 輸出失敗")
    return f"母帶與 E 版混音正常（{cfg.get('profile')} / {cfg.get('rhythm_layout')}）"


def prepare(warm: bool = True) -> dict:
    if not _lock.acquire(blocking=False):
        return {"ok": False, "busy": True, "error": "已有另一個準備作業正在執行。", "checks": []}
    try:
        started = time.time()
        checks: List[Dict[str, Any]] = []

        def add(name: str, ok: bool, detail: str, level: str | None = None):
            checks.append({"name": name, "ok": bool(ok), "level": level or ("ok" if ok else "error"), "detail": detail})

        initial = busy_state()
        blocked = initial["busy"]

        def can_change() -> bool:
            return warm and not blocked and not busy_state()["busy"]

        ace = mm._http_json(mm.ACE_HEALTH) or {}
        data = ace.get("data") if isinstance(ace.get("data"), dict) else ace
        ace_ready = bool(data.get("models_initialized") and data.get("llm_initialized"))
        if not ace_ready and can_change():
            # Never restart an existing process that may still be loading.
            pids = mm._ace_pids()
            running = subprocess.run(
                ["launchctl", "print", f"gui/{os.getuid()}/com.automusic.acestep"],
                capture_output=True, text=True, timeout=10,
            )
            process_running = bool(pids) or ("state = running" in (running.stdout or ""))
            if not process_running:
                plist = str(Path.home() / "Library/LaunchAgents/com.automusic.acestep.plist")
                if running.returncode != 0:
                    mm._run(["launchctl", "bootstrap", f"gui/{os.getuid()}", plist], timeout=10)
                mm._run(["launchctl", "kickstart", f"gui/{os.getuid()}/com.automusic.acestep"], timeout=10)
            mm._wait_ace(timeout=180)
            ace = mm._http_json(mm.ACE_HEALTH) or {}
            data = ace.get("data") if isinstance(ace.get("data"), dict) else ace
        add("ACE-STEP", bool(ace), "服務正常" if ace else "服務未連線")
        ace_models = (
            bool(data.get("models_initialized"))
            and data.get("loaded_model") == "acestep-v15-xl-turbo"
            and bool(data.get("llm_initialized"))
            and data.get("loaded_lm_model") == "acestep-5Hz-lm-4B"
        )
        add("ACE 模型", ace_models, f"{data.get('loaded_model') or '未載入'} / {data.get('loaded_lm_model') or '未載入'}")

        lm = mm._http_json(mm.LM_MODELS)
        add("LM Studio", lm is not None, "服務正常" if lm is not None else "服務未連線")
        try:
            gemma = find_gemma(loaded_models()) if lm is not None else []
            if lm is not None and not gemma and can_change():
                load_gemma()
                gemma = find_gemma(loaded_models())
            if gemma:
                g = gemma[0]
                add("Gemma 12B", len(gemma) == 1,
                    f"已載入 {len(gemma)} 份；Context {g.get('contextLength')}；Parallel {g.get('parallel')}")
                if can_change():
                    sec = warm_gemma()
                    add("作詞熱機", True, f"完成，{sec:.1f} 秒")
                else:
                    add("作詞熱機", True, "目前忙碌或僅檢查，略過熱機", "warn")
            else:
                add("Gemma 12B", False, "未載入")
        except Exception as e:
            add("Gemma 12B", False, f"檢查失敗：{e}")

        state = busy_state()
        q = queue_summary()
        add("佇列", True,
            f"製作中 {q['running']} 首，等待 {q['waiting']} 首，作詞中 {q['composing']} 首"
            + ("；忙碌期間未重啟或卸載模型" if state["busy"] or blocked else ""),
            "warn" if state["busy"] or blocked else "ok")

        free_gb = shutil.disk_usage(ROOT).free / 1024**3
        add("剩餘磁碟", free_gb >= 5, f"剩餘 {free_gb:.1f} GB",
            "ok" if free_gb >= 20 else "warn" if free_gb >= 5 else "error")

        pressure = mm._run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], timeout=5).stdout.strip()
        free = mm._run(["sysctl", "-n", "kern.memorystatus_level"], timeout=5).stdout.strip()
        swap = mm._run(["sysctl", "-n", "vm.swapusage"], timeout=5).stdout.strip()
        pressure_name = {"1": "正常", "2": "警告", "4": "嚴重"}.get(pressure, "未知")
        add("記憶體壓力", pressure != "4",
            f"{pressure_name}；可用比例 {free or '?'}%；{swap}",
            "ok" if pressure == "1" else "error" if pressure == "4" else "warn")

        ok, detail = _website("http://127.0.0.1:8080/")
        add("正式網站", ok, detail)
        ok_native, detail_native = _website("http://127.0.0.1:8790/")
        add("驗收網站", ok_native, detail_native,
            "ok" if ok_native else "warn")

        if can_change():
            try:
                add("混音功能", True, _check_mixing())
            except Exception as e:
                add("混音功能", False, f"檢查失敗：{e}")
        else:
            from app.audio.mastering import find_ffmpeg
            ok_mix = bool(find_ffmpeg())
            add("混音功能", ok_mix,
                "忙碌期間僅確認 ffmpeg，未執行混音測試" if ok_mix else "找不到 ffmpeg",
                "warn" if ok_mix else "error")

        result = {
            "ok": all(c["ok"] for c in checks),
            "busy": bool(blocked or state["busy"]),
            "checks": checks,
            "queue": queue_summary(),
            "elapsed_sec": round(time.time() - started, 2),
            "finished_at": time.time(),
        }
        return result
    finally:
        _lock.release()
