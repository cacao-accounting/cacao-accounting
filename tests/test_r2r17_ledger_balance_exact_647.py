# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Regresión #647: el GL no acepta tolerancia de un centavo."""

from __future__ import annotations

from decimal import Decimal

import pytest

from cacao_accounting.accounting_engine.common.context import JournalEntryLineProforma, JournalEntryProforma
from cacao_accounting.accounting_engine.gl_posting_builder import _is_balanced
from cacao_accounting.contabilidad.posting_service import PostingError, _assert_ledger_balances
from cacao_accounting.database import GLEntry


def _line(account: str, debit: str, credit: str) -> JournalEntryLineProforma:
    return JournalEntryLineProforma(
        account_id=account,
        debit=Decimal(debit),
        credit=Decimal(credit),
        amount_company_currency=Decimal(debit) - Decimal(credit),
    )


def test_proforma_balance_requires_exact_equality() -> None:
    """La proforma exige igualdad exacta, sin tolerancia de un centavo."""
    proforma = JournalEntryProforma(
        lines=[
            _line("1000", "10.0000", "0"),
            _line("2000", "0", "9.9999"),
        ]
    )

    assert _is_balanced(proforma) is False


def test_ledger_balance_rejects_one_cent_difference() -> None:
    """Una diferencia de un centavo por libro se rechaza."""
    entries = [
        GLEntry(ledger_id="L1", debit=Decimal("10.00"), credit=Decimal("0.00")),
        GLEntry(ledger_id="L1", debit=Decimal("0.00"), credit=Decimal("9.99")),
    ]

    with pytest.raises(PostingError):
        _assert_ledger_balances(entries)


def test_ledger_balance_accepts_exact_totals() -> None:
    """Débitos y créditos exactamente iguales se aceptan."""
    entries = [
        GLEntry(ledger_id="L1", debit=Decimal("10.00"), credit=Decimal("0.00")),
        GLEntry(ledger_id="L1", debit=Decimal("0.00"), credit=Decimal("10.00")),
    ]

    _assert_ledger_balances(entries)
