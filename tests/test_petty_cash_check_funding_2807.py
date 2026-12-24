# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2807 (CC-030): fondeo de caja chica mediante cheque o transferencia."""

from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.bancos.reconciliation_service import (
    BankReconciliationMatch,
    BankReconciliationRequest,
    find_bank_reconciliation_candidates,
    pending_bank_book_items,
    reconcile_bank_items,
)
from cacao_accounting.bancos.services import petty_cash_ledger_balance
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Bank,
    BankAccount,
    BankAccountNumberingConfig,
    BankTransaction,
    Book,
    ExternalCounter,
    ExternalNumberUsage,
    GLEntry,
    Modules,
    PaymentEntry,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashReplenishment,
    ReconciliationItem,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter

FECHA = date(2026, 5, 15)


def _client(env, user_id: str | None = None):
    """Cliente autenticado como administrador o como el usuario indicado."""
    client = env.app.test_client()
    with env.app.app_context():
        actor = (
            database.session.get(User, user_id)
            if user_id
            else database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        )
        actor_id = str(actor.id)
        auth_version = actor.auth_version
    with client.session_transaction() as session:
        session["_user_id"] = actor_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


def _ensure_today_period() -> None:
    """Garantiza un período abierto para la fecha operativa de la ruta HTTP."""
    today = date.today()
    existing = database.session.execute(
        select(database.func.count(AccountingPeriod.id)).where(
            AccountingPeriod.entity == "cacao",
            AccountingPeriod.start <= today,
            AccountingPeriod.end >= today,
        )
    ).scalar()
    if existing:
        return
    database.session.add(
        AccountingPeriod(
            id=f"P-{uuid4().hex[:8]}",
            entity="cacao",
            fiscal_year_id="FY2026",
            name="Período operativo de prueba",
            start=date(today.year, today.month, 1),
            end=date(today.year, today.month, calendar.monthrange(today.year, today.month)[1]),
            enabled=True,
            is_closed=False,
        )
    )


def _escenario(
    env,
    *,
    float_amount: Decimal = Decimal("1000"),
    active: bool = False,
    ledger_amount: Decimal | None = None,
    configure_debit_note: bool = False,
    set_default_counter: bool = True,
) -> dict[str, str]:
    """Fondo, cuenta bancaria y chequera activos para las pruebas de fondeo."""
    suffix = uuid4().hex[:6].upper()
    with env.app.app_context():
        bank_gl_id = str(database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one().id)
        _ensure_today_period()
        fund_gl = Accounts(
            entity="cacao",
            code=f"PC-2807-{suffix}",
            name=f"Caja chica {suffix}",
            classification="asset",
            account_type="petty_cash",
            currency="NIO",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(fund_gl)
        database.session.flush()
        fund = PettyCashAccount(
            company="cacao",
            account_id=fund_gl.id,
            name=f"Fondo cheque {suffix}",
            currency="NIO",
            float_amount=float_amount,
            is_active=active,
        )
        database.session.add(fund)
        bank = Bank(name=f"Banco cheque {suffix}", is_active=True)
        counter = ExternalCounter(
            company="cacao",
            name=f"Chequera {suffix}",
            counter_type="checkbook",
            prefix=f"CHQ-{suffix}-",
            last_used=0,
            padding=4,
            is_active=True,
            naming_series_id=None,
        )
        database.session.add_all([bank, counter])
        database.session.flush()
        bank_account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_kind="bank",
            account_name=f"Cuenta cheque {suffix}",
            account_no=f"CTA-2807-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl_id,
            default_external_counter_id=counter.id if set_default_counter else None,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        if configure_debit_note:
            database.session.add(
                BankAccountNumberingConfig(
                    bank_account_id=bank_account.id,
                    payment_type="debit_note",
                    naming_series_id=None,
                    use_external_counter=True,
                    external_counter_id=counter.id,
                )
            )
        if ledger_amount is not None and ledger_amount > 0:
            book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
            database.session.add(
                GLEntry(
                    company="cacao",
                    ledger_id=book_id,
                    account_id=fund_gl.id,
                    posting_date=FECHA,
                    debit=ledger_amount,
                    credit=Decimal("0"),
                    debit_in_account_currency=ledger_amount,
                    credit_in_account_currency=Decimal("0"),
                    account_currency="NIO",
                    company_currency="NIO",
                    voucher_type="journal_entry",
                    voucher_id=f"OPEN-2807-{suffix}",
                )
            )
        database.session.commit()
        return {
            "fund": fund.id,
            "fund_gl": fund_gl.id,
            "bank": bank_account.id,
            "bank_gl": bank_gl_id,
            "counter": counter.id,
            "prefix": f"CHQ-{suffix}-",
            "suffix": suffix,
        }


def _create_and_approve(env, ids: dict[str, str], client, *, transaction_type: str = "opening", expense_ids=()):
    """Crea una solicitud por la UI, la solicita y la aprueba."""
    data = {
        "company": "cacao",
        "petty_cash_id": ids["fund"],
        "transaction_type": transaction_type,
        "request_date": FECHA.isoformat(),
    }
    if expense_ids:
        data["expense_ids"] = list(expense_ids)
    response = client.post("/cash_management/petty-cash-replenishment/new", data=data)
    assert response.status_code == 302, response.get_data(as_text=True)
    with env.app.app_context():
        replenishment = database.session.execute(
            select(PettyCashReplenishment).filter_by(petty_cash_id=ids["fund"])
        ).scalar_one()
        replenishment_id = str(replenishment.id)
    assert (
        client.post(
            f"/cash_management/petty-cash-replenishment/{replenishment_id}/status",
            data={"status": "solicitado"},
        ).status_code
        == 302
    )
    assert (
        client.post(
            f"/cash_management/petty-cash-replenishment/{replenishment_id}/status",
            data={"status": "aprobado"},
        ).status_code
        == 302
    )
    return replenishment_id


def _gl_balance(account_id: str) -> Decimal:
    """Saldo deudor de una cuenta en el libro primario."""
    book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
    entries = (
        database.session.execute(select(GLEntry).where(GLEntry.account_id == account_id, GLEntry.ledger_id == book_id))
        .scalars()
        .all()
    )
    return sum((entry.debit - entry.credit for entry in entries), Decimal("0"))


def test_apertura_con_cheque_usa_chequera_y_queda_pendiente_de_conciliar(entorno_contable_aislado):
    """Un cheque de 1.000 constituye el fondo una vez y se concilia con el extracto."""
    env = entorno_contable_aislado
    client = _client(env)
    with env.app.app_context():
        ids = _escenario(env, set_default_counter=True, configure_debit_note=False)

    replenishment_id = _create_and_approve(env, ids, client)
    list_response = client.get("/cash_management/petty-cash-replenishment/list")
    assert list_response.status_code == 200
    html = list_response.get_data(as_text=True)
    assert 'name="mode_of_payment"' in html
    assert 'value="transferencia"' in html and 'value="cheque"' in html
    assert 'name="external_counter_id"' in html
    assert 'name="external_number"' in html
    assert ids["bank"] in html and f"Chequera {ids['suffix']}" in html

    check_number = f"{ids['prefix']}0001"
    response = client.post(
        f"/cash_management/petty-cash-replenishment/{replenishment_id}/replenish",
        data={
            "bank_account_id": ids["bank"],
            "mode_of_payment": "cheque",
            "external_counter_id": ids["counter"],
            "external_number": check_number,
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Apertura registrada mediante movimiento bancario." in response.get_data(as_text=True)

    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None
        assert replenishment.status == "abierto"
        assert replenishment.bank_account_id == ids["bank"]
        payment = database.session.get(PaymentEntry, replenishment.bank_debit_note_id)
        assert payment is not None
        assert payment.payment_type == "debit_note"
        assert payment.mode_of_payment == "check"
        assert payment.external_counter_id == ids["counter"]
        assert payment.external_number == check_number
        assert payment.paid_to_account_id == ids["fund_gl"]
        assert payment.docstatus == 1
        assert payment.reference_no == replenishment.document_no
        fund = database.session.get(PettyCashAccount, ids["fund"])
        assert fund is not None and fund.is_active is True
        assert petty_cash_ledger_balance(fund) == Decimal("1000")
        assert _gl_balance(ids["fund_gl"]) == Decimal("1000")
        assert _gl_balance(ids["bank_gl"]) == Decimal("-1000")
        primary_book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
        fund_entries = (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.account_id == ids["fund_gl"],
                    GLEntry.ledger_id == primary_book_id,
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == payment.id,
                )
            )
            .scalars()
            .all()
        )
        assert len(fund_entries) == 1
        assert fund_entries[0].debit == Decimal("1000")
        assert fund_entries[0].credit == Decimal("0")
        counter = database.session.get(ExternalCounter, ids["counter"])
        assert counter is not None and counter.last_used == 1
        assert (
            database.session.execute(
                select(ExternalNumberUsage).filter_by(external_counter_id=ids["counter"], external_number=check_number)
            ).scalar_one_or_none()
            is not None
        )
        pending = pending_bank_book_items("cacao", bank_account_id=ids["bank"])
        assert any(
            item.item_type == "payment_entry" and item.reference == payment.document_no and item.amount == Decimal("1000")
            for item in pending
        )
        assert (
            database.session.execute(
                select(ReconciliationItem).where(
                    ReconciliationItem.target_type == "payment_entry",
                    ReconciliationItem.target_id == payment.id,
                )
            ).scalar_one_or_none()
            is None
        )
        payment_id = payment.id
        payment_date = payment.posting_date

    # Importa el extracto por la vía real y concilia el cheque con el retiro.
    with env.app.app_context():
        adapter = BankStatementAdapter()
        document = adapter.build_document(
            [
                {
                    "bank_account_id": ids["bank"],
                    "posting_date": payment_date,
                    "reference_number": "RET-CC030-0001",
                    "description": "Cobro del cheque de apertura",
                    "withdrawal": Decimal("1000"),
                }
            ],
            {"company_id": "cacao", "import_fingerprint": f"cc030-{uuid4().hex}"},
        )
        adapter.persist_document(document)
        database.session.commit()
        transaction = database.session.execute(select(BankTransaction).filter_by(bank_account_id=ids["bank"])).scalar_one()
        candidates = find_bank_reconciliation_candidates(transaction.id, days_tolerance=0, amount_tolerance=Decimal("0"))
        assert [candidate.reference_id for candidate in candidates if candidate.reference_type == "payment_entry"] == [
            payment_id
        ]
        transaction_id = transaction.id
        admin_id = str(database.session.execute(select(User).filter_by(user="admin")).scalar_one().id)

    with env.app.test_request_context("/"):
        from flask_login import login_user

        with env.app.app_context():
            login_user(database.session.get(User, admin_id))
            reconcile_bank_items(
                BankReconciliationRequest(
                    company="cacao",
                    reconciliation_date=payment_date,
                    matches=[BankReconciliationMatch(transaction_id, "payment_entry", payment_id, Decimal("1000"))],
                ),
                actor_id=admin_id,
            )
            database.session.commit()

    with env.app.app_context():
        transaction = database.session.get(BankTransaction, transaction_id)
        assert transaction is not None
        assert transaction.is_reconciled is True
        assert transaction.payment_entry_id == payment_id
        item = database.session.execute(
            select(ReconciliationItem).filter_by(target_type="payment_entry", target_id=payment_id)
        ).scalar_one()
        assert item.amount == Decimal("1000")
        assert item.allocated_amount == Decimal("1000")
        assert item.status == "reconciled"


def test_apertura_con_transferencia_conserva_flujo_existente(entorno_contable_aislado):
    """Sin medio de pago explícito se conserva la transferencia y no consume chequera."""
    env = entorno_contable_aislado
    client = _client(env)
    with env.app.app_context():
        ids = _escenario(env, set_default_counter=True)

    replenishment_id = _create_and_approve(env, ids, client)
    response = client.post(
        f"/cash_management/petty-cash-replenishment/{replenishment_id}/replenish",
        data={"bank_account_id": ids["bank"]},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Apertura registrada mediante movimiento bancario." in response.get_data(as_text=True)

    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None and replenishment.status == "abierto"
        payment = database.session.get(PaymentEntry, replenishment.bank_debit_note_id)
        assert payment is not None
        assert payment.mode_of_payment == "transferencia"
        assert payment.external_counter_id is None
        assert payment.external_number is None
        counter = database.session.get(ExternalCounter, ids["counter"])
        assert counter is not None and counter.last_used == 0
        assert _gl_balance(ids["fund_gl"]) == Decimal("1000")
        assert _gl_balance(ids["bank_gl"]) == Decimal("-1000")


def test_reposicion_con_cheque_usa_configuracion_y_credita_fondo(entorno_contable_aislado):
    """Una reposición por cheque usa la chequera configurada y restituye el fondo."""
    env = entorno_contable_aislado
    client = _client(env)
    with env.app.app_context():
        ids = _escenario(
            env,
            active=True,
            float_amount=Decimal("500"),
            ledger_amount=Decimal("400"),
            configure_debit_note=True,
            set_default_counter=False,
        )
        expense = PettyCashExpense(
            company="cacao",
            petty_cash_id=ids["fund"],
            posting_date=FECHA,
            concept="Gasto para reponer",
            expense_account_code="5201",
            amount=Decimal("100"),
            transaction_currency="NIO",
            docstatus=1,
        )
        database.session.add(expense)
        database.session.commit()
        expense_id = expense.id

    replenishment_id = _create_and_approve(env, ids, client, transaction_type="replenishment", expense_ids=[expense_id])
    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None
        assert replenishment.amount == Decimal("100.00000000")

    response = client.post(
        f"/cash_management/petty-cash-replenishment/{replenishment_id}/replenish",
        data={
            "bank_account_id": ids["bank"],
            "mode_of_payment": "check",
            "external_counter_id": ids["counter"],
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Caja chica repuesta mediante Nota de Débito bancaria." in response.get_data(as_text=True)

    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None and replenishment.status == "reembolsado"
        payment = database.session.get(PaymentEntry, replenishment.bank_debit_note_id)
        assert payment is not None
        assert payment.payment_type == "debit_note"
        assert payment.mode_of_payment == "check"
        assert payment.external_counter_id == ids["counter"]
        assert payment.external_number == f"{ids['prefix']}0001"
        fund = database.session.get(PettyCashAccount, ids["fund"])
        assert fund is not None
        assert petty_cash_ledger_balance(fund) == Decimal("500")
        assert _gl_balance(ids["fund_gl"]) == Decimal("500")
        assert _gl_balance(ids["bank_gl"]) == Decimal("-100")


def test_errores_de_chequera_y_numero_de_cheque_no_dejan_operacion_parcial(entorno_contable_aislado):
    """Chequera inexistente, prefijo incorrecto o número duplicado no crean pago ni GL."""
    env = entorno_contable_aislado
    client = _client(env)
    with env.app.app_context():
        ids = _escenario(env, active=False)
        existing_number = f"{ids['prefix']}0001"
        database.session.add(
            ExternalNumberUsage(
                external_counter_id=ids["counter"],
                external_number=existing_number,
                entity_type="bank_payment",
                entity_id="DOC-PREVIO",
                sequence_value=1,
            )
        )
        database.session.commit()

    replenishment_id = _create_and_approve(env, ids, client)
    with env.app.app_context():
        initial_payments = database.session.query(PaymentEntry).count()
        initial_gl = database.session.query(GLEntry).count()
        initial_usages = database.session.query(ExternalNumberUsage).count()

    invalid_cases = [
        {
            "mode_of_payment": "cheque",
            "external_counter_id": "CHEQUERA-INEXISTENTE",
            "external_number": f"{ids['prefix']}0002",
        },
        {"mode_of_payment": "cheque", "external_counter_id": ids["counter"], "external_number": "PREFIJO-INCORRECTO-0002"},
        {"mode_of_payment": "cheque", "external_counter_id": ids["counter"], "external_number": existing_number},
    ]
    for case in invalid_cases:
        response = client.post(
            f"/cash_management/petty-cash-replenishment/{replenishment_id}/replenish",
            data={"bank_account_id": ids["bank"], **case},
            follow_redirects=True,
        )
        assert response.status_code == 200
        with env.app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
            assert replenishment is not None
            assert replenishment.status == "aprobado"
            assert replenishment.bank_debit_note_id is None
            assert replenishment.bank_account_id is None
            fund = database.session.get(PettyCashAccount, ids["fund"])
            assert fund is not None and fund.is_active is False
            assert petty_cash_ledger_balance(fund) == Decimal("0")
            assert database.session.query(PaymentEntry).count() == initial_payments
            assert database.session.query(GLEntry).count() == initial_gl
            assert database.session.query(ExternalNumberUsage).count() == initial_usages
            counter = database.session.get(ExternalCounter, ids["counter"])
            assert counter is not None and counter.last_used == 0


def test_usuario_sin_permiso_de_edicion_no_puede_fondear_caja_chica(entorno_contable_aislado):
    """La ruta de desembolso aplica la autorización existente antes de crear el pago."""
    env = entorno_contable_aislado
    with env.app.app_context():
        ids = _escenario(env, active=True)
        cash_module = database.session.execute(select(Modules).filter_by(module="cash")).scalar_one()
        suffix = uuid4().hex[:6]
        user = User(
            id=f"lector-{suffix}",
            user=f"lector-{suffix}",
            name="Lector de caja",
            password=b"unused",
            active=True,
            classification="user",
            company="cacao",
        )
        role = Roles(name=f"lector-caja-{suffix}", note="Solo lectura")
        database.session.add_all([user, role])
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(rol_id=role.id, module_id=cash_module.id, access=True, view=True),
                RolesUser(user_id=user.id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=user.id, company_code="cacao"),
            ]
        )
        replenishment = PettyCashReplenishment(
            company="cacao",
            petty_cash_id=ids["fund"],
            transaction_type="opening",
            request_date=FECHA,
            posting_date=FECHA,
            amount=Decimal("1000"),
            transaction_currency="NIO",
            status="aprobado",
            docstatus=1,
        )
        database.session.add(replenishment)
        database.session.commit()
        reader_id = user.id
        replenishment_id = replenishment.id

    reader_client = _client(env, reader_id)
    response = reader_client.post(
        f"/cash_management/petty-cash-replenishment/{replenishment_id}/replenish",
        data={
            "bank_account_id": ids["bank"],
            "mode_of_payment": "cheque",
            "external_counter_id": ids["counter"],
        },
    )
    assert response.status_code == 403
    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None
        assert replenishment.status == "aprobado"
        assert replenishment.bank_debit_note_id is None
        assert database.session.query(PaymentEntry).count() == 0
        assert database.session.query(GLEntry).count() == 0
        counter = database.session.get(ExternalCounter, ids["counter"])
        assert counter is not None and counter.last_used == 0
