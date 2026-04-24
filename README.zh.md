# MTS Monitor

24/7 監測 **[@MTSlive](https://x.com/MTSlive)**（a16z 的「Monitoring the Situation」X 直播）：自動轉錄、關鍵詞觸發、即時推送到 Telegram。

## 資料流（v0）

```
@MTSlive  →  yt-dlp  →  ffmpeg (PCM 16kHz)  →  AssemblyAI v3 WebSocket  →  SQLite
                                                         ↓
                                           關鍵詞 gate + 頻率限制
                                                         ↓
                                                Telegram Bot 推送
```

單一 Python process、一個 `systemd` unit，跑在 €4.5/月的 VPS 上。

## 開工前要先備齊的 credentials

| # | 項目 | 怎麼拿 |
|---|---|---|
| 1 | **X 帳號 cookies**（Netscape 格式） | 見 `scripts/export_cookies.md` |
| 2 | **AssemblyAI API key** | https://www.assemblyai.com 註冊 → 儲值 ~$50 |
| 3 | **Telegram Bot token** | Telegram 找 `@BotFather` → `/newbot` |
| 4 | **Telegram chat_id** | 先傳訊息給你的 bot，再跑 `curl "https://api.telegram.org/bot<TOKEN>/getUpdates"` 看 `chat.id` |
| 5 | **VPS**（24/7 用） | 推薦 Hetzner CX22（€4.5/月），選 Ashburn 或 Hillsboro |

## 本機設定（Mac，用來做 verification）

```bash
# 1. 裝 ffmpeg 與 yt-dlp（擇一）
brew install ffmpeg yt-dlp           # 有 Homebrew 的話
# 或：從 https://evermeet.cx/ffmpeg/ 下載 ffmpeg static build
#     然後 pip3 install --user yt-dlp

# 2. Python 依賴（uv 已裝在 ~/.local/bin/uv）
uv sync

# 3. 設定 env
cp deploy/env.example .env
# 編輯 .env，至少填上：
#   AAI_API_KEY、TELEGRAM_BOT_TOKEN、TELEGRAM_CHAT_ID
#   COOKIES_PATH=./cookies.txt（如果 cookies 在本地）

# 4. 本機測試用的目錄與 DB 路徑，把 .env 裡改為：
#    AUDIO_DIR=./var/audio
#    SQLITE_PATH=./var/mts.db
mkdir -p var/audio
```

## 逐段 Verification（四步都過才算本機 OK）

```bash
# A. Telegram Bot 能通
uv run python scripts/test_telegram.py
# → Telegram 會收到一則測試訊息

# B. yt-dlp + ffmpeg 能抓 MTS 音訊
uv run python scripts/test_ingest.py 30 capture.wav
# → 產出一個 30 秒的 capture.wav，可以播放確認有人聲

# C. AssemblyAI 能轉錄
uv run python scripts/test_aai.py capture.wav
# → 印出 [TURN] ... 的轉錄句子

# D. 端到端（本機跑幾分鐘）
uv run python -m mts
# → 自動監測 MTS，關鍵詞命中時推 Telegram
# → Ctrl+C 停止
```

A–D 都過了，就可以上 VPS。

## VPS 部署（Hetzner CX22 / Ubuntu 24.04）

```bash
# 本機把程式碼同步到 VPS
rsync -avz --exclude '.venv' --exclude '.git' \
    "/Users/你的帳號/Documents/MTS Monitor/"  vps:/opt/mts-monitor/

# 在 VPS 上（root）跑
bash /opt/mts-monitor/deploy/bootstrap.sh
# 按照輸出的下一步指示走完
```

觀察狀態：
```bash
systemctl status mts-monitor
journalctl -u mts-monitor -f
```

## Telegram Bot 指令

在你跟 bot 的聊天視窗裡：

| 指令 | 作用 |
|---|---|
| `/start` | 顯示 chat_id 與指令清單 |
| `/status` | 目前狀態（active/paused）、今日推送數、最後推送時間、關鍵詞 |
| `/pause` | 暫停推送（轉錄本身不停） |
| `/resume` | 恢復推送 |
| `/today` | 列出今日最近 20 則推送 |
| `/keywords list` | 顯示目前關鍵詞清單 |
| `/keywords add <字串>` | 新增關鍵詞或片語 |
| `/keywords rm <字串>` | 移除 |
| `/test` | 送一則範例格式訊息確認連線 |

## 可調參數（`.env`）

| 變數 | 意義 |
|---|---|
| `KEYWORDS` | 逗號分隔的關鍵詞；單字走 word-boundary，片語走 literal，全部不分大小寫 |
| `WINDOW_SECONDS` | 兩次推送之間至少隔幾秒（預設 300 = 5 分鐘） |
| `DAILY_PUSH_CAP` | 每日硬上限（預設 40） |
| `MIN_CONFIDENCE` | 低於此信心值的轉錄句不進入 gate（預設 0.5） |
| `AAI_WORD_BOOST` | 給 AAI 的領域術語加權（Polymarket、Kalshi 等） |
| `AAI_END_OF_TURN_CONFIDENCE` | AAI 判定「一段話講完」的閾值（預設 0.7） |

## 成本估算

| 項目 | 每月 |
|---|---|
| Hetzner CX22 | ~$5 |
| AssemblyAI Streaming（720 小時 × $0.15） | ~$108 |
| Telegram | $0 |
| **合計** | **~$113** |

## 專案結構

```
src/mts/
  __main__.py                # 主 orchestrator
  common/config.py           # pydantic-settings 讀 env
  ingest/stream_ingestor.py  # yt-dlp + ffmpeg pipe、重連、live 偵測
  transcribe/aai_streaming.py# AAI Universal Streaming v3 client
  detect/keyword_gate.py     # 關鍵詞匹配、5min window、每日 cap
  notify/telegram_bot.py     # python-telegram-bot，指令 + 推送
  store/db.py                # SQLite via aiosqlite

scripts/
  test_telegram.py   # 驗證 A
  test_ingest.py     # 驗證 B（本機抓 30 秒音訊）
  test_aai.py        # 驗證 C（WAV → AAI 轉錄）
  export_cookies.md  # 如何匯出 X cookies

deploy/
  mts-monitor.service # systemd unit
  env.example         # 所有 env 變數範本
  bootstrap.sh        # VPS 一鍵初始化
```

## v1 / v2 Roadmap

完整規劃在 `~/.claude/plans/monitor-in-situation-mts-x-live-stream-replicated-beacon.md`。

**v1（MVP 穩定跑 2 週後啟動，約 1–2 週）**
- 拆 4 個 systemd service + Redis Streams 事件匯流排
- LLM judge（Claude Haiku 4.5）補充關鍵詞 gate：判 `{is_moment, reason, score}`，score > 0.6 才推
- 音訊情緒/音量峰值偵測（RMS + laughter detection via `pyAudioAnalysis`）
- Polymarket WebSocket watcher（賠率 > 3% 跳動觸發 `market.odds_jump`）
- AAI → Groq whisper-large-v3-turbo → Deepgram 三層 fallback
- Cookies 自動刷新（Playwright headless 每 6 小時重抓）
- SQLite → Postgres + pgvector

**v2（約 2–3 週）**
- X 引用 watcher（`twikit` 或 X API v2 監聽 MTS hosts 被 @ 的熱門推文）
- AlphaSignal RSS 同步
- Correlator：跨 topic 時間軸 join（utterance 前後 30 秒內有 odds_jump → moment score × 1.5）
- Notion 整合：每日 digest 寫入指定 database

## 常見狀況

**yt-dlp 一直回 401/403** → cookies 過期了，重新匯出 `cookies.txt`。v1 會自動化這件事。

**AAI 連線斷** → v0 做指數 backoff 重連，斷線期間的音訊會漏。v1 加上 ring buffer + 批次補跑。

**轉錄品質差（背景音樂、多人重疊）** → ffmpeg 已經加了 highpass/lowpass 濾波；`AAI_WORD_BOOST` 可以加入節目常見詞降低誤判。

**推送太吵** → 調高 `WINDOW_SECONDS`、降 `DAILY_PUSH_CAP`、縮 `KEYWORDS`，或 `/pause` 臨時關。

**推送太少** → 把 `WINDOW_SECONDS` 降到 60、加更多 `KEYWORDS`，觀察 1–2 天再決定。
