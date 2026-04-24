"""Test the local yt-dlp + ffmpeg pipeline without sending to AAI.

Captures N seconds of PCM from the configured MTS stream and writes a WAV
file you can listen to. Uses the same command chain as the real ingestor.

Usage:
    uv run python scripts/test_ingest.py [seconds] [out.wav]
"""
from __future__ import annotations

import asyncio
import os
import shlex
import signal
import sys
import wave
from pathlib import Path

from mts.common.config import load_settings


async def capture(seconds: int, out_path: Path) -> None:
    s = load_settings()
    if not s.cookies_path.exists():
        print(f"Cookies file not found: {s.cookies_path}")
        print("Export cookies first — see scripts/export_cookies.md")
        sys.exit(1)

    yt_cmd = [
        s.ytdlp_path,
        "--cookies", str(s.cookies_path),
        "--ffmpeg-location", s.ffmpeg_path,
        "--no-live-from-start",
        "-f", "bv*+ba/b",
        "--hls-use-mpegts",
        "--no-part",
        "-o", "-",
        s.mts_broadcast_url,
    ]
    ff_cmd = [
        s.ffmpeg_path,
        "-loglevel", "error",
        "-i", "pipe:0",
        "-vn",
        "-ac", "1",
        "-ar", str(s.aai_sample_rate),
        "-af", "highpass=f=80,lowpass=f=8000",
        "-f", "s16le",
        "pipe:1",
    ]

    shell_cmd = (
        " ".join(shlex.quote(a) for a in yt_cmd)
        + " 2>/tmp/mts_ytdlp.err | "
        + " ".join(shlex.quote(a) for a in ff_cmd)
        + " 2>/tmp/mts_ffmpeg.err"
    )

    print(f"Capturing {seconds}s from {s.mts_broadcast_url} → {out_path}")
    proc = await asyncio.create_subprocess_shell(
        shell_cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    pgid = os.getpgid(proc.pid)

    collected = bytearray()
    bytes_target = seconds * s.aai_sample_rate * 2  # 16-bit mono

    async def reader() -> None:
        assert proc.stdout
        while len(collected) < bytes_target:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            collected.extend(chunk)

    try:
        await asyncio.wait_for(reader(), timeout=seconds + 45)
    except asyncio.TimeoutError:
        print("Timeout — check cookies, is_live status, or network")
    finally:
        if proc.returncode is None:
            try:
                os.killpg(pgid, signal.SIGTERM)
                await asyncio.wait_for(proc.wait(), timeout=5)
            except (asyncio.TimeoutError, ProcessLookupError):
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()

        for label, path in (("yt-dlp", "/tmp/mts_ytdlp.err"),
                            ("ffmpeg", "/tmp/mts_ffmpeg.err")):
            try:
                with open(path, "rb") as f:
                    err = f.read()
                if err:
                    preview = err.decode(errors="replace")[:600].strip()
                    if preview:
                        print(f"--- {label} stderr ---\n{preview}")
            except FileNotFoundError:
                pass

    if not collected:
        print("No PCM captured.")
        sys.exit(1)

    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(s.aai_sample_rate)
        wf.writeframes(bytes(collected[:bytes_target]))

    actual_secs = len(collected) / (s.aai_sample_rate * 2)
    print(f"Wrote {len(collected)} bytes ({actual_secs:.1f}s) to {out_path}")


def main() -> None:
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("mts_capture.wav")
    asyncio.run(capture(seconds, out_path))


if __name__ == "__main__":
    main()
