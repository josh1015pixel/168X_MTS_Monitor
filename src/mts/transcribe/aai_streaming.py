"""AssemblyAI Universal Streaming v3 WebSocket client."""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional
from urllib.parse import urlencode

import structlog
import websockets
from websockets.exceptions import ConnectionClosed

from mts.common.config import Settings
from mts.store.db import Database, Utterance

log = structlog.get_logger(__name__)


@dataclass
class TurnEvent:
    text: str
    confidence: Optional[float]
    start_ms: int
    end_ms: int
    is_formatted: bool
    end_of_turn: bool


OnTurn = Callable[["TurnEvent", int, int], Awaitable[None]]


class AAIStreaming:
    """Single-session client; call run() which reconnects on drop."""

    def __init__(
        self,
        settings: Settings,
        pcm_queue: asyncio.Queue[bytes],
        db: Database,
        on_turn: OnTurn,
    ) -> None:
        self.s = settings
        self.pcm_queue = pcm_queue
        self.db = db
        self.on_turn = on_turn
        self._stopping = False
        self._stream_id: Optional[int] = None
        self._stream_started_wall = 0.0
        self._backoff = 2.0

    async def run(self) -> None:
        while not self._stopping:
            try:
                await self._connect_and_stream()
                self._backoff = 2.0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("aai_session_crashed", error=str(e))
                self._backoff = min(60.0, self._backoff * 2)
            finally:
                if self._stream_id is not None:
                    try:
                        await self.db.end_stream(self._stream_id)
                    except Exception:
                        pass
                    self._stream_id = None
            if self._stopping:
                break
            await asyncio.sleep(self._backoff)

    async def stop(self) -> None:
        self._stopping = True

    async def _connect_and_stream(self) -> None:
        params = urlencode(
            {
                "sample_rate": self.s.aai_sample_rate,
                "encoding": "pcm_s16le",
                "speech_model": self.s.aai_speech_model,
                "end_of_turn_confidence_threshold": str(
                    self.s.aai_end_of_turn_confidence
                ),
            }
        )
        url = f"{self.s.aai_endpoint}?{params}"
        headers = {"Authorization": self.s.aai_api_key}

        log.info("aai_connecting", endpoint=self.s.aai_endpoint)
        async with websockets.connect(
            url,
            additional_headers=headers,
            max_size=None,
            ping_interval=20,
            ping_timeout=20,
        ) as ws:
            await self._send_optional_config(ws)
            self._stream_id = await self.db.start_stream(
                broadcast_id=None,
                source_url=self.s.mts_broadcast_url,
            )
            self._stream_started_wall = time.time()

            send_task = asyncio.create_task(self._sender(ws), name="aai_sender")
            recv_task = asyncio.create_task(self._receiver(ws), name="aai_receiver")
            try:
                done, pending = await asyncio.wait(
                    [send_task, recv_task],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()
                for t in done:
                    exc = t.exception()
                    if exc:
                        raise exc
            finally:
                for t in (send_task, recv_task):
                    if not t.done():
                        t.cancel()
                        try:
                            await t
                        except (asyncio.CancelledError, Exception):
                            pass

    async def _send_optional_config(self, ws: websockets.WebSocketClientProtocol) -> None:
        if not self.s.aai_word_boost:
            return
        payload = {
            "type": "UpdateConfiguration",
            "word_boost": self.s.aai_word_boost,
        }
        try:
            await ws.send(json.dumps(payload))
        except Exception as e:
            log.debug("aai_config_send_failed", error=str(e))

    async def _sender(self, ws: websockets.WebSocketClientProtocol) -> None:
        while not self._stopping:
            chunk = await self.pcm_queue.get()
            if not chunk:
                continue
            await ws.send(chunk)

    async def _receiver(self, ws: websockets.WebSocketClientProtocol) -> None:
        try:
            async for raw in ws:
                if isinstance(raw, (bytes, bytearray)):
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    log.debug("aai_non_json", raw=str(raw)[:120])
                    continue
                await self._handle_message(msg)
        except ConnectionClosed as e:
            log.info(
                "aai_closed",
                code=getattr(e, "code", None),
                reason=str(getattr(e, "reason", "")),
            )

    async def _handle_message(self, msg: dict) -> None:
        typ = msg.get("type") or msg.get("message_type") or ""

        if typ in ("Begin", "SessionBegins"):
            log.info(
                "aai_session_begins",
                session_id=msg.get("session_id") or msg.get("id"),
            )
            return
        if typ in ("Termination", "SessionTerminated"):
            log.info("aai_session_terminated", payload=msg)
            return
        if typ in ("Error", "ErrorMessage"):
            log.error("aai_error", payload=msg)
            return

        if typ not in ("Turn", "FinalTranscript"):
            return

        text = (msg.get("transcript") or msg.get("text") or "").strip()
        if not text:
            return
        is_formatted = bool(msg.get("turn_is_formatted", True))
        end_of_turn = bool(msg.get("end_of_turn", True))
        if not (is_formatted and end_of_turn):
            return

        confidence = msg.get("confidence")
        if isinstance(confidence, (int, float)) and confidence < self.s.min_confidence:
            return

        start_ms, end_ms = self._extract_timestamps(msg)

        if self._stream_id is None:
            return

        utt = Utterance(
            stream_id=self._stream_id,
            ts_start_ms=start_ms,
            ts_end_ms=end_ms,
            text=text,
            confidence=float(confidence) if isinstance(confidence, (int, float)) else None,
        )
        utt_id = await self.db.insert_utterance(utt)

        await self.on_turn(
            TurnEvent(
                text=text,
                confidence=utt.confidence,
                start_ms=start_ms,
                end_ms=end_ms,
                is_formatted=is_formatted,
                end_of_turn=end_of_turn,
            ),
            utt_id,
            self._stream_id,
        )

    def _extract_timestamps(self, msg: dict) -> tuple[int, int]:
        words = msg.get("words") or []
        if words and isinstance(words, list):
            start = int(words[0].get("start", 0))
            end = int(words[-1].get("end", start))
            if end >= start:
                return start, end

        start = msg.get("audio_start") or msg.get("start")
        end = msg.get("audio_end") or msg.get("end")
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
            return int(start), int(end)

        elapsed = int((time.time() - self._stream_started_wall) * 1000)
        return elapsed, elapsed
