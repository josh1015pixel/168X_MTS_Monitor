"""Headless Chromium discovery of @MTSlive current broadcast URL.

Reactive resolver: called by IngestPipeline when pipeline repeatedly fails,
to find out whether MTS has rotated to a new broadcast ID.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse, urlunparse

import structlog

from mts.common.config import Settings

log = structlog.get_logger(__name__)


_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/145.0.0.0 Safari/537.36"
)


def _parse_netscape_to_playwright(path: Path) -> list[dict]:
    """Convert Netscape cookies.txt format to Playwright's list-of-dicts."""
    cookies: list[dict] = []
    for line in path.read_text().splitlines():
        raw = line
        if raw.startswith("#HttpOnly_"):
            raw = raw[len("#HttpOnly_"):]
        elif raw.startswith("#") or not raw.strip():
            continue
        parts = raw.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, cookie_path, secure, expires, name, value = parts[:7]
        if "x.com" not in domain and "twitter.com" not in domain:
            continue
        cookies.append(
            {
                "name": name,
                "value": value,
                "domain": domain if domain.startswith(".") else "." + domain.lstrip("."),
                "path": cookie_path or "/",
                "secure": secure.upper() == "TRUE",
                "httpOnly": False,
                "sameSite": "None" if secure.upper() == "TRUE" else "Lax",
                "expires": int(expires) if expires.isdigit() else -1,
            }
        )
    return cookies


def _normalize_broadcast_url(url: str) -> str:
    p = urlparse(url)
    return urlunparse((p.scheme, p.netloc, p.path.rstrip("/"), "", "", ""))


class BrowserResolver:
    """Discovers the current live broadcast URL via headless Chromium."""

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self._last_attempt_ts = 0.0
        self._lock = asyncio.Lock()

    def on_cooldown(self) -> bool:
        return (time.time() - self._last_attempt_ts) < self.s.url_resolver_cooldown_seconds

    async def find_live_url(
        self, username: Optional[str] = None
    ) -> Optional[str]:
        """Render @MTSlive profile; return first /i/broadcasts/ URL found.

        Returns None on: cookies missing, playwright missing, selector timeout
        (no live), or any error during browsing.
        """
        username = username or self.s.url_resolver_username
        if not self.s.cookies_path.exists():
            log.warning("resolver_no_cookies", path=str(self.s.cookies_path))
            return None

        async with self._lock:
            self._last_attempt_ts = time.time()
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                log.error("playwright_not_installed")
                return None

            cookies = _parse_netscape_to_playwright(self.s.cookies_path)
            if not cookies:
                log.warning("resolver_empty_cookies")
                return None
            log.info("resolver_starting", cookies=len(cookies), username=username)

            try:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(headless=True)
                    try:
                        context = await browser.new_context(
                            user_agent=_USER_AGENT,
                            viewport={"width": 1280, "height": 900},
                            locale="en-US",
                        )
                        await context.add_cookies(cookies)
                        page = await context.new_page()
                        await page.goto(
                            f"https://x.com/{username}",
                            wait_until="domcontentloaded",
                            timeout=20_000,
                        )
                        try:
                            await page.wait_for_selector(
                                'a[href*="/i/broadcasts/"]',
                                timeout=self.s.url_resolver_selector_timeout_ms,
                            )
                        except Exception:
                            log.info(
                                "resolver_no_live_found",
                                reason="selector_timeout",
                                url=page.url,
                            )
                            return None
                        hrefs = await page.eval_on_selector_all(
                            'a[href*="/i/broadcasts/"]',
                            "(els) => els.map(e => e.href)",
                        )
                        if not hrefs:
                            log.info("resolver_no_live_found", reason="no_hrefs")
                            return None
                        url = _normalize_broadcast_url(hrefs[0])
                        log.info(
                            "resolver_found_url",
                            url=url,
                            total_hrefs=len(hrefs),
                        )
                        return url
                    finally:
                        await browser.close()
            except Exception as e:
                log.exception("resolver_crashed", error=str(e))
                return None
