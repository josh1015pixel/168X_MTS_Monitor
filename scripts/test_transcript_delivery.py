"""Verify transcript delivery end-to-end without needing /seturl or broadcast end.

Reads recent utterances + matches from the live SQLite DB, renders Markdown,
and uploads the .md file directly via Telegram sendDocument API.

Usage:
    uv run python scripts/test_transcript_delivery.py [minutes]
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

from mts.report import render_markdown


async def main() -> None:
    load_dotenv()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    sqlite_path = os.getenv("SQLITE_PATH", "./var/mts.db")
    broadcast_url = os.getenv("MTS_BROADCAST_URL", "https://x.com/i/broadcasts/UNKNOWN")

    if not token or not chat_id:
        print("Error: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing in .env")
        sys.exit(1)
    if not Path(sqlite_path).exists():
        print(f"DB not found: {sqlite_path} — run `python -m mts` first")
        sys.exit(1)

    minutes = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    end_dt = datetime.now(timezone.utc)
    start_dt = end_dt - timedelta(minutes=minutes)
    start_iso = start_dt.isoformat()
    end_iso = end_dt.isoformat()

    conn = sqlite3.connect(sqlite_path)
    conn.row_factory = sqlite3.Row
    utts = conn.execute(
        """SELECT id, stream_id, ts_start_ms, ts_end_ms, text, confidence, created_at
           FROM utterances WHERE created_at >= ? AND created_at <= ?
           ORDER BY id ASC""",
        (start_iso, end_iso),
    ).fetchall()
    matches = conn.execute(
        """SELECT m.id, m.keywords, m.pushed_at, m.tg_message_id,
                  u.text AS utt_text, u.ts_start_ms
           FROM matches m JOIN utterances u ON u.id = m.utterance_id
           WHERE m.pushed_at >= ? AND m.pushed_at <= ?
           ORDER BY m.id ASC""",
        (start_iso, end_iso),
    ).fetchall()
    conn.close()

    from mts.common.utils import broadcast_id_from_url

    bid = broadcast_id_from_url(broadcast_url) or "TEST"

    md = render_markdown(
        broadcast_id=bid,
        broadcast_url=broadcast_url,
        started_iso=start_iso,
        ended_iso=end_iso,
        utterances=utts,
        matches=matches,
    )

    out_path = Path(f"/tmp/MTS-test-{bid}.md")
    out_path.write_text(md, encoding="utf-8")
    print(f"Rendered {len(utts)} utterances / {len(matches)} matches → {out_path} ({len(md)} bytes)")

    caption = (
        "🧪 <b>Transcript delivery test</b>\n"
        f"<code>{bid}</code> · last {minutes}m · "
        f"{len(utts)} utterances · {len(matches)} matches"
    )
    async with httpx.AsyncClient(timeout=60) as client:
        with open(out_path, "rb") as f:
            r = await client.post(
                f"https://api.telegram.org/bot{token}/sendDocument",
                data={
                    "chat_id": chat_id,
                    "caption": caption,
                    "parse_mode": "HTML",
                },
                files={"document": (out_path.name, f, "text/markdown")},
            )
    if r.status_code == 200:
        mid = r.json().get("result", {}).get("message_id")
        print(f"Telegram sendDocument OK: message_id={mid}")
    else:
        print(f"Telegram sendDocument FAILED {r.status_code}: {r.text}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
