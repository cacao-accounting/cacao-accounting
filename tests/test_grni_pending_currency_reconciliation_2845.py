# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresiones de moneda para la conciliación de recepciones pendientes."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect

from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyDefaultAccount,
    GLEntry,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseInvoiceReceiptAllocation,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseReceiptReturnAllocation,
    UOM,
    Warehouse,
    database,
)
from cacao_accounting.reportes.services import ReconciliationFilters, _ReconciliationContext, _reconcile_grni_row
from cacao_accounting.compras.purchase_reconciliation_service import PurchaseReconciliationError, _receipt_line_base_amount


def test_grni_reconciliation_uses_pending_receipt_base_amounts(entorno_contable_aislado):
    """GRNI respeta monedas mixtas, asignaciones y devoluciones históricas."""
    environment = entorno_contable_aislado
    suffix = uuid4().hex[:8].upper()
    cutoff = date(2026, 10, 31)

    with environment.app.app_context():
        book = database.session.execute(database.select(Book).filter_by(entity="cacao", code="DEFAULT_BOOK")).scalar_one()
        supplier = database.session.get(Party, inspect(environment.supplier).identity[0])
        item = database.session.get(Item, inspect(environment.item).identity[0])
        warehouse = database.session.get(Warehouse, inspect(environment.warehouse).identity[0])
        uom = database.session.get(UOM, inspect(environment.uom).identity[0])
        assert supplier is not None and item is not None and warehouse is not None and uom is not None
        bridge = Accounts(
            entity="cacao",
            code=f"GRNI-{suffix}",
            name=f"Puente de prueba {suffix}",
            classification="liability",
            account_type="bridge",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(bridge)
        database.session.flush()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.bridge_account_id = bridge.id

        receipts = (
            ("NIO", Decimal("1"), Decimal("350"), Decimal("350")),
            ("USD", Decimal("35"), Decimal("20"), Decimal("700")),
        )
        receipt_items = {}
        for index, (currency, rate, amount, base_amount) in enumerate(receipts):
            receipt = PurchaseReceipt(
                company="cacao",
                document_no=f"REC-2845-{suffix}-{index}",
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                posting_date=date(2026, 10, 1 + index),
                docstatus=1,
                transaction_currency=currency,
                base_currency="NIO",
                exchange_rate=rate,
                total=amount,
                base_total=base_amount,
                grand_total=amount,
            )
            database.session.add(receipt)
            database.session.flush()
            receipt_item = PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom=uom.code,
                rate=amount,
                amount=amount,
                base_amount=base_amount if currency == "USD" else None,
                warehouse=warehouse.code,
            )
            database.session.add(receipt_item)
            database.session.flush()
            receipt_items[currency] = receipt_item

        invoice = PurchaseInvoice(
            company="cacao",
            document_type="purchase_invoice",
            document_no=f"FAC-2845-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 10, 15),
            docstatus=1,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("35"),
        )
        database.session.add(invoice)
        database.session.flush()
        invoice_item = PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("0.5"),
            qty_in_base_uom=Decimal("0.5"),
            uom=uom.code,
            rate=Decimal("20"),
            amount=Decimal("10"),
        )
        database.session.add(invoice_item)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceReceiptAllocation(
                invoice_item_id=invoice_item.id,
                receipt_item_id=receipt_items["USD"].id,
                company="cacao",
                qty_in_base_uom=Decimal("0.5"),
                receipt_amount=Decimal("10"),
                receipt_base_amount=Decimal("350"),
                invoice_amount=Decimal("10"),
                invoice_base_amount=Decimal("350"),
                price_variance_base=Decimal("0"),
                exchange_variance_base=Decimal("0"),
                transaction_currency="USD",
                base_currency="NIO",
                receipt_exchange_rate=Decimal("35"),
                invoice_exchange_rate=Decimal("35"),
                status="active",
            )
        )

        return_receipt = PurchaseReceipt(
            company="cacao",
            document_no=f"DEV-2845-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 10, 20),
            docstatus=1,
            is_return=True,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("70"),
            base_total=Decimal("70"),
            grand_total=Decimal("70"),
        )
        database.session.add(return_receipt)
        database.session.flush()
        return_item = PurchaseReceiptItem(
            purchase_receipt_id=return_receipt.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("0.2"),
            qty_in_base_uom=Decimal("0.2"),
            uom=uom.code,
            rate=Decimal("350"),
            amount=Decimal("70"),
            base_amount=Decimal("70"),
            warehouse=warehouse.code,
        )
        database.session.add(return_item)
        database.session.flush()
        database.session.add(
            PurchaseReceiptReturnAllocation(
                original_receipt_item_id=receipt_items["NIO"].id,
                return_receipt_item_id=return_item.id,
                company="cacao",
                qty=Decimal("0.2"),
                qty_in_base_uom=Decimal("0.2"),
                amount=Decimal("70"),
                base_amount=Decimal("70"),
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
                status="active",
            )
        )

        database.session.add(
            GLEntry(
                company="cacao",
                ledger_id=book.id,
                account_id=bridge.id,
                account_code=bridge.code,
                posting_date=cutoff,
                debit=Decimal("0"),
                credit=Decimal("630"),
                company_currency="NIO",
                voucher_type="purchase_receipt",
                voucher_id=f"REC-2845-{suffix}",
            )
        )
        database.session.flush()

        context = _ReconciliationContext(
            filters=ReconciliationFilters(company="cacao", ledger=book.id, as_of_date=cutoff),
            ledger=book,
            comparison_currency="NIO",
            as_of_date=cutoff,
            company_currency="NIO",
            defaults=defaults,
            ledger_needs_conversion=False,
        )

        row = _reconcile_grni_row(context)
        historical_date = date(2026, 10, 10)
        historical_context = _ReconciliationContext(
            filters=ReconciliationFilters(company="cacao", ledger=book.id, as_of_date=historical_date),
            ledger=book,
            comparison_currency="NIO",
            as_of_date=historical_date,
            company_currency="NIO",
            defaults=defaults,
            ledger_needs_conversion=False,
        )
        historical_row = _reconcile_grni_row(historical_context)

    assert row.values["subledger_amount"] == Decimal("-630")
    assert row.values["gl_control_amount"] == Decimal("-630")
    assert row.values["difference"] == Decimal("0")
    assert row.values["status"] == "reconciled"

    assert historical_row.values["subledger_amount"] == Decimal("-1050")


def test_receipt_base_amount_requires_explicit_currencies_and_exchange_rate():
    """No infiere el importe base de una recepción extranjera sin tipo de cambio."""
    item = PurchaseReceiptItem(qty=Decimal("1"), rate=Decimal("25"), amount=Decimal("25"), base_amount=None)
    invalid_receipts = (
        PurchaseReceipt(transaction_currency="USD", base_currency=None, exchange_rate=Decimal("25")),
        PurchaseReceipt(transaction_currency=None, base_currency="NIO", exchange_rate=Decimal("25")),
        PurchaseReceipt(transaction_currency="USD", base_currency="NIO", exchange_rate=None),
    )

    for receipt in invalid_receipts:
        with pytest.raises(PurchaseReconciliationError):
            _receipt_line_base_amount(item, receipt)


def test_same_currency_receipt_uses_unit_rate_when_omitted():
    """Usa tasa uno solo cuando coinciden las monedas de transacción y base."""
    receipt = PurchaseReceipt(transaction_currency="NIO", base_currency="NIO", exchange_rate=None)
    item = PurchaseReceiptItem(qty=Decimal("1"), rate=Decimal("25"), amount=Decimal("25"), base_amount=None)

    assert _receipt_line_base_amount(item, receipt) == Decimal("25.00")
