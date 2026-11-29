# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Builders that convert operational documents into calculation contexts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, cast

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError

from cacao_accounting.accounting_engine.common.context import (
    AccountingReferences,
    CalculationContext,
    ItemContext,
    TaxRuleContext,
)
from cacao_accounting.database import (
    Accounts,
    BankAccount,
    CompanyDefaultAccount,
    CompanyParty,
    Entity,
    ExchangeRevaluation,
    ExchangeRevaluationItem,
    GLEntry,
    DocumentRelation,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostItem,
    Item,
    ItemAccount,
    PartyAccount,
    PaymentEntry,
    PaymentReference,
    PaymentTerms,
    LandedCostAllocation,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    SalesInvoice,
    SalesInvoiceItem,
    TAX_TYPES,
    Tax,
    TaxTemplateItem,
    database,
)
from cacao_accounting.document_flow.service import compute_payment_unallocated_amount
from cacao_accounting.warehouse_accounting import inventory_account_id_for_document_line
from cacao_accounting.tax_pricing_service import TaxCalculationResult, calculate_taxes
from cacao_accounting.fiscal_persistence_service import build_tax_rule_contexts_from_snapshot
from cacao_accounting.tax_rule_service import (
    build_tax_rule_context,
    build_tax_rule_contexts,
    get_tax_rule,
    resolve_item_category_ids,
)

from cacao_accounting.i18n import _
from cacao_accounting.party_control_accounts import validate_party_control_account

try:  # pragma: no cover - fallback defensivo para contextos sin Flask-Babel.
    from flask_babel import gettext as _fallback_gettext
except ImportError:  # pragma: no cover

    def _fallback_gettext(value: str) -> str:
        """Fallback identity translation."""
        return value

else:

    def _fallback_gettext(value: str) -> str:
        """Translate user-facing text when Babel is available."""
        try:
            return _fallback_gettext(value)
        except (KeyError, RuntimeError):  # pragma: no cover
            return value


class CalculationContextBuilderError(ValueError):
    """Controlled error raised while building a calculation context."""


@dataclass(frozen=True)
class AccountLineSpec:
    """Resolved account line used by the accounting mapper."""

    account_id: str
    amount: Decimal
    side: str
    description: str
    party_id: str | None = None


@dataclass(frozen=True)
class PaymentBuildSpec:
    """Directional metadata required to build a payment context."""

    payment_type: str
    direction: str
    event_type: str
    amount_field: str
    base_amount_field: str
    party_type: str


@dataclass(frozen=True)
class PaymentSettlementAmounts:
    """Monetary values derived from payment references and cash movement."""

    actual_cash_amount: Decimal
    settlement_amount: Decimal
    document_total: Decimal
    company_open_balance: Decimal
    document_exchange_rate: Decimal
    settlement_exchange_rate: Decimal
    open_payment_amount: Decimal
    eligible_discount_amount: Decimal


def build_calculation_context(document: Any) -> CalculationContext | None:
    """Build a calculation context for a supported transactional document."""
    if isinstance(document, PurchaseReceipt):
        return _build_purchase_receipt_context(document)
    if isinstance(document, PurchaseInvoice):
        return _build_purchase_invoice_context(document)
    if isinstance(document, SalesInvoice):
        return _build_sales_invoice_context(document)
    if isinstance(document, PaymentEntry):
        return _build_payment_context(document)
    if isinstance(document, ImportLandedCost):
        return _build_import_landed_cost_context(document)
    return None


def _receipt_item_amount(document: PurchaseReceipt, item: PurchaseReceiptItem) -> Decimal:
    """Resolve the inventory cost amount for a receipt line."""
    if getattr(document, "is_return", False) and getattr(item, "_inventory_cost_amount", None) is not None:
        return _decimal_value(getattr(item, "_inventory_cost_amount", None))
    return _line_amount(item)


def _receipt_inventory_line(
    document: PurchaseReceipt,
    item: PurchaseReceiptItem,
    company: str,
    amount: Decimal,
    inventory_side: str,
) -> AccountLineSpec:
    """Build the inventory line for a receipt item."""
    inventory_account_id = _require_account_id(
        inventory_account_id_for_document_line(document, item, company),
        _("Falta la cuenta de inventario para una línea de recepción de compra."),
    )
    description = getattr(item, "item_name", None) or item.item_code
    return AccountLineSpec(
        account_id=inventory_account_id,
        amount=amount,
        side=inventory_side,
        description=f"{description} - {_event_label('purchase_receipt_confirmed')}",
    )


def _receipt_reclassification_specs(
    document: PurchaseReceipt,
    item: PurchaseReceiptItem,
    company: str,
    amount: Decimal,
    allocation: tuple[Decimal, Decimal],
    late_two_way_amounts: dict[str, Decimal],
    variance_account_id: str | None,
) -> tuple[list[AccountLineSpec], Decimal]:
    """Resolve the expense and settlement variance lines for a receipt item."""
    allocated_receipt_amount, allocated_invoice_amount = allocation
    has_allocation = allocated_receipt_amount > 0 or allocated_invoice_amount > 0
    reclassified_amount = allocated_invoice_amount
    if not has_allocation:
        reclassified_amount = min(late_two_way_amounts.get(item.item_code, Decimal("0")), amount)
    specs: list[AccountLineSpec] = []
    if reclassified_amount > 0:
        description = getattr(item, "item_name", None) or item.item_code
        expense_account_id = _require_account_id(
            _item_account_for_line(item, company, "expense"),
            _("Falta la cuenta de gasto para compensar una factura 2-way contabilizada."),
        )
        specs.append(
            AccountLineSpec(
                account_id=expense_account_id,
                amount=reclassified_amount,
                side="credit",
                description=f"{description} - {_('Recepción posterior a factura 2-way')}",
                party_id=document.supplier_id,
            )
        )
        variance = reclassified_amount - allocated_receipt_amount if has_allocation else Decimal("0")
        if variance:
            specs.append(
                _receipt_variance_line(document, variance, variance_account_id),
            )
        late_two_way_amounts[item.item_code] -= reclassified_amount
    return specs, reclassified_amount


def _receipt_variance_line(
    document: PurchaseReceipt,
    variance: Decimal,
    variance_account_id: str | None,
) -> AccountLineSpec:
    """Build the settlement variance line for a receipt item."""
    if not variance_account_id:
        raise CalculationContextBuilderError(
            _("Falta la cuenta de variaciones de liquidación de compras para compensar una factura 2-way.")
        )
    return AccountLineSpec(
        account_id=variance_account_id,
        amount=abs(variance),
        side="debit" if variance > 0 else "credit",
        description=_("Variación de liquidación de compras"),
        party_id=document.supplier_id,
    )


def _receipt_bridge_line(
    document: PurchaseReceipt,
    item: PurchaseReceiptItem,
    amount: Decimal,
    allocation: tuple[Decimal, Decimal],
    reclassified_amount: Decimal,
    bridge_account_id: str,
    bridge_side: str,
) -> AccountLineSpec | None:
    """Build the bridge line for the portion of a receipt item still in transit."""
    allocated_receipt_amount, allocated_invoice_amount = allocation
    has_allocation = allocated_receipt_amount > 0 or allocated_invoice_amount > 0
    bridge_amount = amount - allocated_receipt_amount if has_allocation else amount - reclassified_amount
    if bridge_amount <= 0:
        return None
    description = getattr(item, "item_name", None) or item.item_code
    return AccountLineSpec(
        account_id=bridge_account_id,
        amount=bridge_amount,
        side=bridge_side,
        description=f"{description} - {_('Cuenta puente compras')}",
        party_id=document.supplier_id,
    )


def _build_purchase_receipt_context(document: PurchaseReceipt) -> CalculationContext:
    """Build the context for a submitted purchase receipt."""
    company = _require_company(document.company)
    defaults = _company_defaults(company)
    items = list(
        database.session.execute(select(PurchaseReceiptItem).filter_by(purchase_receipt_id=document.id, is_superseded=False))
        .scalars()
        .all()
    )
    if not items:
        raise CalculationContextBuilderError(_("La recepción de compra no contiene líneas para cálculo."))
    event_type = "purchase_receipt_confirmed"
    bridge_account_id = _require_account_id(
        getattr(defaults, "bridge_account_id", None),
        _("Falta la cuenta puente configurada para la compañía."),
    )
    late_two_way_amounts = {} if getattr(document, "is_return", False) else _late_two_way_invoice_amounts(document)
    allocated_late_amounts = _invoice_before_receipt_allocated_amounts(document)
    variance_account_id = getattr(defaults, "purchase_settlement_variance_account_id", None)
    account_lines: list[AccountLineSpec] = []
    item_contexts: list[ItemContext] = []
    item_categories = resolve_item_category_ids(item.item_code for item in items)
    inventory_side = "credit" if getattr(document, "is_return", False) else "debit"
    bridge_side = "debit" if getattr(document, "is_return", False) else "credit"
    for item in items:
        item_record = database.session.get(Item, item.item_code)
        if item_record is not None and (item_record.item_type == "service" or not item_record.is_stock_item):
            continue
        amount = _receipt_item_amount(document, item)
        account_lines.append(_receipt_inventory_line(document, item, company, amount, inventory_side))
        allocation = allocated_late_amounts.get(str(getattr(item, "id", "")), (Decimal("0"), Decimal("0")))
        reclassification_specs, reclassified_amount = _receipt_reclassification_specs(
            document, item, company, amount, allocation, late_two_way_amounts, variance_account_id
        )
        account_lines.extend(reclassification_specs)
        bridge_line = _receipt_bridge_line(
            document, item, amount, allocation, reclassified_amount, bridge_account_id, bridge_side
        )
        if bridge_line is not None:
            account_lines.append(bridge_line)
        item_contexts.append(_item_context_from_purchase_receipt_item(item, item_categories.get(str(item.item_code))))
    tax_rules = _document_tax_rules(document, items, company=company, applies_to="purchase", event_type=event_type)
    return CalculationContext(
        company_id=company,
        document_type="purchase_receipt",
        event_type=event_type,
        transaction_direction="purchase",
        transaction_date=document.posting_date,
        posting_date=document.posting_date,
        party_type="supplier",
        party_id=str(document.supplier_id or ""),
        currency=_document_currency(document, company),
        company_currency=_company_currency(document, company),
        exchange_rate=_document_exchange_rate(document),
        items=item_contexts,
        tax_rules=tax_rules,
        references=_build_references(
            company=company,
            party_id=document.supplier_id,
            direction="purchase",
            account_lines=account_lines,
        ),
    )


def _invoice_before_receipt_allocated_amounts(document: PurchaseReceipt) -> dict[str, tuple[Decimal, Decimal]]:
    """Return invoice amounts allocated to the current receipt by line.

    This is the durable replacement for matching an invoice-before-receipt
    flow by an aggregate item amount.  It intentionally returns transaction
    currency amounts because the accounting mapper applies the document
    exchange-rate snapshot consistently to every line in the context.
    """
    from cacao_accounting.database import PurchaseInvoiceReceiptAllocation, database

    rows = database.session.execute(
        select(PurchaseInvoiceReceiptAllocation).where(
            PurchaseInvoiceReceiptAllocation.company == document.company,
            PurchaseInvoiceReceiptAllocation.status == "active",
            PurchaseInvoiceReceiptAllocation.receipt_item_id.in_(
                [
                    item.id
                    for item in database.session.execute(
                        select(PurchaseReceiptItem).filter_by(purchase_receipt_id=document.id, is_superseded=False)
                    ).scalars()
                ]
            ),
        )
    ).scalars()
    amounts: dict[str, tuple[Decimal, Decimal]] = {}
    for row in rows:
        key = str(row.receipt_item_id)
        receipt_amount, invoice_amount = amounts.get(key, (Decimal("0"), Decimal("0")))
        amounts[key] = (
            receipt_amount + _decimal_value(row.receipt_amount),
            invoice_amount + _decimal_value(row.invoice_amount),
        )
    return amounts


def _late_two_way_invoice_amounts(document: PurchaseReceipt) -> dict[str, Decimal]:
    """Return active 2-way invoice amounts that precede a purchase receipt.

    A 2-way invoice records the item in expense before goods are received. A
    later receipt must reclassify that amount to inventory instead of creating
    an orphan credit in GRNI. Unmatched receipt value remains in the bridge
    account until a future invoice is posted.
    """
    if not document.purchase_order_id:
        return {}
    invoices = (
        database.session.execute(
            select(PurchaseInvoice).where(
                PurchaseInvoice.company == document.company,
                PurchaseInvoice.supplier_id == document.supplier_id,
                PurchaseInvoice.purchase_order_id == document.purchase_order_id,
                PurchaseInvoice.purchase_receipt_id.is_(None),
                PurchaseInvoice.docstatus == 1,
                PurchaseInvoice.is_return.is_(False),
                PurchaseInvoice.posting_date <= document.posting_date,
            )
        )
        .scalars()
        .all()
    )
    amounts, invoice_posting_dates, invoice_item_ids = _late_invoice_amounts(invoices)

    prior_receipts = (
        database.session.execute(
            select(PurchaseReceipt)
            .where(
                PurchaseReceipt.company == document.company,
                PurchaseReceipt.supplier_id == document.supplier_id,
                PurchaseReceipt.purchase_order_id == document.purchase_order_id,
                PurchaseReceipt.docstatus == 1,
                PurchaseReceipt.is_return.is_(False),
                PurchaseReceipt.id != document.id,
                PurchaseReceipt.posting_date <= document.posting_date,
            )
            .order_by(PurchaseReceipt.posting_date.asc(), PurchaseReceipt.id.asc())
        )
        .scalars()
        .all()
    )

    if prior_receipts and amounts:
        _subtract_late_receipt_reclassifications(
            document, amounts, invoice_posting_dates, prior_receipts, invoice_item_ids=invoice_item_ids
        )

    return amounts


def _late_invoice_amounts(
    invoices: Iterable[PurchaseInvoice],
) -> tuple[dict[str, Decimal], dict[str, date], set[str]]:
    """Aggregate two-way invoice values, dates and the source item identities."""
    amounts: dict[str, Decimal] = {}
    posting_dates: dict[str, date] = {}
    invoice_item_ids: set[str] = set()
    for invoice in invoices:
        items = database.session.execute(
            select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice.id, is_superseded=False)
        ).scalars()
        for item in items:
            invoice_item_ids.add(str(item.id))
            amounts[item.item_code] = amounts.get(item.item_code, Decimal("0")) + _line_amount(item)
            if item.item_code not in posting_dates or invoice.posting_date < posting_dates[item.item_code]:
                posting_dates[item.item_code] = invoice.posting_date
    return amounts, posting_dates, invoice_item_ids


def _allocation_amounts_by_receipt_item(
    document: PurchaseReceipt,
    receipt_item_ids: list[str],
    invoice_item_ids: set[str] | None,
) -> tuple[dict[str, list[tuple[Decimal, date | None]]], set[str]]:
    """Return candidate allocations and receipt items with any active allocation.

    The second value distinguishes "no active allocations exist" (legacy fallback
    allowed) from "allocations exist but none are candidate-relevant" (#2277).
    """
    from cacao_accounting.database import PurchaseInvoiceReceiptAllocation

    query = (
        select(
            PurchaseInvoiceReceiptAllocation,
            PurchaseInvoice.posting_date,
            PurchaseInvoiceItem.id.label("invoice_item_id"),
        )
        .join(PurchaseInvoiceItem, PurchaseInvoiceReceiptAllocation.invoice_item_id == PurchaseInvoiceItem.id)
        .join(PurchaseInvoice, PurchaseInvoiceItem.purchase_invoice_id == PurchaseInvoice.id)
        .where(
            PurchaseInvoiceReceiptAllocation.company == document.company,
            PurchaseInvoiceReceiptAllocation.status == "active",
            PurchaseInvoiceReceiptAllocation.receipt_item_id.in_(receipt_item_ids),
        )
    )
    candidate_rows: dict[str, list[tuple[Decimal, date | None]]] = {}
    allocated_items: set[str] = set()
    for allocation, invoice_date, alloc_invoice_item_id in database.session.execute(query):
        receipt_item_id = str(allocation.receipt_item_id)
        allocated_items.add(receipt_item_id)
        if invoice_item_ids is not None and str(alloc_invoice_item_id) not in invoice_item_ids:
            continue
        candidate_rows.setdefault(receipt_item_id, []).append((_decimal_value(allocation.invoice_amount), invoice_date))
    return candidate_rows, allocated_items


def _subtract_late_receipt_reclassifications(
    document: PurchaseReceipt,
    amounts: dict[str, Decimal],
    posting_dates: dict[str, date],
    prior_receipts: Iterable[PurchaseReceipt],
    *,
    invoice_item_ids: set[str] | None = None,
) -> None:
    """Resta las reclasificaciones previas conservando la identidad del artículo.

    Los créditos del GL se agregan por cuenta de gasto y no conservan la
    dimensión de artículo. La reclasificación se reconstruye desde las líneas
    de recepción y sus asignaciones auditables, de modo que cada crédito se
    resta una sola vez del artículo que lo originó. Solo se consideran
    asignaciones cuya factura ya estaba contabilizada al postear la recepción.
    """
    prior_receipts_list = sorted(prior_receipts, key=lambda receipt: (receipt.posting_date, receipt.id))
    receipt_items: list[PurchaseReceiptItem] = []
    for receipt in prior_receipts_list:
        receipt_items.extend(
            database.session.execute(
                select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id, is_superseded=False)
            )
            .scalars()
            .all()
        )
    allocated_amounts, allocated_items = (
        _allocation_amounts_by_receipt_item(
            document,
            [item.id for item in receipt_items],
            invoice_item_ids,
        )
        if receipt_items
        else ({}, set())
    )
    receipt_by_id = {receipt.id: receipt for receipt in prior_receipts_list}

    remaining = dict(amounts)
    for item in receipt_items:
        item_code = item.item_code
        available = remaining.get(item_code, Decimal("0"))
        if available <= 0:
            continue
        prior_receipt = receipt_by_id.get(item.purchase_receipt_id)
        invoice_date = posting_dates.get(item_code)
        if prior_receipt is None or invoice_date is None or prior_receipt.posting_date < invoice_date:
            continue
        receipt_item_id = str(item.id)
        rows = allocated_amounts.get(receipt_item_id, [])
        if rows:
            as_of = prior_receipt.posting_date
            reclassified = sum(
                (amount for amount, source_date in rows if as_of is None or source_date is None or source_date <= as_of),
                Decimal("0"),
            )
        elif receipt_item_id in allocated_items:
            # #2277: active allocations exist but none are candidate-relevant;
            # do not treat this as missing evidence and do not apply legacy fallback.
            reclassified = Decimal("0")
        else:
            # Sin evidencia de asignaci?n se conserva la reconstrucci?n legacy.
            reclassified = min(_line_amount(item), available)
        reclassified = min(reclassified, available)
        if reclassified <= 0:
            continue
        remaining[item_code] = available - reclassified

    for item_code, amount in amounts.items():
        amounts[item_code] = max(Decimal("0"), remaining[item_code])


def _build_purchase_invoice_context(document: PurchaseInvoice) -> CalculationContext:
    """Build the context for a submitted purchase invoice or credit note."""
    company = _require_company(document.company)
    items = list(
        database.session.execute(select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=document.id, is_superseded=False))
        .scalars()
        .all()
    )
    if not items:
        raise CalculationContextBuilderError(_("La factura de compra no contiene líneas para cálculo."))
    event_type = "purchase_credit_note_confirmed" if _is_purchase_credit_note(document) else "purchase_invoice_confirmed"
    account_lines = _purchase_invoice_account_lines(document, items, company)
    item_categories = resolve_item_category_ids(item.item_code for item in items)
    item_contexts = [
        _item_context_from_purchase_invoice_item(item, item_categories.get(str(item.item_code))) for item in items
    ]
    tax_rules = _document_tax_rules(document, items, company=company, applies_to="purchase", event_type=event_type)
    already_capitalized = _already_capitalized_component_ids(document, company)
    return CalculationContext(
        company_id=company,
        document_type=document.document_type or "purchase_invoice",
        event_type=event_type,
        transaction_direction="purchase",
        transaction_date=document.posting_date,
        posting_date=document.posting_date,
        party_type="supplier",
        party_id=str(document.supplier_id or ""),
        currency=_document_currency(document, company),
        company_currency=_company_currency(document, company),
        exchange_rate=_document_exchange_rate(document),
        items=item_contexts,
        tax_rules=tax_rules,
        references=_build_references(
            company=company,
            party_id=document.supplier_id,
            direction="purchase",
            account_lines=account_lines,
            custom_references={"already_capitalized_components": sorted(already_capitalized)},
        ),
    )


def _already_capitalized_component_ids(document: PurchaseInvoice, company: str) -> set[str]:
    """Return component identities already capitalized by a linked receipt."""
    receipt_id = getattr(document, "purchase_receipt_id", None)
    if not receipt_id:
        return set()
    rows = database.session.execute(
        select(LandedCostAllocation).filter_by(
            company=company,
            document_type="purchase_receipt",
            document_id=receipt_id,
        )
    ).scalars()
    component_ids: set[str] = set()
    for row in rows:
        component_ids.update(_capitalized_component_ids(row.allocation_detail_json))
    return component_ids


def _capitalized_component_ids(raw_details: str | None) -> set[str]:
    """Extract tax component identities from one allocation snapshot."""
    try:
        details = json.loads(raw_details or "[]")
    except (TypeError, json.JSONDecodeError):
        return set()
    if not isinstance(details, list):
        return set()
    return {component for detail in details if isinstance(detail, dict) for component in _detail_component_ids(detail)}


def _detail_component_ids(detail: dict[str, Any]) -> set[str]:
    """Return namespaced rule and concept identities for a tax detail."""
    if detail.get("tax_type") != "tax":
        return set()
    component_ids: set[str] = set()
    source_rule_id = str(detail.get("source_rule_id") or "").strip()
    if source_rule_id:
        component_ids.add(f"rule:{source_rule_id}")
    concept = str(detail.get("concept") or "").strip()
    if concept:
        component_ids.add(f"concept:{concept}")
    return component_ids


def _build_sales_invoice_context(document: SalesInvoice) -> CalculationContext:
    """Build the context for a submitted sales invoice or credit note."""
    company = _require_company(document.company)
    items = list(database.session.execute(select(SalesInvoiceItem).filter_by(sales_invoice_id=document.id)).scalars().all())
    if not items:
        raise CalculationContextBuilderError(_("La factura de venta no contiene líneas para cálculo."))
    event_type = "sales_credit_note_confirmed" if _is_sales_credit_note(document) else "sales_invoice_confirmed"
    side = "debit" if _is_sales_credit_note(document) else "credit"
    account_lines = [
        AccountLineSpec(
            account_id=_require_account_id(
                _item_account_for_line(item, company, "income"),
                _("Falta la cuenta de ingresos para una línea de factura de venta."),
            ),
            amount=_line_amount(item),
            side=side,
            description=getattr(item, "item_name", None) or item.item_code,
        )
        for item in items
    ]
    item_categories = resolve_item_category_ids(item.item_code for item in items)
    item_contexts = [_item_context_from_sales_invoice_item(item, item_categories.get(str(item.item_code))) for item in items]
    tax_rules = _document_tax_rules(document, items, company=company, applies_to="sales", event_type=event_type)
    return CalculationContext(
        company_id=company,
        document_type=document.document_type or "sales_invoice",
        event_type=event_type,
        transaction_direction="sales",
        transaction_date=document.posting_date,
        posting_date=document.posting_date,
        party_type="customer",
        party_id=str(document.customer_id or ""),
        currency=_document_currency(document, company),
        company_currency=_company_currency(document, company),
        exchange_rate=_document_exchange_rate(document),
        items=item_contexts,
        tax_rules=tax_rules,
        references=_build_references(
            company=company,
            party_id=document.customer_id,
            direction="sales",
            account_lines=account_lines,
        ),
    )


def _build_payment_context(document: PaymentEntry) -> CalculationContext | None:
    """Build the context for a payment or collection document."""
    spec = _payment_build_spec(document)
    if spec is None:
        return None
    company = _require_company(document.company)
    references = _payment_references(document)
    # #1140: una referencia recortada al saldo vigente puede quedar en cero. No
    # participa de la liquidación; el pago completo se trata como anticipo.
    settlement_references = [
        reference
        for reference in references
        if not _is_order_payment_reference(reference) and _decimal_value(reference.allocated_amount) > 0
    ]
    amounts = _payment_settlement_amounts(
        document=document,
        spec=spec,
        settlement_references=settlement_references,
        has_any_reference=bool(references),
        company=company,
    )
    transaction_currency = _document_currency(document, company)
    tax_rules = _payment_tax_rules(
        document=document,
        spec=spec,
        company=company,
        transaction_currency=transaction_currency,
    )
    return CalculationContext(
        company_id=company,
        document_type="payment_entry",
        event_type=spec.event_type,
        transaction_direction=spec.direction,
        transaction_date=document.posting_date,
        posting_date=document.posting_date,
        party_type=spec.party_type,
        party_id=str(document.party_id or ""),
        currency=transaction_currency,
        company_currency=_company_currency(document, company),
        exchange_rate=amounts.document_exchange_rate,
        items=[_payment_item_context(document, amounts.document_total)],
        tax_rules=tax_rules,
        references=_payment_accounting_references(document, company, spec, settlement_references, amounts, bool(references)),
        settlement_amount=amounts.settlement_amount,
    )


def _build_landed_cost_item_contexts(
    document: ImportLandedCost,
    company: str,
) -> tuple[list[ItemContext], dict[str, str]]:
    """Build item contexts and resolve the inventory account of each landed-cost line.

    El documento capitaliza cargos: los importes base de los artículos ya
    fueron contabilizados por su factura y no se vuelven a debitar (#1757).
    """
    items = list(
        database.session.execute(select(ImportLandedCostItem).filter_by(import_landed_cost_id=document.id)).scalars().all()
    )
    if not items:
        raise CalculationContextBuilderError(_("El costo de importacion no contiene lineas para calculo."))

    item_contexts: list[ItemContext] = []
    inventory_accounts: dict[str, str] = {}
    item_categories = resolve_item_category_ids(item.item_code for item in items)

    for item in items:
        amount = _decimal_value(item.amount)
        item_contexts.append(
            ItemContext(
                line_id=item.id,
                item_id=item.item_code,
                description=item.item_name or item.item_code,
                quantity=_decimal_value(item.qty),
                unit_price=_decimal_value(item.rate),
                gross_amount=amount,
                net_amount=amount,
                item_type="inventory",
                item_category=item_categories.get(str(item.item_code)),
                uom=item.uom or "unit",
                weight=_decimal_value(item.weight),
                volume=_decimal_value(item.volume),
            )
        )
        try:
            inventory_account_id = inventory_account_id_for_document_line(document, item, company)
        except SQLAlchemyError as exc:
            raise CalculationContextBuilderError(
                _("Falta la cuenta de inventario para una línea de recepción de compra.")
            ) from exc
        if not inventory_account_id:
            raise CalculationContextBuilderError(_("Falta la cuenta de inventario para una línea de recepción de compra."))
        inventory_accounts[str(item.id)] = str(inventory_account_id)

    return item_contexts, inventory_accounts


def _build_landed_cost_tax_rules(
    charges: list[ImportLandedCostCharge],
    allocation_method: str | None,
) -> list[TaxRuleContext]:
    """Build tax rule contexts from import landed cost charges."""
    tax_rules: list[TaxRuleContext] = []
    for idx, charge in enumerate(charges):
        tax_rules.append(
            TaxRuleContext(
                rule_id=f"IMPORT-CHARGE-{idx:03}",
                name=charge.concept,
                concept=charge.concept,
                tax_type=charge.charge_type,
                calculation_method="fixed",
                rate=Decimal("0"),
                amount=_decimal_value(charge.amount),
                base_mode="goods",
                order=idx + 1,
                accounting_treatment=charge.accounting_treatment or "capitalizable_inventory_cost",
                recognition_event="import_landed_cost_confirmed",
                affects_inventory=True,
                affects_document_total=True,
                included_in_price=False,
                allocation_method=charge.allocation_method or allocation_method,
                account_id=charge.account_id,
            )
        )
    return tax_rules


def _build_import_landed_cost_context(document: ImportLandedCost) -> CalculationContext:
    """Build the context for an import landed cost document."""
    from cacao_accounting.accounting_engine.landed_cost.engine import validate_allocation_method

    company = _require_company(document.company)
    try:
        allocation_method = validate_allocation_method(document.allocation_method or "by_value")
    except ValueError as exc:
        raise CalculationContextBuilderError(str(exc)) from exc
    defaults = _company_defaults(company)

    item_contexts, inventory_accounts = _build_landed_cost_item_contexts(document, company)

    charges = list(
        database.session.execute(select(ImportLandedCostCharge).filter_by(import_landed_cost_id=document.id)).scalars().all()
    )
    total_charges_amount = sum((_decimal_value(c.amount) for c in charges), Decimal("0"))
    tax_rules = _build_landed_cost_tax_rules(charges, allocation_method)

    account_lines: list[AccountLineSpec] = []
    bridge_account_id = getattr(defaults, "bridge_account_id", None)
    if total_charges_amount > 0:
        # #2384: sin cuenta puente el asiento se "cuadraría" con la cuenta de
        # redondeo y asignaría los cargos a una cuenta incorrecta. Se exige una
        # cuenta existente de la misma compañía antes de construir el GL.
        bridge_account = database.session.get(Accounts, bridge_account_id) if bridge_account_id else None
        if bridge_account is None or bridge_account.entity != company:
            raise CalculationContextBuilderError(_("Falta la cuenta puente configurada para la compañía."))
        if not bridge_account.active or not bridge_account.enabled or bridge_account.group:
            raise CalculationContextBuilderError(_("La cuenta contable debe estar activa, habilitada y ser una cuenta hoja."))
        account_lines.append(
            AccountLineSpec(
                account_id=str(bridge_account.id),
                amount=total_charges_amount,
                side="credit",
                description=_("Cargos de importacion - Cuenta puente"),
                party_id=document.supplier_id,
            )
        )

    return CalculationContext(
        company_id=company,
        document_type="import_landed_cost",
        event_type="import_landed_cost_confirmed",
        transaction_direction="purchase",
        transaction_date=document.posting_date,
        posting_date=document.posting_date,
        party_type="supplier",
        party_id=str(document.supplier_id or ""),
        currency=_document_currency(document, company),
        company_currency=_company_currency(document, company),
        exchange_rate=_document_exchange_rate(document),
        items=item_contexts,
        tax_rules=tax_rules,
        accounting_policy={"allocation_method": allocation_method},
        references=_build_references(
            company=company,
            party_id=document.supplier_id,
            direction="purchase",
            account_lines=account_lines,
            custom_references={"landed_inventory_accounts": inventory_accounts},
        ),
    )


def _payment_build_spec(document: PaymentEntry) -> PaymentBuildSpec | None:
    """Resolve directional behavior for supported payment types."""
    payment_type = (document.payment_type or "").lower()
    if payment_type not in {"pay", "receive"}:
        return None
    party_type = _payment_party_type(document, payment_type)
    return PaymentBuildSpec(
        payment_type=payment_type,
        direction="sales" if party_type == "customer" else "purchase",
        event_type=_payment_event_type(payment_type, party_type),
        amount_field="paid_amount" if payment_type == "pay" else "received_amount",
        base_amount_field="base_paid_amount" if payment_type == "pay" else "base_received_amount",
        party_type=party_type,
    )


def _payment_party_type(document: PaymentEntry, payment_type: str) -> str:
    """Resolve a payment party type, including legacy defaults."""
    party_type = (getattr(document, "party_type", None) or "").lower()
    if party_type in {"customer", "supplier"}:
        return party_type
    return "supplier" if payment_type == "pay" else "customer"


def _payment_event_type(payment_type: str, party_type: str) -> str:
    """Resolve the fiscal event generated by a payment direction."""
    if payment_type == "pay" and party_type == "supplier":
        return "payment_confirmed"
    if payment_type == "receive" and party_type == "customer":
        return "collection_confirmed"
    return "refund_confirmed"


def _payment_references(document: PaymentEntry) -> list[PaymentReference]:
    """Carga solo referencias con relación documental canónica activa."""
    from cacao_accounting.document_flow.payment import list_active_payment_references

    return list_active_payment_references(document)


def _payment_settlement_amounts(
    *,
    document: PaymentEntry,
    spec: PaymentBuildSpec,
    settlement_references: list[PaymentReference],
    has_any_reference: bool,
    company: str,
) -> PaymentSettlementAmounts:
    """Compute settlement amounts used by the fiscal and accounting engines."""
    actual_cash_amount = _payment_cash_amount(document, spec, settlement_references)
    settlement_amount = _payment_settlement_amount(settlement_references, actual_cash_amount)
    document_total = _payment_document_total(settlement_references, settlement_amount)
    company_open_balance = _payment_company_open_balance(
        document=document,
        spec=spec,
        references=settlement_references,
        settlement_amount=settlement_amount,
        document_total=document_total,
    )
    return PaymentSettlementAmounts(
        actual_cash_amount=actual_cash_amount,
        settlement_amount=settlement_amount,
        document_total=document_total,
        company_open_balance=company_open_balance,
        document_exchange_rate=_payment_document_exchange_rate(
            document=document,
            has_any_reference=has_any_reference,
            document_total=document_total,
            company_open_balance=company_open_balance,
        ),
        settlement_exchange_rate=_payment_cash_exchange_rate(document, spec, actual_cash_amount),
        open_payment_amount=compute_payment_unallocated_amount(document),
        eligible_discount_amount=_payment_eligible_discount(document, company, settlement_references),
    )


def _payment_cash_amount(
    document: PaymentEntry, spec: PaymentBuildSpec, settlement_references: list[PaymentReference]
) -> Decimal:
    """Return cash amount, allowing zero only for a referenced settlement."""
    amount = _decimal_value(getattr(document, spec.amount_field, None))
    if amount < 0 or (amount == 0 and not settlement_references):
        raise CalculationContextBuilderError(_("El monto del pago debe ser mayor que cero."))
    return amount


def _payment_settlement_amount(references: list[PaymentReference], cash_amount: Decimal) -> Decimal:
    """Resolve how much of the document balance is being settled."""
    allocated_total = sum((_decimal_value(reference.allocated_amount) for reference in references), Decimal("0"))
    return allocated_total if allocated_total > 0 else cash_amount


def _payment_document_total(references: list[PaymentReference], settlement_amount: Decimal) -> Decimal:
    """Resolve the referenced document total used as settlement base."""
    outstanding_total = sum((_payment_reference_balance(reference) for reference in references), Decimal("0"))
    return outstanding_total if outstanding_total > 0 else settlement_amount


def _payment_reference_balance(reference: PaymentReference) -> Decimal:
    """Return the best available open balance snapshot for a payment reference."""
    return _decimal_value(reference.outstanding_amount or reference.total_amount or reference.allocated_amount)


def _payment_company_open_balance(
    *,
    document: PaymentEntry,
    spec: PaymentBuildSpec,
    references: list[PaymentReference],
    settlement_amount: Decimal,
    document_total: Decimal,
) -> Decimal:
    """Resolve the open balance in company currency for settlement calculations."""
    balance = Decimal("0")
    if references:
        balance = _estimated_company_open_balance(references, settlement_amount, document_total)
    if balance > 0:
        return balance
    return _decimal_value(getattr(document, spec.base_amount_field, None))


def _payment_document_exchange_rate(
    *,
    document: PaymentEntry,
    has_any_reference: bool,
    document_total: Decimal,
    company_open_balance: Decimal,
) -> Decimal:
    """Resolve the exchange rate for the referenced balance."""
    if has_any_reference and document_total > 0 and company_open_balance > 0:
        return (company_open_balance / document_total).quantize(Decimal("0.000000001"))
    return _document_exchange_rate(document)


def _payment_cash_exchange_rate(
    document: PaymentEntry,
    spec: PaymentBuildSpec,
    actual_cash_amount: Decimal,
) -> Decimal:
    """Resolve the exchange rate for the cash leg of the payment."""
    return _settlement_exchange_rate(
        document=document,
        company_amount=_decimal_value(getattr(document, spec.base_amount_field, None)),
        transaction_amount=actual_cash_amount,
    )


def _payment_eligible_discount(
    document: PaymentEntry,
    company: str,
    references: list[PaymentReference],
) -> Decimal:
    """Resolve manual or payment-term discount available to a settlement."""
    manual_discount_total = sum((_decimal_value(ref.discount_amount) for ref in references), Decimal("0"))
    if manual_discount_total > 0:
        return manual_discount_total
    return _eligible_discount_amount(
        company=company,
        party_id=document.party_id,
        payment_date=document.posting_date,
        references=references,
    )


def _payment_tax_rules(
    *,
    document: PaymentEntry,
    spec: PaymentBuildSpec,
    company: str,
    transaction_currency: str,
) -> list[TaxRuleContext]:
    """Load persisted payment tax rules or current rules for the payment event."""
    tax_rules = build_tax_rule_contexts_from_snapshot(
        document_type="payment_entry",
        document_id=document.id,
        recognition_event=spec.event_type,
    )
    if tax_rules:
        return tax_rules
    rules = build_tax_rule_contexts(
        company=company,
        applies_to=spec.direction,
        currency=transaction_currency,
        at_date=document.posting_date,
        recognition_event=spec.event_type,
    )
    configured_rule = _configured_payment_withholding_rule(document, spec, company)
    if configured_rule is not None:
        rules = [rule for rule in rules if rule.tax_type != "withholding"]
        rules.append(configured_rule)
    return sorted(rules, key=lambda rule: rule.order)


def _configured_payment_withholding_rule(
    document: PaymentEntry,
    spec: PaymentBuildSpec,
    company: str,
) -> TaxRuleContext | None:
    """Return the supplier's configured rule when it applies to this payment.

    A supplier's configured rule is authoritative for withholding at payment
    time. Generic company withholding rules do not override that choice.
    """
    if spec.party_type != "supplier" or spec.event_type != "payment_confirmed" or not document.party_id:
        return None
    company_party = database.session.execute(
        select(CompanyParty).filter_by(company=company, party_id=document.party_id, is_active=True)
    ).scalar_one_or_none()
    configured_rule_id = getattr(company_party, "default_tax_rule_id", None) if company_party else None
    if not configured_rule_id:
        return None
    configured_rule_row = get_tax_rule(configured_rule_id)
    if configured_rule_row is None or configured_rule_row.company not in (None, company):
        return None
    configured_rule = build_tax_rule_context(str(configured_rule_id))
    if configured_rule is None or configured_rule.tax_type != "withholding":
        return None
    if configured_rule.recognition_event not in {"payment_confirmed", "payment"}:
        return None
    return configured_rule


def _payment_item_context(document: PaymentEntry, document_total: Decimal) -> ItemContext:
    """Build the synthetic settlement item consumed by the fiscal engine."""
    return ItemContext(
        line_id="PAYMENT-REF",
        item_id="PAYMENT-REF",
        description=f"Settlement {document.document_no or document.id}",
        quantity=Decimal("1"),
        unit_price=document_total,
        gross_amount=document_total,
        net_amount=document_total,
        item_type="service",
    )


def _payment_accounting_references(
    document: PaymentEntry,
    company: str,
    spec: PaymentBuildSpec,
    settlement_references: list[PaymentReference],
    amounts: PaymentSettlementAmounts,
    has_any_reference: bool,
) -> AccountingReferences:
    """Build accounting references for the payment mapper."""
    return _build_references(
        company=company,
        party_id=document.party_id,
        direction=spec.direction,
        account_lines=[],
        cash_account=_payment_cash_account(document),
        open_balance=amounts.company_open_balance,
        custom_references=_payment_custom_references(settlement_references, amounts, has_any_reference),
    )


def _payment_custom_references(
    settlement_references: list[PaymentReference],
    amounts: PaymentSettlementAmounts,
    has_any_reference: bool = False,
) -> dict[str, Any]:
    """Build custom reference values used by settlement posting."""
    return {
        "settlement_exchange_rate": amounts.settlement_exchange_rate,
        "actual_cash_amount": amounts.actual_cash_amount,
        "eligible_discount_amount": amounts.eligible_discount_amount,
        "explicit_exchange_difference": sum(
            (reference.gain_loss_amount or Decimal("0") for reference in settlement_references), Decimal("0")
        ),
        "use_advance_as_party_balance": not settlement_references,
        "has_any_reference": has_any_reference,
        "open_payment_amount": amounts.open_payment_amount,
    }


def _fallback_tax_document_type(document: PurchaseInvoice | PurchaseReceipt | SalesInvoice, applies_to: str) -> str:
    """Resolve the document type used when a fiscal snapshot is unavailable."""
    if isinstance(document, PurchaseReceipt):
        return "purchase_receipt"
    if applies_to == "purchase":
        return "purchase_invoice"
    return "sales_invoice"


def _document_tax_rules(
    document: PurchaseInvoice | PurchaseReceipt | SalesInvoice,
    items: Iterable[Any],
    *,
    company: str,
    applies_to: str,
    event_type: str,
) -> list[TaxRuleContext]:
    """Load persisted tax rules and fall back to the current tax template if necessary."""
    fallback_document_type = _fallback_tax_document_type(document, applies_to)
    persisted_rules = build_tax_rule_contexts_from_snapshot(
        document_type=getattr(document, "document_type", None) or fallback_document_type,
        document_id=document.id,
        recognition_event=event_type,
    )
    if persisted_rules:
        return persisted_rules
    tax_rules = build_tax_rule_contexts(
        company=company,
        applies_to=applies_to,
        currency=_document_currency(document, company),
        at_date=document.posting_date,
        recognition_event=event_type,
    )
    if tax_rules:
        return tax_rules
    template_id = getattr(document, "tax_template_id", None)
    if not template_id:
        return []
    setattr(document, "_tax_items", list(items))
    tax_result = calculate_taxes(document, template_id)
    return _tax_rules_from_template(document, tax_result, event_type)


def _tax_rules_from_template(
    document: PurchaseInvoice | SalesInvoice,
    tax_result: TaxCalculationResult,
    event_type: str,
) -> list[TaxRuleContext]:
    """Convert the legacy tax template result into rules consumable by the new engine."""
    template_items = (
        database.session.execute(
            select(TaxTemplateItem).filter_by(tax_template_id=document.tax_template_id).order_by(TaxTemplateItem.sequence)
        )
        .scalars()
        .all()
    )
    items_by_tax: dict[str, list[TaxTemplateItem]] = {}
    for template_item in template_items:
        items_by_tax.setdefault(str(template_item.tax_id), []).append(template_item)
    used_by_tax: dict[str, int] = {}
    rules: list[TaxRuleContext] = []
    # El motor acumula por concepto, no por ``running_total``. Para que una
    # fila ``previous_total`` conserve la base de la plantilla heredada hay
    # que declarar qué impuestos previos participan y con qué signo.
    prior_concepts: dict[str, int] = {}
    for index, tax_line in enumerate(tax_result.lines, start=1):
        tax_key = str(tax_line.tax_id)
        candidates = items_by_tax.get(tax_key, [])
        offset = used_by_tax.get(tax_key, 0)
        matched_item = candidates[offset] if offset < len(candidates) else None
        used_by_tax[tax_key] = offset + 1
        rule = _tax_rule_from_template_line(tax_line, matched_item, index, event_type, prior_concepts)
        if rule is None:
            continue
        rules.append(rule)
        if not rule.included_in_price:
            prior_concepts[rule.concept] = -1 if rule.tax_type == "withholding" else 1
    return rules


def _tax_rule_from_template_line(
    tax_line: Any,
    template_item: TaxTemplateItem | None,
    order: int,
    event_type: str,
    prior_concepts: dict[str, int] | None = None,
) -> TaxRuleContext | None:
    """Convert one legacy tax line into a tax rule context."""
    tax = database.session.get(Tax, tax_line.tax_id)
    if not tax:
        return None
    calculation_method = _template_tax_calculation_method(tax)
    base_mode = _template_tax_base_mode(template_item)
    include_concepts, exclude_concepts = _template_tax_dependencies(base_mode, prior_concepts or {})
    return TaxRuleContext(
        rule_id=str(tax_line.tax_id),
        name=tax_line.name,
        concept=tax_line.name.lower().replace(" ", "_"),
        tax_type=_template_tax_rule_type(tax_line),
        calculation_method=calculation_method,
        rate=_decimal_value(tax.rate),
        amount=tax_line.amount if calculation_method == "fixed" else Decimal("0"),
        base_mode=base_mode,
        include_concepts=include_concepts,
        exclude_concepts=exclude_concepts,
        participates_in_next_base=not tax_line.is_inclusive,
        order=order,
        accounting_treatment=_template_tax_accounting_treatment(tax_line),
        recognition_event=event_type,
        affects_inventory=bool(tax_line.is_capitalizable),
        affects_document_total=not tax_line.is_inclusive,
        included_in_price=bool(tax_line.is_inclusive),
        account_id=tax_line.account_id,
    )


def _template_tax_rule_type(tax_line: Any) -> str:
    """Resolve the fiscal semantic type for a legacy tax line."""
    match (bool(tax_line.is_charge), tax_line.behavior):
        case (True, _):
            return "charge"
        case (False, "deductive"):
            return "withholding"
        case _:
            return "tax"


def _template_tax_accounting_treatment(tax_line: Any) -> str:
    """Resolve the accounting treatment for a legacy tax line."""
    match bool(tax_line.is_capitalizable):
        case True:
            return "capitalizable_inventory_cost"
        case False:
            return "separate_tax_account"


def _template_tax_base_mode(template_item: TaxTemplateItem | None) -> str:
    """Resolve which fiscal base mode should be used by the engine."""
    match getattr(template_item, "calculation_base", None):
        case "previous_total":
            return "accumulated"
        case _:
            return "goods"


def _template_tax_dependencies(base_mode: str, prior_concepts: dict[str, int]) -> tuple[list[str], list[str]]:
    """Resolve the accumulated and deducted concepts of a legacy previous-total tax.

    La plantilla heredada actualiza su ``running_total`` con cada impuesto no
    incluido: los aditivos suman y las retenciones restan. El motor fiscal
    reproduce ese total declarando los conceptos previos como incluidos o
    excluidos de la base acumulada.
    """
    if base_mode != "accumulated":
        return [], []
    include_concepts = ["goods"] + [concept for concept, sign in prior_concepts.items() if sign > 0]
    exclude_concepts = [concept for concept, sign in prior_concepts.items() if sign < 0]
    return include_concepts, exclude_concepts


def _template_tax_calculation_method(tax: Tax) -> str:
    """Return the engine calculation method or reject an unknown tax type."""
    if tax.tax_type not in TAX_TYPES:
        raise CalculationContextBuilderError(_("El tipo de impuesto seleccionado no es válido."))
    return str(tax.tax_type)


def _build_references(
    *,
    company: str,
    party_id: str | None,
    direction: str,
    account_lines: list[AccountLineSpec],
    cash_account: str | None = None,
    open_balance: Decimal = Decimal("0"),
    custom_references: dict[str, Any] | None = None,
) -> AccountingReferences:
    """Build the accounting reference bag used by the mapper."""
    defaults = _company_defaults(company)
    party_account = _party_account_id(party_id, company, receivable=direction == "sales")
    default_tax_accounts = _default_tax_accounts(defaults)
    custom = dict(custom_references or {})
    custom["account_lines"] = [line.__dict__ for line in account_lines]
    custom["default_purchase_tax_account_id"] = getattr(defaults, "default_purchase_tax_account_id", None)
    custom["default_sales_tax_account_id"] = getattr(defaults, "default_sales_tax_account_id", None)
    custom["default_income_account_id"] = getattr(defaults, "default_income", None)
    custom["default_bank_account_id"] = getattr(defaults, "default_bank", None)
    custom["default_rounding_account_id"] = getattr(defaults, "default_rounding_account_id", None)
    custom["exchange_gain_account_id"] = getattr(defaults, "exchange_gain_account_id", None)
    custom["exchange_loss_account_id"] = getattr(defaults, "exchange_loss_account_id", None)
    custom["unrealized_exchange_gain_account_id"] = getattr(defaults, "unrealized_exchange_gain_account_id", None)
    custom["unrealized_exchange_loss_account_id"] = getattr(defaults, "unrealized_exchange_loss_account_id", None)
    custom["sales_discount_account_id"] = getattr(defaults, "sales_discount_account_id", None)
    custom["purchase_discount_account_id"] = getattr(defaults, "purchase_discount_account_id", None)
    custom["purchase_settlement_variance_account_id"] = getattr(defaults, "purchase_settlement_variance_account_id", None)
    custom["advance_account_id"] = (
        getattr(defaults, "supplier_advance_account_id", None)
        if direction == "purchase"
        else getattr(defaults, "customer_advance_account_id", None)
    )
    return AccountingReferences(
        party_account=party_account,
        cash_account=cash_account or getattr(defaults, "default_bank", None) or getattr(defaults, "default_cash", None),
        open_balance=open_balance,
        default_tax_accounts=default_tax_accounts,
        country=_company_country(company),
        custom_references=custom,
    )


def _default_tax_accounts(defaults: CompanyDefaultAccount | None) -> dict[str, str]:
    """Build default tax account aliases from company defaults."""
    if defaults is None:
        return {}
    aliases: dict[str, str] = {}
    if defaults.default_purchase_tax_account_id:
        aliases["purchase_tax"] = defaults.default_purchase_tax_account_id
    if defaults.default_sales_tax_account_id:
        aliases["sales_tax"] = defaults.default_sales_tax_account_id
    return aliases


@dataclass(frozen=True)
class _PurchaseInvoiceLineFlags:
    """Routing flags shared by the account lines of a purchase invoice."""

    use_bridge_account: bool
    side: str
    account_type: str
    variance_account_id: str | None
    bridge_account_id: str | None


def _resolve_purchase_invoice_line_flags(document: PurchaseInvoice, company: str) -> _PurchaseInvoiceLineFlags:
    """Resolve the routing flags for purchase invoice and credit note lines."""
    raw_document_type = getattr(document, "document_type", None)
    credit_note_type = getattr(document, "credit_note_type", None)
    if credit_note_type is None and raw_document_type == "purchase_credit_note":
        credit_note_type = "commercial_adjustment"
    is_credit_note = _is_purchase_credit_note(document)
    use_bridge_account = _purchase_invoice_has_receipt(document, company) and (
        not is_credit_note or credit_note_type == "physical_return"
    )
    defaults = _company_defaults(company)
    if use_bridge_account:
        account_type = "bridge"
    elif credit_note_type == "commercial_adjustment":
        account_type = "purchase_settlement_variance"
    else:
        account_type = "expense"
    return _PurchaseInvoiceLineFlags(
        use_bridge_account=use_bridge_account,
        side="credit" if is_credit_note else "debit",
        account_type=account_type,
        variance_account_id=getattr(defaults, "purchase_settlement_variance_account_id", None),
        bridge_account_id=getattr(defaults, "bridge_account_id", None),
    )


def _primary_invoice_line_spec(
    item: PurchaseInvoiceItem,
    company: str,
    flags: _PurchaseInvoiceLineFlags,
    has_allocation: bool,
    allocated_receipt_amount: Decimal,
) -> AccountLineSpec | None:
    """Resolve the bridge or expense line for a single invoice item."""
    if flags.use_bridge_account and has_allocation:
        account_id = _require_account_id(
            flags.bridge_account_id,
            _("Falta la cuenta puente para liquidar una factura de compra."),
        )
        line_amount = allocated_receipt_amount
    else:
        account_id = _require_account_id(
            _item_account_for_line(item, company, flags.account_type)
            or flags.variance_account_id
            or _item_account_for_line(item, company, "expense"),
            _("Falta la cuenta de gasto, variaciones o cuenta puente para una línea de factura de compra."),
        )
        line_amount = _line_amount(item)
    if line_amount <= 0:
        return None
    return AccountLineSpec(
        account_id=account_id,
        amount=line_amount,
        side=flags.side,
        description=getattr(item, "item_name", None) or item.item_code,
    )


def _bridge_invoice_line_specs(
    item: PurchaseInvoiceItem,
    company: str,
    flags: _PurchaseInvoiceLineFlags,
    allocated_receipt_amount: Decimal,
    allocated_invoice_amount: Decimal,
) -> list[AccountLineSpec]:
    """Resolve the unreceived portion and settlement variance lines for an item."""
    specs: list[AccountLineSpec] = []
    remaining_amount = _line_amount(item) - allocated_invoice_amount
    if remaining_amount > 0:
        expense_account_id = _require_account_id(
            _item_account_for_line(item, company, "expense"),
            _("Falta la cuenta de gasto para la porción de factura aún no recibida."),
        )
        specs.append(
            AccountLineSpec(
                account_id=expense_account_id,
                amount=remaining_amount,
                side=flags.side,
                description=f"{getattr(item, 'item_name', None) or item.item_code} - {_('Porción no recibida')}",
            )
        )
    variance = allocated_invoice_amount - allocated_receipt_amount
    if variance:
        if not flags.variance_account_id:
            raise CalculationContextBuilderError(
                _("Falta la cuenta de variaciones de liquidación de compras para liquidar la factura.")
            )
        specs.append(
            AccountLineSpec(
                account_id=flags.variance_account_id,
                amount=abs(variance),
                side="debit" if (variance > 0) == (flags.side == "debit") else "credit",
                description=_("Variación de liquidación de compras"),
            )
        )
    return specs


def _purchase_invoice_item_specs(
    item: PurchaseInvoiceItem,
    company: str,
    flags: _PurchaseInvoiceLineFlags,
) -> list[AccountLineSpec]:
    """Resolve all account line specs for a single purchase invoice item."""
    allocated_receipt_amount, allocated_invoice_amount = _invoice_receipt_allocation_amounts(item)
    has_allocation = allocated_invoice_amount > 0 or allocated_receipt_amount > 0
    specs: list[AccountLineSpec] = []
    primary_spec = _primary_invoice_line_spec(item, company, flags, has_allocation, allocated_receipt_amount)
    if primary_spec is not None:
        specs.append(primary_spec)
    if flags.use_bridge_account and has_allocation:
        specs.extend(_bridge_invoice_line_specs(item, company, flags, allocated_receipt_amount, allocated_invoice_amount))
    return specs


def _purchase_invoice_account_lines(
    document: PurchaseInvoice,
    items: list[PurchaseInvoiceItem],
    company: str,
) -> list[AccountLineSpec]:
    """Resolve the non-tax lines for purchase invoices and credit notes."""
    flags = _resolve_purchase_invoice_line_flags(document, company)
    specs: list[AccountLineSpec] = []
    for item in items:
        specs.extend(_purchase_invoice_item_specs(item, company, flags))
    return specs


def _invoice_receipt_allocation_amounts(item: PurchaseInvoiceItem) -> tuple[Decimal, Decimal]:
    """Return receipt and invoice amounts allocated to an invoice line."""
    from cacao_accounting.database import PurchaseInvoiceReceiptAllocation

    rows = database.session.execute(
        select(PurchaseInvoiceReceiptAllocation).where(
            PurchaseInvoiceReceiptAllocation.invoice_item_id == item.id,
            PurchaseInvoiceReceiptAllocation.status == "active",
        )
    ).scalars()
    receipt_amount = Decimal("0")
    invoice_amount = Decimal("0")
    for row in rows:
        receipt_amount += _decimal_value(row.receipt_amount)
        invoice_amount += _decimal_value(row.invoice_amount)
    return receipt_amount, invoice_amount


def _purchase_invoice_has_receipt(document: PurchaseInvoice, company: str) -> bool:
    """Return whether the invoice has an approved receipt dated no later than it."""
    if getattr(document, "purchase_receipt_id", None):
        return True
    if not getattr(document, "purchase_order_id", None):
        return False
    return (
        database.session.execute(
            select(PurchaseReceipt.id)
            .where(
                PurchaseReceipt.company == company,
                PurchaseReceipt.supplier_id == document.supplier_id,
                PurchaseReceipt.purchase_order_id == document.purchase_order_id,
                PurchaseReceipt.docstatus == 1,
                PurchaseReceipt.is_return.is_(False),
                PurchaseReceipt.posting_date <= document.posting_date,
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )


def _eligible_discount_amount(
    *,
    company: str,
    party_id: str | None,
    payment_date: Any,
    references: list[PaymentReference],
) -> Decimal:
    """Compute the maximum early payment discount allowed for the payment references.

    La ventana de descuento se calcula desde ``invoice.posting_date``
    (fecha de la factura), no desde ``payment_date`` (fecha del pago).
    Esto es correcto: el plazo de descuento comienza cuando se emite
    la factura, y se verifica si el pago llega dentro de ese plazo.
    """
    if not party_id or not references:
        return Decimal("0")
    company_party = (
        database.session.execute(select(CompanyParty).filter_by(company=company, party_id=party_id, is_active=True))
        .scalars()
        .first()
    )
    if not company_party or not company_party.payment_terms_id:
        return Decimal("0")
    payment_terms = database.session.get(PaymentTerms, company_party.payment_terms_id)
    if not payment_terms or payment_terms.discount_days is None or payment_terms.discount_percent is None:
        return Decimal("0")
    discount_rate = _decimal_value(payment_terms.discount_percent) / Decimal("100")
    total_discount = Decimal("0")
    for reference in references:
        invoice = _payment_reference_document(reference)
        if invoice is None or not getattr(invoice, "posting_date", None):
            continue
        due_for_discount = invoice.posting_date + timedelta(days=int(payment_terms.discount_days))
        if payment_date <= due_for_discount:
            total_discount += _decimal_value(reference.allocated_amount) * discount_rate
    return total_discount.quantize(Decimal("0.0001"))


def _payment_reference_document(reference: PaymentReference) -> PurchaseInvoice | SalesInvoice | None:
    """Resolve the invoice linked to a payment reference."""
    if _is_order_payment_reference(reference):
        return None
    reference_type = str(reference.reference_type or "")
    if reference_type.startswith("purchase_"):
        model = PurchaseInvoice
    elif reference_type.startswith("sales_"):
        model = SalesInvoice
    else:
        return None
    return cast(PurchaseInvoice | SalesInvoice | None, database.session.get(model, reference.reference_id))


def _is_order_payment_reference(reference: PaymentReference) -> bool:
    """Return True when the reference only traces an advance source order."""
    reference_type = str(reference.reference_type or "")
    flow_source_type = str(getattr(reference, "flow_source_type", "") or "")
    return reference_type in {"purchase_order", "sales_order"} or flow_source_type in {"purchase_order", "sales_order"}


def _estimated_reference_open_balance(reference: PaymentReference) -> Decimal | None:
    """Estima el saldo en libros de una factura antes de aplicar una referencia."""
    invoice = _payment_reference_document(reference)
    if invoice is None:
        return None
    receivable = not str(reference.reference_type or "").startswith("purchase_")
    party_account_id = _party_account_id(str(reference.party_id or ""), str(invoice.company), receivable=receivable)
    carrying = _document_carrying_value_in_ledger(
        company=str(invoice.company),
        document_type=str(reference.reference_type or ""),
        document_id=str(reference.reference_id or ""),
        exclude_payment_id=str(reference.payment_id or ""),
        party_account_id=party_account_id,
        ledger_id=_functional_ledger_id(str(invoice.company)),
        receivable=receivable,
        include_revaluation_adjustments=True,
    )
    if carrying is not None:
        return carrying
    open_transaction = _decimal_value(reference.outstanding_amount)
    historical_rate = _document_exchange_rate(invoice)
    if open_transaction > 0 and historical_rate > 0:
        return open_transaction * historical_rate
    base_outstanding = _decimal_value(getattr(invoice, "base_outstanding_amount", None))
    if base_outstanding > 0:
        return base_outstanding
    outstanding = _decimal_value(getattr(invoice, "outstanding_amount", None) or getattr(invoice, "grand_total", None))
    return outstanding * historical_rate


def _estimated_company_open_balance(
    references: list[PaymentReference],
    settlement_amount: Decimal,
    document_total: Decimal,
) -> Decimal:
    """Estimate the pre-allocation carrying balance in company currency.

    El saldo debe corresponder al estado ANTES de aplicar el pago actual; de lo
    contrario la diferencia cambiaria realizada y el par de revaluacion no
    realizada se calculan sobre importes ya liquidados. Se usa primero el valor
    en libros GL del documento (que incluye los pares de revaluacion no
    realizada dejados por liquidaciones parciales previas) y como respaldo la
    instantanea previa a la aplicacion por la tasa historica del documento.
    """
    invoices = [invoice for reference in references if (invoice := _payment_reference_document(reference)) is not None]
    if not invoices:
        return settlement_amount
    total = sum(
        (value for reference in references if (value := _estimated_reference_open_balance(reference)) is not None),
        Decimal("0"),
    )
    return total if total > 0 else document_total


def _functional_ledger_id(company: str) -> str | None:
    """Resolve the ledger whose currency matches the functional currency."""
    from cacao_accounting.database import Book

    entity = _company_entity(company)
    functional_currency = str(getattr(entity, "currency", None) or "")
    ledgers = (
        database.session.execute(
            select(Book).where(Book.entity == company, Book.status == "activo").order_by(Book.is_primary.desc(), Book.code)
        )
        .scalars()
        .all()
    )
    for ledger in ledgers:
        if functional_currency and str(ledger.currency or "") == functional_currency:
            return str(ledger.id)
    return str(ledgers[0].id) if ledgers else None


def _revaluation_document_net(
    *,
    company: str,
    document_type: str,
    document_id: str,
    ledger_id: str,
    party_account_id: str,
) -> Decimal:
    """Obtiene el neto GL de revaluaciones publicadas para un documento."""
    from sqlalchemy import func

    from cacao_accounting.contabilidad.exchange_revaluation_service import EXCHANGE_REVALUATION_STATUS_POSTED

    active_run_ids = (
        select(ExchangeRevaluation.id)
        .join(ExchangeRevaluationItem, ExchangeRevaluationItem.revaluation_id == ExchangeRevaluation.id)
        .where(
            ExchangeRevaluation.company == company,
            ExchangeRevaluation.status == EXCHANGE_REVALUATION_STATUS_POSTED,
            ExchangeRevaluationItem.source_document_type == document_type,
            ExchangeRevaluationItem.source_document_id == document_id,
        )
    )
    reval_row = database.session.execute(
        select(func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0)).where(
            GLEntry.company == company,
            GLEntry.ledger_id == ledger_id,
            GLEntry.account_id == party_account_id,
            GLEntry.voucher_type == "exchange_revaluation",
            GLEntry.voucher_id.in_(active_run_ids),
            GLEntry.is_cancelled.is_(False),
        )
    ).scalar_one()
    return _decimal_value(reval_row)


def _prior_payment_document_net(
    *,
    document_type: str,
    document_id: str,
    company: str,
    exclude_payment_id: str,
    voucher_net: Any,
    as_of_date: date | None = None,
) -> Decimal:
    """Prorratea el neto de pagos previos entre sus documentos aplicados.

    Con ``as_of_date`` solo considera pagos contabilizados hasta el corte, para
    que una revalorizacion historica no mezcle liquidaciones posteriores.
    """
    from sqlalchemy import func

    consulta = (
        select(PaymentReference.payment_id, PaymentReference.allocated_amount)
        .join(PaymentEntry, PaymentEntry.id == PaymentReference.payment_id)
        .join(
            DocumentRelation,
            (DocumentRelation.target_item_id == PaymentReference.id)
            & (DocumentRelation.target_type == "payment_entry")
            & (DocumentRelation.target_id == PaymentEntry.id)
            & (DocumentRelation.source_type == document_type)
            & (DocumentRelation.source_id == document_id),
        )
        .where(
            PaymentReference.reference_type == document_type,
            PaymentReference.reference_id == document_id,
            PaymentReference.company == company,
            PaymentReference.payment_id != exclude_payment_id,
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == company),
            _payment_relation_active_at_cutoff(as_of_date),
        )
    )
    if as_of_date is not None:
        consulta = consulta.where(PaymentEntry.posting_date <= as_of_date)
    if as_of_date is None:
        consulta = consulta.where(PaymentEntry.docstatus == 1)
    else:
        # #2333: una anulación posterior al corte no debe borrar el pago del
        # histórico; se usa la marca temporal disponible como reconstrucción.
        corte = _cutoff_timestamp(as_of_date)
        consulta = consulta.where(
            or_(
                PaymentEntry.docstatus == 1,
                and_(PaymentEntry.docstatus == 2, PaymentEntry.modified >= corte),
            )
        )
    prior_references = database.session.execute(consulta).all()
    if not prior_references:
        return Decimal("0")
    allocated_by_payment = {str(payment_id): Decimal("0") for payment_id, _ in prior_references}
    totals = database.session.execute(
        select(PaymentReference.payment_id, func.coalesce(func.sum(PaymentReference.allocated_amount), 0))
        .where(PaymentReference.payment_id.in_(list(allocated_by_payment)))
        .group_by(PaymentReference.payment_id)
    ).all()
    payment_totals = {str(row_payment_id): _decimal_value(total) for row_payment_id, total in totals}
    document_allocations: dict[str, Decimal] = {}
    for payment_id, allocated in prior_references:
        key = str(payment_id)
        document_allocations[key] = document_allocations.get(key, Decimal("0")) + _decimal_value(allocated)
    payment_entries_net = voucher_net("payment_entry", list(allocated_by_payment))
    payments_net = Decimal("0")
    for payment_id, document_allocated in document_allocations.items():
        payment_total = payment_totals.get(payment_id, Decimal("0"))
        if payment_total > 0:
            payments_net += payment_entries_net * (document_allocated / payment_total)
    return payments_net


def _cutoff_timestamp(as_of_date: date) -> datetime:
    """Primer instante posterior al corte para distinguir bajas posteriores."""
    return datetime.combine(as_of_date + timedelta(days=1), time.min)


def _payment_relation_active_at_cutoff(as_of_date: date | None) -> Any:
    """Exige una relación existente y vigente al corte solicitado."""
    if as_of_date is None:
        return DocumentRelation.status == "active"
    cutoff_start = _cutoff_timestamp(as_of_date)
    return and_(
        DocumentRelation.created < cutoff_start,
        or_(
            DocumentRelation.status == "active",
            and_(DocumentRelation.status == "reverted", DocumentRelation.reversed_at >= cutoff_start),
            and_(DocumentRelation.status == "cancelled", DocumentRelation.cancelled_at >= cutoff_start),
        ),
    )


def _document_carrying_value_in_ledger(
    *,
    company: str,
    document_type: str,
    document_id: str,
    exclude_payment_id: str,
    party_account_id: str | None,
    ledger_id: str | None,
    receivable: bool,
    include_revaluation_adjustments: bool = False,
    as_of_date: date | None = None,
) -> Decimal | None:
    """Valor en libros previo a la aplicacion de un documento en un libro.

    Suma las entradas GL del comprobante del documento y, prorrateadas por su
    asignacion, las entradas GL de pagos anteriores que aplicaron contra el
    mismo documento en la cuenta control del tercero. El resultado incluye los
    pares de revaluacion no realizada acumulados, de forma que la siguiente
    liquidacion parcial libere exactamente el valor en libros vigente.

    ``include_revaluation_adjustments`` incorpora los ajustes activos de las
    corridas de revalorizacion cambiaria sobre el documento; el servicio de
    revalorizacion debe excluirlos porque los suma por su cuenta.
    """
    from sqlalchemy import func

    if not party_account_id or not ledger_id:
        return None
    if not company or not document_type or not document_id:
        return None

    def _net(entries_net: Decimal) -> Decimal:
        """Normalize a signed GL net to a positive carrying magnitude."""
        return entries_net if receivable else -entries_net

    def _voucher_net(voucher_type: str, voucher_ids: list[str]) -> Decimal:
        if not voucher_ids:
            return Decimal("0")
        condiciones = [
            GLEntry.company == company,
            GLEntry.ledger_id == ledger_id,
            GLEntry.account_id == party_account_id,
            GLEntry.voucher_type == voucher_type,
            GLEntry.voucher_id.in_(voucher_ids),
            GLEntry.is_reversal.is_(False),
        ]
        if as_of_date is None:
            condiciones.append(GLEntry.is_cancelled.is_(False))
        else:
            # #2333: una baja posterior al corte no elimina la evidencia del
            # histórico; se reconstruye con la marca temporal disponible.
            condiciones.append(GLEntry.posting_date <= as_of_date)
            condiciones.append(or_(GLEntry.is_cancelled.is_(False), GLEntry.modified >= _cutoff_timestamp(as_of_date)))
        row = database.session.execute(
            select(func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0)).where(*condiciones)
        ).scalar_one()
        return _decimal_value(row)

    document_net = _voucher_net(document_type, [document_id])
    # #1161: las notas de crédito/débito relacionadas reducen el saldo abierto
    # del documento, así que su GL debe formar parte del mismo valor contable.
    document_net += _related_note_document_net(
        company=company,
        document_type=document_type,
        document_id=document_id,
        ledger_id=ledger_id,
        party_account_id=party_account_id,
        as_of_date=as_of_date,
    )
    if include_revaluation_adjustments:
        document_net += _revaluation_document_net(
            company=company,
            document_type=document_type,
            document_id=document_id,
            ledger_id=ledger_id,
            party_account_id=party_account_id,
        )
    payments_net = _prior_payment_document_net(
        document_type=document_type,
        document_id=document_id,
        company=company,
        exclude_payment_id=exclude_payment_id,
        voucher_net=_voucher_net,
        as_of_date=as_of_date,
    )
    has_gl = document_net != 0 or payments_net != 0
    if not has_gl:
        return None
    return (_net(document_net + payments_net)).quantize(Decimal("0.0001"))


def _related_note_document_net(
    *,
    company: str,
    document_type: str,
    document_id: str,
    ledger_id: str,
    party_account_id: str,
    as_of_date: date | None = None,
) -> Decimal:
    """GL neto de las notas de crédito/débito relacionadas con el documento.

    El saldo abierto de una factura ya descuenta las notas aplicadas; el valor
    contable anterior debe incluir sus asientos para no generar una diferencia
    cambiaria ficticia (#1161).
    """
    from sqlalchemy import func

    note_types_by_source = {
        "sales_invoice": ("sales_credit_note", "sales_debit_note", "sales_return"),
        "purchase_invoice": ("purchase_credit_note", "purchase_debit_note"),
    }
    note_types = note_types_by_source.get(document_type, ())
    if not note_types:
        return Decimal("0")
    # #2391: una nota revertida después del corte seguía aplicada al corte.
    relation_condition = (
        _payment_relation_active_at_cutoff(as_of_date) if as_of_date is not None else DocumentRelation.status == "active"
    )
    relations = database.session.execute(
        select(DocumentRelation.target_type, DocumentRelation.target_id).where(
            DocumentRelation.source_type == document_type,
            DocumentRelation.source_id == document_id,
            DocumentRelation.relation_type == "invoice_reversal",
            relation_condition,
            DocumentRelation.target_type.in_(note_types),
        )
    ).all()
    total = Decimal("0")
    for note_type in note_types:
        note_ids = [str(target_id) for target_type, target_id in relations if target_type == note_type and target_id]
        if not note_ids:
            continue
        conditions = [
            GLEntry.company == company,
            GLEntry.ledger_id == ledger_id,
            GLEntry.account_id == party_account_id,
            GLEntry.voucher_type == note_type,
            GLEntry.voucher_id.in_(note_ids),
            GLEntry.is_reversal.is_(False),
        ]
        if as_of_date is None:
            conditions.append(GLEntry.is_cancelled.is_(False))
        else:
            # #2391: una nota cancelada después del corte conserva su evidencia
            # histórica; la baja anterior al corte la excluye.
            conditions.append(GLEntry.posting_date <= as_of_date)
            conditions.append(or_(GLEntry.is_cancelled.is_(False), GLEntry.modified >= _cutoff_timestamp(as_of_date)))
        query = select(func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0)).where(*conditions)
        total += _decimal_value(database.session.execute(query).scalar_one())
    return total


def _settlement_exchange_rate(
    *,
    document: PaymentEntry,
    company_amount: Decimal,
    transaction_amount: Decimal,
) -> Decimal:
    """Resolve the effective settlement rate used by the cash movement."""
    if transaction_amount > 0 and company_amount > 0:
        return (company_amount / transaction_amount).quantize(Decimal("0.000000001"))
    return _document_exchange_rate(document)


def _payment_cash_account(document: PaymentEntry) -> str | None:
    """Resolve the cash or bank GL account referenced by the payment."""
    explicit_account = document.paid_from_account_id or document.paid_to_account_id
    if explicit_account:
        return str(explicit_account)
    if document.bank_account_id:
        bank_account = database.session.get(BankAccount, document.bank_account_id)
        if bank_account and bank_account.gl_account_id:
            return str(bank_account.gl_account_id)
    return None


def _item_context_from_purchase_receipt_item(item: PurchaseReceiptItem, item_category: str | None = None) -> ItemContext:
    """Convert a purchase receipt line into an item context."""
    return ItemContext(
        line_id=item.id,
        item_id=item.item_code,
        description=getattr(item, "item_name", None) or item.item_code,
        quantity=_decimal_value(item.qty),
        unit_price=_decimal_value(item.rate),
        gross_amount=_line_amount(item),
        net_amount=_line_amount(item),
        item_category=item_category,
        uom=item.uom or "unit",
        warehouse_id=item.warehouse,
    )


def _item_context_from_purchase_invoice_item(item: PurchaseInvoiceItem, item_category: str | None = None) -> ItemContext:
    """Convert a purchase invoice line into an item context."""
    return ItemContext(
        line_id=item.id,
        item_id=item.item_code,
        description=getattr(item, "item_name", None) or item.item_code,
        quantity=_decimal_value(item.qty),
        unit_price=_decimal_value(item.rate),
        gross_amount=_line_amount(item),
        net_amount=_line_amount(item),
        item_category=item_category,
        uom=item.uom or "unit",
        warehouse_id=item.warehouse,
    )


def _item_context_from_sales_invoice_item(item: SalesInvoiceItem, item_category: str | None = None) -> ItemContext:
    """Convert a sales invoice line into an item context."""
    return ItemContext(
        line_id=item.id,
        item_id=item.item_code,
        description=getattr(item, "item_name", None) or item.item_code,
        quantity=_decimal_value(item.qty),
        unit_price=_decimal_value(item.rate),
        gross_amount=_line_amount(item),
        discount_amount=_decimal_value(getattr(item, "discount_amount", None)),
        net_amount=_line_amount(item),
        item_category=item_category,
        uom=item.uom or "unit",
        warehouse_id=item.warehouse,
    )


def _item_account_id(item_code: str | None, company: str, account_type: str) -> str | None:
    """Resolve an item account using item mappings and company defaults."""
    if item_code:
        mapping = (
            database.session.execute(select(ItemAccount).filter_by(item_code=item_code, company=company)).scalars().first()
        )
        if mapping is not None:
            value = {
                "income": mapping.income_account_id,
                "expense": mapping.expense_account_id,
                "bridge": getattr(_company_defaults(company), "bridge_account_id", None),
            }.get(account_type)
            if value:
                return value
    defaults = _company_defaults(company)
    if defaults is None:
        return None
    return {
        "income": defaults.default_income,
        "expense": defaults.default_expense,
        "bridge": defaults.bridge_account_id,
    }.get(account_type)


def _item_account_for_line(line: Any, company: str, account_type: str) -> str | None:
    """Resolve an account using the explicit line field first and mappings second."""
    explicit_value = getattr(line, f"{account_type}_account_id", None)
    if explicit_value:
        return str(explicit_value)
    return _item_account_id(getattr(line, "item_code", None), company, account_type)


def _party_account_id(party_id: str | None, company: str, *, receivable: bool) -> str | None:
    """Resolve a third-party control account."""
    account_id = None
    if party_id:
        mapping = (
            database.session.execute(select(PartyAccount).filter_by(party_id=party_id, company=company)).scalars().first()
        )
        if mapping is not None:
            account_id = mapping.receivable_account_id if receivable else mapping.payable_account_id
    defaults = _company_defaults(company)
    if not account_id and defaults is not None:
        account_id = defaults.default_receivable if receivable else defaults.default_payable
    expected_type = "receivable" if receivable else "payable"
    try:
        account = validate_party_control_account(company, account_id, expected_type)
    except ValueError as exc:
        raise CalculationContextBuilderError(str(exc)) from exc
    return account.id if account is not None else None


def _company_defaults(company: str) -> CompanyDefaultAccount | None:
    """Return the company default account configuration."""
    return database.session.execute(select(CompanyDefaultAccount).filter_by(company=company)).scalars().first()


def _company_entity(company: str) -> Entity | None:
    """Resolve an entity by the company code used on transactions."""
    return database.session.execute(select(Entity).filter_by(code=company)).scalars().first()


def _company_country(company: str) -> str | None:
    """Resolve the normalized country configured for the company."""
    entity = _company_entity(company)
    value = getattr(entity, "country", None)
    normalized = str(value).strip().upper() if value else ""
    return normalized or None


def _document_currency(document: Any, company: str) -> str:
    """Resolve the transaction currency for the document."""
    entity = _company_entity(company)
    return str(
        getattr(document, "transaction_currency", None)
        or getattr(document, "currency", None)
        or getattr(entity, "currency", None)
        or "NIO"
    )


def _company_currency(document: Any, company: str) -> str:
    """Resolve the functional currency for the company/document."""
    entity = _company_entity(company)
    return str(
        getattr(document, "base_currency", None) or getattr(entity, "currency", None) or _document_currency(document, company)
    )


def _document_exchange_rate(document: Any) -> Decimal:
    """Resolve the document exchange rate."""
    return _decimal_value(getattr(document, "exchange_rate", None) or Decimal("1"))


def _line_amount(line: Any) -> Decimal:
    """Resolve a transactional line amount."""
    raw_amount = getattr(line, "amount", None)
    if raw_amount is not None:
        return _decimal_value(raw_amount)
    return _decimal_value(getattr(line, "qty", None)) * _decimal_value(getattr(line, "rate", None))


def _require_company(company: str | None) -> str:
    """Require a company code in the document."""
    if not company:
        raise CalculationContextBuilderError(_("El documento no tiene compañía configurada."))
    return str(company)


def _require_account_id(account_id: str | None, message: str) -> str:
    """Require an account identifier and validate it exists."""
    if not account_id:
        raise CalculationContextBuilderError(message)
    if database.session.get(Accounts, account_id) is None:
        raise CalculationContextBuilderError(_("La cuenta contable configurada no existe."))
    return str(account_id)


def _is_purchase_credit_note(document: PurchaseInvoice) -> bool:
    """Return whether the purchase invoice behaves as a credit note."""
    return bool(getattr(document, "is_return", False) or getattr(document, "document_type", "") == "purchase_credit_note")


def _is_sales_credit_note(document: SalesInvoice) -> bool:
    """Return whether the sales invoice behaves as a credit note."""
    return bool(getattr(document, "is_return", False) or getattr(document, "document_type", "") == "sales_credit_note")


def _decimal_value(value: Any) -> Decimal:
    """Convert any numeric-like value into Decimal."""
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError) as exc:
        raise CalculationContextBuilderError(_("Valor numérico inválido en el documento.")) from exc


def _event_label(event_type: str) -> str:
    """Return a human readable label for account line descriptions."""
    labels = {
        "purchase_receipt_confirmed": _("Recepción de compra"),
    }
    return labels.get(event_type, event_type)
