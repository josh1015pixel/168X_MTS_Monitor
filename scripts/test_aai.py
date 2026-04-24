"""Send a WAV file to AssemblyAI Universal Streaming v3 and print turns.

Usage:
    uv run python scripts/test_aai.py path/to/file.wav

Input must be mono 16-bit PCM at 16kHz. Convert first if needed:
    ffmpeg -i input.anything -ac 1 -ar 16000 -sample_fmt s16 input_pcm.wav
"""
from __future__ import annotations

import asyncio
import json
import sys
import wave
from urllib.parse import urlencode

import os

import websockets
from dotenv import load_dotenv


async def stream_wav(wav_path: str) -> None:
    load_dotenv()
    aai_api_key = os.getenv("AAI_API_KEY", "").strip()
    aai_endpoint = os.getenv(
        "AAI_ENDPOINT", "wss://streaming.assemblyai.com/v3/ws"
    )
    expected_sr = int(os.getenv("AAI_SAMPLE_RATE", "16000"))
    speech_model = os.getenv("AAI_SPEECH_MODEL", "u3-rt-pro")
    end_of_turn_conf = os.getenv("AAI_END_OF_TURN_CONFIDENCE", "0.7")

    if not aai_api_key or aai_api_key == "your_aai_api_key_here":
        print("Error: AAI_API_KEY not set. Edit .env and set AAI_API_KEY=...")
        sys.exit(1)

    with wave.open(wav_path, "rb") as wf:
        channels = wf.getnchannels()
        sample_rate = wf.getframerate()
        sampwidth = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())

    if channels != 1 or sampwidth != 2:
        print(
            f"Error: input must be mono 16-bit PCM. Got {channels}ch "
            f"{sampwidth * 8}-bit."
        )
        print(f"Fix: ffmpeg -i {wav_path} -ac 1 -ar 16000 -sample_fmt s16 pcm.wav")
        sys.exit(1)
    if sample_rate != expected_sr:
        print(
            f"Error: sample rate {sample_rate} != expected {expected_sr}. "
            "Resample first."
        )
        sys.exit(1)

    params = urlencode(
        {
            "sample_rate": sample_rate,
            "encoding": "pcm_s16le",
            "speech_model": speech_model,
            "end_of_turn_confidence_threshold": end_of_turn_conf,
        }
    )
    url = f"{aai_endpoint}?{params}"
    headers = {"Authorization": aai_api_key}

    chunk_bytes = 1600  # 50ms @ 16kHz mono s16le

    print(f"Connecting: {aai_endpoint}")
    async with websockets.connect(
        url, additional_headers=headers, max_size=None, ping_interval=20
    ) as ws:
        done_sending = asyncio.Event()

        async def sender() -> None:
            for i in range(0, len(frames), chunk_bytes):
                await ws.send(frames[i : i + chunk_bytes])
                await asyncio.sleep(0.05)  # real-time pace
            done_sending.set()
            # Wait for trailing turns, then close
            await asyncio.sleep(3)
            await ws.close()

        async def receiver() -> None:
            async for raw in ws:
                if isinstance(raw, (bytes, bytearray)):
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                typ = msg.get("type") or msg.get("message_type") or ""
                if typ in ("Turn", "FinalTranscript"):
                    text = (msg.get("transcript") or msg.get("text") or "").strip()
                    is_formatted = msg.get("turn_is_formatted", True)
                    end_of_turn = msg.get("end_of_turn", True)
                    if text and is_formatted and end_of_turn:
                        conf = msg.get("confidence")
                        suffix = f" (conf {conf:.2f})" if isinstance(conf, (int, float)) else ""
                        print(f"[TURN]{suffix} {text}")
                elif typ in ("Begin", "SessionBegins"):
                    print(f"[session] {msg.get('session_id') or msg.get('id')}")
                elif typ in ("Termination", "SessionTerminated"):
                    print(f"[session ended] {msg}")
                    break
                elif typ in ("Error", "ErrorMessage"):
                    print(f"[ERROR] {msg}")

        try:
            await asyncio.gather(sender(), receiver())
        except websockets.exceptions.ConnectionClosed as e:
            print(f"Connection closed: code={e.code} reason={e.reason}")


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: test_aai.py path/to/file.wav")
        sys.exit(1)
    asyncio.run(stream_wav(sys.argv[1]))


if __name__ == "__main__":
    main()
