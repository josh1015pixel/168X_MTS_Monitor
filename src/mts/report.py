"""Render a broadcast session's transcript to Markdown."""
from __future__ import annotations

from datetime import datetime
from typing import Iterable


def _parse_iso(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _fmt_clock(iso: str) -> str:
    dt = _parse_iso(iso)
    return dt.strftime("%H:%M:%S") if dt else iso


def _fmt_datetime(iso: str) -> str:
    dt = _parse_iso(iso)
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC") if dt else iso


def _fmt_duration(start_iso: str, end_iso: str) -> str:
    s = _parse_iso(start_iso)
    e = _parse_iso(end_iso)
    if not (s and e):
        return "?"
    secs = int((e - s).total_seconds())
    if secs < 0:
        secs = 0
    h, rem = divmod(secs, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m}m {sec}s"
    if m:
        return f"{m}m {sec}s"
    return f"{sec}s"


def _escape_md_cell(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def render_markdown(
    *,
    broadcast_id: str,
    broadcast_url: str,
    started_iso: str,
    ended_iso: str,
    utterances: Iterable,
    matches: Iterable,
) -> str:
    utts = list(utterances)
    mlist = list(matches)

    out: list[str] = [
        "# MTS Transcript",
        "",
        f"**Broadcast:** `{broadcast_id}`  ",
        f"**URL:** {broadcast_url}  ",
        f"**Started:** {_fmt_datetime(started_iso)}  ",
        f"**Ended:** {_fmt_datetime(ended_iso)}  ",
        f"**Duration:** {_fmt_duration(started_iso, ended_iso)}  ",
        f"**Utterances:** {len(utts)}  ",
        f"**Matches pushed:** {len(mlist)}",
        "",
        "---",
        "",
    ]

    if mlist:
        out += [
            "## Keyword matches",
            "",
            "| Time | Match | Excerpt |",
            "|---|---|---|",
        ]
        for m in mlist:
            t = _fmt_clock(m["pushed_at"])
            kw = str(m["keywords"])
            excerpt = _escape_md_cell((m["utt_text"] or "")[:140])
            out.append(f"| {t} | `{kw}` | {excerpt} |")
        out += ["", "---", ""]

    out += ["## Full transcript", ""]

    if not utts:
        out.append("_(no utterances captured)_")
        return "\n".join(out) + "\n"

    for u in utts:
        t = _fmt_clock(u["created_at"])
        text = u["text"] or ""
        conf = u["confidence"]
        suffix = f" *(conf {conf:.2f})*" if isinstance(conf, (int, float)) else ""
        out.append(f"**{t}**{suffix} {text}")
        out.append("")

    return "\n".join(out) + "\n"
