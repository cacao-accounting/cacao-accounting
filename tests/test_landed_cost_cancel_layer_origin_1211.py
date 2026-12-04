# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1211: la cancelación de landed cost respeta la procedencia de las salidas."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.contabilidad.cancellation_service import active_cancellation_dependencies
from cacao_accounting.database import (
    ImportLandedCost,
    Item,
    LandedCostAllocation,
    Party,
    PurchaseInvoice,
    StockEntry,
    StockEntryItem,
    StockValuationLayer,
    UOM,
    Warehouse,
    database,
)


def _seed_landed_cost_outflow(env, provenance: str) -> tuple[str, str, str]:
    """Create a landed-cost allocation and a real posted stock issue layer."""
    with env.app.app_context():
        suffix = uuid4().hex[:8]
        item = database.session.execute(database.select(Item).order_by(Item.code)).scalars().first()
        warehouse = database.session.execute(database.select(Warehouse).order_by(Warehouse.code)).scalars().first()
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        unit = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one()
        assert item is not None and warehouse is not None

        invoice = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 1),
            document_no=f"PI-1211-{suffix}",
            document_type="purchase_invoice",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(invoice)
        database.session.flush()
        landed_cost = ImportLandedCost(
            company="cacao",
            posting_date=date(2026, 5, 1),
            document_date=date(2026, 5, 1),
            document_type="import_landed_cost",
            allocation_method="by_value",
            purchase_invoice_id=invoice.id,
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=1,
            document_no=f"LC-1211-{suffix}",
        )
        issue = StockEntry(
            company="cacao",
            posting_date=date(2026, 5, 2),
            docstatus=1,
            purpose="issue",
            document_no=f"SE-1211-{suffix}",
        )
        database.session.add_all([landed_cost, issue])
        database.session.flush()

        source_layer = StockValuationLayer(
            item_code=item.code,
            warehouse=warehouse.code,
            company="cacao",
            qty=Decimal("0"),
            rate=Decimal("11"),
            stock_value_difference=Decimal("10"),
            remaining_qty=Decimal("10"),
            remaining_stock_value=Decimal("110"),
            voucher_type="import_landed_cost",
            voucher_id=landed_cost.id,
            posting_date=date(2026, 5, 1),
        )
        database.session.add(source_layer)
        database.session.flush()
        stock_layer = StockValuationLayer(
            item_code=item.code,
            warehouse=warehouse.code,
            company="cacao",
            qty=Decimal("-1"),
            rate=Decimal("11"),
            stock_value_difference=Decimal("-11"),
            remaining_qty=Decimal("0"),
            remaining_stock_value=Decimal("0"),
            voucher_type="stock_entry",
            voucher_id=issue.id,
            posting_date=date(2026, 5, 2),
        )
        if provenance == "other_layer":
            stock_layer.consumed_layers = json.dumps([{"layer_id": "OTHER-LAYER", "qty": "1", "rate": "11"}])
        elif provenance == "consumed_layers":
            stock_layer.consumed_layers = json.dumps([{"layer_id": source_layer.id, "qty": "1", "rate": "11"}])
        elif provenance == "source_layer":
            stock_layer.source_layer_id = source_layer.id
        elif provenance != "unknown":
            raise AssertionError(f"Escenario de procedencia desconocido: {provenance}")
        database.session.add_all(
            [
                stock_layer,
                StockEntryItem(
                    stock_entry_id=issue.id,
                    item_code=item.code,
                    source_warehouse=warehouse.code,
                    qty=Decimal("1"),
                    qty_in_base_uom=Decimal("1"),
                    uom=unit.code,
                    basic_rate=Decimal("11"),
                    amount=Decimal("11"),
                ),
                LandedCostAllocation(
                    company="cacao",
                    document_type="import_landed_cost",
                    document_id=landed_cost.id,
                    document_line_id=f"line-{suffix}",
                    item_code=item.code,
                    warehouse=warehouse.code,
                    posting_date=date(2026, 5, 1),
                    base_amount=Decimal("10"),
                    allocated_amount=Decimal("10"),
                    final_inventory_cost=Decimal("10"),
                    unit_inventory_cost=Decimal("1"),
                    stock_valuation_layer_id=source_layer.id,
                ),
            ]
        )
        database.session.commit()
        return str(landed_cost.id), str(issue.id), str(source_layer.id)


@pytest.mark.parametrize(
    ("provenance", "blocks_cancellation"),
    [
        ("other_layer", False),
        ("consumed_layers", True),
        ("source_layer", True),
        ("unknown", True),
    ],
    ids=["other-layer-does-not-block", "composition-blocks", "source-pointer-blocks", "unknown-fails-closed"],
)
def test_dependencia_de_cancelacion_solo_considera_la_capa_consumida(
    entorno_contable_aislado, provenance, blocks_cancellation
):
    """An active outflow blocks only when its evidence consumes the allocated layer."""
    landed_cost_id, issue_id, _source_layer_id = _seed_landed_cost_outflow(entorno_contable_aislado, provenance)
    with entorno_contable_aislado.app.app_context():
        landed_cost = database.session.get(ImportLandedCost, landed_cost_id)
        assert landed_cost is not None
        dependencies = active_cancellation_dependencies(landed_cost, "import_landed_cost", landed_cost_id)

    stock_dependencies = [
        (dependency.kind, dependency.identifier)
        for dependency in dependencies
        if dependency.kind == "consumo de inventario" and dependency.identifier == issue_id
    ]
    assert stock_dependencies == ([("consumo de inventario", issue_id)] if blocks_cancellation else [])
