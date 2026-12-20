# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Jos\u00e9 Moreno Reyes

"""Conciliaci\u00f3n de anticipos ya contabilizados en GL (#2681)."""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.database import Accounts, Book, GLEntry, database
from cacao_accounting.document_flow.payment import (
    apply_payment_reconciliation,
    compute_outstanding_amount,
    compute_payment_unallocated_amount,
    payment_reconciliation_candidates,
)
from tests.test_payment_reconciliation_posted_guard_2438 import _posted_payment, _posted_purchase_invoice

FECHA = date(2026, 5, 15)


def test_anticipo_abierto_con_gl_aparece_y_se_aplica_a_factura(entorno_contable_aislado):
    """Un anticipo con GL se lista y aplica sin volver a mover caja ni perder la transacci\u00f3n."""
    app = entorno_contable_aislado.app
    with app.app_context():
        payment = _posted_payment(Decimal("100"))
        payment.is_advance = True
        invoice = _posted_purchase_invoice(payment, "PI-2681-POSTED-GL")
        database.session.commit()

        payable = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "2101")
        ).scalar_one()
        bank = (
            database.session.execute(
                select(Accounts).where(Accounts.entity == "cacao", Accounts.account_type == "bank").order_by(Accounts.code)
            )
            .scalars()
            .first()
        )
        book = database.session.execute(select(Book).where(Book.entity == "cacao", Book.is_primary.is_(True))).scalar_one()
        assert bank is not None

        database.session.add_all(
            [
                GLEntry(
                    company="cacao",
                    ledger_id=book.id,
                    account_id=payable.id,
                    posting_date=FECHA,
                    debit=Decimal("100"),
                    credit=Decimal("0"),
                    voucher_type="payment_entry",
                    voucher_id=payment.id,
                    party_type="supplier",
                    party_id=payment.party_id,
                    company_currency="NIO",
                ),
                GLEntry(
                    company="cacao",
                    ledger_id=book.id,
                    account_id=bank.id,
                    posting_date=FECHA,
                    debit=Decimal("0"),
                    credit=Decimal("100"),
                    voucher_type="payment_entry",
                    voucher_id=payment.id,
                    party_type="supplier",
                    party_id=payment.party_id,
                    company_currency="NIO",
                ),
                GLEntry(
                    company="cacao",
                    ledger_id=book.id,
                    account_id=payable.id,
                    posting_date=FECHA,
                    debit=Decimal("0"),
                    credit=Decimal("100"),
                    voucher_type="purchase_invoice",
                    voucher_id=invoice.id,
                    party_type="supplier",
                    party_id=payment.party_id,
                    company_currency="NIO",
                ),
            ]
        )
        database.session.commit()

        candidates = payment_reconciliation_candidates(
            company="cacao",
            party_type="supplier",
            party_id=payment.party_id,
            currency="NIO",
        )
        assert any(row["payment_id"] == payment.id for row in candidates["payments"])
        assert any(row["document_id"] == invoice.id for row in candidates["documents"])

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

        database.session.refresh(payment)
        database.session.refresh(invoice)
        assert compute_payment_unallocated_amount(payment) == Decimal("60")
        assert compute_outstanding_amount(invoice, as_of_date=FECHA) == Decimal("60")
