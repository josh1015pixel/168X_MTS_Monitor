"""Entry point: orchestrates all MTS Monitor components."""
from __future__ import annotations

import asyncio
import html
import logging
import re
import signal
import sys
from pathlib import Path
from typing import Optional

import structlog

from mts.common.config import Settings, load_settings
from mts.common.utils import broadcast_id_from_url, update_env_var
from mts.detect.keyword_gate import KeywordGate, MomentContext
from mts.ingest.browser_resolver import BrowserResolver
from mts.ingest.stream_ingestor import BroadcastSession, IngestPipeline
from mts.notify.telegram_bot import TelegramNotifier
from mts.report import render_markdown
from mts.store.db import Database
from mts.transcribe.aai_streaming import AAIStreaming, TurnEvent

log = structlog.get_logger(__name__)


def _configure_logging(level: str) -> None:
    resolved = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=resolved,
        format="%(message)s",
        stream=sys.stdout,
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(resolved),
        logger_factory=structlog.stdlib.LoggerFactory(),
    )


async def _amain(settings: Settings) -> None:
    db = Database(settings.sqlite_path)
    await db.open()
    log.info("db_ready", path=str(settings.sqlite_path))

    pcm_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=200)

    notifier_ref: dict[str, Optional[TelegramNotifier]] = {"instance": None}

    reports_dir = Path("./var/reports")

    async def on_broadcast_ended(session: BroadcastSession) -> None:
        notifier = notifier_ref["instance"]
        if notifier is None:
            return

        bid = broadcast_id_from_url(session.url) or "unknown"

        try:
            utts = await db.fetch_utterances_between(
                session.started_at, session.ended_at
            )
            matches = await db.fetch_matches_between(
                session.started_at, session.ended_at
            )
        except Exception as e:
            log.exception("transcript_query_failed", error=str(e))
            utts, matches = [], []

        md = render_markdown(
            broadcast_id=bid,
            broadcast_url=session.url,
            started_iso=session.started_at,
            ended_iso=session.ended_at,
            utterances=utts,
            matches=matches,
        )

        reports_dir.mkdir(parents=True, exist_ok=True)
        safe_ts = re.sub(r"[^0-9T]", "", session.ended_at)[:15]
        fpath = reports_dir / f"MTS-{bid}-{safe_ts}.md"
        try:
            fpath.write_text(md, encoding="utf-8")
            log.info(
                "transcript_saved",
                path=str(fpath),
                size=len(md),
                utterances=len(utts),
                matches=len(matches),
            )
        except Exception as e:
            log.exception("transcript_save_failed", error=str(e))
            await notifier.send_alert(
                "🔴 <b>Broadcast ended</b>\n"
                f"<code>{html.escape(bid)}</code>\n"
                f"(transcript save failed: {html.escape(str(e))})"
            )
            return

        caption = (
            "🔴 <b>Broadcast ended</b>\n"
            f"<code>{html.escape(bid)}</code> · "
            f"{len(utts)} utterances · {len(matches)} matches\n"
            "Send <code>/seturl &lt;new URL&gt;</code> when next live."
        )
        await notifier.send_document(fpath, caption=caption)

    resolver = BrowserResolver(settings) if settings.url_resolver_enabled else None

    async def on_auto_resolved(old_url: str, new_url: str) -> None:
        notifier = notifier_ref["instance"]
        # Persist new URL to .env so it survives restarts.
        persisted = False
        env_file = settings.model_config.get("env_file")
        env_path = Path(env_file) if env_file else Path(".env")
        if env_path.exists():
            try:
                update_env_var("MTS_BROADCAST_URL", new_url, env_path)
                persisted = True
            except Exception as e:
                log.exception("env_persist_failed", error=str(e))
        if notifier is None:
            return
        text = (
            "🔄 <b>Auto-discovered new broadcast URL</b>\n"
            f"old: <code>{html.escape(old_url)}</code>\n"
            f"new: <code>{html.escape(new_url)}</code>\n"
            f"{'(saved to .env)' if persisted else '(runtime only)'}"
        )
        await notifier.send_alert(text)

    ingest = IngestPipeline(
        settings,
        pcm_queue,
        on_broadcast_ended=on_broadcast_ended,
        on_auto_resolved=on_auto_resolved,
        resolver=resolver,
    )

    async def on_moment(m: MomentContext) -> None:
        notifier = notifier_ref["instance"]
        if notifier is None:
            return
        try:
            msg_id = await notifier.send_moment(m)
        except Exception as e:
            log.exception("push_failed", error=str(e))
            msg_id = None
        try:
            await db.insert_match(
                utterance_id=m.utterance_id,
                keywords=m.matched,
                tg_message_id=msg_id,
            )
            log.info(
                "pushed",
                keywords=m.matched,
                tg_message_id=msg_id,
                text_preview=m.text[:80],
            )
        except Exception as e:
            log.exception("match_persist_failed", error=str(e))

    gate = KeywordGate(settings, db, on_moment)

    async def on_turn(event: TurnEvent, utt_id: int, stream_id: int) -> None:
        await gate.on_turn(event, utt_id, stream_id)

    aai = AAIStreaming(settings, pcm_queue, db, on_turn)

    notifier = TelegramNotifier(settings, db, gate, ingest)
    notifier_ref["instance"] = notifier
    await notifier.start()

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _handle_sig() -> None:
        if not stop_event.is_set():
            log.info("signal_received")
            stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_sig)
        except (NotImplementedError, RuntimeError):
            pass

    ingest_task = asyncio.create_task(ingest.run(), name="ingest")
    aai_task = asyncio.create_task(aai.run(), name="aai")
    stop_task = asyncio.create_task(stop_event.wait(), name="stop_wait")

    try:
        done, pending = await asyncio.wait(
            [ingest_task, aai_task, stop_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in done:
            if t is stop_task:
                continue
            exc = t.exception()
            if exc:
                log.exception("task_failed", name=t.get_name(), error=str(exc))
    finally:
        log.info("shutting_down")
        stop_event.set()
        await ingest.stop()
        await aai.stop()
        for t in (ingest_task, aai_task, stop_task):
            if not t.done():
                t.cancel()
        for t in (ingest_task, aai_task):
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        await notifier.stop()
        await db.close()
        log.info("shutdown_complete")


def run() -> None:
    settings = load_settings()
    _configure_logging(settings.log_level)
    try:
        import uvloop

        uvloop.install()
    except Exception:
        pass
    try:
        asyncio.run(_amain(settings))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    run()
