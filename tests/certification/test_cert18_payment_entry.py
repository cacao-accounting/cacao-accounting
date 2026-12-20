# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""CERT-18: recorridos end-to-end de Payment Entry sobre SQLite."""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    Accounts,
    ARAPLedgerEntry,
    Bank,
    BankAccount,
    BankAccountNumberingConfig,
    BankTransaction,
    CompanyParty,
    CompanyDefaultAccount,
    ExternalCounter,
    ExternalNumberUsage,
    GLEntry,
    Item,
    NamingSeries,
    Party,
    PaymentEntry,
    PaymentReference,
    PaymentTerms,
    PurchaseInvoice,
    PurchaseMatchingConfig,
    SalesInvoice,
    Sequence,
    SeriesSequenceMap,
    TaxRule,
    User,
    WithholdingCertificate,
    database,
)
from cacao_accounting.document_identifiers import (
    ExternalNumberDuplicateError,
    assign_document_identifier,
    ensure_default_naming_series_for_company,
)
from cacao_accounting.fiscal_persistence_service import load_document_fiscal_lines
from cacao_accounting.bancos.reconciliation_service import (
    BankReconciliationError,
    BankReconciliationMatch,
    BankReconciliationRequest,
    reconcile_bank_items,
)
from cacao_accounting.bancos.services import _post_bank_difference_adjustment


def _client(app) -> object:
    """Create an authenticated real HTTP client."""
    client = app.test_client()
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        auth_version = actor.auth_version
        actor_id = actor.id
    with client.session_transaction() as session:
        session["_user_id"] = actor_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


def _seed_ap(app, suffix: str) -> dict[str, str]:
    """Configure direct service purchasing and return party/item IDs."""
    with app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        company_party = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)
        ).scalar_one()
        company_party.allow_purchase_invoice_without_order = True
        company_party.allow_purchase_invoice_without_receipt = True

        matching = database.session.execute(
            database.select(PurchaseMatchingConfig).filter_by(company="cacao")
        ).scalar_one_or_none()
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
            code=f"CERT18-AP-{suffix}",
            name="Servicio CERT-18",
            item_type="service",
            is_stock_item=False,
            is_purchase_item=True,
            is_sale_item=False,
            default_uom="UND",
        )
        database.session.add(item)
        ensure_default_naming_series_for_company("cacao", ["purchase_invoice", "payment_entry"])
        database.session.commit()
        return {"supplier_id": supplier.id, "item_code": item.code, "item_name": item.name}


def _seed_ar(app, suffix: str) -> dict[str, str]:
    """Configure a direct service sales item and return party/item IDs."""
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        item = Item(
            code=f"CERT18-AR-{suffix}",
            name="Servicio venta CERT-18",
            item_type="service",
            is_stock_item=False,
            is_purchase_item=False,
            is_sale_item=True,
            default_uom="UND",
        )
        database.session.add(item)
        ensure_default_naming_series_for_company("cacao", ["sales_invoice", "payment_entry"])
        database.session.commit()
        return {"customer_id": customer.id, "item_code": item.code, "item_name": item.name}


def _seed_treasury(app, suffix: str) -> dict[str, str]:
    """Create real bank and cash accounts with sequences."""
    with app.app_context():
        bank_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        cash_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
        bank = Bank(name=f"Banco CERT-18 {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()

        bank_series = NamingSeries(
            name=f"Pago banco CERT-18 {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"CERTB-{suffix}-",
            is_active=True,
        )
        cash_series = NamingSeries(
            name=f"Pago caja CERT-18 {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"CERTC-{suffix}-",
            is_active=True,
        )
        database.session.add_all([bank_series, cash_series])
        database.session.flush()
        bank_sequence = Sequence(name=f"Secuencia banco CERT-18 {suffix}")
        cash_sequence = Sequence(name=f"Secuencia caja CERT-18 {suffix}")
        database.session.add_all([bank_sequence, cash_sequence])
        database.session.flush()
        database.session.add_all(
            [
                SeriesSequenceMap(naming_series_id=bank_series.id, sequence_id=bank_sequence.id, priority=0),
                SeriesSequenceMap(naming_series_id=cash_series.id, sequence_id=cash_sequence.id, priority=0),
            ]
        )

        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_kind="bank",
            account_name=f"Cuenta CERT-18 {suffix}",
            account_no=f"CERT-B-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            default_naming_series_id=bank_series.id,
            is_active=True,
        )
        cash_account = BankAccount(
            bank_id=None,
            company="cacao",
            account_kind="cash",
            account_name=f"Caja CERT-18 {suffix}",
            account_no=f"CERT-C-{suffix}",
            currency="NIO",
            gl_account_id=cash_gl.id,
            default_naming_series_id=cash_series.id,
            is_active=True,
        )
        database.session.add_all([bank_account, cash_account])
        database.session.commit()
        return {"bank_account_id": bank_account.id, "cash_account_id": cash_account.id}


def _create_ap_invoice(client, seed: dict[str, str], suffix: str, amount: str) -> str:
    """Create and submit a purchase invoice through the real HTTP route."""
    supplier_invoice_no = f"CERT18-PI-{suffix}"
    response = client.post(
        "/buying/purchase-invoice/new",
        data={
            "company": "cacao",
            "transaction_currency": "NIO",
            "posting_date": "2026-05-15",
            "supplier_id": seed["supplier_id"],
            "supplier_invoice_no": supplier_invoice_no,
            "document_type": "purchase_invoice",
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "1",
            "uom_0": "UND",
            "rate_0": amount,
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.execute(
            database.select(PurchaseInvoice).filter_by(supplier_invoice_no=supplier_invoice_no)
        ).scalar_one()
        invoice_id = invoice.id
    response = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        assert invoice.grand_total == Decimal(amount)
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal(amount)
    return invoice_id


def _create_sales_invoice(client, seed: dict[str, str], suffix: str, amount: str) -> str:
    """Create and submit a sales invoice through the real HTTP route."""
    marker = f"CERT18-SI-{suffix}"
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
            "qty_0": "1",
            "rate_0": amount,
            "uom_0": "UND",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.execute(database.select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        invoice_id = invoice.id
    response = client.post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        assert invoice.grand_total == Decimal(amount)
        assert ARAPLedgerEntry.document_balance("sales_invoice", invoice_id) == Decimal(amount)
    return invoice_id


def _create_sales_credit_note(
    client,
    seed: dict[str, str],
    invoice_id: str,
    suffix: str,
    amount: str,
) -> str:
    """Create and submit a standalone approved AR credit for an available return."""
    del invoice_id
    quantity = str(Decimal(amount) / Decimal("100"))
    marker = f"CERT18-SCN-{suffix}"
    response = client.post(
        "/sales/sales-invoice/new?document_type=sales_credit_note",
        data={
            "company": "cacao",
            "currency": "NIO",
            "posting_date": "2026-05-20",
            "customer_id": seed["customer_id"],
            "remarks": marker,
            "document_type": "sales_credit_note",
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": quantity,
            "rate_0": "100",
            "uom_0": "UND",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with client.application.app_context():
        note = database.session.execute(database.select(SalesInvoice).filter_by(remarks=marker)).scalar_one()
        note_id = note.id
    response = client.post(f"/sales/sales-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        note = database.session.get(SalesInvoice, note_id)
        assert note is not None and note.docstatus == 1
        assert note.document_type == "sales_credit_note"
        assert note.grand_total == Decimal(amount)
    return note_id


def _create_ap_credit_note(
    client,
    seed: dict[str, str],
    invoice_id: str,
    suffix: str,
    amount: str,
) -> str:
    """Create and submit a commercial AP credit note against a real purchase invoice."""
    marker = f"CERT18-PCN-{suffix}"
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
            "qty_0": str(Decimal(amount) / Decimal("100")),
            "rate_0": "100",
            "uom_0": "UND",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with client.application.app_context():
        note = database.session.execute(database.select(PurchaseInvoice).filter_by(supplier_invoice_no=marker)).scalar_one()
        note_id = note.id
    response = client.post(f"/buying/purchase-invoice/{note_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        note = database.session.get(PurchaseInvoice, note_id)
        assert note is not None and note.docstatus == 1
        assert note.document_type == "purchase_credit_note"
        assert note.grand_total == Decimal(amount)
    return note_id


def _create_payment(
    client,
    *,
    payment_type: str,
    party_type: str,
    party_id: str,
    bank_account_id: str,
    amount: str,
    mode_of_payment: str,
    invoice_type: str,
    invoice_id: str,
    allocation: str,
    tax_lines: list[dict[str, object]] | None = None,
    discount_amount: str | None = None,
    external_counter_id: str | None = None,
    external_number: str | None = None,
) -> str:
    """Create and submit a single Payment Entry over a real document reference."""
    payload = {
        "payment_type": payment_type,
        "company": "cacao",
        "bank_account_id": bank_account_id,
        "mode_of_payment": mode_of_payment,
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "paid_amount": amount,
        "party_type": party_type,
        "party_id": party_id,
        "lines": [
            {
                "reference_type": invoice_type,
                "reference_id": invoice_id,
                "allocated_amount": allocation,
            }
        ],
    }
    if tax_lines is not None:
        payload["tax_lines"] = tax_lines
    if discount_amount is not None:
        payload["lines"][0]["discount_amount"] = discount_amount
    if external_counter_id is not None:
        payload["external_counter_id"] = external_counter_id
    if external_number is not None:
        payload["external_number"] = external_number
    response = client.post(
        "/cash_management/payment/new",
        data={"payment_payload": json.dumps(payload)},
    )
    assert response.status_code == 302
    payment_id = response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    response = client.post(f"/cash_management/payment/{payment_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    if "Pago aprobado y contabilizado." not in body:
        alerts = re.findall(r'<div class="alert[^"]*alert-danger[^"]*"[^>]*>(.*?)</div>', body, re.DOTALL)
        detail = re.sub(r"<[^>]+>", " ", alerts[0]).strip() if alerts else "sin mensaje visible"
        raise AssertionError(detail)
    return payment_id


def test_2578_anulacion_aislada_de_pago_parcial(entorno_contable_sqlite_persistente):
    """#2578: cancel only the cash payment and preserve the bank application."""
    app = entorno_contable_sqlite_persistente.app
    suffix = uuid4().hex[:8].upper()
    seed = _seed_ap(app, suffix)
    treasury = _seed_treasury(app, suffix)
    client = _client(app)

    invoice_id = _create_ap_invoice(client, seed, suffix, "1000")
    cash_payment_id = _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["cash_account_id"],
        amount="250",
        mode_of_payment="cash",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="250",
    )
    bank_payment_id = _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="300",
        mode_of_payment="transfer",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="300",
    )

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None
        assert invoice.outstanding_amount == Decimal("450")

    first_cancel = client.post(
        f"/cash_management/payment/{cash_payment_id}/cancel",
        data={"reason": "Certificacion aislada CERT-18"},
        follow_redirects=True,
    )
    assert first_cancel.status_code == 200

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        cash_payment = database.session.get(PaymentEntry, cash_payment_id)
        bank_payment = database.session.get(PaymentEntry, bank_payment_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("700")
        assert cash_payment is not None and cash_payment.docstatus == 2
        assert bank_payment is not None and bank_payment.docstatus == 1

    replacement_id = _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="700",
        mode_of_payment="transfer",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="700",
    )

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        replacement = database.session.get(PaymentEntry, replacement_id)
        assert invoice is not None
        assert invoice.outstanding_amount == Decimal("0")
        assert replacement is not None and replacement.docstatus == 1

    repeated_cancel = client.post(
        f"/cash_management/payment/{cash_payment_id}/cancel",
        data={"reason": "Repeticion certificacion CERT-18"},
        follow_redirects=True,
    )
    assert repeated_cancel.status_code == 400
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")


def test_2579_pago_parcial_efectivo_y_transferencia_sin_retenecion(entorno_contable_sqlite_persistente):
    """#2579: two-payment liquidation with atomic over-allocation rejection."""
    app = entorno_contable_sqlite_persistente.app
    suffix = uuid4().hex[:8].upper()
    seed = _seed_ap(app, suffix)
    treasury = _seed_treasury(app, suffix)
    client = _client(app)
    invoice_id = _create_ap_invoice(client, seed, suffix, "1000")

    _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["cash_account_id"],
        amount="350",
        mode_of_payment="cash",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="350",
    )

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None
        assert invoice.outstanding_amount == Decimal("650")

    over_allocation_payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": treasury["bank_account_id"],
        "mode_of_payment": "transfer",
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "paid_amount": "650.01",
        "party_type": "supplier",
        "party_id": seed["supplier_id"],
        "lines": [
            {
                "reference_type": "purchase_invoice",
                "reference_id": invoice_id,
                "allocated_amount": "650.01",
            }
        ],
    }
    rejected = client.post(
        "/cash_management/payment/new",
        data={"payment_payload": json.dumps(over_allocation_payload)},
    )
    assert rejected.status_code == 200

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None
        assert invoice.outstanding_amount == Decimal("650")

    _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="650",
        mode_of_payment="transfer",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="650",
    )

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None
        assert invoice.outstanding_amount == Decimal("0")


def test_2576_cobro_credito_y_reembolso_por_el_mismo_cliente(
    entorno_contable_sqlite_persistente,
):
    """#2576: receive 900, credit 300, pay/refund 300, and retry safely."""
    app = entorno_contable_sqlite_persistente.app
    suffix = uuid4().hex[:8].upper()
    seed = _seed_ar(app, suffix)
    treasury = _seed_treasury(app, suffix)
    client = _client(app)

    invoice_id = _create_sales_invoice(client, seed, suffix, "900")
    receive_id = _create_payment(
        client,
        payment_type="receive",
        party_type="customer",
        party_id=seed["customer_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="900",
        mode_of_payment="transfer",
        invoice_type="sales_invoice",
        invoice_id=invoice_id,
        allocation="900",
    )

    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        receive = database.session.get(PaymentEntry, receive_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")
        assert receive is not None and receive.docstatus == 1

    credit_id = _create_sales_credit_note(client, seed, invoice_id, suffix, "300")

    with app.app_context():
        credit = database.session.get(SalesInvoice, credit_id)
        assert credit is not None
        assert credit.outstanding_amount == Decimal("300")

    refund_id = _create_payment(
        client,
        payment_type="pay",
        party_type="customer",
        party_id=seed["customer_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="300",
        mode_of_payment="transfer",
        invoice_type="sales_credit_note",
        invoice_id=credit_id,
        allocation="300",
    )

    with app.app_context():
        credit = database.session.get(SalesInvoice, credit_id)
        refund = database.session.get(PaymentEntry, refund_id)
        assert credit is not None and credit.outstanding_amount == Decimal("0")
        assert refund is not None
        assert refund.docstatus == 1
        assert refund.party_type == "customer"
        assert refund.party_name == "Cliente Principal SA"

    repeated_submit = client.post(f"/cash_management/payment/{refund_id}/submit")
    assert repeated_submit.status_code == 400


def test_2585_borrador_obsoleto_despues_de_nota_credito(
    entorno_contable_sqlite_persistente,
):
    """#2585: stale draft is rejected and corrected against effective balances."""
    app = entorno_contable_sqlite_persistente.app
    suffix = uuid4().hex[:8].upper()
    seed = _seed_ap(app, suffix)
    treasury = _seed_treasury(app, suffix)
    client = _client(app)

    invoice_a_id = _create_ap_invoice(client, seed, suffix, "600")
    invoice_b_id = _create_ap_invoice(client, seed, f"{suffix}-B", "400")

    stale_payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": treasury["bank_account_id"],
        "mode_of_payment": "transfer",
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "paid_amount": "800",
        "party_type": "supplier",
        "party_id": seed["supplier_id"],
        "lines": [
            {
                "reference_type": "purchase_invoice",
                "reference_id": invoice_a_id,
                "allocated_amount": "600",
            }
        ],
        "advance_mode": False,
    }
    stale_response = client.post(
        "/cash_management/payment/new",
        data={"payment_payload": json.dumps(stale_payload)},
    )
    assert stale_response.status_code == 302
    stale_payment_id = stale_response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    _create_ap_credit_note(client, seed, invoice_a_id, suffix, "150")

    with app.app_context():
        invoice_a = database.session.get(PurchaseInvoice, invoice_a_id)
        invoice_b = database.session.get(PurchaseInvoice, invoice_b_id)
        stale_payment = database.session.get(PaymentEntry, stale_payment_id)
        assert invoice_a is not None and invoice_a.outstanding_amount == Decimal("450")
        assert invoice_b is not None and invoice_b.outstanding_amount == Decimal("400")
        assert stale_payment is not None and stale_payment.docstatus == 0

    stale_submit = client.post(f"/cash_management/payment/{stale_payment_id}/submit")
    assert stale_submit.status_code == 302

    with app.app_context():
        stale_payment = database.session.get(PaymentEntry, stale_payment_id)
        invoice_a = database.session.get(PurchaseInvoice, invoice_a_id)
        assert stale_payment is not None
        assert stale_payment.docstatus == 0
        assert invoice_a is not None and invoice_a.outstanding_amount == Decimal("450")

    corrected_payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": treasury["bank_account_id"],
        "mode_of_payment": "transfer",
        "currency": "NIO",
        "posting_date": "2026-05-20",
        "paid_amount": "800",
        "party_type": "supplier",
        "party_id": seed["supplier_id"],
        "lines": [
            {
                "reference_type": "purchase_invoice",
                "reference_id": invoice_a_id,
                "allocated_amount": "450",
            },
            {
                "reference_type": "purchase_invoice",
                "reference_id": invoice_b_id,
                "allocated_amount": "350",
            },
        ],
        "advance_mode": False,
    }
    corrected_response = client.post(
        "/cash_management/payment/new",
        data={"payment_payload": json.dumps(corrected_payload)},
    )
    assert corrected_response.status_code == 302
    corrected_payment_id = corrected_response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    approved = client.post(f"/cash_management/payment/{corrected_payment_id}/submit")
    assert approved.status_code == 302

    with app.app_context():
        invoice_a = database.session.get(PurchaseInvoice, invoice_a_id)
        invoice_b = database.session.get(PurchaseInvoice, invoice_b_id)
        assert invoice_a is not None and invoice_a.outstanding_amount == Decimal("0")
        assert invoice_b is not None and invoice_b.outstanding_amount == Decimal("50")


def test_2580_pago_parcial_de_servicio_sin_retencion_ficticia(
    entorno_contable_sqlite_persistente,
):
    """#2580: supported partial payment variant leaves 500 pending and no tax/discount."""
    app = entorno_contable_sqlite_persistente.app
    suffix = uuid4().hex[:8].upper()
    seed = _seed_ap(app, suffix)
    treasury = _seed_treasury(app, suffix)
    client = _client(app)

    invoice_id = _create_ap_invoice(client, seed, suffix, "10000")
    _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="9500",
        mode_of_payment="transfer",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="9500",
    )

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None
        assert invoice.outstanding_amount == Decimal("500")

    _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="500",
        mode_of_payment="transfer",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="500",
    )

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        certificates = (
            database.session.execute(database.select(WithholdingCertificate).filter_by(company="cacao")).scalars().all()
        )
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")
        assert certificates == []


def test_2581_retencion_fiscal_aprobacion_anulacion_y_reemplazo(
    entorno_contable_sqlite_persistente,
):
    """#2581: 100 withholding, 900 bank cash, cancellation and replacement."""
    app = entorno_contable_sqlite_persistente.app
    suffix = uuid4().hex[:8].upper()
    seed = _seed_ap(app, suffix)
    treasury = _seed_treasury(app, suffix)
    client = _client(app)

    invoice_id = _create_ap_invoice(client, seed, suffix, "1000")
    with app.app_context():
        liability = Accounts(
            entity="cacao",
            code=f"WH{suffix[:6]}",
            name="Pasivo fiscal retencion CERT-18",
            classification="liability",
            account_type="liability",
            currency="NIO",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(liability)
        database.session.flush()
        rule = TaxRule(
            company="cacao",
            name=f"Retencion CERT-18 {suffix}",
            concept="withholding",
            applies_to="purchase",
            tax_type="withholding",
            recognition_event="payment_confirmed",
            rate=Decimal("10"),
            account_id=liability.id,
            is_active=True,
        )
        database.session.add(rule)
        company_party = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=seed["supplier_id"])
        ).scalar_one()
        company_party.default_tax_rule_id = rule.id
        database.session.commit()
        rule_id = rule.id

    tax_lines = [
        {
            "source_rule_id": rule_id,
            "manual": False,
            "concept": "withholding",
            "type": "withholding",
            "calculation_method": "percentage",
            "base_amount": "1000",
            "rate": "10",
            "amount": "100",
            "accounting_treatment": "separate_tax_account",
            "affects_document_total": False,
        }
    ]
    payment_id = _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="900",
        mode_of_payment="transfer",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="1000",
        tax_lines=tax_lines,
    )

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        payment = database.session.get(PaymentEntry, payment_id)
        certificate = database.session.execute(
            database.select(WithholdingCertificate).filter_by(payment_id=payment_id)
        ).scalar_one_or_none()
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")
        assert payment is not None and payment.docstatus == 1
        assert certificate is not None
        assert certificate.withheld_amount == Decimal("100")
        assert certificate.cash_amount == Decimal("900")

    cancel = client.post(
        f"/cash_management/payment/{payment_id}/cancel",
        data={"reason": "Certificacion retencion CERT-18"},
        follow_redirects=True,
    )
    assert cancel.status_code == 200

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        certificate = database.session.execute(
            database.select(WithholdingCertificate).filter_by(payment_id=payment_id)
        ).scalar_one_or_none()
        assert invoice is not None and invoice.outstanding_amount == Decimal("1000")
        assert certificate is not None
        assert certificate.status == "cancelled"

    replacement_id = _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="900",
        mode_of_payment="transfer",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="1000",
        tax_lines=tax_lines,
    )
    with app.app_context():
        replacement_certificates = (
            database.session.execute(
                database.select(WithholdingCertificate).where(
                    WithholdingCertificate.payment_id == replacement_id,
                    WithholdingCertificate.status == "issued",
                )
            )
            .scalars()
            .all()
        )
        assert len(replacement_certificates) == 1
        assert replacement_certificates[0].withheld_amount == Decimal("100")


def test_2583_descuento_y_retencion_sin_doble_consumo(
    entorno_contable_sqlite_persistente,
):
    """#2583: 900 cash + 20 discount + 80 withholding liquidates 1000 once."""
    app = entorno_contable_sqlite_persistente.app
    suffix = uuid4().hex[:8].upper()
    seed = _seed_ap(app, suffix)
    treasury = _seed_treasury(app, suffix)
    client = _client(app)

    invoice_id = _create_ap_invoice(client, seed, suffix, "1000")
    with app.app_context():
        terms = PaymentTerms(
            name=f"Descuento pronto pago CERT-18 {suffix}",
            due_days=30,
            discount_days=10,
            discount_percent=Decimal("2"),
            is_active=True,
        )
        database.session.add(terms)
        database.session.flush()
        company_party = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=seed["supplier_id"])
        ).scalar_one()
        company_party.payment_terms_id = terms.id

        discount_account = Accounts(
            entity="cacao",
            code=f"DISC{suffix[:6]}",
            name="Descuento de compra CERT-18",
            classification="revenue",
            account_type="income",
            currency="NIO",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(discount_account)
        database.session.flush()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.purchase_discount_account_id = discount_account.id

        liability = Accounts(
            entity="cacao",
            code=f"WHD{suffix[:6]}",
            name="Pasivo retencion descuento CERT-18",
            classification="liability",
            account_type="tax",
            currency="NIO",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(liability)
        database.session.flush()
        rule = TaxRule(
            company="cacao",
            name=f"Retencion descuento CERT-18 {suffix}",
            concept="withholding",
            applies_to="purchase",
            tax_type="withholding",
            recognition_event="payment_confirmed",
            rate=Decimal("8.163265306"),
            account_id=liability.id,
            is_active=True,
        )
        database.session.add(rule)
        company_party = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=seed["supplier_id"])
        ).scalar_one()
        company_party.default_tax_rule_id = rule.id
        database.session.commit()
        discount_account_id = discount_account.id
        liability_account_id = liability.id

    preview = client.post(
        "/api/fiscal/preview",
        json={
            "document_type": "payment_entry",
            "payment_type": "pay",
            "company": "cacao",
            "posting_date": "2026-05-20",
            "currency": "NIO",
            "party_type": "supplier",
            "party_id": seed["supplier_id"],
            "lines": [
                {
                    "uid": "CERT18-REF",
                    "item_code": "PAYMENT",
                    "item_name": "Payment",
                    "qty": "1",
                    "rate": "980",
                    "amount": "980",
                }
            ],
            "tax_lines": [],
        },
    )
    assert preview.status_code == 200, preview.get_data(as_text=True)
    preview_result = preview.get_json()
    assert preview_result is not None and preview_result["errors"] == []
    tax_lines = preview_result["tax_lines"]
    assert len(tax_lines) == 1
    # La retención usa el subtotal de liquidación tras el descuento (980).
    assert Decimal(tax_lines[0]["base_amount"]) == Decimal("980")
    assert Decimal(tax_lines[0]["amount"]) == Decimal("80")
    payment_id = _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="900",
        mode_of_payment="transfer",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="1000",
        tax_lines=tax_lines,
        discount_amount="20",
    )

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        payment = database.session.get(PaymentEntry, payment_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("0")
        assert payment is not None and payment.paid_amount == Decimal("900")
        fiscal_lines = load_document_fiscal_lines("payment_entry", payment_id)
        assert len(fiscal_lines) == 1
        assert fiscal_lines[0].base_amount == Decimal("980")
        assert fiscal_lines[0].amount == Decimal("80")
        references = (
            database.session.execute(database.select(PaymentReference).filter_by(payment_id=payment_id)).scalars().all()
        )
        assert len(references) == 1
        assert references[0].discount_amount == Decimal("20")
        payment_entries = (
            database.session.execute(
                database.select(GLEntry).where(
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == payment_id,
                    GLEntry.is_cancelled.is_(False),
                )
            )
            .scalars()
            .all()
        )
        assert payment_entries
        payable_ids = set(
            database.session.execute(database.select(Accounts.id).filter_by(entity="cacao", account_type="payable")).scalars()
        )
        bank_account = database.session.get(BankAccount, treasury["bank_account_id"])
        assert bank_account is not None and bank_account.gl_account_id
        grouped_entries: dict[str, list[GLEntry]] = {}
        for entry in payment_entries:
            grouped_entries.setdefault(entry.ledger_id, []).append(entry)
        for entries in grouped_entries.values():
            assert sum((entry.debit for entry in entries), Decimal("0")) == Decimal("1000")
            assert sum((entry.credit for entry in entries), Decimal("0")) == Decimal("1000")
            assert sum(
                (entry.credit for entry in entries if entry.account_id == bank_account.gl_account_id), Decimal("0")
            ) == Decimal("900")
            assert sum(
                (entry.credit for entry in entries if entry.account_id == discount_account_id), Decimal("0")
            ) == Decimal("20")
            assert sum(
                (entry.credit for entry in entries if entry.account_id == liability_account_id), Decimal("0")
            ) == Decimal("80")
            assert sum((entry.debit for entry in entries if entry.account_id in payable_ids), Decimal("0")) == Decimal("1000")

    overallocated_invoice_id = _create_ap_invoice(client, seed, f"{suffix}-OVER", "1000")
    with app.app_context():
        payment_count_before = len(database.session.execute(database.select(PaymentEntry.id)).scalars().all())
        gl_count_before = len(database.session.execute(database.select(GLEntry.id)).scalars().all())
        arap_count_before = len(database.session.execute(database.select(ARAPLedgerEntry.id)).scalars().all())

    rejected = client.post(
        "/cash_management/payment/new",
        data={
            "payment_payload": json.dumps(
                {
                    "payment_type": "pay",
                    "company": "cacao",
                    "bank_account_id": treasury["bank_account_id"],
                    "mode_of_payment": "transfer",
                    "currency": "NIO",
                    "posting_date": "2026-05-20",
                    "paid_amount": "900",
                    "party_type": "supplier",
                    "party_id": seed["supplier_id"],
                    "tax_lines": tax_lines,
                    "lines": [
                        {
                            "reference_type": "purchase_invoice",
                            "reference_id": overallocated_invoice_id,
                            "allocated_amount": "1001",
                            "discount_amount": "20",
                        }
                    ],
                }
            )
        },
    )
    assert rejected.status_code == 200

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, overallocated_invoice_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("1000")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", overallocated_invoice_id) == Decimal("1000")
        assert len(database.session.execute(database.select(PaymentEntry.id)).scalars().all()) == payment_count_before
        assert len(database.session.execute(database.select(GLEntry.id)).scalars().all()) == gl_count_before
        assert len(database.session.execute(database.select(ARAPLedgerEntry.id)).scalars().all()) == arap_count_before


def test_2586_cheque_anulacion_reemplazo_y_no_reutilizacion(
    entorno_contable_sqlite_persistente,
):
    """#2586: open-period check cancellation and replacement consume new numbers only."""
    app = entorno_contable_sqlite_persistente.app
    suffix = uuid4().hex[:8].upper()
    seed = _seed_ap(app, suffix)
    treasury = _seed_treasury(app, suffix)
    client = _client(app)

    invoice_id = _create_ap_invoice(client, seed, suffix, "1000")
    with app.app_context():
        bank_account = database.session.get(BankAccount, treasury["bank_account_id"])
        assert bank_account is not None
        counter = ExternalCounter(
            company="cacao",
            name=f"Chequera CERT-18 {suffix}",
            counter_type="checkbook",
            prefix=f"CHQ-{suffix}-",
            last_used=0,
            padding=4,
            is_active=True,
            naming_series_id=bank_account.default_naming_series_id,
        )
        database.session.add(counter)
        database.session.flush()
        bank_account.default_external_counter_id = counter.id
        database.session.add(
            BankAccountNumberingConfig(
                bank_account_id=bank_account.id,
                payment_type="pay",
                naming_series_id=bank_account.default_naming_series_id,
                use_external_counter=True,
                external_counter_id=counter.id,
            )
        )
        database.session.commit()
        counter_id = counter.id

    original_id = _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="1000",
        mode_of_payment="check",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="1000",
        external_counter_id=counter_id,
        external_number=f"CHQ-{suffix}-0001",
    )

    with app.app_context():
        original = database.session.get(PaymentEntry, original_id)
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert original is not None and original.docstatus == 1
        assert original.external_number == f"CHQ-{suffix}-0001"
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")

    cancel = client.post(
        f"/cash_management/payment/{original_id}/cancel",
        data={"reason": "Certificacion cheque CERT-18"},
        follow_redirects=True,
    )
    assert cancel.status_code == 200

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        original = database.session.get(PaymentEntry, original_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("1000")
        assert original is not None and original.docstatus == 2

        payment_count_before = len(database.session.execute(database.select(PaymentEntry.id)).scalars().all())
        gl_count_before = len(database.session.execute(database.select(GLEntry.id)).scalars().all())
        arap_count_before = len(database.session.execute(database.select(ARAPLedgerEntry.id)).scalars().all())
        counter = database.session.get(ExternalCounter, counter_id)
        assert counter is not None and counter.last_used == 1

    repeated_cancel = client.post(
        f"/cash_management/payment/{original_id}/cancel",
        data={"reason": "Reintento de cancelacion CERT-18"},
        follow_redirects=True,
    )
    assert repeated_cancel.status_code == 400

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        original = database.session.get(PaymentEntry, original_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("1000")
        assert original is not None and original.docstatus == 2
        assert len(database.session.execute(database.select(GLEntry.id)).scalars().all()) == gl_count_before
        assert len(database.session.execute(database.select(ARAPLedgerEntry.id)).scalars().all()) == arap_count_before

        bank_account = database.session.get(BankAccount, treasury["bank_account_id"])
        assert bank_account is not None
        forced_reuse = SimpleNamespace(id="forced-reuse", company="cacao", document_no="")
        with pytest.raises(ExternalNumberDuplicateError, match="ya fue utilizado"):
            assign_document_identifier(
                document=forced_reuse,
                entity_type="bank_payment",
                posting_date_raw="2026-05-20",
                naming_series_id=bank_account.default_naming_series_id,
                external_counter_id=counter_id,
                external_number=f"CHQ-{suffix}-0001",
            )

        counter = database.session.get(ExternalCounter, counter_id)
        assert counter is not None and counter.last_used == 1
        assert len(database.session.execute(database.select(PaymentEntry.id)).scalars().all()) == payment_count_before
        assert len(database.session.execute(database.select(GLEntry.id)).scalars().all()) == gl_count_before
        assert len(database.session.execute(database.select(ARAPLedgerEntry.id)).scalars().all()) == arap_count_before
        assert (
            len(
                database.session.execute(
                    database.select(ExternalNumberUsage.id).filter_by(
                        external_counter_id=counter_id,
                        external_number=f"CHQ-{suffix}-0001",
                    )
                )
                .scalars()
                .all()
            )
            == 1
        )

    replacement_id = _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="1000",
        mode_of_payment="check",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="1000",
        external_counter_id=counter_id,
        external_number=f"CHQ-{suffix}-0002",
    )

    with app.app_context():
        replacement = database.session.get(PaymentEntry, replacement_id)
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert replacement is not None
        assert replacement.external_number == f"CHQ-{suffix}-0002"
        assert replacement.external_number != f"CHQ-{suffix}-0001"
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")


def test_2582_rechaza_comision_en_debito_bancario_combinado(
    entorno_contable_sqlite_persistente,
):
    """#2582: a combined debit is not reconciled as a 1000 payment plus 15 fee."""
    app = entorno_contable_sqlite_persistente.app
    suffix = uuid4().hex[:8].upper()
    seed = _seed_ap(app, suffix)
    treasury = _seed_treasury(app, suffix)
    client = _client(app)

    invoice_id = _create_ap_invoice(client, seed, suffix, "1000")
    payment_id = _create_payment(
        client,
        payment_type="pay",
        party_type="supplier",
        party_id=seed["supplier_id"],
        bank_account_id=treasury["bank_account_id"],
        amount="1000",
        mode_of_payment="transfer",
        invoice_type="purchase_invoice",
        invoice_id=invoice_id,
        allocation="1000",
    )

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        payment = database.session.get(PaymentEntry, payment_id)
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")
        assert payment is not None

        fee_account = Accounts(
            entity="cacao",
            code=f"FEECERT{suffix[:6]}",
            name="Comision bancaria CERT-18",
            classification="expense",
            account_type="expense",
            currency="NIO",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(fee_account)
        database.session.flush()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.bank_difference_account_id = fee_account.id

        combined = BankTransaction(
            identity_key=f"CERT18-FEE-{suffix}",
            bank_account_id=treasury["bank_account_id"],
            posting_date=date(2026, 5, 20),
            withdrawal=Decimal("1015"),
            deposit=Decimal("0"),
            reference_number=f"COMBINED-{suffix}",
            description="Pago proveedor mas comision bancaria",
            is_reconciled=False,
        )
        database.session.add(combined)
        database.session.commit()

        reconciliation = reconcile_bank_items(
            BankReconciliationRequest(
                company="cacao",
                reconciliation_date=date(2026, 5, 20),
                matches=[
                    BankReconciliationMatch(
                        bank_transaction_id=combined.id,
                        target_type="payment_entry",
                        target_id=payment_id,
                        allocated_amount=Decimal("1000"),
                    )
                ],
            ),
            actor_id=str(database.session.execute(database.select(User).filter_by(user="admin")).scalar_one().id),
        )
        with pytest.raises(BankReconciliationError):
            _post_bank_difference_adjustment(
                reconciliation.id,
                combined,
                Decimal("15"),
                user_id=str(database.session.execute(database.select(User).filter_by(user="admin")).scalar_one().id),
            )
        database.session.rollback()
        database.session.expire_all()

        combined = database.session.execute(
            database.select(BankTransaction).filter_by(reference_number=f"COMBINED-{suffix}")
        ).scalar_one()
        assert combined.is_reconciled is False

        ap_entries = (
            database.session.execute(
                database.select(GLEntry).where(
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == payment_id,
                    GLEntry.is_reversal.is_(False),
                )
            )
            .scalars()
            .all()
        )
        assert ap_entries
        assert invoice.outstanding_amount == Decimal("0")
