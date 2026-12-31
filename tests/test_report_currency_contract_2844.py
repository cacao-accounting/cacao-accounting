# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Regression tests for monetary MCP/report contracts in #2844."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    Bank,
    BankAccount,
    BankTransaction,
    Book,
    Currency,
    Entity,
    Item,
    PurchaseInvoice,
    Reconciliation,
    ReconciliationItem,
    SalesInvoice,
    StockValuationLayer,
    Warehouse,
    database,
)
from cacao_accounting.reportes.analytics import get_concentration, get_trend
from cacao_accounting.reportes.services import (
    BankingFilters,
    MaturityFilters,
    OperationalReportFilters,
    SubledgerFilters,
    get_ar_ap_subledger,
    get_inventory_valuation,
    get_maturity_schedule,
    get_purchases_by_supplier,
    get_reconciliation_report,
    get_sales_by_customer,
    get_unreconciled_bank_transactions,
)
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.handlers.accounting import get_trial_balance
from cacao_accounting.query_tools.handlers.advanced import _report_result
from cacao_accounting.query_tools.handlers.analytics import get_trend_tool
from cacao_accounting.query_tools.handlers.banking import get_banking_transactions
from cacao_accounting.query_tools.handlers.receivables import get_receivables_aging
from cacao_accounting.query_tools.handlers.treasury import get_maturity_schedule_handler
from cacao_accounting.query_tools.report_currency import currency_completeness, has_unresolved_currency


def _ensure_currency(code: str) -> None:
    """Add a currency fixture only when the isolated database lacks it."""
    if database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none() is None:
        database.session.add(Currency(code=code, name=f"Currency {code}", decimals=2, active=True))
        database.session.flush()


@dataclass(frozen=True)
class _InvoiceMoney:
    """Explicit monetary fields for a synthetic invoice fixture."""

    amount: str
    transaction_currency: str
    base_currency: str
    exchange_rate: str


@dataclass(frozen=True)
class _InvoiceState:
    """Document state fields that control report inclusion and sign."""

    posting_date: date = date(2026, 11, 20)
    docstatus: int = 1
    is_return: bool = False


def _invoice(
    model,
    document_no: str,
    money: _InvoiceMoney,
    state: _InvoiceState = _InvoiceState(),
):
    """Create a posted invoice whose amount needs historical currency context."""
    invoice = model(
        company="cacao",
        posting_date=state.posting_date,
        document_no=document_no,
        docstatus=state.docstatus,
        total=Decimal(money.amount),
        grand_total=Decimal(money.amount),
        base_total=None,
        base_grand_total=None,
        transaction_currency=money.transaction_currency,
        base_currency=money.base_currency,
        exchange_rate=Decimal(money.exchange_rate),
        is_return=state.is_return,
    )
    database.session.add(invoice)
    database.session.flush()
    return invoice


def test_currency_completeness_checks_nested_unresolved_totals():
    """Currency incompleteness is detected in nested service summaries."""
    assert has_unresolved_currency({"by_currency": {"USD": {"amount": Decimal("5")}}}) is False
    assert has_unresolved_currency({"unresolved_currency": [Decimal("0"), {"amount": Decimal("5")}]}) is True
    assert has_unresolved_currency({"incoming_amount": {"unresolved_currency": Decimal("5")}}) is True
    assert has_unresolved_currency({"incoming_amount": {"unresolved_currency": Decimal("0.000")}}) is False
    assert has_unresolved_currency({"unresolved_currency": None}) is False
    assert has_unresolved_currency({"summary": [{"unresolved_currency": "amount unavailable"}]}) is True
    assert currency_completeness([{"amount": "5.00", "currency": "USD"}], (("amount", "currency"),), truncated=True) == {
        "truncated": True,
        "currency_resolved": True,
        "complete": False,
    }


def test_party_reports_and_analytics_normalize_invoice_currency(entorno_contable_aislado):
    """Supplier/customer totals and analytics share one historical currency basis."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8]
    with app.app_context():
        _ensure_currency("USD")
        _ensure_currency("EUR")
        company = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        company.currency = "USD"
        for model, prefix in ((SalesInvoice, "SV"), (PurchaseInvoice, "PV")):
            _invoice(
                model,
                f"{prefix}-NIO-{suffix}",
                _InvoiceMoney("700", "NIO", "USD", "0.028571429"),
            )
            _invoice(
                model,
                f"{prefix}-USD-{suffix}",
                _InvoiceMoney("10", "USD", "USD", "1"),
            )
            _invoice(
                model,
                f"{prefix}-EUR-{suffix}",
                _InvoiceMoney("1000", "EUR", "USD", "0.01"),
            )
            _invoice(
                model,
                f"{prefix}-RETURN-{suffix}",
                _InvoiceMoney("70", "NIO", "USD", "0.028571429"),
                _InvoiceState(is_return=True),
            )
            _invoice(
                model,
                f"{prefix}-CANCELLED-{suffix}",
                _InvoiceMoney("5000", "USD", "USD", "1"),
                _InvoiceState(docstatus=2),
            )
        database.session.flush()

        sales = get_sales_by_customer(OperationalReportFilters(company="cacao"))
        purchases = get_purchases_by_supplier(OperationalReportFilters(company="cacao"))
        concentration = get_concentration("cacao", "customer", date(2026, 11, 1), date(2026, 11, 30))
        trend = get_trend("cacao", "sales", date(2026, 11, 1), date(2026, 11, 30))
        trend_payload = get_trend_tool.handler(
            context=QueryContext(
                user_id="currency-test",
                company_ids=["cacao"],
                permissions={"accounting.reports.read"},
                is_service_principal=True,
            ),
            company_id="cacao",
            metric="sales",
            date_from="2026-11-01",
            date_to="2026-11-30",
        )

    assert sales.ledger_currency == "USD"
    assert sales.totals["amount"] == Decimal("38.00")
    assert all(row.values["currency"] == "USD" for row in sales.rows)
    assert purchases.ledger_currency == "USD"
    assert purchases.totals["amount"] == Decimal("38.00")
    assert all(row.values["currency"] == "USD" for row in purchases.rows)
    assert concentration[0]["amount"] == Decimal("38.00")
    assert concentration[0]["currency"] == "USD"
    assert trend[0]["value"] == Decimal("38.00")
    assert trend[0]["currency"] == "USD"
    assert trend_payload["currency"] == "USD"
    assert trend_payload["provenance"]["currency"] == "USD"


def test_ar_ap_and_maturity_summaries_never_add_different_currencies(entorno_contable_aislado):
    """AR and AP remain directional, with totals split by each document currency."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8]
    with app.app_context():
        _ensure_currency("USD")
        _invoice(
            SalesInvoice,
            f"AR-USD-{suffix}",
            _InvoiceMoney("100", "USD", "USD", "1"),
        )
        _invoice(
            PurchaseInvoice,
            f"AP-USD-{suffix}",
            _InvoiceMoney("40", "USD", "USD", "1"),
        )
        _invoice(
            SalesInvoice,
            f"AR-NIO-{suffix}",
            _InvoiceMoney("350", "NIO", "NIO", "1"),
        )
        database.session.flush()

        maturity = get_maturity_schedule(MaturityFilters(company="cacao", as_of_date=date(2026, 11, 20), horizon_days=0))
        subledger = get_ar_ap_subledger(
            SubledgerFilters(company="cacao", party_type="customer", as_of_date=date(2026, 11, 20))
        )
        maturity_payload = get_maturity_schedule_handler.handler(
            context=QueryContext(
                user_id="currency-test",
                company_ids=["cacao"],
                permissions={"banking.reports.read"},
                is_service_principal=True,
            ),
            company_id="cacao",
            as_of_date="2026-11-20",
            horizon_days=0,
        )
        aging_payload = get_receivables_aging.handler(
            context=QueryContext(
                user_id="currency-test",
                company_ids=["cacao"],
                permissions={"receivables.reports.read"},
                is_service_principal=True,
            ),
            company_id="cacao",
            as_of_date="2026-11-20",
        )

    assert maturity.ledger_currency is None
    assert "net_outstanding" not in maturity.totals
    assert maturity.totals["by_currency"]["USD"] == {
        "receivable_outstanding": Decimal("100"),
        "payable_outstanding": Decimal("40"),
        "net_outstanding": Decimal("60"),
    }
    assert maturity.totals["by_currency"]["NIO"]["net_outstanding"] == Decimal("350")
    assert maturity_payload["currency"] is None
    assert "net_outstanding" not in maturity_payload["summary"]
    assert Decimal(maturity_payload["summary"]["by_currency"]["USD"]["net_outstanding"]) == Decimal("60")
    assert aging_payload["currency"] is None
    assert Decimal(aging_payload["summary"]["by_currency"]["USD"]["total"]) == Decimal("100")
    assert aging_payload["provenance"]["completeness"]["currency_resolved"] is True
    assert "outstanding_amount" not in subledger.totals
    assert subledger.totals["by_currency"]["NIO"]["outstanding_amount"] == Decimal("350")


def test_unreconciled_bank_totals_are_grouped_by_account_currency(entorno_contable_aislado):
    """Pending statement balances cannot produce a nominal cross-currency total."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8]
    with app.app_context():
        _ensure_currency("USD")
        bank = Bank(name=f"Banco {suffix}")
        database.session.add(bank)
        database.session.flush()
        accounts = {
            code: BankAccount(
                company="cacao",
                bank_id=bank.id,
                account_name=f"Cuenta {code} {suffix}",
                currency=code,
            )
            for code in ("NIO", "USD")
        }
        accounts["UNKNOWN"] = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name=f"Cuenta sin moneda {suffix}",
            currency=None,
        )
        database.session.add_all(accounts.values())
        database.session.flush()
        database.session.add_all(
            [
                BankTransaction(
                    identity_key=f"{suffix}-NIO",
                    bank_account_id=accounts["NIO"].id,
                    posting_date=date(2026, 11, 20),
                    deposit=Decimal("350"),
                    withdrawal=Decimal("0"),
                    is_reconciled=False,
                ),
                BankTransaction(
                    identity_key=f"{suffix}-USD",
                    bank_account_id=accounts["USD"].id,
                    posting_date=date(2026, 11, 20),
                    deposit=Decimal("20"),
                    withdrawal=Decimal("0"),
                    is_reconciled=False,
                ),
                BankTransaction(
                    identity_key=f"{suffix}-UNKNOWN",
                    bank_account_id=accounts["UNKNOWN"].id,
                    posting_date=date(2026, 11, 20),
                    deposit=Decimal("5"),
                    withdrawal=Decimal("0"),
                    is_reconciled=False,
                ),
            ]
        )
        database.session.flush()

        report = get_unreconciled_bank_transactions(
            BankingFilters(company="cacao", date_from=date(2026, 11, 20), date_to=date(2026, 11, 20))
        )
        payload = _report_result(report, "cacao")

    assert report.ledger_currency is None
    assert "incoming_amount" not in report.totals
    assert report.totals["by_currency"]["NIO"]["incoming_amount"] == Decimal("350")
    assert report.totals["by_currency"]["USD"]["incoming_amount"] == Decimal("20")
    assert {row.values["currency"] for row in report.rows} == {"NIO", "USD", None}
    assert report.totals["unresolved_currency"]["incoming_amount"] == Decimal("5")
    assert payload["currency"] is None
    assert payload["summary"]["by_currency"]["USD"]["incoming_amount"] == "20.00000000"
    assert payload["provenance"]["completeness"]["currency_resolved"] is False


def test_bank_transaction_with_missing_account_currency_marks_result_incomplete(entorno_contable_aislado):
    """A nonzero bank amount without account currency is not a complete report."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8]
    with app.app_context():
        bank = Bank(name=f"Banco sin moneda {suffix}")
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name=f"Cuenta sin moneda {suffix}",
            currency=None,
        )
        database.session.add(account)
        database.session.flush()
        database.session.add(
            BankTransaction(
                identity_key=f"{suffix}-UNKNOWN",
                bank_account_id=account.id,
                posting_date=date(2026, 11, 20),
                deposit=Decimal("5"),
                withdrawal=Decimal("0"),
                is_reconciled=False,
            )
        )
        database.session.flush()

        result = get_banking_transactions.handler(
            context=QueryContext(
                user_id="currency-test",
                company_ids=["cacao"],
                permissions={"banking.reports.read"},
                is_service_principal=True,
            ),
            company_id="cacao",
            bank_account_id=account.id,
        )

    assert result["items"][0]["currency"] is None
    assert result["provenance"]["completeness"]["currency_resolved"] is False
    assert result["provenance"]["completeness"]["complete"] is False


def test_inventory_valuation_names_company_currency(entorno_contable_aislado):
    """Inventory valuation amounts are explicitly denominated in company currency."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8]
    with app.app_context():
        _ensure_currency("USD")
        company = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        company.currency = "USD"
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        warehouse = Warehouse(code=f"W-{suffix}", name=f"Bodega #2844 {suffix}", company="cacao")
        database.session.add(warehouse)
        database.session.flush()
        database.session.add(
            StockValuationLayer(
                company="cacao",
                item_code=item.code,
                warehouse=warehouse.code,
                qty=Decimal("2"),
                rate=Decimal("35"),
                stock_value_difference=Decimal("70"),
                remaining_qty=Decimal("2"),
                remaining_stock_value=Decimal("70"),
                voucher_type="stock_entry",
                voucher_id=f"valuation-{suffix}",
                posting_date=date(2026, 11, 20),
            )
        )
        database.session.flush()

        report = get_inventory_valuation(OperationalReportFilters(company="cacao"))
        payload = _report_result(report, "cacao")

    assert report.ledger_currency == "USD"
    assert report.rows[0].values["remaining_stock_value"] == Decimal("70")
    assert payload["currency"] == "USD"
    assert payload["provenance"]["currency"] == "USD"


def test_trial_balance_labels_selected_book_currency(entorno_contable_aislado):
    """A secondary book is labeled in its own configured currency."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _ensure_currency("EUR")
        book = Book(
            entity="cacao",
            code=f"X{uuid4().hex[:8]}",
            name="Libro EUR #2844",
            currency="EUR",
            status="activo",
            is_primary=False,
        )
        database.session.add(book)
        database.session.flush()
        ledger_id = book.id
        result = get_trial_balance.handler(
            context=QueryContext(
                user_id="currency-test",
                company_ids=["cacao"],
                permissions={"accounting.reports.read"},
                is_service_principal=True,
            ),
            company_id="cacao",
            ledger_id=ledger_id,
            date_from="2026-11-01",
            date_to="2026-11-30",
        )

    assert result["currency"] == book.currency
    assert result["provenance"]["currency"] == book.currency
    assert result["provenance"]["ledger_id"] == ledger_id


def test_reconciliation_amounts_preserve_the_allocation_currency(entorno_contable_aislado):
    """Reconciliation summaries keep bank allocation subtotals separate by currency."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8]
    with app.app_context():
        _ensure_currency("USD")
        reconciliation = Reconciliation(company="cacao", recon_date=date(2026, 11, 20), recon_type="bank")
        database.session.add(reconciliation)
        database.session.flush()
        database.session.add_all(
            [
                ReconciliationItem(
                    reconciliation_id=reconciliation.id,
                    reference_type="payment_entry",
                    reference_id=f"payment-nio-{suffix}",
                    source_type="payment_entry",
                    source_id=f"payment-nio-{suffix}",
                    target_type="bank_transaction",
                    target_id=f"statement-nio-{suffix}",
                    amount=Decimal("350"),
                    allocated_amount=Decimal("350"),
                    status="reconciled",
                    currency="NIO",
                ),
                ReconciliationItem(
                    reconciliation_id=reconciliation.id,
                    reference_type="payment_entry",
                    reference_id=f"payment-usd-{suffix}",
                    source_type="payment_entry",
                    source_id=f"payment-usd-{suffix}",
                    target_type="bank_transaction",
                    target_id=f"statement-usd-{suffix}",
                    amount=Decimal("20"),
                    allocated_amount=Decimal("20"),
                    status="reconciled",
                    currency="USD",
                ),
                ReconciliationItem(
                    reconciliation_id=reconciliation.id,
                    reference_type="payment_entry",
                    reference_id=f"payment-unknown-{suffix}",
                    source_type="payment_entry",
                    source_id=f"payment-unknown-{suffix}",
                    target_type="bank_transaction",
                    target_id=f"statement-unknown-{suffix}",
                    amount=Decimal("5"),
                    allocated_amount=Decimal("5"),
                    status="reconciled",
                    currency=None,
                ),
            ]
        )
        database.session.flush()

        report = get_reconciliation_report("cacao", date(2026, 11, 20))

    assert report.ledger_currency is None
    assert "bank_reconciled_amount" not in report.totals
    assert report.totals["bank_reconciled_amount_by_currency"] == {
        "NIO": {"amount": Decimal("350")},
        "USD": {"amount": Decimal("20")},
    }
    bank_rows = [row for row in report.rows if row.values["recon_type"] == "bank"]
    assert {row.values["currency"] for row in bank_rows} == {"NIO", "USD", None}
    assert report.totals["bank_reconciled_amount_unresolved_currency"] == Decimal("5")
    payload = _report_result(report, "cacao")
    assert payload["provenance"]["completeness"]["currency_resolved"] is False
    assert payload["provenance"]["completeness"]["complete"] is False


def test_offsetting_unresolved_aging_rows_remain_unresolved():
    """Preserve missing currency information even when amounts cancel out."""
    from cacao_accounting.reportes.services import ReportRow, _aging_report_totals

    rows = [
        ReportRow(values={"bucket": "0_30", "currency": None, "outstanding_amount": Decimal(amount)})
        for amount in ("10", "-10")
    ]
    totals, currency = _aging_report_totals(rows)
    assert currency is None
    assert totals["unresolved_currency"]["total"] == Decimal("0")
    assert has_unresolved_currency(totals)


def test_banking_pages_rebind_filters_and_currency(entorno_contable_aislado):
    """Paginar y cambiar de cuenta conserva la moneda y nunca reutiliza resultados anteriores."""
    with entorno_contable_aislado.app.app_context():
        _ensure_currency("EUR")
        bank = Bank(name=f"Banco {uuid4().hex[:8]}")
        database.session.add(bank)
        database.session.flush()
        accounts = []
        for currency in ("EUR", "NIO"):
            account = BankAccount(company="cacao", bank_id=bank.id, account_name=currency, currency=currency)
            database.session.add(account)
            database.session.flush()
            accounts.append(account.id)
            for day in (1, 2):
                database.session.add(
                    BankTransaction(
                        identity_key=uuid4().hex,
                        bank_account_id=account.id,
                        posting_date=date(2026, 11, day),
                        deposit=Decimal(day),
                        withdrawal=Decimal("0"),
                        is_reconciled=False,
                    )
                )
        database.session.flush()
        args = dict(
            context=QueryContext(
                user_id="test", company_ids=["cacao"], permissions={"banking.reports.read"}, is_service_principal=True
            ),
            company_id="cacao",
            page_size=1,
            date_from="2026-11-01",
            date_to="2026-11-02",
        )
        query = get_banking_transactions.handler
        page = query(bank_account_id=accounts[0], **args)
        assert page["total_items"] == 2
        assert page["items"][0]["currency"] == "EUR"
        assert Decimal(page["items"][0]["debit"]) == 2
        other = query(bank_account_id=accounts[1], page=2, **args)
        assert other["items"][0]["currency"] == "NIO"
        assert Decimal(other["items"][0]["debit"]) == 1
        args["date_to"] = "2026-11-01"
        assert query(bank_account_id=accounts[1], **args)["total_items"] == 1
