"""Read-only IMAP SSL provider supporting 163/126/Gmail/QQ/BUAA and custom servers."""

from __future__ import annotations

import imaplib
import re
import ssl
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mail_cli import __version__
from mail_cli.config import ConfigStore
from mail_cli.errors import AuthError, NotFoundError, ProviderError
from mail_cli.mime_utils import (
    decode_imap_utf7,
    encode_imap_utf7,
    make_snippet,
    parse_raw_email,
    resolve_unique_path,
)
from mail_cli.models import (
    AccountConfig,
    AttachmentInfo,
    FolderInfo,
    MessageDetail,
    MessageSummary,
)
from mail_cli.providers.base import MailProvider

# Register RFC 2971 IMAP ID command so imaplib allows sending it (required by NetEase 163/126).
if "ID" not in imaplib.Commands:
    imaplib.Commands["ID"] = ("NONAUTH", "AUTH", "SELECTED")

_LIST_LINE_RE = re.compile(
    rb'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:\\.|[^"])*"|NIL)\s+(?P<name>.+)$'
)
_UID_RE = re.compile(rb"\bUID\s+(\d+)\b", re.IGNORECASE)
_FLAGS_RE = re.compile(rb"FLAGS\s+\(([^)]*)\)", re.IGNORECASE)
_STATUS_RE = re.compile(rb"MESSAGES\s+(\d+)|UNSEEN\s+(\d+)", re.IGNORECASE)


def _quote_imap_mailbox(name: str) -> str:
    encoded = encode_imap_utf7(name)
    escaped = encoded.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _parse_list_line(raw_line: bytes) -> tuple[str, str] | None:
    match = _LIST_LINE_RE.match(raw_line.strip())
    if not match:
        return None
    raw_name = match.group("name").strip()
    if raw_name.startswith(b'"') and raw_name.endswith(b'"'):
        raw_name = raw_name[1:-1].replace(b'\\"', b'"').replace(b"\\\\", b"\\")
    wire_name = raw_name.decode("ascii", errors="replace")
    display = decode_imap_utf7(wire_name)
    return wire_name, display


def _split_message_id(message_id: str, default_folder: str) -> tuple[str, str]:
    """Split '<folder>:<uid>' into (folder, uid); fallback to (default_folder, uid)."""
    if ":" in message_id:
        folder_part, uid_part = message_id.rsplit(":", 1)
        if folder_part and uid_part.isdigit():
            return folder_part, uid_part
    if message_id.isdigit():
        return default_folder, message_id
    raise ProviderError(
        f"Invalid IMAP message ID {message_id!r}. Expected '<folder>:<uid>' or numeric UID."
    )


def _format_imap_date(dt: datetime) -> str:
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    utc_dt = dt.astimezone(UTC)
    return f"{utc_dt.day:02d}-{months[utc_dt.month - 1]}-{utc_dt.year}"


def _extract_fetch_records(fetch_data: list[Any]) -> list[tuple[bytes, bytes]]:
    """Pair IMAP FETCH metadata bytes with literal message payload bytes."""
    records: list[tuple[bytes, bytes]] = []
    for item in fetch_data:
        if isinstance(item, tuple) and len(item) >= 2:
            meta = item[0] if isinstance(item[0], bytes) else str(item[0]).encode("utf-8")
            body = item[1] if isinstance(item[1], bytes) else str(item[1]).encode("utf-8")
            records.append((meta, body))
    return records


def _parse_iso_to_utc(value: str) -> datetime | None:
    if not value:
        return None
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _default_imap_factory(host: str, port: int, use_ssl: bool, timeout: float) -> Any:
    if use_ssl:
        ctx = ssl.create_default_context()
        return imaplib.IMAP4_SSL(host=host, port=port, ssl_context=ctx, timeout=timeout)
    return imaplib.IMAP4(host=host, port=port, timeout=timeout)


ImapFactory = Callable[[str, int, bool, float], Any]


class ImapProvider(MailProvider):
    """Standard read-only IMAP SSL provider."""

    def __init__(
        self,
        account: AccountConfig,
        store: ConfigStore,
        *,
        imap_factory: ImapFactory | None = None,
        timeout: float = 30.0,
    ) -> None:
        super().__init__(account)
        self.store = store
        self._imap_factory = imap_factory or _default_imap_factory
        self.timeout = timeout

    def _get_credentials(self) -> tuple[str, str]:
        creds = self.store.load_credentials(self.account.name)
        if not creds or not creds.get("password"):
            raise AuthError(
                f"No IMAP credentials stored for account {self.account.name!r}. "
                f"Run `mail-cli auth login {self.account.name}` first."
            )
        username = str(creds.get("username") or self.account.email)
        password = str(creds["password"])
        return username, password

    def _send_imap_id(self, client: Any) -> None:
        """Send RFC 2971 IMAP ID required by NetEase 163/126."""
        id_payload = f'("name" "mail-cli" "version" "{__version__}" "vendor" "mail-cli")'
        if hasattr(client, "_simple_command"):
            try:
                client._simple_command("ID", id_payload)
            except Exception:
                # Non-fatal if server ignores ID
                pass

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        if not self.account.imap_host:
            raise ProviderError(f"IMAP host is not configured for account {self.account.name!r}.")
        username, password = self._get_credentials()
        try:
            client = self._imap_factory(
                self.account.imap_host,
                self.account.imap_port,
                self.account.imap_use_ssl,
                self.timeout,
            )
        except Exception as exc:
            raise ProviderError(
                f"Failed to connect to IMAP server {self.account.imap_host}:{self.account.imap_port}: {exc}"
            ) from exc

        try:
            typ, _ = client.login(username, password)
            if typ != "OK":
                raise AuthError(f"IMAP login failed for {self.account.email}.")
            if self.account.imap_send_id or self.account.preset in {"163", "126"}:
                self._send_imap_id(client)
            yield client
        except AuthError:
            raise
        except imaplib.IMAP4.error as exc:
            msg = str(exc)
            if any(k in msg.lower() for k in ("auth", "login", "password", "credential", "unsafe")):
                raise AuthError(f"IMAP authentication error: {msg}") from exc
            raise ProviderError(f"IMAP protocol error: {msg}") from exc
        finally:
            try:
                client.logout()
            except Exception:
                pass

    def _select_readonly(self, client: Any, folder: str) -> None:
        mailbox = _quote_imap_mailbox(folder)
        typ, data = client.select(mailbox, readonly=True)
        if typ != "OK":
            detail = data[0].decode("utf-8", errors="replace") if data and isinstance(data[0], bytes) else ""
            raise NotFoundError(f"Failed to select IMAP folder {folder!r}: {detail or typ}")

    def check_connection(self) -> dict[str, Any]:
        with self._connect() as client:
            typ, _ = client.noop()
            if typ != "OK":
                raise ProviderError("IMAP NOOP failed.")
            self._select_readonly(client, "INBOX")
        return {
            "provider": "imap",
            "host": self.account.imap_host,
            "port": self.account.imap_port,
            "ssl": self.account.imap_use_ssl,
            "email": self.account.email,
        }

    def list_folders(self) -> list[FolderInfo]:
        folders: list[FolderInfo] = []
        with self._connect() as client:
            typ, data = client.list()
            if typ != "OK" or not data:
                return []
            for raw in data:
                if not isinstance(raw, bytes):
                    continue
                parsed = _parse_list_line(raw)
                if not parsed:
                    continue
                wire_name, display_name = parsed
                total_count: int | None = None
                unread_count: int | None = None
                try:
                    st_typ, st_data = client.status(
                        _quote_imap_mailbox(display_name), "(MESSAGES UNSEEN)"
                    )
                    if st_typ == "OK" and st_data and isinstance(st_data[0], bytes):
                        for m in _STATUS_RE.finditer(st_data[0]):
                            if m.group(1) is not None:
                                total_count = int(m.group(1))
                            if m.group(2) is not None:
                                unread_count = int(m.group(2))
                except Exception:
                    pass
                folders.append(
                    FolderInfo(
                        id=wire_name,
                        name=display_name,
                        display_name=display_name,
                        total_count=total_count,
                        unread_count=unread_count,
                    )
                )
        return folders

    def _fetch_summaries(
        self,
        client: Any,
        folder: str,
        uids: list[str],
    ) -> list[MessageSummary]:
        if not uids:
            return []
        uid_set = ",".join(uids)
        typ, data = client.uid("fetch", uid_set, "(UID FLAGS BODY.PEEK[])")
        if typ != "OK" or not data:
            return []

        summaries_by_uid: dict[str, MessageSummary] = {}
        for meta, raw_bytes in _extract_fetch_records(data):
            uid_match = _UID_RE.search(meta)
            uid_str = uid_match.group(1).decode("ascii") if uid_match else ""
            flags_match = _FLAGS_RE.search(meta)
            flags_bytes = flags_match.group(1) if flags_match else b""
            is_read = b"\\Seen" in flags_bytes or b"\\seen" in flags_bytes

            parsed = parse_raw_email(raw_bytes, include_attachment_bytes=False)
            attachments = parsed["attachments"]
            assert isinstance(attachments, list)
            body_text = str(parsed["body_text"])

            summary = MessageSummary(
                id=f"{folder}:{uid_str}" if uid_str else f"{folder}:unknown",
                account=self.account.name,
                folder=folder,
                subject=str(parsed["subject"]),
                sender=parsed["sender"],  # type: ignore[arg-type]
                to=parsed["to"],  # type: ignore[arg-type]
                date=str(parsed["date"]),
                is_read=is_read,
                has_attachments=len(attachments) > 0,
                snippet=make_snippet(body_text),
            )
            if uid_str:
                summaries_by_uid[uid_str] = summary

        # Preserve newest-first ordering requested by caller
        ordered: list[MessageSummary] = []
        for uid in uids:
            if uid in summaries_by_uid:
                ordered.append(summaries_by_uid[uid])
        return ordered

    def list_messages(
        self,
        *,
        folder: str = "INBOX",
        unread: bool = False,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[MessageSummary]:
        criteria: list[str] = []
        if unread:
            criteria.append("UNSEEN")
        if since is not None:
            criteria.extend(["SINCE", _format_imap_date(since)])
        if not criteria:
            criteria.append("ALL")

        with self._connect() as client:
            self._select_readonly(client, folder)
            typ, data = client.uid("search", None, *criteria)
            if typ != "OK" or not data or not data[0]:
                return []
            all_uids = data[0].decode("ascii", errors="ignore").split()
            newest_uids = list(reversed(all_uids))[:limit]
            summaries = self._fetch_summaries(client, folder, newest_uids)

        if since is not None:
            since_utc = since.astimezone(UTC)
            filtered: list[MessageSummary] = []
            for item in summaries:
                msg_dt = _parse_iso_to_utc(item.date)
                if msg_dt is None or msg_dt >= since_utc:
                    filtered.append(item)
            return filtered[:limit]
        return summaries[:limit]

    def search_messages(
        self,
        query: str,
        *,
        folder: str | None = None,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[MessageSummary]:
        target_folder = folder or "INBOX"
        needle = query.strip()
        if not needle:
            return self.list_messages(folder=target_folder, since=since, limit=limit)

        with self._connect() as client:
            self._select_readonly(client, target_folder)

            # Try server-side IMAP search first; fallback to client-side filtering for servers rejecting UTF-8 search.
            uids: list[str] | None = None
            quoted_q = '"' + needle.replace("\\", "\\\\").replace('"', '\\"') + '"'
            base_criteria: list[str] = []
            if since is not None:
                base_criteria.extend(["SINCE", _format_imap_date(since)])

            is_ascii = needle.isascii()
            try:
                if is_ascii:
                    typ, data = client.uid("search", None, *base_criteria, "TEXT", quoted_q)
                else:
                    typ, data = client.uid(
                        "search",
                        "UTF-8",
                        *base_criteria,
                        "TEXT",
                        quoted_q.encode("utf-8"),
                    )
                if typ == "OK" and data:
                    uids = data[0].decode("ascii", errors="ignore").split() if data[0] else []
            except Exception:
                uids = None

            if uids is not None:
                newest_uids = list(reversed(uids))[:limit]
                return self._fetch_summaries(client, target_folder, newest_uids)

            # Fallback: fetch recent window and match locally across subject, sender, and snippet/body
            fallback_criteria = base_criteria if base_criteria else ["ALL"]
            typ, data = client.uid("search", None, *fallback_criteria)
            if typ != "OK" or not data or not data[0]:
                return []
            all_uids = data[0].decode("ascii", errors="ignore").split()
            candidate_uids = list(reversed(all_uids))[: max(limit * 5, 100)]
            candidates = self._fetch_summaries(client, target_folder, candidate_uids)

        needle_lower = needle.lower()
        matched: list[MessageSummary] = []
        for item in candidates:
            haystack = " ".join(
                [item.subject, item.sender.name, item.sender.address, item.snippet]
            ).lower()
            if needle_lower in haystack:
                matched.append(item)
                if len(matched) >= limit:
                    break
        return matched

    def _fetch_single_raw(
        self,
        message_id: str,
        default_folder: str,
    ) -> tuple[str, str, bool, bytes]:
        folder, uid = _split_message_id(message_id, default_folder)
        with self._connect() as client:
            self._select_readonly(client, folder)
            typ, data = client.uid("fetch", uid, "(UID FLAGS BODY.PEEK[])")
            if typ != "OK" or not data:
                raise NotFoundError(f"Message {message_id!r} not found in folder {folder!r}.")
            records = _extract_fetch_records(data)
            if not records:
                raise NotFoundError(f"Message {message_id!r} not found in folder {folder!r}.")
            meta, raw_bytes = records[0]
            flags_match = _FLAGS_RE.search(meta)
            flags_bytes = flags_match.group(1) if flags_match else b""
            is_read = b"\\Seen" in flags_bytes or b"\\seen" in flags_bytes
            return folder, uid, is_read, raw_bytes

    def read_message(
        self,
        message_id: str,
        *,
        folder: str = "INBOX",
    ) -> MessageDetail:
        resolved_folder, uid, is_read, raw_bytes = self._fetch_single_raw(message_id, folder)
        parsed = parse_raw_email(raw_bytes, include_attachment_bytes=False)
        return MessageDetail(
            id=f"{resolved_folder}:{uid}",
            account=self.account.name,
            folder=resolved_folder,
            subject=str(parsed["subject"]),
            sender=parsed["sender"],  # type: ignore[arg-type]
            to=parsed["to"],  # type: ignore[arg-type]
            cc=parsed["cc"],  # type: ignore[arg-type]
            reply_to=parsed["reply_to"],  # type: ignore[arg-type]
            date=str(parsed["date"]),
            is_read=is_read,
            message_id_header=str(parsed["message_id_header"]),
            body_text=str(parsed["body_text"]),
            body_markdown=str(parsed["body_markdown"]),
            body_html=str(parsed["body_html"]),
            attachments=parsed["attachments"],  # type: ignore[arg-type]
        )

    def list_attachments(
        self,
        message_id: str,
        *,
        folder: str = "INBOX",
    ) -> list[AttachmentInfo]:
        _, _, _, raw_bytes = self._fetch_single_raw(message_id, folder)
        parsed = parse_raw_email(raw_bytes, include_attachment_bytes=False)
        attachments = parsed["attachments"]
        assert isinstance(attachments, list)
        return attachments

    def download_attachments(
        self,
        message_id: str,
        save_dir: Path,
        *,
        folder: str = "INBOX",
    ) -> list[dict[str, Any]]:
        _, _, _, raw_bytes = self._fetch_single_raw(message_id, folder)
        parsed = parse_raw_email(raw_bytes, include_attachment_bytes=True)
        attachments = parsed["attachments"]
        payloads = parsed["attachment_payloads"]
        assert isinstance(attachments, list)
        assert isinstance(payloads, dict)

        save_dir.mkdir(parents=True, exist_ok=True)
        saved: list[dict[str, Any]] = []
        for att in attachments:
            data = payloads.get(att.id, b"")
            dest = resolve_unique_path(save_dir, att.filename)
            dest.write_bytes(data)
            saved.append(
                {
                    "id": att.id,
                    "filename": att.filename,
                    "content_type": att.content_type,
                    "size": len(data),
                    "saved_path": str(dest),
                }
            )
        return saved
