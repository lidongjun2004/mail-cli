"""Secure local configuration and credential store (~/.config/mail-cli)."""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mail_cli.errors import ConfigError, NotFoundError
from mail_cli.models import AccountConfig

ACCOUNT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DIR_MODE = 0o700
FILE_MODE = 0o600


def validate_account_name(name: str) -> str:
    """Ensure account name is safe for filenames and CLI identifiers."""
    cleaned = name.strip()
    if not ACCOUNT_NAME_RE.match(cleaned):
        raise ConfigError(
            f"Invalid account name {name!r}. Use 1-64 characters from [A-Za-z0-9._-], starting with a letter or digit."
        )
    return cleaned


def default_config_dir() -> Path:
    """Resolve mail-cli config directory (overrideable via MAIL_CLI_CONFIG_DIR)."""
    override = os.environ.get("MAIL_CLI_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "mail-cli"


def _atomic_write_json(path: Path, payload: Any, *, mode: int = FILE_MODE) -> None:
    """Atomically write JSON with restrictive permissions before replacing target."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, DIR_MODE)

    data = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp_path, path)
        os.chmod(path, mode)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _mode_octal(path: Path) -> str:
    return oct(stat.S_IMODE(path.stat().st_mode))


def _is_mode_exact(path: Path, expected: int) -> bool:
    return stat.S_IMODE(path.stat().st_mode) == expected


class ConfigStore:
    """Manages ~/.config/mail-cli/accounts.json and credentials/<account>.json."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = (config_dir or default_config_dir()).expanduser()
        self.accounts_file = self.config_dir / "accounts.json"
        self.credentials_dir = self.config_dir / "credentials"

    def ensure_dirs(self) -> None:
        """Create config and credential directories with 0700 permissions."""
        self.config_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.config_dir, DIR_MODE)
        self.credentials_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.credentials_dir, DIR_MODE)

    def credential_path(self, account_name: str) -> Path:
        safe = validate_account_name(account_name)
        return self.credentials_dir / f"{safe}.json"

    def load_accounts(self) -> list[AccountConfig]:
        if not self.accounts_file.exists():
            return []
        try:
            raw = json.loads(self.accounts_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Failed to read {self.accounts_file}: {exc}") from exc

        items = raw.get("accounts", []) if isinstance(raw, dict) else []
        if not isinstance(items, list):
            raise ConfigError(f"Malformed accounts file: {self.accounts_file}")
        return [AccountConfig.from_dict(item) for item in items]

    def save_accounts(self, accounts: list[AccountConfig]) -> None:
        self.ensure_dirs()
        payload = {
            "version": 1,
            "accounts": [acc.to_dict() for acc in accounts],
        }
        _atomic_write_json(self.accounts_file, payload, mode=FILE_MODE)

    def add_account(self, account: AccountConfig, *, replace: bool = False) -> AccountConfig:
        account.name = validate_account_name(account.name)
        if not account.created_at:
            account.created_at = datetime.now(UTC).isoformat()

        accounts = self.load_accounts()
        existing_idx = next((i for i, a in enumerate(accounts) if a.name == account.name), None)
        if existing_idx is not None and not replace:
            raise ConfigError(
                f"Account {account.name!r} already exists. Remove it first or pass --force to replace."
            )

        if not accounts:
            account.default = True
        elif account.default:
            for item in accounts:
                item.default = False

        if existing_idx is not None:
            accounts[existing_idx] = account
        else:
            accounts.append(account)

        self.save_accounts(accounts)
        return account

    def remove_account(self, name: str) -> AccountConfig:
        safe = validate_account_name(name)
        accounts = self.load_accounts()
        removed: AccountConfig | None = None
        remaining: list[AccountConfig] = []
        for acc in accounts:
            if acc.name == safe:
                removed = acc
            else:
                remaining.append(acc)

        if removed is None:
            raise NotFoundError(f"Account {safe!r} not found.")

        if removed.default and remaining:
            remaining[0].default = True

        self.save_accounts(remaining)
        cred_file = self.credential_path(safe)
        if cred_file.exists():
            cred_file.unlink()
        return removed

    def get_account(self, name: str | None = None) -> AccountConfig:
        accounts = self.load_accounts()
        if not accounts:
            raise NotFoundError(
                "No accounts configured yet. Run `mail-cli account add` first."
            )

        if name is not None:
            safe = validate_account_name(name)
            for acc in accounts:
                if acc.name == safe:
                    return acc
            raise NotFoundError(f"Account {safe!r} not found.")

        for acc in accounts:
            if acc.default:
                return acc
        if len(accounts) == 1:
            return accounts[0]
        names = ", ".join(acc.name for acc in accounts)
        raise ConfigError(
            f"Multiple accounts exist ({names}) and none is marked default. Pass --account <name>."
        )

    def load_credentials(self, account_name: str) -> dict[str, Any] | None:
        path = self.credential_path(account_name)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Failed to read credential file {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"Malformed credential file: {path}")
        return data

    def save_credentials(self, account_name: str, data: dict[str, Any]) -> Path:
        self.ensure_dirs()
        path = self.credential_path(account_name)
        _atomic_write_json(path, data, mode=FILE_MODE)
        return path

    def check_permissions(self) -> list[dict[str, Any]]:
        """Inspect directory and file modes under config_dir for doctor diagnostics."""
        checks: list[dict[str, Any]] = []

        if not self.config_dir.exists():
            checks.append(
                {
                    "path": str(self.config_dir),
                    "kind": "directory",
                    "expected": "0o700",
                    "actual": None,
                    "ok": True,
                    "note": "Config directory does not exist yet (will be created with 0700 on first write).",
                }
            )
            return checks

        checks.append(
            {
                "path": str(self.config_dir),
                "kind": "directory",
                "expected": "0o700",
                "actual": _mode_octal(self.config_dir),
                "ok": _is_mode_exact(self.config_dir, DIR_MODE),
            }
        )

        if self.credentials_dir.exists():
            checks.append(
                {
                    "path": str(self.credentials_dir),
                    "kind": "directory",
                    "expected": "0o700",
                    "actual": _mode_octal(self.credentials_dir),
                    "ok": _is_mode_exact(self.credentials_dir, DIR_MODE),
                }
            )

        if self.accounts_file.exists():
            checks.append(
                {
                    "path": str(self.accounts_file),
                    "kind": "file",
                    "expected": "0o600",
                    "actual": _mode_octal(self.accounts_file),
                    "ok": _is_mode_exact(self.accounts_file, FILE_MODE),
                }
            )

        if self.credentials_dir.exists():
            for cred_file in sorted(self.credentials_dir.glob("*.json")):
                checks.append(
                    {
                        "path": str(cred_file),
                        "kind": "credential",
                        "expected": "0o600",
                        "actual": _mode_octal(cred_file),
                        "ok": _is_mode_exact(cred_file, FILE_MODE),
                    }
                )

        return checks
