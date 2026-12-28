# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1037: ventas y compras por item agregan cantidades en UOM base."""

from __future__ import annotations

import importlib
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    Currency,
    Entity,
    ExchangeRate,
    Item,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    SalesInvoice,
    SalesInvoiceItem,
    UOM,
    database,
)
from cacao_accounting.reportes.analytics import get_concentration
from cacao_accounting.reportes.services import (
    OperationalReportFilters,
    company_primary_currency,
    get_purchases_by_item,
    get_sales_by_item,
    invoice_item_amount_in_currency,
)
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.registry import registry


def _invoice_pair(model, item_model, fk_field, number, item_code):
    invoice = model(
        company="cacao",
        posting_date=date(2026, 5, 10),
        docstatus=1,
        document_no=number,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        is_return=False,
    )
    database.session.add(invoice)
    database.session.flush()
    line = item_model(
        **{fk_field: invoice.id},
        item_code=item_code,
        item_name="Artículo 1037",
        qty=Decimal("1"),
        qty_in_base_uom=Decimal("12"),
        uom="CAJA",
        rate=Decimal("10"),
        amount=Decimal("10"),
    )
    database.session.add(line)
    database.session.flush()
    return invoice, line


def _ensure_currency(code: str) -> None:
    """Add a currency fixture only when the isolated database lacks it."""
    currency = database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none()
    if currency is None:
        database.session.add(Currency(code=code, name=f"Currency {code}", decimals=2, active=True))
        database.session.flush()


def _add_report_invoice_line(
    invoice_model,
    item_model,
    foreign_key: str,
    item_code: str,
    document_no: str,
    *,
    transaction_currency: str,
    amount: str,
    base_amount: str | None,
    exchange_rate: str | None,
    base_currency: str = "USD",
    is_return: bool = False,
    docstatus: int = 1,
    posting_date: date = date(2026, 11, 20),
    quantity: str = "1",
):
    """Create one posted invoice line with explicit historical currencies."""
    invoice = invoice_model(
        company="cacao",
        posting_date=posting_date,
        docstatus=docstatus,
        document_no=document_no,
        transaction_currency=transaction_currency,
        base_currency=base_currency,
        exchange_rate=Decimal(exchange_rate) if exchange_rate is not None else None,
        is_return=is_return,
    )
    database.session.add(invoice)
    database.session.flush()
    line = item_model(
        **{foreign_key: invoice.id},
        item_code=item_code,
        item_name="Artículo de prueba",
        qty=Decimal(quantity),
        qty_in_base_uom=Decimal(quantity),
        uom="UND",
        rate=Decimal(amount) / Decimal(quantity),
        amount=Decimal(amount),
        base_amount=Decimal(base_amount) if base_amount is not None else None,
    )
    database.session.add(line)
    database.session.flush()
    return invoice


def test_ventas_por_item_usan_cantidad_base(entorno_contable_aislado):
    """10 UND más 1 CAJA (12 UND) se reportan como 22 UND, no como 11."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        database.session.add(UOM(code="CAJA", name="Caja", is_active=True))
        database.session.flush()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item_code = item.code
        item_uom = item.default_uom
        first = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"SV-UND-{suffix}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            is_return=False,
        )
        database.session.add(first)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=first.id,
                item_code=item.code,
                item_name="Artículo 1037",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
            )
        )
        _invoice_pair(SalesInvoice, SalesInvoiceItem, "sales_invoice_id", f"SV-CAJA-{suffix}", item.code)
        database.session.commit()

        report = get_sales_by_item(OperationalReportFilters(company="cacao"))

    row = next(row for row in report.rows if row.values["item_code"] == item_code)
    assert row.values["qty"] == Decimal("22")
    assert row.values["uom"] == item_uom


def test_reporte_usa_qty_transaccional_si_falta_la_base(entorno_contable_aislado):
    """Una línea histórica sin qty_in_base_uom conserva su cantidad transaccional."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item_code, item_uom = item.code, item.default_uom
        invoice = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 11),
            docstatus=1,
            document_no=f"SV-FALLBACK-{suffix}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            is_return=False,
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code=item.code,
                item_name="Artículo 1037",
                qty=Decimal("7"),
                qty_in_base_uom=None,
                uom=item_uom,
                rate=Decimal("10"),
                amount=Decimal("70"),
            )
        )
        database.session.commit()

        report = get_sales_by_item(OperationalReportFilters(company="cacao"))

    row = next(row for row in report.rows if row.values["item_code"] == item_code)
    assert row.values["qty"] == Decimal("7")
    assert row.values["uom"] == item_uom


def test_compras_por_item_usan_cantidad_base(entorno_contable_aislado):
    """La compra de 1 CAJA (12 UND) no suma 1 a una compra de 10 UND."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        database.session.add(UOM(code="CAJA", name="Caja", is_active=True))
        database.session.flush()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item_code = item.code
        first = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"PV-UND-{suffix}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            is_return=False,
        )
        database.session.add(first)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=first.id,
                item_code=item.code,
                item_name="Artículo 1037",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
            )
        )
        _invoice_pair(PurchaseInvoice, PurchaseInvoiceItem, "purchase_invoice_id", f"PV-CAJA-{suffix}", item.code)
        database.session.commit()

        report = get_purchases_by_item(OperationalReportFilters(company="cacao"))

    row = next(row for row in report.rows if row.values["item_code"] == item_code)
    assert row.values["qty"] == Decimal("22")


def test_reportes_por_item_y_concentracion_convierten_y_ordenan_importes(entorno_contable_aislado):
    """Normalize item amounts before reporting the monetary ranking in company currency."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8].upper()
    with app.app_context():
        _ensure_currency("USD")
        company = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        company.currency = "USD"
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item_code = item.code
        ranked_item_code = f"RANK-{suffix}"
        database.session.add(Item(code=ranked_item_code, name="Artículo de mayor valor", item_type="goods", default_uom="UND"))
        database.session.flush()

        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item_code,
            f"SV-NIO-{suffix}",
            transaction_currency="NIO",
            amount="700",
            base_amount=None,
            exchange_rate="0.028571429",
        )
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item_code,
            f"SV-USD-{suffix}",
            transaction_currency="USD",
            amount="10",
            base_amount="10",
            exchange_rate="1",
        )
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item_code,
            f"SV-BASE-NIO-{suffix}",
            transaction_currency="USD",
            amount="10",
            base_amount="350",
            exchange_rate="35",
            base_currency="NIO",
        )
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            ranked_item_code,
            f"SV-RANK-{suffix}",
            transaction_currency="USD",
            amount="40",
            base_amount="40",
            exchange_rate="1",
        )
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item_code,
            f"SV-RET-{suffix}",
            transaction_currency="NIO",
            amount="350",
            base_amount=None,
            exchange_rate="0.028571429",
            is_return=True,
        )
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item_code,
            f"SV-HISTORIC-RATE-{suffix}",
            transaction_currency="NIO",
            amount="100",
            base_amount=None,
            exchange_rate="1",
            base_currency="NIO",
        )
        _add_report_invoice_line(
            PurchaseInvoice,
            PurchaseInvoiceItem,
            "purchase_invoice_id",
            item_code,
            f"PV-NIO-{suffix}",
            transaction_currency="NIO",
            amount="700",
            base_amount=None,
            exchange_rate="0.028571429",
        )
        _add_report_invoice_line(
            PurchaseInvoice,
            PurchaseInvoiceItem,
            "purchase_invoice_id",
            item_code,
            f"PV-RET-{suffix}",
            transaction_currency="USD",
            amount="5",
            base_amount="5",
            exchange_rate="1",
            is_return=True,
        )
        _add_report_invoice_line(
            PurchaseInvoice,
            PurchaseInvoiceItem,
            "purchase_invoice_id",
            item_code,
            f"PV-BASE-NIO-{suffix}",
            transaction_currency="USD",
            amount="10",
            base_amount="350",
            exchange_rate="35",
            base_currency="NIO",
        )
        _add_report_invoice_line(
            PurchaseInvoice,
            PurchaseInvoiceItem,
            "purchase_invoice_id",
            ranked_item_code,
            f"PV-RANK-{suffix}",
            transaction_currency="USD",
            amount="40",
            base_amount="40",
            exchange_rate="1",
        )
        database.session.commit()

        filters = OperationalReportFilters(company="cacao", date_from=date(2026, 11, 20), date_to=date(2026, 11, 20))
        sales = get_sales_by_item(filters)
        purchases = get_purchases_by_item(filters)
        concentration = get_concentration("cacao", "item", date(2026, 11, 20), date(2026, 11, 20))

    assert sales.ledger_currency == "USD"
    assert sales.totals["amount"] == Decimal("72.74")
    assert [row.values["item_code"] for row in sales.rows] == [ranked_item_code, item_code]
    assert purchases.ledger_currency == "USD"
    assert purchases.totals["amount"] == Decimal("65.00")
    assert [row.values["item_code"] for row in purchases.rows] == [ranked_item_code, item_code]
    assert [row["key"] for row in concentration] == [ranked_item_code, item_code]
    assert [row["amount"] for row in concentration] == [Decimal("40.00"), Decimal("32.74")]
    assert [row["currency"] for row in concentration] == ["USD", "USD"]
    assert sum((row["share_percentage"] for row in concentration), Decimal("0")) == Decimal("100")


def test_reporte_por_item_rechaza_importe_sin_conversion_historica(entorno_contable_aislado):
    """An unresolved legacy amount is not added nominally to the company currency total."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8].upper()
    with app.app_context():
        _ensure_currency("USD")
        _ensure_currency("ZZZ")
        company = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        company.currency = "USD"
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item.code,
            f"SV-ZZZ-{suffix}",
            transaction_currency="ZZZ",
            amount="100",
            base_amount=None,
            exchange_rate=None,
        )
        database.session.commit()

        with pytest.raises(ValueError):
            get_sales_by_item(OperationalReportFilters(company="cacao", item_code=item.code))


def test_reporte_por_item_usa_moneda_base_como_pivote_si_falta_par_directo(entorno_contable_aislado):
    """Historical rates through the document base currency resolve a missing direct pair."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8].upper()
    with app.app_context():
        _ensure_currency("USD")
        _ensure_currency("YYY")
        company = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        company.currency = "USD"
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        database.session.add_all(
            [
                ExchangeRate(origin="YYY", destination="NIO", rate=Decimal("2"), date=date(2026, 11, 1)),
                ExchangeRate(origin="USD", destination="NIO", rate=Decimal("35"), date=date(2026, 11, 1)),
                ExchangeRate(origin="NIO", destination="USD", rate=Decimal("0.028571429"), date=date(2026, 11, 1)),
            ]
        )
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item.code,
            f"SV-VIA-BASE-{suffix}",
            transaction_currency="YYY",
            amount="100",
            base_amount=None,
            exchange_rate=None,
            base_currency="NIO",
        )
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item.code,
            f"SV-BASE-AMOUNT-{suffix}",
            transaction_currency="YYY",
            amount="175",
            base_amount="350",
            exchange_rate="2",
            base_currency="NIO",
        )
        database.session.commit()

        report = get_sales_by_item(
            OperationalReportFilters(company="cacao", date_from=date(2026, 11, 20), date_to=date(2026, 11, 20))
        )

    assert report.ledger_currency == "USD"
    assert report.totals["amount"] == Decimal("15.71")


def test_invoice_item_currency_rejects_missing_currency_rate_and_date(entorno_contable_aislado):
    """Malformed legacy line currency metadata is rejected instead of relabeled."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _ensure_currency("USD")
        _ensure_currency("ZZZ")
        item = SimpleNamespace(amount=Decimal("10"), base_amount=None)
        missing_transaction_currency = SimpleNamespace(transaction_currency=None, base_currency="USD", exchange_rate=None)
        with pytest.raises(ValueError):
            invoice_item_amount_in_currency(item, missing_transaction_currency, "USD")

        missing_base_currency = SimpleNamespace(amount=None, base_amount=Decimal("10"))
        no_base_currency_invoice = SimpleNamespace(transaction_currency=None, base_currency=None, exchange_rate=None)
        with pytest.raises(ValueError):
            invoice_item_amount_in_currency(missing_base_currency, no_base_currency_invoice, "USD")

        no_amount = SimpleNamespace(amount=None, base_amount=None)
        assert invoice_item_amount_in_currency(no_amount, no_base_currency_invoice, "USD") == Decimal("0.00")

        missing_posting_date = SimpleNamespace(
            amount=Decimal("10"),
            base_amount=None,
            transaction_currency="YYY",
            base_currency=None,
            exchange_rate=None,
            posting_date=None,
        )
        with pytest.raises(ValueError):
            invoice_item_amount_in_currency(item, missing_posting_date, "USD")

        invalid_exchange_rate = SimpleNamespace(
            amount=Decimal("10"),
            base_amount=None,
            transaction_currency="YYY",
            base_currency="USD",
            exchange_rate=Decimal("0"),
            posting_date=date(2026, 11, 20),
        )
        with pytest.raises(ValueError):
            invoice_item_amount_in_currency(item, invalid_exchange_rate, "USD")

        no_base_for_conversion = SimpleNamespace(
            amount=Decimal("10"),
            base_amount=None,
            transaction_currency="ZZZ",
            base_currency=None,
            exchange_rate=None,
            posting_date=date(2026, 11, 20),
        )
        with pytest.raises(ValueError):
            invoice_item_amount_in_currency(item, no_base_for_conversion, "USD")


def test_compania_sin_moneda_funcional_no_se_etiqueta_en_reporte(entorno_contable_aislado):
    """An operational report cannot claim a company currency when none is configured."""
    app = entorno_contable_aislado.app
    with app.app_context():
        company = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        company.currency = None
        with pytest.raises(ValueError):
            company_primary_currency("cacao")


def test_oraculo_por_item_usa_tasas_historicas_y_expone_moneda_en_mcp(entorno_contable_aislado_o_postgresql):
    """Sales, purchases, concentration, and MCP share one historical currency result."""
    app = entorno_contable_aislado_o_postgresql.app
    first_date = date(2040, 1, 1)
    second_date = date(2040, 1, 2)
    third_date = date(2040, 1, 3)
    suffix = uuid4().hex[:8].upper()
    with app.app_context():
        _ensure_currency("USD")
        _ensure_currency("NIO")
        company = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        company.currency = "USD"
        item_x = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item_y_code = f"ORACLE-{suffix}"
        database.session.add(Item(code=item_y_code, name="Artículo Y", item_type="goods", default_uom="UND"))
        database.session.add_all(
            [
                ExchangeRate(origin="NIO", destination="USD", rate=Decimal("0.028571429"), date=first_date),
                ExchangeRate(origin="NIO", destination="USD", rate=Decimal("0.02"), date=second_date),
                ExchangeRate(origin="USD", destination="NIO", rate=Decimal("35"), date=third_date),
            ]
        )
        database.session.flush()

        for invoice_model, line_model, foreign_key, prefix in (
            (SalesInvoice, SalesInvoiceItem, "sales_invoice_id", "SV"),
            (PurchaseInvoice, PurchaseInvoiceItem, "purchase_invoice_id", "PV"),
        ):
            _add_report_invoice_line(
                invoice_model,
                line_model,
                foreign_key,
                item_x.code,
                f"{prefix}-NIO-{suffix}",
                transaction_currency="NIO",
                amount="700",
                base_amount=None,
                exchange_rate=None,
                posting_date=first_date,
                quantity="2",
            )
            _add_report_invoice_line(
                invoice_model,
                line_model,
                foreign_key,
                item_x.code,
                f"{prefix}-USD-X-{suffix}",
                transaction_currency="USD",
                amount="10",
                base_amount="10",
                exchange_rate="1",
                posting_date=first_date,
            )
            _add_report_invoice_line(
                invoice_model,
                line_model,
                foreign_key,
                item_x.code,
                f"{prefix}-CANCELLED-{suffix}",
                transaction_currency="USD",
                amount="999",
                base_amount="999",
                exchange_rate="1",
                docstatus=2,
                posting_date=first_date,
            )
            database.session.add(
                invoice_model(
                    company="cacao",
                    posting_date=first_date,
                    docstatus=1,
                    document_no=f"{prefix}-MONETARY-ADJUSTMENT-{suffix}",
                    transaction_currency="USD",
                    base_currency="USD",
                    exchange_rate=Decimal("1"),
                    is_monetary_adjustment=True,
                    total=Decimal("500"),
                    base_total=Decimal("500"),
                    grand_total=Decimal("500"),
                    base_grand_total=Decimal("500"),
                )
            )
            _add_report_invoice_line(
                invoice_model,
                line_model,
                foreign_key,
                item_y_code,
                f"{prefix}-USD-Y-{suffix}",
                transaction_currency="USD",
                amount="40",
                base_amount="40",
                exchange_rate="1",
                posting_date=first_date,
            )
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item_x.code,
            f"SV-NIO-SECOND-DATE-{suffix}",
            transaction_currency="NIO",
            amount="100",
            base_amount=None,
            exchange_rate=None,
            posting_date=second_date,
        )
        _add_report_invoice_line(
            SalesInvoice,
            SalesInvoiceItem,
            "sales_invoice_id",
            item_x.code,
            f"SV-NIO-TO-NIO-{suffix}",
            transaction_currency="USD",
            amount="10",
            base_amount="10",
            exchange_rate=None,
            posting_date=third_date,
        )
        database.session.commit()

        oracle_filters = OperationalReportFilters(company="cacao", date_from=first_date, date_to=first_date)
        sales = get_sales_by_item(oracle_filters)
        purchases = get_purchases_by_item(oracle_filters)
        sales_filtered = get_sales_by_item(
            OperationalReportFilters(company="cacao", date_from=first_date, date_to=first_date, item_code=item_x.code)
        )
        purchases_filtered = get_purchases_by_item(
            OperationalReportFilters(company="cacao", date_from=first_date, date_to=first_date, item_code=item_x.code)
        )
        concentration = get_concentration("cacao", "item", first_date, first_date)

        importlib.import_module("cacao_accounting.query_tools.handlers.advanced")
        tool = registry.get("sales.get_by_item")
        assert tool.handler is not None
        mcp_context = QueryContext(
            user_id="service",
            company_ids=["cacao"],
            permissions={"receivables.reports.read"},
            is_service_principal=True,
        )
        mcp_result = tool.handler(
            context=mcp_context,
            company_id="cacao",
            date_from=first_date.isoformat(),
            date_to=first_date.isoformat(),
        )
        mcp_page = tool.handler(
            context=mcp_context,
            company_id="cacao",
            date_from=first_date.isoformat(),
            date_to=first_date.isoformat(),
            page=1,
            page_size=1,
        )
        mcp_empty = tool.handler(
            context=mcp_context,
            company_id="cacao",
            date_from="2041-01-01",
            date_to="2041-01-01",
        )
        historical_sales = get_sales_by_item(
            OperationalReportFilters(company="cacao", date_from=first_date, date_to=second_date)
        )
        empty_sales = get_sales_by_item(
            OperationalReportFilters(company="cacao", date_from=date(2041, 1, 1), date_to=date(2041, 1, 1))
        )

        company.currency = "NIO"
        nio_sales = get_sales_by_item(
            OperationalReportFilters(company="cacao", date_from=third_date, date_to=third_date, item_code=item_x.code)
        )

    sales_by_code = {row.values["item_code"]: row.values for row in sales.rows}
    purchases_by_code = {row.values["item_code"]: row.values for row in purchases.rows}
    assert sales.ledger_currency == purchases.ledger_currency == "USD"
    assert sales.totals["amount"] == purchases.totals["amount"] == Decimal("70.00")
    assert sales_by_code[item_x.code]["qty"] == Decimal("3")
    assert sales_by_code[item_x.code]["amount"] == Decimal("30.00")
    assert sales_by_code[item_y_code]["amount"] == Decimal("40.00")
    assert purchases_by_code[item_x.code]["amount"] == Decimal("30.00")
    assert len(sales_filtered.rows) == len(purchases_filtered.rows) == 1
    assert sales_filtered.totals["amount"] == purchases_filtered.totals["amount"] == Decimal("30.00")
    assert [row.values["item_code"] for row in sales.rows] == [item_y_code, item_x.code]
    assert [row["key"] for row in concentration] == [item_y_code, item_x.code]
    assert [row["share_percentage"].quantize(Decimal("0.0001")) for row in concentration] == [
        Decimal("57.1429"),
        Decimal("42.8571"),
    ]
    assert mcp_result["currency"] == mcp_result["provenance"]["currency"] == "USD"
    assert mcp_result["summary"]["amount"] == "70.00"
    assert mcp_page["items"][0]["item_code"] == item_y_code
    assert mcp_page["currency"] == "USD" and mcp_page["page"]["has_more"] is True
    assert mcp_empty["items"] == [] and mcp_empty["currency"] == "USD"
    assert mcp_empty["summary"]["amount"] == "0"
    assert historical_sales.totals["amount"] == Decimal("72.00")
    assert empty_sales.rows == [] and empty_sales.ledger_currency == "USD"
    assert nio_sales.ledger_currency == "NIO"
    assert nio_sales.totals["amount"] == Decimal("350.00")
