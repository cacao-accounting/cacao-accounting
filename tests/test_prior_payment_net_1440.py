# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1440: el neto de pagos previos no se duplica al prorratear."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from cacao_accounting.accounting_engine.document_builders import _prior_payment_document_net
from cacao_accounting.database import (
    DocumentRelation,
    Party,
    PaymentEntry,
    PaymentReference,
    SalesInvoice,
    database,
)


def test_neto_de_dos_pagos_previos_suma_una_sola_vez(entorno_contable):
    """Dos pagos de 40 y 30 producen 70, no 140."""
    with entorno_contable.app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no="SI-1440",
            document_type="sales_invoice",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
        )
        database.session.add(invoice)
        database.session.flush()
        nets = {}
        payments = []
        for index, amount in ((1, "40"), (2, "30")):
            payment = PaymentEntry(
                company="cacao",
                posting_date=date(2026, 5, 15),
                docstatus=1,
                payment_type="receive",
                party_type="customer",
                party_id=customer.id,
                currency="NIO",
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
                received_amount=Decimal(amount),
                document_no=f"PAY-1440-{index}",
            )
            database.session.add(payment)
            database.session.flush()
            reference = PaymentReference(
                payment_id=payment.id,
                reference_type="sales_invoice",
                reference_id=invoice.id,
                allocated_amount=Decimal(amount),
                payment_amount=Decimal(amount),
                company="cacao",
            )
            database.session.add(reference)
            database.session.flush()
            database.session.add(
                DocumentRelation(
                    company="cacao",
                    source_type="sales_invoice",
                    source_id=invoice.id,
                    target_type="payment_entry",
                    target_id=payment.id,
                    target_item_id=reference.id,
                    qty=Decimal(amount),
                    amount=Decimal(amount),
                    relation_type="payment_allocation",
                    revision=1,
                    status="active",
                )
            )
            nets[payment.id] = Decimal(amount)
            payments.append(payment.id)
        database.session.commit()

        def _voucher_net(document_type, ids):
            assert document_type == "payment_entry"
            return sum((nets[payment_id] for payment_id in ids), Decimal("0"))

        result = _prior_payment_document_net(
            document_type="sales_invoice",
            document_id=invoice.id,
            company="cacao",
            exclude_payment_id="PAY-CURRENT",
            voucher_net=_voucher_net,
        )

    assert result == Decimal("70")
