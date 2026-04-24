"""Live audio capture from X Live Video via yt-dlp + ffmpeg shell pipeline."""
from __future__ import annotations

import asyncio
import os
import shlex
import signal
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Optional

import structlog

from mts.common.config import Settings


@dataclass
class BroadcastSession:
    url: str
    started_at: str  # ISO8601 UTC
    ended_at: str    # ISO8601 UTC


OnBroadcastEnded = Callable[[BroadcastSession], Awaitable[None]]
OnAutoResolved = Callable[[str, str], Awaitable[None]]  # (old_url, new_url)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

log = structlog.get_logger(__name__)


class IngestPipeline:
    """Streams PCM chunks from MTS broadcast URL into a queue.

    Output: 16kHz mono s16le PCM, pushed to `pcm_queue` in 50ms chunks (1600 bytes).
    Uses a shell pipeline `yt-dlp | ffmpeg` so one process group handles both.
    """

    CHUNK_BYTES = 1600
    STDERR_DIR = Path("/tmp")

    def __init__(
        self,
        settings: Settings,
        pcm_queue: asyncio.Queue[bytes],
        on_broadcast_ended: Optional[OnBroadcastEnded] = None,
        on_auto_resolved: Optional[OnAutoResolved] = None,
        resolver: Optional["object"] = None,
    ) -> None:
        self.s = settings
        self.pcm_queue = pcm_queue
        self.on_broadcast_ended = on_broadcast_ended
        self.on_auto_resolved = on_auto_resolved
        self._resolver = resolver
        self._current_url = settings.mts_broadcast_url
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._pgid: Optional[int] = None
        self._stopping = False
        self._failure_streak = 0
        self._was_in_live_session = False
        self._session_started_iso: Optional[str] = None

    def get_url(self) -> str:
        return self._current_url

    async def set_url(self, url: str) -> None:
        """Swap broadcast URL at runtime. Current pipeline is terminated.

        If there was an ongoing live session, flush it first so a transcript
        report gets generated before we switch.
        """
        old = self._current_url
        if self._was_in_live_session and self._session_started_iso and self.on_broadcast_ended:
            session = BroadcastSession(
                url=old,
                started_at=self._session_started_iso,
                ended_at=_utc_now_iso(),
            )
            try:
                await self.on_broadcast_ended(session)
            except Exception as e:
                log.exception("on_broadcast_ended_failed", error=str(e))
        self._current_url = url
        self._failure_streak = 0
        self._was_in_live_session = False
        self._session_started_iso = None
        log.info("broadcast_url_changed", old=old, new=url)
        await self._terminate_proc()

    async def run(self) -> None:
        while not self._stopping:
            got_data = False
            try:
                got_data = await self._pipe_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("pipeline_crashed", error=str(e))

            if got_data:
                if not self._was_in_live_session:
                    self._session_started_iso = _utc_now_iso()
                self._was_in_live_session = True
                self._failure_streak = 0
                backoff = 3.0  # short pause between sessions
            else:
                self._failure_streak += 1
                if self._was_in_live_session:
                    ended_url = self._current_url
                    started_iso = self._session_started_iso or _utc_now_iso()
                    ended_iso = _utc_now_iso()
                    log.info(
                        "broadcast_ended_detected",
                        url=ended_url,
                        started_at=started_iso,
                        ended_at=ended_iso,
                    )
                    self._was_in_live_session = False
                    self._session_started_iso = None
                    if self.on_broadcast_ended is not None:
                        session = BroadcastSession(
                            url=ended_url,
                            started_at=started_iso,
                            ended_at=ended_iso,
                        )
                        try:
                            await self.on_broadcast_ended(session)
                        except Exception as e:
                            log.exception(
                                "on_broadcast_ended_failed", error=str(e)
                            )

                if await self._maybe_auto_resolve():
                    # Pipeline will restart with new URL on next iteration.
                    backoff = 2.0
                    if self._stopping:
                        break
                    try:
                        await asyncio.sleep(backoff)
                    except asyncio.CancelledError:
                        raise
                    continue

                if self._failure_streak >= self.s.ingest_failure_threshold:
                    backoff = float(self.s.dormant_poll_seconds)
                    log.info(
                        "entering_dormant_poll",
                        streak=self._failure_streak,
                        sleep_for=backoff,
                    )
                else:
                    backoff = min(60.0, 2.0 * (1 + self._failure_streak))
                    log.info(
                        "retry_after_failure",
                        streak=self._failure_streak,
                        sleep_for=backoff,
                    )

            if self._stopping:
                break
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                raise

    async def stop(self) -> None:
        self._stopping = True
        await self._terminate_proc()

    async def _maybe_auto_resolve(self) -> bool:
        """If enabled and not on cooldown, try to discover a new URL.

        Returns True if a new URL was found and set (caller should skip backoff).
        """
        if self._resolver is None or not self.s.url_resolver_enabled:
            return False
        if self._failure_streak < self.s.url_resolver_trigger_after_failures:
            return False
        if self._resolver.on_cooldown():
            return False

        try:
            new_url = await self._resolver.find_live_url()
        except Exception as e:
            log.exception("auto_resolve_failed", error=str(e))
            return False
        if not new_url or new_url == self._current_url:
            return False

        old_url = self._current_url
        log.info("auto_resolved_new_url", old=old_url, new=new_url)
        if self.on_auto_resolved is not None:
            try:
                await self.on_auto_resolved(old_url, new_url)
            except Exception as e:
                log.exception("on_auto_resolved_failed", error=str(e))
        await self.set_url(new_url)
        return True

    async def _pipe_once(self) -> bool:
        """Start yt-dlp | ffmpeg shell pipeline; stream PCM until it ends.

        Returns True if any PCM data was captured (broadcast was live).
        """
        if not self.s.cookies_path.exists():
            log.error("cookies_missing", path=str(self.s.cookies_path))
            return False

        yt_cmd = [
            self.s.ytdlp_path,
            "--cookies", str(self.s.cookies_path),
            "--ffmpeg-location", self.s.ffmpeg_path,
            "--no-live-from-start",
            "-f", "bv*+ba/b",
            "--hls-use-mpegts",
            "--no-part",
            "-o", "-",
            self._current_url,
        ]
        ff_cmd = [
            self.s.ffmpeg_path,
            "-loglevel", "error",
            "-i", "pipe:0",
            "-vn",
            "-ac", "1",
            "-ar", str(self.s.aai_sample_rate),
            "-af", "highpass=f=80,lowpass=f=8000",
            "-f", "s16le",
            "pipe:1",
        ]
        yt_err = self.STDERR_DIR / "mts_ingest_ytdlp.err"
        ff_err = self.STDERR_DIR / "mts_ingest_ffmpeg.err"
        shell_cmd = (
            " ".join(shlex.quote(a) for a in yt_cmd)
            + f" 2>{shlex.quote(str(yt_err))} | "
            + " ".join(shlex.quote(a) for a in ff_cmd)
            + f" 2>{shlex.quote(str(ff_err))}"
        )

        log.info("pipeline_starting", url=self._current_url)
        self._proc = await asyncio.create_subprocess_shell(
            shell_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            self._pgid = os.getpgid(self._proc.pid)
        except ProcessLookupError:
            self._pgid = None

        if self._proc.stdout is None:
            raise RuntimeError("ffmpeg stdout not attached")

        bytes_seen = 0
        try:
            while not self._stopping:
                chunk = await self._proc.stdout.readexactly(self.CHUNK_BYTES)
                bytes_seen += len(chunk)
                await self.pcm_queue.put(chunk)
        except asyncio.IncompleteReadError as e:
            if e.partial:
                bytes_seen += len(e.partial)
                await self.pcm_queue.put(bytes(e.partial))
            log.info("pipeline_ended", bytes_captured=bytes_seen)
        finally:
            await self._terminate_proc()

        if bytes_seen == 0:
            self._log_stderr_tail(yt_err, ff_err)

        return bytes_seen > 0

    def _log_stderr_tail(self, yt_err: Path, ff_err: Path) -> None:
        for label, path in (("yt-dlp", yt_err), ("ffmpeg", ff_err)):
            try:
                data = path.read_bytes()[-800:]
            except FileNotFoundError:
                continue
            if data:
                log.warning(
                    "subprocess_stderr",
                    tool=label,
                    output=data.decode(errors="replace").strip(),
                )

    async def _terminate_proc(self) -> None:
        proc = self._proc
        pgid = self._pgid
        if proc is None:
            return
        if proc.returncode is None:
            if pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                if pgid is not None:
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3)
                except asyncio.TimeoutError:
                    pass
        self._proc = None
        self._pgid = None
