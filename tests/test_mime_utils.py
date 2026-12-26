"""Tests for MIME/Chinese header & body decoding, HTML conversion, and IMAP UTF-7."""

from __future__ import annotations

from email.header import Header
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from mail_cli.mime_utils import (
    decode_imap_utf7,
    decode_mime_header,
    encode_imap_utf7,
    html_to_markdown,
    html_to_text,
    parse_raw_email,
    sanitize_filename,
)


def test_decode_chinese_gb2312_and_utf8_headers() -> None:
    utf8_hdr = Header("【重要通知】北航课程资料更新", "utf-8").encode()
    gb_hdr = Header("中文测试：镕字扩展", "gb18030").encode().replace("gb18030", "gb2312")

    assert decode_mime_header(utf8_hdr) == "【重要通知】北航课程资料更新"
    assert decode_mime_header(gb_hdr) == "中文测试：镕字扩展"


def test_imap_modified_utf7_roundtrip() -> None:
    for name in ("INBOX", "已发送", "草稿箱", "工作 & 学习", "Archive/2026年"):
        encoded = encode_imap_utf7(name)
        assert encoded.isascii()
        assert decode_imap_utf7(encoded) == name


def test_html_to_text_and_markdown() -> None:
    sample = """
    <html>
      <head><style>body { color: red; }</style></head>
      <body>
        <h1>会议纪要</h1>
        <p>请查阅 <a href="https://example.com/notes">项目笔记</a>。</p>
        <ul><li>第一项</li><li>第二项</li></ul>
        <script>alert("ignore")</script>
      </body>
    </html>
    """
    text = html_to_text(sample)
    md = html_to_markdown(sample)

    assert "alert" not in text
    assert "color: red" not in text
    assert "会议纪要" in text
    assert "项目笔记 (https://example.com/notes)" in text
    assert "# 会议纪要" in md
    assert "[项目笔记](https://example.com/notes)" in md
    assert "- 第一项" in md


def test_parse_raw_email_multipart_gb18030_and_attachment() -> None:
    outer = MIMEMultipart("mixed")
    outer["Subject"] = Header("关于实验报告的反馈", "utf-8")
    outer["From"] = f"{Header('王老师', 'utf-8').encode()} <prof@example.edu>"
    outer["To"] = "student@example.edu"
    outer["Date"] = "Sat, 26 Dec 2026 09:30:00 +0800"

    alt = MIMEMultipart("alternative")
    plain_part = MIMEText("你好，请查看附件中的批注。", "plain", "gb18030")
    html_part = MIMEText("<p>你好，请查看<a href='https://example.edu'>批注</a>。</p>", "html", "utf-8")
    alt.attach(plain_part)
    alt.attach(html_part)
    outer.attach(alt)

    att = MIMEApplication(b"hello-report-content", Name="report.txt")
    att.add_header("Content-Disposition", "attachment", filename=("utf-8", "", "实验批注.txt"))
    outer.attach(att)

    parsed = parse_raw_email(outer.as_bytes(), include_attachment_bytes=True)
    assert parsed["subject"] == "关于实验报告的反馈"
    assert parsed["sender"].name == "王老师"  # type: ignore[union-attr]
    assert parsed["sender"].address == "prof@example.edu"  # type: ignore[union-attr]
    assert parsed["date"] == "2026-12-26T01:30:00+00:00"
    assert "请查看附件中的批注" in str(parsed["body_text"])
    assert "[批注](https://example.edu)" in str(parsed["body_markdown"])

    attachments = parsed["attachments"]
    assert isinstance(attachments, list) and len(attachments) == 1
    assert attachments[0].filename == "实验批注.txt"
    payloads = parsed["attachment_payloads"]
    assert isinstance(payloads, dict)
    assert payloads[attachments[0].id] == b"hello-report-content"


def test_sanitize_filename_prevents_path_traversal() -> None:
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("..\\..\\secret.txt") == "secret.txt"
    assert sanitize_filename("", fallback="default.bin") == "default.bin"
