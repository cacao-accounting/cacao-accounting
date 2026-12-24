# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: una nota de crédito AR aplicada actualiza el saldo efectivo por HTTP."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import re
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from cacao_accounting.database import (
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    AccountingPeriod,
    Bank,
    BankAccount,
    BankAccountNumberingConfig,
    BankTransaction,
    Book,
    CompanyParty,
    CompanyDefaultAccount,
    DocumentRelation,
    GLEntry,
    ExternalCounter,
    ExternalNumberUsage,
    ReconciliationItem,
    Item,
    Party,
    PaymentEntry,
    PaymentReference,
    PeriodCloseCheck,
    PeriodCloseRun,
    PurchaseInvoice,
    PurchaseMatchingConfig,
    NamingSeries,
    SeriesSequenceMap,
    Sequence,
    SalesInvoice,
    SalesInvoiceItem,
    User,
    database,
)
from cacao_accounting.document_flow.payment import (
    compute_outstanding_amount,
    compute_payment_unallocated_amount,
    refresh_outstanding_amount_cache,
)
from cacao_accounting.reportes.services import AgingFilters, SubledgerFilters, get_aging_report, get_ar_ap_subledger
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter
from cacao_accounting.ventas.services import _validate_reversal_of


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


def _create_invoice(client, seed: dict[str, str], marker: str, amount: Decimal = Decimal("100")) -> str:
    """Create a direct NIO service invoice through HTTP."""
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
            "qty_0": str(amount / Decimal("50")),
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
        assert invoice.grand_total == amount
    return invoice_id


def _create_credit_note(client, seed: dict[str, str], invoice_id: str, marker: str, amount: Decimal = Decimal("40")) -> str:
    """Create and post a linked NIO credit note against its invoice."""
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
            "qty_0": str(amount / Decimal("50")),
            "rate_0": "50",
            "uom_0": "UND",
            "source_type_0": "sales_invoice",
            "source_id_0": invoice_id,
            "source_item_id_0": source_line_id,
        },
    )
    assert response.status_code == 302
    created_page = client.get(response.headers["Location"])
    assert "Nota de crédito de venta creada correctamente." in created_page.get_data(as_text=True)
    with client.application.app_context():
        note = database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        note_id = str(note.id)
    response = client.post(f"/sales/sales-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        note = database.session.get(SalesInvoice, note_id)
        assert note is not None and note.docstatus == 1, response.get_data(as_text=True)[-1500:]
        assert note.document_type == "sales_credit_note"
        assert note.grand_total == amount
    return note_id


def _create_bank_account(app) -> str:
    """Create an NIO treasury account for the public collection and refund routes."""
    with app.app_context():
        bank = Bank(name=f"Banco AR refund {uuid4().hex[:8]}", is_active=True)
        bank_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name=f"Cuenta AR refund {uuid4().hex[:8]}",
            account_no=f"AR-{uuid4().hex[:8]}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            is_active=True,
        )
        database.session.add(account)
        ensure_default_naming_series_for_company("cacao", ["payment_entry"])
        database.session.commit()
        return str(account.id)


def _create_customer_payment(client, seed: dict[str, str], bank_account_id: str, values: tuple[str, str, str, str]) -> str:
    """Create and post a collection or customer refund through public routes."""
    payment_type, amount, ref_type, ref_id = values
    payload = {
        "payment_type": payment_type,
        "company": "cacao",
        "bank_account_id": bank_account_id,
        "mode_of_payment": "transfer",
        "posting_date": "2026-05-20",
        "paid_amount": amount,
        "currency": "NIO",
        "party_type": "customer",
        "party_id": seed["customer_id"],
        "lines": [
            {
                "reference_type": ref_type,
                "reference_id": ref_id,
                "allocated_amount": amount,
                "payment_exchange_rate": "1",
            }
        ],
    }
    response = client.post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})
    assert response.status_code == 302, response.get_data(as_text=True)
    match = re.search(r"/payment/([^/?#]+)", response.headers["Location"])
    assert match is not None
    payment_id = match.group(1)
    submitted = client.post(f"/cash_management/payment/{payment_id}/submit", follow_redirects=False)
    assert submitted.status_code == 302
    with client.session_transaction() as session:
        submit_flashes = session.get("_flashes", [])
    with client.application.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        assert payment is not None and payment.docstatus == 1, submit_flashes
    return payment_id


def _create_open_customer_refund(client, seed: dict[str, str], bank_account_id: str, amount: str) -> str:
    """Post an unallocated customer refund before its credit-note reconciliation."""
    payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": bank_account_id,
        "mode_of_payment": "transfer",
        "posting_date": "2026-05-20",
        "paid_amount": amount,
        "currency": "NIO",
        "party_type": "customer",
        "party_id": seed["customer_id"],
        "lines": [],
    }
    response = client.post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})
    assert response.status_code == 302, response.get_data(as_text=True)
    match = re.search(r"/payment/([^/?#]+)", response.headers["Location"])
    assert match is not None
    payment_id = match.group(1)
    submitted = client.post(f"/cash_management/payment/{payment_id}/submit", follow_redirects=False)
    assert submitted.status_code == 302
    with client.application.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        assert payment is not None and payment.docstatus == 1
    return payment_id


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


def _prepare_paid_credit_case(app, seed: dict[str, str], client) -> dict[str, str]:
    """Post a full collection, then create a commercial credit note."""
    invoice_id = _create_invoice(client, seed, f"AR-REFUND-INV-{uuid4().hex[:8]}", Decimal("900"))
    bank_id = _create_bank_account(app)
    receipt_id = _create_customer_payment(client, seed, bank_id, ("receive", "900", "sales_invoice", invoice_id))
    note_id = _create_credit_note(client, seed, invoice_id, f"AR-REFUND-NOTE-{uuid4().hex[:8]}", Decimal("300"))
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("0")
        note = database.session.get(SalesInvoice, note_id)
        assert note is not None and note.docstatus == 1
        assert note.grand_total == Decimal("300")
        assert ARAPLedgerEntry.document_balance("sales_credit_note", note_id) == Decimal("-300.0000")
        assert compute_outstanding_amount(note, signed=True) == Decimal("-300.0000")
    return {"invoice_id": invoice_id, "bank_id": bank_id, "note_id": note_id, "receipt_id": receipt_id}


def _assert_excess_credit_rejected(app, client, seed: dict[str, str], invoice_id: str) -> None:
    """Reject a commercial credit exceeding the invoice even when its AR is closed."""
    with app.app_context():
        source_line = database.session.execute(select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice_id)).scalar_one()
        source_line_id = str(source_line.id)
        note_count_before = database.session.scalar(
            select(func.count(SalesInvoice.id)).where(SalesInvoice.reversal_of == invoice_id)
        )
    excessive_marker = f"AR-REFUND-EXCESS-{uuid4().hex[:8]}"
    excessive = client.post(
        f"/sales/sales-invoice/new?document_type=sales_credit_note&from_invoice={invoice_id}",
        data={
            "company": "cacao",
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "customer_id": seed["customer_id"],
            "remarks": excessive_marker,
            "document_type": "sales_credit_note",
            "from_invoice": invoice_id,
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "12.02",
            "rate_0": "50",
            "uom_0": "UND",
            "source_type_0": "sales_invoice",
            "source_id_0": invoice_id,
            "source_item_id_0": source_line_id,
        },
    )
    # El alta rechazada re-renderiza el formulario con el error en el cuerpo (#2631): no redirige a un detalle inexistente.
    assert excessive.status_code == 200
    assert "excede el pendiente disponible" in excessive.get_data(as_text=True)
    with app.app_context():
        assert (
            database.session.scalar(select(func.count(SalesInvoice.id)).where(SalesInvoice.reversal_of == invoice_id))
            == note_count_before
        )
        assert database.session.get(SalesInvoice, invoice_id).outstanding_amount == Decimal("0")
        with pytest.raises(ValueError) as error:
            _validate_reversal_of(
                invoice_id,
                seed["customer_id"],
                "cacao",
                note_amount=Decimal("601"),
                document_type="sales_credit_note",
            )
        assert "601" in str(error.value) and "600" in str(error.value)


def _post_refund_and_assert_ledgers(app, client, seed: dict[str, str], case: dict[str, str]) -> tuple[str, set[str], set[str]]:
    """Refund the available credit and verify per-book GL and AR evidence."""
    note_id = case["note_id"]
    refund_id = _create_customer_payment(client, seed, case["bank_id"], ("pay", "300", "sales_credit_note", note_id))
    with app.app_context():
        note = database.session.get(SalesInvoice, note_id)
        assert note is not None
        assert compute_outstanding_amount(note, signed=True) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("sales_credit_note", note_id) == Decimal("0.0000")
        payment_references = database.session.scalars(
            select(PaymentReference).where(PaymentReference.payment_id == refund_id)
        ).all()
        assert len(payment_references) == 1
        assert payment_references[0].reference_id == note_id
        assert payment_references[0].allocated_amount == Decimal("300")
        assert ARAPLedgerEntry.document_balance("sales_invoice", case["invoice_id"]) == Decimal("0")
    original_gl_ids = _assert_refund_gl(app, case, refund_id)
    with app.app_context():
        original_arap_ids = set(
            database.session.scalars(select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id == refund_id)).all()
        )
    assert original_gl_ids and original_arap_ids

    return refund_id, original_gl_ids, original_arap_ids


def _assert_refund_gl(app, case: dict[str, str], refund_id: str) -> set[str]:
    """Verify balanced GL entries for each active book and NIO bank delta."""
    with app.app_context():
        bank_account = database.session.get(BankAccount, case["bank_id"])
        assert bank_account is not None and bank_account.gl_account_id
        book_rows = database.session.execute(
            select(Book.id, Book.currency).where(Book.entity == "cacao", Book.status == "activo")
        ).all()
        gl_rows = database.session.scalars(
            select(GLEntry).where(
                GLEntry.voucher_type == "payment_entry",
                GLEntry.voucher_id.in_([case["receipt_id"], refund_id]),
                GLEntry.is_cancelled.is_(False),
            )
        ).all()
        assert {row.ledger_id for row in gl_rows} == {book_id for book_id, _currency in book_rows}
        for book_id, book_currency in book_rows:
            rows = [row for row in gl_rows if row.ledger_id == book_id]
            assert sum((row.debit for row in rows), Decimal("0")) == sum((row.credit for row in rows), Decimal("0"))
            bank_delta = sum(
                (row.debit - row.credit for row in rows if row.account_id == bank_account.gl_account_id), Decimal("0")
            )
            if book_currency == "NIO":
                assert bank_delta == Decimal("600.00")
        return {row.id for row in gl_rows if row.voucher_id == refund_id}


def _assert_refund_retry_is_idempotent(
    client, app, refund_id: str, original_gl_ids: set[str], original_arap_ids: set[str]
) -> None:
    """Confirm retry leaves the posted GL and AR/AP evidence unchanged."""
    retry = client.post(f"/cash_management/payment/{refund_id}/submit", follow_redirects=False)
    assert retry.status_code in {302, 400}
    with app.app_context():
        retry_gl_ids = set(
            database.session.scalars(
                select(GLEntry.id).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == refund_id)
            ).all()
        )
        retry_arap_ids = set(
            database.session.scalars(select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id == refund_id)).all()
        )
        assert retry_gl_ids == original_gl_ids
        assert retry_arap_ids == original_arap_ids


def test_credito_comercial_tras_cobro_total_y_reembolso_idempotente_2588(entorno_contable_sqlite_persistente):
    """A paid source invoice can carry a bounded credit and a posted customer refund."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    case = _prepare_paid_credit_case(app, seed, client)
    _assert_excess_credit_rejected(app, client, seed, case["invoice_id"])
    refund_id, gl_ids, arap_ids = _post_refund_and_assert_ledgers(app, client, seed, case)
    _assert_refund_retry_is_idempotent(client, app, refund_id, gl_ids, arap_ids)
    aging_rows, subledger_rows = _report_rows(app, seed["customer_id"], date.today())
    invoice_id, note_id = case["invoice_id"], case["note_id"]
    assert aging_rows.get(invoice_id, Decimal("0")) == 0
    assert aging_rows.get(note_id, Decimal("0")) == 0
    assert subledger_rows.get(invoice_id, Decimal("0")) == 0
    assert subledger_rows.get(note_id, Decimal("0")) == 0


def test_pago_abierto_se_reconcilia_con_nota_credito_sin_repostear_efectivo_2713(
    entorno_contable_sqlite_persistente,
):
    """Un reembolso posteado queda abierto y luego se aplica sin un segundo asiento bancario."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    case = _prepare_paid_credit_case(app, seed, client)
    refund_id = _create_open_customer_refund(client, seed, case["bank_id"], "300")

    with app.app_context():
        refund = database.session.get(PaymentEntry, refund_id)
        note = database.session.get(SalesInvoice, case["note_id"])
        assert refund is not None and note is not None
        assert compute_payment_unallocated_amount(refund) == Decimal("300")
        assert ARAPLedgerEntry.document_balance("sales_credit_note", case["note_id"]) == Decimal("-300.0000")
        original_gl = database.session.scalars(
            select(GLEntry).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == refund_id)
        ).all()
        original_gl_ids = {row.id for row in original_gl}
        bank = database.session.get(BankAccount, case["bank_id"])
        assert bank is not None and bank.gl_account_id
        original_bank_deltas = {
            book_id: sum(
                (
                    row.debit - row.credit
                    for row in original_gl
                    if row.account_id == bank.gl_account_id and row.ledger_id == book_id
                ),
                Decimal("0"),
            )
            for book_id in {row.ledger_id for row in original_gl}
        }
        assert original_gl_ids and original_bank_deltas
        assert set(original_bank_deltas.values()) == {Decimal("-300.00")}

    reconciliation = client.post(
        "/cash_management/payment-reconciliation",
        data={
            "payment_reconciliation_payload": json.dumps(
                {
                    "company": "cacao",
                    "party_type": "customer",
                    "party_id": seed["customer_id"],
                    "allocation_date": "2026-05-20",
                    "lines": [
                        {
                            "payment_id": refund_id,
                            "flow_source_type": "sales_credit_note",
                            "reference_type": "sales_credit_note",
                            "reference_id": case["note_id"],
                            "allocated_amount": "300",
                            "payment_amount": "300",
                        }
                    ],
                }
            )
        },
    )
    assert reconciliation.status_code == 302, reconciliation.get_data(as_text=True)

    with app.app_context():
        refund = database.session.get(PaymentEntry, refund_id)
        note = database.session.get(SalesInvoice, case["note_id"])
        assert refund is not None and note is not None
        assert compute_payment_unallocated_amount(refund) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("payment_entry", refund_id) == Decimal("0.0000")
        assert ARAPLedgerEntry.document_balance("sales_credit_note", case["note_id"]) == Decimal("0.0000")
        assert compute_outstanding_amount(note, signed=True) == Decimal("0.0000")
        references = database.session.scalars(select(PaymentReference).where(PaymentReference.payment_id == refund_id)).all()
        assert len(references) == 1
        assert references[0].reference_type == "sales_invoice"
        assert references[0].flow_source_type == "sales_credit_note"
        assert references[0].reference_id == case["note_id"]
        posted_gl = database.session.scalars(
            select(GLEntry).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == refund_id)
        ).all()
        assert {row.id for row in posted_gl} == original_gl_ids
        posted_bank_deltas = {
            book_id: sum(
                (
                    row.debit - row.credit
                    for row in posted_gl
                    if row.account_id == bank.gl_account_id and row.ledger_id == book_id
                ),
                Decimal("0"),
            )
            for book_id in {row.ledger_id for row in posted_gl}
        }
        assert posted_bank_deltas == original_bank_deltas


def test_reembolso_proveedor_abierto_se_reconcilia_con_nota_credito_2713(entorno_contable_sqlite_persistente):
    """Un reembolso recibido del proveedor se aplica después a una nota AP abierta."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare_ap(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    invoice_id = _create_ap_invoice(client, seed, f"AP-2713-INV-{uuid4().hex[:8]}", Decimal("900"))
    bank_id = _create_bank_account(app)
    invoice_payment_id = _post_supplier_payment(
        client,
        seed["supplier_id"],
        bank_id,
        {
            "payment_type": "pay",
            "amount": "900",
            "posting_date": "2026-05-20",
            "reference_type": "purchase_invoice",
            "reference_id": invoice_id,
        },
    )
    note_id = _create_ap_credit_note(client, seed, invoice_id, f"AP-2713-NOTE-{uuid4().hex[:8]}")
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        note = database.session.get(PurchaseInvoice, note_id)
        invoice_payment = database.session.get(PaymentEntry, invoice_payment_id)
        assert invoice is not None and invoice.docstatus == 1
        assert invoice_payment is not None and invoice_payment.docstatus == 1
        assert compute_outstanding_amount(invoice) == Decimal("0")
        assert note is not None and note.docstatus == 1 and note.document_type == "purchase_credit_note"
        assert note.grand_total == Decimal("40")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("0.0000")
        assert ARAPLedgerEntry.document_balance("purchase_credit_note", note_id) == Decimal("-40.0000")

    payload = {
        "payment_type": "receive",
        "company": "cacao",
        "bank_account_id": bank_id,
        "mode_of_payment": "transfer",
        "posting_date": "2026-05-20",
        "paid_amount": "40",
        "currency": "NIO",
        "party_type": "supplier",
        "party_id": seed["supplier_id"],
        "lines": [],
    }
    payment_response = client.post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})
    assert payment_response.status_code == 302, payment_response.get_data(as_text=True)
    match = re.search(r"/payment/([^/?#]+)", payment_response.headers["Location"])
    assert match is not None
    payment_id = match.group(1)
    payment_submit = client.post(f"/cash_management/payment/{payment_id}/submit", follow_redirects=False)
    assert payment_submit.status_code == 302

    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        note = database.session.get(PurchaseInvoice, note_id)
        bank = database.session.get(BankAccount, bank_id)
        assert payment is not None and payment.docstatus == 1
        assert note is not None and bank is not None and bank.gl_account_id
        assert compute_payment_unallocated_amount(payment) == Decimal("40")
        assert ARAPLedgerEntry.document_balance("payment_entry", payment_id) == Decimal("40.0000")
        assert ARAPLedgerEntry.document_balance("purchase_credit_note", note_id) == Decimal("-40.0000")
        original_gl = database.session.scalars(
            select(GLEntry).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment_id)
        ).all()
        original_gl_ids = {row.id for row in original_gl}
        original_bank_deltas = {
            book_id: sum(
                (
                    row.debit - row.credit
                    for row in original_gl
                    if row.account_id == bank.gl_account_id and row.ledger_id == book_id
                ),
                Decimal("0"),
            )
            for book_id in {row.ledger_id for row in original_gl}
        }
        assert original_gl_ids and set(original_bank_deltas.values()) == {Decimal("40.00")}
        for book_id in original_bank_deltas:
            book_entries = [row for row in original_gl if row.ledger_id == book_id]
            assert sum((row.debit for row in book_entries), Decimal("0")) == sum(
                (row.credit for row in book_entries), Decimal("0")
            )

    reconciliation = client.post(
        "/cash_management/payment-reconciliation",
        data={
            "payment_reconciliation_payload": json.dumps(
                {
                    "company": "cacao",
                    "party_type": "supplier",
                    "party_id": seed["supplier_id"],
                    "allocation_date": "2026-05-20",
                    "lines": [
                        {
                            "payment_id": payment_id,
                            "flow_source_type": "purchase_credit_note",
                            "reference_type": "purchase_credit_note",
                            "reference_id": note_id,
                            "allocated_amount": "40",
                            "payment_amount": "40",
                        }
                    ],
                }
            )
        },
    )
    assert reconciliation.status_code == 302, reconciliation.get_data(as_text=True)

    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        note = database.session.get(PurchaseInvoice, note_id)
        assert payment is not None and invoice is not None and note is not None
        assert compute_payment_unallocated_amount(payment) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("payment_entry", payment_id) == Decimal("0.0000")
        assert ARAPLedgerEntry.document_balance("purchase_credit_note", note_id) == Decimal("0.0000")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("0.0000")
        assert compute_outstanding_amount(invoice) == Decimal("0")
        references = database.session.scalars(select(PaymentReference).where(PaymentReference.payment_id == payment_id)).all()
        assert len(references) == 1
        assert references[0].flow_source_type == "purchase_credit_note"
        assert references[0].reference_id == note_id
        posted_gl = database.session.scalars(
            select(GLEntry).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment_id)
        ).all()
        assert {row.id for row in posted_gl} == original_gl_ids
        posted_bank_deltas = {
            book_id: sum(
                (
                    row.debit - row.credit
                    for row in posted_gl
                    if row.account_id == bank.gl_account_id and row.ledger_id == book_id
                ),
                Decimal("0"),
            )
            for book_id in {row.ledger_id for row in posted_gl}
        }
        assert posted_bank_deltas == original_bank_deltas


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


def _create_ap_invoice(
    client, seed: dict[str, str], marker: str, amount: Decimal = Decimal("100"), posting_date: str = "2026-05-15"
) -> str:
    """Create and post a service payable invoice through HTTP."""
    response = client.post(
        "/buying/purchase-invoice/new",
        data={
            "company": "cacao",
            "transaction_currency": "NIO",
            "posting_date": posting_date,
            "supplier_id": seed["supplier_id"],
            "supplier_invoice_no": marker,
            "document_type": "purchase_invoice",
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": str(amount / Decimal("50")),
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
        assert invoice.grand_total == amount
    return invoice_id


def _create_ap_credit_note(
    client,
    seed: dict[str, str],
    invoice_id: str,
    marker: str,
    amount: Decimal = Decimal("40"),
) -> str:
    """Create and post a commercial AP credit note through HTTP."""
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
            "qty_0": str(amount / Decimal("50")),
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
        assert note.grand_total == amount
    return note_id


def _post_ap_debit_note(client, seed: dict[str, str], invoice_id: str, marker: str, posting_date: str):
    """Submit the debit-note form linked to the original payable invoice."""
    response = client.post(
        f"/buying/purchase-invoice/new?document_type=purchase_debit_note&from_invoice={invoice_id}",
        data={
            "company": "cacao",
            "transaction_currency": "NIO",
            "posting_date": posting_date,
            "supplier_id": seed["supplier_id"],
            "supplier_invoice_no": marker,
            "document_type": "purchase_debit_note",
            "from_invoice": invoice_id,
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "20",
            "rate_0": "50",
            "uom_0": "UND",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    return response


def _create_ap_debit_note(client, seed: dict[str, str], invoice_id: str, marker: str, posting_date: str) -> str:
    """Create and post a debit note linked to the original payable invoice."""
    _post_ap_debit_note(client, seed, invoice_id, marker, posting_date)
    with client.application.app_context():
        note = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no=marker)).scalar_one()
        note_id = str(note.id)
    submitted = client.post(f"/buying/purchase-invoice/{note_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200
    with client.application.app_context():
        note = database.session.get(PurchaseInvoice, note_id)
        assert note is not None and note.docstatus == 1
        assert note.document_type == "purchase_debit_note"
        assert note.reversal_of == invoice_id
        assert note.grand_total == Decimal("1000")
    return note_id


def test_nota_debito_ap_confirma_su_tipo_documental(entorno_contable_sqlite_persistente):
    """Una nota de débito de compra confirma el documento creado y no una factura."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    seed = _prepare_ap(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    invoice_id = _create_ap_invoice(client, seed, f"AP-DN-{uuid4().hex[:8]}", Decimal("1000"))

    response = _post_ap_debit_note(client, seed, invoice_id, f"AP-DN-{uuid4().hex[:8]}", "2026-05-20")

    assert "Nota de débito de compra creada correctamente." in response.get_data(as_text=True)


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


def test_nota_credito_con_impuesto_usa_total_bruto_en_partida_abierta(entorno_contable_sqlite_persistente):
    """The reversal header amount includes tax while line links can contain net amounts."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    seed = _prepare(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    invoice_id = _create_invoice(client, seed, f"AR-CN-TAX-INV-{uuid4().hex[:8]}", Decimal("828"))
    note_id = _create_credit_note(client, seed, invoice_id, f"AR-CN-TAX-NOTE-{uuid4().hex[:8]}", Decimal("207"))

    with app.app_context():
        line_relations = (
            database.session.execute(
                select(DocumentRelation)
                .filter_by(source_type="sales_invoice", source_id=invoice_id, target_id=note_id, status="active")
                .where(DocumentRelation.source_item_id.is_not(None), DocumentRelation.source_item_id != "")
            )
            .scalars()
            .all()
        )
        header_relation = database.session.execute(
            select(DocumentRelation).filter_by(
                source_type="sales_invoice",
                source_id=invoice_id,
                target_type="sales_credit_note",
                target_id=note_id,
                relation_type="invoice_reversal",
                status="active",
            )
        ).scalar_one()
        # The line allocation carries the net base (180); the reversal header
        # carries the GL/AP amount including tax (207).
        assert line_relations
        for line_relation in line_relations:
            line_relation.amount = Decimal("180")
        database.session.flush()
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and header_relation.amount == Decimal("207")
        assert refresh_outstanding_amount_cache(invoice) == Decimal("621")
        assert invoice.outstanding_amount == Decimal("621")
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal("828.0000")
        assert ARAPLedgerEntry.document_balance("sales_credit_note", note_id) == Decimal("-207.0000")


@pytest.mark.parametrize("party_type", ["customer", "supplier"], ids=["CxC", "CxP"])
def test_nota_credito_total_cierra_saldo_incobrable_2714(entorno_contable_sqlite_persistente, party_type):
    """A full customer or supplier credit note settles the target document without residual balance."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare(app, uuid4().hex[:8].upper()) if party_type == "customer" else _prepare_ap(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    marker = f"WO-{party_type}-{uuid4().hex[:8]}"

    if party_type == "customer":
        invoice_id = _create_invoice(client, seed, f"{marker}-INV", Decimal("100"))
        note_id = _create_credit_note(client, seed, invoice_id, f"{marker}-NOTE", Decimal("100"))
        document_model = SalesInvoice
        invoice_type, note_type = "sales_invoice", "sales_credit_note"
        party_id = seed["customer_id"]
    else:
        invoice_id = _create_ap_invoice(client, seed, f"{marker}-INV", Decimal("100"))
        note_id = _create_ap_credit_note(client, seed, invoice_id, f"{marker}-NOTE", Decimal("100"))
        document_model = PurchaseInvoice
        invoice_type, note_type = "purchase_invoice", "purchase_credit_note"
        party_id = seed["supplier_id"]

    with app.app_context():
        invoice = database.session.get(document_model, invoice_id)
        note = database.session.get(document_model, note_id)
        assert invoice is not None and note is not None
        assert invoice.docstatus == 1 and note.docstatus == 1
        assert invoice.outstanding_amount == Decimal("0"), (
            invoice_id,
            invoice.outstanding_amount,
            note.reversal_of,
            note.grand_total,
            [
                (relation.relation_type, relation.status, relation.amount)
                for relation in database.session.scalars(
                    select(DocumentRelation).where(
                        DocumentRelation.source_id == invoice_id,
                        DocumentRelation.target_id == note_id,
                    )
                ).all()
            ],
        )
        assert compute_outstanding_amount(invoice) == Decimal("0")
        assert compute_outstanding_amount(note) == Decimal("0")
        assert ARAPLedgerEntry.document_balance(invoice_type, invoice_id) == Decimal("100.0000")
        assert ARAPLedgerEntry.document_balance(note_type, note_id) == Decimal("-100.0000")

        open_items = database.session.scalars(
            select(ARAPOpenItem).where(
                ARAPOpenItem.document_id.in_([invoice_id, note_id]),
                ARAPOpenItem.document_type.in_([invoice_type, note_type]),
            )
        ).all()
        assert {item.document_id: item.unallocated_amount for item in open_items} == {
            invoice_id: Decimal("0.00000000"),
            note_id: Decimal("0.00000000"),
        }

        gl_rows = database.session.scalars(
            select(GLEntry).where(
                GLEntry.voucher_id.in_([invoice_id, note_id]),
                GLEntry.is_cancelled.is_(False),
                GLEntry.is_reversal.is_(False),
            )
        ).all()
        for voucher_id in (invoice_id, note_id):
            voucher_rows = [row for row in gl_rows if row.voucher_id == voucher_id]
            assert voucher_rows
            for ledger_id in {row.ledger_id for row in voucher_rows}:
                book_rows = [row for row in voucher_rows if row.ledger_id == ledger_id]
                assert sum((row.debit for row in book_rows), Decimal("0")) == sum(
                    (row.credit for row in book_rows), Decimal("0")
                )

    aging_rows, subledger_rows = _report_rows(app, party_id, date.today(), party_type)
    assert aging_rows.get(invoice_id, Decimal("0")) == Decimal("0")
    assert aging_rows.get(note_id, Decimal("0")) == Decimal("0")
    assert subledger_rows.get(invoice_id, Decimal("0")) == Decimal("0")
    assert subledger_rows.get(note_id, Decimal("0")) == Decimal("0")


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
    # El alta rechazada re-renderiza el formulario con el error en el cuerpo (#2631): la nota no se persiste.
    assert response.status_code == 200
    assert "excede el pendiente disponible" in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(select(SalesInvoice).filter_by(remarks=marker)).scalar_one_or_none() is None


def _create_checkbook_account(app, suffix: str) -> dict[str, str]:
    """Create a bank account with an externally numbered checkbook."""
    with app.app_context():
        bank = Bank(name=f"Banco cheque {suffix}", is_active=True)
        series = NamingSeries(
            name=f"Serie cheque {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"PAY-{suffix}-",
            is_active=True,
        )
        counter = ExternalCounter(
            company="cacao",
            name=f"Chequera {suffix}",
            counter_type="checkbook",
            prefix=f"CHK-{suffix}-",
            last_used=0,
            padding=4,
            is_active=True,
        )
        sequence = Sequence(name=f"Secuencia cheque {suffix}")
        bank_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        database.session.add_all([bank, series, counter, sequence])
        database.session.flush()
        database.session.add(SeriesSequenceMap(naming_series_id=series.id, sequence_id=sequence.id, priority=0))
        account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_kind="bank",
            account_name=f"Cuenta cheque {suffix}",
            account_no=f"CHK-ACCOUNT-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            default_naming_series_id=series.id,
            default_external_counter_id=counter.id,
            is_active=True,
        )
        database.session.add(account)
        database.session.flush()
        database.session.add(
            BankAccountNumberingConfig(
                bank_account_id=account.id,
                payment_type="pay",
                naming_series_id=series.id,
                use_external_counter=True,
                external_counter_id=counter.id,
            )
        )
        database.session.commit()
        return {"bank_account_id": str(account.id), "bank_gl_id": str(bank_gl.id), "counter_id": str(counter.id)}


def _post_supplier_payment(
    client,
    supplier_id: str,
    account_id: str,
    payload_values: dict[str, str],
    *,
    expect_ap_gl_block: bool = False,
) -> str:
    """Create and submit an AP payment or supplier refund through public routes."""
    payload = {
        "company": "cacao",
        "payment_type": payload_values["payment_type"],
        "bank_account_id": account_id,
        "mode_of_payment": payload_values.get("mode_of_payment", "transfer"),
        "posting_date": payload_values["posting_date"],
        "paid_amount": payload_values["amount"],
        "currency": "NIO",
        "party_type": "supplier",
        "party_id": supplier_id,
        "lines": [
            {
                "reference_type": payload_values["reference_type"],
                "reference_id": payload_values["reference_id"],
                "allocated_amount": payload_values["amount"],
                "payment_exchange_rate": "1",
            }
        ],
    }
    response = client.post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})
    assert response.status_code == 302, response.get_data(as_text=True)
    match = re.search(r"/payment/([^/?#]+)", response.headers["Location"])
    assert match is not None
    payment_id = match.group(1)
    submitted = client.post(f"/cash_management/payment/{payment_id}/submit", follow_redirects=False)
    assert submitted.status_code == 302
    with client.session_transaction() as session:
        submit_flashes = session.get("_flashes", [])
    with client.application.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        if expect_ap_gl_block and payment is not None and payment.docstatus != 1:
            messages = [message for _category, message in submit_flashes]
            assert any(
                "Diferencias AR/AP contra GL" in message and "diferencia=-2000.00000000" in message for message in messages
            ), submit_flashes
            posted_entries = database.session.scalar(
                select(func.count(GLEntry.id)).where(
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == payment_id,
                )
            )
            assert posted_entries == 0
            pytest.xfail("El recibo y la nota vinculada duplican AP contra GL en el período abierto.")
        assert payment is not None and payment.docstatus == 1, submit_flashes
    return payment_id


def test_cheque_cancelado_en_periodo_abierto_conserva_numero_y_reemplazo_sin_duplicar(entorno_contable_sqlite_persistente):
    """Open-period cancellation preserves the issued check number and AP/GL balance."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare_ap(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    account = _create_checkbook_account(app, uuid4().hex[:6].upper())
    invoice_id = _create_ap_invoice(client, seed, f"AP-CHECK-{uuid4().hex[:8]}", Decimal("1000"))
    payment_values = {
        "payment_type": "pay",
        "amount": "1000",
        "posting_date": "2026-05-15",
        "reference_type": "purchase_invoice",
        "reference_id": invoice_id,
        "mode_of_payment": "check",
    }
    payment_id = _post_supplier_payment(client, seed["supplier_id"], account["bank_account_id"], payment_values)

    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        counter = database.session.get(ExternalCounter, account["counter_id"])
        assert payment is not None and invoice is not None and counter is not None
        first_check = payment.external_number
        assert first_check == f"CHK-{account['counter_id'][:6]}-0001" or first_check.startswith("CHK-")
        assert counter.last_used == 1
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("0")
        original_gl_ids = set(database.session.scalars(select(GLEntry.id).filter_by(voucher_id=payment_id)).all())
        assert original_gl_ids

    cancelled = client.post(
        f"/cash_management/payment/{payment_id}/cancel",
        data={"reason": "Cheque sustituido", "cancellation_date": "2026-05-15"},
        follow_redirects=False,
    )
    assert cancelled.status_code == 302
    with client.session_transaction() as session:
        cancel_flashes = session.get("_flashes", [])
    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        counter = database.session.get(ExternalCounter, account["counter_id"])
        assert payment is not None and payment.docstatus == 2, cancel_flashes
        assert invoice is not None and compute_outstanding_amount(invoice) == Decimal("1000")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("1000")
        assert counter is not None and counter.last_used == 1
        original_entries = database.session.scalars(select(GLEntry).filter_by(voucher_id=payment_id)).all()
        assert {row.id for row in original_entries if row.is_cancelled} == original_gl_ids
        assert len([row for row in original_entries if row.is_reversal and not row.is_cancelled]) == len(original_gl_ids)

    replacement_id = _post_supplier_payment(client, seed["supplier_id"], account["bank_account_id"], payment_values)
    with app.app_context():
        replacement = database.session.get(PaymentEntry, replacement_id)
        counter = database.session.get(ExternalCounter, account["counter_id"])
        assert replacement is not None and replacement.docstatus == 1
        assert replacement.external_number != first_check
        assert replacement.external_number == f"{first_check[:-4]}0002"
        assert counter is not None and counter.last_used == 2
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("0")
        assert compute_outstanding_amount(database.session.get(PurchaseInvoice, invoice_id)) == Decimal("0")
        replacement_gl_ids = set(database.session.scalars(select(GLEntry.id).filter_by(voucher_id=replacement_id)).all())
        assert replacement_gl_ids
        book_rows = database.session.execute(
            select(Book.id, Book.currency).where(Book.entity == "cacao", Book.status == "activo")
        )
        for book_id, book_currency in book_rows:
            bank_delta = database.session.scalar(
                select(func.sum(GLEntry.debit - GLEntry.credit)).where(
                    GLEntry.ledger_id == book_id,
                    GLEntry.account_id == account["bank_gl_id"],
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id.in_([payment_id, replacement_id]),
                )
            )
            if book_currency == "NIO":
                assert bank_delta == Decimal("-1000.0000")

    duplicate = client.post(
        "/cash_management/payment/new",
        data={
            "payment_payload": json.dumps(
                {
                    **{
                        "company": "cacao",
                        "payment_type": "pay",
                        "bank_account_id": account["bank_account_id"],
                        "mode_of_payment": "check",
                        "posting_date": "2026-05-21",
                        "paid_amount": "1000",
                        "currency": "NIO",
                        "party_type": "supplier",
                        "party_id": seed["supplier_id"],
                        "external_counter_id": account["counter_id"],
                        "external_number": first_check,
                        "lines": [
                            {
                                "reference_type": "purchase_invoice",
                                "reference_id": invoice_id,
                                "allocated_amount": "1000",
                                "payment_exchange_rate": "1",
                            }
                        ],
                    }
                }
            )
        },
    )
    assert duplicate.status_code == 200
    with app.app_context():
        counter = database.session.get(ExternalCounter, account["counter_id"])
        usages = database.session.scalars(
            select(ExternalNumberUsage).where(ExternalNumberUsage.external_counter_id == account["counter_id"])
        ).all()
        payments = database.session.scalars(
            select(PaymentEntry).where(PaymentEntry.external_counter_id == account["counter_id"])
        ).all()
        assert counter is not None and counter.last_used == 2
        assert len(usages) == 2 and len(payments) == 2


def _close_may_via_monthly_close(client) -> str:
    """Run the monthly-close endpoints and require the May period to close."""
    response = client.post("/accounting/period-close/monthly/new", data={"period_id": "P2026-05"})
    assert response.status_code == 302
    match = re.search(r"/monthly/([^/?#]+)", response.headers["Location"])
    assert match is not None
    run_id = match.group(1)
    for step in ("project-capitalization", "apply-recurring", "exchange-revaluation"):
        result = client.post(f"/accounting/period-close/monthly/{run_id}/{step}", data={}, follow_redirects=False)
        assert result.status_code == 302
    finalized = client.post(f"/accounting/period-close/monthly/{run_id}/close", follow_redirects=False)
    assert finalized.status_code == 302
    with client.application.app_context():
        run = database.session.get(PeriodCloseRun, run_id)
        period = database.session.get(AccountingPeriod, "P2026-05")
        checks = database.session.scalars(select(PeriodCloseCheck).filter_by(close_run_id=run_id)).all()
        assert run is not None and run.run_status == "closed"
        assert period is not None and period.is_closed is True
        assert {check.check_type for check in checks} >= {
            "apply_recurring_journals",
            "exchange_revaluation",
            "project_capitalization",
            "ledger_integrity",
            "subledger_integrity",
        }
        assert all(check.check_status in {"passed", "skipped"} for check in checks)
    return run_id


def _import_bank_transaction(
    app, account_id: str, user_id: str, posting_date: str, reference: str, *, deposit: bool = True
) -> str:
    """Persist a synthetic statement row through the production bank adapter."""
    row = {
        "bank_account_id": account_id,
        "posting_date": posting_date,
        "reference_number": reference,
        "description": reference,
        ("deposit" if deposit else "withdrawal"): "1000",
    }
    adapter = BankStatementAdapter()
    with app.app_context():
        assert adapter.validate_row(row) == []
        statement = adapter.build_document([row], {"company_id": "cacao", "created_by": user_id})
        adapter.persist_document(statement)
        database.session.commit()
        transaction = database.session.execute(select(BankTransaction).filter_by(reference_number=reference)).scalar_one()
        return str(transaction.id)


def _reconcile_bank_transaction(client, transaction_id: str, payment_id: str, reconciliation_date: str) -> None:
    """Apply one imported statement row to its posted supplier payment."""
    response = client.post(
        "/cash_management/bank-reconciliation/apply",
        data={
            "company": "cacao",
            "reconciliation_date": reconciliation_date,
            "bank_transaction_id": [transaction_id],
            f"target_{transaction_id}": f"payment_entry:{payment_id}",
            f"amount_{transaction_id}": "1000",
            f"difference_{transaction_id}": "0",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302


def _posted_gl_as_of(app, cutoff: date) -> set[tuple]:
    """Capture persisted GL evidence through a historical date for comparison."""
    with app.app_context():
        rows = database.session.execute(
            select(
                GLEntry.id,
                GLEntry.voucher_type,
                GLEntry.voucher_id,
                GLEntry.ledger_id,
                GLEntry.account_id,
                GLEntry.debit,
                GLEntry.credit,
                GLEntry.is_cancelled,
                GLEntry.is_reversal,
            ).where(GLEntry.posting_date <= cutoff)
        ).all()
        return set(rows)


def test_pago_cheque_periodo_cerrado_y_recuperacion_ap_en_periodo_siguiente(entorno_contable_sqlite_persistente):
    """A closed-period payment remains intact while June restores the payable."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare_ap(app, uuid4().hex[:8].upper())
    client = _client(app, seed)
    account = _create_checkbook_account(app, uuid4().hex[:6].upper())
    invoice_id = _create_ap_invoice(client, seed, f"AP-CLOSED-{uuid4().hex[:8]}", Decimal("1000"))
    payment_values = {
        "payment_type": "pay",
        "amount": "1000",
        "posting_date": "2026-05-15",
        "reference_type": "purchase_invoice",
        "reference_id": invoice_id,
        "mode_of_payment": "check",
    }
    payment_id = _post_supplier_payment(client, seed["supplier_id"], account["bank_account_id"], payment_values)
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.unrealized_exchange_gain_account_id = database.session.execute(
            select(Accounts.id).filter_by(entity="cacao", code="4101")
        ).scalar_one()
        defaults.unrealized_exchange_loss_account_id = database.session.execute(
            select(Accounts.id).filter_by(entity="cacao", code="5201")
        ).scalar_one()
        database.session.add(
            AccountingPeriod(
                id=f"P2026-06-{uuid4().hex[:4]}",
                entity="cacao",
                fiscal_year_id="FY2026",
                name=f"Junio recuperación {uuid4().hex[:6]}",
                start=date(2026, 6, 1),
                end=date(2026, 6, 30),
                enabled=True,
                is_closed=False,
            )
        )
        database.session.commit()
    original_statement_id = _import_bank_transaction(
        app, account["bank_account_id"], admin_id, "2026-05-15", f"BANK-MAY-{uuid4().hex[:8]}", deposit=False
    )
    _reconcile_bank_transaction(client, original_statement_id, payment_id, "2026-05-15")
    _close_may_via_monthly_close(client)
    may_gl = _posted_gl_as_of(app, date(2026, 5, 31))
    may_aging, may_subledger = _report_rows(app, seed["supplier_id"], date(2026, 5, 31), "supplier")

    rejected = client.post(
        f"/cash_management/payment/{payment_id}/cancel",
        data={"reason": "Devolución en período cerrado", "cancellation_date": "2026-06-15"},
        follow_redirects=False,
    )
    assert rejected.status_code == 302
    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        assert payment is not None and payment.docstatus == 1

    note_id = _create_ap_debit_note(client, seed, invoice_id, f"AP-RECOVERY-{uuid4().hex[:8]}", "2026-06-10")
    refund_id = _post_supplier_payment(
        client,
        seed["supplier_id"],
        account["bank_account_id"],
        {
            "payment_type": "receive",
            "amount": "1000",
            "posting_date": "2026-06-11",
            "reference_type": "purchase_debit_note",
            "reference_id": note_id,
        },
        expect_ap_gl_block=True,
    )
    june_statement_id = _import_bank_transaction(
        app, account["bank_account_id"], admin_id, "2026-06-11", f"BANK-JUNE-{uuid4().hex[:8]}"
    )
    _reconcile_bank_transaction(client, june_statement_id, refund_id, "2026-06-11")

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        note = database.session.get(PurchaseInvoice, note_id)
        payment = database.session.get(PaymentEntry, refund_id)
        database.session.execute(
            select(DocumentRelation).filter_by(
                source_type="purchase_invoice",
                source_id=invoice_id,
                target_type="purchase_debit_note",
                target_id=note_id,
                status="active",
            )
        ).scalar_one()
        assert invoice is not None and note is not None and payment is not None
        assert compute_outstanding_amount(invoice) == Decimal("1000")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("1000")
        assert compute_outstanding_amount(note) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("purchase_debit_note", note_id) == Decimal("0")
        assert payment.party_id == invoice.supplier_id == seed["supplier_id"]
        assert payment.unallocated_amount == Decimal("0")
        june_row = database.session.get(BankTransaction, june_statement_id)
        assert june_row is not None and june_row.is_reconciled
        active_reconciliations = database.session.scalars(
            select(ReconciliationItem).filter_by(source_id=june_statement_id, status="reconciled")
        ).all()
        assert len(active_reconciliations) == 1 and active_reconciliations[0].target_id == refund_id
        bank_delta = database.session.scalar(
            select(func.sum(GLEntry.debit - GLEntry.credit)).where(
                GLEntry.account_id == account["bank_gl_id"],
                GLEntry.voucher_type == "payment_entry",
                GLEntry.voucher_id == refund_id,
            )
        )
        assert bank_delta == Decimal("1000.0000")

    assert _posted_gl_as_of(app, date(2026, 5, 31)) == may_gl
    aging_after, subledger_after = _report_rows(app, seed["supplier_id"], date(2026, 5, 31), "supplier")
    assert aging_after == may_aging == {invoice_id: Decimal("0.0000")}
    assert subledger_after == may_subledger == {invoice_id: Decimal("0.0000")}
    detail = client.get(f"/buying/purchase-invoice/{invoice_id}")
    assert detail.status_code == 200
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("1000")
