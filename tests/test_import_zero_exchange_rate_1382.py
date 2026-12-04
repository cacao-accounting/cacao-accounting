# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1382: una tasa numérica igual a cero es explícita y se rechaza al importar.

Los lectores XLS/XLSX conservan las celdas numéricas como números; un ``0`` no
debe caerse como si el campo estuviera vacío y activar la tasa histórica.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.imports.services.import_service import ImportService

FECHA = date(2026, 5, 10)


def _active_adapter():
    """Devuelve el adaptador realmente registrado en el asistente de importación."""
    return ImportService.ADAPTERS["purchase_order"]()


def _assert_positive_rate_error(adapter, row):
    """Reject an explicit zero rate with the domain validation message."""
    with pytest.raises(ValueError) as error:
        # pylint: disable=protected-access  # Isolates the rate-resolution contract.
        adapter._currency_and_rate(row, None, "cacao", FECHA)

    assert str(error.value) == "El tipo de cambio debe ser positivo."


@pytest.mark.parametrize("field", ["tipo_cambio", "exchange_rate"])
def test_zero_numeric_rate_is_rejected_by_registered_adapter(app, entorno_contable, field):
    """Un cero numérico en cualquiera de los alias no se sustituye por la tasa histórica."""
    del entorno_contable
    with app.app_context():
        _assert_positive_rate_error(_active_adapter(), {"moneda": "USD", field: 0})


def test_zero_numeric_rate_is_not_masked_by_another_rate_column(app, entorno_contable):
    """El cero explícito gana aunque el alias contenga una tasa válida."""
    del entorno_contable
    with app.app_context():
        _assert_positive_rate_error(_active_adapter(), {"moneda": "USD", "tipo_cambio": 0, "exchange_rate": Decimal("36.5")})


def test_omitted_rate_still_uses_historical_rate(app, entorno_contable):
    """La fila sin tasa conserva la tasa histórica de la compañía."""
    del entorno_contable
    with app.app_context():
        # pylint: disable=protected-access  # Directly checks the fallback rule.
        currency, base, rate = _active_adapter()._currency_and_rate({"moneda": "USD"}, None, "cacao", FECHA)

    assert (currency, base, rate) == ("USD", "NIO", Decimal("36.5"))
