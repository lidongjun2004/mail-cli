"""Tests for --since duration parsing, size formatting, and terminal table rendering."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mail_cli.formatting import format_size, parse_since, render_table


def test_parse_since_relative_and_iso() -> None:
    anchor = datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)

    assert parse_since("24h", now=anchor) == datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
    assert parse_since("7d", now=anchor) == datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
    assert parse_since("2w", now=anchor) == datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)
    assert parse_since("2026-12-01", now=anchor) == datetime(2026, 12, 1, 0, 0, 0, tzinfo=UTC)
    assert parse_since("2026-12-01T08:30:00Z", now=anchor) == datetime(
        2026, 12, 1, 8, 30, 0, tzinfo=UTC
    )

    for bad in ("", "0d", "not-a-date"):
        with pytest.raises(ValueError):
            parse_since(bad, now=anchor)


def test_format_size_and_render_table_cjk() -> None:
    assert format_size(512) == "512 B"
    assert format_size(2048) == "2.0 KB"
    assert format_size(3 * 1024 * 1024) == "3.0 MB"

    table = render_table(["ID", "标题"], [["1", "测试中文宽度对齐与截断效果"]], max_widths=[6, 12])
    lines = table.splitlines()
    assert len(lines) == 3
    assert "…" in lines[2]
