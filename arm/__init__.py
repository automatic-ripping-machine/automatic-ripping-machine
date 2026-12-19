from __future__ import annotations

import importlib
from typing import Any

_LAZY_SUBMODULES = frozenset(
    {"config", "ripper", "ui", "db", "models", "core", "platform", "cli"}
)


def __getattr__(name: str) -> Any:
    if name in _LAZY_SUBMODULES:
        return importlib.import_module(f"arm.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
