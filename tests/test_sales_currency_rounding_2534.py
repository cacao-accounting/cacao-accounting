# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""HTTP regression for book-currency rounding on sales invoices (#2534)."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy import inspect

from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    Accounts,
    Book,
    CompanyDefaultAccount,
    Currency,
    ExchangeRate,
    GLEntry,
    Item,
    Party,
    SalesInvoice,
    User,
    database,
)
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company


def test_multilinea_venta_con_residuo_usd_balancea_ar_y_revierte_http(entorno_contable_sqlite_persistente):
    """Sales rounding adjusts revenue while preserving AR and reversing append-only evidence."""
    environment = entorno_contable_sqlite_persistente
    app = environment.app
    app.config.update(MODO_ESCRITORIO=False, INTERNAL_CONTROLS_ENFORCE=True)
    suffix = uuid4().hex[:8].upper()
    marker = f"ROUND-SALES-{suffix}"
    amounts = ["968.33"] * 10 + ["977.33", "959.38"]

    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        items = [
            Item(
                code=f"SVC-SALE-{suffix}-{index}",
                name=f"Servicio de venta {index}",
                item_type="service",
                is_stock_item=False,
                is_sale_item=True,
                is_purchase_item=False,
                default_uom="UND",
            )
            for index in range(len(amounts))
        ]
        database.session.add_all(items)
        ensure_default_naming_series_for_company("cacao", ["sales_invoice"])
        series_id = database.session.execute(
            select(database.Model.metadata.tables["naming_series"].c.id).where(
                database.Model.metadata.tables["naming_series"].c.company == "cacao",
                database.Model.metadata.tables["naming_series"].c.entity_type == "sales_invoice",
            )
        ).scalar_one()
        book_ids = {str(inspect(book).identity[0]) for book in (environment.book_primary, environment.book_secondary)}
        books = database.session.scalars(select(Book).where(Book.id.in_(book_ids))).all()
        for book in books:
            book.currency = "USD"
        if database.session.execute(select(Currency).filter_by(code="USD")).scalar_one_or_none() is None:
            database.session.add(Currency(code="USD", name="Dólar", decimals=2, active=True))
        database.session.add(
            ExchangeRate(origin="NIO", destination="USD", rate=Decimal("0.027304276"), date=date(2026, 5, 20))
        )
        rounding = Accounts(
            entity="cacao",
            code=f"RND{suffix[:6]}",
            name="Ajuste de redondeo",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(rounding)
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = rounding.id
        database.session.commit()
        user_id, auth_version = str(admin.id), int(admin.auth_version)
        item_data = [(item.code, item.name) for item in items]
        customer_id = str(customer.id)

    client = app.test_client()
    with client.session_transaction() as session:
        session.update({"_user_id": user_id, "_auth_version": auth_version, "_fresh": True})
    payload = {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": "2026-05-20",
        "naming_series": str(series_id),
        "transaction_currency": "NIO",
        "remarks": marker,
        "document_type": "sales_invoice",
    }
    for index, (amount, (item_code, item_name)) in enumerate(zip(amounts, item_data)):
        payload.update(
            {
                f"item_code_{index}": item_code,
                f"item_name_{index}": item_name,
                f"qty_{index}": "1",
                f"rate_{index}": amount,
                f"uom_{index}": "UND",
            }
        )
    created = client.post("/sales/sales-invoice/new", data=payload)
    assert created.status_code == 302
    with app.app_context():
        invoice = database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        invoice_id = str(invoice.id)
    submitted = client.post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200

    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        entries = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="sales_invoice", voucher_id=invoice_id)
        ).all()
        rounding_id = database.session.execute(
            select(CompanyDefaultAccount.default_rounding_account_id).filter_by(company="cacao")
        ).scalar_one()
        ar_items = database.session.scalars(
            select(ARAPLedgerBookEntry).join(ARAPLedgerEntry).filter(ARAPLedgerEntry.document_id == invoice_id)
        ).all()
        for book_id in book_ids:
            rows = [entry for entry in entries if str(entry.ledger_id) == book_id]
            assert sum((entry.debit or Decimal("0") for entry in rows), Decimal("0")) == sum(
                (entry.credit or Decimal("0") for entry in rows), Decimal("0")
            )
            ar_rows = [entry for entry in rows if entry.account_code == "1105"]
            assert len(ar_rows) == 1 and ar_rows[0].debit == Decimal("317.28")
            assert any(entry.account_id == rounding_id and entry.debit == Decimal("0.01") for entry in rows)
            assert any(
                book_entry.gl_entry_id == ar_rows[0].id for book_entry in ar_items if str(book_entry.ledger_id) == book_id
            )
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("11620.01")

    cancelled = client.post(
        f"/sales/sales-invoice/{invoice_id}/cancel",
        data={"reason": "Reversión de prueba #2534", "cancellation_date": "2026-05-20"},
        follow_redirects=True,
    )
    assert cancelled.status_code == 200
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 2
        all_entries = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="sales_invoice", voucher_id=invoice_id)
        ).all()
        assert len(all_entries) > len(entries)
        for book_id in book_ids:
            rows = [entry for entry in all_entries if str(entry.ledger_id) == book_id]
            assert sum(((entry.debit or Decimal("0")) - (entry.credit or Decimal("0")) for entry in rows), Decimal("0")) == 0
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("0")
