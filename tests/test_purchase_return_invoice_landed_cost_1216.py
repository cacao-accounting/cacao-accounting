# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1216: la devolución incluye costos capitalizados en la factura."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from cacao_accounting.contabilidad.posting_service import _purchase_return_landed_cost_per_unit
from cacao_accounting.database import (
    LandedCostAllocation,
    Party,
    PurchaseInvoice,
    PurchaseReceipt,
    PurchaseReceiptItem,
    Warehouse,
    database,
)


def test_devolucion_incluye_costo_capitalizado_de_factura(entorno_contable):
    """Una asignación purchase_invoice de 20 sobre 10 unidades suma 2 por unidad."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"REC-1216-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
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
                item_name="Artículo 1216",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
                warehouse=warehouse.code,
            )
        )
        invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"PI-1216-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            purchase_receipt_id=receipt.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            LandedCostAllocation(
                company="cacao",
                document_type="purchase_invoice",
                document_id=invoice.id,
                document_line_id=f"LINE-{suffix}",
                item_code="ART01",
                warehouse=warehouse.code,
                posting_date=date(2026, 5, 15),
                base_amount=Decimal("20"),
                allocated_amount=Decimal("20"),
                final_inventory_cost=Decimal("120"),
                unit_inventory_cost=Decimal("12"),
            )
        )
        database.session.commit()

        per_unit = _purchase_return_landed_cost_per_unit(
            SimpleNamespace(company="cacao"),
            SimpleNamespace(item_code="ART01"),
            warehouse.code,
            receipt,
        )

    assert per_unit == Decimal("2")


def test_devolucion_ignora_factura_cancelada(entorno_contable):
    """Una factura anulada no debe seguir inflando el costo capitalizado."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"REC-2424-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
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
                item_name="Artículo 2424",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
                warehouse=warehouse.code,
            )
        )
        invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"PI-2424-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=2,
            purchase_receipt_id=receipt.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            LandedCostAllocation(
                company="cacao",
                document_type="purchase_invoice",
                document_id=invoice.id,
                document_line_id=f"LINE-{suffix}",
                item_code="ART01",
                warehouse=warehouse.code,
                posting_date=date(2026, 5, 15),
                base_amount=Decimal("20"),
                allocated_amount=Decimal("20"),
                final_inventory_cost=Decimal("120"),
                unit_inventory_cost=Decimal("12"),
            )
        )
        database.session.commit()

        per_unit = _purchase_return_landed_cost_per_unit(
            SimpleNamespace(company="cacao"),
            SimpleNamespace(item_code="ART01"),
            warehouse.code,
            receipt,
        )

    assert per_unit == Decimal("0")
