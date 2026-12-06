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


def test_return_composition_skips_previously_returned_quantity_across_layers():
    """FIFO layers are consumed after the already-returned quantity is skipped."""
    remaining_to_skip, remaining = posting_service._consume_svl_entries(
        [
            {"qty": "0.00000004", "rate": "0.60"},
            {"qty": "0.00000004", "rate": "0.75"},
        ],
        remaining_to_skip=Decimal("0.00000002"),
        remaining=Decimal("0.00000005"),
        composition=[],
    )

    assert remaining_to_skip == Decimal("0")
    assert remaining == Decimal("0")


def test_return_cost_sums_all_consumed_layers_before_quantization(entorno_contable_aislado):
    """Sub-cent layer costs add up exactly before the eight-decimal book rounding."""
    app = entorno_contable_aislado.app
    currency_code = f"I8{uuid4().hex[:5].upper()}"
    composition: list[dict[str, Decimal]] = []
    with app.app_context():
        database.session.add(Currency(code=currency_code, name="Moneda de inventario", decimals=8, active=True))
        database.session.flush()
        posting_service._consume_svl_entries(
            [
                {"qty": "0.00000004", "rate": "0.60"},
                {"qty": "0.00000004", "rate": "0.75"},
            ],
            remaining_to_skip=Decimal("0.00000002"),
            remaining=Decimal("0.00000005"),
            composition=composition,
        )
        total_cost = sum((entry["qty"] * entry["rate"] for entry in composition), Decimal("0"))
        quantized = posting_service._quantize_inventory_value(SimpleNamespace(base_currency=currency_code), total_cost)

    assert composition == [
        {"qty": Decimal("0.00000002"), "rate": Decimal("0.60")},
        {"qty": Decimal("0.00000003"), "rate": Decimal("0.75")},
    ]
    assert total_cost == Decimal("0.0000000345")
    assert quantized == Decimal("0.00000003")
