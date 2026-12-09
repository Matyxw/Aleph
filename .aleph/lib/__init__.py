"""Aleph Core Library Package (Puente de hooks de Antigravity en `.aleph/lib`)."""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from . import aleph_mcp_server

_EXPORTED_MODULES = ("aleph_mcp_server",)


def __getattr__(name: str):
    if name in _EXPORTED_MODULES:
        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = list(_EXPORTED_MODULES)
