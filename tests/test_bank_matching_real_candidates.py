# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresiones del importe de candidatos reales de conciliación (#1644)."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from flask_login import login_user
from sqlalchemy import and_, delete, inspect, or_, select
import pytest

from cacao_accounting.bancos.reconciliation_service import (
    BankReconciliationError,
    BankReconciliationMatch,
    BankReconciliationRequest,
    find_bank_reconciliation_candidates,
    reconcile_bank_items,
)
from cacao_accounting.bancos.statement_service import auto_reconcile_bank_transaction
from cacao_accounting.database import (
    Accounts,
    AuditTrail,
    Bank,
    BankAccount,
    BankMatchingRule,
    BankTransaction,
    Book,
    Currency,
    Entity,
    ExchangeRate,
    GLEntry,
    PaymentEntry,
    PaymentExternalReference,
    Reconciliation,
    ReconciliationItem,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _escenario():
    """Crea dos reglas reales y un pago para una transacción bancaria."""
    suffix = uuid4().hex[:8]
    bank = Bank(name=f"Banco {suffix}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    account = BankAccount(bank_id=bank.id, company="cacao", account_name=f"Cuenta {suffix}", account_no=suffix, currency="NIO")
    database.session.add(account)
    database.session.flush()
    transaction = BankTransaction(
        bank_account_id=account.id, posting_date=date(2026, 5, 15), deposit=Decimal("100"), withdrawal=Decimal("0")
    )
    payment = PaymentEntry(
        company="cacao",
        posting_date=date(2026, 5, 15),
        docstatus=1,
        payment_type="receive",
        bank_account_id=account.id,
        currency="NIO",
        received_amount=Decimal("102"),
    )
    database.session.add_all([transaction, payment])
    database.session.add_all(
        [
            BankMatchingRule(
                company="cacao",
                bank_account_id=account.id,
                name=f"Regla {n}",
                days_tolerance=0,
                amount_tolerance=Decimal(str(tol)),
                priority=n,
                is_active=True,
                auto_reconcile=True,
            )
            for n, tol in ((1, 2), (2, 5))
        ]
    )
    database.session.commit()
    return account, transaction, payment


def test_reglas_reales_obtienen_mismo_importe_y_concilian(entorno_contable_aislado):
    """Dos tolerancias reales conservan el importe del mismo destino.

    El importe del candidato se calcula desde el saldo pendiente del pago y del
    importe bancario, sin intervención de la tolerancia. Esta prueba aporta la
    evidencia de que la discrepancia de importes para un mismo destino no es
    alcanzable en una evaluación real del motor sobre la misma transacción.
    """
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        account, transaction, payment = _escenario()

        candidates = [
            find_bank_reconciliation_candidates(transaction.id, days_tolerance=0, amount_tolerance=Decimal(tol))
            for tol in ("2", "5")
        ]
        for result in candidates:
            assert len(result) == 1
            assert result[0].reference_id == payment.id
            assert result[0].status == "exact"
            assert result[0].amount == Decimal("100")

        regla_prioritaria = database.session.execute(
            select(BankMatchingRule).filter_by(company="cacao", bank_account_id=account.id, priority=1)
        ).scalar_one()

        result = auto_reconcile_bank_transaction(transaction.id)
        assert result.reconciled is True
        assert result.allocated_amount == Decimal("100")
        assert result.candidate_reference_id == payment.id
        assert result.rule_id == regla_prioritaria.id
        rows = (
            database.session.execute(database.select(ReconciliationItem).filter_by(source_id=transaction.id)).scalars().all()
        )
        assert len(rows) == 1
        assert rows[0].target_id == payment.id
        assert rows[0].allocated_amount == Decimal("100")
        evento = database.session.execute(
            select(AuditTrail).where(
                AuditTrail.document_id == transaction.id,
                AuditTrail.action == "reconciled",
            )
        ).scalar_one()
        assert regla_prioritaria.name in evento.comment
        assert payment.id in evento.comment


@pytest.mark.parametrize("inverse_rate", [Decimal("36"), None, Decimal("0")])
def test_candidato_gl_usa_tasa_historica_y_omite_sin_tasa_valida(entorno_contable_aislado, inverse_rate, monkeypatch):
    """GL NIO 360 matches USD 10 by inverse rate and skips absent or invalid quotes."""
    with entorno_contable_aislado.app.app_context():
        for code, name in (("NIO", "Córdoba"), ("USD", "Dólar")):
            if database.session.execute(select(Currency.id).filter_by(code=code)).scalar_one_or_none() is None:
                database.session.add(Currency(code=code, name=name, decimals=2, active=True, default=False))
        database.session.flush()
        book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
        database.session.execute(
            delete(ExchangeRate).where(
                or_(
                    and_(ExchangeRate.origin == "NIO", ExchangeRate.destination == "USD"),
                    and_(ExchangeRate.origin == "USD", ExchangeRate.destination == "NIO"),
                )
            )
        )
        bank_gl = Accounts(
            entity="cacao",
            code=f"BANK-FX-{uuid4().hex[:8]}",
            name="Banco funcional",
            classification="asset",
            account_type="bank",
            currency="NIO",
            group=False,
            active=True,
            enabled=True,
        )
        bank = Bank(name=f"Banco FX {uuid4().hex[:8]}", is_active=True)
        database.session.add_all([bank_gl, bank])
        database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name="Cuenta en dólares",
            account_no=f"USD-{uuid4().hex[:8]}",
            currency="USD",
            gl_account_id=bank_gl.id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        if inverse_rate is not None and inverse_rate > 0:
            rate = database.session.execute(
                select(ExchangeRate).filter_by(origin="USD", destination="NIO", date=FECHA.replace(day=1))
            ).scalar_one_or_none()
            if rate is None:
                rate = ExchangeRate(origin="USD", destination="NIO", date=FECHA.replace(day=1), rate=inverse_rate)
                database.session.add(rate)
            else:
                rate.rate = inverse_rate
        elif inverse_rate is not None:
            # El CHECK del esquema impide persistir tasas no positivas (#2598);
            # se simula la lectura inválida para cubrir la omisión del candidato.
            from cacao_accounting.document_flow import currency_resolver

            def _tasa_invalida(*_args, **_kwargs):
                raise currency_resolver.InvalidConversionRateError("El tipo de cambio debe ser mayor que cero.")

            monkeypatch.setattr(currency_resolver, "resolve_conversion_rate", _tasa_invalida)
        gl_entry = GLEntry(
            posting_date=FECHA,
            company="cacao",
            ledger_id=book.id,
            account_id=bank_gl.id,
            debit=Decimal("360"),
            credit=Decimal("0"),
            debit_in_account_currency=Decimal("360"),
            account_currency="NIO",
            company_currency="NIO",
            exchange_rate=Decimal("1"),
            bank_account_id=bank_account.id,
            voucher_type="journal_entry",
            voucher_id=uuid4().hex,
        )
        transaction = BankTransaction(
            bank_account_id=bank_account.id,
            posting_date=FECHA,
            deposit=Decimal("10"),
            withdrawal=Decimal("0"),
        )
        database.session.add_all([gl_entry, transaction])
        database.session.commit()

        candidates = find_bank_reconciliation_candidates(
            transaction.id,
            days_tolerance=0,
            amount_tolerance=Decimal("0"),
        )

        gl_candidates = [candidate for candidate in candidates if candidate.reference_id == gl_entry.id]
        if inverse_rate and inverse_rate > 0:
            assert len(gl_candidates) == 1
            assert gl_candidates[0].amount == Decimal("10.00")
            assert gl_candidates[0].status == "exact"
        else:
            assert gl_candidates == []


def test_candidato_gl_convierte_desde_la_moneda_del_libro_activo(entorno_contable_aislado):
    """La valoración de la partida usa la moneda funcional persistida por libro."""
    with entorno_contable_aislado.app.app_context():
        for code, name in (("NIO", "Córdoba"), ("USD", "Dólar"), ("EUR", "Euro")):
            if database.session.execute(select(Currency.id).filter_by(code=code)).scalar_one_or_none() is None:
                database.session.add(Currency(code=code, name=name, decimals=2, active=True, default=False))
        database.session.flush()
        book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
        book.currency = "USD"
        rates_date = FECHA.replace(day=1)
        database.session.execute(
            delete(ExchangeRate).where(
                or_(
                    and_(ExchangeRate.origin == "USD", ExchangeRate.destination == "EUR"),
                    and_(ExchangeRate.origin == "EUR", ExchangeRate.destination == "USD"),
                    and_(ExchangeRate.origin == "NIO", ExchangeRate.destination == "EUR"),
                    and_(ExchangeRate.origin == "EUR", ExchangeRate.destination == "NIO"),
                )
            )
        )
        database.session.add_all(
            [
                ExchangeRate(origin="USD", destination="EUR", date=rates_date, rate=Decimal("0.9")),
                ExchangeRate(origin="NIO", destination="EUR", date=rates_date, rate=Decimal("0.8")),
            ]
        )
        bank_gl = Accounts(
            entity="cacao",
            code=f"BANK-BOOK-FX-{uuid4().hex[:8]}",
            name="Banco de libro USD",
            classification="asset",
            account_type="bank",
            currency="USD",
            group=False,
            active=True,
            enabled=True,
        )
        bank = Bank(name=f"Banco EUR {uuid4().hex[:8]}", is_active=True)
        database.session.add_all([bank_gl, bank])
        database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name="Cuenta EUR",
            account_no=f"EUR-{uuid4().hex[:8]}",
            currency="EUR",
            gl_account_id=bank_gl.id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        gl_entry = GLEntry(
            posting_date=FECHA,
            company="cacao",
            ledger_id=book.id,
            account_id=bank_gl.id,
            debit=Decimal("100"),
            credit=Decimal("0"),
            account_currency=None,
            company_currency="USD",
            bank_account_id=bank_account.id,
            voucher_type="journal_entry",
            voucher_id=uuid4().hex,
        )
        transaction = BankTransaction(
            bank_account_id=bank_account.id,
            posting_date=FECHA,
            deposit=Decimal("90"),
            withdrawal=Decimal("0"),
        )
        database.session.add_all([gl_entry, transaction])
        database.session.commit()

        candidates = find_bank_reconciliation_candidates(
            transaction.id,
            days_tolerance=0,
            amount_tolerance=Decimal("0"),
        )

        gl_candidates = [candidate for candidate in candidates if candidate.reference_id == gl_entry.id]
        assert len(gl_candidates) == 1
        assert gl_candidates[0].amount == Decimal("90.00")
        assert gl_candidates[0].status == "exact"

        actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
        with entorno_contable_aislado.app.test_request_context("/"):
            login_user(database.session.get(User, actor_id))
            reconcile_bank_items(
                BankReconciliationRequest(
                    company="cacao",
                    reconciliation_date=FECHA,
                    matches=[BankReconciliationMatch(transaction.id, "gl_entry", gl_entry.id, Decimal("90"))],
                ),
                actor_id=actor_id,
            )
            database.session.commit()

        reconciliation_item = database.session.execute(
            select(ReconciliationItem).filter_by(source_id=transaction.id)
        ).scalar_one()
        assert reconciliation_item.ledger_id == book.id
        assert reconciliation_item.exchange_rate == Decimal("0.9")


def test_destinos_reales_distintos_quedan_ambiguos(entorno_contable_aislado):
    """Dos pagos reales elegibles no producen conciliación automática."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        account, transaction, _ = _escenario()
        database.session.add(
            PaymentEntry(
                company="cacao",
                posting_date=date(2026, 5, 15),
                docstatus=1,
                payment_type="receive",
                bank_account_id=account.id,
                currency="NIO",
                received_amount=Decimal("102"),
            )
        )
        database.session.commit()
        result = auto_reconcile_bank_transaction(transaction.id)
        assert result.reconciled is False
        assert result.reason == "ambiguous"
        assert database.session.get(BankTransaction, transaction.id).is_reconciled is False
        assert (
            database.session.execute(database.select(ReconciliationItem).filter_by(source_id=transaction.id)).scalars().all()
            == []
        )


def test_saldo_cambiado_rechaza_candidato_obsoleto(entorno_contable_aislado):
    """La validación final rechaza un saldo consumido tras buscar candidatos."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        account, transaction, payment = _escenario()
        candidate = find_bank_reconciliation_candidates(transaction.id, days_tolerance=0, amount_tolerance=Decimal("2"))[0]
        other = BankTransaction(
            bank_account_id=account.id, posting_date=date(2026, 5, 15), deposit=Decimal("40"), withdrawal=Decimal("0")
        )
        database.session.add(other)
        database.session.flush()
        reconcile_bank_items(
            BankReconciliationRequest(
                company="cacao",
                reconciliation_date=date(2026, 5, 15),
                matches=[BankReconciliationMatch(other.id, "payment_entry", payment.id, Decimal("40"))],
            )
        )
        database.session.commit()
        with pytest.raises(BankReconciliationError, match="saldo pendiente"), database.session.begin_nested():
            reconcile_bank_items(
                BankReconciliationRequest(
                    company="cacao",
                    reconciliation_date=date(2026, 5, 15),
                    matches=[
                        BankReconciliationMatch(
                            transaction.id, candidate.reference_type, candidate.reference_id, candidate.amount
                        )
                    ],
                )
            )
        assert (
            database.session.execute(database.select(ReconciliationItem).filter_by(source_id=transaction.id)).scalars().all()
            == []
        )
        assert database.session.get(BankTransaction, transaction.id).is_reconciled is False
        assert database.session.get(BankTransaction, transaction.id).payment_entry_id is None
        assert auto_reconcile_bank_transaction(transaction.id).reason == "no_unique_exact_match"


def _escenario_reglas_disjuntas():
    """Crea dos reglas reales cuyos únicos exactos son pagos distintos (#1644)."""
    suffix = uuid4().hex[:8]
    bank = Bank(name=f"Banco Disjunto {suffix}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name=f"Cuenta Disjunta {suffix}",
        account_no=suffix,
        currency="NIO",
    )
    database.session.add(account)
    database.session.flush()
    transaction = BankTransaction(
        bank_account_id=account.id,
        posting_date=date(2026, 5, 15),
        deposit=Decimal("100"),
        withdrawal=Decimal("0"),
    )
    pago_cercano = PaymentEntry(
        company="cacao",
        posting_date=date(2026, 5, 15),
        docstatus=1,
        payment_type="receive",
        bank_account_id=account.id,
        currency="NIO",
        received_amount=Decimal("102"),
        reference_no=f"CERCANO-{suffix}",
    )
    pago_lejano = PaymentEntry(
        company="cacao",
        posting_date=date(2026, 5, 18),
        docstatus=1,
        payment_type="receive",
        bank_account_id=account.id,
        currency="NIO",
        received_amount=Decimal("100"),
        reference_no=f"LEJANO-{suffix}",
    )
    database.session.add_all([transaction, pago_cercano, pago_lejano])
    database.session.add_all(
        [
            BankMatchingRule(
                company="cacao",
                bank_account_id=account.id,
                name=f"Ventana estrecha {suffix}",
                days_tolerance=0,
                amount_tolerance=Decimal("5"),
                priority=1,
                is_active=True,
                auto_reconcile=True,
            ),
            BankMatchingRule(
                company="cacao",
                bank_account_id=account.id,
                name=f"Ventana amplia {suffix}",
                days_tolerance=5,
                amount_tolerance=Decimal("0"),
                priority=2,
                is_active=True,
                auto_reconcile=True,
            ),
        ]
    )
    database.session.commit()
    return account, transaction, pago_cercano, pago_lejano


def _ids_exactos(bank_transaction_id: str, *, days_tolerance: int, amount_tolerance: Decimal) -> set[str]:
    """Devuelve los destinos exactos que el motor real encuentra con esas tolerancias."""
    candidatos = find_bank_reconciliation_candidates(
        bank_transaction_id,
        days_tolerance=days_tolerance,
        amount_tolerance=amount_tolerance,
    )
    return {candidato.reference_id for candidato in candidatos if candidato.status == "exact"}


def test_reglas_reales_con_exactos_disjuntos_quedan_ambiguos(entorno_contable_aislado):
    """Cada regla ve un pago exacto distinto y el servicio no concilia ninguno."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        _, transaction, pago_cercano, pago_lejano = _escenario_reglas_disjuntas()

        assert _ids_exactos(transaction.id, days_tolerance=0, amount_tolerance=Decimal("5")) == {pago_cercano.id}
        assert _ids_exactos(transaction.id, days_tolerance=5, amount_tolerance=Decimal("0")) == {pago_lejano.id}

        reconciliation_ids_before = set(database.session.execute(database.select(Reconciliation.id)).scalars())
        resultado = auto_reconcile_bank_transaction(transaction.id)

        assert resultado.reconciled is False
        assert resultado.reason == "ambiguous"
        assert resultado.rule_id is None
        assert resultado.candidate_reference_id is None
        assert resultado.allocated_amount is None
        assert database.session.get(BankTransaction, transaction.id).is_reconciled is False
        assert database.session.get(BankTransaction, transaction.id).payment_entry_id is None
        assert (
            database.session.execute(database.select(ReconciliationItem).filter_by(source_id=transaction.id)).scalars().all()
            == []
        )
        assert set(database.session.execute(database.select(Reconciliation.id)).scalars()) == reconciliation_ids_before


def test_asignacion_real_no_crea_segundo_exacto_para_mismo_destino(entorno_contable_aislado):
    """Una conciliación real consume saldo y deja el candidato como parcial.

    Esto documenta por qué un cambio de saldo append-only no puede producir un
    segundo candidato ``exact`` con distinto importe para el mismo destino: el
    importe pendiente deja de coincidir con el importe del documento y el motor
    clasifica el candidato como ``partial``.
    """
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        account, transaction, payment = _escenario()

        primeros = find_bank_reconciliation_candidates(transaction.id, days_tolerance=0, amount_tolerance=Decimal("5"))
        assert len(primeros) == 1
        assert primeros[0].status == "exact"
        assert primeros[0].amount == Decimal("100")

        otra_transaccion = BankTransaction(
            bank_account_id=account.id,
            posting_date=date(2026, 5, 15),
            deposit=Decimal("40"),
            withdrawal=Decimal("0"),
        )
        database.session.add(otra_transaccion)
        database.session.flush()
        reconcile_bank_items(
            BankReconciliationRequest(
                company="cacao",
                reconciliation_date=date(2026, 5, 15),
                matches=[BankReconciliationMatch(otra_transaccion.id, "payment_entry", payment.id, Decimal("40"))],
            )
        )
        database.session.commit()

        segundos = find_bank_reconciliation_candidates(transaction.id, days_tolerance=0, amount_tolerance=Decimal("5"))
        assert len(segundos) == 1
        assert segundos[0].reference_id == payment.id
        assert segundos[0].status == "partial"
        assert segundos[0].amount == Decimal("62")
        assert (
            database.session.execute(database.select(ReconciliationItem).filter_by(source_id=transaction.id)).scalars().all()
            == []
        )


def test_cambio_de_importe_entre_reglas_no_concilia_mismo_destino(entorno_contable_aislado, monkeypatch):
    """Dos lecturas exactas con saldos distintos dejan el movimiento pendiente."""
    from cacao_accounting.bancos import statement_service

    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        _, transaction, pago = _escenario()
        real_find_candidates = statement_service.find_bank_reconciliation_candidates
        candidate_reads = []

        def find_candidates_with_changed_balance(*args, **kwargs):
            candidates = real_find_candidates(*args, **kwargs)
            candidate_reads.append(candidates)
            if len(candidate_reads) == 1:
                pago.received_amount = Decimal("98")
                database.session.commit()
            return candidates

        monkeypatch.setattr(statement_service, "find_bank_reconciliation_candidates", find_candidates_with_changed_balance)
        result = auto_reconcile_bank_transaction(transaction.id)

        assert [candidates[0].amount for candidates in candidate_reads] == [Decimal("100"), Decimal("98")]
        assert all(candidates[0].status == "exact" for candidates in candidate_reads)
        assert result.reconciled is False
        assert result.reason == "ambiguous"
        assert result.candidate_reference_id is None
        assert database.session.get(BankTransaction, transaction.id).is_reconciled is False
        assert database.session.get(BankTransaction, transaction.id).payment_entry_id is None
        assert (
            database.session.execute(database.select(ReconciliationItem).filter_by(source_id=transaction.id)).scalars().all()
            == []
        )


@pytest.mark.parametrize("alcance", ["inactiva", "otra_cuenta", "otra_compania"])
def test_reglas_fuera_de_alcance_no_habilitan_matching_automatico(entorno_contable_aislado, alcance):
    """Solo aplican reglas activas de la compañía y la cuenta de la transacción."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        account, transaction, _, _ = _escenario_reglas_disjuntas()

        if alcance == "inactiva":
            database.session.execute(
                database.update(BankMatchingRule)
                .filter_by(company="cacao", bank_account_id=account.id)
                .values(is_active=False)
            )
        elif alcance == "otra_cuenta":
            otra_cuenta = BankAccount(
                bank_id=account.bank_id,
                company="cacao",
                account_name=f"Otra cuenta {uuid4().hex[:8]}",
                account_no=uuid4().hex[:8],
                currency="NIO",
            )
            database.session.add(otra_cuenta)
            database.session.flush()
            database.session.execute(
                database.update(BankMatchingRule)
                .filter_by(company="cacao", bank_account_id=account.id)
                .values(bank_account_id=otra_cuenta.id)
            )
        else:
            otra_compania = f"O{uuid4().hex[:7]}"
            database.session.add(
                Entity(
                    code=otra_compania,
                    name=f"Otra {otra_compania}",
                    company_name=f"Otra {otra_compania} SA",
                    tax_id=f"TAX-{otra_compania}",
                    currency="NIO",
                    enabled=True,
                )
            )
            database.session.flush()
            database.session.execute(
                database.update(BankMatchingRule)
                .filter_by(company="cacao", bank_account_id=account.id)
                .values(company=otra_compania)
            )
        database.session.commit()

        resultado = auto_reconcile_bank_transaction(transaction.id)
        assert resultado.reconciled is False
        assert resultado.reason == "no_active_rule"
        assert database.session.get(BankTransaction, transaction.id).is_reconciled is False
        assert database.session.get(BankTransaction, transaction.id).payment_entry_id is None
        assert (
            database.session.execute(database.select(ReconciliationItem).filter_by(source_id=transaction.id)).scalars().all()
            == []
        )


def test_movimiento_parcialmente_conciliado_limita_el_candidato_al_saldo(entorno_contable_aislado):
    """Un candidato no puede ofrecer más que el saldo bancario pendiente."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        _, transaction, payment = _escenario()
        reconciliation = Reconciliation(company="cacao", recon_date=date(2026, 5, 15), recon_type="bank")
        database.session.add(reconciliation)
        database.session.flush()
        database.session.add(
            ReconciliationItem(
                reconciliation_id=reconciliation.id,
                reference_type="payment_entry",
                reference_id="documento-previo",
                source_type="bank_transaction",
                source_id=transaction.id,
                target_type="payment_entry",
                target_id="documento-previo",
                amount=Decimal("60"),
                allocated_amount=Decimal("60"),
                status="reconciled",
                currency="NIO",
            )
        )
        database.session.commit()

        candidates = find_bank_reconciliation_candidates(transaction.id, days_tolerance=0, amount_tolerance=Decimal("0"))

        assert len(candidates) == 1
        assert candidates[0].reference_id == payment.id
        assert candidates[0].amount == Decimal("40")
        assert candidates[0].status == "partial"

        result = auto_reconcile_bank_transaction(transaction.id)
        assert result.reconciled is False
        assert result.reason == "no_unique_exact_match"


def test_reconciliacion_prioriza_ultima_referencia_externa(entorno_contable_aislado):
    """La referencia vigente distingue pagos con mismo importe y fecha."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        bank, account, transaction = _crear_transaccion_con_referencia_externa()
        payment_a = _crear_pago_candidato(account.id, "A")
        payment_b = _crear_pago_candidato(account.id, "B")
        database.session.add_all(
            [
                PaymentExternalReference(payment_id=payment_a.id, version=1, external_reference="REF-A"),
                PaymentExternalReference(payment_id=payment_b.id, version=1, external_reference="REF-ANTERIOR"),
                PaymentExternalReference(payment_id=payment_b.id, version=2, external_reference="REF-B"),
            ]
        )
        database.session.commit()

        candidates = find_bank_reconciliation_candidates(transaction.id, days_tolerance=0, amount_tolerance=Decimal("0"))
        scores = {candidate.reference_id: candidate.score for candidate in candidates}

        assert bank.id == account.bank_id
        assert scores == {payment_a.id: 85, payment_b.id: 100}
        assert {candidate.status for candidate in candidates} == {"exact"}


def _crear_transaccion_con_referencia_externa():
    """Crea una cuenta y un movimiento con referencia de extracto."""
    suffix = uuid4().hex[:8]
    bank = Bank(name=f"Banco externo {suffix}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name=f"Cuenta externa {suffix}",
        account_no=suffix,
        currency="NIO",
    )
    database.session.add(account)
    database.session.flush()
    transaction = BankTransaction(
        bank_account_id=account.id,
        posting_date=FECHA,
        deposit=Decimal("100"),
        withdrawal=Decimal("0"),
        reference_number="REF-B",
    )
    database.session.add(transaction)
    database.session.flush()
    return bank, account, transaction


def _crear_pago_candidato(bank_account_id: str, suffix: str) -> PaymentEntry:
    """Crea un pago recibido que coincide por fecha, cuenta y monto."""
    payment = PaymentEntry(
        company="cacao",
        posting_date=FECHA,
        docstatus=1,
        payment_type="receive",
        bank_account_id=bank_account_id,
        currency="NIO",
        received_amount=Decimal("100"),
        reference_no=f"INTERNAL-{suffix}",
    )
    database.session.add(payment)
    database.session.flush()
    return payment
