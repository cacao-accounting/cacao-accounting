# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
# pylint: disable=redefined-outer-name

"""#1007/#1010: los valores fiscales no finitos se rechazan como validación.

Una línea manual o una regla fiscal con `NaN`/`Infinity` no debe propagar
totales no finitos ni lanzar una excepción aritmética sin control.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import cacao_accounting.fiscal_resolution_service as fiscal_resolution_module
from cacao_accounting import create_app
from cacao_accounting.accounting_engine.common.context import (
    CalculationContext,
    ItemContext,
    TaxRuleContext,
)
from cacao_accounting.accounting_engine.fiscal.engine import FiscalEngine
from cacao_accounting.config import configuracion
from cacao_accounting.database import DocumentTaxSummary, TaxRule, database
from cacao_accounting.fiscal_persistence_service import (
    calculate_document_total_with_taxes,
    persist_document_fiscal_snapshot,
)
from cacao_accounting.fiscal_preview_service import fiscal_preview
from cacao_accounting.tax_rule_service import TaxRuleServiceError, create_tax_rule

NON_FINITE = ["NaN", "sNaN", "Infinity", "-Infinity"]


@pytest.fixture
def fiscal_app():
    """Create a minimal app for translated validation messages."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with app.app_context():
        database.create_all()
    yield app
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


@pytest.mark.parametrize("source", ["summary", "server_subtotal"])
@pytest.mark.parametrize("value", NON_FINITE)
def test_snapshot_rechaza_subtotales_no_finitos_sin_persistir(fiscal_app, source, value):
    """Snapshot fiscal rechaza subtotales no finitos sin crear evidencia parcial."""
    with fiscal_app.app_context():
        with pytest.raises(ValueError, match="finitos"):
            document_id = f"invalid-{source}-{value}"
            persist_document_fiscal_snapshot(
                company="alpha",
                document_type="sales_invoice",
                document_id=document_id,
                currency="NIO",
                tax_lines=[],
                tax_summary={"subtotal": value if source == "summary" else "100"},
                server_subtotal=Decimal(value) if source == "server_subtotal" else None,
            )

        summary = database.session.execute(select(DocumentTaxSummary).filter_by(document_id=document_id)).scalar_one_or_none()
        assert summary is None


@pytest.mark.parametrize("field", ["base_amount", "rate", "amount"])
@pytest.mark.parametrize("value", NON_FINITE)
def test_manual_tax_line_rejects_non_finite_values(fiscal_app, field, value):
    """A manual tax payload rejects non-finite values before calculating a total."""
    document = SimpleNamespace(company="alpha", tax_template_id=None, document_type="sales_invoice")
    payload = [
        {
            "manual": True,
            "source_rule_id": "MANUAL-IVA",
            "concept": "iva",
            "type": "tax",
            "base_amount": "100",
            "rate": "10",
            "amount": "10",
            "affects_document_total": True,
        }
    ]
    payload[0][field] = value
    with fiscal_app.app_context():
        with pytest.raises(ValueError, match="finitos"):
            calculate_document_total_with_taxes(document, Decimal("100"), [], tax_lines_payload=payload)


@pytest.mark.parametrize("field", ["base_amount", "rate", "amount"])
def test_preview_and_persistence_reject_negative_manual_tax_values(fiscal_app, field):
    """Preview and persistence reject negative manual tax values with one validation rule."""
    document = SimpleNamespace(company="alpha", tax_template_id=None, document_type="sales_invoice")
    line = {
        "manual": True,
        "source_rule_id": "MANUAL-IVA",
        "concept": "iva",
        "type": "tax",
        "calculation_method": "fixed",
        "base_amount": "0",
        "rate": "0",
        "amount": "0",
        "affects_document_total": True,
    }
    line[field] = "-5"
    preview_payload = {
        "document_type": "sales_invoice",
        "company": "alpha",
        "posting_date": "2026-05-10",
        "currency": "NIO",
        "lines": [{"qty": 1, "rate": 100}],
        "tax_lines": [line],
    }

    with fiscal_app.app_context():
        preview_result = fiscal_preview(preview_payload)
        assert len(preview_result["errors"]) == 1
        assert "fiscales manuales no pueden contener importes negativos" in preview_result["errors"][0]
        assert preview_result["summary"]["grand_total"] == "100"
        with pytest.raises(ValueError, match="fiscales manuales no pueden contener importes negativos"):
            calculate_document_total_with_taxes(document, Decimal("100"), [], tax_lines_payload=[line])


def test_preview_deduplicates_repeated_included_concepts(monkeypatch):
    """The preview counts a repeated included concept once in the tax base."""
    monkeypatch.setattr(fiscal_resolution_module, "resolve_document_tax_rules", lambda *_args, **_kwargs: [])
    result = fiscal_preview(
        {
            "document_type": "sales_invoice",
            "company": "alpha",
            "posting_date": "2026-05-10",
            "currency": "NIO",
            "lines": [{"qty": 1, "rate": 100}],
            "tax_lines": [
                {
                    "source_rule_id": "MANUAL-TASA",
                    "manual": True,
                    "concept": "tasa_posterior",
                    "type": "tax",
                    "calculation_method": "percentage",
                    "rate": "10",
                    "amount": "0",
                    "base_mode": "accumulated",
                    "include_concepts": ["goods", "goods"],
                }
            ],
        }
    )

    assert result["errors"] == []
    assert [line["base_amount"] for line in result["tax_lines"]] == ["100"]
    assert [line["amount"] for line in result["tax_lines"]] == ["10.00000000"]
    assert Decimal(result["summary"]["grand_total"]) == Decimal("110.00")


@pytest.mark.parametrize("field", ["base_amount", "rate", "amount"])
def test_preview_rechaza_valores_manuales_no_finitos(fiscal_app, field):
    """The fiscal preview boundary rejects each non-finite manual tax field."""
    value = "NaN"
    with fiscal_app.app_context():
        line = {
            "manual": True,
            "source_rule_id": "MANUAL-IVA",
            "concept": "IVA",
            "type": "tax",
            "calculation_method": "percentage",
            "base_amount": "100",
            "rate": "10",
            "amount": "10",
        }
        line[field] = value
        with pytest.raises(ValueError, match="finitos"):
            fiscal_preview(
                {
                    "document_type": "sales_invoice",
                    "company": "alpha",
                    "posting_date": "2026-05-10",
                    "currency": "NIO",
                    "lines": [{"qty": 1, "rate": 100}],
                    "tax_lines": [line],
                }
            )


@pytest.mark.parametrize(("field", "value"), [("rate", "NaN"), ("amount", "Infinity")])
def test_tax_rule_service_rejects_non_finite_values_without_persisting(fiscal_app, field, value):
    """Rule creation rejects non-finite rate/amount and leaves no rule behind."""
    with fiscal_app.app_context():
        values = {
            "name": "Regla no finita",
            "concept": "IVA",
            "applies_to": "sales",
            "calculation_method": "percentage",
            "rate": "10",
            "amount": "0",
        }
        values[field] = value
        with pytest.raises(TaxRuleServiceError, match="finito"):
            create_tax_rule(values)

        persisted = database.session.execute(select(TaxRule).filter_by(name="Regla no finita")).scalar_one_or_none()
        assert persisted is None


@pytest.mark.parametrize("rate", [Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_fiscal_engine_reports_non_finite_rule_without_polluting_totals(rate):
    """A poisoned rule becomes a calculation error, not a non-finite total."""
    context = CalculationContext(
        company_id="alpha",
        document_type="sales_invoice",
        event_type="sales_invoice_confirmed",
        transaction_direction="sales",
        transaction_date=date(2026, 5, 10),
        posting_date=date(2026, 5, 10),
        party_type="customer",
        party_id="CUSTOMER",
        currency="NIO",
        company_currency="NIO",
        items=[
            ItemContext(
                line_id="line-1",
                item_id="item-1",
                description="Producto",
                quantity=Decimal("1"),
                unit_price=Decimal("100"),
                gross_amount=Decimal("100"),
                net_amount=Decimal("100"),
            )
        ],
        tax_rules=[
            TaxRuleContext(
                rule_id="RULE-1",
                name="Regla no finita",
                concept="iva",
                tax_type="tax",
                calculation_method="percentage",
                rate=rate,
            )
        ],
    )

    result = FiscalEngine().calculate(context)

    assert result.tax_lines == []
    assert len(result.errors) == 1
    assert result.net_goods_total == Decimal("100")
    assert result.document_tax_total == Decimal("0")
    for total in (
        result.net_goods_total,
        result.document_tax_total,
        result.capitalizable_tax_total,
        result.separate_tax_total,
        result.withholding_total,
    ):
        assert total.is_finite()
