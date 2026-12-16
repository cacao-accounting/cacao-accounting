# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2644: el resumen bancario cuenta las notas de crédito y débito.

Las notas bancarias son PaymentEntry con dirección propia: la nota de
crédito es un depósito (cobro) y la de débito una salida (pago). El reporte
las omitía, así que la columna de pagos no cuadraba con el saldo final.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import Accounts, Bank, BankAccount, PaymentEntry, database
from cacao_accounting.reportes.services import BankingFilters, get_bank_balance_summary


def test_resumen_bancario_incluye_notas_en_cobros_y_pagos(entorno_contable_aislado):
    """Una nota de débito suma en pagos y una de crédito en cobros."""
    entorno_contable_aislado
    cuenta_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    banco = database.session.execute(select(Bank).where(Bank.is_active.is_(True))).scalars().first()
    if banco is None:
        banco = Bank(name="Banco notas resumen", is_active=True)
        database.session.add(banco)
        database.session.flush()
    sufijo = uuid4().hex[:6]
    cuenta_bancaria = BankAccount(
        bank_id=banco.id,
        company="cacao",
        account_name="Cuenta con notas",
        account_no=f"NOTA-{sufijo}",
        currency="NIO",
        gl_account_id=cuenta_gl.id,
    )
    database.session.add(cuenta_bancaria)
    database.session.flush()
    comunes = {
        "company": "cacao",
        "bank_account_id": cuenta_bancaria.id,
        "posting_date": date(2026, 5, 10),
        "currency": "NIO",
        "docstatus": 1,
    }
    database.session.add_all(
        [
            PaymentEntry(payment_type="receive", received_amount=Decimal("300"), **comunes),
            PaymentEntry(payment_type="internal_transfer", paid_amount=Decimal("100"), **comunes),
            PaymentEntry(payment_type="debit_note", paid_amount=Decimal("40"), **comunes),
            PaymentEntry(payment_type="credit_note", received_amount=Decimal("25"), **comunes),
        ]
    )
    database.session.flush()

    report = get_bank_balance_summary(BankingFilters(company="cacao"))

    fila = next(row for row in report.rows if row.values["account_no"] == cuenta_bancaria.account_no)
    assert fila.values["receipts_amount"] == Decimal("325")
    assert fila.values["payments_amount"] == Decimal("140")
