# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Deterministic, bounded analytical services for executive questions."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select

from cacao_accounting.database import (
    Accounts,
    Book,
    Entity,
    ExchangeRate,
    GLEntry,
    PurchaseInvoice,
    SalesInvoice,
    SalesInvoiceItem,
    StockLedgerEntry,
    StockValuationLayer,
    database,
)
from cacao_accounting.document_flow.service import compute_outstanding_amount
from cacao_accounting.ledger_queries import primary_ledger_id
from cacao_accounting.reportes.services import (
    company_primary_currency,
    invoice_amount_in_currency,
    invoice_item_amount_in_currency,
    normalize_account_classification,
)
from cacao_accounting.i18n import _

ALLOWED_METRICS = frozenset({"sales", "purchases", "income", "expenses", "gross_margin"})
ALLOWED_DIMENSIONS = frozenset({"customer", "supplier", "item"})


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value or 0))


def _percentage(current: Decimal, previous: Decimal) -> Decimal | None:
    if previous == 0:
        return None
    return (current - previous) / abs(previous) * Decimal("100")


def _invoice_total(model: Any, company: str, start: date, end: date) -> Decimal:
    query = select(model).where(
        model.company == company,
        model.docstatus == 1,
        model.posting_date >= start,
        model.posting_date <= end,
    )
    currency = company_primary_currency(company)
    return sum(
        (
            (-1 if row.is_return else 1) * invoice_amount_in_currency(row, currency)
            for row in database.session.execute(query).scalars()
        ),
        Decimal("0"),
    )


def _convert_to_ledger_currency(
    amount: Decimal,
    source_currency: str | None,
    target_currency: str | None,
    as_of_date: date,
) -> Decimal:
    """Convierte un importe usando la tasa histórica registrada."""
    if not source_currency or not target_currency or source_currency == target_currency:
        return amount
    rate = (
        database.session.execute(
            select(ExchangeRate)
            .where(
                ExchangeRate.origin == source_currency,
                ExchangeRate.destination == target_currency,
                ExchangeRate.date <= as_of_date,
            )
            .order_by(ExchangeRate.date.desc())
        )
        .scalars()
        .first()
    )
    if rate is not None:
        return amount * _decimal(rate.rate)
    inverse = (
        database.session.execute(
            select(ExchangeRate)
            .where(
                ExchangeRate.origin == target_currency,
                ExchangeRate.destination == source_currency,
                ExchangeRate.date <= as_of_date,
            )
            .order_by(ExchangeRate.date.desc())
        )
        .scalars()
        .first()
    )
    if inverse is not None:
        inv_value = _decimal(inverse.rate)
        if inv_value == 0:
            return Decimal("0")
        return amount / inv_value
    raise ValueError(
        _("No existe tipo de cambio de %(source)s a %(target)s en %(date)s.")
        % {"source": source_currency, "target": target_currency, "date": as_of_date}
    )


def _gl_totals(company: str, start: date, end: date, ledger_id: str | None = None) -> dict[str, Decimal]:
    from cacao_accounting.cancellation_scope import effective_gl_scope

    query = (
        select(GLEntry, Accounts)
        .outerjoin(Accounts, (Accounts.id == GLEntry.account_id) & (Accounts.entity == company))
        .where(
            GLEntry.company == company,
            GLEntry.posting_date >= start,
            GLEntry.posting_date <= end,
            *effective_gl_scope(end),
            GLEntry.is_fiscal_year_closing.is_(False),
        )
    )
    effective_ledger = ledger_id or primary_ledger_id(company)
    if effective_ledger:
        query = query.where(GLEntry.ledger_id == effective_ledger)
    totals = {"income": Decimal("0"), "cost": Decimal("0"), "expense": Decimal("0")}
    for entry, account in database.session.execute(query).all():
        classification = normalize_account_classification(
            getattr(account, "classification", None),
            getattr(account, "account_type", None),
        )
        amount = _decimal(entry.credit) - _decimal(entry.debit)
        if classification in {"ingreso", "income"}:
            totals["income"] += amount
        elif classification in {"costo", "cost"}:
            totals["cost"] -= amount
        elif classification in {"gasto", "expense"}:
            totals["expense"] -= amount
    totals["net_income"] = totals["income"] - totals["cost"] - totals["expense"]
    return totals


def _validate_period(start: date, end: date) -> None:
    """Rechaza un rango invertido antes de consultar o devolver vacío."""
    if start > end:
        raise ValueError(_("La fecha inicial no puede ser posterior a la fecha final."))


def metric_value(company: str, metric: str, start: date, end: date) -> Decimal:
    """Calculate one approved metric for a company and date range."""
    _validate_period(start, end)
    if metric not in ALLOWED_METRICS:
        raise ValueError(_("Métrica no permitida: %(metric)s") % {"metric": metric})
    if metric == "sales":
        return _invoice_total(SalesInvoice, company, start, end)
    if metric == "purchases":
        return _invoice_total(PurchaseInvoice, company, start, end)
    gl = _gl_totals(company, start, end)
    if metric == "income":
        return gl["income"]
    if metric == "expenses":
        return gl["expense"]
    return gl["income"] - gl["cost"]


def _document_base_factor(document: Any) -> Decimal:
    """Devuelve el factor historico de moneda original a moneda base del documento."""
    original = _decimal(getattr(document, "grand_total", None) or getattr(document, "total", None))
    base_value = getattr(document, "base_grand_total", None)
    if base_value is None:
        base_value = getattr(document, "base_total", None)
    if base_value is not None and original != 0:
        return _decimal(base_value) / original
    rate = _decimal(getattr(document, "exchange_rate", None))
    return rate if rate > 0 else Decimal("1")


def _outstanding_in_currency(document: Any, target_currency: str | None, as_of_date: date) -> Decimal:
    """Resolve one open document balance in the configured company currency."""
    amount = _decimal(compute_outstanding_amount(document, as_of_date=as_of_date))
    source_currency = getattr(document, "transaction_currency", None)
    base_currency = getattr(document, "base_currency", None)
    if base_currency:
        amount *= _document_base_factor(document)
        source_currency = base_currency
    if source_currency and target_currency and source_currency != target_currency:
        amount = _convert_to_ledger_currency(
            amount,
            source_currency,
            target_currency,
            getattr(document, "posting_date", None) or as_of_date,
        )
    return -amount if getattr(document, "is_return", False) else amount


def _stock_movement_balances(model: Any, company: str, end: date) -> dict[tuple[Any, ...], tuple[Decimal, Decimal, Decimal]]:
    """Aggregate stock quantity/value movements by voucher through the cutoff date."""
    quantity = model.qty_change if model is StockLedgerEntry else model.qty
    value = model.stock_value_difference
    query = (
        select(
            model.item_code,
            model.warehouse,
            model.voucher_type,
            model.voucher_id,
            model.posting_date,
            func.coalesce(func.sum(quantity), 0),
            func.coalesce(func.sum(value), 0),
            func.coalesce(func.sum(case((quantity != 0, func.coalesce(value, 0)), else_=0)), 0),
        )
        .where(model.company == company, model.posting_date <= end)
        .group_by(model.item_code, model.warehouse, model.voucher_type, model.voucher_id, model.posting_date)
    )
    return {
        tuple(row[:5]): (_decimal(row[5]), _decimal(row[6]), _decimal(row[7])) for row in database.session.execute(query).all()
    }


def _historical_inventory_value(company: str, end: date) -> tuple[Decimal | None, bool]:
    """Return valuation-layer movement total and whether its quantity evidence is complete."""
    source_movements = _stock_movement_balances(StockLedgerEntry, company, end)
    valuation_movements = _stock_movement_balances(StockValuationLayer, company, end)
    for key, (source_qty, source_value, source_nonzero_value) in source_movements.items():
        valuation = valuation_movements.get(key)
        if valuation is None:
            if source_qty or source_value:
                return None, False
            continue
        valuation_qty, valuation_value, valuation_nonzero_value = valuation
        source_zero_value = source_value - source_nonzero_value
        valuation_zero_value = valuation_value - valuation_nonzero_value
        if (
            source_qty != valuation_qty
            or source_nonzero_value != valuation_nonzero_value
            or (source_zero_value and source_zero_value != valuation_zero_value)
        ):
            return None, False
    if any(key not in source_movements and qty for key, (qty, _, _) in valuation_movements.items()):
        return None, False
    total_value = sum((value for _, value, _ in valuation_movements.values()), Decimal("0"))
    return total_value, True


def get_kpi_snapshot(company: str, start: date, end: date, ledger: str | None = None) -> dict[str, Any]:
    """Build a read-only KPI snapshot for a company and date range.

    When *ledger* is provided the GL amounts are filtered by that book and
    all invoice-based totals are converted to the ledger currency so that
    metrics are expressed in a single, explicit currency.
    """
    _validate_period(start, end)
    base_currency = database.session.execute(select(Entity.currency).where(Entity.code == company)).scalar_one_or_none()
    ledger_currency = base_currency
    ledger_id: str | None = None
    if ledger:
        # #1130: el libro debe pertenecer a la compañía; no se acepta un ID
        # ajeno ni un identificador inexistente para etiquetar los KPI con una
        # moneda que no corresponde a los movimientos consultados.
        book = (
            database.session.execute(
                select(Book).where(
                    Book.entity == company,
                    (Book.code == ledger) | (Book.id == ledger),
                )
            )
            .scalars()
            .first()
        )
        if book is None:
            raise ValueError(_("El libro indicado no existe para la compañía solicitada."))
        ledger_id = str(book.id)
        if book.currency:
            ledger_currency = book.currency
    gl = _gl_totals(company, start, end, ledger_id=ledger_id)
    _needs_conversion = ledger_currency and base_currency and ledger_currency != base_currency
    _target = ledger_currency if _needs_conversion else base_currency

    def _to_ledger(amount: Decimal) -> Decimal:
        if not _needs_conversion:
            return amount
        return _convert_to_ledger_currency(amount, base_currency, ledger_currency, end)

    sales = _to_ledger(_invoice_total(SalesInvoice, company, start, end))
    purchases = _to_ledger(_invoice_total(PurchaseInvoice, company, start, end))
    ar_rows = database.session.execute(
        select(SalesInvoice).where(
            SalesInvoice.company == company,
            SalesInvoice.docstatus == 1,
            SalesInvoice.posting_date <= end,
        )
    ).scalars()
    ap_rows = database.session.execute(
        select(PurchaseInvoice).where(
            PurchaseInvoice.company == company,
            PurchaseInvoice.docstatus == 1,
            PurchaseInvoice.posting_date <= end,
        )
    ).scalars()
    ar = _to_ledger(sum((_outstanding_in_currency(row, base_currency, end) for row in ar_rows), Decimal("0")))
    ap = _to_ledger(sum((_outstanding_in_currency(row, base_currency, end) for row in ap_rows), Decimal("0")))
    historical_inventory, inventory_complete = _historical_inventory_value(company, end)
    inventory_value = _to_ledger(historical_inventory) if historical_inventory is not None else None
    return {
        "company_id": company,
        "date_from": start,
        "date_to": end,
        "metrics": {
            "sales": sales,
            "purchases": purchases,
            "income": gl["income"],
            "cost": gl["cost"],
            "expenses": gl["expense"],
            "gross_margin": gl["income"] - gl["cost"],
            "net_income": gl["net_income"],
            "accounts_receivable": ar,
            "accounts_payable": ap,
            "working_capital": ar + inventory_value - ap if inventory_value is not None else None,
            "inventory_value": inventory_value,
        },
        "currency": _target,
        "complete": inventory_complete,
    }


def compare_periods(
    company: str,
    metric: str,
    base_start: date,
    base_end: date,
    compare_start: date,
    compare_end: date,
) -> dict[str, Any]:
    """Compare one approved metric across two date ranges."""
    current = metric_value(company, metric, base_start, base_end)
    previous = metric_value(company, metric, compare_start, compare_end)
    currency = company_primary_currency(company)
    return {
        "metric": metric,
        "currency": currency,
        "base_period": {"date_from": base_start, "date_to": base_end, "value": current},
        "comparison_period": {"date_from": compare_start, "date_to": compare_end, "value": previous},
        "variance": current - previous,
        "variance_percentage": _percentage(current, previous),
        "complete": True,
    }


def get_trend(company: str, metric: str, start: date, end: date) -> list[dict[str, Any]]:
    """Return monthly values for one approved metric."""
    _validate_period(start, end)
    if metric not in ALLOWED_METRICS:
        raise ValueError(_("Métrica no permitida: %(metric)s") % {"metric": metric})
    buckets: list[tuple[date, date]] = []
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        next_month = date(cursor.year + (cursor.month == 12), 1 if cursor.month == 12 else cursor.month + 1, 1)
        bucket_end = min(end, next_month.fromordinal(next_month.toordinal() - 1))
        buckets.append((max(cursor, start), bucket_end))
        cursor = next_month
    currency = company_primary_currency(company)
    return [
        {
            "period": f"{bucket_start:%Y-%m}",
            "date_from": bucket_start,
            "date_to": bucket_end,
            "value": metric_value(company, metric, bucket_start, bucket_end),
            "currency": currency,
        }
        for bucket_start, bucket_end in buckets
        if bucket_start <= bucket_end
    ]


def get_concentration(company: str, dimension: str, start: date, end: date, limit: int = 10) -> list[dict[str, Any]]:
    """Return the largest contributors for an approved dimension."""
    _validate_period(start, end)
    if dimension not in ALLOWED_DIMENSIONS:
        raise ValueError(_("Dimensión no permitida: %(dimension)s") % {"dimension": dimension})
    primary_currency = company_primary_currency(company)
    totals = _concentration_totals(company, dimension, start, end, primary_currency)
    ordered = sorted(totals.items(), key=lambda pair: pair[1], reverse=True)
    grand_total = sum(totals.values(), Decimal("0"))
    return [
        {
            "dimension": dimension,
            "key": key,
            "amount": amount,
            "share_percentage": _share_percentage(amount, grand_total),
            "currency": primary_currency,
        }
        for key, amount in ordered[: max(1, min(limit, 100))]
    ]


def _share_percentage(amount: Decimal, total: Decimal) -> Decimal:
    """Return an item's signed contribution to a concentration total."""
    if total == 0:
        return Decimal("0")
    return amount / total * Decimal("100")


def _concentration_totals(
    company: str, dimension: str, start: date, end: date, primary_currency: str | None = None
) -> defaultdict[str, Decimal]:
    """Aggregate approved invoice values by a concentration dimension."""
    totals: defaultdict[str, Decimal] = defaultdict(Decimal)
    if dimension == "customer":
        rows = database.session.execute(_concentration_invoice_query(SalesInvoice, company, start, end)).scalars()
        for row in rows:
            amount = invoice_amount_in_currency(row, primary_currency or company_primary_currency(company))
            totals[getattr(row, "customer_id") or ""] += -amount if row.is_return else amount
        return totals
    if dimension == "supplier":
        rows = database.session.execute(_concentration_invoice_query(PurchaseInvoice, company, start, end)).scalars()
        for row in rows:
            amount = invoice_amount_in_currency(row, primary_currency or company_primary_currency(company))
            totals[getattr(row, "supplier_id") or ""] += -amount if row.is_return else amount
        return totals
    primary_currency = primary_currency or company_primary_currency(company)
    query = _concentration_item_query(company, start, end)
    for item, invoice in database.session.execute(query).all():
        amount = invoice_item_amount_in_currency(item, invoice, primary_currency)
        totals[item.item_code] += -amount if invoice.is_return else amount
    return totals


def _concentration_invoice_query(model: Any, company: str, start: date, end: date) -> Any:
    """Build the shared invoice query for customer and supplier concentration."""
    return select(model).where(
        model.company == company, model.docstatus == 1, model.posting_date >= start, model.posting_date <= end
    )


def _concentration_item_query(company: str, start: date, end: date) -> Any:
    """Build the sales-item query for item concentration."""
    return (
        select(SalesInvoiceItem, SalesInvoice)
        .join(SalesInvoice, SalesInvoice.id == SalesInvoiceItem.sales_invoice_id)
        .where(
            SalesInvoice.company == company,
            SalesInvoice.docstatus == 1,
            SalesInvoice.posting_date >= start,
            SalesInvoice.posting_date <= end,
        )
    )
