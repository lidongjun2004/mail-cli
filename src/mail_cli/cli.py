"""Command-line entry point for mail-cli."""

from __future__ import annotations

import argparse
import getpass
import inspect
import json
import os
import re
import sys
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mail_cli import __version__
from mail_cli.config import ConfigStore
from mail_cli.errors import AuthError, ConfigError, MailCLIError
from mail_cli.formatting import (
    format_short_date,
    format_size,
    parse_since,
    render_table,
)
from mail_cli.models import AccountConfig
from mail_cli.presets import IMAP_PRESETS, get_imap_preset, get_preset_for_account
from mail_cli.providers import create_provider
from mail_cli.providers.base import MailProvider
from mail_cli.providers.imap_provider import sanitize_imap_secret
from mail_cli.providers.msgraph_provider import DEFAULT_SCOPES, MsGraphProvider

ProviderFactory = Callable[[AccountConfig, ConfigStore], MailProvider]
BrowserOpener = Callable[[str], bool]
InputFn = Callable[[str], str]
PasswordPromptFn = Callable[[str], str]

_URL_RE = re.compile(r"https?://[^\s<>\"']+")


def _emit_json(data: Any, *, stream: Any = None) -> None:
    target = stream or sys.stdout
    target.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mail-cli",
        description="Unified read-only CLI for Microsoft Graph (Outlook.com / M365) and IMAP mailboxes.",
    )
    parser.add_argument("--version", action="version", version=f"mail-cli {__version__}")
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=None,
        help="Override config directory (default: ~/.config/mail-cli or $MAIL_CLI_CONFIG_DIR).",
    )

    # Shared flags accepted after any subcommand too
    json_parent = argparse.ArgumentParser(add_help=False)
    json_parent.add_argument(
        "--json",
        dest="sub_json",
        action="store_true",
        default=False,
        help="Emit machine-readable JSON output.",
    )

    account_parent = argparse.ArgumentParser(add_help=False)
    account_parent.add_argument(
        "--account",
        "-a",
        default=None,
        help="Account name (defaults to the default or sole configured account).",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # doctor
    p_doctor = subparsers.add_parser(
        "doctor",
        parents=[json_parent],
        help="Check config permissions, account status, and remote connectivity.",
    )
    p_doctor.add_argument("--account", "-a", default=None, help="Inspect only one account.")
    p_doctor.add_argument(
        "--offline",
        action="store_true",
        default=False,
        help="Skip remote network connectivity checks.",
    )

    # account
    p_account = subparsers.add_parser(
        "account",
        parents=[json_parent],
        help="Manage local mail accounts (add, list, remove).",
    )
    account_sub = p_account.add_subparsers(dest="account_cmd", required=True)

    p_acc_add = account_sub.add_parser(
        "add",
        parents=[json_parent],
        help="Add a new msgraph or imap account.",
    )
    p_acc_add.add_argument("name", help="Short local identifier (e.g. outlook, 163, gmail, buaa).")
    p_acc_add.add_argument(
        "--provider",
        required=True,
        choices=["msgraph", "imap"],
        help="Mailbox backend provider.",
    )
    p_acc_add.add_argument("--email", required=True, help="Mailbox email address.")
    p_acc_add.add_argument(
        "--preset",
        choices=sorted(IMAP_PRESETS.keys()),
        default=None,
        help="Built-in IMAP server preset (for --provider imap).",
    )
    p_acc_add.add_argument("--imap-host", default=None, help="IMAP server hostname.")
    p_acc_add.add_argument("--imap-port", type=int, default=None, help="IMAP server port (default: 993).")
    p_acc_add.add_argument(
        "--no-ssl",
        action="store_true",
        default=False,
        help="Disable TLS/SSL for IMAP (not recommended).",
    )
    p_acc_add.add_argument(
        "--imap-send-id",
        action="store_true",
        default=False,
        help="Force RFC 2971 IMAP ID command (auto-enabled for 163/126/buaa).",
    )
    p_acc_add.add_argument(
        "--client-id",
        default=None,
        help="Microsoft Entra / Azure AD Application (client) ID for msgraph (or set MAIL_CLI_MSGRAPH_CLIENT_ID).",
    )
    p_acc_add.add_argument(
        "--tenant",
        default="common",
        help="Microsoft OAuth2 tenant (default: common; use consumers for personal Outlook.com only).",
    )
    p_acc_add.add_argument(
        "--default",
        action="store_true",
        default=False,
        help="Mark this account as default.",
    )
    p_acc_add.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Overwrite an existing account with the same name.",
    )
    p_acc_add.add_argument(
        "--password-env",
        default=None,
        help="Optional environment variable holding IMAP authorization code to save immediately.",
    )

    account_sub.add_parser("list", parents=[json_parent], help="List configured accounts.")

    p_acc_rm = account_sub.add_parser("remove", parents=[json_parent], help="Remove an account and its local credentials.")
    p_acc_rm.add_argument("name", help="Account name to remove.")

    # auth
    p_auth = subparsers.add_parser(
        "auth",
        parents=[json_parent],
        help="Authenticate an account (OAuth2 login or IMAP credential verification).",
    )
    auth_sub = p_auth.add_subparsers(dest="auth_cmd", required=True)
    p_auth_login = auth_sub.add_parser(
        "login",
        parents=[json_parent],
        help="Run MS Graph OAuth2 login or store/verify IMAP authorization code.",
    )
    p_auth_login.add_argument("account", help="Account name to authenticate.")
    p_auth_login.add_argument(
        "--flow",
        choices=["device-code", "pkce"],
        default="device-code",
        help="OAuth2 flow for msgraph accounts (default: device-code).",
    )
    p_auth_login.add_argument(
        "--open-web",
        action="store_true",
        default=False,
        help="Open the mailbox IMAP/app-password settings page (or OAuth2 login URL) in your browser.",
    )
    p_auth_login.add_argument(
        "--check-only",
        action="store_true",
        default=False,
        help="Verify already-saved IMAP credentials without prompting for a new password.",
    )
    p_auth_login.add_argument(
        "--password-stdin",
        action="store_true",
        default=False,
        help="Read IMAP authorization code from stdin.",
    )
    p_auth_login.add_argument(
        "--password-env",
        default=None,
        help="Read IMAP authorization code from the named environment variable.",
    )
    p_auth_login.add_argument(
        "--update-password",
        action="store_true",
        default=False,
        help="Prompt for a new IMAP authorization code (default behavior in interactive terminal).",
    )

    # folders
    subparsers.add_parser(
        "folders",
        parents=[json_parent, account_parent],
        help="List folders in a mailbox.",
    )

    # list
    p_list = subparsers.add_parser(
        "list",
        parents=[json_parent, account_parent],
        help="List messages in a folder.",
    )
    p_list.add_argument("--folder", default="INBOX", help="Folder name or ID (default: INBOX).")
    p_list.add_argument("--unread", action="store_true", default=False, help="Show unread messages only.")
    p_list.add_argument("--since", default=None, help="Filter messages since relative duration (e.g. 7d, 24h) or ISO date.")
    p_list.add_argument("--limit", type=int, default=20, help="Maximum messages to return (default: 20).")

    # search
    p_search = subparsers.add_parser(
        "search",
        parents=[json_parent, account_parent],
        help="Search messages by keyword.",
    )
    p_search.add_argument("query", help="Search query text.")
    p_search.add_argument("--folder", default=None, help="Optional folder to restrict search.")
    p_search.add_argument("--since", default=None, help="Filter messages since relative duration (e.g. 7d) or ISO date.")
    p_search.add_argument("--limit", type=int, default=20, help="Maximum messages to return (default: 20).")

    # read
    p_read = subparsers.add_parser(
        "read",
        parents=[json_parent, account_parent],
        help="Read one message (read-only; does not mark unread messages as read).",
    )
    p_read.add_argument("message_id", help="Message ID returned by `list` or `search`.")
    p_read.add_argument("--folder", default="INBOX", help="Folder name (used for bare IMAP UIDs).")
    p_read.add_argument(
        "--body-format",
        choices=["text", "markdown"],
        default="text",
        help="Body output format (default: text).",
    )

    # attachments
    p_att = subparsers.add_parser(
        "attachments",
        parents=[json_parent, account_parent],
        help="List or download attachments for one message.",
    )
    p_att.add_argument("message_id", help="Message ID returned by `list` or `search`.")
    p_att.add_argument("--folder", default="INBOX", help="Folder name (used for bare IMAP UIDs).")
    p_att.add_argument(
        "--save-dir",
        type=Path,
        default=None,
        help="Directory to download attachments into (lists metadata only if omitted).",
    )

    return parser


def _handle_account_add(args: argparse.Namespace, store: ConfigStore, as_json: bool) -> int:
    if args.provider == "imap":
        preset_key = args.preset or ("custom" if args.imap_host else None)
        if not preset_key:
            raise ConfigError(
                "For --provider imap, specify --preset (163|126|gmail|qq|buaa|custom) or --imap-host."
            )
        preset = get_imap_preset(preset_key)
        host = args.imap_host or preset.host
        if not host:
            raise ConfigError("IMAP hostname is required. Pass --imap-host <host>.")
        port = args.imap_port if args.imap_port is not None else preset.port
        use_ssl = not args.no_ssl if args.no_ssl else preset.use_ssl
        send_id = bool(args.imap_send_id or preset.send_id)

        account = AccountConfig(
            name=args.name,
            provider="imap",
            email=args.email,
            default=args.default,
            preset=preset.name,
            imap_host=host,
            imap_port=port,
            imap_use_ssl=use_ssl,
            imap_send_id=send_id,
        )
    else:
        client_id = args.client_id or os.environ.get("MAIL_CLI_MSGRAPH_CLIENT_ID", "").strip()
        if not client_id:
            raise ConfigError(
                "For --provider msgraph, pass --client-id <azure-app-client-id> or set MAIL_CLI_MSGRAPH_CLIENT_ID."
            )
        account = AccountConfig(
            name=args.name,
            provider="msgraph",
            email=args.email,
            default=args.default,
            msgraph_client_id=client_id,
            msgraph_tenant=args.tenant,
            msgraph_scopes=list(DEFAULT_SCOPES),
        )

    saved = store.add_account(account, replace=args.force)

    saved_password = False
    if saved.provider == "imap" and args.password_env:
        secret = os.environ.get(args.password_env, "")
        if not secret:
            raise ConfigError(f"Environment variable {args.password_env!r} is empty or unset.")
        preset_meta = get_preset_for_account(saved.preset, saved.imap_host)
        cleaned = sanitize_imap_secret(
            secret,
            strip_internal_spaces=bool(preset_meta and preset_meta.strip_internal_spaces),
        )
        store.save_credentials(saved.name, {"username": saved.email, "password": cleaned})
        saved_password = True

    result = {
        "status": "added",
        "account": saved.to_dict(),
        "credentials_saved": saved_password,
        "next_step": f"mail-cli auth login {saved.name}",
    }
    if as_json:
        _emit_json(result)
    else:
        print(f"Added account '{saved.name}' ({saved.provider}: {saved.email}).")
        if saved_password:
            print(f"Credentials saved to {store.credential_path(saved.name)} (0600).")
        print(f"Next step: mail-cli auth login {saved.name}")
    return 0


def _handle_account_list(store: ConfigStore, as_json: bool) -> int:
    accounts = store.load_accounts()
    rows_json = []
    rows_table = []
    for acc in accounts:
        creds = store.load_credentials(acc.name)
        has_creds = bool(creds)
        endpoint = (
            f"{acc.imap_host}:{acc.imap_port}"
            if acc.provider == "imap"
            else f"graph:{acc.msgraph_tenant}"
        )
        rows_json.append(
            {
                **acc.to_dict(),
                "has_credentials": has_creds,
            }
        )
        rows_table.append(
            [
                f"{acc.name}{'*' if acc.default else ''}",
                acc.provider,
                acc.email,
                endpoint,
                "configured" if has_creds else "not logged in",
            ]
        )

    if as_json:
        _emit_json({"accounts": rows_json, "count": len(rows_json)})
    else:
        if not rows_table:
            print("No accounts configured. Run `mail-cli account add --help` to get started.")
        else:
            print(render_table(["NAME", "PROVIDER", "EMAIL", "ENDPOINT", "AUTH"], rows_table))
    return 0


def _handle_account_remove(args: argparse.Namespace, store: ConfigStore, as_json: bool) -> int:
    removed = store.remove_account(args.name)
    if as_json:
        _emit_json({"status": "removed", "account": removed.name})
    else:
        print(f"Removed account '{removed.name}' and its local credentials.")
    return 0


def _verify_imap_connection(
    provider: MailProvider,
    username: str,
    password: str,
) -> dict[str, Any]:
    """Verify IMAP credentials in memory before persisting to disk."""
    sig = inspect.signature(provider.check_connection)
    if "credentials_override" in sig.parameters:
        return provider.check_connection(credentials_override=(username, password))  # type: ignore[call-arg]
    return provider.check_connection()


def _open_url_safely(url: str, browser_opener: BrowserOpener) -> bool:
    try:
        return bool(browser_opener(url))
    except Exception:
        return False


def _handle_auth_login(
    args: argparse.Namespace,
    store: ConfigStore,
    provider_factory: ProviderFactory,
    as_json: bool,
    *,
    browser_opener: BrowserOpener = webbrowser.open,
    input_fn: InputFn = input,
    password_prompt_fn: PasswordPromptFn = getpass.getpass,
    is_tty: bool | None = None,
) -> int:
    account = store.get_account(args.account)
    provider = provider_factory(account, store)
    tty_mode = sys.stdin.isatty() if is_tty is None else is_tty

    if account.provider == "msgraph":
        if not isinstance(provider, MsGraphProvider):
            raise ConfigError("Unexpected provider instance for msgraph account.")

        opened_once = [False]

        def _prompt(message: str) -> None:
            print(message, file=sys.stderr, flush=True)
            if args.open_web and not opened_once[0]:
                match = _URL_RE.search(message)
                if match:
                    opened_once[0] = True
                    url = match.group(0).rstrip(".,)")
                    if _open_url_safely(url, browser_opener):
                        print(f"已在浏览器打开授权页: {url}", file=sys.stderr, flush=True)

        if args.flow == "pkce":
            info = provider.login_pkce(on_prompt=_prompt)
        else:
            info = provider.login_device_code(on_prompt=_prompt)

        check = provider.check_connection()
        payload = {
            "status": "authenticated",
            "account": account.name,
            "provider": "msgraph",
            "auth": info,
            "connection": check,
        }
        if as_json:
            _emit_json(payload)
        else:
            print(f"Authenticated '{account.name}' via Microsoft Graph ({args.flow}).")
            print(f"Token saved to {store.credential_path(account.name)} (0600).")
        return 0

    # IMAP login flow
    preset = get_preset_for_account(account.preset, account.imap_host)
    strip_spaces = bool(preset and preset.strip_internal_spaces)
    web_url = preset.web_url if preset else ""
    secret_label = preset.secret_label if preset else "IMAP 客户端授权码 / 专用密码"

    if args.check_only:
        check = provider.check_connection()
        payload = {
            "status": "authenticated",
            "account": account.name,
            "provider": "imap",
            "connection": check,
        }
        if as_json:
            _emit_json(payload)
        else:
            print(f"Verified saved IMAP credentials for '{account.name}' ({account.imap_host}:{account.imap_port}).")
        return 0

    if args.open_web and web_url:
        opened = _open_url_safely(web_url, browser_opener)
        if not as_json:
            if opened:
                print(f"已在默认浏览器打开设置页: {web_url}", file=sys.stderr)
            else:
                print(f"请手动在浏览器打开设置页: {web_url}", file=sys.stderr)

    raw_password: str | None = None
    if args.password_env:
        raw_password = os.environ.get(args.password_env, "")
        if not raw_password:
            raise AuthError(f"Environment variable {args.password_env!r} is empty or unset.")
    elif args.password_stdin:
        raw_password = sys.stdin.read()
        if not raw_password.strip():
            raise AuthError("No password received on stdin.")
    else:
        if not tty_mode:
            existing = store.load_credentials(account.name)
            if existing and existing.get("password") and not args.update_password:
                check = provider.check_connection()
                payload = {
                    "status": "authenticated",
                    "account": account.name,
                    "provider": "imap",
                    "connection": check,
                }
                if as_json:
                    _emit_json(payload)
                else:
                    print(f"Verified IMAP login for '{account.name}' ({account.imap_host}:{account.imap_port}).")
                return 0
            raise AuthError(
                "No IMAP authorization code saved and stdin is non-interactive. "
                "Use --password-env VAR or --password-stdin."
            )

        if not as_json:
            print(
                f"正在配置 IMAP 账号 '{account.name}' ({account.email} -> {account.imap_host}:{account.imap_port})",
                file=sys.stderr,
            )
            print(f"需要填写: {secret_label}", file=sys.stderr)
            if preset and preset.auth_steps:
                for step in preset.auth_steps:
                    print(f"  {step}", file=sys.stderr)
            if web_url and not args.open_web:
                try:
                    answer = input_fn(f"是否现在用浏览器打开 {web_url} 获取授权码？[y/N]: ").strip().lower()
                except EOFError:
                    answer = ""
                if answer in {"y", "yes"}:
                    if _open_url_safely(web_url, browser_opener):
                        print(f"已打开浏览器: {web_url}", file=sys.stderr)
                    else:
                        print(f"无法自动唤起浏览器，请手动访问: {web_url}", file=sys.stderr)

        raw_password = password_prompt_fn(f"请输入 {secret_label} ({account.email}): ")

    password = sanitize_imap_secret(raw_password, strip_internal_spaces=strip_spaces)
    if not password:
        raise AuthError("输入的授权码 / 密码为空，已取消保存。")

    # IMPORTANT: Verify credentials BEFORE writing them to disk so failed attempts never pollute credentials/<name>.json.
    check = _verify_imap_connection(provider, account.email, password)
    store.save_credentials(account.name, {"username": account.email, "password": password})

    payload = {
        "status": "authenticated",
        "account": account.name,
        "provider": "imap",
        "connection": check,
    }
    if as_json:
        _emit_json(payload)
    else:
        print(f"Verified IMAP login for '{account.name}' ({account.imap_host}:{account.imap_port}).")
        print(f"Credentials stored at {store.credential_path(account.name)} (0600).")
    return 0


def _handle_doctor(
    args: argparse.Namespace,
    store: ConfigStore,
    provider_factory: ProviderFactory,
    as_json: bool,
) -> int:
    perm_checks = store.check_permissions()
    all_accounts = store.load_accounts()
    if args.account:
        accounts = [store.get_account(args.account)]
    else:
        accounts = all_accounts

    account_reports: list[dict[str, Any]] = []
    overall_ok = all(item["ok"] for item in perm_checks)

    for acc in accounts:
        creds = store.load_credentials(acc.name)
        report: dict[str, Any] = {
            "name": acc.name,
            "provider": acc.provider,
            "email": acc.email,
            "default": acc.default,
            "credentials_present": bool(creds),
            "ok": True,
        }
        if not creds:
            report["ok"] = False
            report["status"] = "missing_credentials"
            report["detail"] = f"Run `mail-cli auth login {acc.name}` to configure credentials."
            overall_ok = False
        elif acc.provider == "msgraph":
            expires_at = float(creds.get("expires_at") or 0)
            has_refresh = bool(creds.get("refresh_token"))
            expired = expires_at > 0 and time.time() >= expires_at
            report["token_expired"] = expired
            report["has_refresh_token"] = has_refresh
            if expired and not has_refresh:
                report["ok"] = False
                report["status"] = "token_expired"
                overall_ok = False
            elif args.offline:
                report["status"] = "credentials_ok_offline"
            else:
                try:
                    conn = provider_factory(acc, store).check_connection()
                    report["status"] = "connected"
                    report["connection"] = conn
                except MailCLIError as exc:
                    report["ok"] = False
                    report["status"] = "connection_failed"
                    report["detail"] = str(exc)
                    overall_ok = False
        else:
            if not creds.get("password"):
                report["ok"] = False
                report["status"] = "missing_password"
                overall_ok = False
            elif args.offline:
                report["status"] = "credentials_ok_offline"
            else:
                try:
                    conn = provider_factory(acc, store).check_connection()
                    report["status"] = "connected"
                    report["connection"] = conn
                except MailCLIError as exc:
                    report["ok"] = False
                    report["status"] = "connection_failed"
                    report["detail"] = str(exc)
                    overall_ok = False

        account_reports.append(report)

    result = {
        "ok": overall_ok,
        "version": __version__,
        "config_dir": str(store.config_dir),
        "permissions": perm_checks,
        "accounts": account_reports,
    }

    if as_json:
        _emit_json(result)
    else:
        print(f"mail-cli {__version__} doctor ({'OK' if overall_ok else 'ISSUES FOUND'})")
        print(f"Config directory: {store.config_dir}")
        for item in perm_checks:
            state = "OK" if item["ok"] else "WARN"
            actual = item["actual"] or "not created yet"
            print(f"  [{state}] {item['kind']}: {item['path']} (mode={actual}, expected={item['expected']})")
        if not account_reports:
            print("Accounts: none configured yet.")
        else:
            print("Accounts:")
            for rep in account_reports:
                state = "OK" if rep["ok"] else "FAIL"
                extra = f" - {rep['detail']}" if rep.get("detail") else ""
                print(f"  [{state}] {rep['name']} ({rep['provider']}, {rep['email']}): {rep['status']}{extra}")

    return 0 if overall_ok else 1


def _handle_folders(
    args: argparse.Namespace,
    store: ConfigStore,
    provider_factory: ProviderFactory,
    as_json: bool,
) -> int:
    account = store.get_account(args.account)
    folders = provider_factory(account, store).list_folders()

    if as_json:
        _emit_json({"account": account.name, "folders": [f.to_dict() for f in folders]})
    else:
        if not folders:
            print("No folders found.")
        else:
            rows = [
                [
                    f.name,
                    f.display_name,
                    "-" if f.total_count is None else str(f.total_count),
                    "-" if f.unread_count is None else str(f.unread_count),
                ]
                for f in folders
            ]
            print(render_table(["NAME", "DISPLAY", "TOTAL", "UNREAD"], rows))
    return 0


def _handle_list(
    args: argparse.Namespace,
    store: ConfigStore,
    provider_factory: ProviderFactory,
    as_json: bool,
) -> int:
    account = store.get_account(args.account)
    since_dt = parse_since(args.since) if args.since else None
    if args.limit <= 0:
        raise ConfigError("--limit must be a positive integer.")

    messages = provider_factory(account, store).list_messages(
        folder=args.folder,
        unread=args.unread,
        since=since_dt,
        limit=args.limit,
    )

    if as_json:
        _emit_json(
            {
                "account": account.name,
                "folder": args.folder,
                "count": len(messages),
                "messages": [m.to_dict() for m in messages],
            }
        )
    else:
        if not messages:
            print(f"No messages found in {args.folder}.")
        else:
            rows = [
                [
                    m.id,
                    "U" if not m.is_read else " ",
                    format_short_date(m.date),
                    m.sender.name or m.sender.address,
                    m.subject or "(no subject)",
                ]
                for m in messages
            ]
            print(render_table(["ID", "ST", "DATE", "FROM", "SUBJECT"], rows, max_widths=[24, 2, 16, 24, 52]))
    return 0


def _handle_search(
    args: argparse.Namespace,
    store: ConfigStore,
    provider_factory: ProviderFactory,
    as_json: bool,
) -> int:
    account = store.get_account(args.account)
    since_dt = parse_since(args.since) if args.since else None
    if args.limit <= 0:
        raise ConfigError("--limit must be a positive integer.")

    messages = provider_factory(account, store).search_messages(
        args.query,
        folder=args.folder,
        since=since_dt,
        limit=args.limit,
    )

    if as_json:
        _emit_json(
            {
                "account": account.name,
                "query": args.query,
                "folder": args.folder,
                "count": len(messages),
                "messages": [m.to_dict() for m in messages],
            }
        )
    else:
        if not messages:
            print(f"No messages matched {args.query!r}.")
        else:
            rows = [
                [
                    m.id,
                    "U" if not m.is_read else " ",
                    format_short_date(m.date),
                    m.sender.name or m.sender.address,
                    m.subject or "(no subject)",
                ]
                for m in messages
            ]
            print(render_table(["ID", "ST", "DATE", "FROM", "SUBJECT"], rows, max_widths=[24, 2, 16, 24, 52]))
    return 0


def _handle_read(
    args: argparse.Namespace,
    store: ConfigStore,
    provider_factory: ProviderFactory,
    as_json: bool,
) -> int:
    account = store.get_account(args.account)
    detail = provider_factory(account, store).read_message(args.message_id, folder=args.folder)

    if as_json:
        _emit_json(detail.to_dict(body_format=args.body_format))
    else:
        print(f"ID:      {detail.id}")
        print(f"Account: {detail.account} ({detail.folder})")
        print(f"From:    {detail.sender.format()}")
        if detail.to:
            print(f"To:      {', '.join(a.format() for a in detail.to)}")
        if detail.cc:
            print(f"Cc:      {', '.join(a.format() for a in detail.cc)}")
        print(f"Date:    {detail.date}")
        print(f"Subject: {detail.subject or '(no subject)'}")
        if detail.attachments:
            att_summary = ", ".join(f"{a.filename} ({format_size(a.size)})" for a in detail.attachments)
            print(f"Attach:  {att_summary}")
        print("-" * 72)
        body = detail.body_markdown if args.body_format == "markdown" else detail.body_text
        print(body)
    return 0


def _handle_attachments(
    args: argparse.Namespace,
    store: ConfigStore,
    provider_factory: ProviderFactory,
    as_json: bool,
) -> int:
    account = store.get_account(args.account)
    provider = provider_factory(account, store)

    if args.save_dir is not None:
        saved = provider.download_attachments(args.message_id, args.save_dir, folder=args.folder)
        if as_json:
            _emit_json(
                {
                    "account": account.name,
                    "message_id": args.message_id,
                    "save_dir": str(args.save_dir),
                    "saved": saved,
                }
            )
        else:
            if not saved:
                print("No downloadable attachments found.")
            else:
                for item in saved:
                    print(f"Saved: {item['saved_path']} ({format_size(item['size'])})")
        return 0

    attachments = provider.list_attachments(args.message_id, folder=args.folder)
    if as_json:
        _emit_json(
            {
                "account": account.name,
                "message_id": args.message_id,
                "count": len(attachments),
                "attachments": [a.to_dict() for a in attachments],
            }
        )
    else:
        if not attachments:
            print("No attachments.")
        else:
            rows = [
                [a.id, a.filename, a.content_type, format_size(a.size), "inline" if a.is_inline else "file"]
                for a in attachments
            ]
            print(render_table(["ID", "FILENAME", "TYPE", "SIZE", "KIND"], rows))
    return 0


def main(
    argv: list[str] | None = None,
    *,
    provider_factory: ProviderFactory = create_provider,
    browser_opener: BrowserOpener = webbrowser.open,
    input_fn: InputFn = input,
    password_prompt_fn: PasswordPromptFn = getpass.getpass,
    is_tty: bool | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False) or getattr(args, "sub_json", False))
    store = ConfigStore(config_dir=args.config_dir)

    try:
        if args.command == "doctor":
            return _handle_doctor(args, store, provider_factory, as_json)
        if args.command == "account":
            if args.account_cmd == "add":
                return _handle_account_add(args, store, as_json)
            if args.account_cmd == "list":
                return _handle_account_list(store, as_json)
            if args.account_cmd == "remove":
                return _handle_account_remove(args, store, as_json)
        if args.command == "auth" and args.auth_cmd == "login":
            return _handle_auth_login(
                args,
                store,
                provider_factory,
                as_json,
                browser_opener=browser_opener,
                input_fn=input_fn,
                password_prompt_fn=password_prompt_fn,
                is_tty=is_tty,
            )
        if args.command == "folders":
            return _handle_folders(args, store, provider_factory, as_json)
        if args.command == "list":
            return _handle_list(args, store, provider_factory, as_json)
        if args.command == "search":
            return _handle_search(args, store, provider_factory, as_json)
        if args.command == "read":
            return _handle_read(args, store, provider_factory, as_json)
        if args.command == "attachments":
            return _handle_attachments(args, store, provider_factory, as_json)

        raise ConfigError(f"Unsupported command: {args.command}")
    except (MailCLIError, ValueError) as exc:
        code = getattr(exc, "code", "INVALID_ARGUMENT")
        if as_json:
            _emit_json({"error": {"code": code, "message": str(exc)}}, stream=sys.stderr)
        else:
            print(f"Error [{code}]: {exc}", file=sys.stderr)
        return 1
