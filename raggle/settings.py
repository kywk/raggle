"""Environment settings. The DOGSTACK_ names from before the rename still work."""

import os


def setting(name: str, default: str | None = None) -> str | None:
    return os.environ.get(f"RAGGLE_{name}", os.environ.get(f"DOGSTACK_{name}", default))
