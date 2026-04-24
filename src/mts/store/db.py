"""SQLite storage using aiosqlite."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS streams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    broadcast_id TEXT,
    source_url TEXT
);

CREATE TABLE IF NOT EXISTS utterances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stream_id INTEGER NOT NULL,
    ts_start_ms INTEGER NOT NULL,
    ts_end_ms INTEGER NOT NULL,
    text TEXT NOT NULL,
    confidence REAL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (stream_id) REFERENCES streams(id)
);

CREATE INDEX IF NOT EXISTS idx_utt_stream_ts ON utterances(stream_id, ts_start_ms);

CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    utterance_id INTEGER NOT NULL,
    keywords TEXT NOT NULL,
    tg_message_id INTEGER,
    pushed_at TEXT NOT NULL,
    FOREIGN KEY (utterance_id) REFERENCES utterances(id)
);

CREATE INDEX IF NOT EXISTS idx_matches_pushed ON matches(pushed_at);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Utterance:
    stream_id: int
    ts_start_ms: int
    ts_end_ms: int
    text: str
    confidence: Optional[float] = None


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    def _require(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database not opened")
        return self._conn

    async def start_stream(
        self, broadcast_id: Optional[str], source_url: str
    ) -> int:
        conn = self._require()
        async with self._lock:
            cursor = await conn.execute(
                "INSERT INTO streams (started_at, broadcast_id, source_url) VALUES (?, ?, ?)",
                (_now_iso(), broadcast_id, source_url),
            )
            await conn.commit()
            return cursor.lastrowid  # type: ignore[return-value]

    async def end_stream(self, stream_id: int) -> None:
        conn = self._require()
        async with self._lock:
            await conn.execute(
                "UPDATE streams SET ended_at = ? WHERE id = ? AND ended_at IS NULL",
                (_now_iso(), stream_id),
            )
            await conn.commit()

    async def insert_utterance(self, utt: Utterance) -> int:
        conn = self._require()
        async with self._lock:
            cursor = await conn.execute(
                """INSERT INTO utterances
                   (stream_id, ts_start_ms, ts_end_ms, text, confidence, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    utt.stream_id,
                    utt.ts_start_ms,
                    utt.ts_end_ms,
                    utt.text,
                    utt.confidence,
                    _now_iso(),
                ),
            )
            await conn.commit()
            return cursor.lastrowid  # type: ignore[return-value]

    async def insert_match(
        self,
        utterance_id: int,
        keywords: list[str],
        tg_message_id: Optional[int],
    ) -> int:
        conn = self._require()
        async with self._lock:
            cursor = await conn.execute(
                """INSERT INTO matches (utterance_id, keywords, tg_message_id, pushed_at)
                   VALUES (?, ?, ?, ?)""",
                (utterance_id, ",".join(keywords), tg_message_id, _now_iso()),
            )
            await conn.commit()
            return cursor.lastrowid  # type: ignore[return-value]

    async def count_pushes_today_utc(self) -> int:
        conn = self._require()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cursor = await conn.execute(
            "SELECT COUNT(*) FROM matches WHERE pushed_at LIKE ?",
            (f"{today}%",),
        )
        row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def count_pushes_since(self, since_iso: str) -> int:
        conn = self._require()
        cursor = await conn.execute(
            "SELECT COUNT(*) FROM matches WHERE pushed_at >= ?",
            (since_iso,),
        )
        row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def last_push_iso(self) -> Optional[str]:
        conn = self._require()
        cursor = await conn.execute(
            "SELECT pushed_at FROM matches ORDER BY id DESC LIMIT 1"
        )
        row = await cursor.fetchone()
        return row[0] if row else None

    async def fetch_today_matches(self) -> list[aiosqlite.Row]:
        conn = self._require()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cursor = await conn.execute(
            """SELECT m.id, m.keywords, m.pushed_at, u.text, u.ts_start_ms, u.stream_id
               FROM matches m JOIN utterances u ON u.id = m.utterance_id
               WHERE m.pushed_at LIKE ?
               ORDER BY m.id DESC LIMIT 100""",
            (f"{today}%",),
        )
        return await cursor.fetchall()

    async def get_utterance_context(
        self, stream_id: int, ts_start_ms: int, before: int = 1, after: int = 1
    ) -> tuple[list[aiosqlite.Row], list[aiosqlite.Row]]:
        conn = self._require()
        prev_cur = await conn.execute(
            """SELECT * FROM utterances
               WHERE stream_id = ? AND ts_start_ms < ?
               ORDER BY ts_start_ms DESC LIMIT ?""",
            (stream_id, ts_start_ms, before),
        )
        prev_rows = await prev_cur.fetchall()
        nxt_cur = await conn.execute(
            """SELECT * FROM utterances
               WHERE stream_id = ? AND ts_start_ms > ?
               ORDER BY ts_start_ms ASC LIMIT ?""",
            (stream_id, ts_start_ms, after),
        )
        nxt_rows = await nxt_cur.fetchall()
        return list(reversed(prev_rows)), list(nxt_rows)

    async def fetch_utterances_between(
        self, start_iso: str, end_iso: str
    ) -> list[aiosqlite.Row]:
        conn = self._require()
        cur = await conn.execute(
            """SELECT id, stream_id, ts_start_ms, ts_end_ms, text, confidence, created_at
               FROM utterances
               WHERE created_at >= ? AND created_at <= ?
               ORDER BY id ASC""",
            (start_iso, end_iso),
        )
        return await cur.fetchall()

    async def fetch_matches_between(
        self, start_iso: str, end_iso: str
    ) -> list[aiosqlite.Row]:
        conn = self._require()
        cur = await conn.execute(
            """SELECT m.id, m.keywords, m.pushed_at, m.tg_message_id,
                      u.text AS utt_text, u.ts_start_ms, u.created_at AS utt_created_at
               FROM matches m JOIN utterances u ON u.id = m.utterance_id
               WHERE m.pushed_at >= ? AND m.pushed_at <= ?
               ORDER BY m.id ASC""",
            (start_iso, end_iso),
        )
        return await cur.fetchall()

    async def prune_old_streams(self, older_than_days: int = 30) -> int:
        conn = self._require()
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=older_than_days)
        ).isoformat()
        async with self._lock:
            cur = await conn.execute(
                "DELETE FROM streams WHERE ended_at IS NOT NULL AND ended_at < ?",
                (cutoff,),
            )
            await conn.commit()
            return cur.rowcount or 0
