"""Built-in IMAP server presets for common mail providers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ImapPreset:
    """Connection defaults for an IMAP provider."""

    name: str
    host: str
    port: int = 993
    use_ssl: bool = True
    send_id: bool = False
    note: str = ""


IMAP_PRESETS: dict[str, ImapPreset] = {
    "163": ImapPreset(
        name="163",
        host="imap.163.com",
        port=993,
        use_ssl=True,
        send_id=True,
        note="NetEase 163 Mail requires IMAP authorization code and RFC 2971 ID command.",
    ),
    "126": ImapPreset(
        name="126",
        host="imap.126.com",
        port=993,
        use_ssl=True,
        send_id=True,
        note="NetEase 126 Mail requires IMAP authorization code and RFC 2971 ID command.",
    ),
    "gmail": ImapPreset(
        name="gmail",
        host="imap.gmail.com",
        port=993,
        use_ssl=True,
        send_id=False,
        note="Gmail IMAP requires 2-Step Verification and an App Password.",
    ),
    "qq": ImapPreset(
        name="qq",
        host="imap.qq.com",
        port=993,
        use_ssl=True,
        send_id=False,
        note="QQ Mail requires IMAP enabled and a 16-character authorization code.",
    ),
    "buaa": ImapPreset(
        name="buaa",
        host="mail.buaa.edu.cn",
        port=993,
        use_ssl=True,
        send_id=False,
        note="BUAA Mail default IMAP SSL endpoint (override with --imap-host if needed).",
    ),
    "custom": ImapPreset(
        name="custom",
        host="",
        port=993,
        use_ssl=True,
        send_id=False,
        note="Custom IMAP server; pass --imap-host and optional --imap-port.",
    ),
}


def get_imap_preset(name: str) -> ImapPreset:
    """Return preset by case-insensitive key."""
    key = name.strip().lower()
    if key not in IMAP_PRESETS:
        supported = ", ".join(sorted(IMAP_PRESETS))
        raise ValueError(f"Unknown IMAP preset {name!r}. Supported presets: {supported}")
    return IMAP_PRESETS[key]
