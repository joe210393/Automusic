from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Optional
from urllib.parse import urlparse

OFFLINE = "本機音樂製作服務目前離線，請稍後再試。你的旅程與錄音仍保留。"
MAX_BYTES = 250 * 1024 * 1024
JOB_ID = re.compile(r"^[a-f0-9]{32}$")
SUBDIRS = {"sounds", "voiceprint", "output"}


class BridgeError(RuntimeError):
    pass


def client_enabled() -> bool:
    return os.getenv("AUTOMUSIC_BRIDGE_MODE", "").strip().lower() == "client"


def worker_enabled() -> bool:
    return os.getenv("AUTOMUSIC_BRIDGE_MODE", "").strip().lower() == "worker"


def valid_token(token: str) -> bool:
    return len(token) >= 32 and token not in {"automusic-lm-proxy", "automusic-dev-admin"}


def configured_token() -> str:
    token = os.getenv("AUTOMUSIC_BRIDGE_TOKEN", "").strip()
    if not token and worker_enabled():
        path = os.getenv("AUTOMUSIC_BRIDGE_TOKEN_FILE", "")
        if path:
            try:
                token = Path(path).read_text(encoding="utf-8").strip()
            except OSError:
                token = ""
    return token if valid_token(token) else ""


def authorized(header: str) -> bool:
    expected = configured_token()
    if not expected or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header[7:].encode("utf-8"), expected.encode("utf-8"))


def connection() -> tuple[str, dict]:
    url = os.getenv("AUTOMUSIC_BRIDGE_URL", "").strip().rstrip("/")
    token = configured_token()
    parsed = urlparse(url)
    local_test = parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")
    if not token or not parsed.hostname or not (parsed.scheme == "https" or local_test):
        raise BridgeError("本機音樂製作服務的安全連線尚未設定，請通知工作人員。")
    return url, {
        "Authorization": f"Bearer {token}",
        "ngrok-skip-browser-warning": "1",
    }


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_relative(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    if (
        not name
        or "\\" in name
        or "\x00" in name
        or p.is_absolute()
        or any(part in ("", ".", "..") for part in name.split("/"))
    ):
        raise ValueError("invalid archive path")
    return p


def journey_files(root: Path) -> dict[str, Path]:
    out = {}
    for sub in sorted(SUBDIRS):
        d = root / sub
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if p.is_symlink():
                raise ValueError("symbolic links are not transferable")
            if p.is_file():
                out[p.relative_to(root).as_posix()] = p
    return out


def pack(root: Path, manifest: dict, *, skip: Optional[dict] = None) -> tuple[bytes, dict]:
    buf = io.BytesIO()
    files = {}
    seen = set()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as z:
        for name, p in journey_files(root).items():
            st = p.stat()
            data = p.read_bytes()
            digest = sha256(data)
            files[name] = {"sha256": digest, "mtime_ns": st.st_mtime_ns}
            if skip and skip.get(name, {}).get("sha256") == digest:
                continue
            if digest not in seen:
                z.writestr(f"blobs/{digest}", data)
                seen.add(digest)
        z.writestr("manifest.json", json.dumps({**manifest, "files": files}, ensure_ascii=False))
    return buf.getvalue(), files


def unpack(data: bytes, dest: Path, *, existing: Optional[Path] = None) -> dict:
    if len(data) > MAX_BYTES:
        raise ValueError("archive too large")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        infos = z.infolist()
        if len(infos) > 1000 or sum(i.file_size for i in infos) > MAX_BYTES:
            raise ValueError("archive too large")
        if len({i.filename for i in infos}) != len(infos):
            raise ValueError("duplicate archive entries")
        manifest = json.loads(z.read("manifest.json"))
        if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
            raise ValueError("invalid manifest")
        for name, info in manifest["files"].items():
            rel = safe_relative(name)
            if len(rel.parts) < 2 or rel.parts[0] not in SUBDIRS:
                raise ValueError("invalid journey file")
            digest = str(info["sha256"])
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("invalid digest")
            blob = f"blobs/{digest}"
            if blob in z.namelist():
                content = z.read(blob)
            elif existing is not None:
                old = existing / Path(*rel.parts)
                if old.is_symlink() or not old.is_file():
                    raise ValueError("missing archive file")
                content = old.read_bytes()
            else:
                raise ValueError("missing archive file")
            if sha256(content) != digest:
                raise ValueError("archive checksum mismatch")
            target = dest / Path(*rel.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            mt = int(info["mtime_ns"])
            os.utime(target, ns=(mt, mt))
    return manifest


def atomic_copy(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".transfer-", dir=dest.parent)
    os.close(fd)
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    finally:
        Path(tmp).unlink(missing_ok=True)


def cache_targets(meta: dict) -> dict[str, str]:
    targets = {}
    if meta.get("preview_file"):
        targets["preview"] = meta["preview_file"]
    for c in meta.get("final_candidates") or []:
        if c.get("file"):
            targets[f"candidate-{c.get('id')}"] = c["file"]
    if meta.get("final_file"):
        targets["final"] = meta["final_file"]
    if meta.get("final_voice_file"):
        targets["final-voice"] = meta["final_voice_file"]
    return targets


def current_cache(meta: dict, kind: str, name: str) -> Optional[str]:
    from app.journey import layers, store

    p = Path(name)
    base = store.output_dir(meta["id"]) / f"{p.stem}.base{p.suffix}"
    key = layers._current_mix_key(meta, base)
    return f"{kind}:{key}" if key else None


def valid_caches(meta: dict) -> list[str]:
    cache = meta.get("layer_mix_cache")
    if not isinstance(cache, dict):
        return []
    return [
        kind
        for kind, name in cache_targets(meta).items()
        if cache.get(kind) and cache.get(kind) == current_cache(meta, kind, name)
    ]


def restore_caches(meta: dict, kinds: list[str]) -> None:
    cache = meta.get("layer_mix_cache")
    if not isinstance(cache, dict):
        return
    targets = cache_targets(meta)
    for kind in kinds:
        if kind in targets:
            value = current_cache(meta, kind, targets[kind])
            if value:
                cache[kind] = value
