"""MTS Monitor — 24/7 X Live transcription + moment detection."""

__all__ = ["main"]


def main() -> None:
    from mts.__main__ import run

    run()
