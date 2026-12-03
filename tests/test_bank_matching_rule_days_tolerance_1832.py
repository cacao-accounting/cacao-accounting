# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1832: la tolerancia de días de la regla no se infla a 7.

``_resolve_rule_tolerances()`` inicializaba la ventana en 7 y solo la ampliaba,
de modo que una regla con ``days_tolerance`` menor a 7 era ignorada en las
sugerencias manuales de conciliación. El 7 debe ser solo el fallback sin reglas.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.bancos.reconciliation_service import find_bank_reconciliation_candidates
from cacao_accounting.database import Bank, BankAccount, BankMatchingRule, BankTransaction, Entity, PaymentEntry, database


def _empresa(entorno) -> str:
    """Código de la compañía aislada del escenario."""
    with entorno.app.app_context():
        return database.session.merge(entorno.company).code


def _regla(company: str, *, days: int, amount: str = "0", active: bool = True, account: str | None = None) -> None:
    """Registra una regla de matching de la compañía."""
    database.session.add(
        BankMatchingRule(
            company=company,
            bank_account_id=account,
            name=f"Regla {days} días",
            days_tolerance=days,
            amount_tolerance=Decimal(amount),
            is_active=active,
        )
    )


def _transaccion(company: str) -> tuple[BankTransaction, BankAccount]:
    """Crea un movimiento real en una cuenta bancaria de la compañía."""
    suffix = uuid4().hex[:8]
    bank = Bank(name=f"Banco {suffix}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    account = BankAccount(
        bank_id=bank.id,
        company=company,
        account_name=f"Cuenta {suffix}",
        account_no=f"CTA-{suffix}",
        currency="NIO",
        is_active=True,
    )
    database.session.add(account)
    database.session.flush()
    transaction = BankTransaction(
        bank_account_id=account.id,
        posting_date=date(2026, 5, 15),
        deposit=Decimal("100"),
        withdrawal=Decimal("0"),
        is_reconciled=False,
    )
    database.session.add(transaction)
    database.session.flush()
    return transaction, account


def _pago(account: BankAccount, *, posting_date: date, amount: str) -> PaymentEntry:
    """Crea un pago confirmado para el movimiento de la cuenta indicada."""
    payment = PaymentEntry(
        company=account.company,
        posting_date=posting_date,
        docstatus=1,
        payment_type="receive",
        bank_account_id=account.id,
        currency="NIO",
        received_amount=Decimal(amount),
    )
    database.session.add(payment)
    database.session.flush()
    return payment


def test_la_regla_de_un_dia_goberna_la_ventana(entorno_contable_aislado):
    """Un pago dos días después queda fuera de una regla de un día."""
    app = entorno_contable_aislado.app
    empresa = _empresa(entorno_contable_aislado)
    with app.app_context():
        transaction, account = _transaccion(empresa)
        _regla(empresa, days=1, amount="5", account=account.id)
        _pago(account, posting_date=date(2026, 5, 17), amount="105")
        database.session.commit()

        assert find_bank_reconciliation_candidates(transaction.id) == []


def test_sin_reglas_se_conserva_el_fallback_de_siete_dias(entorno_contable_aislado):
    """Sin reglas aplicables un candidato situado en el séptimo día sigue siendo válido."""
    app = entorno_contable_aislado.app
    empresa = _empresa(entorno_contable_aislado)
    with app.app_context():
        transaction, account = _transaccion(empresa)
        payment = _pago(account, posting_date=date(2026, 5, 22), amount="100")
        database.session.commit()

        candidates = find_bank_reconciliation_candidates(transaction.id)

        assert len(candidates) == 1
        assert (candidates[0].reference_id, candidates[0].amount, candidates[0].status) == (
            payment.id,
            Decimal("100"),
            "exact",
        )


def test_varias_reglas_toman_la_ventana_mayor_entre_ellas(entorno_contable_aislado):
    """La mayor ventana y tolerancia entre reglas aplicables incluye el candidato."""
    app = entorno_contable_aislado.app
    empresa = _empresa(entorno_contable_aislado)
    with app.app_context():
        transaction, account = _transaccion(empresa)
        _regla(empresa, days=1, amount="2", account=account.id)
        _regla(empresa, days=3, amount="4")
        payment = _pago(account, posting_date=date(2026, 5, 17), amount="104")
        database.session.commit()

        candidates = find_bank_reconciliation_candidates(transaction.id)

        assert len(candidates) == 1
        assert (candidates[0].reference_id, candidates[0].amount, candidates[0].status) == (
            payment.id,
            Decimal("100"),
            "exact",
        )


def test_las_reglas_inactivas_o_de_otra_cuenta_no_aplican(entorno_contable_aislado):
    """Solo las reglas activas de la compañía afectan la ventana."""
    app = entorno_contable_aislado.app
    empresa = _empresa(entorno_contable_aislado)
    with app.app_context():
        transaction, account = _transaccion(empresa)
        other_account = BankAccount(
            bank_id=account.bank_id,
            company=empresa,
            account_name=f"Otra {uuid4().hex[:8]}",
            account_no=f"OTRA-{uuid4().hex[:8]}",
            currency="NIO",
            is_active=True,
        )
        database.session.add(other_account)
        database.session.flush()
        otra = f"otra-{uuid4().hex[:6]}"
        database.session.add(Entity(code=otra, name="Otra", company_name="Otra SA", tax_id="X", currency="NIO"))
        database.session.flush()
        _regla(empresa, days=1, active=False, account=account.id)
        _regla(empresa, days=2, account=other_account.id)
        _regla(otra, days=2)
        payment = _pago(account, posting_date=date(2026, 5, 20), amount="100")
        database.session.commit()

        candidates = find_bank_reconciliation_candidates(transaction.id)

        assert len(candidates) == 1
        assert (candidates[0].reference_id, candidates[0].amount, candidates[0].status) == (
            payment.id,
            Decimal("100"),
            "exact",
        )
