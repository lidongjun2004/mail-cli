"""Built-in IMAP server presets and web authorization guides for common mail providers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ImapPreset:
    """Connection defaults and web setup guidance for an IMAP provider."""

    name: str
    host: str
    port: int = 993
    use_ssl: bool = True
    send_id: bool = False
    note: str = ""
    web_url: str = ""
    secret_label: str = "IMAP 客户端授权码 / 专用密码"
    auth_steps: tuple[str, ...] = ()
    strip_internal_spaces: bool = False


IMAP_PRESETS: dict[str, ImapPreset] = {
    "163": ImapPreset(
        name="163",
        host="imap.163.com",
        port=993,
        use_ssl=True,
        send_id=True,
        note="NetEase 163 Mail requires IMAP authorization code and RFC 2971 ID command.",
        web_url="https://mail.163.com/",
        secret_label="网易 163 16 位 IMAP 授权密码（非网页登录密码）",
        auth_steps=(
            "1. 登录网页版 https://mail.163.com/，点顶部「设置」→「POP3/SMTP/IMAP」开启「IMAP/SMTP 服务」",
            "2. 点「新增授权密码」完成短信验证，复制生成的 16 位授权密码粘贴到下方",
        ),
    ),
    "126": ImapPreset(
        name="126",
        host="imap.126.com",
        port=993,
        use_ssl=True,
        send_id=True,
        note="NetEase 126 Mail requires IMAP authorization code and RFC 2971 ID command.",
        web_url="https://mail.126.com/",
        secret_label="网易 126 16 位 IMAP 授权密码（非网页登录密码）",
        auth_steps=(
            "1. 登录网页版 https://mail.126.com/，点顶部「设置」→「POP3/SMTP/IMAP」开启「IMAP/SMTP 服务」",
            "2. 点「新增授权密码」完成短信验证，复制生成的 16 位授权密码粘贴到下方",
        ),
    ),
    "gmail": ImapPreset(
        name="gmail",
        host="imap.gmail.com",
        port=993,
        use_ssl=True,
        send_id=False,
        note="Gmail IMAP requires 2-Step Verification and an App Password.",
        web_url="https://myaccount.google.com/apppasswords",
        secret_label="Gmail 16 位应用专用密码（非 Google 账号密码）",
        auth_steps=(
            "1. 在常用浏览器打开 https://myaccount.google.com/apppasswords（需先开启 Google 两步验证）",
            "2. 输入应用名（如 mail-cli）生成 16 位应用专用密码并复制粘贴到下方（空格会自动忽略）",
        ),
        strip_internal_spaces=True,
    ),
    "qq": ImapPreset(
        name="qq",
        host="imap.qq.com",
        port=993,
        use_ssl=True,
        send_id=False,
        note="QQ Mail requires IMAP enabled and a 16-character authorization code.",
        web_url="https://mail.qq.com/",
        secret_label="QQ 邮箱 16 位 IMAP 授权码（非 QQ 登录密码）",
        auth_steps=(
            "1. 登录网页版 https://mail.qq.com/，点顶部「设置」→「账号」找到「POP3/IMAP/SMTP 服务」",
            "2. 开启「IMAP/SMTP 服务」并按提示生成 16 位授权码，复制粘贴到下方",
        ),
    ),
    "buaa": ImapPreset(
        name="buaa",
        host="mail.buaa.edu.cn",
        port=993,
        use_ssl=True,
        send_id=True,
        note="BUAA Coremail IMAP SSL endpoint; requires 客户端专用密码 after 2FA is enabled.",
        web_url="https://mail.buaa.edu.cn/",
        secret_label="北航邮箱客户端专用密码（非网页登录密码）",
        auth_steps=(
            "1. 登录网页版 https://mail.buaa.edu.cn/，点左下角「设置（齿轮）」→「安全设置」→「客户端专用密码」",
            "2. 点「生成专用密码」填备注名（如 mail-cli），点击「复制」后粘贴到下方（仅显示一次）",
        ),
    ),
    "custom": ImapPreset(
        name="custom",
        host="",
        port=993,
        use_ssl=True,
        send_id=False,
        note="Custom IMAP server; pass --imap-host and optional --imap-port.",
        web_url="",
        secret_label="IMAP 客户端专用密码 / 授权码",
        auth_steps=(
            "请确认已在邮箱网页端开启 IMAP 服务，并使用服务商要求的客户端专用密码或授权码。",
        ),
    ),
}


def get_imap_preset(name: str) -> ImapPreset:
    """Return preset by case-insensitive key."""
    key = name.strip().lower()
    if key not in IMAP_PRESETS:
        supported = ", ".join(sorted(IMAP_PRESETS))
        raise ValueError(f"Unknown IMAP preset {name!r}. Supported presets: {supported}")
    return IMAP_PRESETS[key]


def get_preset_for_account(preset_name: str | None, imap_host: str | None = None) -> ImapPreset | None:
    """Resolve preset by explicit name or by matching known IMAP hostnames."""
    if preset_name:
        key = preset_name.strip().lower()
        if key in IMAP_PRESETS:
            return IMAP_PRESETS[key]
    if imap_host:
        host_lower = imap_host.strip().lower()
        for preset in IMAP_PRESETS.values():
            if preset.host and preset.host.lower() == host_lower:
                return preset
    return None
