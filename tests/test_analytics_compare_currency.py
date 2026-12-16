"""Regression coverage for currency provenance in period comparisons."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.database import Entity, SalesInvoice, database
from cacao_accounting.reportes.analytics import compare_periods


def test_compare_sales_periods_includes_company_base_currency(app):
    """Sales period totals carry the company currency alongside their values."""
    with app.app_context():
        company = database.session.execute(select(Entity).where(Entity.code == "cacao")).scalar_one_or_none()
        assert company is not None and company.currency == "NIO"
        database.session.add_all(
            [
                SalesInvoice(
                    company="cacao",
                    document_no="MCP-CURRENCY-CURRENT",
                    posting_date=date(2026, 12, 14),
                    docstatus=1,
                    grand_total=Decimal("125.00"),
                    base_grand_total=Decimal("125.00"),
                    transaction_currency="NIO",
                    base_currency="NIO",
                ),
                SalesInvoice(
                    company="cacao",
                    document_no="MCP-CURRENCY-COMPARISON",
                    posting_date=date(2026, 12, 7),
                    docstatus=1,
                    grand_total=Decimal("100.00"),
                    base_grand_total=Decimal("100.00"),
                    transaction_currency="NIO",
                    base_currency="NIO",
                ),
            ]
        )
        database.session.flush()

        result = compare_periods(
            "cacao",
            "sales",
            date(2026, 12, 14),
            date(2026, 12, 20),
            date(2026, 12, 7),
            date(2026, 12, 13),
        )

    assert result["currency"] == "NIO"
    assert result["base_period"]["value"] == Decimal("125.00")
    assert result["comparison_period"]["value"] == Decimal("100.00")
