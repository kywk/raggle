"""Consumers written before the rename must keep working."""

import os
import subprocess
import sys

import pytest

from raggle.embeddings import configured_provider
from raggle.settings import setting


def test_old_import_gives_the_same_objects():
    from dogstack.access import ReaderIdentity
    from dogstack.store import SnapshotRef
    import dogstack.graph
    import raggle.access
    import raggle.graph
    import raggle.store

    assert ReaderIdentity is raggle.access.ReaderIdentity
    assert SnapshotRef is raggle.store.SnapshotRef
    assert dogstack.graph.locate_error is raggle.graph.locate_error


def test_old_settings_apply_until_the_new_name_is_set(monkeypatch):
    for name in ("BASE_URL", "MODEL", "DIMENSIONS"):
        monkeypatch.delenv(f"RAGGLE_EMBED_{name}", raising=False)
    monkeypatch.setenv("DOGSTACK_EMBED_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("DOGSTACK_EMBED_MODEL", "old")
    monkeypatch.setenv("DOGSTACK_EMBED_DIMENSIONS", "4")
    assert configured_provider().model == "old"
    monkeypatch.setenv("RAGGLE_EMBED_MODEL", "new")
    assert configured_provider().model == "new"
    monkeypatch.setenv("RAGGLE_EMBED_MODEL", "")
    assert setting("EMBED_MODEL") == ""


@pytest.mark.parametrize("name", ["raggle", "dogstack"])
def test_both_names_run_the_command(name):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("RAGGLE_", "DOGSTACK_"))}
    result = subprocess.run([sys.executable, "-m", name, "find", "--help"], env=env, capture_output=True, text=True)
    assert result.returncode == 0 and "Defaults to RAGGLE_CONSUMER" in result.stdout, result.stderr
