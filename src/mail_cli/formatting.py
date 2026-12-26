"""Time parsing, size formatting, and terminal table rendering helpers."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

_RELATIVE_RE = re.compile(r"^\s*(\d+)\s*([hdwm])\s*$", re.IGNORECASE)


def parse_since(value: str, *, now: datetime | None = None) -> datetime:
    """Parse a relative duration (e.g. 24h, 7d, 2w, 1m) or ISO-8601 date/time into UTC datetime."""
    text = value.strip()
    if not text:
        raise ValueError("Empty --since value")

    ref = now.astimezone(UTC) if now is not None else datetime.now(UTC)

    match = _RELATIVE_RE.match(text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2).lower()
        if amount <= 0:
            raise ValueError(f"--since duration must be positive: {value!r}")
        if unit == "h":
            return ref - timedelta(hours=amount)
        if unit == "d":
            return ref - timedelta(days=amount)
        if unit == "w":
            return ref - timedelta(weeks=amount)
        if unit == "m":
            return ref - timedelta(days=amount * 30)

    iso_candidate = text
    if iso_candidate.endswith("Z"):
        iso_candidate = iso_candidate[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(iso_candidate)
    except ValueError as exc:
        raise ValueError(
            f"Invalid --since value {value!r}. Use relative form like 7d/24h/2w or ISO date like 2026-01-15."
        ) from exc

    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def format_size(size: int) -> str:
    """Format byte count into human-readable string."""
    if size < 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} B"


def format_short_date(iso_str: str) -> str:
    """Format ISO-8601 timestamp into compact YYYY-MM-DD HH:MM."""
    if not iso_str:
        return ""
    candidate = iso_str[:-1] + "+00:00" if iso_str.endswith("Z") else iso_str
    try:
        dt = datetime.fromisoformat(candidate)
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso_str[:16]


def display_width(text: str) -> int:
    """Approximate terminal display width considering East Asian wide characters."""
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def truncate_display(text: str, max_width: int) -> str:
    """Truncate text to fit within max_width terminal cells."""
    clean = " ".join(text.split())
    if max_width <= 0:
        return ""
    if display_width(clean) <= max_width:
        return clean
    if max_width == 1:
        return "…"
    out: list[str] = []
    used = 0
    limit = max_width - 1
    for ch in clean:
        ch_w = 0 if unicodedata.combining(ch) else (2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
        if used + ch_w > limit:
            break
        out.append(ch)
        used += ch_w
    return "".join(out) + "…"


def pad_display(text: str, width: int) -> str:
    """Right-pad text to exact terminal display width."""
    pad = max(0, width - display_width(text))
    return text + (" " * pad)


def render_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    max_widths: Sequence[int | None] | None = None,
) -> str:
    """Render a clean plain-text table suitable for terminals."""
    col_count = len(headers)
    limits = list(max_widths) if max_widths is not None else [None] * col_count

    processed_rows: list[list[str]] = []
    widths = [display_width(h) for h in headers]

    for row in rows:
        cells: list[str] = []
        for idx in range(col_count):
            raw = str(row[idx]) if idx < len(row) else ""
            limit = limits[idx]
            cell = truncate_display(raw, limit) if limit is not None else " ".join(raw.split())
            widths[idx] = max(widths[idx], display_width(cell))
            cells.append(cell)
        processed_rows.append(cells)

    header_line = "  ".join(pad_display(headers[i], widths[i]) for i in range(col_count))
    sep_line = "  ".join("-" * widths[i] for i in range(col_count))
    body_lines = [
        "  ".join(pad_display(row[i], widths[i]) for i in range(col_count))
        for row in processed_rows
    ]
    return "\n".join([header_line, sep_line, *body_lines])
