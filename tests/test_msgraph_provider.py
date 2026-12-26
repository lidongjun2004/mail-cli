"""Mocked tests for Microsoft Graph OAuth2 provider (Device Code, auto-refresh, read APIs)."""

from __future__ import annotations

import base64
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mail_cli.config import ConfigStore
from mail_cli.models import AccountConfig
from mail_cli.providers.msgraph_provider import MsGraphProvider


def _make_graph_account() -> AccountConfig:
    return AccountConfig(
        name="outlook",
        provider="msgraph",
        email="alice@example.com",
        msgraph_client_id="00000000-0000-0000-0000-000000000000",
        msgraph_tenant="common",
    )


def test_device_code_flow_polling_and_token_save(tmp_path: Path) -> None:
    store = ConfigStore(config_dir=tmp_path / "cfg")
    acc = _make_graph_account()
    store.add_account(acc)

    now = [1_700_000_000.0]
    poll_count = [0]
    prompts: list[str] = []

    def fake_http(
        method: str,
        url: str,
        headers: dict[str, str] | None,
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, dict[str, Any]]:
        del headers, body, timeout
        if url.endswith("/devicecode"):
            assert method == "POST"
            return 200, {
                "device_code": "placeholder-device-code",
                "user_code": "ABCD-1234",
                "verification_uri": "https://microsoft.com/devicelogin",
                "expires_in": 600,
                "interval": 1,
                "message": "Enter ABCD-1234 at https://microsoft.com/devicelogin",
            }
        if url.endswith("/token"):
            poll_count[0] += 1
            if poll_count[0] == 1:
                return 400, {"error": "authorization_pending"}
            return 200, {
                "access_token": "placeholder-access-token-1",
                "refresh_token": "placeholder-refresh-token-1",
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": "Mail.Read User.Read offline_access",
            }
        raise AssertionError(f"Unexpected URL: {url}")

    provider = MsGraphProvider(
        acc,
        store,
        http_request=fake_http,
        sleep_fn=lambda sec: now.__setitem__(0, now[0] + sec),
        time_fn=lambda: now[0],
    )
    info = provider.login_device_code(on_prompt=prompts.append)
    assert info["flow"] == "device_code"
    assert len(prompts) == 1 and "ABCD-1234" in prompts[0]
    saved = store.load_credentials("outlook")
    assert saved is not None
    assert saved["access_token"] == "placeholder-access-token-1"
    assert saved["refresh_token"] == "placeholder-refresh-token-1"


def test_auto_refresh_and_graph_read_operations(tmp_path: Path) -> None:
    store = ConfigStore(config_dir=tmp_path / "cfg")
    acc = _make_graph_account()
    store.add_account(acc)

    # Save an already-expired token so provider must automatically refresh before Graph GET
    store.save_credentials(
        "outlook",
        {
            "access_token": "placeholder-expired-token",
            "refresh_token": "placeholder-refresh-token-old",
            "expires_at": 1_700_000_050,
        },
    )

    calls: list[tuple[str, str, dict[str, str]]] = []
    att_bytes = b"graph-attachment-payload"

    def fake_http(
        method: str,
        url: str,
        headers: dict[str, str] | None,
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, dict[str, Any]]:
        del timeout
        hdrs = headers or {}
        calls.append((method, url, hdrs))

        if url.endswith("/oauth2/v2.0/token"):
            parsed_body = urllib.parse.parse_qs((body or b"").decode("utf-8"))
            assert parsed_body["grant_type"] == ["refresh_token"]
            assert parsed_body["refresh_token"] == ["placeholder-refresh-token-old"]
            return 200, {
                "access_token": "placeholder-fresh-token",
                "refresh_token": "placeholder-refresh-token-new",
                "expires_in": 3600,
                "token_type": "Bearer",
            }

        assert hdrs.get("Authorization") == "Bearer placeholder-fresh-token"

        if "/me/mailFolders?" in url:
            return 200, {
                "value": [
                    {"id": "f-inbox", "displayName": "Inbox", "totalItemCount": 15, "unreadItemCount": 3}
                ]
            }

        if "/me/mailFolders/inbox/messages?" in url:
            return 200, {
                "value": [
                    {
                        "id": "msg-graph-1",
                        "subject": "Outlook 同步测试",
                        "from": {"emailAddress": {"name": "Bob", "address": "bob@example.com"}},
                        "toRecipients": [{"emailAddress": {"name": "Alice", "address": "alice@example.com"}}],
                        "receivedDateTime": "2026-12-26T04:00:00Z",
                        "isRead": False,
                        "hasAttachments": True,
                        "bodyPreview": "请查看更新后的计划。",
                    }
                ]
            }

        if "/me/messages?" in url and "%24search=" in url:
            assert hdrs.get("ConsistencyLevel") == "eventual"
            return 200, {
                "value": [
                    {
                        "id": "msg-new",
                        "subject": "新计划",
                        "from": {"emailAddress": {"name": "Bob", "address": "bob@example.com"}},
                        "receivedDateTime": "2026-12-26T04:00:00Z",
                        "isRead": True,
                        "hasAttachments": False,
                        "bodyPreview": "新内容",
                    },
                    {
                        "id": "msg-old",
                        "subject": "旧计划",
                        "from": {"emailAddress": {"name": "Bob", "address": "bob@example.com"}},
                        "receivedDateTime": "2026-11-01T04:00:00Z",
                        "isRead": True,
                        "hasAttachments": False,
                        "bodyPreview": "旧内容",
                    },
                ]
            }

        if "/me/messages/msg-graph-1?" in url:
            return 200, {
                "id": "msg-graph-1",
                "subject": "Outlook 同步测试",
                "from": {"emailAddress": {"name": "Bob", "address": "bob@example.com"}},
                "toRecipients": [{"emailAddress": {"name": "Alice", "address": "alice@example.com"}}],
                "receivedDateTime": "2026-12-26T04:00:00Z",
                "isRead": False,
                "hasAttachments": True,
                "internetMessageId": "<graph-1@example.com>",
                "body": {"contentType": "html", "content": "<p>你好，查看<a href='https://example.com'>详情</a>。</p>"},
                "parentFolderId": "f-inbox",
            }

        if "/me/messages/msg-graph-1/attachments" in url:
            return 200, {
                "value": [
                    {
                        "id": "att-1",
                        "name": "计划表.csv",
                        "contentType": "text/csv",
                        "size": len(att_bytes),
                        "isInline": False,
                        "contentBytes": base64.b64encode(att_bytes).decode("ascii"),
                    }
                ]
            }

        raise AssertionError(f"Unexpected call: {method} {url}")

    provider = MsGraphProvider(
        acc,
        store,
        http_request=fake_http,
        time_fn=lambda: 1_700_000_000.0,  # within 120s refresh margin
    )

    folders = provider.list_folders()
    assert len(folders) == 1
    assert folders[0].unread_count == 3

    # Verify token was refreshed and persisted
    refreshed_creds = store.load_credentials("outlook")
    assert refreshed_creds is not None
    assert refreshed_creds["access_token"] == "placeholder-fresh-token"
    assert refreshed_creds["refresh_token"] == "placeholder-refresh-token-new"

    msgs = provider.list_messages(folder="INBOX", unread=True, limit=10)
    assert len(msgs) == 1
    assert msgs[0].id == "msg-graph-1"

    # Search with --since filters out older result locally (avoids Graph $search+$filter 400 error)
    found = provider.search_messages(
        "计划",
        since=datetime(2026, 12, 1, tzinfo=UTC),
        limit=10,
    )
    assert [m.id for m in found] == ["msg-new"]

    detail = provider.read_message("msg-graph-1")
    assert "[详情](https://example.com)" in detail.body_markdown
    assert len(detail.attachments) == 1
    assert detail.attachments[0].filename == "计划表.csv"

    dl_dir = tmp_path / "dl"
    saved = provider.download_attachments("msg-graph-1", dl_dir)
    assert len(saved) == 1
    assert (dl_dir / "计划表.csv").read_bytes() == att_bytes
