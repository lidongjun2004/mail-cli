"""Mocked tests for standard IMAP SSL provider (163/BUAA ID, diagnostics, read-only, attachments)."""

from __future__ import annotations

import imaplib
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest

from mail_cli.config import ConfigStore
from mail_cli.errors import AuthError
from mail_cli.mime_utils import encode_imap_utf7
from mail_cli.models import AccountConfig
from mail_cli.providers.imap_provider import ImapProvider, sanitize_imap_secret


def _make_sample_email(subject: str, body: str, *, attachment_name: str | None = None) -> bytes:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = "Alice <alice@example.com>"
    msg["To"] = "Bob <bob@example.com>"
    msg["Date"] = "Fri, 25 Dec 2026 10:00:00 +0800"
    msg["Message-ID"] = "<msg-001@example.com>"
    msg.set_content(body, subtype="plain", charset="utf-8")
    if attachment_name:
        msg.add_attachment(
            b"sample-attachment-bytes",
            maintype="application",
            subtype="pdf",
            filename=attachment_name,
        )
    return msg.as_bytes()


class FakeImapClient:
    """In-memory mock matching imaplib.IMAP4_SSL interface."""

    def __init__(
        self,
        messages: dict[str, tuple[bytes, bytes]],
        *,
        login_error: Exception | None = None,
        select_error_bytes: bytes | None = None,
    ) -> None:
        self.messages = messages  # uid -> (flags_bytes, raw_email_bytes)
        self.login_error = login_error
        self.select_error_bytes = select_error_bytes
        self.logged_in = False
        self.id_commands: list[str] = []
        self.select_calls: list[tuple[str, bool]] = []
        self.fetch_queries: list[str] = []
        self.reject_utf8_search = False

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        if self.login_error is not None:
            raise self.login_error
        password.encode("ascii")
        assert user == "alice@example.com"
        assert password == "placeholder-auth-code"
        self.logged_in = True
        return "OK", [b"LOGIN completed"]

    def _simple_command(self, name: str, *args: str) -> tuple[str, list[bytes]]:
        if name == "ID":
            self.id_commands.append(" ".join(args))
            return "OK", [b"ID completed"]
        return "OK", []

    def noop(self) -> tuple[str, list[bytes]]:
        return "OK", [b"NOOP completed"]

    def list(self) -> tuple[str, list[bytes]]:
        sent_utf7 = encode_imap_utf7("已发送").encode("ascii")
        return "OK", [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Sent) "/" "' + sent_utf7 + b'"',
        ]

    def status(self, mailbox: str, query: str) -> tuple[str, list[bytes]]:
        del query
        if "INBOX" in mailbox:
            return "OK", [b'"INBOX" (MESSAGES 2 UNSEEN 1)']
        return "OK", [b'"Sent" (MESSAGES 5 UNSEEN 0)']

    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> tuple[str, list[bytes]]:
        self.select_calls.append((mailbox, readonly))
        if self.select_error_bytes is not None:
            return "NO", [self.select_error_bytes]
        return "OK", [str(len(self.messages)).encode("ascii")]

    def uid(self, command: str, *args: Any) -> tuple[str, list[Any]]:
        cmd = command.lower()
        if cmd == "search":
            charset = args[0]
            criteria = args[1:]
            if charset == "UTF-8" and self.reject_utf8_search:
                raise RuntimeError("BAD CHARSET not supported")
            if "UNSEEN" in criteria:
                uids = [u for u, (fl, _) in self.messages.items() if b"\\Seen" not in fl]
            else:
                uids = list(self.messages.keys())
            return "OK", [" ".join(uids).encode("ascii")]

        if cmd == "fetch":
            uid_set = str(args[0])
            query = str(args[1])
            self.fetch_queries.append(query)
            requested = [u.strip() for u in uid_set.split(",") if u.strip()]
            out: list[Any] = []
            for uid in requested:
                if uid in self.messages:
                    flags, raw = self.messages[uid]
                    meta = f"1 (UID {uid} FLAGS ({flags.decode('ascii')}) BODY[] {{{len(raw)}}})".encode("ascii")
                    out.append((meta, raw))
                    out.append(b")")
            return "OK", out

        return "NO", []

    def logout(self) -> tuple[str, list[bytes]]:
        return "BYE", [b"LOGOUT"]


def _setup_imap_provider(
    tmp_path: Path,
    fake_client: FakeImapClient,
    *,
    preset: str = "163",
    save_creds: bool = True,
) -> ImapProvider:
    store = ConfigStore(config_dir=tmp_path / "cfg")
    host = "mail.buaa.edu.cn" if preset == "buaa" else "imap.163.com"
    acc = AccountConfig(
        name=preset,
        provider="imap",
        email="alice@example.com",
        preset=preset,
        imap_host=host,
        imap_port=993,
        imap_send_id=(preset in {"163", "126", "buaa"}),
    )
    store.add_account(acc)
    if save_creds:
        store.save_credentials(preset, {"username": "alice@example.com", "password": "placeholder-auth-code"})
    return ImapProvider(acc, store, imap_factory=lambda *_: fake_client)


def test_imap_163_id_readonly_and_folders(tmp_path: Path) -> None:
    fake = FakeImapClient(
        {
            "10": (b"\\Seen", _make_sample_email("旧邮件", "正文一")),
            "11": (b"", _make_sample_email("最新周报", "请查收附件", attachment_name="周报.pdf")),
        }
    )
    provider = _setup_imap_provider(tmp_path, fake, preset="163")

    conn = provider.check_connection()
    assert conn["host"] == "imap.163.com"
    assert len(fake.id_commands) == 2
    assert '"name" "mail-cli"' in fake.id_commands[0]
    assert all(readonly is True for _, readonly in fake.select_calls)

    folders = provider.list_folders()
    names = [f.display_name for f in folders]
    assert names == ["INBOX", "已发送"]
    assert folders[0].total_count == 2
    assert folders[0].unread_count == 1


def test_imap_check_connection_override_does_not_require_saved_creds(tmp_path: Path) -> None:
    fake = FakeImapClient({})
    provider = _setup_imap_provider(tmp_path, fake, preset="buaa", save_creds=False)
    conn = provider.check_connection(credentials_override=("alice@example.com", "placeholder-auth-code"))
    assert conn["host"] == "mail.buaa.edu.cn"
    assert len(fake.id_commands) == 2


def test_imap_error_diagnostics_coremail_unsafe_and_non_ascii(tmp_path: Path) -> None:
    # 1. Coremail LOGIN Login error or password error -> decoded without b'...' + BUAA 2-step guide
    fake_coremail = FakeImapClient(
        {},
        login_error=imaplib.IMAP4.error(b"LOGIN Login error or password error"),
    )
    buaa_provider = _setup_imap_provider(tmp_path / "buaa", fake_coremail, preset="buaa")
    with pytest.raises(AuthError) as exc_info:
        buaa_provider.check_connection()
    msg = str(exc_info.value)
    assert "b'" not in msg
    assert "LOGIN Login error or password error" in msg
    assert "北航邮箱客户端专用密码" in msg
    assert "--open-web" in msg

    # 2. NetEase Unsafe Login on SELECT -> RFC 2971 / risk control diagnosis
    fake_unsafe = FakeImapClient(
        {},
        select_error_bytes=b"SELECT Unsafe Login. Please contact kefu@188.com for help",
    )
    netease_provider = _setup_imap_provider(tmp_path / "163", fake_unsafe, preset="163")
    with pytest.raises(AuthError) as unsafe_exc:
        netease_provider.check_connection()
    assert "网易安全策略拦截" in str(unsafe_exc.value)

    # 3. Non-ASCII password -> clean AuthError instead of UnicodeEncodeError
    fake_ok = FakeImapClient({})
    provider_ascii = _setup_imap_provider(tmp_path / "ascii", fake_ok, preset="163", save_creds=False)
    with pytest.raises(AuthError) as ascii_exc:
        provider_ascii.check_connection(credentials_override=("alice@example.com", "密码中文123"))
    assert "非 ASCII" in str(ascii_exc.value)


def test_sanitize_imap_secret() -> None:
    assert sanitize_imap_secret("  ab\u200bcd\r\n ") == "abcd"
    assert sanitize_imap_secret("abcd efgh ijkl mnop", strip_internal_spaces=True) == "abcdefghijklmnop"
    assert sanitize_imap_secret("keep space inside", strip_internal_spaces=False) == "keep space inside"


def test_imap_list_read_peek_and_attachments(tmp_path: Path) -> None:
    fake = FakeImapClient(
        {
            "10": (b"\\Seen", _make_sample_email("旧邮件", "正文一")),
            "11": (b"", _make_sample_email("最新周报", "请查收附件", attachment_name="../恶意路径/周报.pdf")),
        }
    )
    provider = _setup_imap_provider(tmp_path, fake)

    unread = provider.list_messages(folder="INBOX", unread=True, limit=10)
    assert len(unread) == 1
    assert unread[0].id == "INBOX:11"
    assert unread[0].is_read is False
    assert unread[0].has_attachments is True

    detail = provider.read_message("INBOX:11")
    assert detail.subject == "最新周报"
    assert "请查收附件" in detail.body_text
    assert detail.attachments[0].filename == "周报.pdf"
    # Verify BODY.PEEK[] is always used so unread messages stay unread
    assert all("BODY.PEEK[]" in q for q in fake.fetch_queries)

    download_dir = tmp_path / "attachments"
    saved = provider.download_attachments("INBOX:11", download_dir)
    assert len(saved) == 1
    saved_path = Path(saved[0]["saved_path"])
    assert saved_path.parent == download_dir
    assert saved_path.name == "周报.pdf"
    assert saved_path.read_bytes() == b"sample-attachment-bytes"


def test_imap_chinese_search_fallback_when_charset_rejected(tmp_path: Path) -> None:
    fake = FakeImapClient(
        {
            "1": (b"\\Seen", _make_sample_email("算法工程师面试邀请", "下周二上午十点")),
            "2": (b"\\Seen", _make_sample_email("水电账单", "本月账单已出")),
        }
    )
    fake.reject_utf8_search = True
    provider = _setup_imap_provider(tmp_path, fake)

    matches = provider.search_messages(
        "面试",
        folder="INBOX",
        since=datetime(2026, 12, 1, tzinfo=UTC),
        limit=10,
    )
    assert len(matches) == 1
    assert matches[0].id == "INBOX:1"
