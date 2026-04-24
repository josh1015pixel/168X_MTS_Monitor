# MTS Monitor

24/7 transcription + keyword-triggered Telegram pushes for **[@MTSlive](https://x.com/MTSlive)**
— a16z's "Monitoring the Situation" X livestream.

## Pipeline (v0)

```
@MTSlive  →  yt-dlp  →  ffmpeg (PCM 16kHz)  →  AssemblyAI v3 WS  →  SQLite
                                                       ↓
                                           keyword gate + rate limit
                                                       ↓
                                              Telegram Bot push
```

Single Python process, one `systemd` unit, runs on a €4.5 VPS.

## Credentials checklist

Before running anything you need:

| # | Thing | How |
|---|---|---|
| 1 | **X cookies** (Netscape) | See `scripts/export_cookies.md` |
| 2 | **AssemblyAI API key** | https://www.assemblyai.com → sign up → top up ~$50 |
| 3 | **Telegram Bot token** | `@BotFather` on Telegram → `/newbot` |
| 4 | **Telegram chat_id** | DM your bot once, then `curl "https://api.telegram.org/bot<TOKEN>/getUpdates"` |
| 5 | **VPS** (for 24/7) | Hetzner CX22 (€4.5) Ashburn or Hillsboro |

## Local setup (Mac, for verification)

```bash
# 1. Install runtime binaries (choose one)
brew install ffmpeg yt-dlp           # if you have Homebrew
# OR: download ffmpeg static build from https://evermeet.cx/ffmpeg/
#     pip3 install --user yt-dlp

# 2. Python deps (uv already installed at ~/.local/bin/uv)
uv sync

# 3. Configure env
cp deploy/env.example .env
# edit .env — fill in AAI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
# and set COOKIES_PATH=./cookies.txt if you exported locally

# 4. Point storage paths at local dirs in .env
#    AUDIO_DIR=./var/audio
#    SQLITE_PATH=./var/mts.db
mkdir -p var/audio
```

## Verification (run each and confirm it works)

```bash
# A. Telegram Bot reachable
uv run python scripts/test_telegram.py
# → Telegram chat should receive a test message

# B. yt-dlp + ffmpeg can grab MTS audio
uv run python scripts/test_ingest.py 30 capture.wav
# → capture.wav is a 30s recording you can play

# C. AssemblyAI transcribes the capture
uv run python scripts/test_aai.py capture.wav
# → prints [TURN] ... lines with transcript

# D. End-to-end (local, for a few minutes)
uv run python -m mts
# → watches MTS, pushes keyword matches to Telegram
# → Ctrl+C to stop
```

If A–D all pass, you're ready to deploy to VPS.

## VPS deployment (Hetzner CX22 Ubuntu 24.04)

```bash
# Copy files to VPS
rsync -avz --exclude '.venv' --exclude '.git' \
    "/Users/you/Documents/MTS Monitor/"  vps:/opt/mts-monitor/

# On VPS as root
bash /opt/mts-monitor/deploy/bootstrap.sh
# follow the printed next steps
```

Monitor:
```bash
systemctl status mts-monitor
journalctl -u mts-monitor -f
```

## Bot commands

In your Telegram chat with the bot:

| Command | Action |
|---|---|
| `/start` | Shows chat_id and command list |
| `/status` | Active/paused, today's push count, last push, keywords |
| `/pause` | Stop pushing (stream keeps transcribing) |
| `/resume` | Resume pushing |
| `/today` | Last 20 pushes from today |
| `/keywords list` | Show current keyword list |
| `/keywords add <phrase>` | Add a keyword/phrase |
| `/keywords rm <phrase>` | Remove |
| `/test` | Send a test-format message |

## Tuning knobs (`.env`)

| Var | Meaning |
|---|---|
| `KEYWORDS` | CSV phrases; word-boundary match, case-insensitive |
| `WINDOW_SECONDS` | Min seconds between pushes (default 300 = 5 min) |
| `DAILY_PUSH_CAP` | Hard per-day ceiling (default 40) |
| `MIN_CONFIDENCE` | Skip turns under this confidence (default 0.5) |
| `AAI_WORD_BOOST` | Tokens AAI should bias toward (domain terms) |
| `AAI_END_OF_TURN_CONFIDENCE` | AAI's internal turn-finalisation threshold |

## Costs (estimated)

| Item | Monthly |
|---|---|
| Hetzner CX22 | ~$5 |
| AssemblyAI Streaming (720 h × $0.15) | ~$108 |
| Telegram | $0 |
| **Total** | **~$113** |

## Project layout

```
src/mts/
  __main__.py                # orchestrator
  common/config.py           # pydantic-settings
  ingest/stream_ingestor.py  # yt-dlp + ffmpeg
  transcribe/aai_streaming.py# AAI Universal Streaming v3
  detect/keyword_gate.py     # keyword + rate limit
  notify/telegram_bot.py     # python-telegram-bot
  store/db.py                # SQLite via aiosqlite

scripts/
  test_telegram.py   # A
  test_ingest.py     # B
  test_aai.py        # C
  export_cookies.md  # how to get X cookies

deploy/
  mts-monitor.service # systemd unit
  env.example         # all env vars
  bootstrap.sh        # VPS one-shot setup
```

## v1 / v2 roadmap

See `~/.claude/plans/monitor-in-situation-mts-x-live-stream-replicated-beacon.md`
for the full plan. v1 adds Redis Streams, Claude Haiku judge, audio-peak
detection, Polymarket WebSocket, and cookies auto-refresh. v2 adds X quote
monitoring, AlphaSignal RSS, and cross-source correlation.
