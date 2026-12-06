# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: una nota de crédito AR aplicada actualiza el saldo efectivo por HTTP."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from cacao_accounting.database import (
    ARAPLedgerEntry,
    ARAPOpenItem,
    CompanyParty,
    GLEntry,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseMatchingConfig,
    SalesInvoice,
    SalesInvoiceItem,
    User,
    database,
)
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.reportes.services import AgingFilters, SubledgerFilters, get_aging_report, get_ar_ap_subledger
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company


def _prepare(app, suffix: str) -> dict[str, str]:
    """Seed service item and capture real party/session identities."""
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        user = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        item = Item(
            code=f"AR-CN-{suffix}",
            name="Servicio para nota AR",
            item_type="service",
            is_stock_item=False,
            is_sale_item=True,
            is_purchase_item=False,
            default_uom="UND",
        )
        database.session.add(item)
        ensure_default_naming_series_for_company("cacao", ["sales_invoice"])
        database.session.commit()
        return {
            "customer_id": str(customer.id),
            "user_id": str(user.id),
            "auth_version": str(user.auth_version),
            "item_code": item.code,
            "item_name": item.name,
        }


def _client(app, seed: dict[str, str]):
    """Create a fresh authenticated Flask session."""
    client = app.test_client()
    with client.session_transaction() as session:
        session.update({"_user_id": seed["user_id"], "_auth_version": int(seed["auth_version"]), "_fresh": True})
    return client


def _create_invoice(client, seed: dict[str, str], marker: str) -> str:
    """Create a direct NIO 100 service invoice through HTTP."""
    response = client.post(
        "/sales/sales-invoice/new",
        data={
            "company": "cacao",
            "currency": "NIO",
            "posting_date": "2026-05-15",
            "customer_id": seed["customer_id"],
            "remarks": marker,
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "2",
            "rate_0": "50",
            "uom_0": "UND",
        },
    )
    assert response.status_code == 302
    with client.application.app_context():
        invoice = database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        invoice_id = str(invoice.id)
    response = client.post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1, response.get_data(as_text=True)[-1500:]
        assert invoice.grand_total == Decimal("100")
    return invoice_id


def _create_credit_note(client, seed: dict[str, str], invoice_id: str, marker: str) -> str:
    """Create and post a partial NIO 40 credit note against its invoice."""
    with client.application.app_context():
        source_line = database.session.execute(select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice_id)).scalar_one()
        source_line_id = str(source_line.id)
    response = client.post(
        f"/sales/sales-invoice/new?document_type=sales_credit_note&from_invoice={invoice_id}",
        data={
            "company": "cacao",
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "customer_id": seed["customer_id"],
            "remarks": marker,
            "document_type": "sales_credit_note",
            "from_invoice": invoice_id,
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "0.8",
            "rate_0": "50",
            "uom_0": "UND",
            "source_type_0": "sales_invoice",
            "source_id_0": invoice_id,
            "source_item_id_0": source_line_id,
        },
    )
    assert response.status_code == 302
    with client.application.app_context():
        note = database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        note_id = str(note.id)
    response = client.post(f"/sales/sales-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        note = database.session.get(SalesInvoice, note_id)
        assert note is not None and note.docstatus == 1, response.get_data(as_text=True)[-1500:]
        assert note.document_type == "sales_credit_note"
        assert note.grand_total == Decimal("40")
    return note_id


def _report_rows(
    app, party_id: str, cutoff: date, party_type: str = "customer"
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """Return effective per-document balances from Aging and subledger reports."""
    with app.app_context():
        filters = dict(company="cacao", party_type=party_type, party_id=party_id, as_of_date=cutoff)
        aging = get_aging_report(AgingFilters(**filters))
        subledger = get_ar_ap_subledger(SubledgerFilters(**filters))
        return (
            {row.source_id: row.values["outstanding_amount"] for row in aging.rows},
            {row.source_id: row.values["outstanding_amount"] for row in subledger.rows},
        )


def _prepare_ap(app, suffix: str) -> dict[str, str]:
    """Configure a permitted direct service purchase and capture identities."""
    with app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        company_party = database.session.execute(
            select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)
        ).scalar_one()
        company_party.allow_purchase_invoice_without_order = True
        company_party.allow_purchase_invoice_without_receipt = True
        matching = database.session.execute(select(PurchaseMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
        if matching is None:
            matching = PurchaseMatchingConfig(
                company="cacao",
                matching_type="2-way",
                require_purchase_order=False,
                bridge_account_required=False,
                auto_reconcile=False,
            )
            database.session.add(matching)
        matching.require_purchase_order = False
        matching.auto_reconcile = False
        item = Item(
            code=f"AP-CN-{suffix}",
            name="Servicio para nota AP",
            item_type="service",
            is_stock_item=False,
            is_sale_item=False,
            is_purchase_item=True,
            default_uom="UND",
        )
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        database.session.add(item)
        ensure_default_naming_series_for_company("cacao", ["purchase_invoice"])
        database.session.commit()
        return {
            "supplier_id": str(supplier.id),
            "user_id": str(admin.id),
            "auth_version": str(admin.auth_version),
            "item_code": item.code,
            "item_name": item.name,
        }


def _create_ap_invoice(client, seed: dict[str, str], marker: str) -> str:
    """Create and post an NIO 100 service payable invoice through HTTP."""
    response = client.post(
        "/buying/purchase-invoice/new",
        data={
            "company": "cacao",
            "transaction_currency": "NIO",
            "posting_date": "2026-05-15",
            "supplier_id": seed["supplier_id"],
            "supplier_invoice_no": marker,
            "document_type": "purchase_invoice",
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "2",
            "rate_0": "50",
            "uom_0": "UND",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no=marker)).scalar_one()
        invoice_id = str(invoice.id)
    response = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1, response.get_data(as_text=True)[-1500:]
        assert invoice.grand_total == Decimal("100")
    return invoice_id


def _create_ap_credit_note(client, seed: dict[str, str], invoice_id: str, marker: str) -> str:
    """Create and post a partial NIO 40 commercial AP credit note through HTTP."""
    response = client.post(
        f"/buying/purchase-invoice/new?document_type=purchase_credit_note&from_invoice={invoice_id}",
        data={
            "company": "cacao",
            "transaction_currency": "NIO",
            "posting_date": "2026-05-20",
            "supplier_id": seed["supplier_id"],
            "supplier_invoice_no": marker,
            "document_type": "purchase_credit_note",
            "credit_note_type": "commercial_adjustment",
            "from_invoice": invoice_id,
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "0.8",
            "rate_0": "50",
            "uom_0": "UND",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with client.application.app_context():
        note = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no=marker)).scalar_one()
        note_id = str(note.id)
    response = client.post(f"/buying/purchase-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        note = database.session.get(PurchaseInvoice, note_id)
        assert note is not None and note.docstatus == 1, response.get_data(as_text=True)[-1500:]
        assert note.document_type == "purchase_credit_note"
        assert note.grand_total == Decimal("40")
    return note_id


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_nota_credito_ar_parcial_cancelacion_y_saldos_http(request, environment_fixture, desktop_mode):
    """Partial credit-note application changes open balances without adding GL."""
    app = request.getfixturevalue(environment_fixture).app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    invoice_id = _create_invoice(client, seed, f"AR-CN-INV-{uuid4().hex[:8]}")

    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("100.0000")
        original_invoice_gl = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="sales_invoice", voucher_id=invoice_id)
        ).all()
        assert original_invoice_gl

    note_id = _create_credit_note(client, seed, invoice_id, f"AR-CN-NOTE-{uuid4().hex[:8]}")

    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        note = database.session.get(SalesInvoice, note_id)
        assert invoice is not None and note is not None
        assert invoice.outstanding_amount == Decimal("60")
        assert compute_outstanding_amount(invoice) == Decimal("60")
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("100.0000")
        assert ARAPLedgerEntry.document_balance("sales_credit_note", note_id) == Decimal("-40.0000")
        assert compute_outstanding_amount(note) == Decimal("0")
        note_cache = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="sales_credit_note", document_id=note_id)
        ).scalar_one()
        assert note_cache.unallocated_amount == Decimal("0.0000")
        invoice_cache = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="sales_invoice", document_id=invoice_id)
        ).scalar_one()
        assert invoice_cache.unallocated_amount == Decimal("60.00000000")
        note_gl = database.session.scalars(select(GLEntry).filter_by(voucher_id=note_id)).all()
        gl_count_after_post = database.session.scalar(select(func.count(GLEntry.id)))
        assert note_gl and len(note_gl) == 4
        assert gl_count_after_post == len(original_invoice_gl) + len(note_gl)
        assert all(row.is_cancelled is False and row.is_reversal is False for row in original_invoice_gl)

    expected_subledger = {
        invoice_id: Decimal("60.0000"),
        note_id: Decimal("0.0000"),
    }
    aging_rows, subledger_rows = _report_rows(app, seed["customer_id"], date.today())
    assert aging_rows == {invoice_id: Decimal("60.0000")}
    assert subledger_rows == expected_subledger

    cancelled = client.post(
        f"/sales/sales-invoice/{note_id}/cancel",
        data={"reason": "Nota emitida por error", "cancellation_date": "2026-05-20"},
        follow_redirects=True,
    )
    assert cancelled.status_code == 200
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        note = database.session.get(SalesInvoice, note_id)
        assert invoice is not None and note is not None and note.docstatus == 2
        assert invoice.outstanding_amount == Decimal("100")
        assert compute_outstanding_amount(invoice) == Decimal("100")
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("100.0000")
        assert compute_outstanding_amount(note) == Decimal("0")
        invoice_cache = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="sales_invoice", document_id=invoice_id)
        ).scalar_one()
        note_cache = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="sales_credit_note", document_id=note_id)
        ).scalar_one()
        assert invoice_cache.unallocated_amount == Decimal("100.00000000")
        assert note_cache.unallocated_amount == Decimal("0.00000000")
        all_note_gl = database.session.scalars(select(GLEntry).filter_by(voucher_id=note_id)).all()
        assert len(all_note_gl) > len(note_gl)
        assert all(row.is_cancelled is False for row in note_gl)

    aging_after, subledger_after = _report_rows(app, seed["customer_id"], date.today())
    assert aging_after == {invoice_id: Decimal("100.0000")}
    assert subledger_after == {invoice_id: Decimal("100.0000")}


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_nota_credito_ap_parcial_cancelacion_y_saldos_http(request, environment_fixture, desktop_mode):
    """Partial AP credit-note applications synchronize document and settlement balances."""
    app = request.getfixturevalue(environment_fixture).app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare_ap(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    invoice_id = _create_ap_invoice(client, seed, f"AP-CN-INV-{uuid4().hex[:8]}")

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("100.0000")
        invoice_gl = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id)
        ).all()
        assert invoice_gl

    note_id = _create_ap_credit_note(client, seed, invoice_id, f"AP-CN-NOTE-{uuid4().hex[:8]}")

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        note = database.session.get(PurchaseInvoice, note_id)
        assert invoice is not None and note is not None
        assert invoice.outstanding_amount == Decimal("60")
        assert compute_outstanding_amount(invoice) == Decimal("60")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("100.0000")
        assert ARAPLedgerEntry.document_balance("purchase_credit_note", note_id) == Decimal("-40.0000")
        assert compute_outstanding_amount(note) == Decimal("0")
        invoice_cache = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="purchase_invoice", document_id=invoice_id)
        ).scalar_one()
        note_cache = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="purchase_credit_note", document_id=note_id)
        ).scalar_one()
        assert invoice_cache.unallocated_amount == Decimal("60.00000000")
        assert note_cache.unallocated_amount == Decimal("0.00000000")
        note_gl = database.session.scalars(select(GLEntry).filter_by(voucher_id=note_id)).all()
        assert note_gl
        assert database.session.scalar(select(func.count(GLEntry.id))) == len(invoice_gl) + len(note_gl)

    aging_rows, subledger_rows = _report_rows(app, seed["supplier_id"], date.today(), "supplier")
    assert aging_rows == {invoice_id: Decimal("60.0000")}
    assert subledger_rows == {invoice_id: Decimal("60.0000"), note_id: Decimal("0.0000")}

    cancelled = client.post(
        f"/buying/purchase-invoice/{note_id}/cancel",
        data={"reason": "Nota recibida por error", "cancellation_date": "2026-05-20"},
        follow_redirects=True,
    )
    assert cancelled.status_code == 200
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        note = database.session.get(PurchaseInvoice, note_id)
        assert invoice is not None and note is not None and note.docstatus == 2
        assert invoice.outstanding_amount == Decimal("100")
        assert compute_outstanding_amount(invoice) == Decimal("100")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("100.0000")
        assert compute_outstanding_amount(note) == Decimal("0")
        invoice_cache = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="purchase_invoice", document_id=invoice_id)
        ).scalar_one()
        note_cache = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="purchase_credit_note", document_id=note_id)
        ).scalar_one()
        assert invoice_cache.unallocated_amount == Decimal("100.00000000")
        assert note_cache.unallocated_amount == Decimal("0.00000000")
        note_gl_after_cancel = database.session.scalars(select(GLEntry).filter_by(voucher_id=note_id)).all()
        assert len(note_gl_after_cancel) > len(note_gl)
        assert all(not row.is_cancelled for row in note_gl)

    aging_after, subledger_after = _report_rows(app, seed["supplier_id"], date.today(), "supplier")
    assert aging_after == {invoice_id: Decimal("100.0000")}
    assert subledger_after == {invoice_id: Decimal("100.0000")}


def test_nota_credito_no_puede_exceder_el_saldo_de_la_factura(entorno_contable_sqlite_persistente):
    """An over-credit note is rejected atomically without leaving GL evidence."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    invoice_id = _create_invoice(client, seed, f"AR-OVER-INV-{uuid4().hex[:8]}")
    with app.app_context():
        source_line = database.session.execute(select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice_id)).scalar_one()
        source_line_id = str(source_line.id)
    marker = f"AR-OVER-NOTE-{uuid4().hex[:8]}"
    response = client.post(
        f"/sales/sales-invoice/new?document_type=sales_credit_note&from_invoice={invoice_id}",
        data={
            "company": "cacao",
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "customer_id": seed["customer_id"],
            "remarks": marker,
            "document_type": "sales_credit_note",
            "from_invoice": invoice_id,
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "2.1",
            "rate_0": "50",
            "uom_0": "UND",
            "source_type_0": "sales_invoice",
            "source_id_0": invoice_id,
            "source_item_id_0": source_line_id,
        },
    )
    assert response.status_code == 302
    with client.session_transaction() as session:
        flashes = session.get("_flashes", [])
    assert any("excede el pendiente disponible" in message for _category, message in flashes)
    with app.app_context():
        assert database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one_or_none() is None
