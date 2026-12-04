# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1052: los campos requeridos solo con espacios cuentan como faltantes.

Las celdas XLSX/ODS pueden contener espacios; el adaptador debe rechazar la
fila antes de persistir una cuenta sin código, nombre ni clasificación útiles.
"""

from __future__ import annotations

import pytest

from cacao_accounting.imports.adapters.chart_of_accounts import ChartOfAccountsAdapter


@pytest.mark.parametrize(
    "row",
    [
        pytest.param({"codigo": " ", "nombre": "   ", "clasificacion": "\t"}, id="solo-espacios"),
        pytest.param({"codigo": None, "nombre": "", "clasificacion": "  "}, id="vacios-y-espacios"),
    ],
)
def test_required_fields_with_only_blanks_are_rejected(row):
    """Whitespace and empty values produce the exact required-field errors."""
    adapter = ChartOfAccountsAdapter()

    errors = adapter.validate_row(row)

    assert errors == [
        "Columna requerida faltante: codigo",
        "Columna requerida faltante: nombre",
        "Columna requerida faltante: clasificacion",
    ]


def test_valid_required_fields_still_pass():
    """A fully populated row has no missing-column errors."""
    adapter = ChartOfAccountsAdapter()

    assert not adapter.validate_row({"codigo": "1101", "nombre": "Caja", "clasificacion": "activo"})
