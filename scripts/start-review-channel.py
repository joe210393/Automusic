#!/usr/bin/env python3
"""啟動受驗證碼保護的驗收通道與本機管理頁；已在執行的服務保持不動。"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = Path("/tmp/automusic-v1-native/env.sh")
LOGS = Path.home() / ".automusic-qa" / "review-channel"


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def status(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


def load_env() -> dict:
    if not ENV_FILE.exists():
        raise SystemExit(f"找不到驗收環境設定：{ENV_FILE}")
    # Read simple exported assignments without printing credentials.
    env = dict(os.environ)
    import shlex

    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:]
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        parts = shlex.split(value)
        env[key.strip()] = parts[0] if parts else ""
    env["PATH"] = f"{Path.home()}/.lmstudio/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + env.get("PATH", "")
    env["PYTHONUNBUFFERED"] = "1"
    return env


def start(name: str, args: list[str], env: dict) -> int:
    LOGS.mkdir(parents=True, exist_ok=True)
    log = LOGS / f"{name}.log"
    with log.open("ab") as f:
        p = subprocess.Popen(args, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                             stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
    return p.pid


def wait_port(port: int, timeout: float = 60) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if listening(port):
            return
        time.sleep(1)
    raise SystemExit(f"連接埠 {port} 未啟動，請查看 {LOGS}")


def main() -> None:
    env = load_env()
    if not env.get("REVIEW_ACCESS_CODE"):
        raise SystemExit("驗收通道缺少驗證碼，未啟動。")
    expires = float(env.get("REVIEW_EXPIRES_AT") or 0)
    if expires and time.time() > expires:
        raise SystemExit("驗收通道已到期，未啟動。")
    py = str(ROOT / ".venv/bin/python3.11")
    for name, module, port in (
        ("backend", "app.main:app", 8790),
        ("gateway", "app.review.native_gateway:app", 8791),
        ("manager", "app.ops.local_manager:app", 8793),
    ):
        if not listening(port):
            start(name, [py, "-m", "uvicorn", module, "--host", "127.0.0.1", "--port", str(port)], env)
        wait_port(port)

    if status("http://127.0.0.1:8791/") != 401:
        raise SystemExit("驗收閘道未回傳預期的登入保護，未開啟公開通道。")

    state_path = LOGS / "channel.json"
    state = {}
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        pass
    url = state.get("url")
    alive = False
    if state.get("tunnel_pid"):
        p = subprocess.run(["ps", "-p", str(state["tunnel_pid"]), "-o", "command="], capture_output=True, text=True)
        alive = "cloudflared" in p.stdout and "127.0.0.1:8791" in p.stdout

    if not alive:
        existing = subprocess.run(["pgrep", "-f", "cloudflared tunnel --url http://127.0.0.1:8791"],
                                  capture_output=True, text=True).stdout.split()
        if existing:
            raise SystemExit("已有另一個驗收通道程序，未重複啟動。")
        binary = shutil.which("cloudflared", path=env["PATH"])
        if not binary:
            raise SystemExit("找不到 cloudflared")
        log = LOGS / "tunnel.log"
        offset = log.stat().st_size if log.exists() else 0
        pid = start("tunnel", [binary, "tunnel", "--url", "http://127.0.0.1:8791", "--no-autoupdate"], env)
        url = None
        end = time.time() + 60
        while time.time() < end:
            with log.open("rb") as f:
                f.seek(offset)
                text = f.read().decode(errors="replace")
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
            if m:
                url = m.group(0)
                break
            time.sleep(1)
        if not url:
            raise SystemExit(f"未取得驗收網址，請查看 {log}")
        LOGS.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"url": url, "tunnel_pid": pid}, indent=2))

    print(f"驗收網址：{url}")
    print("本機管理頁：http://127.0.0.1:8793/")


if __name__ == "__main__":
    main()
