# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Moreno Reyes
"""Identidad textual canónica de los valores dimensionales (#1340)."""

from __future__ import annotations

import unicodedata

from cacao_accounting.i18n import _


def normalize_dimension_value(value: str) -> str:
    """Genera la clave NFC, sin espacios extremos y con ``casefold``.

    Conserva tildes, puntuación y guiones. Las secuencias de espacios en blanco
    Unicode se colapsan a un espacio ASCII para que la comparación no dependa de
    la collation del motor.
    """
    normalized = unicodedata.normalize("NFC", value)
    normalized = " ".join(normalized.split())
    normalized = unicodedata.normalize("NFC", normalized.casefold())
    if not normalized:
        raise ValueError(_("El valor de dimensión no puede estar vacío."))
    return normalized
