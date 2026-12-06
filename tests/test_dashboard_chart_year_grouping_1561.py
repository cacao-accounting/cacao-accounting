# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1561: las series mensuales distinguen el año de cada período.

Sin filtro de fechas el dashboard recorre todo el historial. Agrupar solo por
número de mes fusionaba enero de años distintos y perdía la tendencia anual.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.api.dashboard import get_accounting_data, get_sales_data
from cacao_accounting.database import Accounts, Book, GLEntry, Party, SalesInvoice, database


def _add_income_entry(posting_date: date, amount: Decimal) -> None:
    """Registra un ingreso canónico en el libro principal."""
    book = database.session.execute(select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
    account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="9156")).scalar_one_or_none()
    if account is None:
        account = Accounts(
            entity="cacao",
            code="9156",
            name="Ingresos 1561",
            classification="income",
            account_type="income",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book.id,
            account_id=account.id,
            account_code=account.code,
            account_currency="NIO",
            company_currency="NIO",
            exchange_rate=Decimal("1"),
            posting_date=posting_date,
            debit=Decimal("0"),
            credit=amount,
            voucher_type="journal_entry",
            voucher_id=f"JV-1561-{posting_date.isoformat()}",
        )
    )
    database.session.flush()


def _add_sale(posting_date: date, amount: Decimal) -> None:
    """Registra una factura de venta publicada."""
    customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
    database.session.add(
        SalesInvoice(
            company="cacao",
            customer_id=customer.id,
            document_type="sales_invoice",
            is_return=False,
            posting_date=posting_date,
            docstatus=1,
            total=amount,
            grand_total=amount,
            base_total=amount,
            base_grand_total=amount,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
    )
    database.session.flush()


def test_resultado_mensual_separa_eneros_de_anos_distintos(entorno_contable_aislado):
    """Enero 2025 y enero 2026 conservan cada uno su propio total."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _add_income_entry(date(2025, 1, 15), Decimal("100"))
        _add_income_entry(date(2026, 1, 15), Decimal("200"))
        database.session.commit()

        payload = get_accounting_data("cacao", "NIO", None, None, include_pending_vouchers=False)

    rows = payload["charts"]["monthly_result"]
    assert [(row["year"], row["month"]) for row in rows] == [(2025, 1), (2026, 1)]
    assert [Decimal(str(row["income"])) for row in rows] == [Decimal("100"), Decimal("200")]


def test_tendencia_ventas_separa_eneros_de_anos_distintos(entorno_contable_aislado):
    """La tendencia no fusiona ventas de enero de ejercicios distintos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _add_sale(date(2025, 1, 20), Decimal("100"))
        _add_sale(date(2026, 1, 20), Decimal("200"))
        database.session.commit()

        payload = get_sales_data("cacao", "NIO", None, None)

    rows = payload["charts"]["trend"]
    assert [(row["year"], row["month"]) for row in rows] == [(2025, 1), (2026, 1)]
    assert [Decimal(str(row["total"])) for row in rows] == [Decimal("100"), Decimal("200")]


def test_tendencia_filtrada_conserva_el_ano_del_periodo(entorno_contable_aislado):
    """Un rango acotado conserva el año para rotular el punto correctamente."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _add_sale(date(2025, 1, 20), Decimal("100"))
        _add_sale(date(2026, 1, 20), Decimal("200"))
        database.session.commit()

        payload = get_sales_data("cacao", "NIO", date(2026, 1, 1), date(2026, 1, 31))

    assert payload["charts"]["trend"] == [{"year": 2026, "month": 1, "total": "200.00000000"}]
