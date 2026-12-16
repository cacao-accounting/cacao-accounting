# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2644: el detalle bancario incluye las notas y ambos reportes declaran filas.

El resumen ya sumaba las notas, pero el detalle de movimiento las omitía
(``_payment_entry_primary_amounts`` devolvía 0/0) y la cabecera mostraba
``Records: 0`` porque ``PaginatedReport.total_rows`` quedaba en su valor por
defecto aunque hubiera filas.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import Accounts, Bank, BankAccount, PaymentEntry, database
from cacao_accounting.reportes.services import BankingFilters, get_bank_balance_summary, get_bank_movement_detail


def _cuenta_con_movimientos() -> BankAccount:
    """Cuenta bancaria con cobro, transferencia y ambas notas bancarias."""
    cuenta_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    banco = database.session.execute(select(Bank).where(Bank.is_active.is_(True))).scalars().first()
    if banco is None:
        banco = Bank(name="Banco notas detalle", is_active=True)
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
    return cuenta_bancaria


def test_detalle_bancario_incluye_las_notas_en_su_direccion(entorno_contable_aislado):
    """La nota de débito egresa y la de crédito ingresa en el detalle."""
    entorno_contable_aislado
    cuenta = _cuenta_con_movimientos()

    report = get_bank_movement_detail(
        BankingFilters(
            company="cacao",
            bank_account_id=cuenta.id,
            date_from=date(2026, 1, 1),
            date_to=date(2026, 12, 31),
        )
    )

    notas = {
        row.values["payment_type"]: (row.values["incoming_amount"], row.values["outgoing_amount"])
        for row in report.rows
        if row.values["payment_type"] in {"debit_note", "credit_note"}
    }
    assert notas == {
        "debit_note": (Decimal("0"), Decimal("40")),
        "credit_note": (Decimal("25"), Decimal("0")),
    }


def test_reportes_bancarios_declaran_el_total_de_filas(entorno_contable_aislado):
    """La cabecera no muestra 0 registros cuando la tabla tiene filas."""
    entorno_contable_aislado
    _cuenta_con_movimientos()

    movimientos = get_bank_movement_detail(BankingFilters(company="cacao"))
    resumen = get_bank_balance_summary(BankingFilters(company="cacao"))

    assert movimientos.rows
    assert movimientos.total_rows == len(movimientos.rows)
    assert resumen.rows
    assert resumen.total_rows == len(resumen.rows)
