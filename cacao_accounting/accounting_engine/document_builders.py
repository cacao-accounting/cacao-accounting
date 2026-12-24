# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Builders that convert operational documents into calculation contexts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, cast

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError

from cacao_accounting.accounting_engine.common.context import (
    AccountingReferences,
    CalculationContext,
    ItemContext,
    TreasuryAccountLineContext,
    TaxRuleContext,
)
from cacao_accounting.accounting_engine.common.fiscal import affects_inventory_from_treatment
from cacao_accounting.accounting_engine.landed_cost.engine import LandedCostEngine
from cacao_accounting.database import (
    Accounts,
    BankAccount,
    Book,
    CompanyDefaultAccount,
    Entity,
    ExchangeRevaluation,
    ExchangeRevaluationItem,
    GLEntry,
    DocumentRelation,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostChargeTarget,
    ImportLandedCostItem,
    Item,
    ItemAccount,
    PartyAccount,
    PaymentEntry,
    PaymentReference,
    LandedCostAllocation,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockValuationLayer,
    SalesInvoice,
    SalesInvoiceItem,
    TAX_TYPES,
    Tax,
    database,
)
from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_amount_exceeds, quantize_currency_amount
from cacao_accounting.numbers import money_quantum, quantize_exchange_rate, quantize_money
from cacao_accounting.document_flow.service import compute_payment_unallocated_amount
from cacao_accounting.warehouse_accounting import inventory_account_id_for_document_line, warehouse_inventory_account_id
from cacao_accounting.tax_pricing_service import TaxCalculationResult
from cacao_accounting.tax_rule_service import resolve_item_category_ids

from cacao_accounting.i18n import _
from cacao_accounting.party_control_accounts import validate_party_control_account

_MISSING_LANDED_COST_CLEARING_ACCOUNT = (
    "Falta la cuenta puente de costos de importación pendientes de facturar configurada para la compañía."
)

FALTA_LA_CUENTA_DE_INVENTARIO_PARA_UNA_LINEA_DE_ = "Falta la cuenta de inventario para una línea de recepción de compra."
LA_COMPANIA_REQUIERE_UNA_MONEDA_FUNCIONAL_CONFIG = "La compañía requiere una moneda funcional configurada."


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


def build_calculation_context(
    document: Any,
    *,
    include_snapshot: bool = True,
    functional_currency: str | None = None,
) -> CalculationContext | None:
    """Build a calculation context for a supported transactional document.

    ``include_snapshot=False`` resuelve la configuración vigente; la persistencia
    lo usa para no reutilizar el snapshot que está siendo reemplazado.
    """
    if isinstance(document, PurchaseReceipt):
        return _build_purchase_receipt_context(document, include_snapshot=include_snapshot)
    if isinstance(document, PurchaseInvoice):
        return _build_purchase_invoice_context(document, include_snapshot=include_snapshot)
    if isinstance(document, SalesInvoice):
        return _build_sales_invoice_context(document, include_snapshot=include_snapshot)
    if isinstance(document, PaymentEntry):
        return _build_payment_context(
            document,
            include_snapshot=include_snapshot,
            functional_currency=functional_currency,
        )
    if isinstance(document, ImportLandedCost):
        return _build_import_landed_cost_context(document, include_snapshot=include_snapshot)
    return None


def _build_payment_transfer_context(
    document: PaymentEntry,
    *,
    functional_currency: str | None = None,
) -> CalculationContext:
    """Resolve both bank legs and their rates for one functional currency."""
    company = _require_company(document.company)
    source_bank, target_bank = _load_payment_transfer_accounts(document, company)
    posting_date = _payment_transfer_posting_date(document)
    source_currency, target_currency, book_currency, source_rate, target_rate = _payment_transfer_currency_rates(
        source_bank,
        target_bank,
        document,
        posting_date,
        functional_currency,
    )
    source_amount = _decimal_value(document.paid_amount)
    target_amount = _decimal_value(document.received_amount or document.paid_amount)
    defaults = _company_defaults(company)
    return CalculationContext(
        company_id=company,
        document_type="payment_entry",
        event_type="internal_transfer_confirmed",
        transaction_direction="treasury",
        transaction_date=posting_date,
        posting_date=posting_date,
        party_type="treasury",
        party_id="",
        currency=source_currency,
        company_currency=book_currency,
        exchange_rate=source_rate,
        rounding_policy={"precision": _currency_decimals_for_context(book_currency)},
        treasury_lines=[
            TreasuryAccountLineContext(
                account_id=str(source_bank.gl_account_id),
                amount=source_amount,
                currency=source_currency,
                exchange_rate=source_rate,
                side="credit",
                description=_("Transferencia interna salida"),
                bank_account_id=str(source_bank.id),
            ),
            TreasuryAccountLineContext(
                account_id=str(target_bank.gl_account_id),
                amount=target_amount,
                currency=target_currency,
                exchange_rate=target_rate,
                side="debit",
                description=_("Transferencia interna entrada"),
                bank_account_id=str(target_bank.id),
            ),
        ],
        references=AccountingReferences(
            custom_references={
                "exchange_gain_account_id": getattr(defaults, "exchange_gain_account_id", None),
                "exchange_loss_account_id": getattr(defaults, "exchange_loss_account_id", None),
            }
        ),
    )


def _build_payment_bank_note_context(
    document: PaymentEntry,
    *,
    functional_currency: str | None = None,
) -> CalculationContext:
    """Build one canonical treasury context for a bank debit or credit note."""
    company = _require_company(document.company)
    payment_type = str(document.payment_type or "").lower()
    bank_account, bank_gl, offset_account, offset_id = _payment_bank_note_accounts(document, company, payment_type)
    posting_date = _payment_transfer_posting_date(document)
    currency = _document_currency(document, company)
    if not bank_account.currency or bank_account.currency != currency:
        raise CalculationContextBuilderError(_("La moneda de la nota debe coincidir con la moneda de la cuenta bancaria."))
    amount = _decimal_value(document.paid_amount if payment_type == "debit_note" else document.received_amount)
    if amount <= 0:
        raise CalculationContextBuilderError(_("El monto de la nota bancaria debe ser mayor que cero."))

    book_currency = functional_currency or _company_currency(document, company)
    source_rate = _resolve_treasury_rate(currency, book_currency, posting_date)
    offset_currency = str(offset_account.currency) if payment_type == "debit_note" and offset_account.currency else currency
    offset_rate = _resolve_treasury_rate(offset_currency, book_currency, posting_date)
    offset_amount = amount
    pre_quantization_bound = Decimal("0")
    if payment_type == "debit_note":
        offset_decimals = _currency_decimals_for_context(offset_currency)
        offset_amount = quantize_money(amount * source_rate / offset_rate, offset_decimals)
        pre_quantization_bound = money_quantum(offset_decimals) * offset_rate / Decimal("2")
        # El documento destino puede necesitar un importe exacto (p. ej. la
        # reposición documental de caja chica); la diferencia por cuantización
        # de la pata bancaria se resuelve como línea de redondeo.
        intended_offset = getattr(document, "_treasury_offset_amount", None)
        if intended_offset is not None:
            intended_amount = quantize_money(Decimal(str(intended_offset)), offset_decimals)
            pre_quantization_bound += abs(offset_amount - intended_amount)
            offset_amount = intended_amount

    defaults = _company_defaults(company)
    bank_line = TreasuryAccountLineContext(
        account_id=str(bank_gl.id),
        amount=amount,
        currency=currency,
        exchange_rate=source_rate,
        side="credit" if payment_type == "debit_note" else "debit",
        description=_("Nota de débito bancaria") if payment_type == "debit_note" else _("Depósito bancario"),
        bank_account_id=str(bank_account.id),
    )
    offset_line = TreasuryAccountLineContext(
        account_id=offset_id,
        amount=offset_amount,
        currency=offset_currency,
        exchange_rate=offset_rate,
        side="debit" if payment_type == "debit_note" else "credit",
        description=_("Nota de débito bancaria") if payment_type == "debit_note" else _("Nota de crédito bancaria"),
    )
    lines = [offset_line, bank_line] if payment_type == "debit_note" else [bank_line, offset_line]
    return CalculationContext(
        company_id=company,
        document_type="payment_entry",
        event_type=f"bank_{payment_type}_confirmed",
        transaction_direction="treasury",
        transaction_date=posting_date,
        posting_date=posting_date,
        party_type="treasury",
        party_id="",
        currency=currency,
        company_currency=book_currency,
        exchange_rate=source_rate,
        rounding_policy={"precision": _currency_decimals_for_context(book_currency)},
        references=AccountingReferences(
            custom_references={
                "default_rounding_account_id": getattr(defaults, "default_rounding_account_id", None),
                "treasury_pre_quantization_bound": str(pre_quantization_bound),
            }
        ),
        treasury_lines=lines,
    )


def _payment_bank_note_accounts(
    document: PaymentEntry,
    company: str,
    payment_type: str,
) -> tuple[BankAccount, Accounts, Accounts, str]:
    """Resolve and revalidate the bank and counterpart accounts for a note."""
    bank_account = database.session.get(BankAccount, document.bank_account_id) if document.bank_account_id else None
    bank_gl = (
        database.session.get(Accounts, bank_account.gl_account_id) if bank_account and bank_account.gl_account_id else None
    )
    defaults = _company_defaults(company)
    if payment_type == "debit_note":
        offset_id = document.paid_to_account_id or getattr(defaults, "default_expense", None)
    else:
        offset_id = document.paid_from_account_id or getattr(defaults, "default_income", None)
    offset_account = database.session.get(Accounts, offset_id) if offset_id else None
    if (
        bank_account is None
        or bank_account.company != company
        or not bank_account.is_active
        or bank_gl is None
        or bank_gl.entity != company
    ):
        raise CalculationContextBuilderError(_("La cuenta bancaria de la nota no es válida para la compañía."))
    if not bank_gl.active or not bank_gl.enabled or bank_gl.group:
        raise CalculationContextBuilderError(_("La cuenta GL del pago debe estar activa, habilitada y ser una cuenta hoja."))
    if offset_account is None or offset_account.entity != company:
        raise CalculationContextBuilderError(_("La cuenta contable debe pertenecer a la compañía del documento."))
    if not offset_account.active or not offset_account.enabled or offset_account.group:
        raise CalculationContextBuilderError(_("La cuenta contable debe estar activa, habilitada y ser una cuenta hoja."))
    return bank_account, bank_gl, offset_account, str(offset_account.id)


def _resolve_treasury_rate(source_currency: str, book_currency: str, posting_date: date) -> Decimal:
    """Resolve the canonical rate from one treasury currency to a book."""
    from cacao_accounting.document_flow.currency_resolver import CurrencyResolverError, resolve_conversion_rate

    try:
        return resolve_conversion_rate(source_currency, book_currency, posting_date)
    except CurrencyResolverError as exc:
        raise CalculationContextBuilderError(str(exc)) from exc


def _load_payment_transfer_accounts(document: PaymentEntry, company: str) -> tuple[BankAccount, BankAccount]:
    """Load and validate the two company-owned transfer accounts."""
    source_bank = database.session.get(BankAccount, document.bank_account_id) if document.bank_account_id else None
    target_bank = (
        database.session.get(BankAccount, document.target_bank_account_id) if document.target_bank_account_id else None
    )
    if not source_bank or not target_bank or source_bank.company != company or target_bank.company != company:
        raise CalculationContextBuilderError(_("La transferencia interna requiere cuentas bancarias válidas."))
    if (
        not source_bank.is_active
        or not target_bank.is_active
        or not source_bank.gl_account_id
        or not target_bank.gl_account_id
    ):
        raise CalculationContextBuilderError(_("La transferencia requiere dos cuentas bancarias activas y configuradas."))
    if document.paid_from_account_id and document.paid_from_account_id != source_bank.gl_account_id:
        raise CalculationContextBuilderError(_("La cuenta contable de origen no coincide con la cuenta bancaria."))
    if document.paid_to_account_id and document.paid_to_account_id != target_bank.gl_account_id:
        raise CalculationContextBuilderError(_("La cuenta contable de destino no coincide con la cuenta bancaria."))
    return source_bank, target_bank


def _payment_transfer_posting_date(document: PaymentEntry) -> date:
    """Require the transfer's actual posting date before resolving rates."""
    posting_date = document.posting_date
    if not isinstance(posting_date, date):
        raise CalculationContextBuilderError(_("La transferencia requiere una fecha de contabilización válida."))
    return posting_date


def _payment_transfer_currency_rates(
    source_bank: BankAccount,
    target_bank: BankAccount,
    document: PaymentEntry,
    posting_date: date,
    functional_currency: str | None,
) -> tuple[str, str, str, Decimal, Decimal]:
    """Resolve each bank currency against the destination book currency."""
    from cacao_accounting.document_flow.currency_resolver import CurrencyResolverError, resolve_conversion_rate

    source_currency = str(source_bank.currency or "")
    target_currency = str(target_bank.currency or "")
    if not source_currency or not target_currency:
        raise CalculationContextBuilderError(_("Ambas cuentas bancarias deben tener moneda configurada."))
    company = _require_company(document.company)
    book_currency = functional_currency or _company_currency(document, company)
    try:
        source_rate = resolve_conversion_rate(source_currency, book_currency, posting_date)
        target_rate = resolve_conversion_rate(target_currency, book_currency, posting_date)
    except CurrencyResolverError as exc:
        raise CalculationContextBuilderError(str(exc)) from exc
    return source_currency, target_currency, book_currency, source_rate, target_rate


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
        _(FALTA_LA_CUENTA_DE_INVENTARIO_PARA_UNA_LINEA_DE_),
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
    return_expense_account_id: str | None = None,
) -> list[AccountLineSpec]:
    """Build bridge and unrecovered-freight lines for a receipt item."""
    allocated_receipt_amount, allocated_invoice_amount = allocation
    has_allocation = allocated_receipt_amount > 0 or allocated_invoice_amount > 0
    bridge_amount = amount - allocated_receipt_amount if has_allocation else amount - reclassified_amount
    expense_amount = Decimal("0")
    if document.is_return:
        commercial_amount = min(_return_commercial_value(document, item), amount)
        if commercial_amount > 0 and commercial_amount < amount:
            bridge_amount = commercial_amount
            expense_amount = amount - commercial_amount
    lines: list[AccountLineSpec] = []
    description = getattr(item, "item_name", None) or item.item_code
    if bridge_amount > 0:
        lines.append(
            AccountLineSpec(
                account_id=bridge_account_id,
                amount=bridge_amount,
                side=bridge_side,
                description=f"{description} - {_('Cuenta puente compras')}",
                party_id=document.supplier_id,
            )
        )
    if expense_amount > 0:
        if not return_expense_account_id:
            raise CalculationContextBuilderError(_("Falta la cuenta de gasto del flete no recuperado para la devolución."))
        lines.append(
            AccountLineSpec(
                account_id=return_expense_account_id,
                amount=expense_amount,
                side="debit",
                description=f"{description} - {_('Flete no recuperado')}",
                party_id=document.supplier_id,
            )
        )
    return lines


def _return_freight_expense_account(document: PurchaseReceipt, company: str) -> str | None:
    """Cuenta de gasto del ítem de servicio asociado a la factura de flete."""
    landed_cost_id = getattr(document, "import_landed_cost_id", None)
    source = database.session.get(PurchaseReceipt, document.reversal_of) if document.reversal_of else None
    landed_cost_id = landed_cost_id or (getattr(source, "import_landed_cost_id", None) if source else None)
    if not landed_cost_id:
        return None
    charge_ids = select(ImportLandedCostCharge.id).where(ImportLandedCostCharge.import_landed_cost_id == landed_cost_id)
    service_item_code = database.session.execute(
        select(PurchaseInvoiceItem.item_code)
        .where(
            PurchaseInvoiceItem.import_landed_cost_charge_id.in_(charge_ids),
            PurchaseInvoiceItem.is_superseded.is_(False),
        )
        .limit(1)
    ).scalar_one_or_none()
    if not service_item_code:
        return None
    return _item_account_id(str(service_item_code), company, "expense")


def _return_commercial_value(document: PurchaseReceipt, item: PurchaseReceiptItem) -> Decimal:
    """Valor comercial de la línea devuelta según su factura de compra."""
    from sqlalchemy import func

    source = database.session.get(PurchaseReceipt, document.reversal_of) if document.reversal_of else None
    if source is None:
        return Decimal("0")
    invoice_ids = set(
        database.session.execute(
            select(PurchaseInvoice.id).where(
                PurchaseInvoice.purchase_receipt_id == source.id,
                PurchaseInvoice.docstatus == 1,
            )
        ).scalars()
    )
    if not invoice_ids:
        return Decimal("0")
    total_amount, total_qty = database.session.execute(
        select(
            func.coalesce(func.sum(PurchaseInvoiceItem.amount), 0),
            func.coalesce(func.sum(PurchaseInvoiceItem.qty_in_base_uom), 0),
        ).where(
            PurchaseInvoiceItem.purchase_invoice_id.in_(invoice_ids),
            PurchaseInvoiceItem.item_code == item.item_code,
            PurchaseInvoiceItem.is_superseded.is_(False),
        )
    ).one()
    qty = _decimal_value(total_qty)
    if qty <= 0:
        return Decimal("0")
    returned_qty = _decimal_value(getattr(item, "qty_in_base_uom", None) or item.qty)
    return (_decimal_value(total_amount) / qty) * returned_qty


def _build_purchase_receipt_context(document: PurchaseReceipt, *, include_snapshot: bool = True) -> CalculationContext:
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
        account_lines.extend(
            _receipt_bridge_line(
                document,
                item,
                amount,
                allocation,
                reclassified_amount,
                bridge_account_id,
                bridge_side,
                return_expense_account_id=(_return_freight_expense_account(document, company) if document.is_return else None),
            )
        )
        item_contexts.append(_item_context_from_purchase_receipt_item(item, item_categories.get(str(item.item_code))))
    preallocated_costs, landed_cost_total = _receipt_landed_cost_costs(document, items)
    if landed_cost_total > 0:
        pending_account = _validated_landed_cost_pending_account(defaults, company)
        receipt_items_by_id = {str(item.id): item for item in items}
        for landed_cost_allocation in preallocated_costs:
            item = receipt_items_by_id[str(landed_cost_allocation["item_line_id"])]
            account_lines.append(
                _receipt_inventory_line(document, item, company, Decimal(str(landed_cost_allocation["amount"])), "debit")
            )
        account_lines.append(
            AccountLineSpec(
                account_id=str(pending_account.id),
                amount=landed_cost_total,
                side="credit",
                description=_("Costos de importación pendientes de facturar"),
            )
        )
    tax_rules = _document_tax_rules(
        document, items, company=company, applies_to="purchase", event_type=event_type, include_snapshot=include_snapshot
    )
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
        rounding_policy={"precision": _currency_decimals_for_context(_document_currency(document, company))},
        items=item_contexts,
        tax_rules=tax_rules,
        references=_build_references(
            company=company,
            party_id=document.supplier_id,
            direction="purchase",
            account_lines=account_lines,
            custom_references={"preallocated_landed_cost_allocations": preallocated_costs},
        ),
    )


def _validated_landed_cost_pending_account(defaults: CompanyDefaultAccount | None, company: str) -> Accounts:
    """Require an active bridge leaf for incurred but unbilled import costs."""
    account_id = getattr(defaults, "landed_cost_pending_account_id", None)
    account = database.session.get(Accounts, account_id) if account_id else None
    if account is None or account.entity != company:
        raise CalculationContextBuilderError(_(_MISSING_LANDED_COST_CLEARING_ACCOUNT))
    if not account.active or not account.enabled or account.group or account.account_type != "bridge":
        raise CalculationContextBuilderError(
            _("La cuenta de costos de importación pendientes debe ser una cuenta puente activa y de detalle.")
        )
    return account


def _receipt_landed_cost_costs(
    document: PurchaseReceipt,
    receipt_items: list[PurchaseReceiptItem],
) -> tuple[list[dict[str, Any]], Decimal]:
    """Resolve the exact part of each confirmed shipment charge received now."""
    landed_cost_id = getattr(document, "import_landed_cost_id", None)
    if not landed_cost_id:
        return [], Decimal("0")
    landed_cost = database.session.get(ImportLandedCost, landed_cost_id)
    if (
        landed_cost is None
        or landed_cost.docstatus != 1
        or landed_cost.purchase_order_id != document.purchase_order_id
        or landed_cost.company != document.company
        or landed_cost.supplier_id != document.supplier_id
        or landed_cost.transaction_currency != document.transaction_currency
    ):
        raise CalculationContextBuilderError(_("La recepción no coincide con el expediente aprobado de importación."))

    landed_items = list(
        database.session.execute(select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed_cost.id)).scalars().all()
    )
    charges = list(
        database.session.execute(select(ImportLandedCostCharge).filter_by(import_landed_cost_id=landed_cost.id))
        .scalars()
        .all()
    )
    charges = [charge for charge in charges if _landed_cost_charge_is_capitalizable(charge)]
    if not landed_items or not charges:
        return [], Decimal("0")
    shipment_relations = list(
        database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.source_id == landed_cost.purchase_order_id,
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == landed_cost.id,
                DocumentRelation.status == "active",
            )
        )
        .scalars()
        .all()
    )
    current_relations = list(
        database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "import_landed_cost",
                DocumentRelation.source_id == landed_cost.id,
                DocumentRelation.target_type == "purchase_receipt",
                DocumentRelation.target_id == document.id,
                DocumentRelation.status == "active",
            )
        )
        .scalars()
        .all()
    )
    previous_receipt_ids = (
        database.session.execute(
            select(PurchaseReceipt.id).where(
                or_(
                    PurchaseReceipt.import_landed_cost_id == landed_cost.id,
                    PurchaseReceipt.id.in_(
                        select(DocumentRelation.target_id).where(
                            DocumentRelation.source_type == "import_landed_cost",
                            DocumentRelation.source_id == landed_cost.id,
                            DocumentRelation.target_type == "purchase_receipt",
                            DocumentRelation.status == "active",
                        )
                    ),
                ),
                PurchaseReceipt.docstatus == 1,
                PurchaseReceipt.is_return.is_(False),
                PurchaseReceipt.id != document.id,
            )
        )
        .scalars()
        .all()
    )
    previous_relations = []
    if previous_receipt_ids:
        previous_relations = list(
            database.session.execute(
                select(DocumentRelation).where(
                    DocumentRelation.source_type == "import_landed_cost",
                    DocumentRelation.source_id == landed_cost.id,
                    DocumentRelation.target_type == "purchase_receipt",
                    DocumentRelation.target_id.in_(previous_receipt_ids),
                    DocumentRelation.status == "active",
                )
            )
            .scalars()
            .all()
        )
    return _allocate_receipt_shipment_charges(
        document,
        receipt_items,
        landed_cost,
        landed_items,
        charges,
        shipment_relations,
        current_relations,
        previous_relations,
    )


def _posted_landed_cost_charge_amounts(
    landed_cost: ImportLandedCost,
    charges: list[ImportLandedCostCharge],
    receipt: PurchaseReceipt,
) -> dict[str, Decimal]:
    """Resolve posted supplier invoice amounts in the current receipt currency."""
    charge_ids = [str(charge.id) for charge in charges]
    if not charge_ids:
        return {}
    rows = database.session.execute(
        select(PurchaseInvoiceItem, PurchaseInvoice)
        .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceItem.purchase_invoice_id)
        .where(
            PurchaseInvoice.import_landed_cost_id == landed_cost.id,
            PurchaseInvoice.docstatus == 1,
            PurchaseInvoice.is_return.is_(False),
            PurchaseInvoiceItem.import_landed_cost_charge_id.in_(charge_ids),
            PurchaseInvoiceItem.is_superseded.is_(False),
        )
    ).all()
    receipt_rate = _document_exchange_rate(receipt)
    if receipt_rate <= 0:
        raise CalculationContextBuilderError(_("La recepción requiere una tasa de cambio positiva."))
    base_amounts_by_charge: dict[str, Decimal] = {}
    for invoice_item, _invoice in rows:
        charge_id = str(invoice_item.import_landed_cost_charge_id)
        base_amounts_by_charge[charge_id] = base_amounts_by_charge.get(charge_id, Decimal("0")) + _decimal_value(
            invoice_item.base_amount
        )
    return {
        charge_id: quantize_currency_amount(base_amount / receipt_rate, receipt.transaction_currency)
        for charge_id, base_amount in base_amounts_by_charge.items()
    }


def _charge_amount_at_rate(
    charge: ImportLandedCostCharge,
    rate: Decimal,
    invoiced_amount: Decimal | None = None,
) -> Decimal:
    """Expresa un cargo en la moneda de la recepción usando su base valorada.

    ``base_amount`` ya incorpora la tasa propia del cargo (su moneda original
    hacia la moneda funcional, #2782). Al dividirlo por la tasa de la recepción
    se obtiene el importe transaccional equivalente, de modo que la valuación,
    el prorrateo y el GL de la recepción no revalúen el cargo con otra fecha.
    """
    if invoiced_amount is not None:
        return invoiced_amount
    base_amount = _decimal_value(charge.base_amount)
    if base_amount > 0 and rate > 0:
        return (base_amount / rate).quantize(Decimal("0.00000001"))
    return _decimal_value(charge.amount)


def _receipt_net_ratios(
    current_relations: list[DocumentRelation],
    receipt_items: list[PurchaseReceiptItem],
) -> dict[str, Decimal]:
    """Proporción neta/bruta por línea del expediente según la recepción.

    La línea del costo de importación conserva el valor bruto; el descuento
    comercial vive en la recepción. El prorrateo por valor debe usar el neto
    efectivamente recibido sin reescalar entre monedas ni UOM.
    """
    receipt_by_id = {str(item.id): item for item in receipt_items}
    gross_by_landed: dict[str, Decimal] = {}
    net_by_landed: dict[str, Decimal] = {}
    for relation in current_relations:
        receipt_item = receipt_by_id.get(str(relation.target_item_id))
        if receipt_item is None:
            continue
        key = str(relation.source_item_id)
        gross = _decimal_value(receipt_item.qty) * _decimal_value(receipt_item.rate)
        gross_by_landed[key] = gross_by_landed.get(key, Decimal("0")) + gross
        net_by_landed[key] = net_by_landed.get(key, Decimal("0")) + _decimal_value(receipt_item.amount)
    return {key: net_by_landed[key] / gross for key, gross in gross_by_landed.items() if gross}


def _shipment_planned_base_qty(relation: DocumentRelation) -> Decimal:
    """Return the full shipment quantity planned for an OC→ILC relation.

    Partial receipts keep the received quantity in ``qty_in_base_uom`` so the
    document flow tracks what is still pending; the replacement relation stores
    the original planned quantity in its metadata for charge proration (#2792).
    """
    if relation.metadata_json:
        try:
            metadata = json.loads(relation.metadata_json)
            if isinstance(metadata, dict) and metadata.get("planned_qty_in_base_uom"):
                planned = _decimal_value(metadata["planned_qty_in_base_uom"])
                if planned > 0:
                    return planned
        except (TypeError, json.JSONDecodeError):
            pass
    return _decimal_value(relation.qty_in_base_uom)


def _allocate_receipt_shipment_charges(
    document: PurchaseReceipt,
    receipt_items: list[PurchaseReceiptItem],
    landed_cost: ImportLandedCost,
    landed_items: list[ImportLandedCostItem],
    charges: list[ImportLandedCostCharge],
    shipment_relations: list[DocumentRelation],
    current_relations: list[DocumentRelation],
    previous_relations: list[DocumentRelation],
) -> tuple[list[dict[str, Any]], Decimal]:
    """Allocate the shipment's final charge shares by cumulative receipt quantity."""
    relation_by_landed_item = {str(relation.target_item_id): relation for relation in shipment_relations}
    # Las relaciones OC→ILC representan solo lo efectivamente recibido: una
    # línea excluida del embarque (cantidad cero) no participa en el prorrateo
    # y su cargo queda pendiente para el siguiente embarque (#2741).
    received_landed_items = [item for item in landed_items if str(item.id) in relation_by_landed_item]
    if not received_landed_items:
        return [], Decimal("0")
    received_landed_item_ids = {str(item.id) for item in received_landed_items}
    item_categories = resolve_item_category_ids(item.item_code for item in received_landed_items)
    net_ratios = _receipt_net_ratios(current_relations, receipt_items)
    planned_items = [
        ItemContext(
            line_id=str(item.id),
            item_id=str(item.item_code),
            description=item.item_name or item.item_code,
            quantity=_shipment_planned_base_qty(relation_by_landed_item[str(item.id)]),
            unit_price=_decimal_value(item.rate),
            gross_amount=_decimal_value(item.amount),
            net_amount=_decimal_value(item.amount) * net_ratios.get(str(item.id), Decimal("1")),
            item_category=item_categories.get(str(item.item_code)),
            uom=item.uom or "unit",
            weight=_decimal_value(item.weight),
            volume=_decimal_value(item.volume),
        )
        for item in received_landed_items
    ]
    # Si una recepción previa ya aplicó parte del cargo, las recepciones
    # posteriores siguen prorrateando el importe confirmado y la diferencia de
    # facturación se resuelve en el cierre del cargo (#2801).Antes de la
    # primera recepción, una factura contabilizada fija el costo realizado.
    actual_invoice_amounts = {} if previous_relations else _posted_landed_cost_charge_amounts(landed_cost, charges, document)
    target_by_charge = {
        str(row.charge_id): str(row.import_landed_cost_item_id)
        for row in database.session.execute(
            select(ImportLandedCostChargeTarget).where(
                ImportLandedCostChargeTarget.charge_id.in_([charge.id for charge in charges])
            )
        ).scalars()
    }
    receipt_rate = _document_exchange_rate(document)
    charge_inputs = [
        {
            "source_rule_id": str(charge.id),
            "concept": charge.concept,
            "amount": _charge_amount_at_rate(
                charge,
                receipt_rate,
                actual_invoice_amounts.get(str(charge.id)),
            ),
            "tax_type": charge.charge_type,
            "allocation_method": charge.allocation_method or landed_cost.allocation_method,
        }
        for charge in charges
        if not target_by_charge.get(str(charge.id))
    ]
    targeted_allocations = [
        {
            "item_line_id": target_by_charge[str(charge.id)],
            "amount": _charge_amount_at_rate(
                charge,
                receipt_rate,
                actual_invoice_amounts.get(str(charge.id)),
            ),
            "concept": charge.concept,
            "source_rule_id": str(charge.id),
        }
        for charge in charges
        if target_by_charge.get(str(charge.id)) in received_landed_item_ids
    ]
    planned_result = LandedCostEngine().calculate(
        planned_items,
        [],
        capitalizable_charges=charge_inputs,
        allocation_method=landed_cost.allocation_method,
        rounding_policy={"precision": _currency_decimals_for_context(document.transaction_currency)},
        preallocated_allocations=targeted_allocations,
    )
    if planned_result.errors:
        raise CalculationContextBuilderError("; ".join(planned_result.errors))
    receipt_ids = {str(item.id) for item in receipt_items}
    if any(str(relation.target_item_id) not in receipt_ids for relation in current_relations):
        raise CalculationContextBuilderError(_("La relación del expediente apunta a una línea ajena a la recepción."))
    if {str(relation.target_item_id) for relation in current_relations} != receipt_ids:
        raise CalculationContextBuilderError(_("Todas las líneas de la recepción deben pertenecer al expediente."))
    current_by_landed_item = _relations_by_source_item(current_relations)
    previous_by_landed_item = _relations_by_source_item(previous_relations)
    charge_names = {str(charge.id): charge.concept for charge in charges}
    allocations: list[dict[str, Any]] = []
    currency = document.transaction_currency
    for full_allocation in planned_result.allocations:
        item_id = str(full_allocation.item_line_id)
        shipment_relation = relation_by_landed_item[item_id]
        planned_qty = _shipment_planned_base_qty(shipment_relation)
        current_rows = current_by_landed_item.get(item_id, [])
        current_qty = sum((_decimal_value(row.qty_in_base_uom) for row in current_rows), Decimal("0"))
        previous_qty = sum(
            (_decimal_value(row.qty_in_base_uom) for row in previous_by_landed_item.get(item_id, [])), Decimal("0")
        )
        if planned_qty <= 0 or previous_qty + current_qty > planned_qty:
            raise CalculationContextBuilderError(_("La cantidad recibida excede la cantidad aprobada en el expediente."))
        for detail in full_allocation.allocated_costs:
            charge_id = str(detail.get("source_rule_id") or "")
            amount = _receipt_charge_tranche(
                _decimal_value(detail.get("amount")),
                previous_qty,
                current_qty,
                planned_qty,
                currency,
            )
            if amount <= 0:
                continue
            allocations.extend(
                _split_charge_tranche(
                    amount,
                    current_rows,
                    charge_id,
                    charge_names.get(charge_id, ""),
                    currency,
                )
            )
    total = sum((_decimal_value(entry["amount"]) for entry in allocations), Decimal("0"))
    return allocations, total


def _relations_by_source_item(relations: list[DocumentRelation]) -> dict[str, list[DocumentRelation]]:
    """Group landed-cost receipt relations by their expediente item."""
    grouped: dict[str, list[DocumentRelation]] = {}
    for relation in relations:
        grouped.setdefault(str(relation.source_item_id), []).append(relation)
    return grouped


def _receipt_charge_tranche(
    total_cost: Decimal,
    previous_qty: Decimal,
    current_qty: Decimal,
    planned_qty: Decimal,
    currency: str,
) -> Decimal:
    """Calculate only the incremental currency-rounded share received now."""
    cumulative = quantize_currency_amount(total_cost * (previous_qty + current_qty) / planned_qty, currency)
    previous = quantize_currency_amount(total_cost * previous_qty / planned_qty, currency)
    return cumulative - previous


def _split_charge_tranche(
    amount: Decimal,
    relations: list[DocumentRelation],
    charge_id: str,
    concept: str,
    currency: str,
) -> list[dict[str, Any]]:
    """Split one line's incremental cargo share across receipt rows deterministically."""
    positive = [relation for relation in relations if _decimal_value(relation.qty_in_base_uom) > 0]
    if not positive:
        raise CalculationContextBuilderError(_("El cargo recibido no tiene una línea de recepción vinculada."))
    total_qty = sum((_decimal_value(relation.qty_in_base_uom) for relation in positive), Decimal("0"))
    remaining = amount
    output: list[dict[str, Any]] = []
    for index, relation in enumerate(sorted(positive, key=lambda row: str(row.target_item_id))):
        line_amount = (
            remaining
            if index == len(positive) - 1
            else quantize_currency_amount(amount * _decimal_value(relation.qty_in_base_uom) / total_qty, currency)
        )
        remaining -= line_amount
        output.append(
            {
                "item_line_id": str(relation.target_item_id),
                "source_rule_id": charge_id,
                "concept": concept,
                "amount": line_amount,
            }
        )
    return output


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


def _build_purchase_invoice_context(document: PurchaseInvoice, *, include_snapshot: bool = True) -> CalculationContext:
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
    tax_rules = _document_tax_rules(
        document, items, company=company, applies_to="purchase", event_type=event_type, include_snapshot=include_snapshot
    )
    already_capitalized = _already_capitalized_component_ids(document, company)
    landed_inventory_accounts = {
        str(item.id): str(account_id)
        for item in items
        if (account_id := inventory_account_id_for_document_line(document, item, company))
    }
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
        rounding_policy={"precision": _currency_decimals_for_context(_document_currency(document, company))},
        items=item_contexts,
        tax_rules=tax_rules,
        references=_build_references(
            company=company,
            party_id=document.supplier_id,
            direction="purchase",
            account_lines=account_lines,
            custom_references={
                "already_capitalized_components": sorted(already_capitalized),
                "landed_cost_stock_adjustments": getattr(document, "_landed_cost_stock_adjustments", []),
                "landed_inventory_accounts": landed_inventory_accounts,
            },
        ),
    )


def _landed_cost_purchase_invoice_account_lines(
    document: PurchaseInvoice,
    invoice_items: list[PurchaseInvoiceItem],
    company: str,
) -> list[AccountLineSpec]:
    """Route a shipment charge invoice through clearing and settle received shares."""
    landed_cost = database.session.get(ImportLandedCost, document.import_landed_cost_id)
    if (
        landed_cost is None
        or landed_cost.docstatus != 1
        or not landed_cost.purchase_order_id
        or landed_cost.company != company
    ):
        raise CalculationContextBuilderError(_("La factura debe corresponder a un expediente aprobado de la misma compañía."))

    defaults = _company_defaults(company)
    charges = list(
        database.session.execute(select(ImportLandedCostCharge).filter_by(import_landed_cost_id=landed_cost.id))
        .scalars()
        .all()
    )
    charges_by_id = {str(charge.id): charge for charge in charges}
    invoice_charge_items: dict[str, PurchaseInvoiceItem] = {}
    for invoice_item in invoice_items:
        charge_id = str(getattr(invoice_item, "import_landed_cost_charge_id", "") or "")
        charge = charges_by_id.get(charge_id)
        if charge is None or charge.supplier_id != document.supplier_id or charge_id in invoice_charge_items:
            raise CalculationContextBuilderError(
                _("Cada línea de esta factura debe corresponder a un cargo único del proveedor.")
            )
        invoice_charge_items[charge_id] = invoice_item

    capitalizable_invoice_items = {
        charge_id: item
        for charge_id, item in invoice_charge_items.items()
        if _landed_cost_charge_is_capitalizable(charges_by_id[charge_id])
    }
    pending_account = _validated_landed_cost_pending_account(defaults, company) if capitalizable_invoice_items else None
    account_lines: list[AccountLineSpec] = []
    for charge_id, item in invoice_charge_items.items():
        charge = charges_by_id[charge_id]
        if _landed_cost_charge_is_capitalizable(charge):
            if pending_account is None:
                raise CalculationContextBuilderError(_(_MISSING_LANDED_COST_CLEARING_ACCOUNT))
            account_id = str(pending_account.id)
            party_id = None
        else:
            account_id = str(_validated_landed_cost_charge_account(charge, company).id)
            party_id = None
        account_lines.append(
            AccountLineSpec(
                account_id=account_id,
                amount=_line_amount(item),
                side="debit",
                description=getattr(item, "description", None) or item.item_name or item.item_code,
                party_id=party_id,
            )
        )
    return account_lines


def _landed_cost_functional_currency(company: str) -> str:
    """Return the configured functional currency required for allocation."""
    from cacao_accounting.document_flow.context import company_currency

    functional_currency = company_currency(company)
    if not functional_currency:
        raise CalculationContextBuilderError(_(LA_COMPANIA_REQUIERE_UNA_MONEDA_FUNCIONAL_CONFIG))
    return functional_currency


def _landed_cost_order_item_relations(
    landed_cost: ImportLandedCost,
) -> tuple[list[ImportLandedCostItem], dict[str, DocumentRelation]]:
    """Load the order-to-shipment item links and reject incomplete provenance."""
    shipment_relations = list(
        database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.source_id == landed_cost.purchase_order_id,
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == landed_cost.id,
                DocumentRelation.status == "active",
            )
        )
        .scalars()
        .all()
    )
    relation_by_item = {str(relation.target_item_id): relation for relation in shipment_relations}
    landed_items = list(
        database.session.execute(select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed_cost.id)).scalars().all()
    )
    if not landed_items or any(str(item.id) not in relation_by_item for item in landed_items):
        raise CalculationContextBuilderError(_("El expediente no tiene todas sus líneas vinculadas a la orden de compra."))
    return landed_items, relation_by_item


def _landed_cost_adjustment_account_lines(
    document: PurchaseInvoice,
    company: str,
    adjustments: dict[tuple[str, str, str], Decimal],
) -> list[AccountLineSpec]:
    """Convert functional landed-cost adjustment totals to invoice currency."""
    transaction_currency = _document_currency(document, company)
    exchange_rate = _document_exchange_rate(document)
    if exchange_rate <= 0:
        raise CalculationContextBuilderError(_("La factura requiere una tasa de cambio positiva."))
    lines = []
    for (account_id, side, description), functional_amount in adjustments.items():
        transaction_amount = quantize_currency_amount(functional_amount / exchange_rate, transaction_currency)
        if transaction_amount == 0:
            continue
        lines.append(
            AccountLineSpec(
                account_id=account_id,
                amount=abs(transaction_amount),
                side=side,
                description=description,
            )
        )
    return lines


def _landed_cost_planned_item_contexts(
    landed_items: list[ImportLandedCostItem],
    relation_by_landed_item: dict[str, DocumentRelation],
    landed_cost: ImportLandedCost,
) -> list[ItemContext]:
    """Build functional-currency goods bases for the shipment allocation."""
    categories = resolve_item_category_ids(item.item_code for item in landed_items)
    rate = _document_exchange_rate(landed_cost)
    return [
        ItemContext(
            line_id=str(item.id),
            item_id=str(item.item_code),
            description=item.item_name or item.item_code,
            quantity=_shipment_planned_base_qty(relation_by_landed_item[str(item.id)]),
            unit_price=_decimal_value(item.rate) * rate,
            gross_amount=_decimal_value(item.base_amount) or _decimal_value(item.amount) * rate,
            net_amount=_decimal_value(item.base_amount) or _decimal_value(item.amount) * rate,
            item_category=categories.get(str(item.item_code)),
            uom=item.uom or "unit",
            weight=_decimal_value(item.weight),
            volume=_decimal_value(item.volume),
        )
        for item in landed_items
    ]


def _landed_cost_receipt_rows(
    landed_cost: ImportLandedCost, posting_date: Any
) -> list[tuple[Any, Any, DocumentRelation, Any]]:
    """Load posted receipt lines linked to the shipment no later than the invoice date."""
    receipts = list(
        database.session.execute(
            select(PurchaseReceipt)
            .outerjoin(DocumentRelation, DocumentRelation.target_id == PurchaseReceipt.id)
            .where(
                or_(
                    PurchaseReceipt.import_landed_cost_id == landed_cost.id,
                    and_(
                        DocumentRelation.source_type == "import_landed_cost",
                        DocumentRelation.source_id == landed_cost.id,
                        DocumentRelation.target_type == "purchase_receipt",
                        DocumentRelation.status == "active",
                    ),
                ),
                PurchaseReceipt.docstatus == 1,
                PurchaseReceipt.is_return.is_(False),
                PurchaseReceipt.posting_date <= posting_date,
            )
            .distinct()
        )
        .scalars()
        .all()
    )
    if not receipts:
        return []
    receipt_by_id = {str(receipt.id): receipt for receipt in receipts}
    relations = list(
        database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "import_landed_cost",
                DocumentRelation.source_id == landed_cost.id,
                DocumentRelation.target_type == "purchase_receipt",
                DocumentRelation.target_id.in_(receipt_by_id),
                DocumentRelation.status == "active",
            )
        )
        .scalars()
        .all()
    )
    item_ids = {str(relation.target_item_id) for relation in relations}
    items = {
        str(item.id): item
        for item in database.session.execute(select(PurchaseReceiptItem).where(PurchaseReceiptItem.id.in_(item_ids)))
        .scalars()
        .all()
    }
    allocations = list(
        database.session.execute(
            select(LandedCostAllocation).where(
                LandedCostAllocation.document_type == "purchase_receipt",
                LandedCostAllocation.document_id.in_(receipt_by_id),
            )
        )
        .scalars()
        .all()
    )
    allocation_by_line = {str(row.document_line_id): row for row in allocations}
    return sorted(
        [
            (
                receipt_by_id[str(relation.target_id)],
                items[str(relation.target_item_id)],
                relation,
                allocation_by_line.get(str(relation.target_item_id)),
            )
            for relation in relations
            if str(relation.target_item_id) in items
        ],
        key=lambda row: (row[0].posting_date, str(row[0].id), str(row[1].id)),
    )


def _allocation_detail_amount(allocation: Any, charge_id: str) -> Decimal:
    """Read one charge's transaction-currency value from a receipt allocation."""
    if allocation is None:
        return Decimal("0")
    try:
        details = json.loads(allocation.allocation_detail_json or "[]")
    except (TypeError, json.JSONDecodeError):
        raise CalculationContextBuilderError(_("No se puede reconstruir el prorrateo de la recepción."))
    return sum(
        (_decimal_value(detail.get("amount")) for detail in details if str(detail.get("source_rule_id") or "") == charge_id),
        Decimal("0"),
    )


def _receipt_amount_in_functional_currency(receipt: PurchaseReceipt, amount: Decimal, currency: str) -> Decimal:
    """Convert a receipt allocation using the exchange-rate snapshot on that receipt."""
    rate = _document_exchange_rate(receipt)
    if rate <= 0:
        raise CalculationContextBuilderError(_("La recepción requiere una tasa de cambio positiva."))
    return quantize_currency_amount(amount * rate, currency)


def _append_landed_cost_warehouse_adjustments(
    document: Any,
    receipt_item: PurchaseReceiptItem,
    charge: ImportLandedCostCharge,
    amount: Decimal,
    remaining_by_warehouse: dict[str, Decimal],
    currency: str,
    adjustments: dict[tuple[str, str, str], Decimal],
    stock_adjustments: list[dict[str, Any]],
) -> None:
    """Post the inventory share where the receipt's cost remains on hand."""
    weights = remaining_by_warehouse or {str(receipt_item.warehouse): Decimal("1")}
    total = sum(weights.values(), Decimal("0"))
    remaining = amount
    for index, (warehouse, weight) in enumerate(sorted(weights.items())):
        share = remaining if index == len(weights) - 1 else quantize_currency_amount(amount * weight / total, currency)
        remaining -= share
        if not share:
            continue
        account_id = warehouse_inventory_account_id(warehouse, str(document.company))
        if not account_id:
            raise CalculationContextBuilderError(_(FALTA_LA_CUENTA_DE_INVENTARIO_PARA_UNA_LINEA_DE_))
        side = "debit" if share > 0 else "credit"
        key = (str(account_id), side, f"{receipt_item.item_code} - {charge.concept}")
        adjustments[key] = adjustments.get(key, Decimal("0")) + abs(share)
        stock_adjustments.append(
            {
                "receipt_item_id": str(receipt_item.id),
                "item_code": str(receipt_item.item_code),
                "warehouse": warehouse,
                "amount": str(share),
                "charge_id": str(charge.id),
                "concept": charge.concept,
            }
        )


def _receipt_item_consumed_quantity_ratio(
    receipt: PurchaseReceipt,
    receipt_item: PurchaseReceiptItem,
    posting_date: date | None = None,
) -> Decimal:
    """Estimate the consumed share of a receipt item without landed-cost layers.

    The valuation queue is replayed across every warehouse so transferred
    units remain inventory (#2748) and moving-average outflows, which do not
    persist per-layer references, are still measured as consumption.
    """
    from cacao_accounting.contabilidad.posting_service import _valuation_queue

    source = (
        database.session.execute(
            select(StockValuationLayer.id).where(
                StockValuationLayer.company == receipt.company,
                StockValuationLayer.item_code == receipt_item.item_code,
                StockValuationLayer.warehouse == receipt_item.warehouse,
                StockValuationLayer.voucher_type == "purchase_receipt",
                StockValuationLayer.voucher_id == receipt.id,
                StockValuationLayer.qty > 0,
            )
        )
        .scalars()
        .first()
    )
    if source is None:
        return Decimal("0")
    as_of_date = posting_date or receipt.posting_date
    received_qty = _decimal_value(
        database.session.execute(
            select(func.coalesce(func.sum(StockValuationLayer.qty), 0)).where(
                StockValuationLayer.company == receipt.company,
                StockValuationLayer.item_code == receipt_item.item_code,
                StockValuationLayer.voucher_type == "purchase_receipt",
                StockValuationLayer.qty > 0,
                StockValuationLayer.posting_date <= as_of_date,
            )
        ).scalar_one()
    )
    if received_qty <= 0:
        return Decimal("0")
    warehouses = (
        database.session.execute(
            select(StockValuationLayer.warehouse)
            .where(
                StockValuationLayer.company == receipt.company,
                StockValuationLayer.item_code == receipt_item.item_code,
            )
            .distinct()
        )
        .scalars()
        .all()
    )
    remaining_qty = sum(
        (
            _decimal_value(entry[1])
            for warehouse in warehouses
            for entry in _valuation_queue(
                receipt.company,
                receipt_item.item_code,
                str(warehouse),
                as_of_date=as_of_date,
            )
        ),
        Decimal("0"),
    )
    remaining_ratio = min(max(remaining_qty / received_qty, Decimal("0")), Decimal("1"))
    return Decimal("1") - remaining_ratio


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


def _build_sales_invoice_context(document: SalesInvoice, *, include_snapshot: bool = True) -> CalculationContext:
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
    tax_rules = _document_tax_rules(
        document, items, company=company, applies_to="sales", event_type=event_type, include_snapshot=include_snapshot
    )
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
        rounding_policy={"precision": _currency_decimals_for_context(_document_currency(document, company))},
        items=item_contexts,
        tax_rules=tax_rules,
        references=_build_references(
            company=company,
            party_id=document.customer_id,
            direction="sales",
            account_lines=account_lines,
        ),
    )


def _build_payment_context(
    document: PaymentEntry,
    *,
    include_snapshot: bool = True,
    functional_currency: str | None = None,
) -> CalculationContext | None:
    """Build the context for a payment or collection document."""
    payment_type = str(document.payment_type or "").lower()
    if payment_type == "internal_transfer":
        return _build_payment_transfer_context(document, functional_currency=functional_currency)
    if payment_type in {"debit_note", "credit_note"}:
        return _build_payment_bank_note_context(document, functional_currency=functional_currency)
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
        include_snapshot=include_snapshot,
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
            raise CalculationContextBuilderError(_(FALTA_LA_CUENTA_DE_INVENTARIO_PARA_UNA_LINEA_DE_)) from exc
        if not inventory_account_id:
            raise CalculationContextBuilderError(_(FALTA_LA_CUENTA_DE_INVENTARIO_PARA_UNA_LINEA_DE_))
        inventory_accounts[str(item.id)] = str(inventory_account_id)

    return item_contexts, inventory_accounts


def _build_landed_cost_tax_rules(
    charges: list[ImportLandedCostCharge],
    allocation_method: str | None,
    document_rate: Decimal,
) -> list[TaxRuleContext]:
    """Build tax rule contexts from import landed cost charges."""
    tax_rules: list[TaxRuleContext] = []
    for idx, charge in enumerate(charges):
        treatment = _landed_cost_charge_accounting_treatment(charge)
        if not affects_inventory_from_treatment(treatment):
            landed_cost = database.session.get(ImportLandedCost, charge.import_landed_cost_id)
            if landed_cost is None:
                raise CalculationContextBuilderError(_("El cargo no pertenece a un expediente de importación vigente."))
            _validated_landed_cost_charge_account(charge, str(landed_cost.company))
        tax_rules.append(
            TaxRuleContext(
                rule_id=str(charge.id),
                name=charge.concept,
                concept=charge.concept,
                tax_type=charge.charge_type,
                calculation_method="fixed",
                rate=Decimal("0"),
                amount=_charge_amount_at_rate(charge, document_rate),
                base_mode="goods",
                order=idx + 1,
                accounting_treatment=treatment,
                recognition_event="import_landed_cost_confirmed",
                affects_inventory=affects_inventory_from_treatment(treatment),
                affects_document_total=True,
                included_in_price=False,
                allocation_method=charge.allocation_method or allocation_method,
                account_id=charge.account_id,
            )
        )
    return tax_rules


def _landed_cost_charge_accounting_treatment(charge: ImportLandedCostCharge) -> str:
    """Return a supported accounting treatment for one confirmed charge."""
    treatment = str(charge.accounting_treatment or "")
    if treatment not in {"capitalizable_inventory_cost", "separate_tax_account"}:
        raise CalculationContextBuilderError(_("El tratamiento contable del cargo de importación no es válido."))
    return treatment


def _landed_cost_charge_is_capitalizable(charge: ImportLandedCostCharge) -> bool:
    """Whether a charge belongs in the received inventory valuation."""
    return affects_inventory_from_treatment(_landed_cost_charge_accounting_treatment(charge))


def _validated_landed_cost_charge_account(charge: ImportLandedCostCharge, company: str) -> Accounts:
    """Require a same-company leaf account for a separately recognized charge."""
    account = database.session.get(Accounts, charge.account_id) if charge.account_id else None
    if account is None or account.entity != company or not account.active or not account.enabled or account.group:
        raise CalculationContextBuilderError(
            _("El cargo no capitalizable requiere una cuenta contable activa de detalle de la misma compañía.")
        )
    return account


def _build_import_landed_cost_context(document: ImportLandedCost, *, include_snapshot: bool = True) -> CalculationContext:
    """Build the context for an import landed cost document."""
    del include_snapshot  # Los cargos del landed cost no usan resolución por snapshot.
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
    document_rate = _document_exchange_rate(document)
    total_charges_amount = sum((_charge_amount_at_rate(c, document_rate) for c in charges), Decimal("0"))
    tax_rules = _build_landed_cost_tax_rules(charges, allocation_method, document_rate)

    account_lines: list[AccountLineSpec] = []
    uses_pending_account = bool(document.purchase_order_id)
    pending_account_id = (
        getattr(defaults, "landed_cost_pending_account_id", None)
        if uses_pending_account
        else getattr(defaults, "bridge_account_id", None)
    )
    if total_charges_amount > 0:
        # #2384: sin cuenta puente el asiento se "cuadraría" con la cuenta de
        # redondeo y asignaría los cargos a una cuenta incorrecta. Se exige una
        # cuenta existente de la misma compañía antes de construir el GL.
        pending_account = database.session.get(Accounts, pending_account_id) if pending_account_id else None
        if pending_account is None or pending_account.entity != company:
            raise CalculationContextBuilderError(_(_MISSING_LANDED_COST_CLEARING_ACCOUNT))
        if not pending_account.active or not pending_account.enabled or pending_account.group:
            raise CalculationContextBuilderError(_("La cuenta contable debe estar activa, habilitada y ser una cuenta hoja."))
        account_lines.append(
            AccountLineSpec(
                account_id=str(pending_account.id),
                amount=total_charges_amount,
                side="credit",
                description=(
                    _("Costos de importación pendientes de facturar") if uses_pending_account else _("Cuenta puente compras")
                ),
                party_id=None if uses_pending_account else str(document.supplier_id or ""),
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
        rounding_policy={"precision": _currency_decimals_for_context(_document_currency(document, company))},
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
        try:
            return quantize_exchange_rate(company_open_balance / document_total)
        except ValueError as exc:
            raise CalculationContextBuilderError(str(exc)) from exc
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
    from cacao_accounting.document_flow.payment import payment_discount_limit

    manual_discount_total = sum((_decimal_value(ref.discount_amount) for ref in references), Decimal("0"))
    if manual_discount_total > 0:
        for reference in references:
            manual_discount = _decimal_value(reference.discount_amount)
            invoice = _payment_reference_document(reference)
            if manual_discount <= 0:
                continue
            if invoice is None or currency_amount_exceeds(
                manual_discount,
                payment_discount_limit(document, invoice, _decimal_value(reference.allocated_amount)),
                getattr(invoice, "transaction_currency", None),
            ):
                raise CalculationContextBuilderError(
                    _("El descuento por pronto pago no está permitido para esta fecha o importe.")
                )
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
    include_snapshot: bool = True,
) -> list[TaxRuleContext]:
    """Resuelve el pago/cobro con el mismo punto canónico que el resto del flujo."""
    del transaction_currency
    from cacao_accounting.fiscal_resolution_service import resolve_document_tax_rules

    return resolve_document_tax_rules(
        document,
        [],
        company=company,
        applies_to=spec.direction,
        event_type=spec.event_type,
        include_snapshot=include_snapshot,
    )


def _configured_payment_withholding_rule(
    document: PaymentEntry,
    spec: PaymentBuildSpec,
    company: str,
) -> TaxRuleContext | None:
    """Compatibilidad: delega la retención del proveedor al resolver común."""
    from cacao_accounting.fiscal_resolution_service import configured_party_withholding_rule

    return configured_party_withholding_rule(
        company=company,
        party_type=spec.party_type,
        party_id=getattr(document, "party_id", None),
        direction=spec.direction,
        event_type=spec.event_type,
        currency=getattr(document, "currency", None),
        at_date=getattr(document, "posting_date", None),
        country=None,
    )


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
    custom_references = _payment_custom_references(settlement_references, amounts, has_any_reference)
    payment_currency = _document_currency(document, company)
    document_currency = next(
        (str(reference.currency) for reference in settlement_references if reference.currency),
        payment_currency,
    )
    custom_references["settlement_currency"] = payment_currency
    custom_references["settlement_document_currency"] = document_currency
    return _build_references(
        company=company,
        party_id=document.party_id,
        direction=spec.direction,
        account_lines=[],
        cash_account=_payment_cash_account(document),
        open_balance=amounts.company_open_balance,
        custom_references=custom_references,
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


def _document_tax_rules(
    document: PurchaseInvoice | PurchaseReceipt | SalesInvoice,
    items: Iterable[Any],
    *,
    company: str,
    applies_to: str,
    event_type: str,
    include_snapshot: bool = True,
) -> list[TaxRuleContext]:
    """Load persisted tax rules and fall back to the current tax template if necessary."""
    from cacao_accounting.fiscal_resolution_service import resolve_document_tax_rules

    item_list = list(items)
    setattr(document, "_tax_items", item_list)
    return resolve_document_tax_rules(
        document,
        item_list,
        company=company,
        applies_to=applies_to,
        event_type=event_type,
        include_snapshot=include_snapshot,
    )


def _tax_rules_from_template(
    document: PurchaseInvoice | SalesInvoice,
    tax_result: TaxCalculationResult,
    event_type: str,
) -> list[TaxRuleContext]:
    """Compatibilidad: resuelve la plantilla directamente al contrato canónico.

    ``tax_result`` se conserva en la firma para consumidores existentes, pero
    no se usa para construir reglas ni se recalcula en este adaptador.
    """
    del tax_result
    from cacao_accounting.fiscal_resolution_service import build_template_tax_rules

    template_id = getattr(document, "tax_template_id", None)
    if not template_id:
        return []
    items = list(getattr(document, "_tax_items", None) or [])
    document_type = str(getattr(document, "document_type", None) or getattr(document, "__tablename__", ""))
    if document_type:
        applies_to = "purchase" if document_type.startswith("purchase") else "sales"
    else:
        from cacao_accounting.database import TaxTemplate

        template = database.session.get(TaxTemplate, template_id)
        applies_to = (
            {"buying": "purchase", "selling": "sales"}.get(template.template_type, "sales")
            if template is not None
            else "sales"
        )
    return build_template_tax_rules(
        template_id=str(template_id),
        document=document,
        items=items,
        company=getattr(document, "company", None),
        applies_to=applies_to,
        event_type=event_type,
    )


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


def _is_commercial_purchase_credit_note(document: PurchaseInvoice) -> bool:
    """Return whether the document is a commercial supplier credit note."""
    if not _is_purchase_credit_note(document):
        return False
    credit_note_type = getattr(document, "credit_note_type", None)
    if credit_note_type is None and getattr(document, "document_type", None) == "purchase_credit_note":
        credit_note_type = "commercial_adjustment"
    return credit_note_type != "physical_return"


def _purchase_credit_note_landed_cost_account_lines(
    document: PurchaseInvoice,
    invoice_items: list[PurchaseInvoiceItem],
    company: str,
) -> list[AccountLineSpec]:
    """Credit the service expense account for a landed-cost supplier credit note.

    The capitalized inventory valuation is deliberately left untouched: the
    difference between the capitalized amount and the supplier credit is a
    result adjustment (the AP balance is settled by the engine).
    """
    del document
    lines: list[AccountLineSpec] = []
    for item in invoice_items:
        amount = _line_amount(item)
        if amount <= 0:
            continue
        account_id = _require_account_id(
            _item_account_for_line(item, company, "expense"),
            _("Falta la cuenta de gasto del artículo de servicio para la nota de crédito del cargo de importación."),
        )
        lines.append(
            AccountLineSpec(
                account_id=account_id,
                amount=amount,
                side="credit",
                description=getattr(item, "description", None) or getattr(item, "item_name", None) or item.item_code,
            )
        )
    return lines


def _purchase_invoice_account_lines(
    document: PurchaseInvoice,
    items: list[PurchaseInvoiceItem],
    company: str,
) -> list[AccountLineSpec]:
    """Resolve the non-tax lines for purchase invoices and credit notes."""
    if _is_commercial_purchase_credit_note(document):
        source_invoice = (
            database.session.get(PurchaseInvoice, document.reversal_of) if getattr(document, "reversal_of", None) else None
        )
        landed_cost_id = getattr(document, "import_landed_cost_id", None) or getattr(
            source_invoice, "import_landed_cost_id", None
        )
        if landed_cost_id:
            return _purchase_credit_note_landed_cost_account_lines(document, items, company)
    if getattr(document, "import_landed_cost_id", None):
        return _landed_cost_purchase_invoice_account_lines(document, items, company)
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
    linked_receipt_id = database.session.execute(
        select(DocumentRelation.source_id)
        .where(
            DocumentRelation.source_type == "purchase_receipt",
            DocumentRelation.target_type == "purchase_invoice",
            DocumentRelation.target_id == document.id,
            DocumentRelation.status == "active",
        )
        .limit(1)
    ).scalar_one_or_none()
    if linked_receipt_id:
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
    from cacao_accounting.document_flow.payment import payment_discount_limit

    payment = PaymentEntry(company=company, party_id=party_id, posting_date=payment_date)
    total_discount = Decimal("0")
    for reference in references:
        invoice = _payment_reference_document(reference)
        if invoice is None or not getattr(invoice, "posting_date", None):
            continue
        total_discount += payment_discount_limit(payment, invoice, _decimal_value(reference.allocated_amount))
    return total_discount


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

    # #2708: no basta con filtrar la corrida; el GL de la misma corrida y
    # cuenta puede contener los ajustes de otros documentos del mismo tercero.
    # Se suman únicamente las líneas vinculadas a los ítems de este documento.
    document_line_ids = (
        select(ExchangeRevaluationItem.journal_line_id)
        .join(ExchangeRevaluation, ExchangeRevaluation.id == ExchangeRevaluationItem.revaluation_id)
        .where(
            ExchangeRevaluation.company == company,
            ExchangeRevaluation.status == EXCHANGE_REVALUATION_STATUS_POSTED,
            ExchangeRevaluationItem.source_document_type == document_type,
            ExchangeRevaluationItem.source_document_id == document_id,
            ExchangeRevaluationItem.journal_line_id.is_not(None),
        )
    )
    reval_row = database.session.execute(
        select(func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0)).where(
            GLEntry.company == company,
            GLEntry.ledger_id == ledger_id,
            GLEntry.account_id == party_account_id,
            GLEntry.voucher_type == "exchange_revaluation",
            GLEntry.id.in_(document_line_ids),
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
    payments_net = Decimal("0")
    for payment_id, document_allocated in document_allocations.items():
        payment_total = payment_totals.get(payment_id, Decimal("0"))
        if payment_total > 0:
            ratio = document_allocated / payment_total
            payment_entries_net = voucher_net("payment_entry", [payment_id])
            payments_net += payment_entries_net * ratio
            # #2704: la liquidación de un anticipo reduce la cuenta de tercero desde
            # un diario de neteo vinculado al pago, no desde el propio pago (cuyas
            # líneas viven en la cuenta de anticipos). Sin incluirlo, el valor en
            # libros ignora el neteo y el siguiente pago libera el total original en
            # los libros secundarios, rompiendo la conciliación AR/AP-GL.
            settlement_journal_ids = _advance_settlement_journal_ids(payment_id, company)
            if settlement_journal_ids:
                payments_net += voucher_net("journal_entry", settlement_journal_ids) * ratio
    return payments_net


def _advance_settlement_journal_ids(payment_id: str, company: str) -> list[str]:
    """Diarios de neteo de anticipo vinculados a un pago, vigentes."""
    journal_ids = database.session.execute(
        select(DocumentRelation.target_id).where(
            DocumentRelation.source_type == "payment_entry",
            DocumentRelation.source_id == payment_id,
            DocumentRelation.target_type == "journal_entry",
            DocumentRelation.relation_type == "advance_settlement",
            DocumentRelation.status == "active",
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == company),
        )
    ).scalars()
    return [str(journal_id) for journal_id in journal_ids if journal_id]


def _cutoff_timestamp(as_of_date: date) -> datetime:
    """Primer instante posterior al corte para distinguir bajas posteriores.

    El corte de reporte es una fecha civil; su frontera como instante es la
    medianoche UTC explícita, coherente con los instantes almacenados en UTC
    (#2599) y sin desplazar la fecha contable.
    """
    return datetime.combine(as_of_date + timedelta(days=1), time.min, tzinfo=timezone.utc)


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
    ledger = database.session.get(Book, ledger_id)
    if ledger is None or not ledger.currency:
        raise CalculationContextBuilderError(_("El libro contable requiere una moneda configurada."))
    try:
        return quantize_currency_amount(_net(document_net + payments_net), ledger.currency)
    except CurrencyPrecisionError as exc:
        raise CalculationContextBuilderError(_("La moneda del libro requiere precisión decimal configurada.")) from exc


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
        try:
            return quantize_exchange_rate(company_amount / transaction_amount)
        except ValueError as exc:
            raise CalculationContextBuilderError(str(exc)) from exc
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
    """Resolve the transaction currency without a hardcoded fallback."""
    entity = _company_entity(company)
    currency = (
        getattr(document, "transaction_currency", None)
        or getattr(document, "currency", None)
        or getattr(entity, "currency", None)
    )
    if not currency:
        raise CalculationContextBuilderError(_("La moneda del documento es obligatoria para calcular impuestos y cargos."))
    return str(currency)


def _company_currency(document: Any, company: str) -> str:
    """Resolve the functional currency for the company/document."""
    entity = _company_entity(company)
    return str(
        getattr(document, "base_currency", None) or getattr(entity, "currency", None) or _document_currency(document, company)
    )


def _document_exchange_rate(document: Any) -> Decimal:
    """Resolve the document exchange rate."""
    return _decimal_value(getattr(document, "exchange_rate", None) or Decimal("1"))


def _currency_decimals_for_context(currency: str) -> int:
    """Return configured document precision for fiscal and settlement rounding."""
    from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_decimals

    try:
        return currency_decimals(currency)
    except CurrencyPrecisionError as exc:
        raise CalculationContextBuilderError(_("La moneda del documento requiere precisión decimal configurada.")) from exc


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
