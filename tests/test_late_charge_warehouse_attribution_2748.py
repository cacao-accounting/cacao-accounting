# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2748: el cargo tardío sigue la bodega de la recepción."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from cacao_accounting.contabilidad.posting_service import _remaining_receipt_landed_costs
from cacao_accounting.database import (
    LandedCostAllocation,
    PurchaseReceipt,
    StockValuationLayer,
    Warehouse,
    database,
)

FECHA = date(2026, 5, 20)


def test_traslado_parcial_concentra_el_cargo_en_la_bodega_de_recepcion(entorno_contable_aislado):
    """Tras un traslado el cargo de 20 queda íntegro en la bodega de recepción."""
    del entorno_contable_aislado
    database.session.add(Warehouse(code="DESTINO-2748", name="Destino", company="cacao", is_active=True))
    database.session.flush()
    layers = [
        StockValuationLayer(
            company="cacao",
            item_code="ART01",
            warehouse="BOD01",
            posting_date=date(2026, 5, 10),
            qty=Decimal("10"),
            rate=Decimal("10"),
            stock_value_difference=Decimal("100"),
            remaining_qty=Decimal("10"),
            remaining_stock_value=Decimal("100"),
            voucher_type="purchase_receipt",
            voucher_id="REC-2748",
        ),
        StockValuationLayer(
            company="cacao",
            item_code="ART01",
            warehouse="BOD01",
            posting_date=date(2026, 5, 12),
            qty=Decimal("-4"),
            rate=Decimal("10"),
            stock_value_difference=Decimal("-40"),
            remaining_qty=Decimal("-4"),
            remaining_stock_value=Decimal("-40"),
            voucher_type="stock_entry",
            voucher_id="TR-2748",
        ),
        StockValuationLayer(
            company="cacao",
            item_code="ART01",
            warehouse="DESTINO-2748",
            posting_date=date(2026, 5, 12),
            qty=Decimal("4"),
            rate=Decimal("10"),
            stock_value_difference=Decimal("40"),
            remaining_qty=Decimal("4"),
            remaining_stock_value=Decimal("40"),
            voucher_type="stock_entry",
            voucher_id="TR-2748",
        ),
    ]
    database.session.add_all(layers)
    database.session.flush()
    receipt = PurchaseReceipt(
        company="cacao",
        posting_date=date(2026, 5, 10),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(receipt)
    database.session.flush()
    database.session.add(
        LandedCostAllocation(
            company="cacao",
            document_type="purchase_receipt",
            document_id=receipt.id,
            document_line_id="LINE-2748",
            item_code="ART01",
            warehouse="BOD01",
            posting_date=date(2026, 5, 10),
            base_amount=Decimal("100"),
            allocated_amount=Decimal("20"),
            final_inventory_cost=Decimal("120"),
            unit_inventory_cost=Decimal("12"),
            stock_valuation_layer_id=layers[0].id,
        )
    )
    database.session.commit()
    receipt_layer = layers[0]

    remaining = _remaining_receipt_landed_costs(receipt_layer, FECHA)

    assert remaining == {"BOD01": Decimal("20")}


def test_consumo_parcial_del_cargo_tardio(entorno_contable_aislado):
    """4 de 10 unidades vendidas dejan 12 en la bodega y 8 como costo de venta."""
    del entorno_contable_aislado
    layers = [
        StockValuationLayer(
            company="cacao",
            item_code="ART01",
            warehouse="BOD01",
            posting_date=date(2026, 5, 10),
            qty=Decimal("10"),
            rate=Decimal("10"),
            stock_value_difference=Decimal("100"),
            remaining_qty=Decimal("10"),
            remaining_stock_value=Decimal("100"),
            voucher_type="purchase_receipt",
            voucher_id="REC-2748-B",
        ),
        StockValuationLayer(
            company="cacao",
            item_code="ART01",
            warehouse="BOD01",
            posting_date=date(2026, 5, 12),
            qty=Decimal("-4"),
            rate=Decimal("10"),
            stock_value_difference=Decimal("-40"),
            remaining_qty=Decimal("-4"),
            remaining_stock_value=Decimal("-40"),
            voucher_type="delivery_note",
            voucher_id="VEN-2748",
        ),
    ]
    database.session.add_all(layers)
    database.session.flush()
    receipt = PurchaseReceipt(
        company="cacao",
        posting_date=date(2026, 5, 10),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(receipt)
    database.session.flush()
    database.session.add(
        LandedCostAllocation(
            company="cacao",
            document_type="purchase_receipt",
            document_id=receipt.id,
            document_line_id="LINE-2748-B",
            item_code="ART01",
            warehouse="BOD01",
            posting_date=date(2026, 5, 10),
            base_amount=Decimal("100"),
            allocated_amount=Decimal("20"),
            final_inventory_cost=Decimal("120"),
            unit_inventory_cost=Decimal("12"),
            stock_valuation_layer_id=layers[0].id,
        )
    )
    database.session.commit()
    receipt_layer = layers[0]

    remaining = _remaining_receipt_landed_costs(receipt_layer, FECHA)

    assert remaining == {"BOD01": Decimal("12")}
