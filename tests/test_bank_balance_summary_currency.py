# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""El resumen bancario conserva una sola moneda por fila."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import and_, delete, or_, select

from cacao_accounting.database import Accounts, Bank, BankAccount, Book, ExchangeRate, GLEntry, User, database
from cacao_accounting.reportes.services import BankingFilters, get_bank_balance_summary

pytestmark = pytest.mark.database


def test_resumen_muestra_saldo_gl_en_moneda_de_cuenta(entorno_contable_aislado_o_postgresql):
    """Los importes GL en moneda funcional no se etiquetan como moneda bancaria."""
    entorno_contable_aislado_o_postgresql
    account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    assert account is not None
    primary_book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
    account.currency = "USD"
    bank = database.session.execute(select(Bank).where(Bank.is_active.is_(True))).scalars().first()
    if bank is None:
        bank = Bank(name="Banco para resumen", is_active=True)
        database.session.add(bank)
        database.session.flush()

    bank_account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name="Cuenta en dólares",
        account_no="USD-001",
        currency="USD",
        gl_account_id=account.id,
    )
    database.session.add(bank_account)
    database.session.flush()
    database.session.add_all(
        [
            GLEntry(
                company="cacao",
                ledger_id=primary_book.id,
                account_id=account.id,
                posting_date=date(2026, 5, 2),
                debit=Decimal("3600"),
                credit=Decimal("0"),
                debit_in_account_currency=Decimal("100"),
                credit_in_account_currency=Decimal("0"),
                account_currency="USD",
                company_currency="NIO",
                bank_account_id=bank_account.id,
                voucher_type="PaymentEntry",
                voucher_id="deposito-usd",
            ),
            GLEntry(
                company="cacao",
                ledger_id=primary_book.id,
                account_id=account.id,
                posting_date=date(2026, 5, 31),
                debit=Decimal("36"),
                credit=Decimal("0"),
                debit_in_account_currency=Decimal("0"),
                credit_in_account_currency=Decimal("0"),
                account_currency="USD",
                company_currency="NIO",
                bank_account_id=bank_account.id,
                voucher_type="ExchangeRevaluation",
                voucher_id="revaluacion-usd",
            ),
        ]
    )
    database.session.flush()

    report = get_bank_balance_summary(BankingFilters(company="cacao"))

    row = next(row for row in report.rows if row.values["account_no"] == "USD-001")
    assert row.values["currency"] == "USD"
    assert row.values["ending_balance"] == Decimal("100")
    assert row.values["functional_currency"] == "NIO"
    assert row.values["functional_ending_balance"] == Decimal("3636")
    assert report.totals["ending_balance"] == Decimal("100")
    assert report.totals["functional_ending_balance"] == Decimal("3636")


def test_resumen_http_muestra_saldo_en_moneda_bancaria_y_funcional(entorno_contable_aislado_o_postgresql, monkeypatch):
    """The rendered bank summary shows both amounts with their own currencies."""
    from cacao_accounting.reportes import routes

    app = entorno_contable_aislado_o_postgresql.app
    with app.app_context():
        account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        account.currency = "USD"
        primary_book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
        bank = database.session.execute(select(Bank).where(Bank.is_active.is_(True))).scalars().first()
        if bank is None:
            bank = Bank(name="Banco para reporte funcional", is_active=True)
            database.session.add(bank)
            database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name=f"Cuenta funcional {uuid4().hex[:8]}",
            account_no=f"FUNC-{uuid4().hex[:8]}",
            currency="USD",
            gl_account_id=account.id,
        )
        database.session.add(bank_account)
        database.session.flush()
        database.session.add(
            GLEntry(
                company="cacao",
                ledger_id=primary_book.id,
                account_id=account.id,
                posting_date=date(2026, 5, 2),
                debit=Decimal("3600"),
                credit=Decimal("0"),
                debit_in_account_currency=Decimal("100"),
                credit_in_account_currency=Decimal("0"),
                account_currency="USD",
                company_currency="NIO",
                bank_account_id=bank_account.id,
                voucher_type="PaymentEntry",
                voucher_id=f"payment-{uuid4().hex[:8]}",
            )
        )
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        auth_version = admin.auth_version
        bank_account_id = str(bank_account.id)
        database.session.commit()

    monkeypatch.setattr(routes, "_resolve_as_of_date", lambda _company: date(2026, 5, 2))
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_auth_version"] = auth_version

    response = client.get(f"/reports/bank-balance-summary?company=cacao&bank_account_id={bank_account_id}&apply_filters=1")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "USD 100.00" in body
    assert "NIO 3,600.00" in body
    assert "Moneda funcional" in body
    assert "Saldo en moneda funcional" in body
    assert "Cobros (NIO)" not in body
    assert "Pagos (NIO)" not in body
    totals_html = body.split('class="ca-report-totals-sticky"', maxsplit=1)[1]
    assert 'class="ca-total-label">Cobros<' in totals_html
    assert 'class="ca-total-label">Pagos<' in totals_html
    assert 'class="ca-total-label">Saldo final<' in totals_html
    assert 'class="ca-total-label">Saldo en moneda funcional<' in totals_html
    assert "USD 100.00" in totals_html
    assert "NIO 3,600.00" in totals_html
    assert "NIO 100.00" not in totals_html


@pytest.mark.parametrize("rate", [Decimal("36"), Decimal("0"), None])
@pytest.mark.usefixtures("entorno_contable_aislado_o_postgresql")
def test_resumen_bancario_resuelve_tasa_inversa_y_falla_si_no_es_valida(rate, monkeypatch):
    """A NIO 360 GL balance converts to USD 10 only with a positive historical quote."""
    account = Accounts(
        entity="cacao",
        code=f"BANK-FX-{uuid4().hex[:8]}",
        name="Cuenta GL funcional",
        classification="asset",
        account_type="bank",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    database.session.add(account)
    database.session.flush()
    bank = database.session.execute(select(Bank).where(Bank.is_active.is_(True))).scalars().first()
    if bank is None:
        bank = Bank(name="Banco conversión resumen", is_active=True)
        database.session.add(bank)
        database.session.flush()
    bank_account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name="Banco USD conversión",
        account_no=f"USD-{account.code}",
        currency="USD",
        gl_account_id=account.id,
        is_active=True,
    )
    database.session.add(bank_account)
    database.session.flush()
    database.session.execute(
        delete(ExchangeRate).where(
            or_(
                and_(ExchangeRate.origin == "NIO", ExchangeRate.destination == "USD"),
                and_(ExchangeRate.origin == "USD", ExchangeRate.destination == "NIO"),
            )
        )
    )
    if rate is not None and rate > 0:
        database.session.add(ExchangeRate(origin="USD", destination="NIO", date=date(2026, 5, 1), rate=rate))
    elif rate is not None:
        # El CHECK del esquema impide persistir tasas no positivas (#2598);
        # se simula la lectura inválida para cubrir la guarda del servicio.
        from cacao_accounting.document_flow import currency_resolver

        def _tasa_invalida(*_args, **_kwargs):
            raise currency_resolver.InvalidConversionRateError("El tipo de cambio debe ser mayor que cero.")

        monkeypatch.setattr(currency_resolver, "resolve_conversion_rate", _tasa_invalida)
    book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book.id,
            account_id=account.id,
            posting_date=date(2026, 5, 2),
            debit=Decimal("360"),
            credit=Decimal("0"),
            debit_in_account_currency=Decimal("360"),
            credit_in_account_currency=Decimal("0"),
            account_currency="NIO",
            company_currency="NIO",
            bank_account_id=bank_account.id,
            voucher_type="journal_entry",
            voucher_id=f"bank-fx-{account.code}",
        )
    )
    database.session.commit()

    filters = BankingFilters(company="cacao", bank_account_id=str(bank_account.id))
    if rate is None or rate <= 0:
        with pytest.raises(ValueError, match="tipo de cambio"):
            get_bank_balance_summary(filters)
    else:
        report = get_bank_balance_summary(filters)
        assert report.rows[0].values["ending_balance"] == Decimal("10.00")
