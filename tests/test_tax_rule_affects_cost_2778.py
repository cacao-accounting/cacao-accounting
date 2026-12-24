# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2778: el flag affects_cost no capitaliza inventario por si solo."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.accounting_engine.common.context import CalculationContext, ItemContext
from cacao_accounting.accounting_engine.fiscal.engine import FiscalEngine
from cacao_accounting.database import TaxRule, database
from cacao_accounting.fiscal_persistence_service import _tax_rule_snapshot
from cacao_accounting.tax_rule_service import _to_context, build_tax_rule_contexts

pytestmark = pytest.mark.database


def _regla(*, affects_inventory: bool, affects_cost: bool) -> TaxRule:
    """Regla fiscal de compra con flags explicitos de inventario y costo."""
    return TaxRule(
        company="cacao",
        name=f"IVA no recuperable {affects_inventory}-{affects_cost}",
        concept="IVA",
        applies_to="purchase",
        level="transaction",
        merge_strategy="override",
        tax_type="tax",
        calculation_method="percentage",
        rate=Decimal("15"),
        amount=Decimal("0"),
        base_mode="goods",
        sequence=10,
        accounting_treatment="separate_tax_account",
        recognition_event="purchase_invoice_confirmed",
        affects_inventory=affects_inventory,
        affects_cost=affects_cost,
        affects_document_total=True,
        affects_settlement=False,
        participates_in_next_base=False,
        is_active=True,
    )


def _calculo_servicio(rule_uuid: str | None = None) -> CalculationContext:
    """Factura de compra de servicio por 100 NIO con la regla indicada."""
    contexts = build_tax_rule_contexts(
        company="cacao",
        applies_to="purchase",
        currency="NIO",
        recognition_event="purchase_invoice_confirmed",
    )
    rules = [context for context in contexts if context.rule_id == rule_uuid]
    return CalculationContext(
        company_id="cacao",
        document_type="purchase_invoice",
        event_type="purchase_invoice_confirmed",
        transaction_direction="purchase",
        transaction_date=date(2026, 5, 15),
        posting_date=date(2026, 5, 15),
        party_type="supplier",
        party_id="SUPPLIER",
        currency="NIO",
        company_currency="NIO",
        items=[
            ItemContext(
                line_id="L1",
                item_id="SRV",
                description="Servicio",
                quantity=Decimal("1"),
                unit_price=Decimal("100"),
                gross_amount=Decimal("100"),
                net_amount=Decimal("100"),
                item_type="service",
            )
        ],
        tax_rules=rules,
    )


def test_affects_cost_no_capitaliza_inventario_en_contexto_engine_y_snapshot(entorno_contable_aislado_o_postgresql):
    """Un impuesto no recuperable cargado a cuenta de gasto no exige bodega."""
    del entorno_contable_aislado_o_postgresql
    rule = _regla(affects_inventory=False, affects_cost=True)
    database.session.add(rule)
    database.session.commit()

    context = _to_context(rule)
    assert context.affects_inventory is False
    assert _tax_rule_snapshot(rule)["affects_inventory"] is False

    result = FiscalEngine().calculate(_calculo_servicio(rule.id))

    line = next(line for line in result.tax_lines if line.source_rule_id == rule.id)
    assert line.affects_inventory is False
    assert result.capitalizable_tax_total == Decimal("0")
    assert result.separate_tax_total == Decimal("15.00")
    assert result.document_tax_total == Decimal("15.00")


def test_affects_inventory_explicito_se_conserva_sin_affects_cost(entorno_contable_aislado_o_postgresql):
    """El flag explicito de inventario sigue llegando al contexto y al snapshot."""
    del entorno_contable_aislado_o_postgresql
    rule = _regla(affects_inventory=True, affects_cost=False)
    database.session.add(rule)
    database.session.commit()

    context = _to_context(rule)
    assert context.affects_inventory is True
    assert _tax_rule_snapshot(rule)["affects_inventory"] is True

    result = FiscalEngine().calculate(_calculo_servicio(rule.id))

    line = next(line for line in result.tax_lines if line.source_rule_id == rule.id)
    assert line.affects_inventory is True
    assert result.capitalizable_tax_total == Decimal("15.00")
