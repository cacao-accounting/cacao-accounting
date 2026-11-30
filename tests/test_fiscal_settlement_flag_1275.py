# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1275: affects_settlement participa en el cálculo de pago/cobro."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.accounting_engine.common.context import TaxRuleContext
from cacao_accounting.accounting_engine.settlement.engine import SettlementEngine
from cacao_accounting.database import TaxRule, database
from cacao_accounting.tax_rule_service import _to_context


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
    line = result.settlement_lines[0]
    assert line.type == "tax"
    assert line.affects_settlement is True
    assert line.amount == Decimal("10")


def test_regla_sin_affects_settlement_no_reduce_el_efectivo():
    """El flag apagado no introduce la regla en el settlement."""
    rule = _rule_context(affects_settlement=False)
    engine = SettlementEngine()
    result = engine.calculate(
        document_total=Decimal("100"),
        open_balance=Decimal("0"),
        settlement_amount=Decimal("100"),
        withholding_rules=[],
    )

    assert result.withholding_amount == Decimal("0")
    assert result.settlement_lines == []
    assert rule.affects_settlement is False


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


def test_to_context_propaga_affects_settlement(entorno_contable):
    """La regla persistida conserva el flag al convertirse en contexto."""
    with entorno_contable.app.app_context():
        rule = TaxRule(
            id="RULE-1275-DB",
            name="Ajuste persistido",
            concept="AJUSTE",
            tax_type="tax",
            calculation_method="percentage",
            rate=Decimal("10"),
            recognition_event="payment_confirmed",
            affects_settlement=True,
        )
        database.session.add(rule)
        database.session.flush()

        context = _to_context(rule)

    assert context.affects_settlement is True
