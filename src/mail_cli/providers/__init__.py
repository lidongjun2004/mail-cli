"""Provider factory for mail-cli."""

from __future__ import annotations

from mail_cli.config import ConfigStore
from mail_cli.errors import ConfigError
from mail_cli.models import AccountConfig
from mail_cli.providers.base import MailProvider
from mail_cli.providers.imap_provider import ImapProvider
from mail_cli.providers.msgraph_provider import MsGraphProvider


def create_provider(account: AccountConfig, store: ConfigStore) -> MailProvider:
    """Instantiate the concrete MailProvider for an account configuration."""
    if account.provider == "imap":
        return ImapProvider(account, store)
    if account.provider == "msgraph":
        return MsGraphProvider(account, store)
    raise ConfigError(f"Unsupported provider {account.provider!r} for account {account.name!r}.")
