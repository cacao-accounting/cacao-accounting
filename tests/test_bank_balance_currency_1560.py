# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1560: el saldo bancario conserva la moneda de la cuenta.

``GLEntry.debit``/``credit`` están en moneda base. Las filas de una cuenta en
otra moneda deben usar el importe en moneda de cuenta y no etiquetar el valor
base como si perteneciera a esa moneda.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.api.dashboard import get_banks_data
from cacao_accounting.database import Accounts, Bank, BankAccount, Book, GLEntry, database
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.handlers.banking import get_banking_accounts

CUENTA_USD = "USD-1560"


def _crear_cuenta_con_movimiento() -> str:
    """Crea una cuenta USD con un depósito de 10 USD valorado en 360 NIO."""
    account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    book = database.session.execute(select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
    bank = database.session.execute(select(Bank).where(Bank.is_active.is_(True))).scalars().first()
    if bank is None:
        bank = Bank(name="Banco 1560", is_active=True)
        database.session.add(bank)
        database.session.flush()
    bank_account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name="Cuenta en dólares 1560",
        account_no=CUENTA_USD,
        currency="USD",
        gl_account_id=account.id,
    )
    database.session.add(bank_account)
    database.session.flush()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book.id,
            account_id=account.id,
            posting_date=date(2026, 5, 2),
            debit=Decimal("360"),
            credit=Decimal("0"),
            debit_in_account_currency=Decimal("10"),
            credit_in_account_currency=Decimal("0"),
            account_currency="USD",
            company_currency="NIO",
            bank_account_id=bank_account.id,
            voucher_type="payment_entry",
            voucher_id="deposito-usd-1560",
        )
    )
    database.session.commit()
    return bank_account.id


def _contexto() -> QueryContext:
    """Contexto de servicio con acceso a banca para la compañía de prueba."""
    return QueryContext(
        user_id="service",
        company_ids=["cacao"],
        permissions={"banking.reports.read"},
        is_service_principal=True,
    )


def test_dashboard_muestra_saldo_en_moneda_de_cuenta(entorno_contable_aislado):
    """La fila USD muestra 10 USD y el KPI total sigue en NIO."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _crear_cuenta_con_movimiento()

        payload = get_banks_data("cacao", "NIO", None, None)

    row = next(item for item in payload["tables"]["account_balances"] if item["account_no"] == CUENTA_USD)
    assert row["currency"] == "USD"
    assert row["balance"] == Decimal("10")
    assert payload["kpis"]["balance"]["currency"] == "NIO"
    assert Decimal(str(payload["kpis"]["balance"]["value"])) == Decimal("360")


def test_handler_bancario_devuelve_saldo_en_moneda_de_cuenta(entorno_contable_aislado):
    """El handler de consultas no etiqueta 360 NIO como 360 USD."""
    app = entorno_contable_aislado.app
    with app.app_context():
        bank_account_id = _crear_cuenta_con_movimiento()

        result = get_banking_accounts.handler(context=_contexto(), company_id="cacao")

    item = next(row for row in result["items"] if row["id"] == bank_account_id)
    assert item["currency"] == "USD"
    assert Decimal(item["balance"]) == Decimal("10")


def test_handler_bancario_limita_el_saldo_al_libro_principal(entorno_contable_aislado):
    """#2594: el handler no suma la valoración de un libro secundario."""
    app = entorno_contable_aislado.app
    with app.app_context():
        bank_account_id = _crear_cuenta_con_movimiento()
        secundario = database.session.execute(select(Book).filter_by(code="NIIF")).scalar_one()
        cuenta = database.session.get(BankAccount, bank_account_id)
        assert cuenta is not None
        database.session.add(
            GLEntry(
                company="cacao",
                ledger_id=secundario.id,
                account_id=cuenta.gl_account_id,
                posting_date=date(2026, 5, 2),
                debit=Decimal("720"),
                credit=Decimal("0"),
                debit_in_account_currency=Decimal("20"),
                credit_in_account_currency=Decimal("0"),
                account_currency="USD",
                company_currency="NIO",
                bank_account_id=bank_account_id,
                voucher_type="payment_entry",
                voucher_id="deposito-usd-2594-secundario",
            )
        )
        database.session.commit()

        result = get_banking_accounts.handler(context=_contexto(), company_id="cacao")

    item = next(row for row in result["items"] if row["id"] == bank_account_id)
    assert Decimal(item["balance"]) == Decimal("10")
