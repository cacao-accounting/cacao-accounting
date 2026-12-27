# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2438: late payment reconciliation against an already posted payment.

The reconciliation service creates an append-only ``PaymentReference`` under a
payment that was posted in an earlier transaction. With internal controls
enforced that insert must be authorized by the audited service scope, while a
direct insert outside that scope stays blocked.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import insert, select

from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    Book,
    GLEntry,
    DocumentRelation,
    Party,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    database,
)
from cacao_accounting.document_flow.payment import (
    apply_payment_reconciliation,
    compute_outstanding_amount,
    compute_payment_unallocated_amount,
)
from cacao_accounting.internal_control_service import payment_reconciliation_transition

FECHA = date(2026, 5, 15)


def _seed_opening(company, party_type, party_id, ledger_type, document_type, document_id, document_no, amount, account_code):
    account_id = str(database.session.execute(select(Accounts.id).filter_by(entity=company, code=account_code)).scalar_one())
    book = database.session.execute(select(Book).filter_by(entity=company, status="activo")).scalars().first()
    ledger = ARAPLedgerEntry(
        company=company,
        ledger_type=ledger_type,
        party_type=party_type,
        party_id=party_id,
        document_type=document_type,
        document_id=document_id,
        document_no=document_no,
        economic_line_id=document_id,
        posting_date=FECHA,
        event_type="opening",
        currency="NIO",
        document_amount=amount,
        voucher_type=document_type,
        voucher_id=document_id,
    )
    database.session.add(ledger)
    database.session.flush()
    accounting_sign = amount if ledger_type == "AR" else -amount
    gl_entry = GLEntry(
        company=company,
        ledger_id=book.id,
        account_id=account_id,
        party_type=party_type,
        party_id=party_id,
        posting_date=FECHA,
        voucher_type=document_type,
        voucher_id=document_id,
        debit=max(accounting_sign, Decimal("0")),
        credit=max(-accounting_sign, Decimal("0")),
    )
    database.session.add(gl_entry)
    database.session.flush()
    _add_book_entry(ledger, book=book, amount=amount, gl_entry=gl_entry)
    database.session.add(
        ARAPOpenItem(
            company=company,
            ledger_type=ledger_type,
            party_type=party_type,
            party_id=party_id,
            account_id=account_id,
            document_type=document_type,
            document_id=document_id,
            economic_line_id=document_id,
            posting_date=FECHA,
            currency="NIO",
            original_amount=abs(amount),
            unallocated_amount=abs(amount),
            direction="debit" if amount > 0 else "credit",
            status="open",
        )
    )
    database.session.flush()


def _supplier_id() -> str:
    """Return the seeded supplier party id."""
    return str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())


def _posted_payment(amount: Decimal) -> PaymentEntry:
    """Create a posted normal (non-advance) supplier payment with canonical opening."""
    payment = PaymentEntry(
        company="cacao",
        payment_type="pay",
        party_type="supplier",
        party_id=_supplier_id(),
        posting_date=FECHA,
        paid_amount=amount,
        received_amount=Decimal("0"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
        is_advance=False,
        document_no="PAY-2438-LATE",
    )
    database.session.add(payment)
    database.session.flush()
    _seed_opening(
        "cacao", "supplier", payment.party_id, "AP", "payment_entry", str(payment.id), payment.document_no, -amount, "2101"
    )
    return payment


def _posted_purchase_invoice(payment: PaymentEntry, document_no: str) -> PurchaseInvoice:
    """Create an open posted purchase invoice for the same supplier."""
    invoice = PurchaseInvoice(
        company="cacao",
        supplier_id=payment.party_id,
        supplier_name="Proveedor Principal SA",
        document_type="purchase_invoice",
        document_no=document_no,
        posting_date=FECHA,
        docstatus=1,
        total=Decimal("100"),
        grand_total=Decimal("100"),
        base_total=Decimal("100"),
        base_grand_total=Decimal("100"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(invoice)
    database.session.flush()
    _seed_opening(
        "cacao", "supplier", payment.party_id, "AP", "purchase_invoice", str(invoice.id), document_no, Decimal("100"), "2101"
    )
    return invoice


def test_late_reconciliation_against_posted_payment_is_allowed_with_controls(entorno_contable_aislado):
    """A late audited reconciliation creates its append-only reference under the posted payment."""
    app = entorno_contable_aislado.app
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    with app.app_context():
        payment = _posted_payment(Decimal("100"))
        invoice = _posted_purchase_invoice(payment, "PI-2438-LATE")
        database.session.commit()

        apply_payment_reconciliation(
            company="cacao",
            party_type="supplier",
            party_id=payment.party_id,
            allocation_date=FECHA,
            lines=[
                {
                    "payment_id": payment.id,
                    "flow_source_type": "purchase_invoice",
                    "reference_id": invoice.id,
                    "allocated_amount": "40",
                    "payment_amount": "40",
                }
            ],
        )
        database.session.commit()

        reference = database.session.execute(
            select(PaymentReference).filter_by(payment_id=payment.id, reference_id=invoice.id)
        ).scalar_one()
        assert reference.allocated_amount == Decimal("40")
        relation = database.session.execute(
            select(DocumentRelation).filter_by(
                source_type="purchase_invoice",
                source_id=str(invoice.id),
                target_type="payment_entry",
                target_id=str(payment.id),
                target_item_id=str(reference.id),
                status="active",
            )
        ).scalar_one()
        assert relation.id
        assert compute_payment_unallocated_amount(payment) == Decimal("60")
        assert compute_outstanding_amount(invoice, as_of_date=FECHA) == Decimal("60")


def test_direct_reference_insert_under_posted_payment_stays_blocked(entorno_contable_aislado):
    """Without the audited reconciliation scope a direct reference insert is rejected."""
    app = entorno_contable_aislado.app
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    with app.app_context():
        payment = _posted_payment(Decimal("100"))
        invoice = _posted_purchase_invoice(payment, "PI-2438-DIRECT")
        database.session.commit()

        database.session.add(
            PaymentReference(
                payment_id=payment.id,
                reference_type="purchase_invoice",
                reference_id=str(invoice.id),
                allocated_amount=Decimal("10"),
                payment_amount=Decimal("10"),
                party_type="supplier",
                party_id=payment.party_id,
                company="cacao",
            )
        )
        with pytest.raises(ValueError, match="inmutables"):
            database.session.flush()
        database.session.rollback()


def test_core_reference_insert_is_guarded_and_audited_scope_is_reachable(entorno_contable_aislado):
    """El camino Core rechaza fuera del scope y acepta el pago exacto autorizado."""
    app = entorno_contable_aislado.app
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    with app.app_context():
        payment = _posted_payment(Decimal("100"))
        invoice = _posted_purchase_invoice(payment, "PI-2438-CORE")
        database.session.commit()
        values = {
            "id": "PR-CORE-2438",
            "payment_id": payment.id,
            "reference_type": "purchase_invoice",
            "reference_id": str(invoice.id),
            "allocated_amount": Decimal("10"),
            "payment_amount": Decimal("10"),
            "party_type": "supplier",
            "party_id": payment.party_id,
            "company": "cacao",
        }

        with pytest.raises(ValueError, match="sensibles"):
            database.session.execute(insert(PaymentReference).values(**values))
        database.session.rollback()

        with payment_reconciliation_transition(payment):
            database.session.execute(insert(PaymentReference).values(**values))
            database.session.flush()
        database.session.commit()

        assert database.session.execute(select(PaymentReference).filter_by(id="PR-CORE-2438")).scalar_one()
