# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1275: affects_settlement participa en el cálculo de pago/cobro."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.accounting_engine.common.context import TaxRuleContext
from cacao_accounting.accounting_engine.settlement.engine import SettlementEngine


def _rule_context(*, affects_settlement: bool, tax_type: str = "tax") -> TaxRuleContext:
    return TaxRuleContext(
        rule_id="RULE-1275",
        name="Ajuste de liquidación",
        concept="AJUSTE",
        tax_type=tax_type,
        calculation_method="percentage",
        rate=Decimal("10"),
        recognition_event="payment_confirmed",
        affects_settlement=affects_settlement,
    )


def test_regla_con_affects_settlement_se_incluye_en_la_liquidacion():
    """Una regla de impuesto marcada afecta pago/cobro genera línea propia."""
    result = SettlementEngine().calculate(
        document_total=Decimal("100"),
        open_balance=Decimal("0"),
        settlement_amount=Decimal("100"),
        withholding_rules=[_rule_context(affects_settlement=True)],
    )

    assert result.errors == []
    assert result.withholding_amount == Decimal("10")
    assert result.cash_amount == Decimal("90")
    line = result.settlement_lines[0]
    assert line.type == "tax"
    assert line.affects_settlement is True
    assert line.amount == Decimal("10")


def test_componente_de_liquidacion_parcial_separa_efectivo_y_deduccion():
    """En un pago parcial el componente reduce el saldo y el efectivo se calcula aparte."""
    result = SettlementEngine().calculate(
        document_total=Decimal("1000"),
        open_balance=Decimal("1000"),
        settlement_amount=Decimal("400"),
        withholding_rules=[_rule_context(affects_settlement=True, tax_type="tax")],
    )

    assert result.errors == []
    assert result.withholding_amount == Decimal("40")
    assert result.cash_amount == Decimal("360")
    assert result.remaining_balance == Decimal("600")
    assert result.settlement_lines[0].amount == Decimal("40")
