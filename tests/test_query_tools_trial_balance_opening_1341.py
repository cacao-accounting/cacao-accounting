# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1341: la balanza de query tools incluye el saldo inicial del rango."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from cacao_accounting.database import Accounts, Book, GLEntry, Modules, database
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.handlers.accounting import get_trial_balance


def _context() -> QueryContext:
    return QueryContext(
        user_id="tester",
        company_ids=["cacao"],
        permissions={"accounting.reports.read"},
        is_service_principal=True,
    )


def _add_entry(
    *,
    ledger_id: str,
    account: Accounts,
    posting_date: date,
    debit: str,
    credit: str,
    suffix: str,
) -> None:
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=ledger_id,
            account_id=account.id,
            account_code=account.code,
            account_currency="NIO",
            company_currency="NIO",
            exchange_rate=Decimal("1"),
            posting_date=posting_date,
            debit=Decimal(debit),
            credit=Decimal(credit),
            voucher_type="journal_entry",
            voucher_id=f"TB-QT-1341-{suffix}",
        )
    )


def test_balanza_query_tools_incluye_apertura_y_cierre(entorno_contable_aislado):
    """La cuenta con actividad previa muestra apertura, movimiento y cierre."""
    app = entorno_contable_aislado.app
    with app.app_context():
        if database.session.execute(database.select(Modules.id).filter_by(module="accounting")).scalar_one_or_none() is None:
            database.session.add(Modules(module="accounting", default=False, enabled=True))
        book = database.session.execute(database.select(Book).filter_by(entity="cacao")).scalars().first()
        accounts = database.session.execute(database.select(Accounts).order_by(Accounts.code).limit(2)).scalars().all()
        first_code, second_code = accounts[0].code, accounts[1].code
        _add_entry(ledger_id=book.id, account=accounts[0], posting_date=date(2026, 4, 15), debit="100", credit="0", suffix="A")
        _add_entry(ledger_id=book.id, account=accounts[0], posting_date=date(2026, 5, 10), debit="20", credit="0", suffix="B")
        _add_entry(ledger_id=book.id, account=accounts[1], posting_date=date(2026, 4, 20), debit="0", credit="30", suffix="C")
        database.session.commit()

        result = get_trial_balance.handler(
            context=_context(),
            company_id="cacao",
            ledger_id=book.id,
            date_from="2026-05-01",
            date_to="2026-05-31",
        )

    assert result["provenance"]["date_from"] == "2026-05-01"
    assert result["provenance"]["date_to"] == "2026-05-31"
    rows = {item["account_code"]: item for item in result["items"]}
    first = rows[first_code]
    assert Decimal(first["opening_balance"]) == Decimal("100")
    assert Decimal(first["total_debit"]) == Decimal("20")
    assert Decimal(first["total_credit"]) == Decimal("0")
    assert Decimal(first["ending_balance"]) == Decimal("120")
    assert Decimal(first["balance"]) == Decimal("120")

    second = rows[second_code]
    assert Decimal(second["opening_balance"]) == Decimal("-30")
    assert Decimal(second["total_debit"]) == Decimal("0")
    assert Decimal(second["total_credit"]) == Decimal("0")
    assert Decimal(second["ending_balance"]) == Decimal("-30")


def test_balanza_query_tools_excluye_actividad_posterior(entorno_contable_aislado):
    """Los asientos posteriores al corte no alteran la balanza consultada."""
    app = entorno_contable_aislado.app
    with app.app_context():
        book = database.session.execute(database.select(Book).filter_by(entity="cacao")).scalars().first()
        account = database.session.execute(database.select(Accounts).order_by(Accounts.code)).scalars().first()
        account_code = account.code
        _add_entry(ledger_id=book.id, account=account, posting_date=date(2026, 6, 10), debit="50", credit="0", suffix="D")
        database.session.commit()

        result = get_trial_balance.handler(
            context=_context(),
            company_id="cacao",
            ledger_id=book.id,
            date_from="2026-05-01",
            date_to="2026-05-31",
        )

    assert all(item["account_code"] != account_code for item in result["items"])


def test_mayor_reutiliza_consulta_sin_retener_saldos_ni_filtros(entorno_contable_aislado):
    """Las páginas del mayor reflejan nuevas líneas y respetan cuenta, corte y acceso."""
    import pytest
    from sqlalchemy import event

    from cacao_accounting.query_tools.errors import QueryToolError
    from cacao_accounting.query_tools.handlers.accounting import get_general_ledger

    with entorno_contable_aislado.app.app_context():
        book = database.session.scalars(database.select(Book).filter_by(entity="cacao", status="activo")).first()
        first, second = database.session.scalars(database.select(Accounts).order_by(Accounts.code).limit(2)).all()
        args = dict(company_id="cacao", ledger_id=book.id, date_from="2026-05-01", date_to="2026-05-31", page_size=1)
        loaded = []

        def track_load(entry, context):
            """Detecta la materialización de entidades completas."""
            loaded.append(entry.id)

        event.listen(GLEntry, "load", track_load)
        try:
            _add_entry(ledger_id=book.id, account=first, posting_date=date(2026, 5, 2), debit="10", credit="0", suffix="1")
            database.session.flush()
            query = get_general_ledger.handler
            initial = query(context=_context(), **args)
            assert initial["total_items"] == 1
            assert Decimal(initial["items"][0]["debit"]) == 10
            _add_entry(ledger_id=book.id, account=second, posting_date=date(2026, 5, 3), debit="0", credit="10", suffix="2")
            database.session.flush()
            latest = query(context=_context(), page=2, **args)
            assert latest["total_items"] == 2
            assert latest["items"][0]["account_id"] == second.id
            assert latest["currency"] == book.currency
            assert query(context=_context(), account_id=first.id, **args)["total_items"] == 1
            assert query(context=_context(), account_id=second.id, **args)["items"] == latest["items"]
            assert not loaded
            args["date_to"] = "2026-05-01"
            assert not query(context=_context(), **args)["items"]
            denied = _context()
            denied.company_ids.clear()
            with pytest.raises(QueryToolError):
                query(context=denied, **args)
        finally:
            event.remove(GLEntry, "load", track_load)


def test_balanza_redis_actualiza_saldo(entorno_contable_aislado):
    """Un asiento confirmado invalida la balanza aunque no haya vencido el TTL."""
    import os

    import pytest
    from sqlalchemy import event

    from cacao_accounting.cache import init_cache

    url = os.getenv("CACAO_TEST_MASTER_REDIS_URL")
    if not url:
        pytest.skip("Se requiere Redis temporal")
    app = entorno_contable_aislado.app
    app.config.update(MODO_ESCRITORIO=False, CACHE_REDIS_URL=url)
    init_cache(app)
    with app.app_context():
        if database.session.execute(database.select(Modules.id).filter_by(module="accounting")).scalar_one_or_none() is None:
            database.session.add(Modules(module="accounting", default=False, enabled=True))
        book = database.session.execute(database.select(Book).filter_by(entity="cacao")).scalars().first()
        account = database.session.execute(database.select(Accounts).order_by(Accounts.code)).scalars().first()
        args = dict(context=_context(), company_id="cacao", ledger_id=book.id, date_from="2026-05-01", date_to="2026-05-31")
        _add_entry(ledger_id=book.id, account=account, posting_date=date(2026, 5, 1), debit="12", credit="0", suffix="P")
        database.session.commit()
        reads = []

        @event.listens_for(database.engine, "after_cursor_execute")
        def capture(_conn, _cursor, sql, *_args):
            """Observa los cálculos de la balanza."""
            if "sum(" in sql.lower():
                reads.append(sql)

        original = get_trial_balance.handler(**args)
        count = len(reads)
        assert count > 0
        assert get_trial_balance.handler(**args) == original
        assert len(reads) == count
        _add_entry(ledger_id=book.id, account=account, posting_date=date(2026, 5, 2), debit="3", credit="0", suffix="Q")
        database.session.commit()
        updated = get_trial_balance.handler(**args)
        assert Decimal(updated["items"][0]["ending_balance"]) == Decimal("15")
