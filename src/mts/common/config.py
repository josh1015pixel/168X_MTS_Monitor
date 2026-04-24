"""Runtime configuration loaded from environment variables or .env file."""
from __future__ import annotations

import shutil
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _resolve_ffmpeg(hint: str) -> str:
    """Pick ffmpeg: explicit path > system ffmpeg > bundled imageio-ffmpeg."""
    if hint and hint != "ffmpeg":
        return hint
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return hint or "ffmpeg"


def _resolve_ytdlp(hint: str) -> str:
    """Pick yt-dlp: explicit path > system yt-dlp > yt-dlp inside venv."""
    if hint and hint != "yt-dlp":
        return hint
    system = shutil.which("yt-dlp")
    if system:
        return system
    return hint or "yt-dlp"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    mts_broadcast_url: str = "https://x.com/MTSlive"
    cookies_path: Path = Path("/etc/mts/cookies.txt")
    ytdlp_path: str = "yt-dlp"
    ffmpeg_path: str = "ffmpeg"

    aai_api_key: str
    aai_endpoint: str = "wss://streaming.assemblyai.com/v3/ws"
    aai_sample_rate: int = 16000
    aai_speech_model: str = "u3-rt-pro"
    aai_end_of_turn_confidence: float = 0.7
    aai_word_boost_csv: str = Field(
        default=(
            "Polymarket,Kalshi,a16z,MTS,prediction market,odds,gong,Randemonium"
        ),
        validation_alias="AAI_WORD_BOOST",
    )

    telegram_bot_token: str
    telegram_chat_id: str

    keywords_csv: str = Field(
        default=(
            "polymarket,odds,gong,breaking,just saw,holy,wait what,no way,"
            "look at this,flipping to,just hit"
        ),
        validation_alias="KEYWORDS",
    )
    daily_push_cap: int = 40
    window_seconds: int = 300
    min_confidence: float = 0.5

    audio_dir: Path = Path("/var/lib/mts/audio")
    sqlite_path: Path = Path("/var/lib/mts/mts.db")
    audio_retention_hours: int = 2
    write_audio_ring_buffer: bool = True

    log_level: str = "INFO"
    live_poll_seconds: int = 60
    dormant_poll_seconds: int = 300
    ingest_failure_threshold: int = 10

    url_resolver_enabled: bool = True
    url_resolver_username: str = "MTSlive"
    url_resolver_cooldown_seconds: int = 300
    url_resolver_selector_timeout_ms: int = 15000
    url_resolver_trigger_after_failures: int = 2

    @field_validator("ffmpeg_path", mode="after")
    @classmethod
    def _fix_ffmpeg(cls, v: str) -> str:
        return _resolve_ffmpeg(v)

    @field_validator("ytdlp_path", mode="after")
    @classmethod
    def _fix_ytdlp(cls, v: str) -> str:
        return _resolve_ytdlp(v)

    @property
    def keywords(self) -> list[str]:
        return [s.strip() for s in self.keywords_csv.split(",") if s.strip()]

    @property
    def aai_word_boost(self) -> list[str]:
        return [s.strip() for s in self.aai_word_boost_csv.split(",") if s.strip()]


def load_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
