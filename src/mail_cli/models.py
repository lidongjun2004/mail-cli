"""Unified data models shared across mail providers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class AccountConfig:
    """Non-secret account metadata stored in ~/.config/mail-cli/accounts.json."""

    name: str
    provider: str  # "msgraph" | "imap"
    email: str
    default: bool = False
    preset: str | None = None
    # IMAP fields
    imap_host: str | None = None
    imap_port: int = 993
    imap_use_ssl: bool = True
    imap_send_id: bool = False
    # Microsoft Graph fields
    msgraph_client_id: str | None = None
    msgraph_tenant: str = "common"
    msgraph_scopes: list[str] = field(
        default_factory=lambda: ["offline_access", "Mail.Read", "User.Read"]
    )
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AccountConfig:
        scopes = data.get("msgraph_scopes")
        if not isinstance(scopes, list) or not scopes:
            scopes = ["offline_access", "Mail.Read", "User.Read"]
        return cls(
            name=str(data["name"]),
            provider=str(data["provider"]),
            email=str(data["email"]),
            default=bool(data.get("default", False)),
            preset=data.get("preset"),
            imap_host=data.get("imap_host"),
            imap_port=int(data.get("imap_port", 993)),
            imap_use_ssl=bool(data.get("imap_use_ssl", True)),
            imap_send_id=bool(data.get("imap_send_id", False)),
            msgraph_client_id=data.get("msgraph_client_id"),
            msgraph_tenant=str(data.get("msgraph_tenant", "common")),
            msgraph_scopes=[str(s) for s in scopes],
            created_at=str(data.get("created_at", "")),
        )


@dataclass(slots=True)
class EmailAddress:
    """Normalized email address entry."""

    address: str
    name: str = ""

    def format(self) -> str:
        if self.name and self.address:
            return f"{self.name} <{self.address}>"
        return self.address or self.name

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "address": self.address}


@dataclass(slots=True)
class FolderInfo:
    """Unified mail folder representation."""

    id: str
    name: str
    display_name: str
    total_count: int | None = None
    unread_count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AttachmentInfo:
    """Unified attachment metadata."""

    id: str
    filename: str
    content_type: str
    size: int
    is_inline: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MessageSummary:
    """Compact message item returned by list and search."""

    id: str
    account: str
    folder: str
    subject: str
    sender: EmailAddress
    to: list[EmailAddress] = field(default_factory=list)
    date: str = ""
    is_read: bool = True
    has_attachments: bool = False
    snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "account": self.account,
            "folder": self.folder,
            "subject": self.subject,
            "sender": self.sender.to_dict(),
            "to": [addr.to_dict() for addr in self.to],
            "date": self.date,
            "is_read": self.is_read,
            "has_attachments": self.has_attachments,
            "snippet": self.snippet,
        }


@dataclass(slots=True)
class MessageDetail:
    """Full message representation returned by read."""

    id: str
    account: str
    folder: str
    subject: str
    sender: EmailAddress
    to: list[EmailAddress] = field(default_factory=list)
    cc: list[EmailAddress] = field(default_factory=list)
    reply_to: list[EmailAddress] = field(default_factory=list)
    date: str = ""
    is_read: bool = True
    message_id_header: str = ""
    body_text: str = ""
    body_markdown: str = ""
    body_html: str = ""
    attachments: list[AttachmentInfo] = field(default_factory=list)

    def to_dict(self, *, body_format: str = "text") -> dict[str, Any]:
        body = self.body_markdown if body_format == "markdown" else self.body_text
        return {
            "id": self.id,
            "account": self.account,
            "folder": self.folder,
            "subject": self.subject,
            "sender": self.sender.to_dict(),
            "to": [addr.to_dict() for addr in self.to],
            "cc": [addr.to_dict() for addr in self.cc],
            "reply_to": [addr.to_dict() for addr in self.reply_to],
            "date": self.date,
            "is_read": self.is_read,
            "message_id_header": self.message_id_header,
            "body_format": body_format,
            "body": body,
            "attachments": [att.to_dict() for att in self.attachments],
        }
