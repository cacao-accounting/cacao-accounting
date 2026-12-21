# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2742: el costo de importación prorratea sobre el valor neto de la línea."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.accounting_engine.common.context import ItemContext
from cacao_accounting.accounting_engine.landed_cost.engine import LandedCostEngine


def _item(line_id: str, net: Decimal, gross: Decimal) -> ItemContext:
    """Línea con valor bruto y neto distintos tras el descuento comercial."""
    return ItemContext(
        line_id=line_id,
        item_id=line_id,
        description=line_id,
        quantity=Decimal("1"),
        unit_price=gross,
        gross_amount=gross,
        net_amount=net,
    )


def test_prorrateo_por_valor_usa_el_neto_no_el_bruto():
    """Un cargo de 180 sobre netos 800/1.000 reparte 80/100, no 90/90."""
    result = LandedCostEngine().calculate(
        [_item("A", Decimal("800"), Decimal("1000")), _item("B", Decimal("1000"), Decimal("1000"))],
        [],
        capitalizable_charges=[{"amount": Decimal("180"), "concept": "Flete", "allocation_method": "by_value"}],
        allocation_method="by_value",
        rounding_policy={"precision": 4},
    )

    amounts = {allocation.item_line_id: allocation.allocated_costs[0]["amount"] for allocation in result.allocations}
    assert amounts == {"A": Decimal("80.0000"), "B": Decimal("100.0000")}
    assert sum(amounts.values(), Decimal("0")) == Decimal("180.0000")
