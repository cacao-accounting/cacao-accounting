# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Caracteriza el posting multilibro de transferencias bancarias."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import PostingError, submit_document
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    Book,
    CompanyDefaultAccount,
    Currency,
    ExchangeRate,
    GLEntry,
    PaymentEntry,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)


def _crear_cuenta_bancaria(moneda: str, sufijo: str) -> tuple[str, str]:
    """Create a bank account whose GL account uses the same currency."""
    account = Accounts(
        entity="cacao",
        code=f"BANK-2594-{sufijo}",
        name=f"Banco {moneda} {sufijo}",
        classification="asset",
        account_type="bank",
        currency=moneda,
        group=False,
        active=True,
        enabled=True,
    )
    bank = Bank(name=f"Banco {sufijo}", is_active=True)
    database.session.add_all([account, bank])
    database.session.flush()
    bank_account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name=f"Cuenta {moneda} {sufijo}",
        account_no=f"2594-{sufijo}",
        currency=moneda,
        gl_account_id=account.id,
        is_active=True,
    )
    database.session.add(bank_account)
    database.session.flush()
    return str(bank_account.id), str(account.id)


def _set_rate(origin: str, destination: str, value: str) -> None:
    """Set the dated exchange rate used by the independent posting oracle."""
    rate = database.session.execute(
        select(ExchangeRate).filter_by(origin=origin, destination=destination, date=FECHA)
    ).scalar_one_or_none()
    if rate is None:
        rate = ExchangeRate(origin=origin, destination=destination, date=FECHA, rate=Decimal(value))
        database.session.add(rate)
    else:
        rate.rate = Decimal(value)


def _ensure_eur_currency() -> None:
    """Create the foreign currency required by the transfer scenario."""
    currency = database.session.execute(select(Currency).filter_by(code="EUR")).scalar_one_or_none()
    if currency is None:
        database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True, default=False))
        database.session.flush()


def test_transferencia_multilibro_valora_ambas_piernas_y_la_diferencia(entorno_contable_aislado):
    """Each book values the source, destination, and FX difference in its currency."""
    with entorno_contable_aislado.app.app_context():
        database.session.execute(select(Book).filter_by(code="NIIF")).scalar_one().currency = "USD"
        primary_book_id, usd_book_id = (
            database.session.execute(select(Book.id).where(Book.code.in_(("DEFAULT_BOOK", "NIIF"))).order_by(Book.code))
            .scalars()
            .all()
        )
        loss_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        gain_account = Accounts(
            entity="cacao",
            code=f"FXGAIN-{uuid4().hex[:8]}",
            name="Ganancia cambiaria",
            classification="revenue",
            account_type="income",
            currency="NIO",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(gain_account)
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.exchange_loss_account_id = str(loss_account.id)
        defaults.exchange_gain_account_id = str(gain_account.id)
        _ensure_eur_currency()
        _set_rate("USD", "NIO", "36")
        _set_rate("EUR", "NIO", "41")
        _set_rate("EUR", "USD", "1.05")
        source_id, source_gl = _crear_cuenta_bancaria("USD", uuid4().hex[:8])
        target_id, target_gl = _crear_cuenta_bancaria("EUR", uuid4().hex[:8])
        payment = PaymentEntry(
            company="cacao",
            payment_type="internal_transfer",
            bank_account_id=source_id,
            target_bank_account_id=target_id,
            paid_from_account_id=source_gl,
            paid_to_account_id=target_gl,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            received_amount=Decimal("90"),
            currency="USD",
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36"),
            docstatus=0,
            document_no=f"TRF-2594-{uuid4().hex[:8]}",
        )
        database.session.add(payment)
        database.session.flush()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

        with audit_actor(actor.id, actor.name), approved_execution(payment, actor.id):
            submit_document(payment)

        rows = (
            database.session.execute(
                select(GLEntry).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment.id)
            )
            .scalars()
            .all()
        )
        assert _book_balances(rows, primary_book_id) == {
            (target_gl, Decimal("3690.00"), Decimal("0.00")),
            (source_gl, Decimal("0.00"), Decimal("3600.00")),
            (str(gain_account.id), Decimal("0.00"), Decimal("90.00")),
        }
        assert _book_balances(rows, usd_book_id) == {
            (target_gl, Decimal("94.50"), Decimal("0.00")),
            (source_gl, Decimal("0.00"), Decimal("100.00")),
            (str(loss_account.id), Decimal("5.50"), Decimal("0.00")),
        }
        assert len(rows) == 6
        assert all(row.bank_account_id == source_id for row in rows if row.account_id == source_gl)
        assert all(row.bank_account_id == target_id for row in rows if row.account_id == target_gl)
        assert all(row.bank_account_id is None for row in rows if row.account_id in {loss_account.id, gain_account.id})


def test_transferencia_sin_tasa_de_destino_rechaza_sin_generar_gl(entorno_contable_aislado):
    """A missing target-currency rate leaves the approved transfer draft and GL untouched."""
    with entorno_contable_aislado.app.app_context():
        _ensure_eur_currency()
        database.session.execute(delete(ExchangeRate).where(ExchangeRate.origin == "EUR", ExchangeRate.destination == "NIO"))
        source_id, source_gl = _crear_cuenta_bancaria("USD", uuid4().hex[:8])
        target_id, target_gl = _crear_cuenta_bancaria("EUR", uuid4().hex[:8])
        payment = PaymentEntry(
            company="cacao",
            payment_type="internal_transfer",
            bank_account_id=source_id,
            target_bank_account_id=target_id,
            paid_from_account_id=source_gl,
            paid_to_account_id=target_gl,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            received_amount=Decimal("90"),
            currency="USD",
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36"),
            docstatus=0,
            document_no=f"TRF-2594-{uuid4().hex[:8]}",
        )
        database.session.add(payment)
        database.session.commit()
        payment_id = str(payment.id)
        gl_count = database.session.execute(select(GLEntry.id)).all()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

        with audit_actor(actor.id, actor.name), approved_execution(payment, actor.id):
            with pytest.raises(PostingError, match="No existe tipo de cambio"):
                submit_document(payment)
        database.session.rollback()

        assert database.session.get(PaymentEntry, payment_id).docstatus == 0
        assert database.session.execute(select(GLEntry.id)).all() == gl_count


def test_transferencia_misma_moneda_no_genera_diferencia_cambiaria(entorno_contable_aislado):
    """A same-currency transfer posts matching bank legs without an FX line."""
    with entorno_contable_aislado.app.app_context():
        _set_rate("USD", "NIO", "36.5")
        source_id, source_gl = _crear_cuenta_bancaria("USD", uuid4().hex[:8])
        target_id, target_gl = _crear_cuenta_bancaria("USD", uuid4().hex[:8])
        payment = PaymentEntry(
            company="cacao",
            payment_type="internal_transfer",
            bank_account_id=source_id,
            target_bank_account_id=target_id,
            paid_from_account_id=source_gl,
            paid_to_account_id=target_gl,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            received_amount=Decimal("100"),
            currency="USD",
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.5"),
            docstatus=0,
            document_no=f"TRF-2594-{uuid4().hex[:8]}",
        )
        database.session.add(payment)
        database.session.flush()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

        with audit_actor(actor.id, actor.name), approved_execution(payment, actor.id):
            submit_document(payment)

        rows = (
            database.session.execute(
                select(GLEntry).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment.id)
            )
            .scalars()
            .all()
        )
        primary_book_id = database.session.execute(select(Book.id).filter_by(code="DEFAULT_BOOK")).scalar_one()

        assert _book_balances(rows, primary_book_id) == {
            (target_gl, Decimal("3650.00"), Decimal("0.00")),
            (source_gl, Decimal("0.00"), Decimal("3650.00")),
        }
        assert len(rows) == 4
        assert not any(getattr(row, "_is_internal_fx_difference", False) for row in rows)
        assert all(row.bank_account_id == source_id for row in rows if row.account_id == source_gl)
        assert all(row.bank_account_id == target_id for row in rows if row.account_id == target_gl)


def test_transferencia_sin_cuenta_cambiaria_rechaza_sin_generar_gl(entorno_contable_aislado):
    """A transfer difference cannot be posted without its configured gain or loss account."""
    with entorno_contable_aislado.app.app_context():
        _ensure_eur_currency()
        _set_rate("USD", "NIO", "36")
        _set_rate("EUR", "NIO", "41")
        source_id, source_gl = _crear_cuenta_bancaria("USD", uuid4().hex[:8])
        target_id, target_gl = _crear_cuenta_bancaria("EUR", uuid4().hex[:8])
        payment = PaymentEntry(
            company="cacao",
            payment_type="internal_transfer",
            bank_account_id=source_id,
            target_bank_account_id=target_id,
            paid_from_account_id=source_gl,
            paid_to_account_id=target_gl,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            received_amount=Decimal("90"),
            currency="USD",
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36"),
            docstatus=0,
            document_no=f"TRF-2594-{uuid4().hex[:8]}",
        )
        database.session.add(payment)
        database.session.commit()
        payment_id = str(payment.id)
        gl_count = database.session.execute(select(GLEntry.id)).all()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

        with audit_actor(actor.id, actor.name), approved_execution(payment, actor.id):
            with pytest.raises(PostingError, match="ganancia/pérdida cambiaria configuradas"):
                submit_document(payment)
        database.session.rollback()

        assert database.session.get(PaymentEntry, payment_id).docstatus == 0
        assert database.session.execute(select(GLEntry.id)).all() == gl_count


def _book_balances(rows: list[GLEntry], book_id: str) -> set[tuple[str, Decimal, Decimal]]:
    """Return account-level debit and credit values for one ledger."""
    return {
        (str(row.account_id), Decimal(row.debit), Decimal(row.credit)) for row in rows if str(row.ledger_id) == str(book_id)
    }
