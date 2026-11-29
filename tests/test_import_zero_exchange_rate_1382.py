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

from cacao_accounting.imports.adapters.purchase_order import PurchaseOrderAdapter as LegacyPurchaseOrderAdapter
from cacao_accounting.imports.adapters.transaction_documents import PurchaseOrderAdapter
from cacao_accounting.imports.services.import_service import ImportService

FECHA = date(2026, 5, 10)


def _active_adapter():
    """Devuelve el adaptador realmente registrado en el asistente de importación."""
    return ImportService.ADAPTERS["purchase_order"]()


@pytest.mark.parametrize("field", ["tipo_cambio", "exchange_rate"])
def test_zero_numeric_rate_is_rejected_by_registered_adapter(app, entorno_contable, field):
    """Un cero numérico en cualquiera de los alias no se sustituye por la tasa histórica."""
    with app.app_context():
        adapter = _active_adapter()
        assert isinstance(adapter, PurchaseOrderAdapter)
        with pytest.raises(ValueError, match="positivo"):
            adapter._currency_and_rate({"moneda": "USD", field: 0}, None, "cacao", FECHA)


def test_zero_numeric_rate_is_not_masked_by_another_rate_column(app, entorno_contable):
    """El cero explícito gana aunque el alias contenga una tasa válida."""
    with app.app_context():
        with pytest.raises(ValueError, match="positivo"):
            _active_adapter()._currency_and_rate(
                {"moneda": "USD", "tipo_cambio": 0, "exchange_rate": Decimal("36.5")}, None, "cacao", FECHA
            )


def test_omitted_rate_still_uses_historical_rate(app, entorno_contable):
    """La fila sin tasa conserva la tasa histórica de la compañía."""
    with app.app_context():
        currency, base, rate = _active_adapter()._currency_and_rate({"moneda": "USD"}, None, "cacao", FECHA)

    assert (currency, base, rate) == ("USD", "NIO", Decimal("36.5"))


def test_legacy_purchase_order_adapter_rejects_zero_rate(app, entorno_contable):
    """El adaptador huérfano tampoco transforma un cero en tasa histórica."""
    with app.app_context():
        with pytest.raises(ValueError, match="positivo"):
            LegacyPurchaseOrderAdapter._currency_and_rate({"moneda": "USD", "tipo_cambio": 0}, "cacao", FECHA)


def test_legacy_purchase_order_adapter_keeps_historical_rate(app, entorno_contable):
    """El adaptador huérfano sigue resolviendo la tasa histórica cuando no hay dato."""
    with app.app_context():
        currency, base, rate = LegacyPurchaseOrderAdapter._currency_and_rate({"moneda": "USD"}, "cacao", FECHA)

    assert (currency, base, rate) == ("USD", "NIO", Decimal("36.5"))
