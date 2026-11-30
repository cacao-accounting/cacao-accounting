# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1227: la dirección del pago debe corresponder a la factura referenciada."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.bancos.services import _validate_payment_reference_document
from cacao_accounting.database import Party, PaymentEntry, SalesInvoice, database


def _payment(payment_type: str, party_id: str) -> PaymentEntry:
    return PaymentEntry(
        company="cacao",
        posting_date=date(2026, 5, 15),
        docstatus=0,
        payment_type=payment_type,
        party_type="customer",
        party_id=party_id,
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        received_amount=Decimal("100"),
        paid_amount=Decimal("100"),
    )


def _invoice(customer_id: str) -> SalesInvoice:
    return SalesInvoice(
        company="cacao",
        posting_date=date(2026, 5, 15),
        docstatus=1,
        document_type="sales_invoice",
        document_no="SI-1227",
        customer_id=customer_id,
        customer_name="Cliente 1227",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        grand_total=Decimal("100"),
        outstanding_amount=Decimal("100"),
    )


def test_pago_no_puede_aplicarse_a_factura_de_cobro(entorno_contable):
    """pay + sales_invoice es una dirección inválida."""
    with entorno_contable.app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        payment = _payment("pay", customer.id)
        invoice = _invoice(customer.id)

        with pytest.raises(ValueError, match="tipo de pago"):
            _validate_payment_reference_document(payment=payment, document=invoice, flow_source_type="sales_invoice")


def test_cobro_puede_aplicarse_a_factura_de_venta(entorno_contable):
    """receive + sales_invoice conserva la dirección válida."""
    with entorno_contable.app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        payment = _payment("receive", customer.id)
        invoice = _invoice(customer.id)

        _validate_payment_reference_document(payment=payment, document=invoice, flow_source_type="sales_invoice")
