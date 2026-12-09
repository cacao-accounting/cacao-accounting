# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2594: cajas virtuales con la misma cuenta GL.

Confirma que cada caja conserva su identidad operativa y su saldo individual
atribuido por ``GLEntry.bank_account_id`` y que el saldo agregado no duplica el
saldo contable de la cuenta GL compartida.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import submit_document
from cacao_accounting.database import Accounts, BankAccount, Book, GLEntry, PaymentEntry, User, database
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.reportes.services import BankingFilters, get_bank_balance_summary

FECHA = date(2026, 5, 15)


def _crear_cuenta_gl(tipo: str, sufijo: str) -> str:
    """Crea una cuenta imputable en NIO para el escenario."""
    account = Accounts(
        entity="cacao",
        code=f"SHARED-2594-{sufijo}",
        name=f"Cuenta compartida {sufijo}",
        classification="asset" if tipo in {"bank", "cash"} else "expense",
        account_type=tipo,
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    database.session.add(account)
    database.session.flush()
    return str(account.id)


def _crear_caja(nombre: str, gl_account_id: str) -> str:
    """Crea una caja virtual que comparte la cuenta GL indicada."""
    caja = BankAccount(
        bank_id=None,
        company="cacao",
        account_kind="cash",
        account_name=nombre,
        account_no=f"{nombre}-{uuid4().hex[:6]}",
        currency="NIO",
        gl_account_id=gl_account_id,
        is_active=True,
    )
    database.session.add(caja)
    database.session.flush()
    return str(caja.id)


def _crear_nota_credito(caja_id: str, contrapartida_id: str, importe: Decimal) -> PaymentEntry:
    """Construye una nota de crédito que ingresa efectivo a la caja."""
    nota = PaymentEntry(
        company="cacao",
        payment_type="credit_note",
        bank_account_id=caja_id,
        paid_from_account_id=contrapartida_id,
        posting_date=FECHA,
        paid_amount=importe,
        received_amount=importe,
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
        document_no=f"SHARED-2594-{uuid4().hex[:8]}",
    )
    database.session.add(nota)
    database.session.flush()
    return nota


def _postear(nota: PaymentEntry) -> None:
    """Contabiliza la nota por su punto de entrada público."""
    actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    with audit_actor(actor.id, actor.name), approved_execution(nota, actor.id):
        submit_document(nota)


def test_cajas_virtuales_con_gl_compartido_no_duplican_el_saldo(entorno_contable_aislado):
    """Cada caja muestra su saldo, la suma coincide con el GL y no suma otros libros."""
    with entorno_contable_aislado.app.app_context():
        shared_gl = _crear_cuenta_gl("cash", uuid4().hex[:8])
        offset = _crear_cuenta_gl("expense", uuid4().hex[:8])
        caja_a = _crear_caja("Caja A", shared_gl)
        caja_b = _crear_caja("Caja B", shared_gl)
        _postear(_crear_nota_credito(caja_a, offset, Decimal("100")))
        _postear(_crear_nota_credito(caja_b, offset, Decimal("50")))

        summary = get_bank_balance_summary(BankingFilters(company="cacao"))
        saldos = {row.values["bank_account"]: row.values["ending_balance"] for row in summary.rows}
        primary_book = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
        gl_entries = (
            database.session.execute(select(GLEntry).where(GLEntry.account_id == shared_gl, GLEntry.ledger_id == primary_book))
            .scalars()
            .all()
        )
        saldo_gl = sum((entry.debit or Decimal("0")) - (entry.credit or Decimal("0")) for entry in gl_entries)
        secondary_gl = (
            database.session.execute(select(GLEntry).where(GLEntry.account_id == shared_gl, GLEntry.ledger_id != primary_book))
            .scalars()
            .all()
        )
        saldo_secundario = sum((entry.debit or Decimal("0")) - (entry.credit or Decimal("0")) for entry in secondary_gl)

        assert database.session.get(BankAccount, caja_a).gl_account_id == shared_gl
        assert database.session.get(BankAccount, caja_b).gl_account_id == shared_gl
        assert saldos["Caja A"] == Decimal("100")
        assert saldos["Caja B"] == Decimal("50")
        assert summary.totals["ending_balance"] == Decimal("150")
        assert saldo_gl == Decimal("150")
        # Multilibro: el libro secundario conserva su propia valoración y el
        # reporte operativo no la suma al saldo del libro principal.
        assert saldo_secundario == Decimal("150")
        assert {str(entry.bank_account_id) for entry in gl_entries} == {caja_a, caja_b}
