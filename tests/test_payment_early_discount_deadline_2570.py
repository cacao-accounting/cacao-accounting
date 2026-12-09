# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresión #2570: descuento de pronto pago vencido en la ruta HTTP de pagos."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import submit_document
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    Bank,
    BankAccount,
    CompanyDefaultAccount,
    CompanyParty,
    GLEntry,
    Item,
    Party,
    PaymentEntry,
    PaymentReference,
    PaymentTerms,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

COMPANY = "cacao"
DATE = date(2026, 5, 10)


def _configure(app) -> None:
    """Prepara descuentos, cuentas puente y facturación sin orden ni recepción."""
    app.config["MODO_ESCRITORIO"] = True
    with app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        link = database.session.execute(select(CompanyParty).filter_by(company=COMPANY, party_id=supplier.id)).scalar_one()
        link.allow_purchase_invoice_without_order = True
        link.allow_purchase_invoice_without_receipt = True
        database.session.commit()


def _setup(app) -> tuple[str, str, str]:
    """Crea condiciones 2/10, ítem de servicio y cuenta bancaria."""
    _configure(app)
    with app.app_context():
        terms = PaymentTerms(
            name=f"2/10 neto 30 {uuid4().hex[:4]}",
            due_days=30,
            discount_days=10,
            discount_percent=Decimal("2"),
            is_active=True,
        )
        database.session.add(terms)
        database.session.flush()
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        link = database.session.execute(select(CompanyParty).filter_by(company=COMPANY, party_id=supplier.id)).scalar_one()
        link.payment_terms_id = terms.id
        item = Item(
            code=f"SVC-2570-{uuid4().hex[:6]}",
            name="Servicio pronto pago",
            item_type="service",
            is_stock_item=False,
            is_purchase_item=True,
            default_uom="UND",
        )
        discount_account = Accounts(
            entity=COMPANY,
            code=f"49{uuid4().hex[:4]}",
            name="Descuento pronto pago",
            classification="revenue",
            account_type="income",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(discount_account)
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company=COMPANY)).scalar_one()
        defaults.purchase_discount_account_id = discount_account.id
        bank = Bank(name=f"Banco 2570 {uuid4().hex[:4]}", is_active=True)
        database.session.add_all([item, bank])
        database.session.flush()
        gl = database.session.execute(select(Accounts).filter_by(entity=COMPANY, code="1102")).scalar_one()
        account = BankAccount(
            company=COMPANY,
            bank_id=bank.id,
            account_name=f"Cuenta 2570 {uuid4().hex[:4]}",
            account_no=f"2570-{uuid4().hex[:8]}",
            currency="NIO",
            gl_account_id=gl.id,
            is_active=True,
        )
        database.session.add(account)
        database.session.commit()
        return str(supplier.id), item.code, str(account.id)


def _invoice(supplier_id: str, item_code: str, posting_date: date) -> str:
    """Registra y publica una factura de compra de 1000 NIO."""
    item = database.session.execute(select(Item).filter_by(code=item_code)).scalar_one()
    invoice = PurchaseInvoice(
        company=COMPANY,
        document_type="purchase_invoice",
        supplier_id=supplier_id,
        supplier_name="Proveedor Principal SA",
        supplier_invoice_no=f"FAC-2570-{uuid4().hex[:6]}",
        posting_date=posting_date,
        docstatus=0,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        total=Decimal("1000"),
        base_total=Decimal("1000"),
        grand_total=Decimal("1000"),
        outstanding_amount=Decimal("1000"),
        base_outstanding_amount=Decimal("1000"),
    )
    database.session.add(invoice)
    database.session.flush()
    database.session.add(
        PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("1000"),
            amount=Decimal("1000"),
            base_amount=Decimal("1000"),
        )
    )
    database.session.commit()
    actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
        submit_document(invoice)
    database.session.commit()
    return str(invoice.id)


def _client(app):
    """Cliente autenticado como administrador."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        uid, ver = str(admin.id), admin.auth_version
    client = app.test_client()
    with client.session_transaction() as session:
        session.update({"_user_id": uid, "_auth_version": ver, "_fresh": True})
    return client


def _http_pay(
    app,
    bank_id: str,
    supplier_id: str,
    invoice_id: str,
    posting_date: date,
    *,
    allocated: str,
    discount: str | None,
):
    """Envía un pago por la ruta HTTP y lo publica si fue aceptado."""
    client = _client(app)
    payload = {
        "payment_type": "pay",
        "company": COMPANY,
        "bank_account_id": bank_id,
        "currency": "NIO",
        "posting_date": posting_date.isoformat(),
        "paid_amount": str(Decimal(allocated) - Decimal(discount or "0")),
        "party_type": "supplier",
        "party_id": supplier_id,
        "lines": [
            {
                "reference_type": "purchase_invoice",
                "flow_source_type": "purchase_invoice",
                "reference_id": invoice_id,
                "allocated_amount": allocated,
                **({"discount_amount": discount} if discount else {}),
            }
        ],
    }
    created = client.post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})
    if created.status_code == 200:
        return None
    assert created.status_code == 302, created.get_data(as_text=True)[-800:]
    payment_id = created.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(payment, actor.id):
            submit_document(payment)
        database.session.commit()
        assert payment.docstatus == 1
    return payment_id


def _bank_by_book() -> dict[str, Decimal]:
    """Total debitado de la cuenta bancaria por libro contable."""
    account = database.session.execute(select(Accounts).filter_by(entity=COMPANY, code="1102")).scalar_one()
    rows = database.session.execute(
        select(GLEntry.ledger_id, GLEntry.credit).where(
            GLEntry.account_id == account.id,
            GLEntry.voucher_type == "payment_entry",
            GLEntry.is_cancelled.is_(False),
        )
    ).all()
    totals: dict[str, Decimal] = {}
    for ledger_id, credit in rows:
        totals[str(ledger_id)] = totals.get(str(ledger_id), Decimal("0")) + Decimal(str(credit))
    return totals


def test_pronto_pago_vencido_excluye_descuento(entorno_contable_aislado):
    """#2570: fuera del plazo el descuento se rechaza; el banco paga 1000."""
    app = entorno_contable_aislado.app
    with app.app_context():
        supplier_id, item_code, bank_id = _setup(app)
        invoice_id = _invoice(supplier_id, item_code, DATE)
        _http_pay(app, bank_id, supplier_id, invoice_id, DATE + timedelta(days=5), allocated="400", discount=None)
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("600.0000")
        rejected = _http_pay(app, bank_id, supplier_id, invoice_id, DATE + timedelta(days=20), allocated="600", discount="12")
        assert rejected is None
        _http_pay(app, bank_id, supplier_id, invoice_id, DATE + timedelta(days=20), allocated="600", discount=None)
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("0.0000")
        assert set(_bank_by_book().values()) == {Decimal("1000.00000000")}


def test_pronto_pago_valido_aplica_descuento(entorno_contable_aislado):
    """#2570: dentro del plazo 588 + 12 liquidan 600; el banco paga 988."""
    app = entorno_contable_aislado.app
    with app.app_context():
        supplier_id, item_code, bank_id = _setup(app)
        invoice_id = _invoice(supplier_id, item_code, DATE)
        _http_pay(app, bank_id, supplier_id, invoice_id, DATE + timedelta(days=5), allocated="400", discount=None)
        payment_id = _http_pay(app, bank_id, supplier_id, invoice_id, DATE + timedelta(days=5), allocated="600", discount="12")
        reference = database.session.execute(
            select(PaymentReference).filter_by(payment_id=payment_id, reference_id=invoice_id)
        ).scalar_one()
        assert reference.discount_amount == Decimal("12")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("0.0000")
        assert set(_bank_by_book().values()) == {Decimal("988.00000000")}
