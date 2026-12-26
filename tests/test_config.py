"""Tests for secure local configuration and 0700/0600 permission enforcement."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from mail_cli.config import ConfigStore, validate_account_name
from mail_cli.errors import ConfigError, NotFoundError
from mail_cli.models import AccountConfig


def test_permissions_enforced_on_write(tmp_path: Path) -> None:
    store = ConfigStore(config_dir=tmp_path / "mail-cli-cfg")
    account = AccountConfig(
        name="work",
        provider="imap",
        email="alice@example.com",
        preset="163",
        imap_host="imap.163.com",
        imap_port=993,
        imap_send_id=True,
    )
    store.add_account(account)
    cred_path = store.save_credentials(
        "work",
        {"username": "alice@example.com", "password": "placeholder-app-password"},
    )

    assert stat.S_IMODE(store.config_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.credentials_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.accounts_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(cred_path.stat().st_mode) == 0o600

    checks = store.check_permissions()
    assert checks
    assert all(item["ok"] for item in checks)


def test_doctor_detects_loose_credential_permissions(tmp_path: Path) -> None:
    store = ConfigStore(config_dir=tmp_path / "cfg")
    cred_path = store.save_credentials("outlook", {"access_token": "placeholder-access-token"})
    os.chmod(cred_path, 0o644)

    checks = store.check_permissions()
    cred_check = next(c for c in checks if c["path"] == str(cred_path))
    assert cred_check["ok"] is False
    assert cred_check["actual"] == "0o644"
    assert cred_check["expected"] == "0o600"


def test_account_crud_and_default_selection(tmp_path: Path) -> None:
    store = ConfigStore(config_dir=tmp_path / "cfg")

    a1 = store.add_account(
        AccountConfig(name="first", provider="imap", email="one@example.com", imap_host="imap.example.com")
    )
    assert a1.default is True

    a2 = store.add_account(
        AccountConfig(
            name="second",
            provider="msgraph",
            email="two@example.com",
            msgraph_client_id="00000000-0000-0000-0000-000000000000",
            default=True,
        )
    )
    assert a2.default is True
    assert store.get_account().name == "second"

    store.save_credentials("second", {"access_token": "placeholder-token"})
    assert store.credential_path("second").exists()

    store.remove_account("second")
    assert not store.credential_path("second").exists()
    assert store.get_account().name == "first"

    with pytest.raises(NotFoundError):
        store.remove_account("nonexistent")


def test_validate_account_name_blocks_traversal() -> None:
    assert validate_account_name("buaa-mail_01.main") == "buaa-mail_01.main"
    for bad in ("../escape", "/abs", "", "has space", ".hidden"):
        with pytest.raises(ConfigError):
            validate_account_name(bad)
