# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1506: una fecha DD/MM o MM/DD ambigua del extracto se rechaza.

La importación no debe elegir el día por el orden de la lista de formatos. Si
el archivo no declara un formato explícito, la fila se rechaza con el valor
original y el servicio la ubica por número de fila.
"""

from __future__ import annotations

from datetime import date

import pytest

from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter
from cacao_accounting.imports.utils.dates import parse_import_date


def _row(posting_date: str) -> dict[str, str]:
    """Fila mínima de extracto con una fecha a validar."""
    return {
        "bank_account_id": "cuenta-inexistente",
        "posting_date": posting_date,
        "reference_number": "REF-1506",
        "description": "Movimiento de prueba",
        "deposit": "10",
        "withdrawal": "",
    }


@pytest.mark.parametrize("value", ["03/04/2026", "04/03/2026"])
def test_fechas_validas_en_ambos_ordenes_se_rechazan(value: str) -> None:
    """El mismo texto admite dos días distintos y no se interpreta en silencio."""
    with pytest.raises(ValueError):
        parse_import_date(value, field="fecha bancaria")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("13/04/2026", date(2026, 4, 13)),
        ("04/13/2026", date(2026, 4, 13)),
        ("2026-04-13", date(2026, 4, 13)),
    ],
)
def test_fechas_inequivocas_conservan_el_dia(value: str, expected: date) -> None:
    """Solo se rechaza la ambigüedad; DD/MM, MM/DD e ISO inequívocos siguen."""
    assert parse_import_date(value, field="fecha bancaria") == expected


def test_el_adaptador_reporta_el_valor_original(app, entorno_contable) -> None:
    """El error de fila identifica la fecha ambigua tal como llegó del archivo."""
    del entorno_contable
    adapter = BankStatementAdapter()
    with app.app_context():
        errors = adapter.validate_row(_row("03/04/2026"))

    assert any("Fecha bancaria inválida: 03/04/2026" in error for error in errors)
    assert not any("Cuenta bancaria" in error and "inválida" in error for error in errors)


def test_el_adaptador_no_reporta_fecha_para_un_valor_inequivoco(app, entorno_contable) -> None:
    """Una fecha válida en un solo orden no dispara el error de fecha."""
    del entorno_contable
    adapter = BankStatementAdapter()
    with app.app_context():
        errors = adapter.validate_row(_row("13/04/2026"))

    assert not any("Fecha bancaria inválida" in error for error in errors)
    assert any("Cuenta bancaria no encontrada" in error for error in errors)
