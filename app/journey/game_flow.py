"""Visitor game flow and immutable confirmation of displayed lyrics."""
from __future__ import annotations

import copy
import threading
import time

from fastapi import HTTPException

from app.journey import store

SECTIONS = ("verse", "prechorus", "chorus", "verse2", "bridge")
_lock = threading.Lock()
_busy: set[str] = set()


def complete(lyrics: dict | None) -> bool:
    if not isinstance(lyrics, dict):
        return False
    return all(
        isinstance(lyrics.get(k), str) and bool(lyrics[k].strip())
        for k in ("title", "verse", "chorus", "verse2", "bridge")
    )


def confirmed(meta: dict) -> bool:
    saved = meta.get("confirmed_lyrics")
    return bool(
        complete(saved)
        and not meta.get("lyrics_stale")
        and saved == meta.get("lyrics")
    )


def require_confirmed(meta: dict) -> None:
    if meta.get("game_flow") or meta.get("confirmed_lyrics"):
        if not confirmed(meta):
            raise RuntimeError("請先閱讀並確認歌詞，再選擇歌手。")


def display_lyrics(meta: dict) -> dict:
    if meta.get("final_file") and isinstance(meta.get("confirmed_lyrics"), dict):
        return meta["confirmed_lyrics"]
    ly = meta.get("lyrics")
    return ly if isinstance(ly, dict) else {}


def confirm(meta: dict, displayed: dict) -> dict:
    ly = meta.get("lyrics")
    if meta.get("lyrics_stale"):
        raise HTTPException(409, "你修改了故事或音樂風格，請重新創作歌詞。")
    if not complete(ly):
        raise HTTPException(409, "完整歌詞尚未完成，請重新創作歌詞。")
    if ly.get("source") != "lm_studio":
        raise HTTPException(409, "歌詞尚未由本機 AI 完成，請重新創作歌詞。")
    if displayed != ly:
        raise HTTPException(409, "歌詞已更新，請重新閱讀後再確認。")
    meta["game_flow"] = True
    meta["confirmed_lyrics"] = copy.deepcopy(ly)
    meta["lyrics_confirmed_at"] = time.time()
    meta["status"] = "preview"
    meta["error"] = None
    return meta


def invalidate(meta: dict, stale: bool = False) -> None:
    meta["confirmed_lyrics"] = None
    meta["lyrics_confirmed_at"] = None
    if stale and meta.get("lyrics"):
        meta["lyrics_stale"] = True


def has_usable_sound(meta: dict) -> bool:
    for sound in meta.get("sounds") or []:
        if not isinstance(sound, dict) or sound.get("usable") is False or sound.get("user_excluded"):
            continue
        filename = sound.get("filename")
        if filename and (store.sounds_dir(meta["id"]) / filename).is_file():
            return True
    return False


def lyric_keywords(meta: dict, story: dict, dest: dict) -> list:
    from app.content.loader import auto_keywords, story_to_keywords

    if meta.get("simple_flow"):
        keys = story_to_keywords({"keywords": meta.get("keywords") or []}, dest)
        if keys:
            return keys
        return list(meta.get("feelings") or []) or [meta.get("recipient") or "今天的回憶"]
    return story_to_keywords(story, dest) or auto_keywords(meta, dest)


def lyrics_for_journey(meta: dict, keywords: list, style: str) -> dict:
    from app.journey import service

    if meta.get("simple_flow"):
        return service._generate_lyrics(
            keywords,
            style,
            recipient=meta.get("recipient") or "",
            memory=meta.get("memory") or "",
            strict=True,
            personal={
                "nickname": meta.get("nickname") or "",
                "feelings": meta.get("feelings") or [],
            },
        )
    if meta.get("game_flow"):
        return service._generate_lyrics(
            keywords,
            style,
            recipient=meta.get("recipient") or "",
            memory=meta.get("memory") or "",
            strict=True,
        )
    return service._generate_lyrics(keywords, style)


def is_busy(jid: str) -> bool:
    from app.bridge import client

    with _lock:
        if jid in _busy:
            return True
    return jid in client._active


def editable(meta: dict) -> None:
    from app.journey import music_queue

    if meta.get("final_file") or meta.get("status") in ("done", "finalizing", "choosing") or music_queue.contains(meta["id"]):
        raise HTTPException(409, "歌曲已開始製作或已完成，無法再變更這首歌的內容。")


class GameFlowMiddleware:
    """Serialize visitor edits and lock content once song generation starts."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        import re
        from fastapi.responses import JSONResponse

        if scope["type"] != "http" or scope["method"] not in ("POST", "DELETE"):
            return await self.app(scope, receive, send)
        match = re.fullmatch(
            r"/api/journey/([^/]+)/(nickname|route|sounds(?:/.*)?|story|mood|compose|preview/remake|lyrics/(?:regenerate|confirm)|singer|finalize)",
            scope["path"],
        )
        if not match:
            return await self.app(scope, receive, send)
        jid, action = match.groups()
        try:
            meta = store.load_meta(jid)
        except (FileNotFoundError, ValueError):
            return await self.app(scope, receive, send)
        if not meta.get("game_flow") and action != "lyrics/confirm":
            return await self.app(scope, receive, send)

        async def reject(status, detail):
            await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)

        if action == "finalize" and (
            (meta.get("status") == "done" and meta.get("final_file"))
            or meta.get("status") in ("finalizing", "choosing")
        ):
            return await self.app(scope, receive, send)

        with _lock:
            busy = jid in _busy
            if not busy:
                _busy.add(jid)
        if busy:
            return await reject(409, "這趟旅程正在處理中，請稍候再試。")
        try:
            try:
                meta = store.load_meta(jid)
                editable(meta)
                from app.bridge import client

                if jid in client._active:
                    raise HTTPException(409, "這趟旅程正在製作中，請稍候再試。")
            except HTTPException as e:
                return await reject(e.status_code, e.detail)
            return await self.app(scope, receive, send)
        finally:
            with _lock:
                _busy.discard(jid)
