# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Fachada de compatibilidad para el módulo inventario."""

from __future__ import annotations

from typing import Any

from cacao_accounting.inventario import routes as _routes
from cacao_accounting.inventario import services as _services
from cacao_accounting.inventario.service import InsufficientStockError as InsufficientStockError  # noqa: F401

from cacao_accounting.inventario.routes import (  # noqa: F401
    inventario as inventario,
)

_MODULES = (_services, _routes)


def __getattr__(name: str) -> Any:
    """Devuelve un símbolo histórico desde su módulo extraído."""
    for module in _MODULES:
        if hasattr(module, name):
            return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    """Enumera símbolos propios y los mantenidos por compatibilidad."""
    return sorted(set(globals()) | {name for module in _MODULES for name in dir(module)})
