# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2594: ajuste contable por diferencia bancaria.

Una comisión o un redondeo del extracto se cierra con un comprobante de
diferencia. El asiento debe balancear, llevar la cuenta bancaria solo en su
pierna y rechazarse sin efectos si falta la cuenta o la partida bancaria.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.bancos.statement_service import (
    BankStatementError,
    create_bank_difference_journal,
)
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    BankTransaction,
    CompanyDefaultAccount,
    ComprobanteContable,
    ComprobanteContableDetalle,
    Reconciliation,
    ReconciliationItem,
    database,
)

FECHA = date(2026, 5, 15)


def _crear_cuenta(tipo: str, clasificacion: str, sufijo: str) -> Accounts:
    """Crea una cuenta imputable en NIO."""
    cuenta = Accounts(
        entity="cacao",
        code=f"DIFF-{tipo.upper()}-{sufijo}",
        name=f"Cuenta {tipo} {sufijo}",
        classification=clasificacion,
        account_type=tipo,
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    database.session.add(cuenta)
    database.session.flush()
    return cuenta


def _escenario(*, con_cuenta_diferencia: bool = True, partidas: int = 1) -> dict[str, str]:
    """Crea una conciliación bancaria con su movimiento y partida."""
    sufijo = uuid4().hex[:8]
    banco_gl = _crear_cuenta("bank", "asset", sufijo)
    diferencia = _crear_cuenta("expense", "expense", sufijo)
    banco = Bank(name=f"Banco diferencia {sufijo}", is_active=True)
    database.session.add(banco)
    database.session.flush()
    cuenta_bancaria = BankAccount(
        bank_id=banco.id,
        company="cacao",
        account_name=f"Cuenta diferencia {sufijo}",
        account_no=f"DIFF-{sufijo}",
        currency="NIO",
        gl_account_id=banco_gl.id,
        is_active=True,
    )
    database.session.add(cuenta_bancaria)
    database.session.flush()
    movimiento = BankTransaction(
        bank_account_id=cuenta_bancaria.id,
        posting_date=FECHA,
        deposit=Decimal("100"),
        import_reference=f"extracto-{sufijo}:1",
    )
    database.session.add(movimiento)
    database.session.flush()
    conciliacion = Reconciliation(company="cacao", recon_date=FECHA, recon_type="bank")
    database.session.add(conciliacion)
    database.session.flush()
    for _ in range(partidas):
        database.session.add(
            ReconciliationItem(
                reconciliation_id=conciliacion.id,
                reference_type="bank_transaction",
                reference_id=movimiento.id,
                amount=Decimal("100"),
                allocated_amount=Decimal("100"),
                reconciliation_date=FECHA,
                status="reconciled",
                source_type="bank_transaction",
                source_id=movimiento.id,
                target_type="gl_entry",
                target_id=f"gl-{uuid4().hex[:8]}",
                company="cacao",
                bank_account_id=cuenta_bancaria.id,
                currency="NIO",
                direction="deposit",
            )
        )
    default = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    default.bank_difference_account_id = diferencia.id if con_cuenta_diferencia else None
    database.session.commit()
    return {
        "conciliacion": conciliacion.id,
        "movimiento": movimiento.id,
        "banco_gl": banco_gl.id,
        "banco_gl_codigo": banco_gl.code,
        "diferencia": diferencia.id,
        "diferencia_codigo": diferencia.code,
        "cuenta_bancaria": cuenta_bancaria.id,
    }


def _detalles(journal_id: str) -> list[ComprobanteContableDetalle]:
    """Devuelve las líneas persistidas del comprobante."""
    return (
        database.session.execute(
            select(ComprobanteContableDetalle).where(ComprobanteContableDetalle.transaction_id == journal_id)
        )
        .scalars()
        .all()
    )


def test_el_ajuste_balancea_la_diferencia_contra_el_banco(entorno_contable_aislado):
    """Un ajuste positivo debita la diferencia y acredita la cuenta bancaria."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario()

        journal = create_bank_difference_journal(
            ids["conciliacion"],
            Decimal("2"),
            transaction_id=ids["movimiento"],
            user_id="test-user",
        )
        database.session.flush()
        detalles = _detalles(journal.id)
        persistido = database.session.get(ComprobanteContable, journal.id)

        assert persistido is not None
        assert persistido.status == "draft"
        assert persistido.transaction_currency == "NIO"
        assert persistido.book_codes is not None and "DEFAULT_BOOK" in persistido.book_codes
        assert len(detalles) == 2
        por_cuenta = {detalle.account: detalle for detalle in detalles}
        assert por_cuenta[ids["diferencia_codigo"]].value == Decimal("2")
        assert por_cuenta[ids["diferencia_codigo"]].bank_account_id is None
        assert por_cuenta[ids["banco_gl_codigo"]].value == Decimal("-2")
        assert por_cuenta[ids["banco_gl_codigo"]].bank_account_id == ids["cuenta_bancaria"]
        assert sum(detalle.value for detalle in detalles) == Decimal("0")


def test_un_ajuste_negativo_invierte_las_piernas(entorno_contable_aislado):
    """Un ajuste negativo debita el banco y acredita la diferencia."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario()

        journal = create_bank_difference_journal(
            ids["conciliacion"],
            Decimal("-2"),
            transaction_id=ids["movimiento"],
            user_id="test-user",
        )
        database.session.flush()
        por_cuenta = {detalle.account: detalle for detalle in _detalles(journal.id)}

        assert por_cuenta[ids["banco_gl_codigo"]].value == Decimal("2")
        assert por_cuenta[ids["banco_gl_codigo"]].bank_account_id == ids["cuenta_bancaria"]
        assert por_cuenta[ids["diferencia_codigo"]].value == Decimal("-2")


def test_sin_cuenta_de_diferencia_se_rechaza(entorno_contable_aislado):
    """La falta de cuenta de diferencia no crea un comprobante parcial."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario(con_cuenta_diferencia=False)
        antes = len(database.session.execute(select(ComprobanteContable.id)).all())

        with pytest.raises(BankStatementError, match="cuenta de diferencia"):
            create_bank_difference_journal(ids["conciliacion"], Decimal("2"), transaction_id=ids["movimiento"])
        database.session.rollback()

        assert len(database.session.execute(select(ComprobanteContable.id)).all()) == antes


def test_sin_partida_bancaria_unica_se_rechaza(entorno_contable_aislado):
    """Dos partidas para la misma conciliación no identifican la transacción."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario(partidas=2)

        with pytest.raises(BankStatementError, match="transacción bancaria unica"):
            create_bank_difference_journal(ids["conciliacion"], Decimal("2"), transaction_id=ids["movimiento"])
        database.session.rollback()
