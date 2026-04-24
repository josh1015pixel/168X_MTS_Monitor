"""Telegram Bot for push notifications and control commands."""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import structlog
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
)

from mts.common.config import Settings
from mts.common.utils import update_env_var
from mts.detect.keyword_gate import KeywordGate, MomentContext
from mts.ingest.stream_ingestor import IngestPipeline
from mts.store.db import Database


_BROADCAST_URL_RE = re.compile(
    r"^https?://(?:x|twitter)\.com/i/broadcasts/[A-Za-z0-9]+/?$"
)

log = structlog.get_logger(__name__)


class TelegramNotifier:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        gate: KeywordGate,
        ingest: IngestPipeline,
    ) -> None:
        self.s = settings
        self.db = db
        self.gate = gate
        self.ingest = ingest
        self._app: Optional[Application] = None

    async def start(self) -> None:
        self._app = (
            ApplicationBuilder()
            .token(self.s.telegram_bot_token)
            .concurrent_updates(False)
            .build()
        )
        self._app.add_handler(CommandHandler("start", self._cmd_start))
        self._app.add_handler(CommandHandler("pause", self._cmd_pause))
        self._app.add_handler(CommandHandler("resume", self._cmd_resume))
        self._app.add_handler(CommandHandler("status", self._cmd_status))
        self._app.add_handler(CommandHandler("today", self._cmd_today))
        self._app.add_handler(CommandHandler("keywords", self._cmd_keywords))
        self._app.add_handler(CommandHandler("seturl", self._cmd_seturl))
        self._app.add_handler(CommandHandler("test", self._cmd_test))

        await self._app.initialize()
        await self._app.start()
        if self._app.updater:
            await self._app.updater.start_polling(drop_pending_updates=True)
        log.info("telegram_bot_started")

    async def stop(self) -> None:
        if not self._app:
            return
        try:
            if self._app.updater and self._app.updater.running:
                await self._app.updater.stop()
            if self._app.running:
                await self._app.stop()
            await self._app.shutdown()
        finally:
            self._app = None

    async def send_moment(self, moment: MomentContext) -> Optional[int]:
        if not self._app:
            return None
        text = self._format_moment(moment)
        msg = await self._app.bot.send_message(
            chat_id=self.s.telegram_chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return msg.message_id

    async def send_alert(self, html_text: str) -> Optional[int]:
        """Send a plain HTML-formatted alert (no moment context)."""
        if not self._app:
            return None
        try:
            msg = await self._app.bot.send_message(
                chat_id=self.s.telegram_chat_id,
                text=html_text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return msg.message_id
        except Exception as e:
            log.exception("send_alert_failed", error=str(e))
            return None

    async def send_document(
        self,
        path: Path,
        caption: Optional[str] = None,
    ) -> Optional[int]:
        if not self._app:
            return None
        try:
            with open(path, "rb") as f:
                msg = await self._app.bot.send_document(
                    chat_id=self.s.telegram_chat_id,
                    document=f,
                    filename=path.name,
                    caption=caption,
                    parse_mode=ParseMode.HTML if caption else None,
                )
            return msg.message_id
        except Exception as e:
            log.exception("send_document_failed", error=str(e), path=str(path))
            return None

    def _format_moment(self, m: MomentContext) -> str:
        ts = datetime.fromtimestamp(m.ts_start_ms / 1000, tz=timezone.utc)
        ts_str = ts.strftime("%H:%M:%S UTC")
        hit_escaped = html.escape(m.text)
        # bold the matched keywords (first occurrence each)
        for kw in m.matched:
            pattern = re.compile(re.escape(html.escape(kw)), re.IGNORECASE)
            hit_escaped = pattern.sub(
                lambda match: f"<b>{match.group(0)}</b>", hit_escaped, count=1
            )

        parts = [f"🔔 <b>MTS {html.escape(ts_str)}</b>"]
        if m.prev_text:
            parts.append(f"<i>…{html.escape(m.prev_text)}</i>")
        parts.append(f"› {hit_escaped}")
        matched_str = ", ".join(html.escape(k) for k in m.matched)
        conf_str = (
            f" · conf {m.confidence:.2f}" if m.confidence is not None else ""
        )
        parts.append(f"<code>match: {matched_str}{conf_str}</code>")
        return "\n".join(parts)

    def _authorized(self, update: Update) -> bool:
        if update.effective_chat is None:
            return False
        return str(update.effective_chat.id) == str(self.s.telegram_chat_id)

    async def _cmd_start(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.message:
            return
        chat_id = update.effective_chat.id if update.effective_chat else "?"
        await update.message.reply_text(
            f"MTS Monitor online. Your chat_id is {chat_id}.\n"
            "Commands: /pause /resume /status /today /keywords /test",
        )

    async def _cmd_pause(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.message or not self._authorized(update):
            return
        self.gate.pause()
        await update.message.reply_text("⏸ Paused. No more pushes until /resume.")

    async def _cmd_resume(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.message or not self._authorized(update):
            return
        self.gate.resume()
        await update.message.reply_text("▶ Resumed.")

    async def _cmd_status(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.message or not self._authorized(update):
            return
        today_n = await self.db.count_pushes_today_utc()
        last = await self.db.last_push_iso()
        paused = "paused" if self.gate.is_paused() else "active"
        kws = ", ".join(self.gate.list_keywords())
        await update.message.reply_text(
            f"state: {paused}\n"
            f"today: {today_n}/{self.s.daily_push_cap}\n"
            f"last push: {last or '-'}\n"
            f"keywords: {kws}",
        )

    async def _cmd_today(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.message or not self._authorized(update):
            return
        rows = await self.db.fetch_today_matches()
        if not rows:
            await update.message.reply_text("No pushes today.")
            return
        lines = []
        for row in rows[:20]:
            ts = row["pushed_at"][11:19]
            kw = row["keywords"]
            text = row["text"][:80]
            lines.append(f"[{ts}] <b>{html.escape(kw)}</b> {html.escape(text)}")
        await update.message.reply_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

    async def _cmd_keywords(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.message or not self._authorized(update):
            return
        args = context.args or []
        if not args:
            kws = ", ".join(self.gate.list_keywords())
            await update.message.reply_text(f"keywords: {kws}")
            return
        sub = args[0].lower()
        payload = " ".join(args[1:]).strip()
        if sub == "add" and payload:
            if self.gate.add_keyword(payload):
                await update.message.reply_text(f"Added: {payload}")
            else:
                await update.message.reply_text("Already present or empty.")
        elif sub in ("rm", "remove", "del") and payload:
            if self.gate.remove_keyword(payload):
                await update.message.reply_text(f"Removed: {payload}")
            else:
                await update.message.reply_text("Not found.")
        elif sub == "list":
            kws = ", ".join(self.gate.list_keywords())
            await update.message.reply_text(f"keywords: {kws}")
        else:
            await update.message.reply_text(
                "Usage: /keywords [list | add <kw> | rm <kw>]"
            )

    async def _cmd_test(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.message or not self._authorized(update):
            return
        await update.message.reply_text(
            "🔔 <b>MTS test</b>\n"
            "› Test message — pipeline looks healthy.\n"
            "<code>match: (none)</code>",
            parse_mode=ParseMode.HTML,
        )

    async def _cmd_seturl(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not update.message or not self._authorized(update):
            return
        args = context.args or []
        current = self.ingest.get_url()
        if not args:
            await update.message.reply_text(
                "Usage: /seturl https://x.com/i/broadcasts/XXXXXXXX\n"
                f"Current: {current}",
                disable_web_page_preview=True,
            )
            return
        new_url = args[0].strip()
        if not _BROADCAST_URL_RE.match(new_url):
            await update.message.reply_text(
                "❌ Invalid URL.\n"
                "Must look like: https://x.com/i/broadcasts/1qxvvkBQlWpxB",
                disable_web_page_preview=True,
            )
            return
        if new_url == current:
            await update.message.reply_text(
                "Already set to that URL, nothing changed.",
                disable_web_page_preview=True,
            )
            return

        try:
            await self.ingest.set_url(new_url)
        except Exception as e:
            log.exception("set_url_failed", error=str(e))
            await update.message.reply_text(f"❌ set_url failed: {e}")
            return

        persisted = False
        env_file = self.s.model_config.get("env_file")
        env_path = Path(env_file) if env_file else Path(".env")
        if env_path.exists():
            try:
                update_env_var("MTS_BROADCAST_URL", new_url, env_path)
                persisted = True
            except Exception as e:
                log.exception("env_persist_failed", error=str(e))

        reply = (
            f"✅ Broadcast URL updated.\n"
            f"<code>{html.escape(new_url)}</code>\n"
        )
        reply += (
            "(saved to .env — survives restart)"
            if persisted
            else "(runtime only — edit .env manually for restart persistence)"
        )
        await update.message.reply_text(
            reply,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
