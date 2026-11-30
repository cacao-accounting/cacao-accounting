# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1549: un impuesto que afecta el total exige cuenta contable."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.accounting_engine.common.context import (
    AccountingReferences,
    CalculationContext,
    FiscalLine,
    FiscalResult,
)
from cacao_accounting.accounting_engine.orchestrator.mapper import AccountingMapper

FECHA = date(2026, 5, 15)


def _contexto() -> CalculationContext:
    return CalculationContext(
        company_id="cacao",
        document_type="sales_invoice",
        event_type="sales_invoice_confirmed",
        transaction_direction="sales",
        transaction_date=FECHA,
        posting_date=FECHA,
        party_type="customer",
        party_id="CLI-1",
        currency="NIO",
        company_currency="NIO",
        references=AccountingReferences(party_account="1105", goods_account="4101"),
    )


def _fiscal(account_id: str | None, treatment: str = "separate_tax_account") -> FiscalResult:
    return FiscalResult(
        tax_lines=[
            FiscalLine(
                line_id="TAX-1",
                concept="IVA",
                type="tax",
                rate=Decimal("10"),
                calculation_method="percentage",
                base_amount=Decimal("100"),
                amount=Decimal("10"),
                recognition_event="sales_invoice_confirmed",
                accounting_treatment=treatment,
                affects_inventory=False,
                affects_document_total=True,
                included_in_price=False,
                source_rule_id="RULE-1",
                applies_to_items=[],
                depends_on=[],
                participates_in_next_base=False,
                account_id=account_id,
            )
        ],
        net_goods_total=Decimal("100"),
        document_tax_total=Decimal("10"),
        separate_tax_total=Decimal("10"),
    )


def test_impuesto_sin_cuenta_rechaza_el_mapa():
    """No se genera un asiento balanceado que omita el impuesto."""
    with pytest.raises(ValueError, match="requiere una cuenta contable"):
        AccountingMapper().map_to_proforma(_contexto(), _fiscal(None))


def test_impuesto_capitalizable_sin_cuenta_rechaza_el_mapa():
    """La ausencia de cuenta tampoco se omite para tratamiento capitalizable."""
    with pytest.raises(ValueError, match="requiere una cuenta contable"):
        AccountingMapper().map_to_proforma(_contexto(), _fiscal(None, "capitalizable_inventory_cost"))


def test_impuesto_con_cuenta_se_mapea():
    """La regla con cuenta explícita conserva su línea fiscal."""
    proforma = AccountingMapper().map_to_proforma(_contexto(), _fiscal("2105"))

    assert any(line.account_id == "2105" and line.credit == Decimal("10") for line in proforma.lines)
