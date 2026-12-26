"""Restore the initial Railway data before starting the public website."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from app.bridge.common import BridgeError, client_enabled, connection, safe_relative

MAPPING = {
    "journeys": "journeys",
    "accounts": "accounts",
    "ops_data": "ops",
    "content": "content",
    "recordings": "recordings",
    "voiceprint": "voiceprint",
}


def restore(data: bytes, root: Path) -> int:
    restored = 0
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=root) as tmp:
        stage = Path(tmp)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            total = 0
            for member in archive.getmembers():
                if member.isdir():
                    continue
                if not member.isfile():
                    raise RuntimeError("unsupported migration archive entry")
                rel = safe_relative(member.name)
                if len(rel.parts) < 2 or rel.parts[0] not in MAPPING:
                    raise RuntimeError("unexpected migration archive path")
                total += member.size
                if total > 1024 * 1024 * 1024:
                    raise RuntimeError("migration archive too large")
                target = stage / MAPPING[rel.parts[0]] / Path(*rel.parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise RuntimeError("missing migration file")
                with source, target.open("wb") as out:
                    shutil.copyfileobj(source, out)

        for source in sorted(stage.rglob("*")):
            if not source.is_file():
                continue
            target = root / source.relative_to(stage)
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                shutil.copy2(source, target)
                restored += 1
            elif target.relative_to(root).as_posix() == "accounts/index.json":
                old = json.loads(source.read_text(encoding="utf-8"))
                current = json.loads(target.read_text(encoding="utf-8"))
                merged = {**old, **current}
                target.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
            elif target.relative_to(root).parts[0] == "content":
                # Preserve the original Railway content over defaults seeded by
                # an empty deployment, keeping a copy of the seeded file.
                backup = root / ".migration-conflicts" / target.relative_to(root)
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
                shutil.copy2(source, target)
            elif target.relative_to(root).parts[0] == "ops" and target.suffix == ".jsonl":
                old_lines = source.read_text(encoding="utf-8").splitlines()
                current_lines = target.read_text(encoding="utf-8").splitlines()
                existing = set(current_lines)
                missing = [line for line in old_lines if line not in existing]
                if missing:
                    target.write_text("\n".join(missing + current_lines) + "\n", encoding="utf-8")
    return restored


def prepare() -> None:
    if not client_enabled():
        return
    root = Path(os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "/voice"))
    if os.getenv("RAILWAY_ENVIRONMENT") and not root.is_mount():
        raise RuntimeError("Railway persistent volume is not mounted")
    connection()  # Refuse to serve without authenticated bridge configuration.
    marker = root / ".automusic-migration-complete"
    if os.getenv("AUTOMUSIC_RESTORE_INITIAL_DATA") != "1" or marker.exists():
        return

    import requests

    url, headers = connection()
    expected = os.getenv("AUTOMUSIC_MIGRATION_SHA256", "").strip()
    if not expected:
        raise RuntimeError("AUTOMUSIC_MIGRATION_SHA256 is required")
    last = None
    for attempt in range(12):
        try:
            r = requests.get(url + "/bridge/migration", headers=headers, timeout=(5, 120), allow_redirects=False)
            if r.status_code != 200:
                raise BridgeError(f"migration HTTP {r.status_code}")
            if hashlib.sha256(r.content).hexdigest() != expected:
                raise BridgeError("migration checksum mismatch")
            count = restore(r.content, root)
            marker.write_text(json.dumps({"sha256": expected, "restored": count, "at": time.time()}))
            print(f"[startup] restored {count} existing Railway files", flush=True)
            return
        except Exception as e:
            last = e
            print(f"[startup] waiting for migration data ({attempt + 1}/12): {type(e).__name__}", flush=True)
            time.sleep(5)
    raise RuntimeError("Unable to restore existing Railway data; website was not started") from last


def main() -> None:
    prepare()
    os.execvp(sys.executable, [
        sys.executable, "-m", "uvicorn", "app.main:app",
        "--host", "0.0.0.0", "--port", "8080",
    ])


if __name__ == "__main__":
    main()
