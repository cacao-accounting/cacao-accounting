# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Cálculo contable por libro de una compensación de partidas."""

from decimal import Decimal

import pytest

from cacao_accounting.accounting_engine.settlement.engine import OpenItemBookLeg, SettlementEngine


@pytest.mark.parametrize(
    ("legs", "expected_accounts", "expected_exchange"),
    [
        ([("AR", "debit", "600"), ("AR", "credit", "600")], {}, "0"),
        ([("AP-01", "credit", "800"), ("AP-02", "debit", "800")], {"AP-01": "800", "AP-02": "-800"}, "0"),
        ([("AR-01", "debit", "600"), ("AR-02", "credit", "600")], {"AR-01": "-600", "AR-02": "600"}, "0"),
        (
            [("AR-01", "debit", "500"), ("AR-02", "debit", "300"), ("AR-03", "credit", "400"), ("AR-04", "credit", "400")],
            {"AR-01": "-500", "AR-02": "-300", "AR-03": "400", "AR-04": "400"},
            "0",
        ),
        ([("AR", "debit", "3500"), ("AR", "credit", "3600")], {"AR": "100"}, "-100"),
        ([("AP", "credit", "3500"), ("AP", "debit", "3600")], {"AP": "-100"}, "100"),
    ],
)
def test_plan_contable_netea_cuentas_y_diferencias(entorno_contable_aislado, legs, expected_accounts, expected_exchange):
    """La descarga por cuenta y la contrapartida balancean en el libro."""
    with entorno_contable_aislado.app.app_context():
        plan = SettlementEngine().plan_open_item_book_posting(
            [OpenItemBookLeg(account, direction, Decimal(value)) for account, direction, value in legs], "NIO"
        )
        assert dict(plan.account_changes) == {key: Decimal(value) for key, value in expected_accounts.items()}
        assert plan.exchange_change == Decimal(expected_exchange)
        assert sum(dict(plan.account_changes).values(), Decimal("0")) + plan.exchange_change == 0


@pytest.mark.parametrize("amount", ["-1", "NaN", "Infinity", "1.001", "1e1000"])
def test_valoraciones_invalidas_no_producen_plan(entorno_contable_aislado, amount):
    """No se acepta un valor negativo, no finito o fuera de precisión."""
    with entorno_contable_aislado.app.app_context(), pytest.raises(ValueError):
        SettlementEngine().plan_open_item_book_posting(
            [OpenItemBookLeg("AR", "debit", Decimal(amount)), OpenItemBookLeg("AR", "credit", Decimal("1"))], "NIO"
        )


def test_plan_requiere_ambas_naturalezas(entorno_contable_aislado):
    """Un conjunto de un solo signo nunca representa una compensación."""
    with entorno_contable_aislado.app.app_context(), pytest.raises(ValueError):
        SettlementEngine().plan_open_item_book_posting([OpenItemBookLeg("AR", "debit", Decimal("10"))], "NIO")
