# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de reportes operativos derivados de GL, stock ledger y conciliaciones."""

from __future__ import annotations

from collections import defaultdict
import json
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Sequence, cast

from sqlalchemy import and_, case, func, literal, or_, select
from sqlalchemy.orm import aliased

from cacao_accounting.compras.purchase_reconciliation_service import get_purchase_reconciliation_pending
from cacao_accounting.contabilidad.journal_constants import JOURNAL_REVERSAL_RETRY_PREFIX
from cacao_accounting.database import (
    AccountingPeriod,
    ARAPLedgerEntry,
    ARAPLedgerBookEntry,
    Accounts,
    Batch,
    BankAccount,
    BankTransaction,
    Book,
    Budget,
    BudgetLine,
    CompanyDefaultAccount,
    CompanyParty,
    CostCenter,
    ComprobanteContable,
    DeliveryNote,
    DocumentRelation,
    DocumentTransition,
    Entity,
    FiscalYear,
    GLEntry,
    Item,
    PaymentEntry,
    PaymentTerms,
    Party,
    Project,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    Reconciliation,
    ReconciliationItem,
    DocumentTaxLine,
    DocumentTaxSummary,
    SalesInvoice,
    SalesInvoiceItem,
    Tax,
    TaxTemplateItem,
    SerialNumber,
    StockBin,
    StockEntry,
    StockEntryItem,
    StockLedgerBookEntry,
    StockLedgerEntry,
    StockValuationLayer,
    Unit,
    WithholdingCertificate,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.document_flow.service import compute_outstanding_amount, source_qty_in_base_uom
from cacao_accounting.document_flow.payment import _document_active_at_cutoff
from cacao_accounting.ledger_queries import exclude_cancelled_stock_entries, primary_ledger_id


from cacao_accounting.i18n import _


@dataclass(frozen=True)
class SubledgerFilters:
    """Filtros para subledger AR/AP."""

    company: str
    party_type: str
    party_id: str | None = None
    as_of_date: date | None = None
    include_returns: bool = True
    page: int = 1
    page_size: int = 100
    period_from: str | None = None
    period_to: str | None = None
    open_only: bool = False


@dataclass(frozen=True)
class AgingFilters:
    """Filtros para reporte aging."""

    company: str
    party_type: str
    as_of_date: date
    party_id: str | None = None
    include_returns: bool = True
    period_from: str | None = None
    period_to: str | None = None


@dataclass(frozen=True)
class MaturityFilters:
    """Filtros para cronograma de vencimientos calculado desde términos de pago."""

    company: str
    as_of_date: date
    party_type: str | None = None
    party_id: str | None = None
    horizon_days: int = 365
    page: int = 1
    page_size: int = 100
    period_from: str | None = None
    period_to: str | None = None


@dataclass(frozen=True)
class KardexFilters:
    """Filtros para Kardex."""

    company: str
    item_code: str | None = None
    warehouse: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    page: int = 1
    page_size: int = 100
    period_from: str | None = None
    period_to: str | None = None


@dataclass(frozen=True)
class BankingFilters:
    """Filtros para reportes bancarios."""

    company: str
    bank_account_id: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    as_of_date: date | None = None
    page: int = 1
    page_size: int = 100
    period_from: str | None = None
    period_to: str | None = None


@dataclass(frozen=True)
class OperationalReportFilters:
    """Filtros comunes para reportes operativos."""

    company: str
    date_from: date | None = None
    date_to: date | None = None
    party_id: str | None = None
    item_code: str | None = None
    warehouse: str | None = None
    page: int = 1
    page_size: int = 100
    period_from: str | None = None
    period_to: str | None = None


@dataclass(frozen=True)
class FinancialReportFilters:
    """Filtros comunes para reportes financieros del libro mayor."""

    company: str
    ledger: str | None = None
    accounting_period: str | None = None
    period_from: str | None = None
    period_to: str | None = None
    voucher_number: str | None = None
    account_code: str | None = None
    account_from: str | None = None
    account_to: str | None = None
    cost_center_code: str | None = None
    unit_code: str | None = None
    project_code: str | None = None
    party_type: str | None = None
    party_id: str | None = None
    voucher_type: str | None = None
    status: str | None = None
    include_cancellations: bool = False
    include_running_balance: bool = False
    include_closing: bool = False
    page: int = 1
    page_size: int = 100
    sort_by: str = "posting_date"
    sort_dir: str = "asc"
    export_all: bool = False
    include_descendants: bool = False
    budget_code: str | None = None


@dataclass(frozen=True)
class ReconciliationFilters:
    """Dimensiones de la matriz independiente de submayores contra GL."""

    company: str
    ledger: str | None = None
    accounting_period: str | None = None
    as_of_date: date | None = None
    currency: str | None = None
    period_from: str | None = None
    period_to: str | None = None


@dataclass(frozen=True)
class ReportRow:
    """Fila generica de reporte."""

    values: dict[str, Any]
    source_id: str | None = None


@dataclass(frozen=True)
class PaginatedReport:
    """Reporte paginado simple."""

    rows: list[ReportRow]
    totals: dict[str, Any]
    columns: list[str] | None = None
    total_rows: int = 0
    page: int = 1
    page_size: int = 0
    ledger_currency: str | None = None


@dataclass(frozen=True)
class AgingReport:
    """Reporte aging con buckets fijos."""

    rows: list[ReportRow]
    totals: dict[str, Any]
    columns: list[str] | None = None
    ledger_currency: str | None = None


def _decimal_value(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _currency_totals(rows: Sequence[ReportRow], fields: Sequence[str]) -> dict[str, Any]:
    """Return amount totals grouped by each row's explicit currency."""
    grouped: dict[str, dict[str, Decimal]] = {}
    unresolved = {field: Decimal("0") for field in fields}
    for row in rows:
        currency = row.values.get("currency")
        target = grouped.setdefault(str(currency), {field: Decimal("0") for field in fields}) if currency else None
        for field in fields:
            amount = _decimal_value(row.values.get(field))
            if target is None:
                unresolved[field] += amount
            else:
                target[field] += amount
    result: dict[str, Any] = {"by_currency": grouped}
    if any(unresolved.values()):
        result["unresolved_currency"] = unresolved
    known_currencies = {str(row.values["currency"]) for row in rows if row.values.get("currency")}
    if len(known_currencies) == 1 and not any(unresolved.values()):
        result.update(grouped[next(iter(known_currencies))])
    elif not rows:
        result.update({field: Decimal("0") for field in fields})
    return result


def _single_row_currency(rows: Sequence[ReportRow]) -> str | None:
    """Return a report currency only when every monetary row agrees on one code."""
    currencies = {str(row.values["currency"]) for row in rows if row.values.get("currency")}
    unresolved = any(row.values.get("currency") is None for row in rows)
    return next(iter(currencies)) if len(currencies) == 1 and not unresolved else None


def company_primary_currency(company: str) -> str:
    """Return the configured functional currency for an operational report."""
    currency = database.session.execute(select(Entity.currency).where(Entity.code == company)).scalar_one_or_none()
    if not currency:
        raise ValueError(_("La compañía requiere una moneda funcional configurada."))
    return str(currency)


def company_primary_ledger_currency(company: str) -> str:
    """Return the currency in which the primary book stores its GL amounts."""
    ledger_id = primary_ledger_id(company)
    ledger_currency = database.session.execute(select(Book.currency).where(Book.id == ledger_id)).scalar_one_or_none()
    return str(ledger_currency) if ledger_currency else company_primary_currency(company)


def _invoice_item_amount_source(item: Any, invoice: Any) -> tuple[Decimal, str | None]:
    """Resolve a line amount and the currency explicitly attached to that amount."""
    base_amount = getattr(item, "base_amount", None)
    base_currency = getattr(invoice, "base_currency", None)
    if base_amount is not None and base_currency:
        return _decimal_value(base_amount), str(base_currency)

    transaction_amount = getattr(item, "amount", None)
    if transaction_amount is None:
        if base_amount is not None:
            raise ValueError(_("El comprobante requiere moneda base para convertir sus líneas."))
        return Decimal("0"), None

    transaction_currency = getattr(invoice, "transaction_currency", None)
    if not transaction_currency:
        raise ValueError(_("La factura requiere una moneda transaccional explícita."))
    return _decimal_value(transaction_amount), str(transaction_currency)


def _apply_invoice_exchange_rate(
    amount: Decimal, source_currency: str, invoice: Any, target_currency: str
) -> tuple[Decimal, str]:
    """Use the exchange rate persisted on the invoice when converting a transaction amount."""
    transaction_currency = getattr(invoice, "transaction_currency", None)
    base_currency = getattr(invoice, "base_currency", None)
    exchange_rate = getattr(invoice, "exchange_rate", None)
    if not transaction_currency or not base_currency or exchange_rate is None:
        return amount, source_currency
    is_transaction_to_base = source_currency == transaction_currency
    is_base_to_transaction = source_currency == base_currency and target_currency == transaction_currency
    if not is_transaction_to_base and not is_base_to_transaction:
        return amount, source_currency
    rate = _decimal_value(exchange_rate)
    if rate <= 0:
        raise ValueError(_("El tipo de cambio debe ser positivo."))
    if is_transaction_to_base:
        return amount * rate, str(base_currency)
    return amount / rate, str(transaction_currency)


def _convert_report_amount(amount: Decimal, source: str, target: str, base: str | None, posting_date: Any) -> Decimal:
    """Convert a report amount with registered historical rates or fail explicitly."""
    from cacao_accounting.document_flow.currency_resolver import (
        CurrencyResolverError,
        MissingConversionRateError,
        convert_currency_amount,
        convert_currency_amount_via_base,
    )

    if not posting_date:
        raise ValueError(_("La fecha de contabilización es inválida."))
    try:
        return convert_currency_amount(amount, source, target, posting_date)
    except MissingConversionRateError as direct_error:
        if not base:
            raise ValueError(str(direct_error)) from direct_error
        try:
            return convert_currency_amount_via_base(amount, source, target, base, posting_date)
        except CurrencyResolverError as base_error:
            raise ValueError(str(base_error)) from base_error


def invoice_item_amount_in_currency(item: Any, invoice: Any, target_currency: str) -> Decimal:
    """Return an invoice item amount in one explicit currency using its historical rate."""
    from cacao_accounting.currency_precision import quantize_currency_amount

    amount, source_currency = _invoice_item_amount_source(item, invoice)
    if source_currency is not None and source_currency != target_currency:
        amount, source_currency = _apply_invoice_exchange_rate(amount, source_currency, invoice, target_currency)
        if source_currency != target_currency:
            amount = _convert_report_amount(
                amount,
                source_currency,
                target_currency,
                getattr(invoice, "base_currency", None),
                getattr(invoice, "posting_date", None),
            )
    return quantize_currency_amount(amount, target_currency)


def invoice_amount_in_currency(invoice: Any, target_currency: str) -> Decimal:
    """Return an invoice total in one explicit currency using its historical rate."""
    from cacao_accounting.currency_precision import quantize_currency_amount

    base_amount = getattr(invoice, "base_grand_total", None)
    if base_amount is None:
        base_amount = getattr(invoice, "base_total", None)
    if base_amount is not None:
        amount = _decimal_value(base_amount)
        source_currency = getattr(invoice, "base_currency", None)
        if not source_currency:
            raise ValueError(_("La factura requiere moneda base para interpretar su total base."))
        source_currency = str(source_currency)
    else:
        amount = _decimal_value(getattr(invoice, "grand_total", None) or getattr(invoice, "total", None))
        source_currency = getattr(invoice, "transaction_currency", None)
        if not source_currency:
            raise ValueError(_("La factura requiere una moneda transaccional explÃ­cita."))
        source_currency = str(source_currency)

    if source_currency != target_currency:
        amount, source_currency = _apply_invoice_exchange_rate(amount, source_currency, invoice, target_currency)
        if source_currency != target_currency:
            amount = _convert_report_amount(
                amount,
                source_currency,
                target_currency,
                getattr(invoice, "base_currency", None),
                getattr(invoice, "posting_date", None),
            )
    return quantize_currency_amount(amount, target_currency)


_CLASSIFICATION_ALIASES = {
    "activos": "activo",
    "pasivos": "pasivo",
    "ingresos": "ingreso",
    "costos": "costo",
    "gastos": "gasto",
    "assets": "asset",
    "liabilities": "liability",
    "equities": "equity",
    "incomes": "income",
    "costs": "cost",
    "expenses": "expense",
}

KNOWN_ACCOUNT_CLASSIFICATIONS = frozenset(
    {
        "activo",
        "asset",
        "pasivo",
        "liability",
        "patrimonio",
        "equity",
        "ingreso",
        "income",
        "costo",
        "cost",
        "gasto",
        "expense",
    }
)

#: Tipos de cuenta que identifican un costo de ventas o de servicio aunque la
#: clasificación histórica del catálogo los haya registrado como gasto.
COST_ACCOUNT_TYPES = frozenset({"cost_of_goods_sold", "cost_of_service"})

#: Clasificaciones cuyo saldo natural es deudor.
DEBIT_POSITIVE_CLASSIFICATIONS = frozenset({"activo", "asset", "costo", "cost", "gasto", "expense"})


def normalize_account_classification_value(value: str | None) -> str | None:
    """Normaliza un valor de clasificación al token canónico reconocido.

    Devuelve ``None`` cuando el valor está vacío o no pertenece a la lista
    permitida, de modo que alta y edición de cuentas validen contra la misma
    lista que usan los reportes financieros.
    """
    normalized = (value or "").strip().lower()
    if not normalized:
        return None
    return _CLASSIFICATION_ALIASES.get(normalized, normalized)


def account_classification_is_known(value: str | None) -> bool:
    """Indica si un valor de clasificación es reconocido por los reportes."""
    return normalize_account_classification_value(value) in KNOWN_ACCOUNT_CLASSIFICATIONS


def account_classification_filter_values(value: str) -> set[str]:
    """Return recognized persisted spellings for the same accounting classification."""
    normalized = normalize_account_classification_value(value)
    groups = (
        {"activo", "asset"},
        {"pasivo", "liability"},
        {"patrimonio", "equity"},
        {"ingreso", "income"},
        {"costo", "cost"},
        {"gasto", "expense"},
    )
    group = next((group for group in groups if normalized in group), set())
    return group | {alias for alias, canonical in _CLASSIFICATION_ALIASES.items() if canonical in group}


def normalize_account_classification(classification: str | None, account_type: str | None = None) -> str:
    """Resuelve la clasificación contable que usan los reportes financieros.

    Los tipos de cuenta de costo de ventas y costo de servicio prevalecen sobre
    la clasificación histórica, de modo que los catálogos que registraron esas
    cuentas como ``Expense`` se presenten en la sección de costos sin modificar
    los datos maestros ni los asientos ya publicados. En los demás casos se usa
    la clasificación normalizada y, si no existe, se devuelve una cadena vacía.
    """
    normalized_type = (account_type or "").strip().lower()
    if normalized_type in COST_ACCOUNT_TYPES:
        return "cost"
    return normalize_account_classification_value(classification) or ""


def account_classification_is_debit_positive(value: str | None) -> bool:
    """Indica si una clasificación acumula su saldo natural en el debe."""
    return normalize_account_classification_value(value) in DEBIT_POSITIVE_CLASSIFICATIONS


def _normalize_account_classification(account: Accounts | None) -> str:
    """Normaliza clasificación y tipo de cuenta para reportes financieros."""
    if account is None:
        return ""
    return normalize_account_classification(account.classification, account.account_type)


def _payment_allocations(document: Any, as_of_date: date | None) -> Decimal:
    """Sum legacy allocations that were effective at the requested cutoff."""
    from cacao_accounting.document_flow.payment import _document_payment_references

    return sum(
        (
            _decimal_value(reference.allocated_amount)
            for reference in _document_payment_references(document, as_of_date=as_of_date)
        ),
        Decimal("0"),
    )


def _document_base_factor(document: Any) -> Decimal:
    """Obtiene el factor histórico de moneda original a moneda base del documento."""
    original = _decimal_value(getattr(document, "grand_total", None) or getattr(document, "total", None))
    base_value = getattr(document, "base_grand_total", None)
    if base_value is None:
        base_value = getattr(document, "base_total", None)
    if base_value is not None and original != 0:
        return _decimal_value(base_value) / original
    rate = _decimal_value(getattr(document, "exchange_rate", None))
    return rate if rate > 0 else Decimal("1")


def _document_sign(document: Any) -> Decimal:
    """Return the accounting sign for credit-note and return subtypes."""
    document_type = str(getattr(document, "document_type", "") or "").lower()
    is_credit = bool(getattr(document, "is_return", False)) or "credit_note" in document_type or "return" in document_type
    return Decimal("-1") if is_credit else Decimal("1")


def _subledger_document_query(filters: SubledgerFilters, effective_as_of: date) -> tuple[str, Any, Any]:
    """Build the AR/AP document query for the requested party type and date."""
    if filters.party_type == "customer":
        document_type = "sales_invoice"
        document_model = SalesInvoice
        query = select(SalesInvoice).filter_by(company=filters.company)
        query = query.where(_document_active_at_cutoff(SalesInvoice, effective_as_of))
        query = query.where(
            or_(
                SalesInvoice.reversal_of.is_(None),
                SalesInvoice.reversal_of == "",
                SalesInvoice.is_return.is_(True),
                SalesInvoice.document_type.in_(("sales_credit_note", "sales_debit_note", "sales_return")),
            )
        )
        if filters.party_id:
            query = query.filter_by(customer_id=filters.party_id)
    elif filters.party_type == "supplier":
        document_type = "purchase_invoice"
        document_model = PurchaseInvoice
        query = select(PurchaseInvoice).filter_by(company=filters.company)
        query = query.where(_document_active_at_cutoff(PurchaseInvoice, effective_as_of))
        query = query.where(
            or_(
                PurchaseInvoice.reversal_of.is_(None),
                PurchaseInvoice.reversal_of == "",
                PurchaseInvoice.is_return.is_(True),
                PurchaseInvoice.document_type == "purchase_credit_note",
                PurchaseInvoice.document_type == "purchase_debit_note",
            )
        )
        if filters.party_id:
            query = query.filter_by(supplier_id=filters.party_id)
    else:
        raise ValueError(_("El subledger solo soporta customer o supplier."))

    query = query.where(document_model.posting_date <= effective_as_of)
    if not filters.include_returns:
        query = query.where(document_model.is_return.is_(False))
    return document_type, document_model, query


def _ledger_document_open_amount(document: Any, effective_as_of: date) -> Decimal | None:
    """Return a document's unnetted ledger balance when it has an opening row."""
    document_type = str(getattr(document, "document_type", "") or "")
    document_id = str(getattr(document, "id", ""))
    ledger_balance = database.session.execute(
        select(func.sum(ARAPLedgerEntry.document_amount)).where(
            ARAPLedgerEntry.document_type == document_type,
            ARAPLedgerEntry.document_id == document_id,
            ARAPLedgerEntry.posting_date <= effective_as_of,
        )
    ).scalar_one_or_none()
    if ledger_balance is None:
        return None

    opening_exists = database.session.execute(
        select(ARAPLedgerEntry.id)
        .where(
            ARAPLedgerEntry.document_type == document_type,
            ARAPLedgerEntry.document_id == document_id,
            ARAPLedgerEntry.event_type == "opening",
        )
        .limit(1)
    ).scalar_one_or_none()
    if opening_exists is None:
        return None

    from cacao_accounting.document_flow.payment import _document_payment_references

    represented_payment_ids = set(
        database.session.execute(
            select(ARAPLedgerEntry.reference_id).where(
                ARAPLedgerEntry.document_type == document_type,
                ARAPLedgerEntry.document_id == document_id,
                ARAPLedgerEntry.event_type == "allocation",
                ARAPLedgerEntry.posting_date <= effective_as_of,
            )
        ).scalars()
    )
    pending_amount = sum(
        (
            _decimal_value(reference.allocated_amount)
            for reference in _document_payment_references(document, as_of_date=effective_as_of)
            if str(reference.payment_id) not in represented_payment_ids
        ),
        Decimal("0"),
    )
    balance = _document_sign(document) * _decimal_value(ledger_balance) - pending_amount
    return max(balance, Decimal("0"))


def _has_overapplied_purchase_credit(document: Any, effective_as_of: date) -> bool:
    """Detect a historical purchase-credit relation larger than its source's open AP."""
    document_type = str(getattr(document, "document_type", "") or "")
    if document_type == "purchase_invoice":
        source_id = str(document.id)
    elif document_type == "purchase_credit_note":
        source_id = str(getattr(document, "reversal_of", None) or "")
    else:
        return False
    if not source_id:
        return False

    from cacao_accounting.document_flow.payment import _cutoff_exclusive_start, _relation_active_at_cutoff

    source = database.session.get(PurchaseInvoice, source_id)
    if source is None or source.document_type != "purchase_invoice":
        return False
    relation_amount = database.session.execute(
        select(func.sum(DocumentRelation.amount)).where(
            DocumentRelation.source_type == "purchase_invoice",
            DocumentRelation.source_id == source_id,
            DocumentRelation.target_type == "purchase_credit_note",
            DocumentRelation.relation_type == "invoice_reversal",
            _relation_active_at_cutoff(effective_as_of),
            DocumentRelation.created < _cutoff_exclusive_start(effective_as_of),
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == source.company),
        )
    ).scalar_one()
    source_open_amount = _ledger_document_open_amount(source, effective_as_of)
    return source_open_amount is not None and _decimal_value(relation_amount) > source_open_amount


def _party_labels_by_ids(party_ids: set[str]) -> dict[str, tuple[str, str]]:
    """Resuelve códigos y etiquetas legibles de terceros evitando exponer ULIDs."""
    ids = {party_id for party_id in party_ids if party_id}
    if not ids:
        return {}
    return {
        str(party.id): (party.code or party.name or "—", _party_display_label(party))
        for party in database.session.execute(select(Party).where(Party.id.in_(ids))).scalars()
    }


def _subledger_party_labels(query: Any) -> dict[str, tuple[str, str]]:
    """Resolve a short party code and full display label for subledger rows."""
    party_ids = {
        getattr(document, "customer_id", None) or getattr(document, "supplier_id", None)
        for document in database.session.execute(query).scalars()
    }
    return _party_labels_by_ids({str(party_id) for party_id in party_ids if party_id is not None})


def _party_display_label(party: Party) -> str:
    """Return a readable party code and name for human-facing reports."""
    if party.code and party.name:
        return f"{party.code} - {party.name}"
    return party.code or party.name or "—"


def _subledger_document_amounts(
    document: Any,
    document_type: str,
    company: str,
    effective_as_of: date,
) -> tuple[Decimal, Decimal]:
    """Resolve paid and outstanding amounts from ledger or legacy allocations."""
    del company
    original_amount = _decimal_value(document.grand_total)
    preserve_ledger_balance = _has_overapplied_purchase_credit(document, effective_as_of)
    ledger_document_type = (
        str(getattr(document, "document_type", None) or document_type) if preserve_ledger_balance else document_type
    )
    ledger_balance = database.session.execute(
        select(func.sum(ARAPLedgerEntry.document_amount)).where(
            ARAPLedgerEntry.document_type == ledger_document_type,
            ARAPLedgerEntry.document_id == str(document.id),
            ARAPLedgerEntry.posting_date <= effective_as_of,
        )
    ).scalar_one_or_none()
    opening_exists = database.session.execute(
        select(ARAPLedgerEntry.id)
        .where(
            ARAPLedgerEntry.document_type == ledger_document_type,
            ARAPLedgerEntry.document_id == str(document.id),
            ARAPLedgerEntry.event_type == "opening",
        )
        .limit(1)
    ).scalar_one_or_none()
    if ledger_balance is not None and opening_exists is not None:
        from cacao_accounting.document_flow.payment import _document_payment_references

        represented_payment_ids = set(
            database.session.execute(
                select(ARAPLedgerEntry.reference_id).where(
                    ARAPLedgerEntry.document_type == ledger_document_type,
                    ARAPLedgerEntry.document_id == str(document.id),
                    ARAPLedgerEntry.event_type == "allocation",
                    ARAPLedgerEntry.posting_date <= effective_as_of,
                )
            ).scalars()
        )
        pending_references = [
            reference
            for reference in _document_payment_references(document, as_of_date=effective_as_of)
            if str(reference.payment_id) not in represented_payment_ids
        ]
        pending_amount = sum((_decimal_value(reference.allocated_amount) for reference in pending_references), Decimal("0"))
        # #1116: una devolución abre con document_amount negativo. Se orienta el
        # saldo del ledger a la magnitud del documento para no contar el pago dos
        # veces; el signo de presentación se aplica una sola vez en _subledger_row.
        oriented_balance = _document_sign(document) * _decimal_value(ledger_balance)
        outstanding = (
            max(oriented_balance - pending_amount, Decimal("0"))
            if preserve_ledger_balance
            else compute_outstanding_amount(document, as_of_date=effective_as_of)
        )
        paid = max(original_amount - oriented_balance + pending_amount, Decimal("0"))
        return paid, outstanding
    return (
        _payment_allocations(document, effective_as_of),
        compute_outstanding_amount(document, as_of_date=effective_as_of),
    )


def _subledger_row(
    document: Any,
    document_type: str,
    party_labels: dict[str, tuple[str, str]],
    effective_as_of: date,
    company: str,
) -> tuple[ReportRow, Decimal, Decimal, Decimal]:
    """Build one subledger row and its signed totals."""
    party_reference_id = getattr(document, "customer_id", None) or getattr(document, "supplier_id", None)
    sign = _document_sign(document)
    base_factor = _document_base_factor(document)
    original = sign * _decimal_value(document.grand_total) * base_factor
    paid_original, outstanding_original = _subledger_document_amounts(document, document_type, company, effective_as_of)
    paid = sign * paid_original * base_factor
    outstanding = sign * outstanding_original * base_factor
    party_code, party_display = (
        party_labels.get(str(party_reference_id), ("—", "—")) if party_reference_id is not None else (None, None)
    )
    document_label = getattr(document, "document_no", None) or "—"
    return (
        ReportRow(
            values={
                "document_type": getattr(document, "document_type", None) or document_type,
                "document_family": document_type,
                "document_id": document_label,
                "document_no": document_label,
                "posting_date": document.posting_date,
                "party_id": party_code,
                "party_reference_id": party_display,
                "original_amount": original,
                "paid_amount": paid,
                "applied_amount": original - outstanding,
                "adjustment_amount": original - outstanding - paid,
                "outstanding_amount": outstanding,
                "transaction_currency": document.transaction_currency,
                "currency": document.base_currency or document.transaction_currency,
                "__voucher_id": str(document.id),
            },
            source_id=str(document.id),
        ),
        original,
        paid,
        outstanding,
    )


def _payment_base_factor(payment: PaymentEntry, amount: Decimal) -> Decimal:
    """Resolve the posted payment's transaction-to-company currency factor."""
    base_amount = payment.base_paid_amount or payment.base_received_amount
    if base_amount is not None and amount:
        return _decimal_value(base_amount) / amount
    rate = _decimal_value(payment.exchange_rate)
    return rate if rate > 0 else Decimal("1")


def _payment_ledger_balances(filters: SubledgerFilters, effective_as_of: date) -> dict[str, tuple[Decimal, Decimal]]:
    """Return signed payment openings and balances from the AR/AP ledger at cutoff."""
    query = select(
        ARAPLedgerEntry.document_id,
        func.sum(case((ARAPLedgerEntry.event_type == "opening", ARAPLedgerEntry.document_amount), else_=0)),
        func.sum(ARAPLedgerEntry.document_amount),
    ).where(
        ARAPLedgerEntry.company == filters.company,
        ARAPLedgerEntry.party_type == filters.party_type,
        ARAPLedgerEntry.document_type == "payment_entry",
        ARAPLedgerEntry.posting_date <= effective_as_of,
    )
    if filters.party_id:
        query = query.where(ARAPLedgerEntry.party_id == filters.party_id)
    return {
        str(document_id): (_decimal_value(opening), _decimal_value(balance))
        for document_id, opening, balance in database.session.execute(query.group_by(ARAPLedgerEntry.document_id))
    }


def _payment_subledger_rows(
    filters: SubledgerFilters,
    effective_as_of: date,
    party_labels: dict[str, tuple[str, str]],
) -> list[tuple[ReportRow, Decimal, Decimal, Decimal]]:
    """Build signed payment rows from posted AR/AP ledger openings."""
    payment_balances = _payment_ledger_balances(filters, effective_as_of)
    if not payment_balances:
        return []
    query = select(PaymentEntry).where(
        PaymentEntry.id.in_(list(payment_balances)),
        PaymentEntry.company == filters.company,
        PaymentEntry.party_type == filters.party_type,
        PaymentEntry.payment_type.in_(("pay", "receive")),
    )
    if filters.party_id:
        query = query.where(PaymentEntry.party_id == filters.party_id)

    rows: list[tuple[ReportRow, Decimal, Decimal, Decimal]] = []
    for payment in database.session.execute(query.order_by(PaymentEntry.posting_date, PaymentEntry.id)).scalars():
        opening_amount, ledger_balance = payment_balances[str(payment.id)]
        if opening_amount == 0:
            continue
        rows.append(_payment_subledger_row(payment, opening_amount, ledger_balance, party_labels))
    return rows


def _payment_subledger_row(
    payment: PaymentEntry,
    opening_amount: Decimal,
    ledger_balance: Decimal,
    party_labels: dict[str, tuple[str, str]],
) -> tuple[ReportRow, Decimal, Decimal, Decimal]:
    """Build one signed payment row in the report's company currency."""
    amount = _decimal_value(payment.paid_amount or payment.received_amount)
    factor = _payment_base_factor(payment, amount)
    original = (Decimal("1") if opening_amount > 0 else Decimal("-1")) * amount * factor
    outstanding = ledger_balance * factor
    paid = original - outstanding
    party_id = str(payment.party_id or "")
    party_code, party_display = party_labels.get(
        party_id,
        (payment.party_name or "—", payment.party_name or "—"),
    )
    document_label = payment.document_no or "—"
    row = ReportRow(
        values={
            "document_type": "payment_entry",
            "document_family": "payment_entry",
            "document_id": document_label,
            "document_no": document_label,
            "posting_date": payment.posting_date,
            "party_id": party_code,
            "party_reference_id": party_display or None,
            "original_amount": original,
            "paid_amount": paid,
            "applied_amount": original - outstanding,
            "adjustment_amount": original - outstanding - paid,
            "outstanding_amount": outstanding,
            "transaction_currency": payment.currency,
            "currency": payment.base_currency or payment.currency,
            "__voucher_id": str(payment.id),
        },
        source_id=str(payment.id),
    )
    return row, original, paid, outstanding


def _subledger_totals(rows: list[tuple[ReportRow, Decimal, Decimal, Decimal]]) -> dict[str, Any]:
    """Aggregate signed subledger values without adding unlike currencies."""
    report_rows = [row for row, _original, _paid, _outstanding in rows]
    grouped: dict[str, dict[str, Decimal]] = {}
    unresolved = {
        field: Decimal("0")
        for field in ("original_amount", "paid_amount", "applied_amount", "adjustment_amount", "outstanding_amount")
    }
    for row, original, paid, outstanding in rows:
        currency = row.values.get("currency")
        amounts = {
            "original_amount": original,
            "paid_amount": paid,
            "applied_amount": original - outstanding,
            "adjustment_amount": original - outstanding - paid,
            "outstanding_amount": outstanding,
        }
        if not currency:
            for field, amount in amounts.items():
                unresolved[field] += amount
            continue
        target = grouped.setdefault(str(currency), {field: Decimal("0") for field in amounts})
        for field, amount in amounts.items():
            target[field] += amount
    totals: dict[str, Any] = {"by_currency": grouped}
    if any(unresolved.values()):
        totals["unresolved_currency"] = unresolved
    currency = _single_row_currency(report_rows)
    if currency:
        totals.update(grouped[currency])
    elif not rows:
        totals.update(unresolved)
    return totals


def get_ar_ap_subledger(filters: SubledgerFilters) -> PaginatedReport:
    """Devuelve subledger AR/AP basado en documentos y aplicaciones de pago.

    Todas las columnas comparten el mismo corte: cuando ``as_of_date`` no se
    indica se usa ``date.today()`` de forma explicita para que documentos,
    aplicaciones de pago y outstanding sean consistentes entre si.
    """
    effective_as_of = filters.as_of_date if filters.as_of_date is not None else date.today()
    document_type, document_model, query = _subledger_document_query(filters, effective_as_of)
    amounts: list[tuple[ReportRow, Decimal, Decimal, Decimal]] = []
    party_labels = _subledger_party_labels(query)
    for document in database.session.execute(query.order_by(document_model.posting_date)).scalars():
        amounts.append(_subledger_row(document, document_type, party_labels, effective_as_of, filters.company))
    amounts.extend(_payment_subledger_rows(filters, effective_as_of, party_labels))
    if filters.open_only:
        amounts = [amount for amount in amounts if amount[3] != 0]

    return PaginatedReport(
        rows=[amounts[0] for amounts in amounts],
        totals=_subledger_totals(amounts),
        columns=[
            "document_type",
            "document_no",
            "posting_date",
            "party_id",
            "party_reference_id",
            "original_amount",
            "paid_amount",
            "applied_amount",
            "adjustment_amount",
            "outstanding_amount",
            "transaction_currency",
            "currency",
        ],
        ledger_currency=_single_row_currency([row for row, _original, _paid, _outstanding in amounts]),
    )


def _convert_to_ledger_currency(
    amount: Decimal,
    source_currency: str | None,
    target_currency: str | None,
    as_of_date: date,
) -> Decimal:
    """Convierte un importe de ``source_currency`` a ``target_currency`` usando la tasa histórica.

    Si alguna moneda es ``None`` o ambas coinciden, devuelve el importe sin
    conversión.  Si no existe tasa registrada en la fecha exacta, busca la
    tasa inversa y aplica su recíproco.  Si no hay tasa disponible se
    levanta ``ValueError`` para que el llamador pueda decidir si separar
    por moneda.
    """
    if not source_currency or not target_currency or source_currency == target_currency:
        return amount
    from cacao_accounting.document_flow.currency_resolver import CurrencyResolverError, resolve_conversion_rate

    try:
        rate = resolve_conversion_rate(source_currency, target_currency, as_of_date)
    except CurrencyResolverError as exc:
        raise ValueError(str(exc)) from exc
    return amount * rate


def _reconciliation_gl_amount(
    company: str,
    ledger_id: str,
    account_ids: Sequence[str],
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    currency: str | None = None,
) -> Decimal:
    """Calcula el saldo GL filtrando todas las dimensiones contables."""
    if not account_ids:
        return Decimal("0")
    from cacao_accounting.cancellation_scope import effective_gl_scope

    query = select(func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0)).where(
        GLEntry.company == company,
        GLEntry.ledger_id == ledger_id,
        GLEntry.account_id.in_(list(account_ids)),
        *effective_gl_scope(date_to),
    )
    if date_from is not None:
        query = query.where(GLEntry.posting_date >= date_from)
    if date_to is not None:
        query = query.where(GLEntry.posting_date <= date_to)
    if currency:
        # Legacy GL rows did not persist ``company_currency``.  They belong to
        # the selected functional-currency ledger and must remain visible;
        # foreign-currency ledgers are rejected by the caller before this path.
        query = query.where(or_(GLEntry.company_currency == currency, GLEntry.company_currency.is_(None)))
    return _decimal_value(database.session.execute(query).scalar_one())


def _account_reference_label(account_ids: Sequence[str]) -> str:
    """Resuelve IDs de cuenta a referencias legibles sin exponer ULIDs."""
    ids = {str(account_id) for account_id in account_ids if account_id}
    if not ids:
        return "—"
    accounts = database.session.execute(select(Accounts.id, Accounts.code, Accounts.name).where(Accounts.id.in_(ids))).all()
    labels_by_id = {str(account_id): f"{code or ''} - {name or ''}".strip(" -") or "—" for account_id, code, name in accounts}
    return ", ".join(sorted({labels_by_id.get(account_id, "—") for account_id in ids}))


def _reconciliation_row(
    area: str,
    account_ids: Sequence[str],
    subledger_amount: Decimal,
    gl_amount: Decimal,
    *,
    basis: str,
    currency: str | None,
    note: str | None = None,
) -> ReportRow:
    """Construye una fila con diferencia explícita y trazabilidad de cuentas."""
    difference = subledger_amount - gl_amount
    return ReportRow(
        values={
            "area": area,
            "basis": basis,
            "account_ids": _account_reference_label(account_ids),
            "__account_ids": ",".join(sorted(set(account_ids))),
            "subledger_amount": subledger_amount,
            "gl_control_amount": gl_amount,
            "difference": difference,
            "currency": currency or "—",
            "status": "reconciled" if difference == 0 else "difference",
            "note": note or "",
        }
    )


@dataclass(frozen=True)
class _ReconciliationContext:
    """Filtros y configuración resueltos para la matriz de conciliación."""

    filters: ReconciliationFilters
    ledger: Book
    comparison_currency: str
    as_of_date: date
    company_currency: str | None
    defaults: CompanyDefaultAccount | None
    ledger_needs_conversion: bool

    def convert(self, subledger_amount: Decimal, source_currency: str | None) -> Decimal:
        """Convierte un saldo de submayor a la moneda del libro seleccionado."""
        if not self.ledger_needs_conversion:
            return subledger_amount
        return _convert_to_ledger_currency(subledger_amount, source_currency, self.ledger.currency, self.as_of_date)


def _reconcile_ar_ap_rows(context: _ReconciliationContext) -> list[ReportRow]:
    """Construye las filas de conciliación de cuentas por cobrar y pagar."""
    filters = context.filters
    defaults = context.defaults
    as_of_date = context.as_of_date
    ar_account = str(defaults.default_receivable) if defaults and defaults.default_receivable else None
    ap_account = str(defaults.default_payable) if defaults and defaults.default_payable else None
    ar_subledger, ap_subledger = _reconciliation_ar_ap_book_totals(context)
    return [
        _reconciliation_row(
            "AR",
            [ar_account] if ar_account else [],
            ar_subledger,
            _reconciliation_gl_amount(
                filters.company,
                context.ledger.id,
                [ar_account] if ar_account else [],
                date_to=as_of_date,
                currency=context.comparison_currency,
            ),
            basis="ending_balance",
            currency=context.ledger.currency,
            note=_("Fuente: facturas de venta y aplicaciones de pago."),
        ),
        _reconciliation_row(
            "AP",
            [ap_account] if ap_account else [],
            -ap_subledger,
            _reconciliation_gl_amount(
                filters.company,
                context.ledger.id,
                [ap_account] if ap_account else [],
                date_to=as_of_date,
                currency=context.comparison_currency,
            ),
            basis="ending_balance",
            currency=context.ledger.currency,
            note=_("Fuente: facturas de compra y aplicaciones de pago; el pasivo se expresa como crédito neto."),
        ),
    ]


def _reconciliation_ar_ap_book_totals(
    context: _ReconciliationContext,
) -> tuple[Decimal, Decimal]:  # pylint: disable=not-callable
    """Sum signed AR/AP evidence already valued in the selected book."""
    query = select(
        func.coalesce(func.sum(case((ARAPLedgerEntry.ledger_type == "AR", ARAPLedgerBookEntry.book_amount), else_=0)), 0),
        func.coalesce(func.sum(case((ARAPLedgerEntry.ledger_type == "AP", ARAPLedgerBookEntry.book_amount), else_=0)), 0),
        func.count(func.distinct(ARAPLedgerBookEntry.ledger_entry_id)),  # pylint: disable=not-callable
    ).join(ARAPLedgerEntry, ARAPLedgerEntry.id == ARAPLedgerBookEntry.ledger_entry_id)
    query = query.where(
        ARAPLedgerEntry.company == context.filters.company,
        ARAPLedgerEntry.posting_date <= context.as_of_date,
        ARAPLedgerBookEntry.posting_date <= context.as_of_date,
        ARAPLedgerBookEntry.ledger_id == context.ledger.id,
        ARAPLedgerBookEntry.book_currency == context.comparison_currency,
    )
    receivable, payable, valued_count = database.session.execute(query).one()
    source_count = database.session.execute(
        select(func.count(ARAPLedgerEntry.id)).where(  # pylint: disable=not-callable
            ARAPLedgerEntry.company == context.filters.company,
            ARAPLedgerEntry.ledger_type.in_(("AR", "AP")),
            ARAPLedgerEntry.posting_date <= context.as_of_date,
        )
    ).scalar_one()
    if int(valued_count) != int(source_count):
        raise ValueError(
            _("Falta la valoración AR/AP del libro %(ledger)s para uno o más movimientos.") % {"ledger": context.ledger.code}
        )
    return _decimal_value(receivable), _decimal_value(payable)


def _reconcile_inventory_row(context: _ReconciliationContext) -> ReportRow:
    """Construye la fila de conciliación de inventario."""
    filters = context.filters
    as_of_date = context.as_of_date
    inventory_accounts = [
        str(account_id)
        for account_id in database.session.execute(
            select(WarehouseCompanyAccount.inventory_account_id).where(
                WarehouseCompanyAccount.company == filters.company,
                WarehouseCompanyAccount.is_active.is_(True),
                WarehouseCompanyAccount.inventory_account_id.is_not(None),
            )
        ).scalars()
        if account_id
    ]
    inventory_subledger = _reconciliation_inventory_book_amount(context)
    return _reconciliation_row(
        "Inventory",
        inventory_accounts,
        inventory_subledger,
        _reconciliation_gl_amount(
            filters.company, context.ledger.id, inventory_accounts, date_to=as_of_date, currency=context.comparison_currency
        ),
        basis="ending_balance",
        currency=context.ledger.currency,
        note=_("Fuente: Stock Ledger; cuentas derivadas de la configuración activa por bodega."),
    )


def _reconciliation_inventory_book_amount(context: _ReconciliationContext) -> Decimal:  # pylint: disable=not-callable
    """Read stock valuation snapshots for the selected book and cutoff."""
    stock_query = exclude_cancelled_stock_entries(
        select(func.count(StockLedgerEntry.id)),  # pylint: disable=not-callable
        context.as_of_date,
    ).where(  # pylint: disable=not-callable
        StockLedgerEntry.company == context.filters.company,
        StockLedgerEntry.posting_date <= context.as_of_date,
    )
    stock_count = int(database.session.execute(stock_query).scalar_one())
    book_query = exclude_cancelled_stock_entries(
        select(
            func.coalesce(func.sum(StockLedgerBookEntry.book_amount), 0),
            func.count(func.distinct(StockLedgerBookEntry.stock_ledger_entry_id)),  # pylint: disable=not-callable
        ).join(StockLedgerEntry, StockLedgerEntry.id == StockLedgerBookEntry.stock_ledger_entry_id),
        context.as_of_date,
    ).where(
        StockLedgerEntry.company == context.filters.company,
        StockLedgerEntry.posting_date <= context.as_of_date,
        StockLedgerBookEntry.posting_date <= context.as_of_date,
        StockLedgerBookEntry.ledger_id == context.ledger.id,
        StockLedgerBookEntry.book_currency == context.comparison_currency,
    )
    amount, valued_count = database.session.execute(book_query).one()
    if int(valued_count) != stock_count:
        raise ValueError(
            _("Falta la valoración del libro %(ledger)s para uno o más movimientos de inventario.")
            % {"ledger": context.ledger.code}
        )
    return _decimal_value(amount)


def _reconcile_grni_row(context: _ReconciliationContext) -> ReportRow:
    """Construye la fila de conciliación de recepciones pendientes de factura."""
    filters = context.filters
    defaults = context.defaults
    as_of_date = context.as_of_date
    bridge_account = str(defaults.bridge_account_id) if defaults and defaults.bridge_account_id else None
    pending_receipts = get_purchase_reconciliation_pending(
        company=filters.company, as_of_date=as_of_date, include_base_amounts=True
    )
    pending_grni = Decimal("0")
    for pending in pending_receipts:
        pending_grni += context.convert(cast(Decimal, pending.pending_base_amount), cast(str, pending.base_currency))
    return _reconciliation_row(
        "GRNI/AP 3-way",
        [bridge_account] if bridge_account else [],
        -pending_grni,
        _reconciliation_gl_amount(
            filters.company,
            context.ledger.id,
            [bridge_account] if bridge_account else [],
            date_to=as_of_date,
            currency=context.comparison_currency,
        ),
        basis="ending_balance",
        currency=context.ledger.currency,
        note=_("Fuente: recepciones aprobadas pendientes de factura; el puente se expresa como crédito neto."),
    )


def _reconcile_sales_tax_amount(filters: ReconciliationFilters, as_of_date: date) -> Decimal:
    """Suma el impuesto de ventas neto de facturas aprobadas hasta la fecha."""
    return sum(
        (
            _decimal_value(invoice.tax_total) * _document_base_factor(invoice) * _document_sign(invoice)
            for invoice in database.session.execute(
                select(SalesInvoice).where(
                    SalesInvoice.company == filters.company,
                    _document_active_at_cutoff(SalesInvoice, as_of_date),
                    SalesInvoice.posting_date <= as_of_date,
                )
            ).scalars()
        ),
        Decimal("0"),
    )


def _reconcile_purchase_tax_amount(filters: ReconciliationFilters, as_of_date: date) -> Decimal:
    """Suma el impuesto de compras neto de facturas aprobadas hasta la fecha."""
    return sum(
        (
            _decimal_value(invoice.tax_total) * _document_base_factor(invoice) * _document_sign(invoice)
            for invoice in database.session.execute(
                select(PurchaseInvoice).where(
                    PurchaseInvoice.company == filters.company,
                    _document_active_at_cutoff(PurchaseInvoice, as_of_date),
                    PurchaseInvoice.posting_date <= as_of_date,
                )
            ).scalars()
        ),
        Decimal("0"),
    )


def _tax_invoice_scope(model: Any, context: _ReconciliationContext) -> list[Any]:
    """Return the document and date filters shared by tax reconciliation queries."""
    return [
        model.company == context.filters.company,
        _document_active_at_cutoff(model, context.as_of_date),
        model.posting_date <= context.as_of_date,
        model.tax_total != 0,
    ]


def _reconciliation_tax_accounts_for_model(context: _ReconciliationContext, model: Any, default_account_attr: str) -> set[str]:
    """Resolve tax accounts from invoice snapshots, then legacy template fallback."""
    company = context.filters.company
    scope = _tax_invoice_scope(model, context)
    eligible_documents = select(model.id).where(*scope)
    snapshot_line_exists = (
        select(DocumentTaxLine.id)
        .join(DocumentTaxSummary, DocumentTaxSummary.id == DocumentTaxLine.document_tax_summary_id)
        .where(DocumentTaxSummary.company == company, DocumentTaxSummary.document_id == model.id)
        .exists()
    )
    account_ids: set[str] = set()
    needs_default = False

    snapshot_rows = database.session.execute(
        select(DocumentTaxLine.account_id)
        .join(DocumentTaxSummary, DocumentTaxSummary.id == DocumentTaxLine.document_tax_summary_id)
        .where(
            DocumentTaxSummary.company == company,
            DocumentTaxSummary.document_id.in_(eligible_documents),
            DocumentTaxLine.amount != 0,
            DocumentTaxLine.included_in_price.is_(False),
        )
    ).scalars()
    for account_id in snapshot_rows:
        if account_id:
            account_ids.add(str(account_id))
        else:
            needs_default = True

    legacy_templates = select(model.tax_template_id).where(*scope, ~snapshot_line_exists, model.tax_template_id.is_not(None))
    legacy_rows = database.session.execute(
        select(Tax.account_id)
        .join(TaxTemplateItem, TaxTemplateItem.tax_id == Tax.id)
        .where(
            TaxTemplateItem.tax_template_id.in_(legacy_templates),
            TaxTemplateItem.is_inclusive.is_(False),
        )
    ).scalars()
    legacy_line_count = 0
    for account_id in legacy_rows:
        legacy_line_count += 1
        if account_id:
            account_ids.add(str(account_id))
        else:
            needs_default = True

    legacy_documents = select(model.id).where(*scope, ~snapshot_line_exists)
    if legacy_line_count == 0 and database.session.execute(legacy_documents.limit(1)).first():
        needs_default = True

    if needs_default:
        defaults = context.defaults
        default_id = getattr(defaults, default_account_attr, None) if defaults else None
        if (
            default_id
            and database.session.execute(
                select(Accounts.id).where(Accounts.id == default_id, Accounts.entity == company)
            ).scalar_one_or_none()
        ):
            account_ids.add(str(default_id))
    return account_ids


def _reconciliation_tax_account_ids(context: _ReconciliationContext) -> list[str]:
    """Return distinct, company-scoped tax accounts effective for invoices at cutoff."""
    account_ids = _reconciliation_tax_accounts_for_model(context, SalesInvoice, "default_sales_tax_account_id")
    account_ids.update(_reconciliation_tax_accounts_for_model(context, PurchaseInvoice, "default_purchase_tax_account_id"))
    if not account_ids:
        return []
    return list(
        database.session.execute(
            select(Accounts.id).where(Accounts.entity == context.filters.company, Accounts.id.in_(account_ids))
        ).scalars()
    )


def _reconcile_tax_row(context: _ReconciliationContext) -> ReportRow:
    """Construye la fila de conciliación de impuestos netos."""
    filters = context.filters
    as_of_date = context.as_of_date
    sales_tax = _reconcile_sales_tax_amount(filters, as_of_date)
    purchase_tax = _reconcile_purchase_tax_amount(filters, as_of_date)
    tax_accounts = _reconciliation_tax_account_ids(context)
    return _reconciliation_row(
        "Tax",
        tax_accounts,
        context.convert(purchase_tax - sales_tax, context.company_currency),
        _reconciliation_gl_amount(
            filters.company, context.ledger.id, tax_accounts, date_to=as_of_date, currency=context.comparison_currency
        ),
        basis="ending_balance",
        currency=context.ledger.currency,
        note=_("Impuestos netos: compras debitadas menos ventas acreditadas."),
    )


def _reconcile_bank_row(context: _ReconciliationContext) -> ReportRow:
    """Construye la fila de conciliación de movimientos bancarios."""
    filters = context.filters
    as_of_date = context.as_of_date
    company_currency = context.company_currency
    bank_accounts = [
        account
        for account in database.session.execute(
            select(BankAccount.gl_account_id).where(
                BankAccount.company == filters.company,
                BankAccount.gl_account_id.is_not(None),
            )
        ).scalars()
        if account
    ]
    bank_amounts_by_currency = database.session.execute(
        select(
            BankAccount.currency,
            func.coalesce(
                func.sum(func.coalesce(BankTransaction.deposit, 0) - func.coalesce(BankTransaction.withdrawal, 0)),
                0,
            ),
        )
        .join(BankAccount, BankTransaction.bank_account_id == BankAccount.id)
        .where(BankAccount.company == filters.company, BankTransaction.posting_date <= as_of_date)
        .group_by(BankAccount.currency)
    ).all()
    bank_subledger = sum(
        (
            _convert_to_ledger_currency(
                _decimal_value(amount),
                str(currency) if currency else company_currency,
                context.ledger.currency,
                as_of_date,
            )
            for currency, amount in bank_amounts_by_currency
        ),
        Decimal("0"),
    )
    return _reconciliation_row(
        "Bank",
        [str(account) for account in bank_accounts],
        bank_subledger,
        _reconciliation_gl_amount(
            filters.company,
            context.ledger.id,
            [str(account) for account in bank_accounts],
            date_to=as_of_date,
            currency=context.comparison_currency,
        ),
        basis="statement_movement",
        currency=context.ledger.currency,
        note=_("Movimiento de extracto; no equivale a saldo de libro si existe saldo inicial no importado."),
    )


def get_reconciliation_matrix(filters: ReconciliationFilters) -> PaginatedReport:
    """Reconcilia submayores independientes contra GL por compañía, libro y período.

    AR/AP se calculan desde facturas y aplicaciones; inventario desde Stock Ledger;
    impuestos desde impuestos de facturas; bancos se presentan como movimientos
    de pagos, porque el extracto bancario no tiene un saldo contable persistido.
    La cuenta GL siempre se filtra por ``company`` y ``ledger_id`` para impedir
    contaminación entre libros.
    """
    selected_ledger = _resolve_ledger(filters.company, filters.ledger)
    if selected_ledger is None:
        return PaginatedReport(rows=[], totals={}, columns=[])
    company_currency = database.session.execute(
        select(Entity.currency).where(Entity.code == filters.company)
    ).scalar_one_or_none()
    requested_currency = (filters.currency or "").strip().upper()
    ledger_currency = (selected_ledger.currency or "").strip().upper()
    if requested_currency and requested_currency != ledger_currency:
        raise ValueError(
            _("La moneda de comparación debe coincidir con la moneda del libro seleccionado (%(currency)s).")
            % {"currency": ledger_currency}
        )
    comparison_currency = ledger_currency
    ledger_needs_conversion = bool(
        selected_ledger.currency and company_currency and selected_ledger.currency != company_currency
    )
    bounds = _report_period_bounds(filters)
    period_end = bounds[1]
    as_of_date = filters.as_of_date or period_end or date.today()
    defaults = database.session.execute(
        select(CompanyDefaultAccount).where(CompanyDefaultAccount.company == filters.company)
    ).scalar_one_or_none()
    context = _ReconciliationContext(
        filters=filters,
        ledger=selected_ledger,
        comparison_currency=comparison_currency,
        as_of_date=as_of_date,
        company_currency=company_currency,
        defaults=defaults,
        ledger_needs_conversion=ledger_needs_conversion,
    )
    rows: list[ReportRow] = _reconcile_ar_ap_rows(context)
    rows.append(_reconcile_inventory_row(context))
    rows.append(_reconcile_grni_row(context))
    rows.append(_reconcile_tax_row(context))
    rows.append(_reconcile_bank_row(context))
    return PaginatedReport(
        rows=rows,
        totals={
            "subledger_amount": sum((_decimal_value(row.values["subledger_amount"]) for row in rows), Decimal("0")),
            "gl_control_amount": sum((_decimal_value(row.values["gl_control_amount"]) for row in rows), Decimal("0")),
            "difference": sum((_decimal_value(row.values["difference"]) for row in rows), Decimal("0")),
        },
        columns=[key for key in rows[0].values if not key.startswith("__")] if rows else [],
        total_rows=len(rows),
        page=1,
        page_size=len(rows),
        ledger_currency=selected_ledger.currency,
    )


def _aging_report_row(
    row: ReportRow,
    party_terms: dict[str, int],
    as_of_date: date,
) -> ReportRow | None:
    """Add due date and bucket fields to one nonzero subledger balance."""
    outstanding = _decimal_value(row.values["outstanding_amount"])
    if outstanding == 0:
        return None
    party_id = row.values.get("party_reference_id") or row.values["party_id"]
    posting_date = row.values["posting_date"]
    due_date = posting_date if outstanding < 0 else posting_date + timedelta(days=party_terms.get(party_id or "", 0))
    days = (as_of_date - due_date).days
    bucket = "over_90" if days > 90 else "61_90" if days > 60 else "31_60" if days > 30 else "0_30"
    values = dict(row.values)
    values.update({"due_date": due_date, "days": days, "bucket": bucket})
    return ReportRow(values=values, source_id=row.source_id)


def _aging_report_totals(rows: list[ReportRow]) -> tuple[dict[str, Any], str | None]:
    """Aggregate aging buckets by currency and expose a scalar only when safe."""
    bucket_names = ("0_30", "31_60", "61_90", "over_90")
    bucket_totals_by_currency: dict[str, dict[str, Decimal]] = {}
    unresolved_totals = {key: Decimal("0") for key in bucket_names}
    unresolved_count = 0
    for row in rows:
        currency = row.values.get("currency")
        totals = (
            bucket_totals_by_currency.setdefault(str(currency), {key: Decimal("0") for key in bucket_names})
            if currency
            else unresolved_totals
        )
        amount = _decimal_value(row.values["outstanding_amount"])
        if not currency and amount:
            unresolved_count += 1
        totals[str(row.values["bucket"])] += amount
    for totals in bucket_totals_by_currency.values():
        totals["total"] = sum((totals[key] for key in bucket_names), Decimal("0"))
    unresolved_totals["total"] = sum((unresolved_totals[key] for key in bucket_names), Decimal("0"))

    currency = _single_row_currency(rows)
    report_totals: dict[str, Any] = {"by_currency": bucket_totals_by_currency}
    if unresolved_count:
        # Nonzero documents can cancel within a bucket without resolving their currency.
        report_totals["unresolved_currency"] = {**unresolved_totals, "document_count": unresolved_count}
    if currency:
        report_totals.update(bucket_totals_by_currency[currency])
    elif not rows:
        report_totals.update(unresolved_totals)
    return report_totals, currency


def get_aging_report(filters: AgingFilters) -> AgingReport:
    """Devuelve aging AR/AP con buckets fijos."""
    party_terms = _load_party_payment_terms(filters.company)
    subledger = get_ar_ap_subledger(
        SubledgerFilters(
            company=filters.company,
            party_type=filters.party_type,
            party_id=filters.party_id,
            as_of_date=filters.as_of_date,
            include_returns=filters.include_returns,
        )
    )
    rows: list[ReportRow] = []
    for row in subledger.rows:
        aged_row = _aging_report_row(row, party_terms, filters.as_of_date)
        if aged_row is not None:
            rows.append(aged_row)
    report_totals, ledger_currency = _aging_report_totals(rows)
    columns = [key for key in rows[0].values if key != "document_id" and not key.startswith("__")] if rows else []
    return AgingReport(rows=rows, totals=report_totals, columns=columns, ledger_currency=ledger_currency)


def _compute_maturity_bucket(days: int) -> str:
    """Classify days into an aging bucket."""
    if days < 0:
        return "overdue"
    if days <= 7:
        return "0_7"
    if days <= 30:
        return "8_30"
    if days <= 90:
        return "31_90"
    return "over_90"


def _fetch_maturity_documents(filters: MaturityFilters) -> list[tuple[Any, str, str | None]]:
    """Fetch sales and purchase invoices for maturity calculation."""
    documents: list[tuple[Any, str, str | None]] = []
    if filters.party_type in (None, "customer"):
        query = select(SalesInvoice).where(
            SalesInvoice.company == filters.company,
            _document_active_at_cutoff(SalesInvoice, filters.as_of_date),
            or_(SalesInvoice.reversal_of.is_(None), SalesInvoice.reversal_of == ""),
        )
        query = query.where(SalesInvoice.posting_date <= filters.as_of_date)
        if filters.party_id:
            query = query.where(SalesInvoice.customer_id == filters.party_id)
        documents.extend((doc, "customer", doc.customer_id) for doc in database.session.execute(query).scalars())
    if filters.party_type in (None, "supplier"):
        query = select(PurchaseInvoice).where(
            PurchaseInvoice.company == filters.company,
            _document_active_at_cutoff(PurchaseInvoice, filters.as_of_date),
            or_(PurchaseInvoice.reversal_of.is_(None), PurchaseInvoice.reversal_of == ""),
        )
        query = query.where(PurchaseInvoice.posting_date <= filters.as_of_date)
        if filters.party_id:
            query = query.where(PurchaseInvoice.supplier_id == filters.party_id)
        documents.extend((doc, "supplier", doc.supplier_id) for doc in database.session.execute(query).scalars())
    return documents


def _load_party_payment_terms(company: str) -> dict[str, int]:
    """Load payment terms for all active parties."""
    rows = database.session.execute(
        select(CompanyParty.party_id, PaymentTerms.due_days, Party.code, Party.name)
        .join(Party, Party.id == CompanyParty.party_id)
        .join(PaymentTerms, PaymentTerms.id == CompanyParty.payment_terms_id, isouter=True)
        .where(CompanyParty.company == company, CompanyParty.is_active.is_(True))
    ).all()
    terms_by_party: dict[str, int] = {}
    for party_id, due_days, party_code, party_name in rows:
        if due_days is None:
            continue
        due_days = int(due_days)
        terms_by_party[str(party_id)] = due_days
        label = f"{party_code} - {party_name}" if party_code and party_name else party_code or party_name
        if label:
            terms_by_party[str(label)] = due_days
    return terms_by_party


def _maturity_report_row(
    document: Any,
    party_type: str,
    party_id: str | None,
    party_terms: dict[str, int],
    party_labels: dict[str, tuple[str, str]],
    as_of_date: date,
    cutoff: date,
) -> ReportRow | None:
    """Build one maturity row with transaction and base currency provenance."""
    outstanding_original = compute_outstanding_amount(document, as_of_date=as_of_date)
    sign = _document_sign(document)
    outstanding = sign * outstanding_original * _document_base_factor(document)
    if outstanding <= 0 or not document.posting_date:
        return None
    due_date = document.posting_date + timedelta(days=party_terms.get(party_id or "", 0))
    if due_date > cutoff:
        return None
    document_label = document.document_no or "—"
    party_label = party_labels.get(str(party_id), ("—", "—"))[1] if party_id else "—"
    return ReportRow(
        values={
            "document_type": "sales_invoice" if party_type == "customer" else "purchase_invoice",
            "document_id": document_label,
            "document_no": document_label,
            "party_type": party_type,
            "party_id": party_label,
            "posting_date": document.posting_date,
            "due_date": due_date,
            "days_to_due": (due_date - as_of_date).days,
            "bucket": _compute_maturity_bucket((due_date - as_of_date).days),
            "outstanding_amount": outstanding,
            "transaction_outstanding_amount": sign * outstanding_original,
            "transaction_currency": document.transaction_currency,
            "currency": document.base_currency or document.transaction_currency,
            "__voucher_id": str(document.id),
        }
    )


def _maturity_totals(rows: list[ReportRow]) -> tuple[dict[str, Any], str | None]:
    """Aggregate AR, AP and net maturity amounts independently by currency."""
    summary_fields = ("receivable_outstanding", "payable_outstanding", "net_outstanding")
    totals_by_currency: dict[str, dict[str, Decimal]] = {}
    unresolved = {field: Decimal("0") for field in summary_fields}
    for row in rows:
        currency = row.values.get("currency")
        totals = (
            totals_by_currency.setdefault(str(currency), {field: Decimal("0") for field in summary_fields})
            if currency
            else unresolved
        )
        field = "receivable_outstanding" if row.values["party_type"] == "customer" else "payable_outstanding"
        totals[field] += _decimal_value(row.values["outstanding_amount"])
    for totals in (*totals_by_currency.values(), unresolved):
        totals["net_outstanding"] = totals["receivable_outstanding"] - totals["payable_outstanding"]

    currency = _single_row_currency(rows)
    summary: dict[str, Any] = {"by_currency": totals_by_currency}
    if any(unresolved.values()):
        summary["unresolved_currency"] = unresolved
    if currency:
        summary.update(totals_by_currency[currency])
    elif not rows:
        summary.update(unresolved)
    return summary, currency


def get_maturity_schedule(filters: MaturityFilters) -> PaginatedReport:
    """Calcula vencimientos de cartera usando términos de pago por tercero."""
    if filters.horizon_days < 0 or filters.horizon_days > 3650:
        raise ValueError(_("horizon_days debe estar entre 0 y 3650"))
    party_terms = _load_party_payment_terms(filters.company)
    documents = _fetch_maturity_documents(filters)

    cutoff = filters.as_of_date + timedelta(days=filters.horizon_days)
    party_labels = _party_labels_by_ids({str(party_id) for _doc, _kind, party_id in documents if party_id})
    rows: list[ReportRow] = []
    for document, party_type, party_id in documents:
        maturity_row = _maturity_report_row(
            document,
            party_type,
            party_id,
            party_terms,
            party_labels,
            filters.as_of_date,
            cutoff,
        )
        if maturity_row is not None:
            rows.append(maturity_row)
    rows.sort(key=lambda row: (row.values["due_date"], str(row.values["document_no"])))
    page = max(filters.page, 1)
    size = max(filters.page_size, 1)
    total = len(rows)
    page_rows = rows[(page - 1) * size : page * size]
    summary, currency = _maturity_totals(rows)
    return PaginatedReport(
        rows=page_rows,
        totals=summary,
        columns=[
            "document_type",
            "document_no",
            "party_type",
            "party_id",
            "posting_date",
            "due_date",
            "days_to_due",
            "bucket",
            "outstanding_amount",
            "transaction_outstanding_amount",
            "transaction_currency",
            "currency",
        ],
        total_rows=total,
        page=page,
        page_size=size,
        ledger_currency=currency,
    )


def _batch_no_map(entries: Sequence[Any]) -> dict[str, str]:
    """Devuelve un mapa de id de lote a numero de lote legible."""
    ids = {entry.batch_id for entry in entries if entry.batch_id}
    if not ids:
        return {}
    query = select(Batch.id, Batch.batch_no).where(Batch.id.in_(ids))
    return {str(batch_id): str(batch_no or "") for batch_id, batch_no in database.session.execute(query)}


def _stock_voucher_document_nos(entries: Sequence[Any]) -> dict[tuple[str, str], str]:
    """Resuelve números de documento legibles para los comprobantes del kardex."""
    models = {
        "stock_entry": StockEntry,
        "purchase_receipt": PurchaseReceipt,
        "purchase_invoice": PurchaseInvoice,
        "delivery_note": DeliveryNote,
        "sales_invoice": SalesInvoice,
    }
    pending: dict[str, set[str]] = defaultdict(set)
    for entry in entries:
        voucher_type = str(entry.voucher_type or "")
        voucher_id = str(entry.voucher_id or "")
        if voucher_type in models and voucher_id:
            pending[voucher_type].add(voucher_id)
    labels = {}
    for voucher_type, ids in pending.items():
        model = models[voucher_type]
        for document_id, document_no in database.session.execute(
            select(model.id, model.document_no).where(model.id.in_(ids))
        ).all():
            labels[(voucher_type, str(document_id))] = str(document_no or "—")
    return labels


def _kardex_opening_balance(
    filters: KardexFilters, window_start: date | None
) -> dict[tuple[str, str], tuple[Decimal, Decimal]]:
    """Acumula existencia y valor anteriores al inicio del Kardex."""
    if window_start is None:
        return {}
    query = exclude_cancelled_stock_entries(
        select(
            StockLedgerEntry.item_code,
            StockLedgerEntry.warehouse,
            func.sum(StockLedgerEntry.qty_change),
            func.sum(StockLedgerEntry.stock_value_difference),
        ).filter_by(company=filters.company),
        window_start - timedelta(days=1),
    )
    if filters.item_code:
        query = query.filter_by(item_code=filters.item_code)
    if filters.warehouse:
        query = query.filter_by(warehouse=filters.warehouse)
    query = query.where(StockLedgerEntry.posting_date < window_start).group_by(
        StockLedgerEntry.item_code, StockLedgerEntry.warehouse
    )
    return {
        (str(item_code), str(warehouse)): (_decimal_value(qty), _decimal_value(value))
        for item_code, warehouse, qty, value in database.session.execute(query)
    }


def _kardex_query(filters: KardexFilters, window_start: date | None, window_end: date | None) -> Any:
    """Construye la consulta filtrada del kardex sin alterar el ledger."""
    query = exclude_cancelled_stock_entries(
        select(StockLedgerEntry).filter_by(company=filters.company),
        window_end,
    )
    if filters.item_code:
        query = query.filter_by(item_code=filters.item_code)
    if filters.warehouse:
        query = query.filter_by(warehouse=filters.warehouse)
    if window_start:
        query = query.where(StockLedgerEntry.posting_date >= window_start)
    if window_end:
        query = query.where(StockLedgerEntry.posting_date <= window_end)
    return query.order_by(StockLedgerEntry.posting_date, StockLedgerEntry.created, StockLedgerEntry.id)


def _kardex_report_row(
    entry: Any,
    *,
    batch_names: dict[str, str],
    voucher_labels: dict[tuple[str, str], str],
    incoming: Decimal,
    outgoing: Decimal,
    running_qty: Decimal,
    running_value: Decimal,
    value_change: Decimal,
    qty: Decimal,
) -> ReportRow:
    """Crea una fila de kardex con comprobante legible y metadata técnica oculta."""
    return ReportRow(
        values={
            "posting_date": entry.posting_date,
            "item_code": entry.item_code,
            "warehouse": entry.warehouse,
            "batch_no": batch_names.get(str(entry.batch_id), "") if entry.batch_id else "",
            "serial_no": entry.serial_no or "",
            "voucher_type": entry.voucher_type,
            "document_no": voucher_labels.get((str(entry.voucher_type or ""), str(entry.voucher_id or "")), "—"),
            "incoming_qty": incoming,
            "outgoing_qty": outgoing,
            "balance_qty": running_qty,
            "valuation_rate": running_value / running_qty if running_qty > 0 else Decimal("0"),
            "movement_valuation_rate": abs(value_change / qty) if qty else None,
            "value_change": value_change,
            "stock_value": running_value,
            "__voucher_id": str(entry.voucher_id or ""),
        }
    )


def _kardex_rows(selected: list[tuple[Any, ...]]) -> list[ReportRow]:
    """Resuelve documentos y lotes de un bloque acotado de movimientos."""
    entries = [record[0] for record in selected]
    batch_names = _batch_no_map(entries)
    voucher_labels = _stock_voucher_document_nos(entries)
    return [
        _kardex_report_row(
            entry,
            batch_names=batch_names,
            voucher_labels=voucher_labels,
            incoming=incoming,
            outgoing=outgoing,
            running_qty=running_qty,
            running_value=running_value,
            value_change=value_change,
            qty=qty,
        )
        for entry, incoming, outgoing, running_qty, running_value, value_change, qty in selected
    ]


def get_kardex(filters: KardexFilters, *, paged: bool = False) -> PaginatedReport:
    """Devuelve Kardex desde StockLedgerEntry."""
    window_start, window_end = _report_window(filters)
    query = _kardex_query(filters, window_start, window_end)
    query = query.with_only_columns(
        StockLedgerEntry.item_code,
        StockLedgerEntry.warehouse,
        StockLedgerEntry.qty_change,
        StockLedgerEntry.stock_value_difference,
        StockLedgerEntry.posting_date,
        StockLedgerEntry.batch_id,
        StockLedgerEntry.serial_no,
        StockLedgerEntry.voucher_type,
        StockLedgerEntry.voucher_id,
    )
    offset = (filters.page - 1) * filters.page_size
    selected: list[tuple[Any, ...]] = []
    rows = []
    total_rows = 0
    total_in = Decimal("0")
    total_out = Decimal("0")
    total_value = Decimal("0")
    running = _kardex_opening_balance(filters, window_start)
    for entry in database.session.execute(query.execution_options(yield_per=250)):
        qty = _decimal_value(entry.qty_change)
        incoming = qty if qty > 0 else Decimal("0")
        outgoing = abs(qty) if qty < 0 else Decimal("0")
        value_change = _decimal_value(entry.stock_value_difference)
        key = (entry.item_code, entry.warehouse)
        current_qty, current_value = running.get(key, (Decimal("0"), Decimal("0")))
        running_qty = current_qty + qty
        running_value = current_value + value_change
        running[key] = (running_qty, running_value)
        total_in += incoming
        total_out += outgoing
        total_value += value_change
        if not paged or offset <= total_rows < offset + filters.page_size:
            selected.append((entry, incoming, outgoing, running_qty, running_value, value_change, qty))
            if len(selected) == 250:
                rows.extend(_kardex_rows(selected))
                selected.clear()
        total_rows += 1
    if selected:
        rows.extend(_kardex_rows(selected))
    return PaginatedReport(
        total_rows=total_rows if paged else 0,
        page=filters.page if paged else 1,
        page_size=filters.page_size if paged else 0,
        rows=rows,
        totals={"incoming_qty": total_in, "outgoing_qty": total_out, "value_change": total_value},
        columns=[
            "posting_date",
            "item_code",
            "warehouse",
            "batch_no",
            "serial_no",
            "voucher_type",
            "document_no",
            "incoming_qty",
            "outgoing_qty",
            "balance_qty",
            "valuation_rate",
            "movement_valuation_rate",
            "value_change",
            "stock_value",
        ],
        ledger_currency=company_primary_currency(filters.company),
    )


def get_inventory_existence(filters: KardexFilters, *, paged: bool = False) -> PaginatedReport:
    """Devuelve existencias de inventario a una fecha clave desde stock ledger."""
    _, window_end = _report_window(filters)
    as_of_date = filters.date_to or filters.date_from or window_end
    query = exclude_cancelled_stock_entries(
        select(StockLedgerEntry).filter_by(company=filters.company),
        as_of_date,
    )
    if filters.item_code:
        query = query.filter_by(item_code=filters.item_code)
    if filters.warehouse:
        query = query.filter_by(warehouse=filters.warehouse)
    if as_of_date is not None:
        query = query.where(StockLedgerEntry.posting_date <= as_of_date)

    qty = func.sum(StockLedgerEntry.qty_change).label("balance_qty")
    grouped = (
        query.with_only_columns(
            StockLedgerEntry.item_code,
            StockLedgerEntry.warehouse,
            qty,
            func.sum(StockLedgerEntry.stock_value_difference).label("stock_value"),
        )
        .group_by(StockLedgerEntry.item_code, StockLedgerEntry.warehouse)
        .having(qty != 0)
        .subquery()
    )
    summary = database.session.execute(
        select(func.count(), func.sum(grouped.c.balance_qty), func.sum(grouped.c.stock_value)).select_from(grouped)
    ).one()
    statement = (
        select(grouped, Item.name.label("item_name"))
        .outerjoin(Item, Item.code == grouped.c.item_code)
        .order_by(grouped.c.item_code, grouped.c.warehouse)
    )
    if paged:
        statement = statement.offset((filters.page - 1) * filters.page_size).limit(filters.page_size)
    rows = []
    for entry in database.session.execute(statement):
        balance = _decimal_value(entry.balance_qty)
        value = _decimal_value(entry.stock_value)
        rows.append(
            ReportRow(
                values={
                    "item_code": entry.item_code,
                    "item_name": entry.item_name or entry.item_code,
                    "warehouse": entry.warehouse,
                    "balance_qty": balance,
                    "stock_value": value,
                    "valuation_rate": value / balance if balance > 0 else Decimal("0"),
                }
            )
        )
    return PaginatedReport(
        rows=rows,
        total_rows=summary[0] if paged else 0,
        page=filters.page if paged else 1,
        page_size=filters.page_size if paged else 0,
        totals={"balance_qty": _decimal_value(summary[1]), "stock_value": _decimal_value(summary[2])},
        columns=["item_code", "item_name", "warehouse", "balance_qty", "valuation_rate", "stock_value"],
        ledger_currency=company_primary_currency(filters.company),
    )


def get_negative_stock(filters: OperationalReportFilters) -> PaginatedReport:
    """Detecta saldos negativos actuales por artículo y almacén."""
    query = select(StockBin).where(StockBin.company == filters.company, StockBin.actual_qty < 0)
    if filters.item_code:
        query = query.where(StockBin.item_code == filters.item_code)
    if filters.warehouse:
        query = query.where(StockBin.warehouse == filters.warehouse)
    rows = [
        ReportRow(
            values={
                "item_code": row.item_code,
                "warehouse": row.warehouse,
                "actual_qty": _decimal_value(row.actual_qty),
                "shortage_qty": abs(_decimal_value(row.actual_qty)),
                "valuation_rate": _decimal_value(row.valuation_rate),
                "stock_value": _decimal_value(row.stock_value),
            }
        )
        for row in database.session.execute(query.order_by(StockBin.item_code, StockBin.warehouse)).scalars()
    ]
    return PaginatedReport(
        rows=rows,
        totals={"shortage_qty": sum((row.values["shortage_qty"] for row in rows), Decimal("0"))},
        columns=["item_code", "warehouse", "actual_qty", "shortage_qty", "valuation_rate", "stock_value"],
        ledger_currency=company_primary_currency(filters.company),
    )


def get_reorder_alerts(filters: OperationalReportFilters) -> PaginatedReport:
    """Detecta existencias en o bajo el mínimo canónico del artículo."""
    query = (
        select(StockBin, Item)
        .join(Item, Item.code == StockBin.item_code)
        .where(
            StockBin.company == filters.company,
            Item.is_active.is_(True),
            Item.min_stock_qty.is_not(None),
            StockBin.actual_qty <= Item.min_stock_qty,
        )
    )
    if filters.item_code:
        query = query.where(StockBin.item_code == filters.item_code)
    if filters.warehouse:
        query = query.where(StockBin.warehouse == filters.warehouse)
    rows = []
    for stock, item in database.session.execute(query.order_by(StockBin.item_code, StockBin.warehouse)).all():
        minimo = item.min_stock_qty
        rows.append(
            ReportRow(
                values={
                    "item_code": stock.item_code,
                    "item_name": item.name,
                    "warehouse": stock.warehouse,
                    "actual_qty": _decimal_value(stock.actual_qty),
                    "min_stock_qty": _decimal_value(minimo),
                    "shortage_qty": max(_decimal_value(minimo) - _decimal_value(stock.actual_qty), Decimal("0")),
                    "stock_value": _decimal_value(stock.stock_value),
                }
            )
        )
    return PaginatedReport(
        rows=rows,
        totals={"shortage_qty": sum((row.values["shortage_qty"] for row in rows), Decimal("0"))},
        columns=["item_code", "item_name", "warehouse", "actual_qty", "min_stock_qty", "shortage_qty", "stock_value"],
        ledger_currency=company_primary_currency(filters.company),
    )


def get_inventory_transfers(filters: OperationalReportFilters) -> PaginatedReport:
    """Consulta traslados de material contabilizados entre almacenes."""
    query = (
        select(StockEntry, StockEntryItem)
        .join(StockEntryItem, StockEntryItem.stock_entry_id == StockEntry.id)
        .where(StockEntry.company == filters.company, StockEntry.purpose == "material_transfer", StockEntry.docstatus == 1)
    )
    if filters.item_code:
        query = query.where(StockEntryItem.item_code == filters.item_code)
    if filters.warehouse:
        query = query.where(
            or_(
                func.coalesce(func.nullif(StockEntryItem.source_warehouse, ""), StockEntry.from_warehouse)
                == filters.warehouse,
                func.coalesce(func.nullif(StockEntryItem.target_warehouse, ""), StockEntry.to_warehouse) == filters.warehouse,
            )
        )
    if filters.date_from:
        query = query.where(StockEntry.posting_date >= filters.date_from)
    if filters.date_to:
        query = query.where(StockEntry.posting_date <= filters.date_to)
    entries = database.session.execute(query.order_by(StockEntry.posting_date.desc(), StockEntry.id, StockEntryItem.id)).all()
    item_codes = {line.item_code for _entry, line in entries if line.item_code}
    base_uoms: dict[str, str | None] = (
        dict(database.session.execute(database.select(Item.code, Item.default_uom).where(Item.code.in_(item_codes))).all())
        if item_codes
        else {}
    )
    rows = [
        ReportRow(
            values={
                "transfer_id": entry.id,
                "document_no": entry.document_no or "—",
                "posting_date": entry.posting_date,
                "item_code": line.item_code,
                "from_warehouse": line.source_warehouse or entry.from_warehouse,
                "to_warehouse": line.target_warehouse or entry.to_warehouse,
                "qty": source_qty_in_base_uom(line),
                "uom": base_uoms.get(line.item_code),
                "status": {0: "draft", 1: "submitted", 2: "cancelled"}.get(entry.docstatus, "unknown"),
                "__voucher_id": str(entry.id),
                "voucher_type": "stock_entry",
            }
        )
        for entry, line in entries
    ]
    return PaginatedReport(
        rows=rows,
        totals={"qty": sum((_decimal_value(row.values["qty"]) for row in rows), Decimal("0"))},
        columns=[
            "document_no",
            "posting_date",
            "item_code",
            "from_warehouse",
            "to_warehouse",
            "qty",
            "uom",
            "status",
        ],
    )


def _append_slow_moving_row(
    rows: list[ReportRow],
    item_code: str,
    warehouse: str,
    actual_qty: Decimal,
    stock_value: Decimal,
    last_out: date | None,
    stocked_since: date,
    cutoff: date,
    threshold: date,
) -> None:
    """Append a slow-moving item row if it meets the inactivity threshold."""
    inactive_since = max(stocked_since, last_out or date.min)
    if inactive_since >= threshold:
        return
    rows.append(
        ReportRow(
            values={
                "item_code": item_code,
                "warehouse": warehouse,
                "actual_qty": actual_qty,
                "stock_value": stock_value,
                "last_outgoing_date": last_out,
                "stocked_since": stocked_since,
                "inactive_days": (cutoff - inactive_since).days,
            }
        )
    )


def _stock_reversal_ids_as_of(company: str, cutoff: date, item_code: str | None, warehouse: str | None) -> set[str]:
    """Return stock movement IDs reversed by the requested cutoff."""
    original = aliased(StockLedgerEntry)
    reversal = aliased(StockLedgerEntry)
    legacy_voucher_match = and_(
        reversal.reversal_of.is_(None),
        reversal.company == original.company,
        reversal.voucher_type == original.voucher_type,
        reversal.voucher_id == original.voucher_id,
        reversal.item_code == original.item_code,
        reversal.warehouse == original.warehouse,
    )
    query = (
        select(original.id)
        .join(
            reversal,
            or_(reversal.reversal_of == original.id, legacy_voucher_match),
        )
        .where(
            original.company == company,
            original.posting_date <= cutoff,
            original.is_reversal.is_(False),
            reversal.company == company,
            reversal.posting_date <= cutoff,
            reversal.is_reversal.is_(True),
        )
    )
    if item_code:
        query = query.where(original.item_code == item_code)
    if warehouse:
        query = query.where(original.warehouse == warehouse)
    return {str(movement_id) for movement_id in database.session.execute(query).scalars()}


def get_slow_moving_items(
    filters: OperationalReportFilters, inactivity_days: int = 90, as_of_date: date | None = None
) -> PaginatedReport:
    """Lista existencias sin movimientos de salida durante el umbral indicado."""
    if inactivity_days < 1 or inactivity_days > 3650:
        raise ValueError(_("inactivity_days debe estar entre 1 y 3650"))
    cutoff = as_of_date or filters.date_to or date.today()
    query = select(StockLedgerEntry).where(
        StockLedgerEntry.company == filters.company,
        StockLedgerEntry.posting_date <= cutoff,
    )
    if filters.item_code:
        query = query.where(StockLedgerEntry.item_code == filters.item_code)
    if filters.warehouse:
        query = query.where(StockLedgerEntry.warehouse == filters.warehouse)
    reversed_ids = _stock_reversal_ids_as_of(filters.company, cutoff, filters.item_code, filters.warehouse)
    balances: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}
    latest: dict[tuple[str, str], date] = {}
    stocked_since: dict[tuple[str, str], date] = {}
    ordered = query.order_by(StockLedgerEntry.posting_date, StockLedgerEntry.posting_time, StockLedgerEntry.id)
    for entry in database.session.execute(ordered).scalars():
        if entry.is_reversal or str(entry.id) in reversed_ids:
            continue
        key = (entry.item_code, entry.warehouse)
        qty, value = balances.get(key, (Decimal("0"), Decimal("0")))
        balances[key] = (
            qty + _decimal_value(entry.qty_change),
            value + _decimal_value(entry.stock_value_difference),
        )
        if qty <= 0 < balances[key][0]:
            stocked_since[key] = entry.posting_date
        if _decimal_value(entry.qty_change) < 0:
            latest[key] = max(latest.get(key, date.min), entry.posting_date)
    rows: list[ReportRow] = []
    threshold = cutoff - timedelta(days=inactivity_days)
    for (item_code, warehouse), (actual_qty, stock_value) in sorted(balances.items()):
        if actual_qty <= 0:
            continue
        key = (item_code, warehouse)
        _append_slow_moving_row(
            rows, item_code, warehouse, actual_qty, stock_value, latest.get(key), stocked_since[key], cutoff, threshold
        )
    return PaginatedReport(
        rows=rows,
        totals={"stock_value": sum((_decimal_value(row.values["stock_value"]) for row in rows), Decimal("0"))},
        columns=["item_code", "warehouse", "actual_qty", "stock_value", "last_outgoing_date", "inactive_days"],
        ledger_currency=company_primary_currency(filters.company),
    )


def _record_turnover_entry(
    entry: StockLedgerEntry,
    filters: OperationalReportFilters,
    running_balances: dict[tuple[str, str], Decimal],
    keys_with_activity: set[tuple[str, str]],
    weighted_totals: dict[tuple[str, str], Decimal],
    last_dates: dict[tuple[str, str], date],
    outgoing_quantities: dict[tuple[str, str], Decimal],
) -> None:
    """Acumula saldo ponderado por días con un movimiento cronológico."""
    key = (entry.item_code, entry.warehouse)
    qty_change = _decimal_value(entry.qty_change)
    period_start = filters.date_from
    if period_start is None:
        return
    if entry.posting_date < period_start:
        running_balances[key] += qty_change
        return
    if key not in last_dates:
        last_dates[key] = period_start
    days = (entry.posting_date - last_dates[key]).days
    if days > 0:
        weighted_totals[key] += max(running_balances[key], Decimal("0")) * days
        last_dates[key] = entry.posting_date
    running_balances[key] += qty_change
    keys_with_activity.add(key)
    if qty_change < 0:
        outgoing_quantities[key] += abs(qty_change)


def _turnover_rows(
    keys_with_activity: set[tuple[str, str]],
    weighted_totals: dict[tuple[str, str], Decimal],
    outgoing_quantities: dict[tuple[str, str], Decimal],
    total_days: int,
) -> list[ReportRow]:
    """Build report rows from time-weighted stock balances."""
    rows: list[ReportRow] = []
    for item_code, warehouse in sorted(keys_with_activity):
        average_stock = weighted_totals[(item_code, warehouse)] / total_days if total_days else Decimal("0")
        outgoing_qty = outgoing_quantities[(item_code, warehouse)]
        rows.append(
            ReportRow(
                values={
                    "item_code": item_code,
                    "warehouse": warehouse,
                    "outgoing_qty": outgoing_qty,
                    "average_stock_qty": average_stock,
                    "turnover_ratio": outgoing_qty / average_stock if average_stock else None,
                }
            )
        )
    return rows


def get_inventory_turnover(filters: OperationalReportFilters) -> PaginatedReport:
    """Calcula rotación con stock promedio ponderado por días del rango."""
    if not filters.date_from or not filters.date_to or filters.date_to < filters.date_from:
        raise ValueError(_("date_from y date_to válidos son obligatorios para calcular rotación"))
    query = exclude_cancelled_stock_entries(select(StockLedgerEntry), filters.date_to).where(
        StockLedgerEntry.company == filters.company,
        StockLedgerEntry.posting_date <= filters.date_to,
    )
    if filters.item_code:
        query = query.where(StockLedgerEntry.item_code == filters.item_code)
    if filters.warehouse:
        query = query.where(StockLedgerEntry.warehouse == filters.warehouse)

    period_from = filters.date_from
    period_to = filters.date_to
    if period_from is None or period_to is None:
        raise ValueError(_("date_from y date_to válidos son obligatorios para calcular rotación"))
    running_balances: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    keys_with_activity: set[tuple[str, str]] = set()
    weighted_totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    last_dates: dict[tuple[str, str], date] = {}
    outgoing_quantities: dict[tuple[str, str], Decimal] = defaultdict(Decimal)

    for entry in database.session.execute(
        query.order_by(StockLedgerEntry.posting_date, StockLedgerEntry.created, StockLedgerEntry.id)
    ).scalars():
        _record_turnover_entry(
            entry,
            filters,
            running_balances,
            keys_with_activity,
            weighted_totals,
            last_dates,
            outgoing_quantities,
        )

    for key, balance in running_balances.items():
        if key not in keys_with_activity and balance > 0:
            keys_with_activity.add(key)
            last_dates[key] = period_from

    total_days = (period_to - period_from).days + 1
    for key in keys_with_activity:
        start_date = last_dates.get(key, period_from)
        remaining_days = (period_to - start_date).days + 1
        if remaining_days > 0:
            weighted_totals[key] += max(running_balances[key], Decimal("0")) * remaining_days

    rows = _turnover_rows(keys_with_activity, weighted_totals, outgoing_quantities, total_days)
    return PaginatedReport(rows=rows, totals={"outgoing_qty": sum((row.values["outgoing_qty"] for row in rows), Decimal("0"))})


def _bank_diagnostic_row(
    source_type: str,
    source_id: str,
    recon_date: date,
    target_type: str,
    target_id: str | None,
    amount: Decimal,
    status: str,
) -> ReportRow:
    """Build one normalized bank diagnostic row."""
    return ReportRow(
        values={
            "reconciliation_id": source_id,
            "recon_date": recon_date,
            "recon_type": "bank_diagnostic",
            "source_type": source_type,
            "source_id": source_id,
            "target_type": target_type,
            "target_id": target_id,
            "amount": amount,
            "status": status,
        }
    )


def _bank_reference_currency(reference_type: str | None, reference_id: str | None, company: str | None) -> str | None:
    """Resolve the currency of a diagnostic bank reference from its source record."""
    if not reference_type or not reference_id:
        return None
    if reference_type == "bank_transaction":
        query = (
            select(BankAccount.currency)
            .join(BankTransaction, BankTransaction.bank_account_id == BankAccount.id)
            .where(BankTransaction.id == reference_id)
        )
        if company:
            query = query.where(BankAccount.company == company)
        return database.session.execute(query).scalar_one_or_none()
    if reference_type == "payment_entry":
        payment = database.session.get(PaymentEntry, reference_id)
        if payment is None or (company and payment.company != company):
            return None
        if payment.bank_account_id:
            currency = database.session.execute(
                select(BankAccount.currency).where(
                    BankAccount.id == payment.bank_account_id,
                    BankAccount.company == payment.company,
                )
            ).scalar_one_or_none()
            if currency:
                return str(currency)
        return str(payment.currency) if payment.currency else None
    return None


def _reconciliation_item_currency(item: ReconciliationItem, company: str | None = None) -> str | None:
    """Resolve an allocation currency without inventing one for legacy rows."""
    if item.currency:
        return str(item.currency)
    company = item.company or company
    if item.bank_account_id:
        query = select(BankAccount.currency).where(BankAccount.id == item.bank_account_id)
        if company:
            query = query.where(BankAccount.company == company)
        currency = database.session.execute(query).scalar_one_or_none()
        if currency:
            return str(currency)
    for reference_type, reference_id in (
        (item.source_type, item.source_id),
        (item.target_type, item.target_id),
        (item.reference_type, item.reference_id),
    ):
        currency = _bank_reference_currency(reference_type, reference_id, company)
        if currency:
            return currency
    return None


def _transaction_bank_diagnostics(company: str, as_of_date: date | None) -> tuple[list[ReportRow], set[str]]:
    """Find bank transactions linked to missing payments or missing GL."""
    transaction_query = (
        select(BankTransaction)
        .join(BankAccount, BankAccount.id == BankTransaction.bank_account_id)
        .where(BankAccount.company == company)
    )
    if as_of_date:
        transaction_query = transaction_query.where(BankTransaction.posting_date <= as_of_date)
    transactions = database.session.execute(transaction_query).scalars().all()
    transaction_ids = {transaction.id for transaction in transactions}
    rows: list[ReportRow] = []
    for transaction in transactions:
        if not transaction.payment_entry_id:
            continue
        payment = database.session.get(PaymentEntry, transaction.payment_entry_id)
        amount = _decimal_value(transaction.deposit or transaction.withdrawal)
        if payment is None or payment.company != company:
            rows.append(
                _bank_diagnostic_row(
                    "bank_transaction",
                    transaction.id,
                    transaction.posting_date,
                    "payment_entry",
                    transaction.payment_entry_id,
                    amount,
                    "orphan_payment_link",
                )
            )
            continue
        gl_exists = database.session.execute(
            select(GLEntry.id)
            .where(
                GLEntry.company == company,
                GLEntry.voucher_type == "payment_entry",
                GLEntry.voucher_id == payment.id,
                GLEntry.bank_account_id == transaction.bank_account_id,
                GLEntry.is_cancelled.is_(False),
            )
            .limit(1)
        ).scalar_one_or_none()
        if gl_exists is None and payment.docstatus == 1:
            rows.append(
                _bank_diagnostic_row(
                    "bank_transaction",
                    transaction.id,
                    transaction.posting_date,
                    "payment_entry",
                    payment.id,
                    amount,
                    "payment_without_bank_gl",
                )
            )
    return rows, transaction_ids


def _payment_bank_diagnostics(company: str, as_of_date: date | None) -> list[ReportRow]:
    """Find posted bank payments without a matching transaction."""
    payment_query = select(PaymentEntry).where(
        PaymentEntry.company == company,
        PaymentEntry.docstatus == 1,
        PaymentEntry.bank_account_id.is_not(None),
    )
    if as_of_date:
        payment_query = payment_query.where(PaymentEntry.posting_date <= as_of_date)
    rows: list[ReportRow] = []
    for payment in database.session.execute(payment_query).scalars():
        linked = database.session.execute(
            select(BankTransaction.id).where(BankTransaction.payment_entry_id == payment.id).limit(1)
        ).scalar_one_or_none()
        if linked is not None:
            continue
        rows.append(
            _bank_diagnostic_row(
                "payment_entry",
                payment.id,
                payment.posting_date,
                "bank_transaction",
                None,
                _decimal_value(payment.paid_amount or payment.received_amount),
                "posting_without_bank_transaction",
            )
        )
    return rows


def _reconciliation_item_diagnostics(transaction_ids: set[str], company: str | None = None) -> list[ReportRow]:
    """Find active reconciliation items whose bank transaction is missing.

    También diagnostica partidas bancarias activas sin contexto contable
    persistido (moneda/pierna), que deben migrarse con backfill o revisarse.
    """
    item_query = (
        select(ReconciliationItem)
        .join(Reconciliation, ReconciliationItem.reconciliation_id == Reconciliation.id)
        .where(
            ReconciliationItem.source_type == "bank_transaction",
            ReconciliationItem.status != "cancelled",
        )
    )
    if company:
        item_query = item_query.where(Reconciliation.company == company)
    rows: list[ReportRow] = []
    flagged_ids: set[str] = set()
    for item in database.session.execute(item_query).scalars():
        if item.source_id not in transaction_ids:
            flagged_ids.add(item.id)
            rows.append(
                _bank_diagnostic_row(
                    "bank_transaction",
                    item.source_id,
                    item.reconciliation_date,
                    item.target_type,
                    item.target_id,
                    _decimal_value(item.allocated_amount or item.amount),
                    "orphan_reconciliation_item",
                )
            )
    context_query = (
        select(ReconciliationItem)
        .join(Reconciliation, ReconciliationItem.reconciliation_id == Reconciliation.id)
        .where(
            ReconciliationItem.source_type == "bank_transaction",
            ReconciliationItem.status != "cancelled",
            ReconciliationItem.currency.is_(None),
        )
    )
    if company:
        context_query = context_query.where(Reconciliation.company == company)
    for item in database.session.execute(context_query).scalars():
        if item.id in flagged_ids:
            continue
        rows.append(
            _bank_diagnostic_row(
                "bank_transaction",
                item.source_id,
                item.reconciliation_date,
                item.target_type,
                item.target_id,
                _decimal_value(item.allocated_amount or item.amount),
                "reconciliation_item_missing_context",
            )
        )
    return rows


def _bank_orphan_diagnostics(company: str, as_of_date: date | None) -> list[ReportRow]:
    """Detecta vínculos bancarios rotos sin confundirlos con partidas pendientes."""
    transaction_rows, transaction_ids = _transaction_bank_diagnostics(company, as_of_date)
    return (
        transaction_rows
        + _payment_bank_diagnostics(company, as_of_date)
        + _reconciliation_item_diagnostics(transaction_ids, company)
    )


def _reconciliation_cancel_dates(as_of_date: date | None) -> dict[str, date]:
    """Carga fechas de cancelación de pagos para aplicar cortes históricos."""
    if not as_of_date:
        return {}
    from cacao_accounting.database import AuditTrail

    audit_records = database.session.execute(
        select(AuditTrail.document_id, AuditTrail.timestamp).where(
            AuditTrail.document_type == "payment_entry",
            AuditTrail.action == "cancelled",
        )
    ).all()
    return {doc_id: timestamp.date() for doc_id, timestamp in audit_records if timestamp}


def _reconciliation_report_rows(query: Any, cancel_dates: dict[str, date], as_of_date: date | None) -> list[ReportRow]:
    """Convierte reconciliaciones en filas respetando el estado al corte."""
    rows: list[ReportRow] = []
    for reconciliation, item in database.session.execute(query).all():
        if item.status == "cancelled":
            cancel_date = cancel_dates.get(item.target_id)
            if not (as_of_date and cancel_date and cancel_date > as_of_date):
                continue
            status = "reconciled"
        else:
            status = item.status
        rows.append(
            ReportRow(
                values={
                    "reconciliation_id": reconciliation.id,
                    "recon_date": reconciliation.recon_date,
                    "recon_type": reconciliation.recon_type,
                    "source_type": item.source_type or item.reference_type,
                    "source_id": item.source_id or item.reference_id,
                    "target_type": item.target_type,
                    "target_id": item.target_id,
                    "amount": _decimal_value(item.allocated_amount or item.amount),
                    "currency": _reconciliation_item_currency(item, reconciliation.company),
                    "status": status,
                }
            )
        )
    return rows


def _reconciliation_reference_ids(rows: Sequence[ReportRow]) -> dict[str, set[str]]:
    """Collect document IDs by type from reconciliation rows."""
    ids_by_type: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        for side in ("source", "target"):
            reference_type = str(row.values.get(f"{side}_type") or "")
            reference_id = str(row.values.get(f"{side}_id") or "")
            if reference_type and reference_id:
                ids_by_type[reference_type].add(reference_id)
    return ids_by_type


def _payment_reference_labels(document_ids: set[str]) -> dict[tuple[str, str], str]:
    """Resolve payment references to document or external reference numbers."""
    labels: dict[tuple[str, str], str] = {}
    query = select(PaymentEntry.id, PaymentEntry.document_no, PaymentEntry.reference_no, PaymentEntry.party_name).where(
        PaymentEntry.id.in_(document_ids)
    )
    for document_id, document_no, reference_no, party_name in database.session.execute(query).all():
        labels[("payment_entry", str(document_id))] = document_no or reference_no or party_name or _("Pago sin número")
    return labels


def _bank_transaction_reference_labels(document_ids: set[str]) -> dict[tuple[str, str], str]:
    """Resolve bank transaction references to statement reference or description."""
    labels: dict[tuple[str, str], str] = {}
    for document_id, reference_number, description, posting_date in database.session.execute(
        select(
            BankTransaction.id,
            BankTransaction.reference_number,
            BankTransaction.description,
            BankTransaction.posting_date,
        ).where(BankTransaction.id.in_(document_ids))
    ).all():
        fallback = _("Movimiento bancario")
        if posting_date:
            fallback = f"{fallback} · {posting_date.isoformat()}"
        labels[("bank_transaction", str(document_id))] = reference_number or description or fallback
    return labels


def _gl_reference_labels(document_ids: set[str]) -> dict[tuple[str, str], str]:
    """Resolve journal references to their document number or posting date."""
    labels: dict[tuple[str, str], str] = {}
    for entry_id, document_no, posting_date in database.session.execute(
        select(GLEntry.id, GLEntry.document_no, GLEntry.posting_date).where(GLEntry.id.in_(document_ids))
    ).all():
        fallback = _("Asiento contable")
        if posting_date:
            fallback = f"{fallback} · {posting_date.isoformat()}"
        labels[("gl_entry", str(entry_id))] = document_no or fallback
    return labels


def _purchase_receipt_reference_labels(document_ids: set[str]) -> dict[tuple[str, str], str]:
    """Resolve purchase receipt lines to receipt numbers and item codes."""
    labels: dict[tuple[str, str], str] = {}
    for line_id, receipt_no, item_code in database.session.execute(
        select(PurchaseReceiptItem.id, PurchaseReceipt.document_no, PurchaseReceiptItem.item_code)
        .join(PurchaseReceipt, PurchaseReceipt.id == PurchaseReceiptItem.purchase_receipt_id)
        .where(PurchaseReceiptItem.id.in_(document_ids))
    ).all():
        readable_receipt = receipt_no or _("Recepción sin número")
        labels[("purchase_receipt_item", str(line_id))] = f"{readable_receipt} · {item_code}"
    return labels


def _reconciliation_reference_labels(rows: Sequence[ReportRow]) -> dict[tuple[str, str], str]:
    """Resolve readable source and target references for reconciliation rows."""
    ids_by_type = _reconciliation_reference_ids(rows)
    labels = _payment_reference_labels(ids_by_type.get("payment_entry", set()))
    labels.update(_bank_transaction_reference_labels(ids_by_type.get("bank_transaction", set())))
    labels.update(_gl_reference_labels(ids_by_type.get("gl_entry", set())))
    labels.update(_purchase_receipt_reference_labels(ids_by_type.get("purchase_receipt_item", set())))
    return labels


def _attach_reconciliation_references(rows: Sequence[ReportRow]) -> None:
    """Add readable references while keeping internal IDs out of report columns."""
    labels = _reconciliation_reference_labels(rows)
    for row in rows:
        for side in ("source", "target"):
            reference_type = str(row.values.get(f"{side}_type") or "")
            reference_id = str(row.values.get(f"{side}_id") or "")
            row.values[f"{side}_reference"] = labels.get((reference_type, reference_id))


def get_reconciliation_report(
    company: str, as_of_date: date | None = None, *, include_purchase_pending: bool = False
) -> PaginatedReport:
    """Devuelve reconciliaciones bancarias y, si se declara, pendientes de compras.

    El valor por defecto excluye Compras: cada llamador debe declarar
    explícitamente que la respuesta incluye pendientes de compras, de modo que
    un llamador nuevo no pueda exponerlos por omisión (#1254, QA2 B8).
    """
    query = (
        select(Reconciliation, ReconciliationItem)
        .join(
            ReconciliationItem,
            ReconciliationItem.reconciliation_id == Reconciliation.id,
        )
        .filter(Reconciliation.company == company)
        .filter(Reconciliation.recon_type == "bank")
    )
    if as_of_date:
        query = query.where(Reconciliation.recon_date <= as_of_date)

    rows = _reconciliation_report_rows(query, _reconciliation_cancel_dates(as_of_date), as_of_date)

    purchase_pending = (
        get_purchase_reconciliation_pending(company=company, as_of_date=as_of_date) if include_purchase_pending else []
    )
    for pending in purchase_pending:
        rows.append(
            ReportRow(
                values={
                    "reconciliation_id": pending.purchase_receipt_id,
                    "recon_date": as_of_date,
                    "recon_type": "purchase_reconciliation",
                    "source_type": "purchase_receipt_item",
                    "source_id": pending.purchase_receipt_item_id,
                    "target_type": None,
                    "target_id": None,
                    "amount": pending.pending_amount,
                    "currency": pending.transaction_currency,
                    "status": pending.status,
                }
            )
        )
    orphan_rows = _bank_orphan_diagnostics(company, as_of_date)
    for row in orphan_rows:
        row.values["currency"] = _bank_reference_currency(
            str(row.values.get("source_type") or ""),
            str(row.values.get("source_id") or "") or None,
            company,
        ) or _bank_reference_currency(
            str(row.values.get("target_type") or ""),
            str(row.values.get("target_id") or "") or None,
            company,
        )
    rows.extend(orphan_rows)
    _attach_reconciliation_references(rows)
    bank_rows = [row for row in rows if row.values.get("recon_type") == "bank"]
    pending_rows = [row for row in rows if row.values.get("recon_type") == "purchase_reconciliation"]
    bank_totals = _currency_totals(bank_rows, ("amount",))
    pending_totals = _currency_totals(pending_rows, ("amount",))
    totals: dict[str, Any] = {
        "bank_reconciled_amount_by_currency": bank_totals["by_currency"],
        "purchase_pending_amount_by_currency": pending_totals["by_currency"],
        "bank_orphan_count": Decimal(len(orphan_rows)),
    }
    if "amount" in bank_totals:
        totals["bank_reconciled_amount"] = bank_totals["amount"]
    if "amount" in pending_totals:
        totals["purchase_pending_amount"] = pending_totals["amount"]
    if "unresolved_currency" in bank_totals:
        totals["bank_reconciled_amount_unresolved_currency"] = bank_totals["unresolved_currency"]["amount"]
    if "unresolved_currency" in pending_totals:
        totals["purchase_pending_amount_unresolved_currency"] = pending_totals["unresolved_currency"]["amount"]
    return PaginatedReport(
        rows=rows,
        totals=totals,
        columns=[
            "recon_date",
            "recon_type",
            "source_type",
            "source_reference",
            "target_type",
            "target_reference",
            "amount",
            "currency",
            "status",
        ],
        ledger_currency=_single_row_currency(rows),
    )


def _build_payment_row_values(
    payment: PaymentEntry,
    bank_account_id: str | None,
    incoming: Decimal,
    outgoing: Decimal,
    bank_accounts: dict[str, BankAccount],
    party_names: dict[str, str],
) -> dict[str, object]:
    bank_account = bank_accounts.get(bank_account_id) if bank_account_id else None
    currency = bank_account.currency if bank_account and bank_account.currency else payment.currency
    return {
        "posting_date": payment.posting_date,
        "document_no": payment.document_no or "—",
        "voucher_type": "payment_entry",
        "bank_account": bank_account.account_name if bank_account else "—",
        "party_name": payment.party_name or party_names.get(payment.party_id, "—"),
        "payment_type": payment.payment_type,
        "reference_no": payment.reference_no,
        "incoming_amount": incoming,
        "outgoing_amount": outgoing,
        "currency": currency,
        "status": "cancelled" if payment.docstatus == 2 else "submitted",
        "remarks": payment.remarks,
        "__voucher_id": str(payment.id),
    }


def _build_transaction_row_values(
    transaction: BankTransaction,
    bank_account: BankAccount | None,
) -> dict[str, object]:
    incoming = _decimal_value(transaction.deposit)
    outgoing = _decimal_value(transaction.withdrawal)
    return {
        "posting_date": transaction.posting_date,
        "document_no": transaction.reference_number or "—",
        "voucher_type": "bank_transaction",
        "bank_account": bank_account.account_name if bank_account else "—",
        "party_name": None,
        "payment_type": "statement",
        "reference_no": transaction.reference_number,
        "incoming_amount": incoming,
        "outgoing_amount": outgoing,
        "currency": bank_account.currency if bank_account else None,
        "status": "reconciled" if transaction.is_reconciled else "pending",
        "remarks": transaction.description,
        "__voucher_id": str(transaction.id),
    }


def _payment_entry_primary_amounts(payment: PaymentEntry) -> tuple[Decimal, Decimal]:
    """Devuelve los importes de ingreso y egreso para la cuenta principal."""
    if payment.payment_type == "receive":
        return _decimal_value(payment.received_amount or payment.paid_amount), Decimal("0")
    if payment.payment_type == "pay":
        return Decimal("0"), _decimal_value(payment.paid_amount or payment.received_amount)
    if payment.payment_type == "credit_note":
        # #2644: la nota de crédito es un depósito y la de débito una salida;
        # sin estos casos el detalle bancario las omitía aunque el GL las
        # registrara.
        return _decimal_value(payment.received_amount or payment.paid_amount), Decimal("0")
    if payment.payment_type == "debit_note":
        return Decimal("0"), _decimal_value(payment.paid_amount or payment.received_amount)
    if payment.payment_type == "internal_transfer":
        return Decimal("0"), _decimal_value(payment.paid_amount)
    return Decimal("0"), Decimal("0")


def _append_payment_rows(
    rows: list[ReportRow],
    payment: PaymentEntry,
    bank_account_id: str | None,
    incoming: Decimal,
    outgoing: Decimal,
    bank_accounts: dict[str, BankAccount],
    party_names: dict[str, str],
) -> tuple[Decimal, Decimal]:
    """Agrega filas de reporte para un movimiento y retorna sus totales."""
    if incoming > 0:
        rows.append(
            ReportRow(
                values=_build_payment_row_values(payment, bank_account_id, incoming, Decimal("0"), bank_accounts, party_names)
            )
        )
    if outgoing > 0:
        rows.append(
            ReportRow(
                values=_build_payment_row_values(payment, bank_account_id, Decimal("0"), outgoing, bank_accounts, party_names)
            )
        )
    return incoming, outgoing


def _payment_entry_target_amount(payment: PaymentEntry) -> Decimal:
    """Devuelve el importe de ingreso para la cuenta destino de una transferencia."""
    return _decimal_value(payment.received_amount or payment.paid_amount)


def _process_payment_entry(
    payment: PaymentEntry,
    filters: BankingFilters,
    bank_accounts: dict[str, BankAccount],
    party_names: dict[str, str],
) -> tuple[list[ReportRow], Decimal, Decimal]:
    """Procesa un PaymentEntry para el reporte de movimientos bancarios."""
    rows: list[ReportRow] = []
    total_incoming = Decimal("0")
    total_outgoing = Decimal("0")

    # 1. Movimiento en la cuenta principal (bank_account_id)
    bank_account_id = payment.bank_account_id
    if bank_account_id and (not filters.bank_account_id or bank_account_id == filters.bank_account_id):
        incoming, outgoing = _payment_entry_primary_amounts(payment)
        incoming_total, outgoing_total = _append_payment_rows(
            rows, payment, bank_account_id, incoming, outgoing, bank_accounts, party_names
        )
        total_incoming += incoming_total
        total_outgoing += outgoing_total

    # 2. Movimiento en la cuenta destino (solo para transferencias internas)
    if payment.payment_type == "internal_transfer" and payment.target_bank_account_id:
        target_bank_id = payment.target_bank_account_id
        if not filters.bank_account_id or target_bank_id == filters.bank_account_id:
            incoming = _payment_entry_target_amount(payment)
            if incoming > 0:
                rows.append(
                    ReportRow(
                        values=_build_payment_row_values(
                            payment,
                            target_bank_id,
                            incoming,
                            Decimal("0"),
                            bank_accounts,
                            party_names,
                        )
                    )
                )
                total_incoming += incoming

    return rows, total_incoming, total_outgoing


def _process_payment_entries(
    filters: BankingFilters,
    bank_accounts: dict[str, BankAccount],
    party_names: dict[str, str],
) -> tuple[list[ReportRow], Decimal, Decimal]:
    rows: list[ReportRow] = []
    total_incoming = Decimal("0")
    total_outgoing = Decimal("0")

    payments = select(PaymentEntry).where(
        PaymentEntry.company == filters.company,
        _document_active_at_cutoff(PaymentEntry, filters.date_to),
    )
    if filters.date_from is not None:
        payments = payments.where(PaymentEntry.posting_date >= filters.date_from)
    if filters.date_to is not None:
        payments = payments.where(PaymentEntry.posting_date <= filters.date_to)

    for payment in database.session.execute(
        payments.order_by(PaymentEntry.posting_date.asc(), PaymentEntry.created.asc())
    ).scalars():
        entry_rows, entry_incoming, entry_outgoing = _process_payment_entry(payment, filters, bank_accounts, party_names)
        rows.extend(entry_rows)
        total_incoming += entry_incoming
        total_outgoing += entry_outgoing

    return rows, total_incoming, total_outgoing


def _process_bank_transactions(
    filters: BankingFilters,
    bank_accounts: dict[str, BankAccount],
) -> list[ReportRow]:
    rows: list[ReportRow] = []
    transactions = select(BankTransaction).join(BankAccount, BankTransaction.bank_account_id == BankAccount.id)
    transactions = transactions.where(BankAccount.company == filters.company, BankTransaction.payment_entry_id.is_(None))
    if filters.bank_account_id:
        transactions = transactions.where(BankTransaction.bank_account_id == filters.bank_account_id)
    if filters.date_from is not None:
        transactions = transactions.where(BankTransaction.posting_date >= filters.date_from)
    if filters.date_to is not None:
        transactions = transactions.where(BankTransaction.posting_date <= filters.date_to)

    for transaction in database.session.execute(
        transactions.order_by(BankTransaction.posting_date.asc(), BankTransaction.created.asc())
    ).scalars():
        bank_account = bank_accounts.get(transaction.bank_account_id)
        rows.append(ReportRow(values=_build_transaction_row_values(transaction, bank_account)))
    return rows


def _compute_running_balance(
    rows: list[ReportRow], opening_balance: Decimal | dict[str, Decimal] = Decimal("0")
) -> Decimal | dict[str, Decimal]:
    if isinstance(opening_balance, dict):
        balances = {currency: _decimal_value(value) for currency, value in opening_balance.items()}
        for row in rows:
            currency = str(row.values.get("currency") or "unresolved_currency")
            balances[currency] = (
                balances.get(currency, Decimal("0"))
                + _decimal_value(row.values["incoming_amount"])
                - _decimal_value(row.values["outgoing_amount"])
            )
            row.values["running_balance"] = balances[currency]
        return balances
    running_balance = opening_balance
    for row in rows:
        running_balance += _decimal_value(row.values["incoming_amount"]) - _decimal_value(row.values["outgoing_amount"])
        row.values["running_balance"] = running_balance
    return running_balance


def _bank_movement_rows(
    effective_filters: BankingFilters,
    bank_accounts: dict[str, BankAccount],
    party_names: dict[str, str],
) -> list[ReportRow]:
    """Combina y ordena los movimientos de pagos y extractos bancarios."""
    payment_rows, _, _ = _process_payment_entries(effective_filters, bank_accounts, party_names)
    transaction_rows = _process_bank_transactions(effective_filters, bank_accounts)
    rows = payment_rows + transaction_rows
    rows.sort(
        key=lambda row: (
            row.values.get("posting_date") or date.min,
            str(row.values.get("document_no") or ""),
            str(row.values.get("bank_account") or ""),
        )
    )
    return rows


def _multicurrency_bank_totals(rows: list[ReportRow], fields: tuple[str, ...]) -> dict[str, dict[str, Decimal]] | None:
    """Acumula totales por moneda cuando el reporte mezcla varias; si no, None."""
    currencies = {str(row.values.get("currency")) if row.values.get("currency") else "unresolved_currency" for row in rows}
    if not currencies or (len(currencies) == 1 and "unresolved_currency" not in currencies):
        return None
    totals = {field: {currency: Decimal("0") for currency in currencies} for field in fields}
    for row in rows:
        currency = str(row.values.get("currency")) if row.values.get("currency") else "unresolved_currency"
        for field in fields:
            totals[field][currency] += _decimal_value(row.values.get(field))
    return totals


def _bank_movement_totals(
    rows: list[ReportRow], running_balance: Decimal | dict[str, Decimal]
) -> tuple[dict[str, Decimal] | Decimal, dict[str, Decimal] | Decimal, dict[str, Decimal] | Decimal]:
    """Calcula ingresos, egresos y saldo acumulado del detalle bancario."""
    multi = _multicurrency_bank_totals(rows, ("incoming_amount", "outgoing_amount"))
    if multi is None:
        single_incoming = sum((_decimal_value(row.values.get("incoming_amount")) for row in rows), Decimal("0"))
        single_outgoing = sum((_decimal_value(row.values.get("outgoing_amount")) for row in rows), Decimal("0"))
        return single_incoming, single_outgoing, running_balance
    incoming = multi["incoming_amount"]
    outgoing = multi["outgoing_amount"]
    if isinstance(running_balance, dict):
        return incoming, outgoing, running_balance
    return incoming, outgoing, {currency: incoming[currency] - outgoing[currency] for currency in incoming}


def _bank_opening_balance(
    effective_filters: BankingFilters,
    bank_accounts: dict[str, BankAccount],
    party_names: dict[str, str],
) -> dict[str, Decimal]:
    """Calcula el saldo anterior al inicio del rango consultado."""
    from dataclasses import replace

    opening: dict[str, Decimal] = {}
    for account in bank_accounts.values():
        if effective_filters.bank_account_id and account.id != effective_filters.bank_account_id:
            continue
        if account.currency:
            opening.setdefault(account.currency, Decimal("0"))
    if effective_filters.date_from is None:
        return opening
    prior_filters = cast(
        BankingFilters,
        replace(
            effective_filters,
            date_from=None,
            date_to=effective_filters.date_from - timedelta(days=1),
        ),
    )
    prior_rows = _bank_movement_rows(prior_filters, bank_accounts, party_names)
    for row in prior_rows:
        currency = str(row.values.get("currency") or "")
        if not currency:
            continue
        opening.setdefault(currency, Decimal("0"))
        opening[currency] += _decimal_value(row.values.get("incoming_amount")) - _decimal_value(
            row.values.get("outgoing_amount")
        )
    return opening


def get_bank_movement_detail(filters: BankingFilters) -> PaginatedReport:
    """Devuelve detalle de movimiento bancario desde pagos y extractos."""
    from dataclasses import replace

    window_start, window_end = _report_window(filters)
    effective_filters = filters
    if not filters.date_from or not filters.date_to:
        effective_filters = replace(
            filters, date_from=filters.date_from or window_start, date_to=filters.date_to or window_end
        )
    bank_accounts = {
        account.id: account
        for account in database.session.execute(select(BankAccount).where(BankAccount.company == filters.company)).scalars()
    }
    party_names = {party.id: party.name for party in database.session.execute(select(Party)).scalars().all()}

    rows = _bank_movement_rows(effective_filters, bank_accounts, party_names)
    opening_balance = _bank_opening_balance(effective_filters, bank_accounts, party_names)
    running_balance = _compute_running_balance(rows, opening_balance)
    total_incoming, total_outgoing, total_running_balance = _bank_movement_totals(rows, running_balance)

    return PaginatedReport(
        rows=rows,
        totals={
            "opening_balance": opening_balance,
            "incoming_amount": total_incoming,
            "outgoing_amount": total_outgoing,
            "running_balance": total_running_balance,
        },
        columns=[
            "posting_date",
            "document_no",
            "voucher_type",
            "bank_account",
            "party_name",
            "payment_type",
            "reference_no",
            "incoming_amount",
            "outgoing_amount",
            "running_balance",
            "currency",
            "status",
            "remarks",
        ],
        total_rows=len(rows),
        ledger_currency=_single_row_currency(rows),
    )


def get_unreconciled_bank_transactions(filters: BankingFilters) -> PaginatedReport:
    """Devuelve extractos bancarios pendientes de conciliación, sin mutar datos."""
    bank_accounts = {
        account.id: account
        for account in database.session.execute(select(BankAccount).where(BankAccount.company == filters.company)).scalars()
    }
    query = (
        select(BankTransaction)
        .join(BankAccount, BankTransaction.bank_account_id == BankAccount.id)
        .where(BankAccount.company == filters.company, BankTransaction.is_reconciled.is_(False))
    )
    if filters.bank_account_id:
        query = query.where(BankTransaction.bank_account_id == filters.bank_account_id)
    if filters.date_from is not None:
        query = query.where(BankTransaction.posting_date >= filters.date_from)
    if filters.date_to is not None:
        query = query.where(BankTransaction.posting_date <= filters.date_to)
    rows = [
        ReportRow(values=_build_transaction_row_values(transaction, bank_accounts.get(transaction.bank_account_id)))
        for transaction in database.session.execute(
            query.order_by(BankTransaction.posting_date.asc(), BankTransaction.created.asc())
        ).scalars()
    ]
    totals = _currency_totals(rows, ("incoming_amount", "outgoing_amount"))
    totals["transaction_count"] = Decimal(len(rows))
    return PaginatedReport(
        rows=rows,
        totals=totals,
        columns=[
            "posting_date",
            "document_no",
            "bank_account",
            "incoming_amount",
            "outgoing_amount",
            "currency",
            "status",
            "remarks",
        ],
        ledger_currency=_single_row_currency(rows),
    )


def _withholding_lines(lines_json: str | None) -> list[dict[str, Any]]:
    """Decode valid withholding line objects from one certificate snapshot."""
    try:
        lines = json.loads(lines_json or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(lines, list):
        return []
    return [line for line in lines if isinstance(line, dict)]


def _withholding_report_row(certificate: Any, line: dict[str, Any], payment: Any, supplier: Any) -> ReportRow:
    """Build one withholding line with its certificate currency attached."""
    return ReportRow(
        {
            "posting_date": certificate.posting_date,
            "certificate_no": certificate.certificate_no,
            "payment_no": getattr(payment, "document_no", "") or "—",
            "supplier_name": certificate.supplier_name,
            "supplier_tax_id": getattr(supplier, "tax_id", "") or "",
            "concept": line.get("concept", ""),
            "base_amount": _decimal_value(line.get("base_amount")),
            "rate": _decimal_value(line.get("rate")),
            "withheld_amount": _decimal_value(line.get("amount")),
            "currency": certificate.currency,
        }
    )


def get_monthly_withholding_report(company: str, year: int, month: int) -> PaginatedReport:
    """Return the fiscal detail of withholding certificates for one month.

    The report is based only on issued certificates, therefore cancelled or
    draft payments cannot inflate the fiscal declaration. Rows retain each
    withholding concept and its base, rate and amount.
    """
    if month < 1 or month > 12:
        raise ValueError(_("El mes fiscal debe estar entre 1 y 12."))
    start = date(year, month, 1)
    end = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
    certificates = (
        database.session.execute(
            select(WithholdingCertificate)
            .where(
                WithholdingCertificate.company == company,
                WithholdingCertificate.docstatus == 1,
                WithholdingCertificate.status == "issued",
                WithholdingCertificate.posting_date >= start,
                WithholdingCertificate.posting_date < end,
            )
            .order_by(WithholdingCertificate.posting_date, WithholdingCertificate.certificate_no)
        )
        .scalars()
        .all()
    )
    rows: list[ReportRow] = []
    withheld_by_currency: dict[str, Decimal] = {}
    withheld_unresolved_currency = Decimal("0")
    line_count = 0
    for certificate in certificates:
        payment = database.session.get(PaymentEntry, certificate.payment_id)
        supplier = database.session.get(Party, certificate.supplier_id)
        for line in _withholding_lines(certificate.lines_json):
            amount = _decimal_value(line.get("amount"))
            currency_code = certificate.currency
            if currency_code:
                withheld_by_currency[currency_code] = withheld_by_currency.get(currency_code, Decimal("0")) + amount
            else:
                withheld_unresolved_currency += amount
            line_count += 1
            rows.append(_withholding_report_row(certificate, line, payment, supplier))
    totals: dict[str, Any] = {
        # #1636: no se suman monedas distintas; el formateador del reporte
        # presenta cada codigo con su importe.
        "withheld_amount": withheld_by_currency,
        "certificate_count": Decimal(len(certificates)),
        "line_count": Decimal(line_count),
    }
    if withheld_unresolved_currency:
        totals["withheld_amount_unresolved_currency"] = withheld_unresolved_currency
    return PaginatedReport(
        rows=rows,
        totals=totals,
        columns=[
            "posting_date",
            "certificate_no",
            "payment_no",
            "supplier_name",
            "supplier_tax_id",
            "concept",
            "base_amount",
            "rate",
            "withheld_amount",
            "currency",
        ],
        total_rows=len(rows),
        page=1,
        page_size=max(len(rows), 1),
        ledger_currency=_single_row_currency(rows),
    )


def _compute_account_receipts_and_payments(
    bank_account_id: str,
    company: str,
    as_of_date: date | None,
) -> tuple[Decimal, Decimal]:
    receipts = Decimal("0")
    payments = Decimal("0")
    movements_query = _bank_account_movements_query(bank_account_id, company, as_of_date)
    for payment in database.session.execute(movements_query).scalars():
        receipt_amount, payment_amount = _bank_account_payment_movements(payment, bank_account_id)
        receipts += receipt_amount
        payments += payment_amount
    return receipts, payments


def _bank_account_movements_query(bank_account_id: str, company: str, as_of_date: date | None) -> Any:
    """Construye la consulta de movimientos que afectan una cuenta bancaria.

    Solo incluye PaymentEntry posteadas (docstatus == 1) para reportes consistentes.
    """
    movements_query = select(PaymentEntry).where(PaymentEntry.company == company, PaymentEntry.docstatus == 1)
    movements_query = movements_query.where(
        (PaymentEntry.bank_account_id == bank_account_id) | (PaymentEntry.target_bank_account_id == bank_account_id)
    )
    if as_of_date is not None:
        movements_query = movements_query.where(PaymentEntry.posting_date <= as_of_date)
    return movements_query


def _bank_account_payment_movements(payment: PaymentEntry, bank_account_id: str) -> tuple[Decimal, Decimal]:
    """Devuelve el impacto de un PaymentEntry sobre una cuenta bancaria."""
    return (
        _bank_account_receipt_amount(payment, bank_account_id),
        _bank_account_payment_amount(payment, bank_account_id),
    )


def _bank_account_receipt_amount(payment: PaymentEntry, bank_account_id: str) -> Decimal:
    """Devuelve el importe recibido por una cuenta bancaria para un pago."""
    if payment.payment_type == "receive":
        return _received_payment_amount(payment, bank_account_id)
    if payment.payment_type == "credit_note":
        return _bank_note_amount(payment, bank_account_id)
    if payment.payment_type == "internal_transfer":
        return _transfer_receipt_amount(payment, bank_account_id)
    return Decimal("0")


def _bank_account_payment_amount(payment: PaymentEntry, bank_account_id: str) -> Decimal:
    """Devuelve el importe pagado por una cuenta bancaria para un pago."""
    if payment.payment_type == "pay":
        return _paid_payment_amount(payment, bank_account_id)
    if payment.payment_type == "debit_note":
        return _bank_note_amount(payment, bank_account_id)
    if payment.payment_type == "internal_transfer":
        return _transfer_payment_amount(payment, bank_account_id)
    return Decimal("0")


def _bank_note_amount(payment: PaymentEntry, bank_account_id: str) -> Decimal:
    """Devuelve el importe de una nota bancaria aplicado a la cuenta indicada.

    La nota de crédito acredita la cuenta (depósito) y la de débito la carga
    (salida); ambas operan sobre la misma cuenta bancaria seleccionada.
    """
    if payment.bank_account_id != bank_account_id:
        return Decimal("0")
    if payment.payment_type == "credit_note":
        return _decimal_value(payment.received_amount)
    return _decimal_value(payment.paid_amount)


def _received_payment_amount(payment: PaymentEntry, bank_account_id: str) -> Decimal:
    """Calcula el importe recibido cuando la cuenta principal coincide."""
    if payment.bank_account_id != bank_account_id:
        return Decimal("0")
    return _decimal_value(payment.received_amount or payment.paid_amount)


def _paid_payment_amount(payment: PaymentEntry, bank_account_id: str) -> Decimal:
    """Calcula el importe pagado cuando la cuenta principal coincide."""
    if payment.bank_account_id != bank_account_id:
        return Decimal("0")
    return _decimal_value(payment.paid_amount or payment.received_amount)


def _transfer_receipt_amount(payment: PaymentEntry, bank_account_id: str) -> Decimal:
    """Calcula el importe recibido por la cuenta destino de una transferencia."""
    if payment.target_bank_account_id != bank_account_id:
        return Decimal("0")
    return _decimal_value(payment.received_amount or payment.paid_amount)


def _transfer_payment_amount(payment: PaymentEntry, bank_account_id: str) -> Decimal:
    """Calcula el importe pagado por la cuenta origen de una transferencia."""
    if payment.bank_account_id != bank_account_id:
        return Decimal("0")
    return _decimal_value(payment.paid_amount)


def _compute_gl_balances(
    company: str,
    bank_account_id: str,
    as_of_date: date | None,
    bank_currency: str,
    functional_currency: str,
) -> tuple[Decimal, Decimal]:
    """Return the bank-currency and functional-currency balances from GL."""
    from cacao_accounting.cancellation_scope import effective_gl_scope

    gl_balance_query = select(GLEntry).where(
        GLEntry.company == company,
        GLEntry.bank_account_id == bank_account_id,
        *effective_gl_scope(as_of_date),
    )
    ledger_id = primary_ledger_id(company)
    if ledger_id:
        gl_balance_query = gl_balance_query.where(GLEntry.ledger_id == ledger_id)
    if as_of_date is not None:
        gl_balance_query = gl_balance_query.where(GLEntry.posting_date <= as_of_date)
    bank_balance = Decimal("0")
    functional_balance = Decimal("0")
    entries = database.session.execute(gl_balance_query).scalars()
    for entry in entries:
        account_currency = entry.account_currency
        debit_in_account_currency = entry.debit_in_account_currency
        credit_in_account_currency = entry.credit_in_account_currency
        company_amount = _decimal_value(entry.debit) - _decimal_value(entry.credit)
        source_currency = entry.company_currency or functional_currency
        functional_balance += _convert_to_ledger_currency(
            company_amount,
            source_currency,
            functional_currency,
            entry.posting_date,
        )
        if account_currency == bank_currency and (
            debit_in_account_currency is not None or credit_in_account_currency is not None
        ):
            bank_balance += _decimal_value(debit_in_account_currency) - _decimal_value(credit_in_account_currency)
            continue
        if not source_currency:
            raise ValueError(_("La entrada GL no tiene moneda funcional para convertir el saldo bancario."))
        bank_balance += _convert_to_ledger_currency(company_amount, source_currency, bank_currency, entry.posting_date)
    return bank_balance, functional_balance


def _bank_balance_totals(
    rows: list[ReportRow],
) -> tuple[dict[str, Decimal] | Decimal, dict[str, Decimal] | Decimal, dict[str, Decimal] | Decimal]:
    """Calcula recibos, pagos y saldo final del resumen bancario."""
    multi = _multicurrency_bank_totals(rows, ("receipts_amount", "payments_amount", "ending_balance"))
    if multi is None:
        receipts = sum((_decimal_value(row.values["receipts_amount"]) for row in rows), Decimal("0"))
        payments = sum((_decimal_value(row.values["payments_amount"]) for row in rows), Decimal("0"))
        ending = sum((_decimal_value(row.values["ending_balance"]) for row in rows), Decimal("0"))
        return receipts, payments, ending
    return multi["receipts_amount"], multi["payments_amount"], multi["ending_balance"]


def get_bank_balance_summary(filters: BankingFilters) -> PaginatedReport:
    """Devuelve resumen de saldos bancarios por cuenta."""
    company_record = database.session.execute(select(Entity).filter_by(code=filters.company)).scalar_one_or_none()
    company_currency = company_record.currency if company_record else None
    primary_book = database.session.get(Book, primary_ledger_id(filters.company))
    functional_currency = (primary_book.currency if primary_book else None) or company_currency
    functional_currency = str(functional_currency or "").strip().upper()
    if not functional_currency:
        raise ValueError(_("El libro principal no tiene moneda funcional configurada."))
    bank_accounts_query = select(BankAccount).where(BankAccount.company == filters.company)
    if filters.bank_account_id:
        bank_accounts_query = bank_accounts_query.where(BankAccount.id == filters.bank_account_id)
    bank_accounts = database.session.execute(bank_accounts_query.order_by(BankAccount.account_name.asc())).scalars().all()

    rows: list[ReportRow] = []
    for bank_account in bank_accounts:
        bank_currency = bank_account.currency or company_currency
        if not bank_currency:
            raise ValueError(_("La cuenta bancaria no tiene una moneda configurada."))
        balance, functional_balance = _compute_gl_balances(
            filters.company,
            bank_account.id,
            filters.as_of_date,
            bank_currency,
            functional_currency,
        )
        receipts, payments = _compute_account_receipts_and_payments(bank_account.id, filters.company, filters.as_of_date)

        rows.append(
            ReportRow(
                values={
                    "bank_account": bank_account.account_name,
                    "account_no": bank_account.account_no,
                    "currency": bank_currency,
                    "functional_currency": functional_currency,
                    "receipts_amount": receipts,
                    "payments_amount": payments,
                    "ending_balance": balance,
                    "functional_ending_balance": functional_balance,
                }
            )
        )

    total_receipts, total_payments, total_ending = _bank_balance_totals(rows)
    total_functional_ending = sum(
        (_decimal_value(row.values["functional_ending_balance"]) for row in rows),
        Decimal("0"),
    )

    return PaginatedReport(
        rows=rows,
        totals={
            "receipts_amount": total_receipts,
            "payments_amount": total_payments,
            "ending_balance": total_ending,
            "functional_ending_balance": total_functional_ending,
        },
        columns=[
            "bank_account",
            "account_no",
            "currency",
            "receipts_amount",
            "payments_amount",
            "ending_balance",
            "functional_currency",
            "functional_ending_balance",
        ],
        total_rows=len(rows),
        ledger_currency=functional_currency,
    )


def _resolve_ledger(company: str, ledger: str | None) -> Book | None:
    query = select(Book).where(
        Book.entity == company,
        Book.status == "activo",
    )
    if ledger:
        query = query.where(or_(Book.id == ledger, Book.code == ledger))
    else:
        query = query.order_by(Book.default.desc(), Book.is_primary.desc(), Book.code.asc())
    return database.session.execute(query).scalars().first()


def _period_bounds(company: str, period_value: str | None) -> tuple[date | None, date | None, AccountingPeriod | None]:
    """Resuelve un ``AccountingPeriod`` por id o por nombre dentro de la compañía.

    Acepta ambas formas para que las URL legadas que pasan el nombre sigan
    funcionando, mientras que el contrato moderno (selector de período) usa
    el id. Si dos períodos comparten nombre, el id permite desambiguar.
    """
    if not period_value:
        return None, None, None
    period = database.session.execute(
        select(AccountingPeriod).where(AccountingPeriod.entity == company, AccountingPeriod.id == period_value)
    ).scalar_one_or_none()
    if period is None:
        period = (
            database.session.execute(
                select(AccountingPeriod).where(AccountingPeriod.entity == company, AccountingPeriod.name == period_value)
            )
            .scalars()
            .first()
        )
    if period is None:
        return None, None, None
    return period.start, period.end, period


def _report_period_bounds(filters: Any) -> tuple[date | None, date | None, AccountingPeriod | None]:
    """Resuelve los límites temporales de un reporte.

    Prioriza el rango de períodos contables completos (``period_from`` /
    ``period_to``); cuando no está presente conserva la resolución clásica por
    el nombre o id del ``accounting_period``.
    """
    period_from = getattr(filters, "period_from", None)
    period_to = getattr(filters, "period_to", None)
    if period_from or period_to:
        from cacao_accounting.reportes.periods import resolve_period_range

        period_range = resolve_period_range(filters.company, period_from, period_to)
        if period_range is not None:
            return period_range.period_start, period_range.period_end, period_range.to_period
    return _period_bounds(filters.company, getattr(filters, "accounting_period", None))


def _report_period_ids(filters: Any) -> list[str]:
    """Devuelve los identificadores de período del filtro dimensional.

    El período contable es una dimensión: la consulta del reporte acota por
    ``accounting_period_id IN (ids)``. Se resuelve desde el rango de períodos
    completos (ids de primera prioridad) o, en su defecto, desde el único período
    indicado por nombre. Devuelve una lista vacía cuando no hay período resuelto.
    """
    period_from = getattr(filters, "period_from", None)
    period_to = getattr(filters, "period_to", None)
    if period_from or period_to:
        from cacao_accounting.reportes.periods import period_ids_in_range

        return period_ids_in_range(filters.company, period_from, period_to)
    period_value = getattr(filters, "accounting_period", None)
    _, _, period = _period_bounds(filters.company, period_value)
    return [str(period.id)] if period is not None else []


def _report_window(filters: Any) -> tuple[date | None, date | None]:
    """Resuelve la ventana temporal efectiva de un reporte operativo.

    Prioriza las fechas explícitas (``date_from``/``date_to``); cuando están
    ausentes deriva el rango desde los períodos contables completos.
    """
    period_start, period_end, _ = _report_period_bounds(filters)
    start = getattr(filters, "date_from", None) or period_start
    end = getattr(filters, "date_to", None) or period_end
    return start, end


def _apply_gl_filters(
    query: Any,
    filters: FinancialReportFilters,
    period_start: date | None,
    period_end: date | None,
    period_ids: list[str] | None = None,
) -> Any:
    query = _apply_base_filters(query, filters)
    query = _apply_account_filters(query, filters)
    query = _apply_party_filters(query, filters)
    query = _apply_cancellation_scope(query, filters, period_end)
    query = _apply_status_filter(query, filters, period_end)
    query = _apply_period_filter(query, period_ids, period_start, period_end)
    return query


def _apply_base_filters(query: Any, filters: FinancialReportFilters) -> Any:
    query = query.where(GLEntry.company == filters.company)
    if not filters.include_closing:
        query = query.where(GLEntry.is_fiscal_year_closing.is_(False))
    if filters.voucher_number:
        like_value = f"%{filters.voucher_number.strip()}%"
        query = query.where(GLEntry.document_no.ilike(like_value))
    return query


def _apply_hierarchical_filter(query: Any, column: Any, code_value: str, model_class: Any) -> Any:
    """Aplica filtro jerarquico con soporte de descendientes."""
    node = database.session.execute(select(model_class).filter_by(code=code_value)).scalar_one_or_none()
    if node:
        codes_list = [node.code] + [d.code for d in node.descendants]
        return query.where(column.in_(codes_list))
    return query.where(column == code_value)


def _apply_account_filters(query: Any, filters: FinancialReportFilters) -> Any:
    from cacao_accounting.database import Unit, Project

    if filters.account_code:
        query = query.where(GLEntry.account_code == filters.account_code)
    if filters.account_from:
        query = query.where(GLEntry.account_code >= filters.account_from)
    if filters.account_to:
        query = query.where(GLEntry.account_code <= filters.account_to)
    if filters.cost_center_code:
        query = query.where(GLEntry.cost_center_code == filters.cost_center_code)
    if filters.unit_code:
        if filters.include_descendants:
            query = _apply_hierarchical_filter(query, GLEntry.unit_code, filters.unit_code, Unit)
        else:
            query = query.where(GLEntry.unit_code == filters.unit_code)
    if filters.project_code:
        if filters.include_descendants:
            query = _apply_hierarchical_filter(query, GLEntry.project_code, filters.project_code, Project)
        else:
            query = query.where(GLEntry.project_code == filters.project_code)
    return query


def _apply_party_filters(query: Any, filters: FinancialReportFilters) -> Any:
    if filters.party_type:
        query = query.where(GLEntry.party_type == filters.party_type)
    if filters.party_id:
        query = query.where(GLEntry.party_id == filters.party_id)
    if filters.voucher_type:
        query = query.where(func.lower(GLEntry.voucher_type) == filters.voucher_type.strip().lower())
    return query


def _apply_cancellation_scope(
    query: Any,
    filters: FinancialReportFilters,
    as_of_date: date | None,
) -> Any:
    from cacao_accounting.cancellation_scope import effective_gl_scope

    if filters.include_cancellations or filters.status == "cancelled":
        return query
    return query.where(*effective_gl_scope(as_of_date))


def _apply_status_filter(
    query: Any,
    filters: FinancialReportFilters,
    as_of_date: date | None,
) -> Any:
    from cacao_accounting.cancellation_scope import cancelled_originals_scope, effective_gl_scope

    if filters.status == "cancelled":
        query = query.where(*cancelled_originals_scope(as_of_date))
    elif filters.status in {"submitted", "posted"}:
        query = query.where(*effective_gl_scope(as_of_date))
    return query


def _period_dimension_clause(period_ids: list[str] | None, period_start: date | None, period_end: date | None) -> Any:
    """Construye el predicado dimensional del período, sin sustituirlo por fechas.

    El filtro principal es ``GLEntry.accounting_period_id IN (period_ids)``. Las
    fechas solo actúan como transición controlada para asientos sin período
    asignado (``accounting_period_id IS NULL``, datos heredados); nunca reemplazan
    la identidad dimensional. Devuelve ``None`` cuando no hay período resuelto.
    """
    if not period_ids:
        return None
    null_fallback_conditions: list[Any] = []
    if period_start is not None:
        null_fallback_conditions.append(GLEntry.posting_date >= period_start)
    if period_end is not None:
        null_fallback_conditions.append(GLEntry.posting_date <= period_end)
    null_fallback = and_(GLEntry.accounting_period_id.is_(None), *null_fallback_conditions)
    return or_(GLEntry.accounting_period_id.in_(period_ids), null_fallback)


def _apply_period_filter(query: Any, period_ids: list[str] | None, period_start: date | None, period_end: date | None) -> Any:
    dimension_clause = _period_dimension_clause(period_ids, period_start, period_end)
    if dimension_clause is not None:
        return query.where(dimension_clause)
    if period_start is not None:
        query = query.where(GLEntry.posting_date >= period_start)
    if period_end is not None:
        query = query.where(GLEntry.posting_date <= period_end)
    return query


def _gl_sort_order(sort_by: str, sort_dir: str) -> tuple[Any, Any]:
    """Construye un orden determinista compartido por consulta y ventanas."""
    sort_columns = {
        "posting_date": GLEntry.posting_date,
        "document_no": GLEntry.document_no,
        "account_code": GLEntry.account_code,
        "debit": GLEntry.debit,
        "credit": GLEntry.credit,
        "created": GLEntry.created,
    }
    column = sort_columns.get(sort_by, GLEntry.posting_date)
    direction = column.desc() if sort_dir.lower() == "desc" else column.asc()
    return direction, GLEntry.id.asc()


def _sorted_gl_query(query: Any, sort_by: str, sort_dir: str) -> Any:
    return query.order_by(*_gl_sort_order(sort_by, sort_dir))


def _movement_voucher_status(entry: GLEntry) -> str:
    """Devuelve el estado visible de una línea del mayor."""
    if entry.is_cancelled:
        return "cancelled"
    if entry.is_reversal:
        return "reversal"
    return "submitted"


def _movement_cancellation_metadata(entry: GLEntry) -> dict[str, Any]:
    """Obtiene la transición y los metadatos de cancelación de una línea."""
    transitions = database.session.execute(
        select(DocumentTransition)
        .where(
            DocumentTransition.source_type == entry.voucher_type,
            or_(
                DocumentTransition.source_id == entry.voucher_id,
                DocumentTransition.target_id == entry.voucher_id,
            ),
        )
        .order_by(DocumentTransition.executed_at.desc(), DocumentTransition.id.desc())
    ).scalars()
    transition = None
    for candidate in transitions:
        if candidate.transition_type == "cancellation":
            transition = candidate
            break
        if not _is_posted_reversal_transition(candidate):
            continue
        target_status = database.session.execute(
            select(ComprobanteContable.status).where(ComprobanteContable.id == candidate.target_id)
        ).scalar_one_or_none()
        if target_status == "submitted":
            transition = candidate
            break
    if transition is None:
        return {
            "is_cancelled": bool(entry.is_cancelled),
            "is_reversal": bool(entry.is_reversal),
            "reversal_of": entry.reversal_of,
            "cancellation_date": None,
            "cancellation_requested_at": None,
            "cancellation_executed_at": None,
            "cancellation_actor": None,
            "cancellation_reason": None,
        }
    return {
        "is_cancelled": bool(entry.is_cancelled),
        "is_reversal": bool(entry.is_reversal),
        "reversal_of": entry.reversal_of,
        "cancellation_date": transition.posting_date,
        "cancellation_requested_at": transition.requested_at,
        "cancellation_executed_at": transition.executed_at,
        "cancellation_actor": transition.actor_user_id,
        "cancellation_reason": transition.reason,
    }


def _is_posted_reversal_transition(transition: DocumentTransition) -> bool:
    """Recognize append-only reversal attempts without exposing rejected drafts as ledger events."""
    if transition.transition_type == "reversal":
        return True
    if not transition.transition_type.startswith(JOURNAL_REVERSAL_RETRY_PREFIX):
        return False
    retry_number = transition.transition_type.removeprefix(JOURNAL_REVERSAL_RETRY_PREFIX)
    return retry_number.isdigit() and len(retry_number) == 5


def _movement_detail_row_values(
    entry: GLEntry,
    account: Accounts | None,
    period: AccountingPeriod | None,
    party: Party | None,
    selected_ledger: Book,
    running_balance: Decimal | None,
    include_running_balance: bool,
    include_cancellation_metadata: bool = False,
) -> dict[str, Any]:
    """Construye el diccionario de salida para una fila de movimiento contable."""
    account_code = entry.account_code or (account.code if account else "") or ""
    row_values: dict[str, Any] = {
        "posting_date": entry.posting_date,
        "accounting_period": period.name if period else None,
        "document_no": entry.document_no or "—",
        "voucher_type": entry.voucher_type,
        "account_code": account_code,
        "account_name": account.name if account else None,
        "debit": _decimal_value(entry.debit),
        "credit": _decimal_value(entry.credit),
        "currency": selected_ledger.currency or entry.company_currency or entry.account_currency,
        "ledger": selected_ledger.code,
        "company": entry.company,
        "cost_center": entry.cost_center_code,
        "unit": entry.unit_code,
        "project": entry.project_code,
        "party_type": entry.party_type,
        "party_id": party.name or party.code if party else "—",
        "__party_group_label": f"{party.name} ({party.code})" if party else "—",
        "__voucher_id": str(entry.voucher_id or ""),
        "line_comment": entry.remarks,
        "created_by": entry.created_by,
        "created_at": entry.created,
        "voucher_status": _movement_voucher_status(entry),
    }
    if include_cancellation_metadata:
        row_values.update(_movement_cancellation_metadata(entry))
    if include_running_balance and running_balance is not None:
        row_values["running_balance"] = running_balance
    return row_values


def _collect_movement_detail_rows(
    entries: Sequence[tuple[GLEntry, Accounts | None, AccountingPeriod | None, Party | None]],
    selected_ledger: Book,
    filters: FinancialReportFilters,
    display_from_index: int,
    opening_balances: dict[str, Decimal],
) -> tuple[list[ReportRow], Decimal, Decimal]:
    """Convierte las entradas del mayor en filas y totales para el reporte."""
    running_per_account: dict[str, Decimal] = defaultdict(Decimal, opening_balances)
    rows: list[ReportRow] = []
    total_debit = Decimal("0")
    total_credit = Decimal("0")

    for index, (entry, account, period, party) in enumerate(entries):
        account_code = entry.account_code or (account.code if account else None) or ""
        debit = _decimal_value(entry.debit)
        credit = _decimal_value(entry.credit)
        running_per_account[account_code] += debit - credit
        if index < display_from_index:
            continue

        total_debit += debit
        total_credit += credit
        row_values = _movement_detail_row_values(
            entry,
            account,
            period,
            party,
            selected_ledger,
            running_per_account[account_code],
            filters.include_running_balance,
            filters.include_cancellations or filters.status == "cancelled",
        )
        rows.append(ReportRow(values=row_values))

    return rows, total_debit, total_credit


def _movement_detail_query(
    filters: FinancialReportFilters,
    period_start: date | None,
    period_end: date | None,
    period_ids: list[str],
    selected_ledger: Book,
) -> Any:
    """Construye la consulta base del detalle de movimiento contable.

    El filtro del período es dimensional: se acota por ``accounting_period_id``
    (la fuente de verdad), no por un rango de fechas sustituto.
    """
    query = (
        select(GLEntry, Accounts, AccountingPeriod, Party)
        .join(Accounts, (Accounts.id == GLEntry.account_id), isouter=True)
        .join(AccountingPeriod, (AccountingPeriod.id == GLEntry.accounting_period_id), isouter=True)
        .join(Party, (Party.id == GLEntry.party_id), isouter=True)
    )
    query = _apply_gl_filters(query, filters, period_start, period_end, period_ids).where(
        GLEntry.ledger_id == selected_ledger.id
    )
    return _sorted_gl_query(query, filters.sort_by, filters.sort_dir)


def _movement_detail_opening_balances(
    filters: FinancialReportFilters,
    period_start: date | None,
    selected_ledger: Book,
) -> dict[str, Decimal]:
    """Obtiene el saldo por cuenta anterior al primer día del detalle visible."""
    if not filters.include_running_balance or period_start is None:
        return {}

    opening_filters = cast(FinancialReportFilters, replace(filters, accounting_period=None, period_from=None, period_to=None))
    query = select(
        GLEntry.account_code,
        Accounts.code,
        func.sum(GLEntry.debit - GLEntry.credit),
    ).join(
        Accounts,
        Accounts.id == GLEntry.account_id,
        isouter=True,
    )
    query = _apply_gl_filters(query, opening_filters, None, None, []).where(
        GLEntry.ledger_id == selected_ledger.id,
        GLEntry.posting_date < period_start,
    )
    opening_balances: dict[str, Decimal] = {}
    for entry_code, account_code, balance in database.session.execute(
        query.group_by(GLEntry.account_code, Accounts.code)
    ).all():
        code = str(entry_code or account_code or "")
        opening_balances[code] = opening_balances.get(code, Decimal("0")) + _decimal_value(balance)
    return opening_balances


def _movement_group_expression(group_by: str) -> Any | None:
    """Resuelve únicamente dimensiones del detalle disponibles en el selector."""
    expressions = {
        "account_code": func.coalesce(func.nullif(GLEntry.account_code, ""), Accounts.code, ""),
        "unit_code": GLEntry.unit_code,
        "project_code": GLEntry.project_code,
        "voucher_type": GLEntry.voucher_type,
        "document_no": func.coalesce(func.nullif(GLEntry.document_no, ""), GLEntry.voucher_id),
        "cost_center": GLEntry.cost_center_code,
        "party_id": GLEntry.party_id,
        "posting_date": GLEntry.posting_date,
        "accounting_period": AccountingPeriod.name,
    }
    expression = expressions.get(group_by)
    if expression is not None and group_by != "posting_date":
        return func.coalesce(func.nullif(expression, ""), "")
    return expression


def _grouped_movement_query(query: Any, filters: FinancialReportFilters, group_expression: Any) -> Any:
    """Calcula orden, saldos y subtotales en SQL sin materializar el mayor."""
    order = _gl_sort_order(filters.sort_by, filters.sort_dir)
    account = cast(Any, func.coalesce(func.nullif(GLEntry.account_code, ""), Accounts.code, ""))
    indexed = (
        query.order_by(None)
        .with_only_columns(
            GLEntry.id.label("entry_id"),
            group_expression.label("group_value"),
            GLEntry.debit.label("debit"),
            GLEntry.credit.label("credit"),
            func.row_number().over(order_by=order).label("original_position"),
            func.sum(GLEntry.debit - GLEntry.credit).over(partition_by=account, order_by=order).label("running_balance"),
            maintain_column_froms=True,
        )
        .subquery()
    )
    group = indexed.c.group_value
    return select(
        indexed,
        func.min(indexed.c.original_position).over(partition_by=group).label("group_first"),
        func.row_number().over(partition_by=group, order_by=indexed.c.original_position).label("group_position"),
        func.count().over(partition_by=group).label("group_count"),
        func.sum(indexed.c.debit).over(partition_by=group).label("group_debit"),
        func.sum(indexed.c.credit).over(partition_by=group).label("group_credit"),
    ).subquery()


def _collect_grouped_movement_rows(
    query: Any,
    grouped: Any,
    filters: FinancialReportFilters,
    ledger: Book,
    opening_balances: dict[str, Decimal],
) -> list[ReportRow]:
    """Recupera solo la página solicitada y sus metadatos de grupo."""
    page = max(filters.page, 1)
    size = max(filters.page_size, 1)
    page_query = (
        query.order_by(None)
        .join(grouped, grouped.c.entry_id == GLEntry.id)
        .add_columns(
            grouped.c.group_position,
            grouped.c.group_count,
            grouped.c.group_debit,
            grouped.c.group_credit,
            grouped.c.running_balance,
        )
        .order_by(grouped.c.group_first, grouped.c.original_position)
        .offset((page - 1) * size)
        .limit(size)
    )
    rows: list[ReportRow] = []
    for entry, account, period, party, position, count, debit, credit, running_balance in database.session.execute(page_query):
        account_code = entry.account_code or (account.code if account else None) or ""
        values = _movement_detail_row_values(
            entry,
            account,
            period,
            party,
            ledger,
            _decimal_value(running_balance) + opening_balances.get(account_code, Decimal("0")),
            filters.include_running_balance,
            filters.include_cancellations or filters.status == "cancelled",
        )
        values.update(__group_position=position, __group_count=count, __group_debit=debit, __group_credit=credit)
        rows.append(ReportRow(values=values))
    return rows


def get_account_movement_detail(filters: FinancialReportFilters, *, group_by: str | None = None) -> PaginatedReport:
    """Detalle de movimiento contable (diario + mayor) desde GL."""
    period_start, period_end, _ = _report_period_bounds(filters)
    period_ids = _report_period_ids(filters)
    selected_ledger = _resolve_ledger(filters.company, filters.ledger)
    if selected_ledger is None:
        return PaginatedReport(rows=[], totals={"debit": Decimal("0"), "credit": Decimal("0")}, columns=[])

    query = _movement_detail_query(filters, period_start, period_end, period_ids, selected_ledger)
    opening_balances = _movement_detail_opening_balances(filters, period_start, selected_ledger)

    count_query = query.order_by(None).with_only_columns(func.count())
    total_rows = database.session.execute(count_query).scalar_one()
    page = max(filters.page, 1)
    page_size = max(filters.page_size, 1)
    group_expression = _movement_group_expression(group_by or "")
    if group_expression is not None and not filters.export_all:
        grouped = _grouped_movement_query(query, filters, group_expression)
        rows = _collect_grouped_movement_rows(query, grouped, filters, selected_ledger, opening_balances)
        total_debit = sum((_decimal_value(row.values["debit"]) for row in rows), Decimal("0"))
        total_credit = sum((_decimal_value(row.values["credit"]) for row in rows), Decimal("0"))
        return PaginatedReport(
            rows=rows,
            totals={"debit": total_debit, "credit": total_credit, "difference": total_debit - total_credit},
            columns=[key for key in rows[0].values if not key.startswith("__")] if rows else [],
            total_rows=total_rows,
            page=page,
            page_size=page_size,
            ledger_currency=selected_ledger.currency,
        )
    row_offset = (page - 1) * page_size
    display_from_index = 0
    if not filters.export_all:
        if filters.include_running_balance and row_offset > 0:
            query = query.limit(row_offset + page_size)
            display_from_index = row_offset
        else:
            query = query.offset(row_offset).limit(page_size)

    entries = cast(
        Sequence[tuple[GLEntry, Accounts | None, AccountingPeriod | None, Party | None]],
        database.session.execute(query).all(),
    )
    rows, total_debit, total_credit = _collect_movement_detail_rows(
        entries, selected_ledger, filters, display_from_index, opening_balances
    )

    columns = [key for key in rows[0].values if not key.startswith("__")] if rows else []
    return PaginatedReport(
        rows=rows,
        totals={"debit": total_debit, "credit": total_credit, "difference": total_debit - total_credit},
        columns=columns,
        total_rows=total_rows,
        page=page,
        page_size=page_size,
        ledger_currency=selected_ledger.currency,
    )


def _build_actual_query(
    filters: FinancialReportFilters,
    selected_ledger: Any,
    line: Any,
    cost_center: Any,
    period_start: date,
    period_end: date,
    account: Accounts | None = None,
    unit_code: str | None = None,
    project_code: str | None = None,
) -> Any:
    """Build the query to fetch actual GL amount for a budget line."""
    from cacao_accounting.cancellation_scope import effective_gl_scope

    classification = _normalize_account_classification(account)
    debit_positive = account_classification_is_debit_positive(classification) if classification else True
    amount = GLEntry.debit - GLEntry.credit if debit_positive else GLEntry.credit - GLEntry.debit
    actual_query = select(func.coalesce(func.sum(amount), 0)).where(
        GLEntry.company == filters.company,
        GLEntry.ledger_id == selected_ledger.id,
        GLEntry.account_id == line.account_id,
        GLEntry.posting_date >= period_start,
        GLEntry.posting_date <= period_end,
        *effective_gl_scope(period_end),
        GLEntry.is_fiscal_year_closing.is_(False),
    )
    if cost_center and cost_center.code:
        actual_query = actual_query.where(GLEntry.cost_center_code == cost_center.code)
    if unit_code:
        actual_query = actual_query.where(GLEntry.unit_code == unit_code)
    if project_code:
        actual_query = actual_query.where(GLEntry.project_code == project_code)
    return actual_query


def _build_budget_variance_rows(
    query_results: list[Any],
    filters: FinancialReportFilters,
    selected_ledger: Any,
    period_start: date,
    period_end: date,
    period: Any,
) -> tuple[list[ReportRow], Decimal, Decimal]:
    """Build budget variance report rows from query results."""
    rows: list[ReportRow] = []
    total_budget = Decimal("0")
    total_actual = Decimal("0")
    for line, budget, account, cost_center, unit_code, project_code in query_results:
        actual_query = _build_actual_query(
            filters,
            selected_ledger,
            line,
            cost_center,
            period_start,
            period_end,
            account=account,
            unit_code=unit_code,
            project_code=project_code,
        )
        actual = _decimal_value(database.session.execute(actual_query).scalar())
        planned = _decimal_value(line.amount)
        variance = actual - planned
        total_budget += planned
        total_actual += actual
        rows.append(
            ReportRow(
                values={
                    "budget_code": budget.budget_code,
                    "account_code": account.code if account else None,
                    "account_name": account.name if account else None,
                    "cost_center": cost_center.code if cost_center else None,
                    "period": period.name,
                    "budget_amount": planned,
                    "actual_amount": actual,
                    "variance": variance,
                    "utilization_pct": (actual / planned * Decimal("100")) if planned else None,
                }
            )
        )
    return rows, total_budget, total_actual


def get_budget_variance(filters: FinancialReportFilters) -> PaginatedReport:
    """Compara presupuesto aprobado contra GL para un período contable."""
    period_start, period_end, period = _report_period_bounds(filters)
    selected_ledger = _resolve_ledger(filters.company, filters.ledger)
    if period is None or selected_ledger is None:
        return PaginatedReport(rows=[], totals={"budget": Decimal("0"), "actual": Decimal("0"), "variance": Decimal("0")})

    query = (
        select(BudgetLine, Budget, Accounts, CostCenter, Unit.code, Project.code)
        .join(Budget, Budget.id == BudgetLine.budget_id)
        .join(Accounts, Accounts.id == BudgetLine.account_id, isouter=True)
        .join(CostCenter, CostCenter.id == BudgetLine.cost_center_id, isouter=True)
        .outerjoin(Unit, Unit.id == BudgetLine.business_unit_id)
        .outerjoin(Project, Project.id == BudgetLine.project_id)
        .where(
            Budget.company == filters.company,
            Budget.ledger_id == selected_ledger.id,
            BudgetLine.period_id == period.id,
            Budget.status == "approved",
        )
    )
    if filters.budget_code:
        query = query.where(Budget.budget_code == filters.budget_code)
    rows, total_budget, total_actual = _build_budget_variance_rows(
        list(database.session.execute(query).all()),
        filters,
        selected_ledger,
        period_start or date.today(),
        period_end or date.today(),
        period,
    )
    return PaginatedReport(
        rows=rows,
        totals={"budget": total_budget, "actual": total_actual, "variance": total_actual - total_budget},
        columns=list(rows[0].values.keys()) if rows else [],
        ledger_currency=selected_ledger.currency,
    )


def _grouped_movement_condition(
    period_start: date | None,
    period_end: date | None,
    period_ids: list[str],
) -> Any:
    """Predicado del movimiento del período consultado.

    La identidad dimensional (``accounting_period_id``) tiene prioridad; las
    fechas solo completan el rango cuando no hay período resuelto o para los
    asientos heredados sin período asignado.
    """
    dimension_clause = _period_dimension_clause(period_ids, period_start, period_end)
    if dimension_clause is not None:
        return dimension_clause
    date_conditions = []
    if period_start is not None:
        date_conditions.append(GLEntry.posting_date >= period_start)
    if period_end is not None:
        date_conditions.append(GLEntry.posting_date <= period_end)
    return and_(*date_conditions) if date_conditions else literal(True)


def _grouped_opening_condition(period_start: date | None, period_ids: list[str]) -> Any:
    """Predicado de la apertura: filas anteriores que no son movimiento.

    Excluye las filas que el predicado dimensional clasifica como movimiento
    para un asiento fechado antes del período pero asignado al período
    seleccionado, evitando contarlo dos veces.
    """
    if period_start is None:
        return literal(False)
    if not period_ids:
        return GLEntry.posting_date < period_start
    return and_(
        GLEntry.posting_date < period_start,
        or_(GLEntry.accounting_period_id.is_(None), ~GLEntry.accounting_period_id.in_(period_ids)),
    )


def _grouped_account_gl_query(
    filters: FinancialReportFilters,
    period_start: date | None,
    period_end: date | None,
    period_ids: list[str],
    ledger_id: str,
) -> Any:
    """Devuelve agregados GL por cuenta para los reportes resumidos.

    La ventana de movimiento se acota por la dimensión ``accounting_period_id``
    (identidad del período), mientras que el saldo inicial conserva su
    acumulado anterior a la ventana mediante ``period_start``. La consulta no
    se acota por período en el ``WHERE``: la apertura necesita ver filas de
    períodos previos y la clasificación movimiento/apertura se resuelve con
    los ``CASE`` siguientes. Los grupos sin apertura ni movimiento se
    descartan para no mostrar cuentas ajenas a la ventana consultada.
    """
    account_code = cast(Any, func.coalesce(GLEntry.account_code, Accounts.code, ""))
    movement_condition = _grouped_movement_condition(period_start, period_end, period_ids)
    opening_condition = _grouped_opening_condition(period_start, period_ids)
    if not filters.include_closing:
        movement_condition = and_(movement_condition, GLEntry.is_fiscal_year_closing.is_(False))
    opening_value = case((opening_condition, GLEntry.debit - GLEntry.credit), else_=0)
    movement_debit = case((movement_condition, GLEntry.debit), else_=0)
    movement_credit = case((movement_condition, GLEntry.credit), else_=0)
    movement_count = case((movement_condition, 1), else_=0)
    query = select(
        account_code.label("account_code"),
        Accounts.name.label("account_name"),
        Accounts.account_type.label("account_type"),
        Accounts.classification.label("classification"),
        Accounts.currency.label("currency"),
        func.coalesce(func.sum(opening_value), 0).label("opening_balance"),
        func.coalesce(func.sum(movement_debit), 0).label("debit"),
        func.coalesce(func.sum(movement_credit), 0).label("credit"),
        func.coalesce(func.sum(movement_count), 0).label("movement_count"),
        func.min(case((movement_condition, GLEntry.posting_date), else_=None)).label("first_movement"),
        func.max(case((movement_condition, GLEntry.posting_date), else_=None)).label("last_movement"),
    ).join(Accounts, Accounts.id == GLEntry.account_id, isouter=True)
    # El filtro controla los cierres del movimiento, no su efecto histórico en
    # el saldo inicial del siguiente período.
    query_filters = cast(FinancialReportFilters, replace(filters, include_closing=True))
    query = _apply_gl_filters(query, query_filters, None, None, None).where(GLEntry.ledger_id == ledger_id)
    query = query.group_by(account_code, Accounts.name, Accounts.account_type, Accounts.classification, Accounts.currency)
    return query.having(
        or_(
            func.sum(opening_value) != 0,
            func.sum(movement_debit) != 0,
            func.sum(movement_credit) != 0,
        )
    )


def _account_code_level(account_code: str) -> int:
    """Calcula el nivel de presentación de una cuenta."""
    return account_code.count(".") + 1 if account_code else 1


def get_account_summary_report(filters: FinancialReportFilters) -> PaginatedReport:
    """Resumen de movimientos por cuenta contable (Sábana analítica)."""
    period_start, period_end, _ = _report_period_bounds(filters)
    period_ids = _report_period_ids(filters)
    selected_ledger = _resolve_ledger(filters.company, filters.ledger)
    if selected_ledger is None:
        return PaginatedReport(rows=[], totals={}, columns=[])

    grouped_query = _grouped_account_gl_query(filters, period_start, period_end, period_ids, selected_ledger.id)
    account_totals = {
        str(row.account_code): {
            "account_code": str(row.account_code),
            "account_name": row.account_name,
            "account_type": row.account_type,
            "classification": _CLASSIFICATION_ALIASES.get(
                (row.classification or "").strip().lower(), (row.classification or "").strip().lower()
            ),
            "currency": row.currency,
            "opening_balance": _decimal_value(row.opening_balance),
            "debit": _decimal_value(row.debit),
            "credit": _decimal_value(row.credit),
            "movement_count": int(row.movement_count or 0),
            "first_movement": row.first_movement,
            "last_movement": row.last_movement,
            "level": _account_code_level(str(row.account_code)),
        }
        for row in database.session.execute(grouped_query).all()
    }

    rows: list[ReportRow] = []
    total_opening = Decimal("0")
    total_debit = Decimal("0")
    total_credit = Decimal("0")
    total_ending = Decimal("0")

    for group_key in sorted(account_totals):
        values = account_totals[group_key]
        ending = values["opening_balance"] + values["debit"] - values["credit"]
        row = ReportRow(values={**values, "ending_balance": ending})
        total_opening += values["opening_balance"]
        total_debit += values["debit"]
        total_credit += values["credit"]
        total_ending += ending
        rows.append(row)

    return PaginatedReport(
        rows=rows,
        totals={
            "opening_balance": total_opening,
            "debit": total_debit,
            "credit": total_credit,
            "ending_balance": total_ending,
            "difference": total_debit - total_credit,
        },
        columns=list(rows[0].values.keys()) if rows else [],
        total_rows=len(rows),
        page=1,
        page_size=len(rows),
        ledger_currency=selected_ledger.currency,
    )


def get_trial_balance_report(filters: FinancialReportFilters) -> PaginatedReport:
    """Balanza de comprobación por cuenta contable."""
    period_start, period_end, _ = _report_period_bounds(filters)
    period_ids = _report_period_ids(filters)
    selected_ledger = _resolve_ledger(filters.company, filters.ledger)
    if selected_ledger is None:
        return PaginatedReport(rows=[], totals={}, columns=[])

    grouped_query = _grouped_account_gl_query(filters, period_start, period_end, period_ids, selected_ledger.id)
    account_totals = {
        str(row.account_code): {
            "account_code": str(row.account_code),
            "account_name": row.account_name,
            "opening": _decimal_value(row.opening_balance),
            "debit": _decimal_value(row.debit),
            "credit": _decimal_value(row.credit),
            "level": _account_code_level(str(row.account_code)),
        }
        for row in database.session.execute(grouped_query).all()
    }

    rows: list[ReportRow] = []
    total_opening = Decimal("0")
    total_debit = Decimal("0")
    total_credit = Decimal("0")
    total_ending = Decimal("0")
    for account_code in sorted(account_totals):
        values = account_totals[account_code]
        ending = values["opening"] + values["debit"] - values["credit"]
        row = ReportRow(
            values={
                "account_code": values["account_code"],
                "account_name": values["account_name"],
                "opening_balance": values["opening"],
                "debit": values["debit"],
                "credit": values["credit"],
                "ending_balance": ending,
                "level": values["level"],
            }
        )
        total_opening += values["opening"]
        total_debit += values["debit"]
        total_credit += values["credit"]
        total_ending += ending
        rows.append(row)
    return PaginatedReport(
        rows=rows,
        totals={
            "opening_balance": total_opening,
            "debit": total_debit,
            "credit": total_credit,
            "ending_balance": total_ending,
            "difference": total_debit - total_credit,
        },
        columns=list(rows[0].values.keys()) if rows else [],
        total_rows=len(rows),
        page=1,
        page_size=len(rows),
        ledger_currency=selected_ledger.currency,
    )


_UNCLASSIFIED_SECTION = "unclassified"


def _track_unclassified_account(
    unclassified: dict[str, dict[str, Any]],
    account_code: str,
    account_name: str,
    classification: str,
    debit: Decimal,
    credit: Decimal,
) -> None:
    """Registra una cuenta con movimiento cuya clasificación no es reconocida.

    Estas cuentas quedan fuera de las secciones del reporte; se listan al pie
    para advertir explícitamente la exclusión en lugar de omitirlas en silencio.
    """
    record = unclassified.setdefault(
        account_code,
        {
            "section": _UNCLASSIFIED_SECTION,
            "account_code": account_code,
            "account_name": account_name,
            "classification": classification,
            "amount": Decimal("0"),
        },
    )
    record["amount"] += debit - credit


def _finalize_unclassified(
    rows: list[ReportRow],
    totals: dict[str, Any],
    unclassified: dict[str, dict[str, Any]],
    include_level: bool,
) -> None:
    """Añade al pie del reporte la sección de cuentas sin clasificación."""
    if not unclassified:
        return
    for values in sorted(unclassified.values(), key=lambda item: str(item["account_code"])):
        row_values = {
            "section": _UNCLASSIFIED_SECTION,
            "account_code": values["account_code"],
            "account_name": values["account_name"],
            "amount": values["amount"],
        }
        if include_level:
            row_values["level"] = str(values["account_code"]).count(".") + 1 if values["account_code"] else 1
        rows.append(ReportRow(row_values))
    excluded_total = sum((abs(_decimal_value(values["amount"])) for values in unclassified.values()), Decimal("0"))
    totals["unclassified_accounts"] = len(unclassified)
    totals["unclassified_amount"] = excluded_total


def _classify_income_account(
    classification: str,
    debit: Decimal,
    credit: Decimal,
    account_code: str,
    account_name: str,
) -> tuple[str, Decimal] | None:
    """Clasifica cuenta para estado de resultado y devuelve seccion y monto."""
    del account_code, account_name
    if classification in {"ingreso", "income"}:
        return "income", credit - debit
    if classification in {"costo", "cost"}:
        return "cost", debit - credit
    if classification in {"gasto", "expense"}:
        return "expense", debit - credit
    return None


def _accumulate_income_entry(
    classification: str,
    debit: Decimal,
    credit: Decimal,
    account_code: str,
    account_name: str,
    account_summary: dict[str, dict[str, Any]],
    summary: dict[str, Decimal],
) -> bool:
    """Acumula una entrada en el resumen del estado de resultado.

    Retorna ``True`` si la clasificación fue reconocida; ``False`` cuando la
    cuenta debe advertirse como excluida.
    """
    result = _classify_income_account(classification, debit, credit, account_code, account_name)
    if result is None:
        return False
    section, amount = result
    summary[section] += amount
    bucket = account_summary.setdefault(
        account_code,
        {
            "account_code": account_code,
            "account_name": account_name,
            "section": None,
            "amount": Decimal("0"),
            "level": account_code.count(".") + 1 if account_code else 1,
        },
    )
    bucket["section"] = section
    bucket["amount"] += amount
    return True


def get_income_statement_report(filters: FinancialReportFilters) -> PaginatedReport:
    """Estado de resultado del periodo contable seleccionado."""
    period_start, period_end, _ = _report_period_bounds(filters)
    period_ids = _report_period_ids(filters)
    selected_ledger = _resolve_ledger(filters.company, filters.ledger)
    if selected_ledger is None:
        return PaginatedReport(rows=[], totals={}, columns=[])
    base_query = select(
        Accounts.code.label("account_code"),
        Accounts.name.label("account_name"),
        Accounts.classification.label("classification"),
        Accounts.account_type.label("account_type"),
        func.coalesce(func.sum(GLEntry.debit), 0).label("debit"),
        func.coalesce(func.sum(GLEntry.credit), 0).label("credit"),
    ).join(Accounts, Accounts.id == GLEntry.account_id)
    base_query = _apply_gl_filters(base_query, filters, period_start, period_end, period_ids).where(
        GLEntry.ledger_id == selected_ledger.id
    )
    base_query = base_query.group_by(Accounts.code, Accounts.name, Accounts.classification, Accounts.account_type)
    summary: dict[str, Decimal] = {
        "income": Decimal("0"),
        "cost": Decimal("0"),
        "expense": Decimal("0"),
    }
    account_summary: dict[str, dict[str, Any]] = {}
    unclassified: dict[str, dict[str, Any]] = {}
    for row in database.session.execute(base_query).all():
        classification = normalize_account_classification(row.classification, row.account_type)
        debit = _decimal_value(row.debit)
        credit = _decimal_value(row.credit)
        account_code = row.account_code or ""
        account_name = row.account_name
        processed = _accumulate_income_entry(
            classification,
            debit,
            credit,
            account_code,
            account_name,
            account_summary,
            summary,
        )
        if not processed and classification not in KNOWN_ACCOUNT_CLASSIFICATIONS:
            _track_unclassified_account(unclassified, account_code, account_name, classification, debit, credit)
    gross_profit = summary["income"] - summary["cost"]
    operating_profit = gross_profit - summary["expense"]
    rows: list[ReportRow] = []
    for section in ("income", "cost", "expense"):
        section_amount = summary[section]
        rows.append(
            ReportRow({"section": section, "account_code": None, "account_name": None, "amount": section_amount, "level": 0})
        )
        section_rows = [
            row
            for row in account_summary.values()
            if row.get("section") == section and _decimal_value(row.get("amount")) != Decimal("0")
        ]
        for values in sorted(section_rows, key=lambda item: str(item["account_code"])):
            rows.append(
                ReportRow(
                    {
                        "section": section,
                        "account_code": values["account_code"],
                        "account_name": values["account_name"],
                        "amount": values["amount"],
                        "level": values["level"],
                    }
                )
            )
    rows.extend(
        [
            ReportRow(
                {"section": "gross_profit", "account_code": None, "account_name": None, "amount": gross_profit, "level": 0}
            ),
            ReportRow(
                {"section": "net_profit", "account_code": None, "account_name": None, "amount": operating_profit, "level": 0}
            ),
        ]
    )
    totals: dict[str, Any] = {
        "income": summary["income"],
        "cost": summary["cost"],
        "expense": summary["expense"],
        "gross_profit": gross_profit,
        "net_profit": operating_profit,
    }
    _finalize_unclassified(rows, totals, unclassified, include_level=True)
    return PaginatedReport(
        rows=rows,
        totals=totals,
        columns=["section", "account_code", "account_name", "amount", "level"],
        total_rows=len(rows),
        page=1,
        page_size=len(rows),
        ledger_currency=selected_ledger.currency,
    )


def _classify_balance_sheet_account(
    classification: str,
    debit: Decimal,
    credit: Decimal,
) -> tuple[str, Decimal] | None:
    """Clasifica cuenta para balance general y devuelve seccion y monto."""
    if classification in {"activo", "asset"}:
        return "assets", debit - credit
    if classification in {"pasivo", "liability"}:
        return "liabilities", credit - debit
    if classification in {"patrimonio", "equity"}:
        return "equity", credit - debit
    return None


def _accumulate_balance_sheet_entry(
    classification: str,
    debit: Decimal,
    credit: Decimal,
    account_code: str,
    account_name: str,
    by_account: dict[str, dict[str, Any]],
    totals: dict[str, Decimal],
) -> bool:
    """Acumula una entrada en el balance general. Retorna True si se procesó."""
    result = _classify_balance_sheet_account(classification, debit, credit)
    if result is not None:
        section, amount = result
        record = by_account.setdefault(
            account_code,
            {
                "section": section,
                "account_code": account_code,
                "account_name": account_name,
                "amount": Decimal("0"),
            },
        )
        record["amount"] += amount
        totals[section] += amount
        return True
    if classification in {"ingreso", "income"}:
        totals["income"] += credit - debit
        return True
    if classification in {"costo", "cost"}:
        totals["cost"] += debit - credit
        return True
    if classification in {"gasto", "expense"}:
        totals["expense"] += debit - credit
        return True
    return False


def _fiscal_year_start_for_period(period: AccountingPeriod | None) -> date | None:
    """Resuelve la fecha de inicio del año fiscal del período dado."""
    if period is None or not period.fiscal_year_id:
        return None
    fy = database.session.get(FiscalYear, period.fiscal_year_id)
    return fy.year_start_date if fy else None


_PL_CLASSIFICATIONS = frozenset({"ingreso", "income", "costo", "cost", "gasto", "expense"})


def _prior_year_retained_earnings_contribution(
    classification: str,
    debit: Decimal,
    credit: Decimal,
    account_code: str,
    account_name: str,
) -> Decimal:
    """Convierte un movimiento P&L previo en su aporte neto a patrimonio."""
    result = _classify_income_account(classification, debit, credit, account_code, account_name)
    if result is None:
        return Decimal("0")
    section, amount = result
    return amount if section == "income" else -amount


def _skip_balance_sheet_row(
    row: Any,
    classification: str,
    include_closing: bool,
    fiscal_year_start: date | None,
    closed_fiscal_years: set[int],
) -> bool:
    """Indica si una fila de GL debe excluirse del balance general."""
    if row.is_fiscal_year_closing and classification in _PL_CLASSIFICATIONS:
        return True
    if not include_closing and row.is_fiscal_year_closing:
        row_year = date(int(row.posting_year), 1, 1)
        return fiscal_year_start is None or classification in _PL_CLASSIFICATIONS or row_year >= fiscal_year_start
    if classification in _PL_CLASSIFICATIONS and int(row.posting_year) in closed_fiscal_years:
        # El resultado de un año fiscal cerrado ya se transfirió a patrimonio
        # mediante la contrapartida del asiento de cierre; excluir sus cuentas
        # P&L originales evita duplicar el neto en period_profit. Esa
        # contrapartida solo se acumula en equity cuando el usuario pide el
        # asiento de cierre o cuando el cierre pertenece a un año anterior, de
        # modo que en otro caso el neto del ejercicio se conserva como P&L.
        if include_closing:
            return True
        row_year = date(int(row.posting_year), 1, 1)
        return fiscal_year_start is not None and row_year < fiscal_year_start
    return False


def _process_balance_sheet_entries(
    entries: Sequence[Any], filters: FinancialReportFilters, fiscal_year_start: date | None
) -> tuple[dict[str, dict[str, Any]], dict[str, Decimal], Decimal, dict[str, dict[str, Any]]]:
    """Clasifica las filas del balance y acumula patrimonio retenido y cuentas no clasificadas."""
    by_account: dict[str, dict[str, Any]] = {}
    totals: dict[str, Decimal] = {
        "assets": Decimal("0"),
        "liabilities": Decimal("0"),
        "equity": Decimal("0"),
        "income": Decimal("0"),
        "cost": Decimal("0"),
        "expense": Decimal("0"),
    }
    retained_earnings = Decimal("0")
    unclassified: dict[str, dict[str, Any]] = {}
    closed_fiscal_years = {int(row.posting_year) for row in entries if row.is_fiscal_year_closing}
    for row in entries:
        classification = _CLASSIFICATION_ALIASES.get(
            (row.classification or "").strip().lower(), (row.classification or "").strip().lower()
        )
        if _skip_balance_sheet_row(row, classification, filters.include_closing, fiscal_year_start, closed_fiscal_years):
            continue
        if (
            classification in _PL_CLASSIFICATIONS
            and fiscal_year_start
            and date(int(row.posting_year), 1, 1) < fiscal_year_start
        ):
            retained_earnings += _prior_year_retained_earnings_contribution(
                classification,
                _decimal_value(row.debit),
                _decimal_value(row.credit),
                row.account_code or "",
                row.account_name,
            )
            continue
        debit = _decimal_value(row.debit)
        credit = _decimal_value(row.credit)
        account_code = row.account_code or ""
        processed = _accumulate_balance_sheet_entry(
            classification,
            debit,
            credit,
            account_code,
            row.account_name,
            by_account,
            totals,
        )
        if not processed:
            _track_unclassified_account(unclassified, account_code, row.account_name, classification, debit, credit)
    return by_account, totals, retained_earnings, unclassified


def get_balance_sheet_report(filters: FinancialReportFilters) -> PaginatedReport:
    """Balance general por clasificación Activo/Pasivo/Patrimonio."""
    period_bounds = _report_period_bounds(filters)
    period_end, period_obj = period_bounds[1], period_bounds[2]
    fiscal_year_start = _fiscal_year_start_for_period(period_obj)
    selected_ledger = _resolve_ledger(filters.company, filters.ledger)
    if selected_ledger is None:
        return PaginatedReport(rows=[], totals={}, columns=[])
    # For balance sheet, query with include_closing=True to retrieve the closing entries (e.g. for retained earnings)
    query_filters = cast(FinancialReportFilters, replace(filters, include_closing=True))
    posting_year = func.extract("year", GLEntry.posting_date).label("posting_year")
    base_query = select(
        Accounts.code.label("account_code"),
        Accounts.name.label("account_name"),
        Accounts.classification.label("classification"),
        GLEntry.is_fiscal_year_closing.label("is_fiscal_year_closing"),
        posting_year,
        func.coalesce(func.sum(GLEntry.debit), 0).label("debit"),
        func.coalesce(func.sum(GLEntry.credit), 0).label("credit"),
    ).join(Accounts, Accounts.id == GLEntry.account_id)
    base_query = _apply_gl_filters(base_query, query_filters, None, period_end).where(GLEntry.ledger_id == selected_ledger.id)
    base_query = base_query.group_by(
        Accounts.code,
        Accounts.name,
        Accounts.classification,
        GLEntry.is_fiscal_year_closing,
        posting_year,
    )

    entries = database.session.execute(base_query).all()
    by_account, totals, retained_earnings, unclassified = _process_balance_sheet_entries(entries, filters, fiscal_year_start)

    period_profit = totals["income"] - totals["cost"] - totals["expense"]
    totals["equity"] += retained_earnings + period_profit
    rows = [ReportRow(values=value) for _, value in sorted(by_account.items())]
    rows.append(
        ReportRow(
            values={
                "section": "equity",
                "account_code": None,
                "account_name": _("Utilidad del período"),
                "amount": period_profit,
            }
        )
    )
    if retained_earnings:
        rows.append(
            ReportRow(
                values={
                    "section": "equity",
                    "account_code": None,
                    "account_name": _("Utilidad acumulada"),
                    "amount": retained_earnings,
                }
            )
        )
    difference = totals["assets"] - (totals["liabilities"] + totals["equity"])
    bs_totals: dict[str, Any] = {
        "assets": totals["assets"],
        "liabilities": totals["liabilities"],
        "equity": totals["equity"],
        "period_profit": period_profit,
        "difference": difference,
    }
    _finalize_unclassified(rows, bs_totals, unclassified, include_level=False)
    return PaginatedReport(
        rows=rows,
        totals=bs_totals,
        columns=["section", "account_code", "account_name", "amount"],
        total_rows=len(rows),
        page=1,
        page_size=len(rows),
        ledger_currency=selected_ledger.currency,
    )


def get_purchases_by_supplier(filters: OperationalReportFilters) -> PaginatedReport:
    """Compras agregadas por proveedor."""
    primary_currency = company_primary_currency(filters.company)
    query = select(PurchaseInvoice).filter_by(company=filters.company, docstatus=1)
    if filters.party_id:
        query = query.filter_by(supplier_id=filters.party_id)
    if filters.date_from:
        query = query.where(PurchaseInvoice.posting_date >= filters.date_from)
    if filters.date_to:
        query = query.where(PurchaseInvoice.posting_date <= filters.date_to)
    totals: dict[str, Decimal] = {}
    for invoice in database.session.execute(query).scalars():
        supplier_id = invoice.supplier_id or ""
        amount = invoice_amount_in_currency(invoice, primary_currency)
        totals[supplier_id] = totals.get(supplier_id, Decimal("0")) + (-amount if invoice.is_return else amount)
    party_labels = _party_labels_by_ids(set(totals))
    rows = [
        ReportRow({"supplier_id": party_labels.get(supplier_id, ("", "—"))[1], "amount": amount, "currency": primary_currency})
        for supplier_id, amount in sorted(totals.items(), key=lambda item: party_labels.get(item[0], ("", "—"))[1])
    ]
    return PaginatedReport(
        rows=rows,
        totals={"amount": sum(totals.values(), Decimal("0"))},
        columns=["supplier_id", "amount", "currency"],
        ledger_currency=primary_currency,
    )


def get_purchases_by_item(filters: OperationalReportFilters) -> PaginatedReport:
    """Compras agregadas por item."""
    primary_currency = company_primary_currency(filters.company)
    query = (
        select(PurchaseInvoice, PurchaseInvoiceItem)
        .join(PurchaseInvoiceItem, PurchaseInvoiceItem.purchase_invoice_id == PurchaseInvoice.id)
        .filter(
            PurchaseInvoice.company == filters.company,
            PurchaseInvoice.docstatus == 1,
            PurchaseInvoiceItem.is_superseded.is_(False),
        )
    )
    if filters.item_code:
        query = query.filter(PurchaseInvoiceItem.item_code == filters.item_code)
    if filters.date_from:
        query = query.where(PurchaseInvoice.posting_date >= filters.date_from)
    if filters.date_to:
        query = query.where(PurchaseInvoice.posting_date <= filters.date_to)
    totals: dict[str, dict[str, Decimal]] = {}
    for invoice, item in database.session.execute(query).all():
        sign = Decimal("-1") if invoice.is_return else Decimal("1")
        row = totals.setdefault(item.item_code, {"qty": Decimal("0"), "amount": Decimal("0")})
        qty_base = getattr(item, "qty_in_base_uom", None)
        row["qty"] += sign * _decimal_value(qty_base if qty_base is not None else item.qty)
        row["amount"] += sign * invoice_item_amount_in_currency(item, invoice, primary_currency)
    base_uoms, item_names = _item_display_info(totals)
    rows = [
        ReportRow(
            {
                "item_code": item_code,
                "item_name": item_names.get(item_code, "—"),
                "qty": values["qty"],
                "uom": base_uoms.get(item_code),
                "amount": values["amount"],
            }
        )
        for item_code, values in sorted(totals.items(), key=lambda entry: (-entry[1]["amount"], entry[0]))
    ]
    return PaginatedReport(
        rows=rows,
        totals={
            "qty": sum((values["qty"] for values in totals.values()), Decimal("0")),
            "amount": sum((values["amount"] for values in totals.values()), Decimal("0")),
        },
        columns=["item_code", "item_name", "qty", "uom", "amount"],
        ledger_currency=primary_currency,
    )


def _item_display_info(totals: dict[str, dict[str, Decimal]]) -> tuple[dict[str, str], dict[str, str]]:
    """Resuelve UOM base y nombre legible de los artículos agregados."""
    if not totals:
        return {}, {}
    rows = database.session.execute(select(Item.code, Item.default_uom, Item.name).where(Item.code.in_(totals))).all()
    return {code: uom for code, uom, _name in rows if uom}, {code: name or code for code, _uom, name in rows}


def _item_base_uoms(totals: dict[str, dict[str, Decimal]]) -> dict[str, str]:
    """Resuelve la UOM base que etiqueta las cantidades agregadas por item."""
    return _item_display_info(totals)[0]


def get_sales_by_customer(filters: OperationalReportFilters) -> PaginatedReport:
    """Ventas agregadas por cliente."""
    primary_currency = company_primary_currency(filters.company)
    query = select(SalesInvoice).filter_by(company=filters.company, docstatus=1)
    if filters.party_id:
        query = query.filter_by(customer_id=filters.party_id)
    if filters.date_from:
        query = query.where(SalesInvoice.posting_date >= filters.date_from)
    if filters.date_to:
        query = query.where(SalesInvoice.posting_date <= filters.date_to)
    totals: dict[str, Decimal] = {}
    for invoice in database.session.execute(query).scalars():
        customer_id = invoice.customer_id or ""
        amount = invoice_amount_in_currency(invoice, primary_currency)
        totals[customer_id] = totals.get(customer_id, Decimal("0")) + (-amount if invoice.is_return else amount)
    party_labels = _party_labels_by_ids(set(totals))
    rows = [
        ReportRow({"customer_id": party_labels.get(customer_id, ("", "—"))[1], "amount": amount, "currency": primary_currency})
        for customer_id, amount in sorted(totals.items(), key=lambda item: party_labels.get(item[0], ("", "—"))[1])
    ]
    return PaginatedReport(
        rows=rows,
        totals={"amount": sum(totals.values(), Decimal("0"))},
        columns=["customer_id", "amount", "currency"],
        ledger_currency=primary_currency,
    )


def get_sales_by_item(filters: OperationalReportFilters) -> PaginatedReport:
    """Ventas agregadas por item."""
    primary_currency = company_primary_currency(filters.company)
    query = (
        select(SalesInvoice, SalesInvoiceItem)
        .join(SalesInvoiceItem, SalesInvoiceItem.sales_invoice_id == SalesInvoice.id)
        .filter(SalesInvoice.company == filters.company, SalesInvoice.docstatus == 1)
    )
    if filters.item_code:
        query = query.filter(SalesInvoiceItem.item_code == filters.item_code)
    if filters.date_from:
        query = query.where(SalesInvoice.posting_date >= filters.date_from)
    if filters.date_to:
        query = query.where(SalesInvoice.posting_date <= filters.date_to)
    totals: dict[str, dict[str, Decimal]] = {}
    for invoice, item in database.session.execute(query).all():
        sign = Decimal("-1") if invoice.is_return else Decimal("1")
        row = totals.setdefault(item.item_code, {"qty": Decimal("0"), "amount": Decimal("0")})
        qty_base = getattr(item, "qty_in_base_uom", None)
        row["qty"] += sign * _decimal_value(qty_base if qty_base is not None else item.qty)
        row["amount"] += sign * invoice_item_amount_in_currency(item, invoice, primary_currency)
    base_uoms, item_names = _item_display_info(totals)
    rows = [
        ReportRow(
            {
                "item_code": item_code,
                "item_name": item_names.get(item_code, "—"),
                "qty": values["qty"],
                "uom": base_uoms.get(item_code),
                "amount": values["amount"],
            }
        )
        for item_code, values in sorted(totals.items(), key=lambda entry: (-entry[1]["amount"], entry[0]))
    ]
    return PaginatedReport(
        rows=rows,
        totals={
            "qty": sum((values["qty"] for values in totals.values()), Decimal("0")),
            "amount": sum((values["amount"] for values in totals.values()), Decimal("0")),
        },
        columns=["item_code", "item_name", "qty", "uom", "amount"],
        ledger_currency=primary_currency,
    )


def get_gross_margin(filters: OperationalReportFilters) -> PaginatedReport:
    """Margen bruto basado en GL: ingresos menos COGS."""
    from cacao_accounting.cancellation_scope import effective_gl_scope

    query = (
        select(GLEntry, Accounts)
        .join(Accounts, Accounts.id == GLEntry.account_id)
        .where(
            GLEntry.company == filters.company,
            Accounts.entity == filters.company,
            *effective_gl_scope(filters.date_to),
        )
    )
    # El margen bruto representa la operación del período.  Los asientos de
    # cierre anual neutralizan las cuentas de resultado y por ello no deben
    # incorporarse, igual que en el estado de resultados por defecto.
    query = query.where(GLEntry.is_fiscal_year_closing.is_(False))
    ledger_id = primary_ledger_id(filters.company)
    if ledger_id:
        query = query.where(GLEntry.ledger_id == ledger_id)
    if filters.date_from:
        query = query.where(GLEntry.posting_date >= filters.date_from)
    if filters.date_to:
        query = query.where(GLEntry.posting_date <= filters.date_to)
    income = Decimal("0")
    cogs = Decimal("0")
    for entry, account in database.session.execute(query).all():
        classification = _normalize_account_classification(account)
        if classification in {"costo", "cost"}:
            cogs += _decimal_value(entry.debit) - _decimal_value(entry.credit)
        elif classification in {"ingreso", "income"}:
            income += _decimal_value(entry.credit) - _decimal_value(entry.debit)
    margin = income - cogs
    currency = company_primary_ledger_currency(filters.company)
    return PaginatedReport(
        rows=[
            ReportRow(
                {
                    "income": income,
                    "cogs": cogs,
                    "gross_margin": margin,
                    "currency": currency,
                }
            )
        ],
        totals={
            "income": income,
            "cogs": cogs,
            "gross_margin": margin,
        },
        ledger_currency=currency,
    )


def get_stock_balance(filters: OperationalReportFilters) -> PaginatedReport:
    """Existencia actual desde StockBin."""
    query = select(StockBin).filter_by(company=filters.company)
    if filters.item_code:
        query = query.filter_by(item_code=filters.item_code)
    if filters.warehouse:
        query = query.filter_by(warehouse=filters.warehouse)
    rows = [
        ReportRow(
            {
                "item_code": bin_row.item_code,
                "warehouse": bin_row.warehouse,
                "actual_qty": _decimal_value(bin_row.actual_qty),
                "valuation_rate": _decimal_value(bin_row.valuation_rate),
                "stock_value": _decimal_value(bin_row.stock_value),
            }
        )
        for bin_row in database.session.execute(query).scalars()
    ]
    return PaginatedReport(
        rows=rows,
        totals={"stock_value": sum((_decimal_value(row.values["stock_value"]) for row in rows), Decimal("0"))},
        ledger_currency=company_primary_currency(filters.company),
    )


def get_inventory_valuation(filters: OperationalReportFilters) -> PaginatedReport:
    """Valoracion de inventario desde capas de valuacion."""
    query = select(StockValuationLayer).filter_by(company=filters.company)
    if filters.item_code:
        query = query.filter_by(item_code=filters.item_code)
    if filters.warehouse:
        query = query.filter_by(warehouse=filters.warehouse)
    if filters.date_to:
        query = query.where(StockValuationLayer.posting_date <= filters.date_to)
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for layer in database.session.execute(
        query.order_by(StockValuationLayer.posting_date, StockValuationLayer.created, StockValuationLayer.id)
    ).scalars():
        key = (layer.item_code, layer.warehouse)
        # Valuation layers carry a running remaining snapshot.  Keep the
        # latest snapshot at the cutoff instead of summing historical deltas
        # (which would count consumed layers more than once).
        grouped[key] = {
            "item_code": layer.item_code,
            "warehouse": layer.warehouse,
            "remaining_qty": _decimal_value(layer.remaining_qty if layer.remaining_qty is not None else layer.qty),
            "remaining_stock_value": _decimal_value(
                layer.remaining_stock_value if layer.remaining_stock_value is not None else layer.stock_value_difference
            ),
        }
    rows = [
        ReportRow(
            {
                "item_code": val["item_code"],
                "warehouse": val["warehouse"],
                "remaining_qty": _decimal_value(val["remaining_qty"]),
                "remaining_stock_value": _decimal_value(val["remaining_stock_value"]),
            }
        )
        for val in grouped.values()
        if _decimal_value(val["remaining_qty"]) != Decimal("0")
    ]
    rows.sort(key=lambda row: (str(row.values["item_code"]), str(row.values["warehouse"])))
    return PaginatedReport(
        rows=rows,
        totals={
            "remaining_stock_value": sum((_decimal_value(row.values["remaining_stock_value"]) for row in rows), Decimal("0"))
        },
        ledger_currency=company_primary_currency(filters.company),
    )


def get_batch_report(filters: OperationalReportFilters) -> PaginatedReport:
    """Report inventory batches with balance per lot and warehouse.

    El saldo se calcula desde el ledger físico con el predicado compartido de
    exclusion de anulaciones, de modo que coincide con el saldo validado al
    emitir salidas por lote. Los lotes sin movimientos se listan con saldo
    cero cuando la compañía tiene evidencia del lote pero no movimientos vigentes.
    """
    query = select(Batch)
    evidence = select(StockLedgerEntry.batch_id).where(
        StockLedgerEntry.batch_id.isnot(None),
        StockLedgerEntry.company == filters.company,
    )
    query = query.where(Batch.id.in_(evidence))
    if filters.item_code:
        query = query.filter_by(item_code=filters.item_code)
    batches = database.session.execute(query.order_by(Batch.item_code, Batch.batch_no)).scalars().all()

    balances_query = exclude_cancelled_stock_entries(
        select(
            StockLedgerEntry.batch_id,
            StockLedgerEntry.warehouse,
            func.coalesce(func.sum(StockLedgerEntry.qty_change), 0),
            func.coalesce(func.sum(StockLedgerEntry.stock_value_difference), 0),
        )
        .join(Warehouse, Warehouse.code == StockLedgerEntry.warehouse)
        .where(
            StockLedgerEntry.batch_id.isnot(None),
            StockLedgerEntry.company == filters.company,
            Warehouse.company == filters.company,
        )
    ).group_by(StockLedgerEntry.batch_id, StockLedgerEntry.warehouse)
    if filters.item_code:
        balances_query = balances_query.where(StockLedgerEntry.item_code == filters.item_code)
    balance_map: dict[str, list[tuple[str, Decimal, Decimal]]] = {}
    for batch_id, warehouse, qty, value in database.session.execute(balances_query).all():
        balance_map.setdefault(str(batch_id), []).append((str(warehouse), _decimal_value(qty), _decimal_value(value)))

    rows: list[ReportRow] = []
    total_stock_value = Decimal("0")
    for batch in batches:
        entries = balance_map.get(str(batch.id))
        if entries:
            for warehouse, balance_qty, stock_value in sorted(entries, key=lambda entry: entry[0]):
                if filters.warehouse and warehouse != filters.warehouse:
                    continue
                rows.append(
                    ReportRow(
                        {
                            "item_code": batch.item_code,
                            "batch_no": batch.batch_no,
                            "warehouse": warehouse,
                            "expiry_date": batch.expiry_date,
                            "is_active": batch.is_active,
                            "balance_qty": balance_qty,
                            "stock_value": stock_value,
                        }
                    )
                )
                total_stock_value += stock_value
        elif not filters.warehouse:
            rows.append(
                ReportRow(
                    {
                        "item_code": batch.item_code,
                        "batch_no": batch.batch_no,
                        "warehouse": "",
                        "expiry_date": batch.expiry_date,
                        "is_active": batch.is_active,
                        "balance_qty": Decimal("0"),
                        "stock_value": Decimal("0"),
                    }
                )
            )
    return PaginatedReport(
        rows=rows,
        totals={"count": Decimal(len(rows)), "stock_value": total_stock_value},
        columns=["item_code", "batch_no", "warehouse", "expiry_date", "is_active", "balance_qty", "stock_value"],
        ledger_currency=company_primary_currency(filters.company),
    )


def get_serial_report(filters: OperationalReportFilters) -> PaginatedReport:
    """Report inventory serial numbers."""
    company_warehouses = select(Warehouse.code).where(Warehouse.company == filters.company)
    query = select(SerialNumber).where(SerialNumber.warehouse.in_(company_warehouses))
    if filters.item_code:
        query = query.filter_by(item_code=filters.item_code)
    if filters.warehouse:
        query = query.filter_by(warehouse=filters.warehouse)
    rows = [
        ReportRow(
            {
                "item_code": serial.item_code,
                "serial_no": serial.serial_no,
                "status": serial.serial_status,
                "warehouse": serial.warehouse,
            }
        )
        for serial in database.session.execute(query).scalars()
    ]
    return PaginatedReport(rows=rows, totals={"count": Decimal(len(rows))})
