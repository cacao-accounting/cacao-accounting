# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1219: el costo capitalizado del recibo no se suma dos veces."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from cacao_accounting.contabilidad.posting_service import (
    _purchase_return_cost,
    _purchase_return_landed_cost_per_unit,
)
from cacao_accounting.database import (
    LandedCostAllocation,
    Party,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockValuationLayer,
    database,
)

FECHA = date(2026, 5, 15)


def test_landed_cost_integrado_en_la_capa_no_se_agrega_de_nuevo(entorno_contable):
    """Una allocation ligada a la capa positiva ya está incluida en su rate."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        receipt = PurchaseReceipt(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"PR-1219-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(receipt)
        database.session.flush()
        database.session.add(
            PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code="ART01",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
                warehouse="BOD01",
            )
        )
        layer = StockValuationLayer(
            company="cacao",
            item_code="ART01",
            warehouse="BOD01",
            posting_date=FECHA,
            qty=Decimal("10"),
            remaining_qty=Decimal("10"),
            rate=Decimal("12"),
            stock_value_difference=Decimal("120"),
            remaining_stock_value=Decimal("120"),
            voucher_type="purchase_receipt",
            voucher_id=receipt.id,
        )
        database.session.add(layer)
        database.session.flush()
        database.session.add(
            LandedCostAllocation(
                company="cacao",
                document_type="purchase_receipt",
                document_id=receipt.id,
                document_line_id=f"LINE-{suffix}",
                item_code="ART01",
                warehouse="BOD01",
                posting_date=FECHA,
                base_amount=Decimal("20"),
                allocated_amount=Decimal("20"),
                final_inventory_cost=Decimal("120"),
                unit_inventory_cost=Decimal("12"),
                stock_valuation_layer_id=layer.id,
            )
        )
        returned = PurchaseReceipt(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            is_return=True,
            reversal_of=receipt.id,
            document_no=f"PR-RET-1219-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(returned)
        database.session.commit()

        line = SimpleNamespace(item_code="ART01", qty=Decimal("2"), uom="UND")
        document = SimpleNamespace(company="cacao")

        assert _purchase_return_landed_cost_per_unit(document, line, "BOD01", receipt) == Decimal("0")
        cost, _ = _purchase_return_cost(returned, line, "BOD01", Decimal("2"))

    assert cost == Decimal("24.0000")
