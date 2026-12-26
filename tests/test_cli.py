"""Tests for CLI argument parsing, output formatting, and --json contract."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from mail_cli.cli import main
from mail_cli.config import ConfigStore
from mail_cli.models import (
    AccountConfig,
    AttachmentInfo,
    EmailAddress,
    FolderInfo,
    MessageDetail,
    MessageSummary,
)
from mail_cli.providers.base import MailProvider


class FakeProvider(MailProvider):
    """Deterministic in-memory provider for CLI contract tests."""

    def __init__(self, account: AccountConfig, store: ConfigStore) -> None:
        super().__init__(account)
        self.store = store

    def check_connection(self) -> dict[str, Any]:
        return {"provider": self.account.provider, "email": self.account.email, "ok": True}

    def list_folders(self) -> list[FolderInfo]:
        return [
            FolderInfo(id="INBOX", name="INBOX", display_name="INBOX", total_count=12, unread_count=2),
            FolderInfo(id="Sent", name="Sent", display_name="已发送", total_count=5, unread_count=0),
        ]

    def list_messages(
        self,
        *,
        folder: str = "INBOX",
        unread: bool = False,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[MessageSummary]:
        items = [
            MessageSummary(
                id=f"{folder}:101",
                account=self.account.name,
                folder=folder,
                subject="课程通知：实验截止时间",
                sender=EmailAddress(address="teacher@example.edu", name="张老师"),
                to=[EmailAddress(address=self.account.email)],
                date="2026-12-25T08:00:00+00:00",
                is_read=False,
                has_attachments=True,
                snippet="请在下周五前提交实验报告。",
            ),
            MessageSummary(
                id=f"{folder}:100",
                account=self.account.name,
                folder=folder,
                subject="Weekly Digest",
                sender=EmailAddress(address="news@example.org", name="Digest"),
                to=[EmailAddress(address=self.account.email)],
                date="2026-12-20T08:00:00+00:00",
                is_read=True,
                has_attachments=False,
                snippet="Highlights from this week.",
            ),
        ]
        if unread:
            items = [m for m in items if not m.is_read]
        return items[:limit]

    def search_messages(
        self,
        query: str,
        *,
        folder: str | None = None,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[MessageSummary]:
        return [
            m
            for m in self.list_messages(folder=folder or "INBOX", since=since, limit=limit)
            if query.lower() in m.subject.lower() or query.lower() in m.snippet.lower()
        ]

    def read_message(self, message_id: str, *, folder: str = "INBOX") -> MessageDetail:
        return MessageDetail(
            id=message_id,
            account=self.account.name,
            folder=folder,
            subject="课程通知：实验截止时间",
            sender=EmailAddress(address="teacher@example.edu", name="张老师"),
            to=[EmailAddress(address=self.account.email)],
            date="2026-12-25T08:00:00+00:00",
            is_read=False,
            body_text="请在下周五前提交实验报告。",
            body_markdown="# 通知\n\n请在下周五前提交[实验报告](https://example.edu/lab)。",
            attachments=[
                AttachmentInfo(
                    id="part-1",
                    filename="实验说明.pdf",
                    content_type="application/pdf",
                    size=2048,
                )
            ],
        )

    def list_attachments(self, message_id: str, *, folder: str = "INBOX") -> list[AttachmentInfo]:
        return self.read_message(message_id, folder=folder).attachments

    def download_attachments(
        self, message_id: str, save_dir: Path, *, folder: str = "INBOX"
    ) -> list[dict[str, Any]]:
        save_dir.mkdir(parents=True, exist_ok=True)
        out = save_dir / "实验说明.pdf"
        out.write_bytes(b"%PDF-1.4\n")
        return [
            {
                "id": "part-1",
                "filename": "实验说明.pdf",
                "content_type": "application/pdf",
                "size": 9,
                "saved_path": str(out),
            }
        ]


def _factory(account: AccountConfig, store: ConfigStore) -> MailProvider:
    return FakeProvider(account, store)


def test_account_lifecycle_and_json_contract(tmp_path: Path, capsys) -> None:
    cfg = tmp_path / "cfg"

    rc = main(
        [
            "--config-dir",
            str(cfg),
            "account",
            "add",
            "box163",
            "--provider",
            "imap",
            "--preset",
            "163",
            "--email",
            "alice@example.com",
            "--json",
        ],
        provider_factory=_factory,
    )
    assert rc == 0
    added = json.loads(capsys.readouterr().out)
    assert added["status"] == "added"
    assert added["account"]["imap_host"] == "imap.163.com"
    assert added["account"]["imap_send_id"] is True
    assert added["account"]["default"] is True

    rc = main(["--config-dir", str(cfg), "account", "list", "--json"], provider_factory=_factory)
    assert rc == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["count"] == 1
    assert listed["accounts"][0]["name"] == "box163"

    rc = main(["--config-dir", str(cfg), "account", "remove", "box163", "--json"], provider_factory=_factory)
    assert rc == 0
    removed = json.loads(capsys.readouterr().out)
    assert removed["status"] == "removed"


def test_folders_list_search_read_attachments_json(tmp_path: Path, capsys, monkeypatch) -> None:
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("TEST_IMAP_SECRET", "placeholder-app-password")

    assert (
        main(
            [
                "--config-dir",
                str(cfg),
                "account",
                "add",
                "demo",
                "--provider",
                "imap",
                "--preset",
                "gmail",
                "--email",
                "alice@example.com",
                "--password-env",
                "TEST_IMAP_SECRET",
            ],
            provider_factory=_factory,
        )
        == 0
    )
    capsys.readouterr()

    # doctor
    assert main(["--config-dir", str(cfg), "doctor", "--json"], provider_factory=_factory) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert doc["accounts"][0]["status"] == "connected"

    # folders
    assert main(["--config-dir", str(cfg), "folders", "--json"], provider_factory=_factory) == 0
    folders = json.loads(capsys.readouterr().out)
    assert len(folders["folders"]) == 2
    assert folders["folders"][1]["display_name"] == "已发送"

    # list unread
    assert (
        main(
            ["--config-dir", str(cfg), "list", "--unread", "--since", "7d", "--limit", "10", "--json"],
            provider_factory=_factory,
        )
        == 0
    )
    listed = json.loads(capsys.readouterr().out)
    assert listed["count"] == 1
    assert listed["messages"][0]["id"] == "INBOX:101"

    # search
    assert main(["--config-dir", str(cfg), "search", "实验", "--json"], provider_factory=_factory) == 0
    searched = json.loads(capsys.readouterr().out)
    assert searched["count"] == 1
    assert searched["query"] == "实验"

    # read markdown
    assert (
        main(
            ["--config-dir", str(cfg), "read", "INBOX:101", "--body-format", "markdown", "--json"],
            provider_factory=_factory,
        )
        == 0
    )
    detail = json.loads(capsys.readouterr().out)
    assert detail["body_format"] == "markdown"
    assert "[实验报告](https://example.edu/lab)" in detail["body"]

    # attachments list & save
    assert main(["--config-dir", str(cfg), "attachments", "INBOX:101", "--json"], provider_factory=_factory) == 0
    atts = json.loads(capsys.readouterr().out)
    assert atts["count"] == 1

    out_dir = tmp_path / "dl"
    assert (
        main(
            ["--config-dir", str(cfg), "attachments", "INBOX:101", "--save-dir", str(out_dir), "--json"],
            provider_factory=_factory,
        )
        == 0
    )
    saved = json.loads(capsys.readouterr().out)
    assert len(saved["saved"]) == 1
    assert (out_dir / "实验说明.pdf").exists()


def test_human_readable_output_and_error_json(tmp_path: Path, capsys) -> None:
    cfg = tmp_path / "cfg"
    # Doctor on fresh config dir should succeed
    rc = main(["--config-dir", str(cfg), "doctor"], provider_factory=_factory)
    assert rc == 0
    out = capsys.readouterr().out
    assert "doctor (OK)" in out

    # Missing account in --json mode emits structured JSON error to stderr
    rc = main(["--config-dir", str(cfg), "list", "--json"], provider_factory=_factory)
    assert rc == 1
    err = json.loads(capsys.readouterr().err)
    assert err["error"]["code"] == "NOT_FOUND"
