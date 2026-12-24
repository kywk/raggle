"""Environment settings."""

import os


def setting(name: str, default: str | None = None) -> str | None:
    return os.environ.get(f"RAGGLE_{name}", default)
