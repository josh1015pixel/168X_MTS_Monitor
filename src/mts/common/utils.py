"""Small utilities shared across modules."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional


_BROADCAST_ID_RE = re.compile(
    r"^https?://(?:x|twitter)\.com/i/broadcasts/([A-Za-z0-9]+)"
)


def broadcast_id_from_url(url: str) -> Optional[str]:
    m = _BROADCAST_ID_RE.match(url)
    return m.group(1) if m else None


def update_env_var(key: str, value: str, env_path: Path) -> None:
    """Update or append KEY=value in a dotenv file, preserving other lines.

    Raises FileNotFoundError if env_path does not exist.
    """
    if not env_path.exists():
        raise FileNotFoundError(env_path)

    content = env_path.read_text()
    lines = content.splitlines()
    pattern = re.compile(rf"^{re.escape(key)}=")
    replaced = False
    for i, line in enumerate(lines):
        if pattern.match(line):
            lines[i] = f"{key}={value}"
            replaced = True
            break
    if not replaced:
        lines.append(f"{key}={value}")

    trailing_newline = content.endswith("\n") if content else True
    text = "\n".join(lines)
    if trailing_newline:
        text += "\n"
    env_path.write_text(text)
