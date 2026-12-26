"""MIME decoding, Chinese charset handling, HTML conversion, and IMAP UTF-7 helpers."""

from __future__ import annotations

import base64
import email
import html
import re
from datetime import UTC
from email import policy
from email.header import decode_header
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

from mail_cli.models import AttachmentInfo, EmailAddress

_CHARSET_ALIASES: dict[str, str] = {
    "gb2312": "gb18030",
    "gbk": "gb18030",
    "gb_2312-80": "gb18030",
    "csgb2312": "gb18030",
    "x-gbk": "gb18030",
    "utf8": "utf-8",
    "utf-8-sig": "utf-8",
    "unknown-8bit": "utf-8",
    "x-unknown": "utf-8",
    "default": "utf-8",
    "ansi_x3.4-1968": "ascii",
}


def normalize_charset(charset: str | None) -> str:
    """Map legacy or Chinese charset names to robust Python codecs."""
    if not charset:
        return "utf-8"
    cleaned = charset.strip().lower().strip("\"'")
    return _CHARSET_ALIASES.get(cleaned, cleaned)


def decode_bytes(raw: bytes, charset: str | None = None) -> str:
    """Decode bytes using declared charset, falling back gracefully across UTF-8 / GB18030 / Latin-1."""
    candidates: list[str] = []
    if charset:
        candidates.append(normalize_charset(charset))
    for fallback in ("utf-8", "gb18030", "big5", "latin-1"):
        if fallback not in candidates:
            candidates.append(fallback)

    for enc in candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def decode_mime_header(value: str | None) -> str:
    """Decode RFC 2047 encoded header strings (including multi-part Chinese headers)."""
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(decode_bytes(chunk, charset))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def parse_address_list(values: list[str] | str | None) -> list[EmailAddress]:
    """Parse one or more RFC 5322 address header values into normalized EmailAddress objects."""
    if not values:
        return []
    raw_list = [values] if isinstance(values, str) else [v for v in values if v]
    decoded_headers = [decode_mime_header(v) for v in raw_list]
    result: list[EmailAddress] = []
    for display_name, addr in getaddresses(decoded_headers):
        clean_name = decode_mime_header(display_name)
        clean_addr = addr.strip()
        if clean_name or clean_addr:
            result.append(EmailAddress(address=clean_addr, name=clean_name))
    return result


def parse_email_date(value: str | None) -> str:
    """Parse RFC 2822 Date header into UTC ISO-8601 timestamp."""
    if not value:
        return ""
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return value.strip()
    if dt is None:
        return value.strip()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


class _HtmlConverter(HTMLParser):
    """Lightweight HTML to plain text / Markdown converter using only stdlib."""

    _SKIP_TAGS = {"script", "style", "head", "noscript"}
    _BLOCK_TAGS = {"p", "div", "section", "article", "header", "footer", "tr", "blockquote", "pre"}

    def __init__(self, *, markdown: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.markdown = markdown
        self._skip_depth = 0
        self._chunks: list[str] = []
        self._link_stack: list[tuple[str, list[str]]] = []

    def _emit(self, text: str) -> None:
        if self._link_stack:
            self._link_stack[-1][1].append(text)
        else:
            self._chunks.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if lower == "br":
            self._emit("\n")
        elif lower in self._BLOCK_TAGS:
            self._emit("\n")
        elif lower in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            level = int(lower[1])
            self._emit("\n\n" + ("#" * level + " " if self.markdown else ""))
        elif lower == "li":
            self._emit("\n- ")
        elif lower == "hr":
            self._emit("\n---\n" if self.markdown else "\n\n")
        elif lower == "a":
            href = ""
            for k, v in attrs:
                if k.lower() == "href" and v:
                    href = v.strip()
                    break
            self._link_stack.append((href, []))

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return

        if lower in self._BLOCK_TAGS or lower in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._emit("\n")
        elif lower == "a" and self._link_stack:
            href, text_parts = self._link_stack.pop()
            label = " ".join("".join(text_parts).split())
            if self.markdown and href and label and href != label:
                rendered = f"[{label}]({href})"
            elif label:
                rendered = f"{label} ({href})" if (href and href.startswith(("http://", "https://")) and href != label) else label
            else:
                rendered = href
            self._emit(rendered)

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = re.sub(r"[ \t\r\n]+", " ", data)
        if cleaned:
            self._emit(cleaned)

    def get_result(self) -> str:
        raw = "".join(self._chunks)
        lines = [line.strip() for line in raw.splitlines()]
        collapsed = "\n".join(lines)
        collapsed = re.sub(r"\n{3,}", "\n\n", collapsed)
        return html.unescape(collapsed).strip()


def html_to_text(content: str) -> str:
    """Convert HTML email body into clean plain text."""
    if not content:
        return ""
    parser = _HtmlConverter(markdown=False)
    parser.feed(content)
    parser.close()
    return parser.get_result()


def html_to_markdown(content: str) -> str:
    """Convert HTML email body into readable Markdown."""
    if not content:
        return ""
    parser = _HtmlConverter(markdown=True)
    parser.feed(content)
    parser.close()
    return parser.get_result()


def make_snippet(text: str, max_len: int = 160) -> str:
    """Produce a single-line preview snippet."""
    flat = " ".join(text.split())
    if len(flat) <= max_len:
        return flat
    return flat[: max_len - 1].rstrip() + "…"


def decode_imap_utf7(mailbox: str) -> str:
    """Decode IMAP modified UTF-7 (RFC 3501 §5.1.3) folder name to Unicode."""
    out: list[str] = []
    i = 0
    n = len(mailbox)
    while i < n:
        ch = mailbox[i]
        if ch != "&":
            out.append(ch)
            i += 1
            continue
        end = mailbox.find("-", i + 1)
        if end == -1:
            out.append(mailbox[i:])
            break
        if end == i + 1:
            out.append("&")
            i = end + 1
            continue
        encoded = mailbox[i + 1 : end].replace(",", "/")
        padding = "=" * ((4 - len(encoded) % 4) % 4)
        try:
            raw = base64.b64decode(encoded + padding)
            out.append(raw.decode("utf-16-be"))
        except Exception:
            out.append(mailbox[i : end + 1])
        i = end + 1
    return "".join(out)


def encode_imap_utf7(mailbox: str) -> str:
    """Encode Unicode folder name into IMAP modified UTF-7 (RFC 3501 §5.1.3)."""
    out: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if not buf:
            return
        raw = "".join(buf).encode("utf-16-be")
        b64 = base64.b64encode(raw).decode("ascii").rstrip("=").replace("/", ",")
        out.append(f"&{b64}-")
        buf.clear()

    for ch in mailbox:
        code = ord(ch)
        if 0x20 <= code <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def sanitize_filename(filename: str, fallback: str = "attachment.bin") -> str:
    """Strip directory components and unsafe control chars from attachment filenames."""
    decoded = decode_mime_header(filename) if filename else ""
    base = Path(decoded.replace("\\", "/")).name
    base = re.sub(r"[\x00-\x1f\x7f]+", "", base).strip()
    if not base or base in {".", ".."}:
        return fallback
    return base


def resolve_unique_path(directory: Path, filename: str) -> Path:
    """Return a non-colliding file path inside directory."""
    safe = sanitize_filename(filename)
    candidate = directory / safe
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while True:
        alt = directory / f"{stem}_{counter}{suffix}"
        if not alt.exists():
            return alt
        counter += 1


def parse_raw_email(
    raw_bytes: bytes,
    *,
    include_attachment_bytes: bool = False,
) -> dict[str, object]:
    """Parse raw RFC 822 bytes into structured headers, bodies, and attachments."""
    msg: Message = email.message_from_bytes(raw_bytes, policy=policy.compat32)

    subject = decode_mime_header(msg.get("Subject"))
    from_list = parse_address_list(msg.get_all("From"))
    sender = from_list[0] if from_list else EmailAddress(address="", name="")
    to_list = parse_address_list(msg.get_all("To"))
    cc_list = parse_address_list(msg.get_all("Cc"))
    reply_to = parse_address_list(msg.get_all("Reply-To"))
    date_iso = parse_email_date(msg.get("Date"))
    message_id_header = decode_mime_header(msg.get("Message-ID"))

    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[AttachmentInfo] = []
    attachment_payloads: dict[str, bytes] = {}

    att_index = 0
    for part in msg.walk():
        if part.is_multipart():
            continue

        content_type = (part.get_content_type() or "application/octet-stream").lower()
        disposition = (part.get_content_disposition() or "").lower()
        raw_filename = part.get_filename()
        filename = decode_mime_header(raw_filename) if raw_filename else ""

        payload = part.get_payload(decode=True)
        if payload is None:
            text_payload = part.get_payload()
            payload = text_payload.encode("utf-8", errors="replace") if isinstance(text_payload, str) else b""

        is_attachment = disposition == "attachment" or bool(filename)
        if is_attachment:
            att_index += 1
            att_id = f"part-{att_index}"
            safe_name = sanitize_filename(filename, fallback=f"attachment-{att_index}.bin")
            is_inline = disposition == "inline"
            attachments.append(
                AttachmentInfo(
                    id=att_id,
                    filename=safe_name,
                    content_type=content_type,
                    size=len(payload),
                    is_inline=is_inline,
                )
            )
            if include_attachment_bytes:
                attachment_payloads[att_id] = payload
            continue

        charset = part.get_content_charset()
        if content_type == "text/plain":
            plain_parts.append(decode_bytes(payload, charset))
        elif content_type == "text/html":
            html_parts.append(decode_bytes(payload, charset))

    body_html = "\n".join(html_parts).strip()
    if plain_parts:
        body_text = "\n".join(plain_parts).strip()
    elif body_html:
        body_text = html_to_text(body_html)
    else:
        body_text = ""

    if body_html:
        body_markdown = html_to_markdown(body_html)
    else:
        body_markdown = body_text

    return {
        "subject": subject,
        "sender": sender,
        "to": to_list,
        "cc": cc_list,
        "reply_to": reply_to,
        "date": date_iso,
        "message_id_header": message_id_header,
        "body_text": body_text,
        "body_html": body_html,
        "body_markdown": body_markdown,
        "attachments": attachments,
        "attachment_payloads": attachment_payloads,
    }
