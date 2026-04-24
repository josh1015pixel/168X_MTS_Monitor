"""Keyword matching + rate limiting for moment detection."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

import structlog

from mts.common.config import Settings
from mts.store.db import Database
from mts.transcribe.aai_streaming import TurnEvent

log = structlog.get_logger(__name__)


@dataclass
class MomentContext:
    utterance_id: int
    stream_id: int
    text: str
    matched: list[str]
    prev_text: Optional[str]
    confidence: Optional[float]
    ts_start_ms: int


OnMoment = Callable[[MomentContext], Awaitable[None]]


def _compile_patterns(keywords: list[str]) -> list[re.Pattern[str]]:
    pats = []
    for kw in keywords:
        escaped = re.escape(kw.strip())
        if not escaped:
            continue
        if re.search(r"\s", kw):
            pats.append(re.compile(escaped, re.IGNORECASE))
        else:
            pats.append(re.compile(rf"\b{escaped}\b", re.IGNORECASE))
    return pats


class KeywordGate:
    """Filter turns by keywords, apply rate limits, invoke on_moment on hits."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        on_moment: OnMoment,
    ) -> None:
        self.s = settings
        self.db = db
        self.on_moment = on_moment
        self._last_push_ts = 0.0
        self._paused = False
        self._lock = asyncio.Lock()
        self._keywords: list[str] = list(settings.keywords)
        self._patterns: list[re.Pattern[str]] = _compile_patterns(self._keywords)

    def set_keywords(self, keywords: list[str]) -> None:
        self._keywords = [k for k in (kw.strip() for kw in keywords) if k]
        self._patterns = _compile_patterns(self._keywords)

    def add_keyword(self, kw: str) -> bool:
        kw = kw.strip()
        if not kw or kw in self._keywords:
            return False
        self._keywords.append(kw)
        self._patterns = _compile_patterns(self._keywords)
        return True

    def remove_keyword(self, kw: str) -> bool:
        if kw in self._keywords:
            self._keywords.remove(kw)
            self._patterns = _compile_patterns(self._keywords)
            return True
        return False

    def list_keywords(self) -> list[str]:
        return list(self._keywords)

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def is_paused(self) -> bool:
        return self._paused

    async def on_turn(
        self, event: TurnEvent, utterance_id: int, stream_id: int
    ) -> None:
        if self._paused:
            return

        keywords = self._keywords
        patterns = self._patterns
        matched = [
            kw for kw, pat in zip(keywords, patterns) if pat.search(event.text)
        ]
        if not matched:
            return

        async with self._lock:
            now = time.time()
            elapsed = now - self._last_push_ts
            if elapsed < self.s.window_seconds:
                log.info(
                    "rate_limited_window",
                    elapsed=round(elapsed, 1),
                    window=self.s.window_seconds,
                    text_preview=event.text[:80],
                )
                return
            pushes_today = await self.db.count_pushes_today_utc()
            if pushes_today >= self.s.daily_push_cap:
                log.warning(
                    "daily_cap_reached",
                    cap=self.s.daily_push_cap,
                    text_preview=event.text[:80],
                )
                return
            self._last_push_ts = now

        prev_rows, _ = await self.db.get_utterance_context(
            stream_id=stream_id,
            ts_start_ms=event.start_ms,
            before=1,
            after=0,
        )
        prev_text = prev_rows[0]["text"] if prev_rows else None

        moment = MomentContext(
            utterance_id=utterance_id,
            stream_id=stream_id,
            text=event.text,
            matched=matched,
            prev_text=prev_text,
            confidence=event.confidence,
            ts_start_ms=event.start_ms,
        )
        try:
            await self.on_moment(moment)
        except Exception as e:
            log.exception("on_moment_failed", error=str(e))
