# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: O2C order, partial deliveries, invoices, and collections over HTTP."""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    Bank,
    BankAccount,
    Book,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    GLEntry,
    NamingSeries,
    Party,
    PaymentEntry,
    SalesInvoice,
    SalesOrder,
    SalesOrderItem,
    StockBin,
    StockLedgerEntry,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company


def _authenticated_client(app):
    """Create a logged-in admin client for an isolated scenario database."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        user_id, auth_version = str(admin.id), admin.auth_version
    client = app.test_client()
    with client.session_transaction() as session:
        session.update({"_user_id": user_id, "_auth_version": auth_version, "_fresh": True})
    return client


def _post_redirect(client, path: str, payload: dict[str, object], label: str) -> str:
    """Post a real document form and return its ID from the redirect URL."""
    response = client.post(path, data=payload)
    assert response.status_code in (
        301,
        302,
        303,
        307,
        308,
    ), f"{label}: HTTP {response.status_code}: {response.get_data(as_text=True)[-1200:]}"
    return response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]


def _prepare_configuration(app, suffix: str) -> tuple[str, str, str, str]:
    """Configure synthetic inventory, bank, warehouse, and document series."""
    with app.app_context():
        ensure_default_naming_series_for_company("cacao", ["stock_entry", "sales_order", "sales_invoice"])
        series_ids = [
            database.session.execute(select(NamingSeries.id).filter_by(entity_type=entity_type, company="cacao")).scalar_one()
            for entity_type in ("stock_entry", "sales_order", "sales_invoice")
        ]
        inventory = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        adjustment = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        bank_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.inventory_adjustment_account_id = adjustment.id
        warehouse = database.session.execute(select(Warehouse).filter_by(code="BOD01")).scalar_one()
        mapping = database.session.execute(
            select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=warehouse.code)
        ).scalar_one_or_none()
        if mapping is None:
            database.session.add(
                WarehouseCompanyAccount(
                    company="cacao",
                    warehouse_code=warehouse.code,
                    inventory_account_id=inventory.id,
                    is_active=True,
                )
            )
        else:
            mapping.inventory_account_id = inventory.id
            mapping.is_active = True
        bank = Bank(name=f"Banco O2C {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name=f"Cuenta O2C {suffix}",
            account_no=f"O2C-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.commit()
        return (*[str(value) for value in series_ids], str(bank_account.id))


def _receive_initial_stock(client, series_id: str, suffix: str) -> str:
    """Seed saleable stock through an actual submitted stock-entry HTTP route."""
    marker = f"O2C-SEED-{suffix}"
    receipt_id = _post_redirect(
        client,
        "/inventory/stock-entry/material-receipt/new",
        {
            "purpose": "material_receipt",
            "company": "cacao",
            "naming_series": series_id,
            "posting_date": "2026-05-15",
            "transaction_currency": "NIO",
            "to_warehouse": "BOD01",
            "remarks": marker,
            "item_code_0": "ART01",
            "qty_0": "10",
            "rate_0": "50",
            "uom_0": "UND",
            "target_warehouse_0": "BOD01",
        },
        "stock receipt",
    )
    assert client.post(f"/inventory/stock-entry/{receipt_id}/submit").status_code == 302
    return receipt_id


def _create_delivery(client, order_id: str, order_line_id: str, customer_id: str, qty: int, suffix: str) -> str:
    """Create and post one delivery against a sales-order line."""
    marker = f"O2C-DN-{suffix}-{qty}"
    delivery_id = _post_redirect(
        client,
        "/sales/delivery-note/new",
        {
            "company": "cacao",
            "customer_id": customer_id,
            "posting_date": "2026-05-16",
            "from_order": order_id,
            "transaction_currency": "NIO",
            "remarks": marker,
            "item_code_0": "ART01",
            "item_name_0": "Artículo Comercial",
            "qty_0": str(qty),
            "uom_0": "UND",
            "rate_0": "80",
            "warehouse": "BOD01",
            "source_type_0": "sales_order",
            "source_id_0": order_id,
            "source_item_id_0": order_line_id,
        },
        "delivery note",
    )
    assert client.post(f"/sales/delivery-note/{delivery_id}/submit").status_code == 302
    return delivery_id


def _create_invoice(client, order_id: str, delivery_id: str, invoice_series_id: str, customer_id: str, suffix: str) -> str:
    """Create and post an invoice based on a posted delivery note."""
    with client.application.app_context():
        delivery_line = database.session.execute(select(DeliveryNoteItem).filter_by(delivery_note_id=delivery_id)).scalar_one()
        order_line = database.session.execute(select(SalesOrderItem).filter_by(sales_order_id=order_id)).scalar_one()
        qty = int(delivery_line.qty)
        order_line_id, delivery_line_id = str(order_line.id), str(delivery_line.id)
    invoice_id = _post_redirect(
        client,
        "/sales/sales-invoice/new",
        {
            "company": "cacao",
            "customer_id": customer_id,
            "posting_date": "2026-05-17",
            "naming_series": invoice_series_id,
            "transaction_currency": "NIO",
            "remarks": f"O2C-SI-{suffix}",
            "document_type": "sales_invoice",
            "from_note": delivery_id,
            "item_code_0": "ART01",
            "item_name_0": "Artículo Comercial",
            "qty_0": str(qty),
            "rate_0": "80",
            "uom_0": "UND",
            "source_type_0": "delivery_note",
            "source_id_0": delivery_id,
            "source_item_id_0": delivery_line_id,
            "order_source_id_0": order_id,
            "order_source_item_id_0": order_line_id,
        },
        "sales invoice",
    )
    assert client.post(f"/sales/sales-invoice/{invoice_id}/submit").status_code == 302
    return invoice_id


def _create_collection(client, bank_account_id: str, customer_id: str, invoice_id: str, amount: int, suffix: str) -> str:
    """Create and submit a customer receipt through the HTTP payment routes."""
    payment_id = _post_redirect(
        client,
        "/cash_management/payment/new",
        {
            "payment_payload": json.dumps(
                {
                    "payment_type": "receive",
                    "company": "cacao",
                    "bank_account_id": bank_account_id,
                    "posting_date": "2026-05-18",
                    "paid_amount": str(amount),
                    "currency": "NIO",
                    "party_type": "customer",
                    "party_id": customer_id,
                    "lines": [
                        {
                            "reference_type": "sales_invoice",
                            "flow_source_type": "sales_invoice",
                            "reference_id": invoice_id,
                            "allocated_amount": str(amount),
                        }
                    ],
                    "remarks": f"O2C-COL-{suffix}",
                }
            )
        },
        "customer receipt",
    )
    assert client.post(f"/cash_management/payment/{payment_id}/submit").status_code == 302
    return payment_id


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_ciclo_o2c_http_entregas_parciales_factura_y_cobros(request, environment_fixture, desktop_mode):
    """A complete O2C route cycle keeps stock, AR, and GL aligned on Tier 1 engines."""
    environment = request.getfixturevalue(environment_fixture)
    app = environment.app
    app.config.update(MODO_ESCRITORIO=desktop_mode, INTERNAL_CONTROLS_ENFORCE=True)
    suffix = uuid4().hex[:8].upper()
    stock_series_id, order_series_id, invoice_series_id, bank_account_id = _prepare_configuration(app, suffix)
    client = _authenticated_client(app)
    _receive_initial_stock(client, stock_series_id, suffix)
    with app.app_context():
        customer_id = str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())

    order_id = _post_redirect(
        client,
        "/sales/sales-order/new",
        {
            "company": "cacao",
            "customer_id": customer_id,
            "posting_date": "2026-05-15",
            "naming_series": order_series_id,
            "transaction_currency": "NIO",
            "remarks": f"O2C-{suffix}",
            "item_code_0": "ART01",
            "item_name_0": "Artículo Comercial",
            "qty_0": "8",
            "rate_0": "80",
            "uom_0": "UND",
            "warehouse": "BOD01",
        },
        "sales order",
    )
    assert client.post(f"/sales/sales-order/{order_id}/submit").status_code == 302
    with app.app_context():
        order_line_id = str(
            database.session.execute(select(SalesOrderItem.id).filter_by(sales_order_id=order_id)).scalar_one()
        )

    first_delivery_id = _create_delivery(client, order_id, order_line_id, customer_id, 3, suffix)
    second_delivery_id = _create_delivery(client, order_id, order_line_id, customer_id, 5, suffix)
    with app.app_context():
        stock_rows_before = database.session.scalar(select(func.count(StockLedgerEntry.id)))
        gl_rows_before = database.session.scalar(select(func.count(GLEntry.id)))
    overdelivery_marker = f"O2C-OVER-{suffix}"
    overdelivery = client.post(
        "/sales/delivery-note/new",
        data={
            "company": "cacao",
            "customer_id": customer_id,
            "posting_date": "2026-05-16",
            "from_order": order_id,
            "transaction_currency": "NIO",
            "remarks": overdelivery_marker,
            "item_code_0": "ART01",
            "item_name_0": "Artículo Comercial",
            "qty_0": "1",
            "uom_0": "UND",
            "rate_0": "80",
            "warehouse": "BOD01",
            "source_type_0": "sales_order",
            "source_id_0": order_id,
            "source_item_id_0": order_line_id,
        },
    )
    assert overdelivery.status_code == 200
    assert "La cantidad relacionada excede el pendiente disponible" in overdelivery.get_data(as_text=True)
    assert client.post(f"/sales/delivery-note/{second_delivery_id}/submit").status_code == 400
    with app.app_context():
        assert (
            database.session.execute(select(DeliveryNote.id).filter_by(remarks=overdelivery_marker)).scalar_one_or_none()
            is None
        )
        assert database.session.scalar(select(func.count(StockLedgerEntry.id))) == stock_rows_before
        assert database.session.scalar(select(func.count(GLEntry.id))) == gl_rows_before
    first_invoice_id = _create_invoice(client, order_id, first_delivery_id, invoice_series_id, customer_id, suffix)
    first_payment_id = _create_collection(client, bank_account_id, customer_id, first_invoice_id, 100, suffix)
    second_invoice_id = _create_invoice(client, order_id, second_delivery_id, invoice_series_id, customer_id, suffix)
    second_payment_id = _create_collection(client, bank_account_id, customer_id, second_invoice_id, 400, f"{suffix}-FULL")

    form_response = client.get(f"/cash_management/payment/new?from_sales_invoice={second_invoice_id}")
    assert form_response.status_code == 200
    html = form_response.get_data(as_text=True)
    marker = "paymentEntryForm({ initial: "
    initial, _ = json.JSONDecoder().raw_decode(html[html.index(marker) + len(marker) :])
    assert not any(line["reference_id"] == second_invoice_id for line in initial["lines"])
    candidates_response = client.get(
        "/api/document-flow/payment-reference-candidates",
        query_string={
            "company": "cacao",
            "party_type": "customer",
            "party_id": customer_id,
            "payment_type": "receive",
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "source_type": "sales_invoice",
        },
    )
    assert candidates_response.status_code == 200
    candidates = {row["reference_id"]: row for row in candidates_response.get_json()["items"]}
    assert second_invoice_id not in candidates
    assert Decimal(candidates[first_invoice_id]["pending_amount"]) == Decimal("140")

    with app.app_context():
        order = database.session.get(SalesOrder, order_id)
        first_invoice = database.session.get(SalesInvoice, first_invoice_id)
        second_invoice = database.session.get(SalesInvoice, second_invoice_id)
        assert order is not None and order.docstatus == 1
        assert first_invoice is not None and first_invoice.docstatus == 1
        assert second_invoice is not None and second_invoice.docstatus == 1
        order_line = database.session.get(SalesOrderItem, order_line_id)
        assert order_line is not None and order_line.delivered_qty == Decimal("8")
        assert first_invoice.grand_total == Decimal("240")
        assert first_invoice.outstanding_amount == Decimal("140")
        assert ARAPLedgerEntry.document_balance("sales_invoice", first_invoice_id) == Decimal("140.0000")
        assert second_invoice.grand_total == Decimal("400")
        assert second_invoice.outstanding_amount == Decimal("0")
        assert ARAPLedgerEntry.document_balance("sales_invoice", second_invoice_id) == Decimal("0.0000")

        stock_bin = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert stock_bin.actual_qty == Decimal("2")
        assert stock_bin.reserved_qty == Decimal("0")
        assert stock_bin.stock_value == Decimal("100")
        deliveries = [database.session.get(DeliveryNote, identifier) for identifier in (first_delivery_id, second_delivery_id)]
        assert all(delivery is not None and delivery.docstatus == 1 for delivery in deliveries)
        for delivery_id, expected_qty, expected_value in (
            (first_delivery_id, Decimal("-3"), Decimal("-150")),
            (second_delivery_id, Decimal("-5"), Decimal("-250")),
        ):
            stock_entry = database.session.execute(
                select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=delivery_id, is_cancelled=False)
            ).scalar_one()
            assert (stock_entry.qty_change, stock_entry.stock_value_difference) == (expected_qty, expected_value)

        payments = [database.session.get(PaymentEntry, identifier) for identifier in (first_payment_id, second_payment_id)]
        assert all(payment is not None and payment.docstatus == 1 for payment in payments)
        active_books = database.session.scalars(select(Book).filter_by(entity="cacao", status="activo")).all()
        voucher_ids = [
            order_id,
            first_delivery_id,
            second_delivery_id,
            first_invoice_id,
            second_invoice_id,
            first_payment_id,
            second_payment_id,
        ]
        for book in active_books:
            gl_rows = database.session.scalars(
                select(GLEntry).filter(
                    GLEntry.ledger_id == book.id,
                    GLEntry.voucher_id.in_(voucher_ids),
                    GLEntry.is_cancelled.is_(False),
                )
            ).all()
            assert gl_rows
            assert sum((row.debit for row in gl_rows), Decimal("0")) == sum((row.credit for row in gl_rows), Decimal("0"))
        payment_count = database.session.scalar(
            select(func.count(PaymentEntry.id)).where(PaymentEntry.id.in_([first_payment_id, second_payment_id]))
        )
        gl_count = database.session.scalar(
            select(func.count(GLEntry.id)).where(GLEntry.voucher_id.in_([first_payment_id, second_payment_id]))
        )

    duplicate_submit = client.post(f"/cash_management/payment/{second_payment_id}/submit")
    assert duplicate_submit.status_code == 400
    with app.app_context():
        assert (
            database.session.scalar(
                select(func.count(PaymentEntry.id)).where(PaymentEntry.id.in_([first_payment_id, second_payment_id]))
            )
            == payment_count
        )
        assert (
            database.session.scalar(
                select(func.count(GLEntry.id)).where(GLEntry.voucher_id.in_([first_payment_id, second_payment_id]))
            )
            == gl_count
        )
