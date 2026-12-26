"""Read-only Microsoft Graph OAuth2 provider for Outlook.com / Hotmail / Microsoft 365."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from mail_cli.config import ConfigStore
from mail_cli.errors import AuthError, NotFoundError, ProviderError
from mail_cli.mime_utils import html_to_markdown, html_to_text, resolve_unique_path
from mail_cli.models import (
    AccountConfig,
    AttachmentInfo,
    EmailAddress,
    FolderInfo,
    MessageDetail,
    MessageSummary,
)
from mail_cli.providers.base import MailProvider

GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
AUTH_BASE_URL = "https://login.microsoftonline.com"
DEFAULT_SCOPES = ["offline_access", "Mail.Read", "User.Read"]
TOKEN_REFRESH_MARGIN_SECONDS = 120

_WELL_KNOWN_FOLDERS: dict[str, str] = {
    "inbox": "inbox",
    "sent": "sentitems",
    "sent items": "sentitems",
    "sentitems": "sentitems",
    "drafts": "drafts",
    "archive": "archive",
    "junk": "junkemail",
    "junk email": "junkemail",
    "spam": "junkemail",
    "deleted": "deleteditems",
    "deleted items": "deleteditems",
    "trash": "deleteditems",
}

HttpRequester = Callable[[str, str, dict[str, str] | None, bytes | None, float], tuple[int, dict[str, Any]]]


def _default_http_request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url=url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(resp.status)
            raw = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw) if raw.strip() else {}
            return status, payload if isinstance(payload, dict) else {"value": payload}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            payload = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            payload = {"raw": raw}
        return int(exc.code), payload if isinstance(payload, dict) else {"raw": raw}
    except urllib.error.URLError as exc:
        raise ProviderError(f"Network error contacting {url}: {exc.reason}") from exc


def _extract_error_message(payload: dict[str, Any]) -> str:
    if isinstance(payload.get("error_description"), str):
        return payload["error_description"]
    err = payload.get("error")
    if isinstance(err, dict) and isinstance(err.get("message"), str):
        code = err.get("code", "")
        return f"{code}: {err['message']}" if code else err["message"]
    if isinstance(err, str):
        return err
    return str(payload.get("raw") or payload)


def _parse_graph_recipient(raw: dict[str, Any] | None) -> EmailAddress:
    if not isinstance(raw, dict):
        return EmailAddress(address="", name="")
    ea = raw.get("emailAddress") if isinstance(raw.get("emailAddress"), dict) else raw
    return EmailAddress(
        address=str(ea.get("address") or ""),
        name=str(ea.get("name") or ""),
    )


def _parse_iso_to_utc(value: str) -> datetime | None:
    if not value:
        return None
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


class MsGraphProvider(MailProvider):
    """Microsoft Graph OAuth2 read-only mail provider."""

    def __init__(
        self,
        account: AccountConfig,
        store: ConfigStore,
        *,
        http_request: HttpRequester | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.time,
        timeout: float = 30.0,
    ) -> None:
        super().__init__(account)
        self.store = store
        self._http = http_request or _default_http_request
        self._sleep = sleep_fn
        self._time = time_fn
        self.timeout = timeout

    def _client_id(self) -> str:
        if not self.account.msgraph_client_id:
            raise AuthError(
                f"Account {self.account.name!r} is missing msgraph_client_id. "
                "Re-add with --client-id <azure-app-client-id>."
            )
        return self.account.msgraph_client_id

    def _tenant(self) -> str:
        return self.account.msgraph_tenant or "common"

    def _scopes(self) -> list[str]:
        return self.account.msgraph_scopes or list(DEFAULT_SCOPES)

    def _token_url(self) -> str:
        return f"{AUTH_BASE_URL}/{self._tenant()}/oauth2/v2.0/token"

    def _device_code_url(self) -> str:
        return f"{AUTH_BASE_URL}/{self._tenant()}/oauth2/v2.0/devicecode"

    def _authorize_url(self) -> str:
        return f"{AUTH_BASE_URL}/{self._tenant()}/oauth2/v2.0/authorize"

    def _save_token_payload(self, token_payload: dict[str, Any], *, fallback_refresh: str | None = None) -> dict[str, Any]:
        access_token = str(token_payload.get("access_token") or "")
        if not access_token:
            raise AuthError("OAuth2 token response did not include an access_token.")
        expires_in = int(token_payload.get("expires_in") or 3600)
        refresh_token = str(token_payload.get("refresh_token") or fallback_refresh or "")
        stored = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": str(token_payload.get("token_type") or "Bearer"),
            "scope": str(token_payload.get("scope") or " ".join(self._scopes())),
            "expires_at": int(self._time()) + expires_in,
        }
        self.store.save_credentials(self.account.name, stored)
        return stored

    def login_device_code(
        self,
        *,
        on_prompt: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Execute OAuth2 Device Code Flow and persist token with 0600 permissions."""
        form = urllib.parse.urlencode(
            {
                "client_id": self._client_id(),
                "scope": " ".join(self._scopes()),
            }
        ).encode("utf-8")
        status, dc_payload = self._http(
            "POST",
            self._device_code_url(),
            {"Content-Type": "application/x-www-form-urlencoded"},
            form,
            self.timeout,
        )
        if status >= 400:
            raise AuthError(f"Failed to start Device Code flow: {_extract_error_message(dc_payload)}")

        verification_uri = str(dc_payload.get("verification_uri") or "https://microsoft.com/devicelogin")
        user_code = str(dc_payload.get("user_code") or "")
        device_code = str(dc_payload.get("device_code") or "")
        interval = max(1, int(dc_payload.get("interval") or 5))
        expires_in = int(dc_payload.get("expires_in") or 900)
        message = str(
            dc_payload.get("message")
            or f"Open {verification_uri} and enter code {user_code} to sign in."
        )
        if not device_code:
            raise AuthError("Microsoft OAuth2 did not return a device_code.")

        if on_prompt is not None:
            on_prompt(message)

        deadline = self._time() + expires_in
        while self._time() < deadline:
            self._sleep(interval)
            poll_form = urllib.parse.urlencode(
                {
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": self._client_id(),
                    "device_code": device_code,
                }
            ).encode("utf-8")
            poll_status, token_payload = self._http(
                "POST",
                self._token_url(),
                {"Content-Type": "application/x-www-form-urlencoded"},
                poll_form,
                self.timeout,
            )
            if poll_status == 200 and token_payload.get("access_token"):
                stored = self._save_token_payload(token_payload)
                return {
                    "flow": "device_code",
                    "expires_at": stored["expires_at"],
                    "scope": stored["scope"],
                }

            err_code = str(token_payload.get("error") or "")
            if err_code == "authorization_pending":
                continue
            if err_code == "slow_down":
                interval += 5
                continue
            if err_code in {"expired_token", "authorization_declined", "bad_verification_code"}:
                raise AuthError(f"OAuth2 login failed ({err_code}): {_extract_error_message(token_payload)}")
            raise AuthError(f"OAuth2 token polling failed (HTTP {poll_status}): {_extract_error_message(token_payload)}")

        raise AuthError("OAuth2 Device Code login timed out waiting for user authorization.")

    def login_pkce(
        self,
        *,
        on_prompt: Callable[[str], None] | None = None,
        listen_port: int = 0,
    ) -> dict[str, Any]:
        """Execute OAuth2 Authorization Code + PKCE Flow with local loopback callback."""
        verifier, challenge = _generate_pkce_pair()
        state = secrets.token_urlsafe(16)
        callback_result: dict[str, str] = {}

        class _CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                params = urllib.parse.parse_qs(parsed.query)
                if "code" in params:
                    callback_result["code"] = params["code"][0]
                if "state" in params:
                    callback_result["state"] = params["state"][0]
                if "error" in params:
                    callback_result["error"] = params["error"][0]
                    callback_result["error_description"] = params.get("error_description", [""])[0]

                body = b"<html><body><h2>mail-cli authentication received. You may close this tab.</h2></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        server = HTTPServer(("127.0.0.1", listen_port), _CallbackHandler)
        server.timeout = 300
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}/callback"

        auth_query = urllib.parse.urlencode(
            {
                "client_id": self._client_id(),
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "response_mode": "query",
                "scope": " ".join(self._scopes()),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        auth_url = f"{self._authorize_url()}?{auth_query}"
        if on_prompt is not None:
            on_prompt(f"Open this URL in your browser to authorize mail-cli:\n{auth_url}")

        try:
            server.handle_request()
        finally:
            server.server_close()

        if "error" in callback_result:
            raise AuthError(
                f"OAuth2 authorization denied ({callback_result['error']}): "
                f"{callback_result.get('error_description', '')}"
            )
        if callback_result.get("state") != state or not callback_result.get("code"):
            raise AuthError("OAuth2 PKCE callback missing valid code or state.")

        token_form = urllib.parse.urlencode(
            {
                "client_id": self._client_id(),
                "grant_type": "authorization_code",
                "code": callback_result["code"],
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
                "scope": " ".join(self._scopes()),
            }
        ).encode("utf-8")
        status, token_payload = self._http(
            "POST",
            self._token_url(),
            {"Content-Type": "application/x-www-form-urlencoded"},
            token_form,
            self.timeout,
        )
        if status >= 400:
            raise AuthError(f"PKCE token exchange failed: {_extract_error_message(token_payload)}")
        stored = self._save_token_payload(token_payload)
        return {
            "flow": "pkce",
            "expires_at": stored["expires_at"],
            "scope": stored["scope"],
        }

    def refresh_access_token(self, refresh_token: str) -> dict[str, Any]:
        """Refresh expired OAuth2 access token using stored refresh_token."""
        form = urllib.parse.urlencode(
            {
                "client_id": self._client_id(),
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": " ".join(self._scopes()),
            }
        ).encode("utf-8")
        status, payload = self._http(
            "POST",
            self._token_url(),
            {"Content-Type": "application/x-www-form-urlencoded"},
            form,
            self.timeout,
        )
        if status >= 400:
            raise AuthError(
                f"Failed to refresh Microsoft Graph token: {_extract_error_message(payload)}. "
                f"Re-authenticate with `mail-cli auth login {self.account.name}`."
            )
        return self._save_token_payload(payload, fallback_refresh=refresh_token)

    def _get_valid_access_token(self) -> str:
        creds = self.store.load_credentials(self.account.name)
        if not creds or not creds.get("access_token"):
            raise AuthError(
                f"No Microsoft Graph token stored for account {self.account.name!r}. "
                f"Run `mail-cli auth login {self.account.name}` first."
            )
        expires_at = float(creds.get("expires_at") or 0)
        if expires_at > 0 and self._time() >= (expires_at - TOKEN_REFRESH_MARGIN_SECONDS):
            refresh_token = str(creds.get("refresh_token") or "")
            if not refresh_token:
                raise AuthError(
                    f"Access token expired and no refresh_token is available. "
                    f"Run `mail-cli auth login {self.account.name}`."
                )
            refreshed = self.refresh_access_token(refresh_token)
            return str(refreshed["access_token"])
        return str(creds["access_token"])

    def _graph_get(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        token = self._get_valid_access_token()
        url = f"{GRAPH_BASE_URL}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)

        status, payload = self._http("GET", url, headers, None, self.timeout)

        # Retry once after forcing token refresh on 401
        if status == 401:
            creds = self.store.load_credentials(self.account.name) or {}
            refresh_token = str(creds.get("refresh_token") or "")
            if refresh_token:
                refreshed = self.refresh_access_token(refresh_token)
                headers["Authorization"] = f"Bearer {refreshed['access_token']}"
                status, payload = self._http("GET", url, headers, None, self.timeout)

        if status == 404:
            raise NotFoundError(f"Microsoft Graph resource not found: {_extract_error_message(payload)}")
        if status == 401:
            raise AuthError(f"Microsoft Graph unauthorized: {_extract_error_message(payload)}")
        if status >= 400:
            raise ProviderError(f"Microsoft Graph error (HTTP {status}): {_extract_error_message(payload)}")
        return payload

    def _resolve_folder_segment(self, folder: str) -> str:
        lowered = folder.strip().lower()
        if lowered in _WELL_KNOWN_FOLDERS:
            return _WELL_KNOWN_FOLDERS[lowered]
        # Match against user's folders by displayName if non-well-known
        for info in self.list_folders():
            if info.id == folder or info.display_name.lower() == lowered:
                return urllib.parse.quote(info.id, safe="")
        return urllib.parse.quote(folder, safe="")

    def _to_summary(self, raw: dict[str, Any], *, folder: str) -> MessageSummary:
        return MessageSummary(
            id=str(raw.get("id") or ""),
            account=self.account.name,
            folder=folder,
            subject=str(raw.get("subject") or ""),
            sender=_parse_graph_recipient(raw.get("from")),
            to=[_parse_graph_recipient(r) for r in (raw.get("toRecipients") or [])],
            date=str(raw.get("receivedDateTime") or ""),
            is_read=bool(raw.get("isRead", True)),
            has_attachments=bool(raw.get("hasAttachments", False)),
            snippet=str(raw.get("bodyPreview") or "").strip(),
        )

    def check_connection(self) -> dict[str, Any]:
        profile = self._graph_get("/me", params={"$select": "id,displayName,mail,userPrincipalName"})
        return {
            "provider": "msgraph",
            "tenant": self._tenant(),
            "display_name": profile.get("displayName"),
            "email": profile.get("mail") or profile.get("userPrincipalName") or self.account.email,
        }

    def list_folders(self) -> list[FolderInfo]:
        payload = self._graph_get(
            "/me/mailFolders",
            params={"$top": "100", "$select": "id,displayName,totalItemCount,unreadItemCount"},
        )
        items = payload.get("value") or []
        folders: list[FolderInfo] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            display = str(item.get("displayName") or "")
            folders.append(
                FolderInfo(
                    id=str(item.get("id") or display),
                    name=display,
                    display_name=display,
                    total_count=item.get("totalItemCount"),
                    unread_count=item.get("unreadItemCount"),
                )
            )
        return folders

    def list_messages(
        self,
        *,
        folder: str = "INBOX",
        unread: bool = False,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[MessageSummary]:
        segment = self._resolve_folder_segment(folder)
        params: dict[str, str] = {
            "$top": str(limit),
            "$orderby": "receivedDateTime desc",
            "$select": "id,subject,from,toRecipients,receivedDateTime,isRead,hasAttachments,bodyPreview",
        }
        filters: list[str] = []
        if unread:
            filters.append("isRead eq false")
        if since is not None:
            since_iso = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            filters.append(f"receivedDateTime ge {since_iso}")
        if filters:
            params["$filter"] = " and ".join(filters)

        payload = self._graph_get(f"/me/mailFolders/{segment}/messages", params=params)
        items = payload.get("value") or []
        return [self._to_summary(item, folder=folder) for item in items if isinstance(item, dict)]

    def search_messages(
        self,
        query: str,
        *,
        folder: str | None = None,
        since: datetime | None = None,
        limit: int = 20,
    ) -> list[MessageSummary]:
        cleaned = query.strip()
        if not cleaned:
            return self.list_messages(folder=folder or "INBOX", since=since, limit=limit)

        # Microsoft Graph disallows combining $search and $filter on /messages.
        # Fetch a slightly wider window when --since is provided, then filter locally by receivedDateTime.
        fetch_top = min(100, max(limit * 3, limit)) if since is not None else limit
        escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
        params = {
            "$search": f'"{escaped}"',
            "$top": str(fetch_top),
            "$select": "id,subject,from,toRecipients,receivedDateTime,isRead,hasAttachments,bodyPreview",
        }
        if folder:
            segment = self._resolve_folder_segment(folder)
            path = f"/me/mailFolders/{segment}/messages"
            folder_label = folder
        else:
            path = "/me/messages"
            folder_label = "ALL"

        payload = self._graph_get(path, params=params, extra_headers={"ConsistencyLevel": "eventual"})
        items = payload.get("value") or []
        summaries = [self._to_summary(item, folder=folder_label) for item in items if isinstance(item, dict)]

        if since is not None:
            since_utc = since.astimezone(UTC)
            summaries = [
                item
                for item in summaries
                if (dt := _parse_iso_to_utc(item.date)) is None or dt >= since_utc
            ]
        return summaries[:limit]

    def read_message(
        self,
        message_id: str,
        *,
        folder: str = "INBOX",
    ) -> MessageDetail:
        encoded_id = urllib.parse.quote(message_id, safe="")
        raw = self._graph_get(
            f"/me/messages/{encoded_id}",
            params={
                "$select": (
                    "id,subject,from,toRecipients,ccRecipients,replyTo,"
                    "receivedDateTime,isRead,internetMessageId,hasAttachments,body,parentFolderId"
                )
            },
        )
        body_obj = raw.get("body") if isinstance(raw.get("body"), dict) else {}
        body_type = str(body_obj.get("contentType") or "text").lower()
        body_content = str(body_obj.get("content") or "")

        if body_type == "html":
            body_html = body_content
            body_text = html_to_text(body_content)
            body_markdown = html_to_markdown(body_content)
        else:
            body_html = ""
            body_text = body_content
            body_markdown = body_content

        attachments: list[AttachmentInfo] = []
        if raw.get("hasAttachments"):
            attachments = self.list_attachments(message_id, folder=folder)

        return MessageDetail(
            id=str(raw.get("id") or message_id),
            account=self.account.name,
            folder=str(raw.get("parentFolderId") or folder),
            subject=str(raw.get("subject") or ""),
            sender=_parse_graph_recipient(raw.get("from")),
            to=[_parse_graph_recipient(r) for r in (raw.get("toRecipients") or [])],
            cc=[_parse_graph_recipient(r) for r in (raw.get("ccRecipients") or [])],
            reply_to=[_parse_graph_recipient(r) for r in (raw.get("replyTo") or [])],
            date=str(raw.get("receivedDateTime") or ""),
            is_read=bool(raw.get("isRead", True)),
            message_id_header=str(raw.get("internetMessageId") or ""),
            body_text=body_text,
            body_markdown=body_markdown,
            body_html=body_html,
            attachments=attachments,
        )

    def list_attachments(
        self,
        message_id: str,
        *,
        folder: str = "INBOX",
    ) -> list[AttachmentInfo]:
        del folder
        encoded_id = urllib.parse.quote(message_id, safe="")
        payload = self._graph_get(
            f"/me/messages/{encoded_id}/attachments",
            params={"$select": "id,name,contentType,size,isInline"},
        )
        items = payload.get("value") or []
        result: list[AttachmentInfo] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            result.append(
                AttachmentInfo(
                    id=str(item.get("id") or ""),
                    filename=str(item.get("name") or "attachment.bin"),
                    content_type=str(item.get("contentType") or "application/octet-stream"),
                    size=int(item.get("size") or 0),
                    is_inline=bool(item.get("isInline", False)),
                )
            )
        return result

    def download_attachments(
        self,
        message_id: str,
        save_dir: Path,
        *,
        folder: str = "INBOX",
    ) -> list[dict[str, Any]]:
        del folder
        encoded_id = urllib.parse.quote(message_id, safe="")
        payload = self._graph_get(f"/me/messages/{encoded_id}/attachments")
        items = payload.get("value") or []

        save_dir.mkdir(parents=True, exist_ok=True)
        saved: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            content_b64 = item.get("contentBytes")
            if not isinstance(content_b64, str):
                continue
            raw_bytes = base64.b64decode(content_b64)
            filename = str(item.get("name") or "attachment.bin")
            dest = resolve_unique_path(save_dir, filename)
            dest.write_bytes(raw_bytes)
            saved.append(
                {
                    "id": str(item.get("id") or ""),
                    "filename": filename,
                    "content_type": str(item.get("contentType") or "application/octet-stream"),
                    "size": len(raw_bytes),
                    "saved_path": str(dest),
                }
            )
        return saved
