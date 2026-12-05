# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""High precision early-payment discounts remain intact until settlement."""

from datetime import date
from decimal import Decimal

from cacao_accounting.accounting_engine.document_builders import _eligible_discount_amount
from cacao_accounting.database import (
    CompanyParty,
    Currency,
    Party,
    PaymentReference,
    PaymentTerms,
    SalesInvoice,
    database,
)


def test_eligible_discount_preserves_fractional_precision_until_posting(entorno_contable_aislado):
    """Discount calculation retains sub-cent precision for an eight-decimal document currency."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        currency = Currency(code="DP8", name="Moneda de descuentos", decimals=8, active=True)
        terms = PaymentTerms(
            name="Descuento de precisión #2534",
            discount_days=10,
            discount_percent=Decimal("2.50"),
        )
        database.session.add_all([currency, terms])
        database.session.flush()
        company_party = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=customer.id)
        ).scalar_one()
        company_party.payment_terms_id = terms.id
        invoice = SalesInvoice(
            company="cacao",
            customer_id=customer.id,
            document_type="sales_invoice",
            document_no="PRECISION-DISCOUNT-2534",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            total=Decimal("0.00000073"),
            grand_total=Decimal("0.00000073"),
            base_total=Decimal("0.00000073"),
            base_grand_total=Decimal("0.00000073"),
            transaction_currency=currency.code,
            base_currency=currency.code,
            exchange_rate=Decimal("1"),
        )
        database.session.add(invoice)
        database.session.flush()
        reference = PaymentReference(
            reference_type="sales_invoice",
            reference_id=str(invoice.id),
            allocated_amount=Decimal("0.00000073"),
        )

        discount = _eligible_discount_amount(
            company="cacao",
            party_id=str(customer.id),
            payment_date=date(2026, 5, 20),
            references=[reference],
        )

        assert discount == Decimal("0.00000001825")
