# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1102: un pago en borrador no reduce el saldo cacheado de la factura."""

from __future__ import annotations

# pylint: disable=protected-access  # La unidad valida la persistencia de referencias de borrador.

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.bancos import services as payment_services
from cacao_accounting.database import Party, PaymentEntry, PaymentReference, SalesInvoice, database
from cacao_accounting.document_flow.payment import compute_outstanding_amount


def test_pago_borrador_con_referencia_conserva_saldo_canonico(entorno_contable):
    """La referencia se guarda, pero la cache sigue representando el saldo vivo."""
    with entorno_contable.app.app_context():
        customer_id = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one().id
        invoice = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no="SI-1102-DRAFT",
            document_type="sales_invoice",
            customer_id=customer_id,
            customer_name="Cliente Principal SA",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("100"),
            total=Decimal("100"),
            outstanding_amount=Decimal("100"),
            base_outstanding_amount=Decimal("100"),
        )
        payment = PaymentEntry(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            payment_type="receive",
            party_type="customer",
            party_id=customer_id,
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            received_amount=Decimal("40"),
            paid_amount=Decimal("40"),
        )
        database.session.add_all([invoice, payment])
        database.session.flush()

        totals = payment_services._save_payment_references(
            payment,
            lines=[
                {
                    "reference_type": "sales_invoice",
                    "reference_id": invoice.id,
                    "allocated_amount": "40",
                }
            ],
        )

        assert totals["allocated"] == Decimal("40")
        reference = database.session.execute(
            database.select(PaymentReference).filter_by(payment_id=payment.id, reference_id=invoice.id)
        ).scalar_one()
        assert reference.allocated_amount == Decimal("40")
        assert reference.payment_amount == Decimal("40")
        assert reference.outstanding_amount == Decimal("100")
        # El saldo proyectado de la referencia descuenta 40, pero el borrador no publica la aplicación.
        assert reference.outstanding_amount_after == Decimal("60")
        assert invoice.outstanding_amount == Decimal("100")
        assert invoice.base_outstanding_amount == Decimal("100")
        assert compute_outstanding_amount(invoice) == Decimal("100")


def test_tasa_de_referencia_obsoleta_se_rechaza(entorno_contable):
    """El servidor no acepta una tasa positiva que contradice documento y pago."""
    with entorno_contable.app.app_context():
        customer_id = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one().id
        invoice = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no="SI-2409-RATE",
            document_type="sales_invoice",
            customer_id=customer_id,
            customer_name="Cliente Principal SA",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("100"),
            total=Decimal("100"),
            outstanding_amount=Decimal("100"),
            base_outstanding_amount=Decimal("100"),
        )
        payment = PaymentEntry(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            payment_type="receive",
            party_type="customer",
            party_id=customer_id,
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            received_amount=Decimal("40"),
            paid_amount=Decimal("40"),
        )
        database.session.add_all([invoice, payment])
        database.session.flush()

        with pytest.raises(ValueError, match="no corresponde"):
            payment_services._save_payment_references(
                payment,
                lines=[
                    {
                        "reference_type": "sales_invoice",
                        "reference_id": invoice.id,
                        "allocated_amount": "40",
                        "payment_exchange_rate": "2",
                    }
                ],
            )

        references = database.session.scalars(database.select(PaymentReference).filter_by(payment_id=payment.id)).all()
        assert references == []
        assert invoice.outstanding_amount == Decimal("100")
        assert compute_outstanding_amount(invoice) == Decimal("100")
