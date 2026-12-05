# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Inventory return costs retain precision until functional-currency quantization."""

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from cacao_accounting.contabilidad import posting_service
from cacao_accounting.database import Currency, database


def test_delivery_return_cost_sums_layers_before_currency_quantization(entorno_contable_aislado, monkeypatch):
    """Sub-four-decimal layer costs combine before the eight-decimal stock value is rounded."""
    app = entorno_contable_aislado.app
    currency_code = f"I8{uuid4().hex[:5].upper()}"
    composition = [
        {"qty": Decimal("0.00000001"), "rate": Decimal("0.6")},
        {"qty": Decimal("0.00000001"), "rate": Decimal("0.6")},
    ]
    monkeypatch.setattr(posting_service, "_delivery_return_cost_composition", lambda *_args: composition)

    with app.app_context():
        database.session.add(Currency(code=currency_code, name="Moneda de inventario", decimals=8, active=True))
        database.session.flush()
        document = SimpleNamespace(base_currency=currency_code)

        cost = posting_service._delivery_return_cost(document, object(), "WH-TEST", Decimal("0.00000002"))

    assert cost == Decimal("0.00000001")
