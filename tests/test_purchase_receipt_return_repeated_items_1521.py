# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1521: la devolución usa la línea origen exacta cuando el artículo se repite."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.compras.purchase_reconciliation_service import (
    PurchaseReconciliationError,
    create_purchase_receipt_return_allocations,
)
from cacao_accounting.database import (
    DocumentRelation,
    Party,
    PurchaseReceipt,
    PurchaseReceiptItem,
    Warehouse,
    database,
)


def _receipt(number: str, *, is_return: bool = False, original_id: str | None = None) -> PurchaseReceipt:
    supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
    receipt = PurchaseReceipt(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        document_no=number,
        posting_date=date(2026, 5, 15),
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        is_return=is_return,
        reversal_of=original_id,
    )
    database.session.add(receipt)
    database.session.flush()
    return receipt


def _line(receipt: PurchaseReceipt, warehouse: str, qty: str) -> PurchaseReceiptItem:
    line = PurchaseReceiptItem(
        purchase_receipt_id=receipt.id,
        item_code="ART01",
        item_name="Artículo repetido",
        qty=Decimal(qty),
        qty_in_base_uom=Decimal(qty),
        uom="UND",
        rate=Decimal("10"),
        amount=Decimal(qty) * Decimal("10"),
        warehouse=warehouse,
    )
    database.session.add(line)
    database.session.flush()
    return line


def test_devolucion_usa_la_linea_origen_de_la_relacion(entorno_contable):
    """Con dos líneas del mismo artículo, la relación decide la bodega devuelta."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first().code
        original = _receipt(f"REC-ORI-{suffix}")
        first = _line(original, warehouse, "3")
        _line(original, warehouse, "4")
        returned = _receipt(f"REC-RET-{suffix}", is_return=True, original_id=original.id)
        return_line = _line(returned, warehouse, "2")
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="purchase_receipt",
                source_id=original.id,
                source_item_id=first.id,
                target_type="purchase_receipt",
                target_id=returned.id,
                target_item_id=return_line.id,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("20"),
                relation_type="return",
                revision=1,
                status="active",
            )
        )
        database.session.commit()

        allocations = create_purchase_receipt_return_allocations(returned.id)

    assert len(allocations) == 1
    assert allocations[0].original_receipt_item_id == first.id
    assert allocations[0].qty_in_base_uom == Decimal("2")


def test_devolucion_sin_relacion_y_lineas_repetidas_sigue_siendo_ambigua(entorno_contable):
    """Sin identidad de línea, no se adivina entre dos candidatos del mismo código."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first().code
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first().code
        original = _receipt(f"REC-ORI-{suffix}")
        _line(original, warehouse, "3")
        _line(original, warehouse, "4")
        returned = _receipt(f"REC-RET-{suffix}", is_return=True, original_id=original.id)
        _line(returned, warehouse, "2")
        database.session.commit()

        with pytest.raises(PurchaseReconciliationError, match="no corresponde de forma unívoca"):
            create_purchase_receipt_return_allocations(returned.id)
