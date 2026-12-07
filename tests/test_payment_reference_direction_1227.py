# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1227: la dirección del pago debe corresponder a la factura referenciada."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.bancos.services import _validate_payment_reference_document
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    DocumentRelation,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    SalesInvoice,
    User,
    database,
)


def _payment(payment_type: str, party_type: str, party_id: str) -> PaymentEntry:
    amount = Decimal("100")
    return PaymentEntry(
        company="cacao",
        posting_date=date(2026, 5, 15),
        docstatus=0,
        payment_type=payment_type,
        party_type=party_type,
        party_id=party_id,
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        received_amount=amount if payment_type == "receive" else Decimal("0"),
        paid_amount=amount if payment_type == "pay" else Decimal("0"),
    )


def _invoice(reference_type: str, party_id: str) -> PurchaseInvoice | SalesInvoice:
    common = {
        "company": "cacao",
        "posting_date": date(2026, 5, 15),
        "docstatus": 1,
        "document_type": reference_type,
        "document_no": f"{reference_type}-1227",
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "exchange_rate": Decimal("1"),
        "grand_total": Decimal("100"),
        "outstanding_amount": Decimal("100"),
    }
    if reference_type == "purchase_invoice":
        return PurchaseInvoice(supplier_id=party_id, supplier_name="Proveedor 1227", **common)
    return SalesInvoice(customer_id=party_id, customer_name="Cliente 1227", **common)


@pytest.mark.parametrize(
    ("party_code", "party_type", "reference_type", "payment_type", "valid"),
    [
        ("CLI001", "customer", "sales_invoice", "receive", True),
        ("CLI001", "customer", "sales_invoice", "pay", False),
        ("PRV001", "supplier", "purchase_invoice", "pay", True),
        ("PRV001", "supplier", "purchase_invoice", "receive", False),
    ],
    ids=["customer-receive-sales", "customer-pay-sales", "supplier-pay-purchase", "supplier-receive-purchase"],
)
def test_tipo_de_pago_corresponde_a_la_direccion_de_factura(
    entorno_contable_aislado, party_code, party_type, reference_type, payment_type, valid
):
    """Solo permite cobrar ventas y pagar compras en referencias bancarias."""
    with entorno_contable_aislado.app.app_context():
        party = database.session.execute(database.select(Party).filter_by(code=party_code)).scalar_one()
        payment = _payment(payment_type, party_type, party.id)
        invoice = _invoice(reference_type, party.id)

        if valid:
            _validate_payment_reference_document(payment=payment, document=invoice, flow_source_type=reference_type)
        else:
            with pytest.raises(ValueError, match="tipo de pago"):
                _validate_payment_reference_document(payment=payment, document=invoice, flow_source_type=reference_type)


def test_ruta_bancaria_rechaza_direccion_invalida_sin_efectos_parciales(entorno_contable_aislado):
    """El rechazo HTTP no persiste pago ni altera el saldo de la factura."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8]
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        bank_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        bank = Bank(name=f"Banco dirección {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name=f"Cuenta dirección {suffix}",
            account_no=f"DIR-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            is_active=True,
        )
        invoice = _invoice("sales_invoice", customer.id)
        database.session.add_all([bank_account, invoice])
        database.session.commit()
        bank_account_id = str(bank_account.id)
        invoice_id = str(invoice.id)
        customer_id = str(customer.id)
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        payment_count = database.session.query(PaymentEntry).count()
        reference_count = database.session.query(PaymentReference).count()
        relation_count = database.session.query(DocumentRelation).filter_by(target_type="payment_entry").count()
        ledger_count = database.session.query(GLEntry).filter_by(voucher_type="payment_entry").count()

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    response = client.post(
        "/cash_management/payment/new",
        data={
            "payment_payload": json.dumps(
                {
                    "payment_type": "pay",
                    "company": "cacao",
                    "bank_account_id": bank_account_id,
                    "posting_date": "2026-05-15",
                    "paid_amount": "25",
                    "currency": "NIO",
                    "party_type": "customer",
                    "party_id": customer_id,
                    "lines": [
                        {
                            "reference_type": "sales_invoice",
                            "flow_source_type": "sales_invoice",
                            "reference_id": invoice_id,
                            "allocated_amount": "25",
                        }
                    ],
                }
            )
        },
    )

    assert response.status_code == 200
    assert "El tipo de pago" in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.query(PaymentEntry).count() == payment_count
        assert database.session.query(PaymentReference).count() == reference_count
        assert database.session.query(DocumentRelation).filter_by(target_type="payment_entry").count() == relation_count
        assert database.session.query(GLEntry).filter_by(voucher_type="payment_entry").count() == ledger_count
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None
        assert invoice.outstanding_amount == Decimal("100")
