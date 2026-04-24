# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

24/7 watcher for `@MTSlive` (a16z's "Monitoring the Situation" X Live broadcast): pulls HLS → PCM → AssemblyAI Universal-3 Pro Streaming (`u3-rt-pro`) → keyword gate → Telegram Bot push. Single Python process, asyncio-based, one systemd unit, SQLite for storage. See `README.md` / `README.zh.md` for the user-facing overview; the implementation plan lives at `~/.claude/plans/monitor-in-situation-mts-x-live-stream-replicated-beacon.md`.

## Commands

```bash
# Sync deps (uv manages a Python 3.11 venv automatically)
uv sync

# Run the full pipeline end-to-end (reads ./.env)
uv run python -m mts

# Verification probes (each only needs the env vars it uses — not full config)
uv run python scripts/test_telegram.py               # A: bot token + chat_id
uv run python scripts/test_ingest.py 30 capture.wav  # B: yt-dlp + ffmpeg, writes WAV
uv run python scripts/test_aai.py capture.wav        # C: streams WAV into AAI, prints [TURN]
```

There is no pytest suite yet. Smoke tests live inline in `scripts/`. When changing code, run the relevant probe above plus `uv run python -c "from mts.X import Y"` import checks.

## Architecture (one process, three cooperating tasks)

`src/mts/__main__.py` starts three `asyncio.create_task`s joined via `asyncio.wait(FIRST_COMPLETED)`:

```
IngestPipeline.run()  ─┐
AAIStreaming.run()    ─┤── orchestrated in __main__._amain
stop_event.wait()     ─┘
```

**Data flow:** `IngestPipeline` runs `yt-dlp | ffmpeg` as a shell pipeline (see gotcha below), pushes 50ms PCM chunks (1600 bytes) into `pcm_queue: asyncio.Queue[bytes]`. `AAIStreaming` drains the queue to AAI's WebSocket (`wss://streaming.assemblyai.com/v3/ws`), writes every finalized turn to SQLite via `Database.insert_utterance`, then fires `on_turn` callback → `KeywordGate.on_turn` → (if matched and not rate-limited) `on_moment` → `TelegramNotifier.send_moment` + `Database.insert_match`.

**Broadcast-ended path (v0.5):** `IngestPipeline` tracks `_was_in_live_session`. When a live session transitions to dead (pipeline had PCM, now gets none) it calls `on_broadcast_ended(BroadcastSession)` → `__main__` queries `fetch_utterances_between`/`fetch_matches_between` → `mts.report.render_markdown` → `TelegramNotifier.send_document` uploads the `.md` to Telegram and saves a copy to `./var/reports/`. `/seturl` triggers the same flush before swapping URLs.

**Control plane:** `TelegramNotifier` embeds a `python-telegram-bot` `Application` with long-polling for commands: `/pause /resume /status /today /keywords /seturl /test`. The gate's keyword list is mutable via commands; `/seturl` validates URL format, terminates the active shell pipeline, and persists to `.env` via `mts.common.utils.update_env_var` (rewrites a single key in place).

## Gotchas (do not re-learn these)

1. **`asyncio.create_subprocess_exec` can't pipe stdout→stdin** — `StreamReader` has no `fileno`. `IngestPipeline._pipe_once` and `scripts/test_ingest.py` build a single shell command (`yt-dlp ... | ffmpeg ...`) with `start_new_session=True` and kill via `os.killpg(pgid, SIGTERM)`. Don't "refactor" this back to two `create_subprocess_exec` calls.

2. **AAI API requires `speech_model` param (2026)** — must be `u3-rt-pro` (Universal-3 Pro Streaming). `format_turns` is implicit in U3 Pro and **must not** be sent. See `AAIStreaming._connect_and_stream`.

3. **yt-dlp needs `--no-live-from-start` for X broadcasts** — X does not expose replay-from-start for broadcasts, and passing `--live-from-start` fails immediately. Also pass `--ffmpeg-location $FFMPEG_PATH`; yt-dlp calls ffmpeg itself to mux HLS and can't find the bundled one otherwise.

4. **pydantic-settings force-parses `list[str]` fields as JSON from env**, which breaks CSV-style env vars. `Settings` stores `keywords_csv` / `aai_word_boost_csv` as `str` with `validation_alias="KEYWORDS"` / `"AAI_WORD_BOOST"`, then exposes `keywords` / `aai_word_boost` as `@property` splits.

5. **`ffmpeg_path` / `ytdlp_path` auto-resolve** in `mts.common.config`: explicit path > `shutil.which` > `imageio_ffmpeg.get_ffmpeg_exe()` (ffmpeg) / venv fallback (yt-dlp). Users on macOS without Homebrew get a working binary for free. Don't hardcode paths in new code — use `settings.ffmpeg_path` / `settings.ytdlp_path`.

6. **Broadcast URLs rotate** — `https://x.com/i/broadcasts/<id>` is session-specific; every time MTS restarts a broadcast the ID changes. Auto-discovery lives in `BrowserResolver` (headless Chromium via Playwright). Tried `twikit` and `tweety-ns` first (April 2026) — both died on X's anti-bot `x-client-transaction-id` token (`Couldn't get KEY_BYTE indices` / `Couldn't get animation key indices`), so Playwright is the stable path. Selector used: `a[href*="/i/broadcasts/"]`, first match wins. **KNOWN BUG (v0.5.1):** the current trigger in `IngestPipeline._maybe_auto_resolve` is reactive (fires only on `failure_streak >= url_resolver_trigger_after_failures`), which breaks on X's **replay semantics** — after a broadcast ends X keeps serving HLS for that ID, so `yt-dlp` still gets PCM, `_was_in_live_session` stays True, and the resolver never fires. Result: pipeline silently records yesterday's replay forever. Fix (planned v0.6): add a **proactive background URL watcher task** in `_amain` that polls resolver every N minutes regardless of pipeline state and force-swaps on mismatch. Also refine selector to match only LIVE-pilled broadcasts (profile header), not every `/i/broadcasts/` anchor on the page.

7. **Cookies expire in days–weeks.** `cookies.txt` is Netscape format at `COOKIES_PATH` (local: `./cookies.txt`, VPS: `/etc/mts/cookies.txt` chmod 600). When yt-dlp logs repeated 401/403 the user must re-export — automating this (Playwright) is v1 scope.

8. **stderr goes to `/tmp/mts_ingest_ytdlp.err` and `/tmp/mts_ingest_ffmpeg.err`** (shell pipeline captures them there). `IngestPipeline._log_stderr_tail` emits the last 800 bytes when a session produces no PCM — useful for debugging URL/cookies issues.

9. **Playwright needs Chromium + system libs on first install** — `uv sync` only gets the Python package; the binary comes from `uv run playwright install chromium` (~300MB). On Debian/Ubuntu VPS also run `uv run playwright install-deps chromium` first. `deploy/bootstrap.sh` documents the exact order. macOS Chromium cache lives at `~/Library/Caches/ms-playwright/`.

## Config notes

- `.env` is loaded by `pydantic-settings` from the working directory. The `env_file` path comes from `Settings.model_config["env_file"]` — `_cmd_seturl` uses this to persist URL changes.
- Required: `AAI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`. Everything else has a sensible default.
- `deploy/env.example` is the reference. Local dev uses `./cookies.txt`, `./var/audio`, `./var/mts.db`; systemd uses `/etc/mts/cookies.txt`, `/var/lib/mts/*`.

## Roadmap guard-rails

v0 = single process + SQLite + keyword-only + manual `/seturl`. v1 (not in this tree) splits into 4 systemd services with Redis Streams, adds Claude Haiku LLM judge, audio-peak detection, Polymarket WebSocket watcher, AAI→Groq→Deepgram fallback, Playwright cookie auto-refresh. **Do not preemptively pull v1 pieces into v0** — the plan file documents why (YAGNI: the risky bits are X ingest stability and AAI longevity, and those are only verified by running the simple version in production first).

## Deploy

`deploy/bootstrap.sh` targets Debian/Ubuntu; `deploy/mts-monitor.service` expects `/opt/mts-monitor` + `/etc/mts/env` + service user `mts`. The unit uses `ProtectSystem=strict` with `ReadWritePaths=/var/lib/mts`, so anything the code writes at runtime must land there.
