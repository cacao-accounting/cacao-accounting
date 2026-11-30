# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1218: el landed cost de factura se prorratea entre recibos parciales."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from cacao_accounting.contabilidad.posting_service import _purchase_return_landed_cost_per_unit
from cacao_accounting.database import (
    ImportLandedCost,
    LandedCostAllocation,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseInvoiceReceiptAllocation,
    PurchaseReceipt,
    PurchaseReceiptItem,
    Warehouse,
    database,
)


def test_landed_cost_de_factura_se_reparte_entre_dos_recibos(entorno_contable):
    """20 de costo sobre 20 unidades asignadas a dos recibos de 10 da 1 por unidad."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        receipts = []
        receipt_items = []
        for index in range(2):
            receipt = PurchaseReceipt(
                company="cacao",
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                document_no=f"REC-1218-{index}-{suffix}",
                posting_date=date(2026, 5, 15),
                docstatus=1,
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
            )
            database.session.add(receipt)
            database.session.flush()
            item = PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code="ART01",
                item_name="Artículo 1218",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
                warehouse=warehouse.code,
            )
            database.session.add(item)
            database.session.flush()
            receipts.append(receipt)
            receipt_items.append(item)

        invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"PI-1218-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(invoice)
        database.session.flush()
        invoice_item = PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code="ART01",
            item_name="Artículo 1218",
            qty=Decimal("20"),
            qty_in_base_uom=Decimal("20"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("200"),
        )
        database.session.add(invoice_item)
        database.session.flush()
        for receipt_item in receipt_items:
            database.session.add(
                PurchaseInvoiceReceiptAllocation(
                    invoice_item_id=invoice_item.id,
                    receipt_item_id=receipt_item.id,
                    company="cacao",
                    qty_in_base_uom=Decimal("10"),
                    receipt_amount=Decimal("100"),
                    receipt_base_amount=Decimal("100"),
                    invoice_amount=Decimal("100"),
                    invoice_base_amount=Decimal("100"),
                    transaction_currency="NIO",
                    base_currency="NIO",
                    receipt_exchange_rate=Decimal("1"),
                    invoice_exchange_rate=Decimal("1"),
                    status="active",
                )
            )
        landed = ImportLandedCost(
            company="cacao",
            purchase_invoice_id=invoice.id,
            document_no=f"LC-1218-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            total_base_amount=Decimal("200"),
            total_charges_amount=Decimal("20"),
            grand_total=Decimal("20"),
        )
        database.session.add(landed)
        database.session.flush()
        database.session.add(
            LandedCostAllocation(
                company="cacao",
                document_type="import_landed_cost",
                document_id=landed.id,
                document_line_id=f"LC-LINE-{suffix}",
                item_code="ART01",
                warehouse=warehouse.code,
                posting_date=date(2026, 5, 15),
                base_amount=Decimal("20"),
                allocated_amount=Decimal("20"),
                final_inventory_cost=Decimal("220"),
                unit_inventory_cost=Decimal("11"),
            )
        )
        database.session.commit()

        first = _purchase_return_landed_cost_per_unit(
            SimpleNamespace(company="cacao"),
            SimpleNamespace(item_code="ART01"),
            warehouse.code,
            receipts[0],
        )
        second = _purchase_return_landed_cost_per_unit(
            SimpleNamespace(company="cacao"),
            SimpleNamespace(item_code="ART01"),
            warehouse.code,
            receipts[1],
        )

    assert first == Decimal("1")
    assert second == Decimal("1")


def test_landed_cost_cancelado_no_se_suma_a_la_devolucion(entorno_contable):
    """Una asignación histórica de un costo de importación cancelado no vuelve al costo."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"REC-1217-{suffix}",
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
                item_name="Artículo 1217",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                warehouse=warehouse.code,
            )
        )
        invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"PI-1217-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            purchase_receipt_id=receipt.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(invoice)
        database.session.flush()
        landed = ImportLandedCost(
            company="cacao",
            purchase_invoice_id=invoice.id,
            document_no=f"LC-1217-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=2,
            transaction_currency="NIO",
            base_currency="NIO",
            total_charges_amount=Decimal("20"),
            grand_total=Decimal("20"),
        )
        database.session.add(landed)
        database.session.flush()
        database.session.add(
            LandedCostAllocation(
                company="cacao",
                document_type="import_landed_cost",
                document_id=landed.id,
                document_line_id=f"LC-LINE-{suffix}",
                item_code="ART01",
                warehouse=warehouse.code,
                posting_date=date(2026, 5, 15),
                base_amount=Decimal("20"),
                allocated_amount=Decimal("20"),
                final_inventory_cost=Decimal("120"),
                unit_inventory_cost=Decimal("120"),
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
