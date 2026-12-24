"""The old import name of raggle, kept until every consumer has moved."""

from importlib import import_module
import sys

# The same module objects, so that types from both names are equal.
for _name in ("access", "analyze", "catalog", "cli", "deployment", "embeddings", "graph", "metadata",
              "read", "search", "snapshot", "store"):
    globals()[_name] = sys.modules[f"{__name__}.{_name}"] = import_module(f"raggle.{_name}")
