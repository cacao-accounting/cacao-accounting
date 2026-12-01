# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1037: ventas y compras por item agregan cantidades en UOM base."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    Item,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    SalesInvoice,
    SalesInvoiceItem,
    UOM,
    database,
)
from cacao_accounting.reportes.services import (
    OperationalReportFilters,
    get_purchases_by_item,
    get_sales_by_item,
)


def _invoice_pair(model, item_model, fk_field, number, item_code):
    invoice = model(
        company="cacao",
        posting_date=date(2026, 5, 10),
        docstatus=1,
        document_no=number,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        is_return=False,
    )
    database.session.add(invoice)
    database.session.flush()
    line = item_model(
        **{fk_field: invoice.id},
        item_code=item_code,
        item_name="Artículo 1037",
        qty=Decimal("1"),
        qty_in_base_uom=Decimal("12"),
        uom="CAJA",
        rate=Decimal("10"),
        amount=Decimal("10"),
    )
    database.session.add(line)
    database.session.flush()
    return invoice, line


def test_ventas_por_item_usan_cantidad_base(entorno_contable_aislado):
    """10 UND más 1 CAJA (12 UND) se reportan como 22 UND, no como 11."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        database.session.add(UOM(code="CAJA", name="Caja", is_active=True))
        database.session.flush()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item_code = item.code
        item_uom = item.default_uom
        first = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"SV-UND-{suffix}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            is_return=False,
        )
        database.session.add(first)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=first.id,
                item_code=item.code,
                item_name="Artículo 1037",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
            )
        )
        _invoice_pair(SalesInvoice, SalesInvoiceItem, "sales_invoice_id", f"SV-CAJA-{suffix}", item.code)
        database.session.commit()

        report = get_sales_by_item(OperationalReportFilters(company="cacao"))

    row = next(row for row in report.rows if row.values["item_code"] == item_code)
    assert row.values["qty"] == Decimal("22")
    assert row.values["uom"] == item_uom


def test_reporte_usa_qty_transaccional_si_falta_la_base(entorno_contable_aislado):
    """Una línea histórica sin qty_in_base_uom conserva su cantidad transaccional."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item_code, item_uom = item.code, item.default_uom
        invoice = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 11),
            docstatus=1,
            document_no=f"SV-FALLBACK-{suffix}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            is_return=False,
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code=item.code,
                item_name="Artículo 1037",
                qty=Decimal("7"),
                qty_in_base_uom=None,
                uom=item_uom,
                rate=Decimal("10"),
                amount=Decimal("70"),
            )
        )
        database.session.commit()

        report = get_sales_by_item(OperationalReportFilters(company="cacao"))

    row = next(row for row in report.rows if row.values["item_code"] == item_code)
    assert row.values["qty"] == Decimal("7")
    assert row.values["uom"] == item_uom


def test_compras_por_item_usan_cantidad_base(entorno_contable_aislado):
    """La compra de 1 CAJA (12 UND) no suma 1 a una compra de 10 UND."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        database.session.add(UOM(code="CAJA", name="Caja", is_active=True))
        database.session.flush()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item_code = item.code
        first = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"PV-UND-{suffix}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            is_return=False,
        )
        database.session.add(first)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=first.id,
                item_code=item.code,
                item_name="Artículo 1037",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
            )
        )
        _invoice_pair(PurchaseInvoice, PurchaseInvoiceItem, "purchase_invoice_id", f"PV-CAJA-{suffix}", item.code)
        database.session.commit()

        report = get_purchases_by_item(OperationalReportFilters(company="cacao"))

    row = next(row for row in report.rows if row.values["item_code"] == item_code)
    assert row.values["qty"] == Decimal("22")
