# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""High precision early-payment discounts remain intact until settlement."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.accounting_engine.document_builders import _eligible_discount_amount
from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.database import (
    CompanyParty,
    Currency,
    Party,
    PaymentReference,
    PaymentTerms,
    SalesInvoice,
    database,
)


def _assign_payment_terms(customer: Party, *, discount_days: int = 10, discount_percent: str = "2.50") -> None:
    """Attach a fresh discount term to the fixture customer."""
    terms = PaymentTerms(
        name=f"Descuento {uuid4().hex[:8]}",
        discount_days=discount_days,
        discount_percent=Decimal(discount_percent),
    )
    database.session.add(terms)
    database.session.flush()
    company_party = database.session.execute(
        database.select(CompanyParty).filter_by(company="cacao", party_id=customer.id)
    ).scalar_one()
    company_party.payment_terms_id = terms.id


def _sales_invoice(customer: Party, currency: Currency, *, document_no: str, posting_date: date, total: str) -> SalesInvoice:
    """Insert a posted sales invoice usable as a payment reference target."""
    invoice = SalesInvoice(
        company="cacao",
        customer_id=customer.id,
        document_type="sales_invoice",
        document_no=document_no,
        posting_date=posting_date,
        docstatus=1,
        total=Decimal(total),
        grand_total=Decimal(total),
        base_total=Decimal(total),
        base_grand_total=Decimal(total),
        transaction_currency=currency.code,
        base_currency=currency.code,
        exchange_rate=Decimal("1"),
    )
    database.session.add(invoice)
    database.session.flush()
    return invoice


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


def test_discount_window_is_inclusive_and_expires_after_terms(entorno_contable_aislado):
    """The discount is available through the last eligible day and gone afterwards."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        currency = Currency(code="DP8", name="Moneda de descuentos", decimals=8, active=True)
        database.session.add(currency)
        database.session.flush()
        _assign_payment_terms(customer)
        invoice = _sales_invoice(
            customer, currency, document_no="DISCOUNT-WINDOW-2534", posting_date=date(2026, 5, 15), total="100"
        )
        reference = PaymentReference(
            reference_type="sales_invoice",
            reference_id=str(invoice.id),
            allocated_amount=Decimal("100"),
        )

        assert _eligible_discount_amount(
            company="cacao", party_id=str(customer.id), payment_date=date(2026, 5, 25), references=[reference]
        ) == Decimal("2.50")
        assert _eligible_discount_amount(
            company="cacao", party_id=str(customer.id), payment_date=date(2026, 5, 26), references=[reference]
        ) == Decimal("0")


def test_discount_sums_partial_references_without_currency_quantization(entorno_contable_aislado):
    """Partial allocations add their exact discounts and only quantize at posting."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        currency = Currency(code="DP8", name="Moneda de descuentos", decimals=8, active=True)
        database.session.add(currency)
        database.session.flush()
        _assign_payment_terms(customer)
        invoice = _sales_invoice(
            customer, currency, document_no="DISCOUNT-PARTIAL-2534", posting_date=date(2026, 5, 15), total="1.00000073"
        )
        references = [
            PaymentReference(reference_type="sales_invoice", reference_id=str(invoice.id), allocated_amount=Decimal("1")),
            PaymentReference(
                reference_type="sales_invoice", reference_id=str(invoice.id), allocated_amount=Decimal("0.00000073")
            ),
        ]

        discount = _eligible_discount_amount(
            company="cacao", party_id=str(customer.id), payment_date=date(2026, 5, 20), references=references
        )

        assert discount == Decimal("0.02500001825")
        assert discount.as_tuple().exponent == -11
        assert quantize_currency_amount(discount, currency.code) == Decimal("0.02500002")


def test_discount_requires_active_payment_terms(entorno_contable_aislado):
    """A customer without configured terms gets no discount even inside the window."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        currency = Currency(code="DP8", name="Moneda de descuentos", decimals=8, active=True)
        database.session.add(currency)
        database.session.flush()
        company_party = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=customer.id)
        ).scalar_one()
        company_party.payment_terms_id = None
        invoice = _sales_invoice(
            customer, currency, document_no="DISCOUNT-NO-TERMS-2534", posting_date=date(2026, 5, 15), total="100"
        )
        reference = PaymentReference(
            reference_type="sales_invoice",
            reference_id=str(invoice.id),
            allocated_amount=Decimal("100"),
        )

        assert _eligible_discount_amount(
            company="cacao", party_id=str(customer.id), payment_date=date(2026, 5, 20), references=[reference]
        ) == Decimal("0")
