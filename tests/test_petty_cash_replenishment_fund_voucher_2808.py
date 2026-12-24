# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2808 (CC-071): la reposición no suma los vales abiertos al fondo."""

from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.bancos.services import (
    PettyCashExpenseDetails,
    create_petty_cash_expense,
    create_petty_cash_reconciliation,
    petty_cash_ledger_balance,
    petty_cash_open_vouchers_total,
    petty_cash_pending_replenishment_total,
    reconcile_petty_cash,
)
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Bank,
    BankAccount,
    Book,
    CostCenter,
    GLEntry,
    PaymentEntry,
    PettyCashAccount,
    PettyCashReconciliation,
    PettyCashReplenishment,
    PettyCashVoucher,
    User,
    database,
)

FECHA = date(2026, 5, 15)
CORTE = date(2026, 5, 31)
FECHA_SIGUIENTE = date(2026, 6, 1)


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


def _ensure_period(period_id: str, start: date, end: date) -> None:
    """Crea un período abierto del año fiscal FY2026 si no existe."""
    if database.session.get(AccountingPeriod, period_id) is not None:
        return
    database.session.add(
        AccountingPeriod(
            id=period_id,
            entity="cacao",
            fiscal_year_id="FY2026",
            name=f"Período {period_id}",
            start=start,
            end=end,
            enabled=True,
            is_closed=False,
        )
    )


def _crear_fondo(
    env,
    *,
    authorized: Decimal,
    initial_cash: Decimal,
    expense_amounts: tuple[Decimal, ...] = (),
    voucher_amount: Decimal = Decimal("0"),
) -> dict[str, object]:
    """Crea fondo con saldo GL inicial, gastos contabilizados y vale opcional."""
    suffix = uuid4().hex[:6].upper()
    with env.app.app_context():
        today = date.today()
        _ensure_period(
            f"P-{today.year}-{today.month:02d}",
            date(today.year, today.month, 1),
            date(today.year, today.month, calendar.monthrange(today.year, today.month)[1]),
        )
        bank_gl_id = str(database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one().id)
        admin_id = str(database.session.execute(select(User).filter_by(user="admin")).scalar_one().id)
        fund_gl = Accounts(
            entity="cacao",
            code=f"PC-2808-{suffix}",
            name=f"Caja chica {suffix}",
            classification="asset",
            account_type="petty_cash",
            currency="NIO",
            group=False,
            active=True,
            enabled=True,
        )
        cost_center = CostCenter(
            entity="cacao",
            code=f"CC{suffix}",
            name=f"Centro {suffix}",
            active=True,
            enabled=True,
        )
        database.session.add_all([fund_gl, cost_center])
        database.session.flush()
        fund = PettyCashAccount(
            company="cacao",
            account_id=fund_gl.id,
            name=f"Fondo 2808 {suffix}",
            currency="NIO",
            float_amount=authorized,
            is_default=False,
            is_active=True,
        )
        database.session.add(fund)
        database.session.flush()
        book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
        database.session.add(
            GLEntry(
                company="cacao",
                ledger_id=book_id,
                account_id=fund_gl.id,
                posting_date=FECHA,
                debit=initial_cash,
                credit=Decimal("0"),
                debit_in_account_currency=initial_cash,
                credit_in_account_currency=Decimal("0"),
                account_currency="NIO",
                company_currency="NIO",
                voucher_type="journal_entry",
                voucher_id=f"INICIAL-2808-{suffix}",
            )
        )
        bank = Bank(name=f"Banco 2808 {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_kind="bank",
            account_name=f"Cuenta 2808 {suffix}",
            account_no=f"CTA-2808-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl_id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        fund_id = fund.id
        fund_gl_id = fund_gl.id
        cost_center_code = cost_center.code
        bank_account_id = bank_account.id
        database.session.commit()

    expense_ids: list[str] = []
    for index, amount in enumerate(expense_amounts):
        with env.app.app_context():
            expense = create_petty_cash_expense(
                company="cacao",
                petty_cash_id=fund_id,
                expense_account_code="5201",
                concept=f"Gasto directo {suffix} {index + 1}",
                amount=amount,
                cost_center_code=cost_center_code,
                details=PettyCashExpenseDetails(posted_date=FECHA, actor_id=admin_id),
            )
            expense_ids.append(expense.id)

    voucher_id = None
    if voucher_amount > 0:
        with env.app.app_context():
            voucher = PettyCashVoucher(
                company="cacao",
                petty_cash_id=fund_id,
                voucher_no=f"VALE-2808-{suffix}",
                voucher_status="entregado",
                docstatus=1,
                concept="Vale entregado pendiente",
                amount=voucher_amount,
                posting_date=FECHA,
                delivered_on=FECHA,
                delivered_to="Custodio de prueba",
                transaction_currency="NIO",
            )
            database.session.add(voucher)
            database.session.commit()
            voucher_id = voucher.id

    return {
        "fund": fund_id,
        "fund_gl": fund_gl_id,
        "bank": bank_account_id,
        "bank_gl": bank_gl_id,
        "expense": expense_ids[0] if expense_ids else None,
        "voucher": voucher_id,
        "cost_center": cost_center_code,
        "admin": admin_id,
    }


def _crear_solicitud_por_ui(
    env,
    client,
    ids: dict[str, object],
    *,
    expense_ids: list[str] | None = None,
    transaction_type: str = "replenishment",
) -> str:
    """Crea una solicitud por la ruta real y devuelve su id."""
    data: dict[str, object] = {
        "company": "cacao",
        "petty_cash_id": ids["fund"],
        "transaction_type": transaction_type,
        "request_date": FECHA.isoformat(),
    }
    if expense_ids:
        data["expense_ids"] = expense_ids
    response = client.post("/cash_management/petty-cash-replenishment/new", data=data)
    assert response.status_code == 302, response.get_data(as_text=True)
    with env.app.app_context():
        replenishment = database.session.execute(
            select(PettyCashReplenishment).filter_by(petty_cash_id=ids["fund"])
        ).scalar_one()
        return str(replenishment.id)


def _aprobar_por_ui(env, client, replenishment_id: str) -> None:
    """Solicita y aprueba una reposición con las rutas existentes."""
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


def test_reposicion_con_vale_abierto_no_reponer_el_vale(entorno_contable_aislado):
    """Fondo 500, gasto 100 y vale abierto 50: la reposición es 100, no 150."""
    env = entorno_contable_aislado
    client = _client(env)
    with env.app.app_context():
        ids = _crear_fondo(
            env,
            authorized=Decimal("500"),
            initial_cash=Decimal("500"),
            expense_amounts=(Decimal("100"),),
            voucher_amount=Decimal("50"),
        )
        fund = database.session.get(PettyCashAccount, ids["fund"])
        assert fund is not None
        assert petty_cash_ledger_balance(fund) == Decimal("400")
        assert petty_cash_open_vouchers_total(fund) == Decimal("50")
        assert petty_cash_pending_replenishment_total(fund) == Decimal("100")

    get_response = client.get(
        f"/cash_management/petty-cash-replenishment/new?petty_cash_id={ids['fund']}&transaction_type=replenishment"
    )
    assert get_response.status_code == 200
    assert "Gasto directo" in get_response.get_data(as_text=True)

    replenishment_id = _crear_solicitud_por_ui(env, client, ids, expense_ids=[str(ids["expense"])])
    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None
        assert replenishment.amount == Decimal("100.00000000")
        assert replenishment.transaction_type == "replenishment"
        assert replenishment.status == "borrador"
        assert database.session.query(PaymentEntry).count() == 0
        fund = database.session.get(PettyCashAccount, ids["fund"])
        assert fund is not None and petty_cash_ledger_balance(fund) == Decimal("400")

    _aprobar_por_ui(env, client, replenishment_id)
    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None
        assert replenishment.status == "aprobado"
        assert replenishment.amount == Decimal("100.00000000")
        assert database.session.query(PaymentEntry).count() == 0

    response = client.post(
        f"/cash_management/petty-cash-replenishment/{replenishment_id}/replenish",
        data={"bank_account_id": ids["bank"]},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Caja chica repuesta mediante Nota de Débito bancaria." in response.get_data(as_text=True)

    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None
        assert replenishment.status == "reembolsado"
        payment = database.session.get(PaymentEntry, replenishment.bank_debit_note_id)
        assert payment is not None
        assert payment.payment_type == "debit_note"
        assert payment.paid_amount == Decimal("100")
        assert payment.paid_to_account_id == ids["fund_gl"]
        fund = database.session.get(PettyCashAccount, ids["fund"])
        assert fund is not None
        assert petty_cash_ledger_balance(fund) == Decimal("500")
        assert petty_cash_open_vouchers_total(fund) == Decimal("50")
        assert petty_cash_ledger_balance(fund) - petty_cash_open_vouchers_total(fund) == Decimal("450")


def test_reposicion_sin_vale_abierto_restituye_el_fondo_autorizado(entorno_contable_aislado):
    """Fondo 500 y gasto 100 sin vale: la reposición de 100 deja 500 disponibles."""
    env = entorno_contable_aislado
    client = _client(env)
    with env.app.app_context():
        ids = _crear_fondo(
            env,
            authorized=Decimal("500"),
            initial_cash=Decimal("500"),
            expense_amounts=(Decimal("100"),),
        )

    replenishment_id = _crear_solicitud_por_ui(env, client, ids, expense_ids=[str(ids["expense"])])
    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None
        assert replenishment.amount == Decimal("100.00000000")

    _aprobar_por_ui(env, client, replenishment_id)
    response = client.post(
        f"/cash_management/petty-cash-replenishment/{replenishment_id}/replenish",
        data={"bank_account_id": ids["bank"]},
        follow_redirects=True,
    )
    assert response.status_code == 200
    with env.app.app_context():
        replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
        assert replenishment is not None and replenishment.status == "reembolsado"
        payment = database.session.get(PaymentEntry, replenishment.bank_debit_note_id)
        assert payment is not None and payment.paid_amount == Decimal("100")
        fund = database.session.get(PettyCashAccount, ids["fund"])
        assert fund is not None
        assert petty_cash_ledger_balance(fund) == Decimal("500")
        assert petty_cash_open_vouchers_total(fund) == Decimal("0")


def test_incremento_real_del_fondo_no_confunde_vale_abierto_con_deficit(entorno_contable_aislado):
    """Fondo 500→800 con vale abierto de 50 solicita 300, no 350."""
    env = entorno_contable_aislado
    client = _client(env)
    for voucher_amount in (Decimal("0"), Decimal("50")):
        with env.app.app_context():
            ids = _crear_fondo(
                env,
                authorized=Decimal("800"),
                initial_cash=Decimal("500"),
                voucher_amount=voucher_amount,
            )
        replenishment_id = _crear_solicitud_por_ui(env, client, ids)
        with env.app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, replenishment_id)
            assert replenishment is not None
            assert replenishment.amount == Decimal("300.00000000")
            fund = database.session.get(PettyCashAccount, ids["fund"])
            assert fund is not None
            assert petty_cash_open_vouchers_total(fund) == voucher_amount
            assert petty_cash_pending_replenishment_total(fund) == Decimal("0")


def test_liquidar_vale_en_periodo_siguiente_conserva_arqueo_anterior(entorno_contable_aislado):
    """El arqueo al corte 2026-05-31 permanece idéntico tras liquidar el vale en junio."""
    env = entorno_contable_aislado
    with env.app.app_context():
        ids = _crear_fondo(
            env,
            authorized=Decimal("500"),
            initial_cash=Decimal("500"),
            expense_amounts=(Decimal("100"),),
            voucher_amount=Decimal("50"),
        )
        reconciliation = create_petty_cash_reconciliation(
            company="cacao",
            petty_cash_id=str(ids["fund"]),
            reconciliation_date=CORTE,
            counted_cash=Decimal("350"),
        )
        confirmed = reconcile_petty_cash(reconciliation, actor_id=str(ids["admin"]))
        assert confirmed.ledger_balance == Decimal("400")
        assert confirmed.open_vouchers == Decimal("50")
        assert confirmed.expected_cash == Decimal("350")
        assert confirmed.difference == Decimal("0")
        assert confirmed.status == "conciliado"
        snapshot = (
            confirmed.document_no,
            confirmed.ledger_balance,
            confirmed.open_vouchers,
            confirmed.expected_cash,
            confirmed.counted_cash,
            confirmed.explained_amount,
            confirmed.difference,
            confirmed.status,
            confirmed.docstatus,
            confirmed.modified,
        )
        reconciliation_id = confirmed.id

        _ensure_period("P-2026-06", FECHA_SIGUIENTE, date(2026, 6, 30))
        database.session.commit()
        expense = create_petty_cash_expense(
            company="cacao",
            petty_cash_id=str(ids["fund"]),
            expense_account_code="5201",
            concept="Liquidación del vale en junio",
            amount=Decimal("50"),
            cost_center_code=str(ids["cost_center"]),
            details=PettyCashExpenseDetails(
                posted_date=FECHA_SIGUIENTE,
                actor_id=str(ids["admin"]),
                voucher_id=str(ids["voucher"]),
                beneficiary="Custodio de prueba",
            ),
        )
        assert expense.posting_date == FECHA_SIGUIENTE
        voucher = database.session.get(PettyCashVoucher, ids["voucher"])
        assert voucher is not None and voucher.voucher_status == "liquidado"
        assert petty_cash_open_vouchers_total(database.session.get(PettyCashAccount, ids["fund"]), CORTE) == Decimal("50")

        persisted = database.session.get(PettyCashReconciliation, reconciliation_id)
        assert persisted is not None
        assert (
            persisted.document_no,
            persisted.ledger_balance,
            persisted.open_vouchers,
            persisted.expected_cash,
            persisted.counted_cash,
            persisted.explained_amount,
            persisted.difference,
            persisted.status,
            persisted.docstatus,
            persisted.modified,
        ) == snapshot
