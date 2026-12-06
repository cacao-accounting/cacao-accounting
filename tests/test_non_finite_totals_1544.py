# SPDX-License-Identifier: Apache-2.0
"""#1544: totales no finitos deben rechazarse antes de quantize."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest


def _document_with_existing_totals() -> SimpleNamespace:
    """Prepare un documento con importes válidos que deben sobrevivir al rechazo."""
    amount = Decimal("25.00")
    return SimpleNamespace(
        company="cacao",
        posting_date=None,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        total=amount,
        base_total=amount,
        grand_total=amount,
    )


def test_sales_totals_reject_infinity(entorno_contable_aislado):
    """Ventas rechaza el total no finito sin sobrescribir importes previos."""
    with entorno_contable_aislado.app.app_context():
        from cacao_accounting.ventas.services import _set_sales_document_totals

        document = _document_with_existing_totals()
        with pytest.raises(ValueError, match="finito"):
            _set_sales_document_totals(document, Decimal("Infinity"))
        assert (document.total, document.base_total, document.grand_total) == (
            Decimal("25.00"),
            Decimal("25.00"),
            Decimal("25.00"),
        )


def test_purchase_totals_reject_infinity(entorno_contable_aislado):
    """Compras rechaza el total no finito sin sobrescribir importes previos."""
    with entorno_contable_aislado.app.app_context():
        from cacao_accounting.compras.services import _set_purchase_document_totals

        document = _document_with_existing_totals()
        with pytest.raises(ValueError, match="finito"):
            _set_purchase_document_totals(document, Decimal("Infinity"))
        assert (document.total, document.base_total, document.grand_total) == (
            Decimal("25.00"),
            Decimal("25.00"),
            Decimal("25.00"),
        )
