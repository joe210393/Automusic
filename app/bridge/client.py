from __future__ import annotations

import copy
import json
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

import requests

from app.bridge.common import (
    OFFLINE,
    BridgeError,
    atomic_copy,
    connection,
    journey_files,
    pack,
    restore_caches,
    sha256,
    unpack,
    valid_caches,
)
from app.journey import store

_lock = threading.Lock()
_active: set[str] = set()
POLL_SEC = 1.5
GRACE_SEC = 90
TOTAL_SEC = 3600


def request(method: str, path: str, **kwargs) -> requests.Response:
    url, headers = connection()
    headers.update(kwargs.pop("headers", {}))
    return requests.request(
        method,
        url + path,
        headers=headers,
        timeout=kwargs.pop("timeout", (5, 60)),
        allow_redirects=False,
        **kwargs,
    )


def health() -> dict:
    try:
        r = request("GET", "/bridge/health", timeout=(4, 12))
        if r.status_code in (401, 403):
            raise BridgeError("本機音樂製作服務的身分驗證失敗，請通知工作人員。")
        if r.status_code != 200:
            raise BridgeError(OFFLINE)
        data = r.json()
        if not isinstance(data, dict) or data.get("service") != "automusic-bridge":
            raise BridgeError(OFFLINE)
        return data
    except (requests.RequestException, ValueError) as e:
        raise BridgeError(OFFLINE) from e


def _detail(r: requests.Response) -> str:
    if r.status_code in (401, 403):
        return "本機音樂製作服務的身分驗證失敗，請通知工作人員。"
    try:
        d = r.json().get("detail")
        if isinstance(d, str) and d:
            return d
    except Exception:
        pass
    return OFFLINE


def _hashes(root: Path) -> dict:
    return {name: sha256(p.read_bytes()) for name, p in journey_files(root).items()}


def _progress(jid: str, operation: str, progress: dict) -> None:
    if operation not in ("compose", "finalize", "finalize_voice"):
        return
    current = store.load_meta(jid)
    changed = False
    for key in ("compose_steps", "finalize_progress"):
        if key in progress and progress[key] != current.get(key):
            value = progress[key]
            # Publish completion only after the returned audio is stored.
            if key == "finalize_progress" and isinstance(value, dict) and int(value.get("pct") or 0) >= 100:
                value = {"pct": 98, "label": "傳回成品"}
            current[key] = value
            changed = True
    if changed:
        store.save_meta(jid, current)


def _merge(initial: dict, current: dict, result: dict) -> dict:
    merged = copy.deepcopy(result)
    for key in set(initial) | set(current):
        if key in ("updated", "compose_steps", "finalize_progress"):
            continue
        if current.get(key) != initial.get(key) or (key in current) != (key in initial):
            if key in current:
                merged[key] = copy.deepcopy(current[key])
            else:
                merged.pop(key, None)
    for key in ("id", "slug", "account_id", "created"):
        if key in initial:
            merged[key] = current.get(key, initial[key])
    return merged


def execute(
    jid: str,
    operation: str,
    *,
    meta: Optional[dict] = None,
    args: Optional[dict] = None,
    save: bool = True,
) -> dict:
    with _lock:
        if jid in _active:
            raise BridgeError("這趟旅程正在製作中，請稍候再試。")
        _active.add(jid)
    job = uuid.uuid4().hex
    submitted = False
    terminal = False
    try:
        status = health()
        if operation in ("compose", "regenerate") and not status.get("lm_studio", {}).get("ok"):
            raise BridgeError(status.get("lm_studio", {}).get("error") or OFFLINE)
        if operation == "finalize" and not status.get("acestep", {}).get("ok"):
            raise BridgeError(status.get("acestep", {}).get("error") or OFFLINE)

        initial = copy.deepcopy(meta if meta is not None else store.load_meta(jid))
        root = store.ensure_layout(jid)
        from app.content.loader import load_destination

        destination = load_destination(initial.get("destination") or "suao")
        sent = copy.deepcopy(initial)
        sent.pop("account_id", None)
        with tempfile.TemporaryDirectory(prefix="automusic-bridge-") as tmp:
            tmpdir = Path(tmp)
            # Send a consistent snapshot.
            snapshot = tmpdir / "input"
            snapshot.mkdir()
            for name, p in journey_files(root).items():
                if operation in ("compose", "regenerate", "analyze") and name.startswith("output/"):
                    continue
                if operation == "regenerate":
                    continue
                if operation == "analyze" and name != f"sounds/{(args or {}).get('entry', {}).get('filename')}":
                    continue
                target = snapshot / name
                target.parent.mkdir(parents=True, exist_ok=True)
                import shutil

                shutil.copy2(p, target)
            body, input_files = pack(
                snapshot,
                {
                    "operation": operation,
                    "meta": sent,
                    "args": args or {},
                    "destination": destination,
                    "valid_caches": valid_caches(initial),
                },
            )
            submitted = True
            try:
                r = request(
                    "PUT",
                    f"/bridge/jobs/{job}",
                    data=body,
                    headers={"Content-Type": "application/zip"},
                    timeout=(5, 120),
                )
            except requests.RequestException:
                # The worker may have accepted the job. Poll the same identifier;
                # never create a second generation automatically.
                r = None
            if r is not None and r.status_code not in (200, 202):
                terminal = True
                raise BridgeError(_detail(r))

            started = time.monotonic()
            last_ok = time.monotonic()
            while True:
                if time.monotonic() - started > TOTAL_SEC:
                    raise BridgeError("本機音樂製作等候時間過長，請稍後再試。")
                try:
                    r = request("GET", f"/bridge/jobs/{job}", timeout=(4, 15))
                    if r.status_code == 404:
                        raise requests.ConnectionError("job not found")
                    if r.status_code in (401, 403):
                        raise BridgeError(_detail(r))
                    if r.status_code != 200:
                        raise requests.ConnectionError(f"HTTP {r.status_code}")
                    state = r.json()
                    last_ok = time.monotonic()
                except (requests.RequestException, ValueError) as e:
                    if time.monotonic() - last_ok > GRACE_SEC:
                        raise BridgeError(OFFLINE) from e
                    time.sleep(POLL_SEC)
                    continue
                if state.get("state") == "failed":
                    terminal = True
                    raise BridgeError(state.get("error") or "本機音樂製作失敗，請稍後再試。")
                if state.get("state") == "done":
                    break
                _progress(jid, operation, state.get("progress") or {})
                time.sleep(POLL_SEC)

            while True:
                try:
                    r = request("GET", f"/bridge/jobs/{job}/result", timeout=(5, 120))
                    if r.status_code != 200:
                        raise requests.ConnectionError(f"HTTP {r.status_code}")
                    break
                except requests.RequestException as e:
                    if time.monotonic() - last_ok > GRACE_SEC:
                        raise BridgeError(OFFLINE) from e
                    time.sleep(POLL_SEC)

            out = tmpdir / "output"
            out.mkdir()
            result_manifest = unpack(r.content, out, existing=snapshot)
            terminal = True
            result = result_manifest["meta"]
            if result.get("id") != jid:
                raise BridgeError("本機傳回的作品與旅程不符，請通知工作人員。")

            current = store.load_meta(jid)
            if operation == "analyze":
                return result_manifest["analysis"]

            # Preserve recordings that the visitor changed while generation ran.
            changed_sounds = (
                current.get("sounds") != initial.get("sounds")
                or current.get("layers_version") != initial.get("layers_version")
                or current.get("layer_mix") != initial.get("layer_mix")
            )
            returned = journey_files(out)
            for name, p in returned.items():
                digest = result_manifest["files"][name]["sha256"]
                before = input_files.get(name)
                if before and before["sha256"] == digest:
                    continue
                if changed_sounds and name.startswith("sounds/"):
                    continue
                atomic_copy(p, root / name)

            merged = _merge(initial, current, result) if save else copy.deepcopy(result)
            restore_caches(merged, result_manifest.get("valid_caches") or [])

        if save:
            store.save_meta(jid, merged)

        if changed_sounds and save and operation in ("finalize", "finalize_voice", "remake_preview", "pick_final"):
            with _lock:
                _active.discard(jid)
            return execute(jid, "remix", meta=store.load_meta(jid), save=True)
        return merged
    finally:
        if submitted and terminal:
            try:
                request("DELETE", f"/bridge/jobs/{job}", timeout=(3, 5))
            except Exception:
                pass
        with _lock:
            _active.discard(jid)
