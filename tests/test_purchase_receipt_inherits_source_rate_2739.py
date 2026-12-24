# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2739: la recepción conserva la tasa de la compra y no revalúa la mercancía."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from cacao_accounting.compras.services import _set_purchase_receipt_totals
from cacao_accounting.database import PurchaseReceipt, database

FECHA = date(2026, 5, 15)


def test_totales_conservan_la_tasa_heredada_del_origen(entorno_contable_aislado):
    """Con tasa 36 en el documento no se usa la tasa de mercado 36,5 del día."""
    del entorno_contable_aislado
    receipt = PurchaseReceipt(
        company="cacao",
        posting_date=FECHA,
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal("36"),
        docstatus=0,
    )
    database.session.add(receipt)
    database.session.flush()

    _set_purchase_receipt_totals(receipt, Decimal("100"))

    assert receipt.exchange_rate == Decimal("36")
    assert receipt.total == Decimal("100.00")
    assert receipt.base_total == Decimal("3600.00")
    database.session.rollback()


def test_totales_resuelven_la_tasa_si_el_documento_no_la_tiene(entorno_contable_aislado):
    """Sin tasa heredada se mantiene la resolución por fecha de posteo."""
    del entorno_contable_aislado
    receipt = PurchaseReceipt(
        company="cacao",
        posting_date=FECHA,
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=None,
        docstatus=0,
    )
    database.session.add(receipt)
    database.session.flush()

    _set_purchase_receipt_totals(receipt, Decimal("100"))

    assert receipt.exchange_rate == Decimal("36.5")
    assert receipt.base_total == Decimal("3650.00")
    database.session.rollback()
