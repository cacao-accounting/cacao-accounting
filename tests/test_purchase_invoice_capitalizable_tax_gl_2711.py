# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2711: el impuesto capitalizable ajusta inventario sin duplicarse como gasto."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from cacao_accounting.accounting_engine.common.context import (
    AccountingReferences,
    CalculationContext,
    CostAllocation,
    FiscalLine,
    FiscalResult,
    ItemContext,
    LandedCostResult,
)
from cacao_accounting.accounting_engine.orchestrator.mapper import AccountingMapper
from cacao_accounting.contabilidad import default_accounts as default_accounts_module
from cacao_accounting.contabilidad.default_accounts import (
    CAPITALIZED_INVENTORY_REFERENCE,
    DefaultAccountError,
    validate_gl_account_usage,
)

FECHA = date(2026, 5, 15)


def _tax_line(
    *,
    line_id: str,
    amount: Decimal,
    treatment: str,
    affects_inventory: bool,
    account_id: str,
) -> FiscalLine:
    """Línea fiscal representativa del escenario TAX-008."""
    return FiscalLine(
        line_id=line_id,
        concept=line_id,
        type="tax",
        rate=Decimal("10"),
        calculation_method="percentage",
        base_amount=Decimal("1000"),
        amount=amount,
        recognition_event="purchase_invoice_confirmed",
        accounting_treatment=treatment,
        affects_inventory=affects_inventory,
        affects_document_total=True,
        affects_settlement=False,
        included_in_price=False,
        source_rule_id=f"RULE-{line_id}",
        applies_to_items=[],
        depends_on=[],
        participates_in_next_base=False,
        account_id=account_id,
    )


def test_impuesto_capitalizable_debita_inventario_y_no_la_cuenta_fiscal():
    """El cargo capitalizable queda en inventario una sola vez y el CxP conserva su total."""
    context = CalculationContext(
        company_id="cacao",
        document_type="purchase_invoice",
        event_type="purchase_invoice_confirmed",
        transaction_direction="purchase",
        transaction_date=FECHA,
        posting_date=FECHA,
        party_type="supplier",
        party_id="SUP-1",
        currency="NIO",
        company_currency="NIO",
        items=[
            ItemContext(
                line_id="ITEM-1",
                item_id="ART01",
                description="Artículo",
                quantity=Decimal("1"),
                unit_price=Decimal("1000"),
                gross_amount=Decimal("1000"),
                net_amount=Decimal("1000"),
                item_type="inventory",
            )
        ],
        references=AccountingReferences(
            party_account="AP-1",
            custom_references={
                "account_lines": [{"account_id": "GOODS-1", "amount": "1000", "side": "debit"}],
                "landed_inventory_accounts": {"ITEM-1": "INV-1"},
            },
        ),
    )
    fiscal = FiscalResult(
        net_goods_total=Decimal("1000"),
        document_tax_total=Decimal("265"),
        capitalizable_tax_total=Decimal("100"),
        separate_tax_total=Decimal("165"),
        tax_lines=[
            _tax_line(
                line_id="CAP",
                amount=Decimal("100"),
                treatment="capitalizable_inventory_cost",
                affects_inventory=True,
                account_id="TAX-CAP",
            ),
            _tax_line(
                line_id="IVA",
                amount=Decimal("165"),
                treatment="separate_tax_account",
                affects_inventory=False,
                account_id="TAX-IVA",
            ),
        ],
    )
    landed = LandedCostResult(
        allocations=[
            CostAllocation(
                item_line_id="ITEM-1",
                base_amount=Decimal("1000"),
                allocated_costs=[{"amount": Decimal("100")}],
                final_inventory_cost=Decimal("1100"),
                unit_inventory_cost=Decimal("1100"),
            )
        ]
    )

    proforma = AccountingMapper().map_to_proforma(context=context, fiscal=fiscal, landed=landed)

    lines = [(line.account_id, line.debit, line.credit) for line in proforma.lines]
    assert ("INV-1", Decimal("100"), Decimal("0")) in lines
    assert all(account_id != "TAX-CAP" for account_id, _debit, _credit in lines)
    assert ("TAX-IVA", Decimal("165"), Decimal("0")) in lines
    assert ("AP-1", Decimal("0"), Decimal("1265")) in lines
    assert proforma.is_balanced
    assert any(
        line.account_id == "INV-1" and line.reference_type == CAPITALIZED_INVENTORY_REFERENCE for line in proforma.lines
    )


def test_guarda_permite_inventario_solo_para_capitalizacion(monkeypatch):
    """La excepción por marcador no abre la cuenta de inventario a otras líneas."""
    cuenta = SimpleNamespace(code="11.03.001", account_type="inventory")
    monkeypatch.setattr(default_accounts_module, "_account_by_id", lambda _account_id: cuenta)

    validate_gl_account_usage("INV-1", "purchase_invoice", CAPITALIZED_INVENTORY_REFERENCE)
    with pytest.raises(DefaultAccountError, match="no puede afectarse"):
        validate_gl_account_usage("INV-1", "purchase_invoice")
    with pytest.raises(DefaultAccountError, match="no puede afectarse"):
        validate_gl_account_usage("INV-1", "purchase_invoice", "other_reference")
