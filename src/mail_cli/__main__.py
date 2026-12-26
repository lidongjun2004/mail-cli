"""Allow running via `python -m mail_cli`."""

from mail_cli.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
