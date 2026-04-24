"""Send a test message to verify Telegram Bot credentials.

Usage:
    uv run python scripts/test_telegram.py
"""
from __future__ import annotations

import asyncio
import os
import sys

import httpx
from dotenv import load_dotenv


async def main() -> None:
    load_dotenv()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    if not token or token == "your_bot_token_here":
        print("Error: TELEGRAM_BOT_TOKEN not set. Edit .env first.")
        sys.exit(1)
    if not chat_id or chat_id == "your_chat_id_here":
        print("Error: TELEGRAM_CHAT_ID not set. Edit .env first.")
        sys.exit(1)

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": (
            "🔔 MTS Monitor test — if you see this, the bot token and "
            "chat_id are wired up correctly."
        ),
    }
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(url, json=payload)
    if r.status_code == 200:
        data = r.json()
        print(f"OK: message_id={data.get('result', {}).get('message_id')}")
    else:
        print(f"FAIL {r.status_code}: {r.text}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
