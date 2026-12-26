"""Abstract read-only interface implemented by every mail provider."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any

from mail_cli.models import (
    AccountConfig,
    AttachmentInfo,
    FolderInfo,
    MessageDetail,
    MessageSummary,
)


class MailProvider(ABC):
    """Unified read-only mailbox provider contract."""

    def __init__(self, account: AccountConfig) -> None:
        self.account = account

    @abstractmethod
    def check_connection(self) -> dict[str, Any]:
        """Verify credentials and remote connectivity without mutating mailbox state."""

    @abstractmethod
    def list_folders(self) -> list[FolderInfo]:
        """Return available mailbox folders."""

    @abstractmethod
    def list_messages(
        self,
        *,
        folder: str = "INBOX",
        unread: bool = False,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[MessageSummary]:
        """List messages in a folder, newest first."""

    @abstractmethod
    def search_messages(
        self,
        query: str,
        *,
        folder: str | None = None,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[MessageSummary]:
        """Search messages matching query text."""

    @abstractmethod
    def read_message(
        self,
        message_id: str,
        *,
        folder: str = "INBOX",
    ) -> MessageDetail:
        """Read full content and attachment metadata of one message without marking it read."""

    @abstractmethod
    def list_attachments(
        self,
        message_id: str,
        *,
        folder: str = "INBOX",
    ) -> list[AttachmentInfo]:
        """Return attachment metadata for one message."""

    @abstractmethod
    def download_attachments(
        self,
        message_id: str,
        save_dir: Path,
        *,
        folder: str = "INBOX",
    ) -> list[dict[str, Any]]:
        """Download non-inline attachments of one message into save_dir."""
