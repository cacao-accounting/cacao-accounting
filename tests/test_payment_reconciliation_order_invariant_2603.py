# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2603: una orden de compra/venta es anticipo y no liquida facturas o notas.

El mapeo canonico de referencias admite ordenes porque los flujos de anticipo
las referencian. La conciliacion AR/AP, en cambio, solo puede aplicar pagos
contra facturas, notas y devoluciones: una orden no tiene efecto AR/AP ni debe
modificar su saldo pendiente por esta via.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    Book,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    PurchaseOrder,
    Reconciliation,
    ReconciliationItem,
    database,
)
from cacao_accounting.document_flow.payment import apply_payment_reconciliation, compute_outstanding_amount
from cacao_accounting.document_flow.service import DocumentFlowError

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


def _posted_payment(amount: Decimal, document_no: str) -> PaymentEntry:
    """Create a posted supplier payment with its canonical AP opening."""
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
        document_no=document_no,
    )
    database.session.add(payment)
    database.session.flush()
    _seed_opening(
        "cacao", "supplier", payment.party_id, "AP", "payment_entry", str(payment.id), payment.document_no, -amount, "2101"
    )
    return payment


def _posted_invoice(payment: PaymentEntry, document_no: str) -> PurchaseInvoice:
    """Create an open posted purchase invoice for the payment's supplier."""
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


def _posted_order(payment: PaymentEntry, document_no: str) -> PurchaseOrder:
    """Create a posted purchase order that an advance payment may reference."""
    order = PurchaseOrder(
        company="cacao",
        supplier_id=payment.party_id,
        supplier_name="Proveedor Principal SA",
        posting_date=FECHA,
        docstatus=1,
        status="open",
        grand_total=Decimal("100"),
        base_grand_total=Decimal("100"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        document_no=document_no,
    )
    database.session.add(order)
    database.session.flush()
    return order


def _reconcile(payment: PaymentEntry, source_type: str, document_id: str) -> None:
    """Request one payment application against a source document."""
    apply_payment_reconciliation(
        company="cacao",
        party_type="supplier",
        party_id=payment.party_id,
        allocation_date=FECHA,
        lines=[
            {
                "payment_id": payment.id,
                "flow_source_type": source_type,
                "reference_id": document_id,
                "allocated_amount": "40",
                "payment_amount": "40",
            }
        ],
    )


def test_orden_rechazada_no_modifica_saldos_ni_deja_evidencia(entorno_contable_aislado):
    """Una orden se rechaza como documento de conciliacion y no deja efectos."""
    with entorno_contable_aislado.app.app_context():
        payment = _posted_payment(Decimal("100"), "PAY-2603-ORDER")
        invoice = _posted_invoice(payment, "PI-2603-ORDER")
        order = _posted_order(payment, "PO-2603-ORDER")
        database.session.commit()
        _, invoice_id, order_id = payment.id, invoice.id, order.id

        with pytest.raises(DocumentFlowError) as exc:
            _reconcile(payment, "purchase_order", order_id)
        assert exc.value.status_code == 409
        database.session.rollback()

        assert getattr(database.session.get(PurchaseOrder, order_id), "outstanding_amount", None) is None
        assert compute_outstanding_amount(database.session.get(PurchaseInvoice, invoice_id), as_of_date=FECHA) == Decimal(
            "100"
        )
        assert database.session.execute(select(func.count()).select_from(PaymentReference)).scalar_one() == 0
        assert database.session.execute(select(func.count()).select_from(Reconciliation)).scalar_one() == 0
        assert database.session.execute(select(func.count()).select_from(ReconciliationItem)).scalar_one() == 0
        assert (
            database.session.execute(
                select(func.count()).select_from(ARAPLedgerEntry).where(ARAPLedgerEntry.document_type == "purchase_order")
            ).scalar_one()
            == 0
        )


def test_factura_sigue_conciliandose_despues_de_rechazar_una_orden(entorno_contable_aislado):
    """El rechazo de la orden no bloquea la aplicacion legitima contra la factura."""
    with entorno_contable_aislado.app.app_context():
        payment = _posted_payment(Decimal("100"), "PAY-2603-INVOICE")
        invoice = _posted_invoice(payment, "PI-2603-INVOICE")
        order = _posted_order(payment, "PO-2603-INVOICE")
        database.session.commit()
        payment_id, invoice_id, order_id = payment.id, invoice.id, order.id

        with pytest.raises(DocumentFlowError):
            _reconcile(payment, "purchase_order", order_id)
        database.session.rollback()

        _reconcile(payment, "purchase_invoice", invoice_id)
        database.session.commit()

        reference = database.session.execute(
            select(PaymentReference).filter_by(payment_id=payment_id, reference_id=invoice_id)
        ).scalar_one()
        assert reference.allocated_amount == Decimal("40")
        assert getattr(database.session.get(PurchaseOrder, order_id), "outstanding_amount", None) is None
        assert compute_outstanding_amount(database.session.get(PurchaseInvoice, invoice_id), as_of_date=FECHA) == Decimal("60")
