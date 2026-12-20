# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Informational landed-cost estimates survive historical malformed data."""

from decimal import Decimal

from cacao_accounting.compras.services import compare_landed_cost_amounts, parse_landed_cost_estimates
from cacao_accounting.database import ImportLandedCostCharge, PurchaseInvoice, PurchaseInvoiceItem


def test_estimates_preserve_concepts_amounts_and_currencies():
    """An order can display its original forecast without recognizing costs."""
    raw = '[{"concept":"Flete","amount":"120.50","currency":"USD"},' '{"concept":"Seguro","amount":"40","currency":"NIO"}]'

    assert parse_landed_cost_estimates(raw) == [
        {"concept": "Flete", "amount": "120.50", "currency": "USD"},
        {"concept": "Seguro", "amount": "40", "currency": "NIO"},
    ]


def test_estimates_tolerate_invalid_history():
    """Malformed snapshots cannot prevent opening an existing order."""
    assert parse_landed_cost_estimates(None) == []
    assert parse_landed_cost_estimates('{"concept": "invalid"}') == []
    assert parse_landed_cost_estimates("not-json") == []
    assert parse_landed_cost_estimates('[null, {}, {"concept":"Flete","amount":"10"}]') == [
        {"concept": "Flete", "amount": "10", "currency": ""}
    ]


def test_comparison_keeps_different_currencies_separate():
    """Budget, supported cost and actual invoices remain distinct and identifiable."""
    charge = ImportLandedCostCharge(concept="Flete", amount=Decimal("100"))
    first_invoice = PurchaseInvoice(transaction_currency="NIO")
    second_invoice = PurchaseInvoice(transaction_currency="USD")
    invoices = [
        (PurchaseInvoiceItem(amount=Decimal("60")), first_invoice, charge),
        (PurchaseInvoiceItem(amount=Decimal("2")), second_invoice, charge),
    ]
    estimates = [{"concept": "flete", "amount": "80", "currency": "NIO"}]

    rows = compare_landed_cost_amounts(estimates, [charge], invoices, "NIO", confirmed=True)

    assert rows == [
        {"concept": "flete", "currency": "NIO", "budget": Decimal("80"), "confirmed": Decimal("100"), "billed": Decimal("60")},
        {"concept": "Flete", "currency": "USD", "budget": Decimal("0"), "confirmed": Decimal("0"), "billed": Decimal("2")},
    ]
    assert compare_landed_cost_amounts(estimates, [charge], [], "NIO", confirmed=False)[0]["confirmed"] == 0


def test_comparison_excludes_discarded_estimates():
    """A discarded estimate keeps its original value but leaves the budget."""
    estimates = [{"concept": "Flete", "amount": "80", "currency": "NIO", "discarded": True, "reason": "No se incurrió"}]

    assert (
        parse_landed_cost_estimates(
            '[{"concept":"Flete","amount":"80","currency":"NIO","discarded":true,"discard_reason":"No se incurrió"}]'
        )
        == estimates
    )
    assert compare_landed_cost_amounts(estimates, [], [], "NIO", confirmed=False) == []
