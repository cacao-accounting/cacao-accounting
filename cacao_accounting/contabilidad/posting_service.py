# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de contabilizacion para documentos operativos."""

from __future__ import annotations

import json

from dataclasses import dataclass, replace

from datetime import date

from decimal import Decimal, InvalidOperation

from typing import Any, Iterable, Sequence, cast

from sqlalchemy import and_, func, or_, select

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_amounts_differ, currency_decimals
from cacao_accounting.numbers import money_quantum, quantize_money, quantize_exchange_rate, quantize_scale

from cacao_accounting.database import (
    Accounts,
    BankTransaction,
    BankAccount,
    Book,
    CompanyDefaultAccount,
    CostCenter,
    ComprobanteContable,
    ComprobanteContableDetalle,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    DocumentTransition,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostChargeClosure,
    Item,
    ItemAccount,
    LandedCostAllocation,
    PartyAccount,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    SalesInvoice,
    SalesInvoiceItem,
    SalesOrder,
    StockBin,
    StockEntry,
    StockEntryItem,
    StockLedgerBookEntry,
    StockLedgerEntry,
    StockValuationLayer,
    UOM,
    Unit,
    Project,
    Entity,
    User,
    Warehouse,
    database,
)

from cacao_accounting.warehouse_accounting import (
    inventory_account_id_for_document_line,
    warehouse_inventory_account_id,
)

from cacao_accounting.contabilidad.default_accounts import (
    CAPITALIZED_INVENTORY_REFERENCE,
    DefaultAccountError,
    MONETARY_NOTE_ADJUSTMENT_REFERENCE,
    validate_gl_account_usage,
)
from cacao_accounting.contabilidad.journal_constants import JOURNAL_REVERSAL_RETRY_PREFIX

from cacao_accounting.contabilidad.cancellation_service import (
    CancellationContext,
    CancellationPolicyError,
    CancellationRequest,
    resolve_cancellation,
)

from cacao_accounting.document_identifiers import resolve_accounting_period, validate_accounting_period

from cacao_accounting.tax_pricing_service import TaxCalculationResult, tax_calculation_result_from_fiscal


from cacao_accounting.i18n import _
from cacao_accounting.party_control_accounts import validate_party_control_account
from cacao_accounting.database.utc import utcnow

LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_ = "La moneda de destino requiere precisión decimal configurada."


RETIRO_BANCARIO = "Retiro bancario"

JOURNAL_TRANSACTION_TYPE = "journal_entry"

_ERROR_INVENTARIO_REQUIERE_ALMACEN = "La linea de inventario requiere almacen."

_ERROR_YA_TIENE_ENTRADAS_GL = "Este documento ya tiene entradas GL contabilizadas."

_DOCUMENTO_YA_CONTABILIZADO_MSG = "El documento ya tiene asientos contables activos; no se puede contabilizar dos veces."

LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE = "purchase_invoice_landed_cost_adjustment"


class PostingError(ValueError):
    """Error controlado del motor de contabilizacion."""


class InvalidExchangeRateError(PostingError):
    """Tasa de cambio invalida (cero o negativa)."""


class MissingExchangeRateError(PostingError):
    """No existe una tasa de cambio aplicable para la fecha indicada."""


def _invalid_exchange_rate_error() -> InvalidExchangeRateError:
    """Error para tasa de cambio no positiva."""
    return InvalidExchangeRateError(_("El tipo de cambio debe ser mayor que cero."))


def _negative_stock_message(item_name: str, warehouse: str) -> str:
    """Mensaje para articulo que no permite stock negativo."""
    return _("El artículo %(item_name)s no permite stock negativo en la bodega %(warehouse)s.") % {
        "item_name": item_name,
        "warehouse": warehouse,
    }


@dataclass(frozen=True)
class LedgerContext:
    """Contexto comun para generar lineas contables por libro."""

    company: str
    posting_date: Any
    ledger_id: str | None
    voucher_type: str
    voucher_id: str
    document_no: str | None
    naming_series_id: str | None
    accounting_period_id: str | None
    fiscal_year_id: str | None
    transaction_currency: str | None
    company_currency: str | None
    document_base_currency: str | None
    exchange_rate: Decimal | None
    document_remarks: str | None
    document_exchange_rate: Decimal | None = None


@dataclass(frozen=True)
class GLEntryParams:
    """Parametros de una linea contable."""

    account_id: str
    debit: Decimal
    credit: Decimal
    debit_in_account_currency: Decimal | None = None
    credit_in_account_currency: Decimal | None = None
    exchange_rate: Decimal | None = None
    party_type: str | None = None
    party_id: str | None = None
    reference_type: str | None = None
    reference_name: str | None = None
    reference_open_item_id: str | None = None
    economic_line_id: str | None = None
    bank_account_id: str | None = None
    is_advance: bool = False
    cost_center_code: str | None = None
    unit_code: str | None = None
    project_code: str | None = None
    entry_remarks: str | None = None
    is_internal_fx_difference: bool = False
    is_reversal: bool = False
    reversal_of: str | None = None
    is_fiscal_year_closing: bool = False


@dataclass(frozen=True)
class EnginePostingResult:
    """Resultado combinado de los motores de calculo y sus entradas GL."""

    entries: list[GLEntry]
    results: dict[str, Any]


def _ledger_context_with_currency(
    context: LedgerContext,
    transaction_currency: str | None,
    exchange_rate: Decimal | None,
) -> LedgerContext:
    """Crea un contexto GL con moneda y tasa específicas para una entrada."""
    return LedgerContext(
        company=context.company,
        posting_date=context.posting_date,
        ledger_id=context.ledger_id,
        voucher_type=context.voucher_type,
        voucher_id=context.voucher_id,
        document_no=context.document_no,
        naming_series_id=context.naming_series_id,
        accounting_period_id=context.accounting_period_id,
        fiscal_year_id=context.fiscal_year_id,
        transaction_currency=transaction_currency,
        company_currency=context.company_currency,
        document_base_currency=context.document_base_currency,
        exchange_rate=exchange_rate,
        document_remarks=context.document_remarks,
        document_exchange_rate=context.document_exchange_rate,
    )


def _decimal_value(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError) as exc:
        raise PostingError(_("Valor numerico inválido para contabilizacion.")) from exc


def _validate_single_sided_amount(debit: Decimal, credit: Decimal) -> None:
    if debit < 0 or credit < 0:
        raise PostingError(_("Los montos de debito y credito deben ser no negativos."))
    if not ((debit > 0 and credit == 0) or (debit == 0 and credit > 0)):
        raise PostingError(_("Cada entrada GL debe tener un debito o un credito positivo, no ambos."))


def _resolve_currency_amount(specific_amount: Decimal | None, fallback_amount: Decimal, use_fallback: bool) -> Decimal | None:
    if specific_amount is not None:
        return specific_amount
    if use_fallback:
        return fallback_amount
    return None


def _quantize_gl_amount(amount: Decimal | None) -> Decimal | None:
    """Ajusta un importe GL al contrato de sus columnas ``Numeric(..., 8)``.

    Es la red de seguridad de la frontera GL: los servicios de dominio
    cuantizan en su propio límite, pero los constructores directos y los
    llamadores externos (API, CSV) pueden entregar más decimales de los que
    admite la columna. Un importe distinto de cero que no es representable
    se rechaza de forma controlada en lugar de persistir una línea vacía.
    """
    if amount is None:
        return amount
    quantized = quantize_scale(amount, 8)
    if quantized == 0 and amount != 0:
        raise PostingError(_("El importe del asiento no es representable en la escala de su columna."))
    return quantized


def _get_voucher_type(document: Any) -> str:
    if isinstance(document, ComprobanteContable):
        return JOURNAL_TRANSACTION_TYPE
    return str(getattr(document, "voucher_type", None) or getattr(document, "__tablename__", ""))


def _get_voucher_id(document: Any) -> str:
    return str(getattr(document, "voucher_id", None) or getattr(document, "id", ""))


def _find_period_ids(company: str, posting_date: Any) -> tuple[str | None, str | None]:
    period = resolve_accounting_period(company, posting_date)
    return period.id, period.fiscal_year_id


def _active_books(company: str, ledger_code: str | Sequence[str] | None = None) -> list[Book]:
    """Return active books for a company, honoring an optional book selector."""
    query = select(Book).where(
        Book.entity == company,
        Book.status == "activo",
    )
    requested = [ledger_code] if isinstance(ledger_code, str) else list(ledger_code or [])
    if requested:
        query = query.where(or_(Book.id.in_(requested), Book.code.in_(requested)))
    books = database.session.execute(query.order_by(Book.is_primary.desc(), Book.code)).scalars().all()
    if requested:
        found = {identifier for book in books for identifier in (book.id, book.code)}
        invalid = set(requested) - found
        if invalid:
            raise PostingError(
                _("Libro contable no válido para la compañía: %(ledger_code)s.") % {"ledger_code": sorted(invalid)[0]}
            )
    if not books:
        raise PostingError(_("La compañía no tiene libro contable activo."))
    return list(books)


def _document_contexts(document: Any, ledger_code: str | Sequence[str] | None = None) -> list[LedgerContext]:
    """Build explicit, auditable currency contexts for every posted ledger.

    El contrato de moneda exige que toda transaccion persistida tenga
    ``transaction_currency`` y snapshot de ``base_currency``. Ademas, todas
    las tasas faltantes se acumulan y reportan juntas para evitar efectos
    parciales: si falta al menos una tasa para uno de los libros activos,
    el posting se rechaza sin crear GL/SLE en ningun libro.
    """
    if type(document).__name__ != "ComprobanteContable":
        ledger_code = None
    elif ledger_code is None:
        from cacao_accounting.contabilidad.journal_service import _selected_books_for_journal

        ledger_code = _selected_books_for_journal(document)
    company = _company_for(document)
    posting_date = _posting_date_for(document)
    allow_closing = bool(getattr(document, "is_closing", False))
    is_fy_closing = bool(getattr(document, "is_fiscal_year_closing", False))
    validate_accounting_period(
        company,
        posting_date,
        allow_closing=allow_closing,
        allow_fiscal_year_closing=is_fy_closing,
    )
    accounting_period_id, fiscal_year_id = _find_period_ids(company, posting_date)
    entity = database.session.execute(select(Entity).filter_by(code=company)).scalars().first()
    default_company_currency = getattr(entity, "currency", None) if entity else None
    document_base_currency = getattr(document, "base_currency", None)
    transaction_currency = getattr(document, "transaction_currency", None)
    document_exchange_rate = getattr(document, "exchange_rate", None)
    if not transaction_currency:
        raise PostingError(_("El documento requiere moneda transaccional antes de contabilizarse."))
    if not default_company_currency:
        raise PostingError(_("La compañía requiere una moneda funcional configurada antes de contabilizarse."))
    if not document_base_currency:
        raise PostingError(_("El documento requiere un snapshot explicito de base_currency antes de contabilizarse."))
    if document_base_currency != default_company_currency:
        raise PostingError(
            _(
                "El snapshot de base_currency (%(document_base_currency)r) no coincide con la moneda "
                "funcional vigente (%(default_company_currency)r); el documento requiere revalidacion."
            )
            % {
                "document_base_currency": document_base_currency,
                "default_company_currency": default_company_currency,
            }
        )
    contexts: list[LedgerContext] = []
    missing_rates: list[str] = []
    for book in _active_books(company, ledger_code):
        book_currency = getattr(book, "currency", None)
        if not book_currency:
            raise PostingError(
                _("El libro contable %(ledger_code)s requiere una moneda funcional configurada.") % {"ledger_code": book.code}
            )
        company_currency = book_currency
        try:
            exchange_rate = _ledger_exchange_rate(
                transaction_currency=transaction_currency,
                ledger_currency=company_currency,
                document_base_currency=document_base_currency,
                document_exchange_rate=document_exchange_rate,
                posting_date=posting_date,
                is_fiscal_year_closing=is_fy_closing,
            )
        except InvalidExchangeRateError:
            raise
        except PostingError:
            missing_rates.append(f"- {transaction_currency} -> {company_currency} para {posting_date}, libro {book.code}.")
            continue
        contexts.append(
            LedgerContext(
                company=company,
                posting_date=posting_date,
                ledger_id=book.id if book else None,
                voucher_type=_get_voucher_type(document),
                voucher_id=_get_voucher_id(document),
                document_no=getattr(document, "document_no", None),
                naming_series_id=getattr(document, "naming_series_id", None),
                accounting_period_id=accounting_period_id,
                fiscal_year_id=fiscal_year_id,
                transaction_currency=transaction_currency,
                company_currency=company_currency,
                document_base_currency=document_base_currency,
                exchange_rate=exchange_rate,
                document_remarks=getattr(document, "remarks", None),
                document_exchange_rate=_decimal_value(document_exchange_rate) if document_exchange_rate is not None else None,
            )
        )
    if missing_rates:
        joined = "\n".join(missing_rates)
        raise PostingError("No se puede aprobar el registro. Faltan tipos de cambio:\n" + joined)
    return contexts


def _ledger_exchange_rate(
    *,
    transaction_currency: str | None,
    ledger_currency: str | None,
    document_base_currency: str | None,
    document_exchange_rate: Any,
    posting_date: Any,
    is_fiscal_year_closing: bool = False,
) -> Decimal | None:
    """Resolve the historical conversion rate independently for each book."""
    if is_fiscal_year_closing:
        return Decimal("1")
    if not transaction_currency or not ledger_currency or transaction_currency == ledger_currency:
        return None
    if ledger_currency == document_base_currency and document_exchange_rate is not None:
        rate = _decimal_value(document_exchange_rate)
        if rate <= 0:
            raise _invalid_exchange_rate_error()
        return rate
    try:
        return _lookup_exchange_rate(transaction_currency, ledger_currency, posting_date)
    except InvalidExchangeRateError:
        raise
    except PostingError:
        if not document_base_currency or transaction_currency == document_base_currency:
            raise
        transaction_to_base = (
            _decimal_value(document_exchange_rate)
            if document_exchange_rate is not None
            else _lookup_exchange_rate(transaction_currency, document_base_currency, posting_date)
        )
        if transaction_to_base <= 0:
            raise _invalid_exchange_rate_error()
        base_to_ledger = _lookup_exchange_rate(document_base_currency, ledger_currency, posting_date)
        return transaction_to_base * base_to_ledger


def _require_account(account_id: str | None, message: str) -> str:
    if not account_id:
        raise PostingError(message)
    if not database.session.get(Accounts, account_id):
        raise PostingError(_("La cuenta contable configurada no existe."))
    return account_id


def _require_company_account(
    account_id: str | None,
    company: str,
    message: str,
    *,
    allow_inactive: bool = False,
) -> str:
    """Require an account that belongs to the document's company.

    ``allow_inactive`` solo se usa al postear una reversión: la cuenta histórica
    puede estar desactivada, pero debe seguir existiendo, pertenecer a la
    compañía y ser hoja. La coincidencia con la línea GL de origen se valida
    después en ``_manual_reversal_matches_source``.
    """
    account_id = _require_account(account_id, message)
    account = database.session.get(Accounts, account_id)
    if account is None or account.entity != company:
        raise PostingError(_("La cuenta contable debe pertenecer a la compañía del documento."))
    inactive = not account.active or not account.enabled
    if account.group or (inactive and not allow_inactive):
        raise PostingError(_("La cuenta contable debe estar activa, habilitada y ser una cuenta hoja."))
    return account_id


def _company_defaults(company: str) -> CompanyDefaultAccount | None:
    return database.session.execute(select(CompanyDefaultAccount).filter_by(company=company)).scalars().first()


def _resolve_party_account_id(party_id: str | None, company: str, receivable: bool) -> str | None:
    account_id = None
    if party_id:
        mapping = (
            database.session.execute(select(PartyAccount).filter_by(party_id=party_id, company=company)).scalars().first()
        )
        if mapping:
            account_id = mapping.receivable_account_id if receivable else mapping.payable_account_id
    defaults = _company_defaults(company)
    if not account_id and defaults:
        account_id = defaults.default_receivable if receivable else defaults.default_payable
    expected_type = "receivable" if receivable else "payable"
    try:
        account = validate_party_control_account(company, account_id, expected_type)
    except ValueError as exc:
        raise PostingError(str(exc)) from exc
    return account.id if account is not None else None


def _resolve_item_account_id(item_code: str | None, company: str, account_type: str) -> str | None:
    if item_code:
        mapping = (
            database.session.execute(select(ItemAccount).filter_by(item_code=item_code, company=company)).scalars().first()
        )
        if mapping:
            mapped = {
                "income": mapping.income_account_id,
                "expense": mapping.expense_account_id,
                "cogs": mapping.cogs_account_id,
                "stock_adjustment": mapping.stock_adjustment_account_id,
                "inventory_adjustment": mapping.stock_adjustment_account_id,
            }.get(account_type)
            if mapped:
                return mapped

    defaults = _company_defaults(company)
    if not defaults:
        return None
    return {
        "income": defaults.default_income,
        "expense": defaults.default_expense,
        "cogs": defaults.default_cogs or defaults.default_expense,
        "inventory_adjustment": defaults.inventory_adjustment_account_id or defaults.default_expense,
        "bridge": defaults.bridge_account_id,
    }.get(account_type)


def _account_id_for_item(item: Any, company: str, account_type: str) -> str | None:
    explicit_field = f"{account_type}_account_id"
    if hasattr(item, explicit_field):
        value = getattr(item, explicit_field)
        if value:
            return str(value)
    return _resolve_item_account_id(getattr(item, "item_code", None), company, account_type)


def _warehouse_inventory_account_id(document: Any, line: Any, company: str) -> str | None:
    """Resuelve la cuenta de inventario asignada a la bodega de una conciliacion."""
    return inventory_account_id_for_document_line(document, line, company)


def _account_id_for_comprobante_line(line: Any, company: str, *, allow_inactive: bool = False) -> str:
    """Resuelve la cuenta de una línea y revalida su vigencia al contabilizar.

    El importador hace un prechequeo, pero entre la validación del lote y el
    posteo la cuenta puede desactivarse. La operación final vuelve a exigir
    existencia, compañía, estado activo/habilitado y que sea cuenta hoja. Las
    reversiones históricas pueden conservar una cuenta desactivada; el llamador
    debe pasar ``allow_inactive=True`` y validar la coincidencia con el origen.
    """
    explicit_account_id = getattr(line, "account_id", None)
    if explicit_account_id:
        return _require_company_account(
            str(explicit_account_id),
            company,
            "No existe cuenta contable configurada para la línea del comprobante contable.",
            allow_inactive=allow_inactive,
        )

    account_code = getattr(line, "account", None)
    if not account_code:
        raise PostingError(_("La línea del comprobante contable no tiene cuenta especificada."))

    account = database.session.execute(select(Accounts).filter_by(entity=company, code=account_code)).scalars().first()
    if not account:
        raise PostingError(
            _("La cuenta contable '%(account_code)s' no existe para la compañía.") % {"account_code": account_code}
        )
    return _require_company_account(
        account.id,
        company,
        "No existe cuenta contable configurada para la línea del comprobante contable.",
        allow_inactive=allow_inactive,
    )


def _resolve_bank_gl_account_id(document: PaymentEntry, destination: bool) -> str | None:
    explicit = document.paid_to_account_id if destination else document.paid_from_account_id
    if explicit:
        return explicit
    if document.bank_account_id:
        bank_account = database.session.get(BankAccount, document.bank_account_id)
        if bank_account and bank_account.gl_account_id:
            return bank_account.gl_account_id
    defaults = _company_defaults(_company_for(document))
    return defaults.default_bank if defaults else None


def _has_active_gl_entries(document: Any) -> bool:
    # Lock the source document before checking the derived ledger rows.  The
    # previous implementation only locked rows that already existed in
    # ``gl_entry``; two first-time retries could therefore both observe an
    # empty result and create duplicate postings.  Every supported posting
    # path calls this guard, so the document row is the durable idempotency
    # anchor for invoices, payments, journals, inventory, and bank entries.
    document_id = getattr(document, "id", None)
    if document_id:
        database.session.execute(
            select(type(document))
            .where(type(document).id == document_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
    query = select(GLEntry.id).filter_by(
        company=_company_for(document),
        voucher_type=_get_voucher_type(document),
        voucher_id=_get_voucher_id(document),
        is_cancelled=False,
    )
    if not getattr(document, "reversal_of", None):
        query = query.where(GLEntry.is_reversal.is_(False))
    return database.session.execute(query.limit(1)).scalar_one_or_none() is not None


def _has_stock_ledger_entries(document: Any) -> bool:
    return (
        database.session.execute(
            select(StockLedgerEntry.id)
            .filter_by(
                company=_company_for(document),
                voucher_type=_get_voucher_type(document),
                voucher_id=_get_voucher_id(document),
                is_cancelled=False,
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )


def _create_gl_entry(
    *,
    context: LedgerContext,
    params: GLEntryParams,
) -> GLEntry:
    if not context.voucher_type or not context.voucher_type.strip():
        raise PostingError(_("Toda entrada GL requiere un tipo de comprobante."))
    _validate_single_sided_amount(params.debit, params.credit)

    debit, credit, debit_in_ac, credit_in_ac, exchange_rate = _resolve_gl_amounts(context, params)

    resolved_debit_in_ac = _resolve_currency_amount(debit_in_ac, params.debit, bool(context.transaction_currency))
    resolved_credit_in_ac = _resolve_currency_amount(credit_in_ac, params.credit, bool(context.transaction_currency))

    account_id = _require_account(params.account_id, "Toda entrada GL requiere cuenta contable.")
    account = database.session.get(Accounts, account_id)
    if account is None or account.entity != context.company:
        raise PostingError(_("La cuenta contable debe pertenecer a la compañía del documento."))

    entry = GLEntry(
        posting_date=context.posting_date,
        company=context.company,
        ledger_id=context.ledger_id,
        account_id=account_id,
        account_code=account.code,
        debit=debit,
        credit=credit,
        debit_in_account_currency=resolved_debit_in_ac,
        credit_in_account_currency=resolved_credit_in_ac,
        account_currency=context.transaction_currency,
        company_currency=context.company_currency,
        exchange_rate=exchange_rate,
        party_type=params.party_type,
        party_id=params.party_id,
        reference_type=params.reference_type,
        reference_name=params.reference_name,
        reference_open_item_id=params.reference_open_item_id,
        economic_line_id=params.economic_line_id,
        bank_account_id=params.bank_account_id,
        is_advance=params.is_advance,
        is_fiscal_year_closing=params.is_fiscal_year_closing,
        voucher_type=context.voucher_type,
        voucher_id=context.voucher_id,
        document_no=context.document_no,
        naming_series_id=context.naming_series_id,
        fiscal_year_id=context.fiscal_year_id,
        accounting_period_id=context.accounting_period_id,
        cost_center_code=params.cost_center_code,
        unit_code=params.unit_code,
        project_code=params.project_code,
        remarks=params.entry_remarks if params.entry_remarks is not None else context.document_remarks,
        is_reversal=params.is_reversal,
        reversal_of=params.reversal_of,
    )
    setattr(entry, "_is_internal_fx_difference", params.is_internal_fx_difference)
    return entry


def _resolve_gl_amounts(
    context: LedgerContext, params: GLEntryParams
) -> tuple[Decimal, Decimal, Decimal | None, Decimal | None, Decimal | None]:
    """Resolve book amounts and the historical rate for one GL line."""
    debit = params.debit
    credit = params.credit
    debit_in_ac = params.debit_in_account_currency
    credit_in_ac = params.credit_in_account_currency
    exchange_rate = params.exchange_rate if params.exchange_rate is not None else context.exchange_rate
    requires_conversion = (
        not params.is_reversal
        and not params.is_fiscal_year_closing
        and context.transaction_currency
        and context.company_currency
        and context.transaction_currency != context.company_currency
    )
    if not requires_conversion:
        # Misma escala de columna que en la rama de conversión: la tasa se
        # persiste en Numeric(20, 9) aunque no haya conversión de importe.
        stored_rate = quantize_exchange_rate(exchange_rate) if exchange_rate else exchange_rate
        return (
            _quantize_gl_amount(debit),
            _quantize_gl_amount(credit),
            _quantize_gl_amount(debit_in_ac),
            _quantize_gl_amount(credit_in_ac),
            stored_rate,
        )
    assert context.transaction_currency is not None
    assert context.company_currency is not None
    exchange_rate = _entry_exchange_rate(context, exchange_rate)
    debit_in_ac = debit if debit_in_ac is None else debit_in_ac
    credit_in_ac = credit if credit_in_ac is None else credit_in_ac
    # Los importes se calculan con la tasa exacta; la tasa que se persiste es
    # un snapshot en la escala 9 de la columna. Cuantizarla solo aquí evita
    # rechazar por escala un producto de tasas (p. ej. 0.9 * 0.027777778)
    # sin alterar los importes contables ya cuantizados por moneda.
    stored_rate = quantize_exchange_rate(exchange_rate) if exchange_rate else exchange_rate
    return (
        _ledger_amount(context, debit, debit_in_ac, exchange_rate),
        _ledger_amount(context, credit, credit_in_ac, exchange_rate),
        _quantize_gl_amount(debit_in_ac),
        _quantize_gl_amount(credit_in_ac),
        stored_rate,
    )


def _entry_exchange_rate(context: LedgerContext, exchange_rate: Decimal | None) -> Decimal:
    """Resolve a missing conversion rate for a GL entry."""
    if exchange_rate is not None and exchange_rate != 0:
        return exchange_rate
    assert context.transaction_currency is not None
    assert context.company_currency is not None
    try:
        return _lookup_exchange_rate(context.transaction_currency, context.company_currency, context.posting_date)
    except (PostingError, SQLAlchemyError) as exc:
        raise PostingError(_("No se pudo determinar el tipo de cambio para multimoneda: %(error)s") % {"error": exc}) from exc


def _ledger_amount(
    context: LedgerContext,
    company_amount: Decimal,
    transaction_amount: Decimal,
    transaction_rate: Decimal,
) -> Decimal:
    """Convert a transaction or base-only pro-forma amount into book currency."""
    if transaction_amount != 0 or company_amount == 0:
        return _to_company_currency(transaction_amount, transaction_rate, context.company_currency)
    base_currency = context.document_base_currency
    ledger_currency = context.company_currency
    if not base_currency or not ledger_currency or base_currency == ledger_currency:
        return company_amount
    base_rate = _lookup_exchange_rate(base_currency, ledger_currency, context.posting_date)
    return _to_company_currency(company_amount, base_rate, ledger_currency)


def _assert_entries_balance(entries: list[GLEntry]) -> None:
    ledger_ids = {entry.ledger_id for entry in entries}
    for ledger_id in ledger_ids:
        ledger_entries = [entry for entry in entries if entry.ledger_id == ledger_id]
        _assert_ledger_balances(ledger_entries)

        currency_groups = _build_currency_groups(ledger_entries)
        _assert_currency_balances(currency_groups)


def _assert_ledger_balances(ledger_entries: list[GLEntry]) -> None:
    """Assert that debit and credit totals balance for a ledger."""
    debit_total = sum((_decimal_value(entry.debit) for entry in ledger_entries), Decimal("0"))
    credit_total = sum((_decimal_value(entry.credit) for entry in ledger_entries), Decimal("0"))
    if debit_total == credit_total:
        return
    raise PostingError(_("Las entradas GL generadas no balancean por libro contable."))


def _build_currency_groups(ledger_entries: list[GLEntry]) -> dict[str, list[GLEntry]]:
    """Group ledger entries by account currency.

    Las líneas de redondeo son el ajuste del libro en su moneda funcional, no
    un movimiento de la moneda de transacción: se excluyen del grupo para no
    partir en dos lados una pata que en origen es de un solo lado (p. ej. fondo
    NIO 100 con banco USD 2,70 y redondeo NIO 0,10). El balance por libro sigue
    incluyéndolas y se valida aparte.
    """
    currency_groups: dict[str, list[GLEntry]] = {}
    for entry in ledger_entries:
        if entry.reference_type == ROUNDING_REFERENCE:
            continue
        curr = getattr(entry, "account_currency", None)
        if curr is not None:
            currency_groups.setdefault(curr, []).append(entry)
    return currency_groups


def _assert_currency_balances(currency_groups: dict[str, list[GLEntry]]) -> None:
    """Assert that each currency group balances, allowing cross-currency FX scenarios."""
    for currency, curr_entries in currency_groups.items():
        _assert_single_currency_balance(currency, curr_entries, len(currency_groups))


def _assert_single_currency_balance(currency: str, curr_entries: list[GLEntry], num_currencies: int) -> None:
    """Assert a single currency group balances."""
    curr_debit = sum((_decimal_value(e.debit_in_account_currency) for e in curr_entries), Decimal("0"))
    curr_credit = sum((_decimal_value(e.credit_in_account_currency) for e in curr_entries), Decimal("0"))
    if any(_is_internal_fx_difference(entry) for entry in curr_entries):
        return
    if curr_debit == curr_credit:
        return
    if num_currencies == 1:
        raise PostingError("Las entradas GL no balancean en moneda de transacción ({0}).".format(currency))
    if _is_cross_currency_legitimate(currency, curr_entries):
        return
    raise PostingError("Las entradas GL no balancean en moneda de transacción ({0}).".format(currency))


def _is_purchase_receipt(document: Any) -> bool:
    """Check if document is a PurchaseReceipt."""
    from cacao_accounting.database import PurchaseReceipt

    return isinstance(document, PurchaseReceipt)


def _is_cross_currency_legitimate(currency: str, curr_entries: list[GLEntry]) -> bool:
    """Check if imbalance is legitimate in a cross-currency FX scenario."""
    non_fx_entries = [entry for entry in curr_entries if not _is_internal_fx_difference(entry)]
    non_fx_debit = sum((_decimal_value(e.debit_in_account_currency) for e in non_fx_entries), Decimal("0"))
    non_fx_credit = sum((_decimal_value(e.credit_in_account_currency) for e in non_fx_entries), Decimal("0"))
    if abs(non_fx_debit - non_fx_credit) <= rounding_difference_bound(currency, len(non_fx_entries)):
        return True
    return non_fx_debit == Decimal("0") or non_fx_credit == Decimal("0")


def _is_internal_fx_difference(entry: GLEntry) -> bool:
    """Identify an FX line created by the internal posting flow, never by its memo."""
    return bool(getattr(entry, "_is_internal_fx_difference", False))


def _to_company_currency(amount: Decimal, exchange_rate: Decimal, target_currency: str | None) -> Decimal:
    """Convert and quantize a final amount using its destination currency."""
    if exchange_rate == 0:
        raise PostingError(_("El tipo de cambio no puede ser cero."))
    try:
        decimals = currency_decimals(target_currency)
    except CurrencyPrecisionError as exc:
        raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc
    return quantize_money(amount * exchange_rate, decimals)


ROUNDING_REFERENCE = "rounding_adjustment"


def resolve_rounding_account_id(company: str) -> str | None:
    """Return the configured rounding account for a company, if any."""
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company=company)).scalar_one_or_none()
    return getattr(defaults, "default_rounding_account_id", None)


def rounding_difference_bound(currency: str | None, line_count: int) -> Decimal:
    """Return the maximum difference explainable by per-line final quantization.

    Cada línea se cuantiza a la unidad monetaria del libro destino; la suma de
    los errores de redondeo no puede superar ``quantum * lineas / 2``.
    """
    try:
        quantum = money_quantum(currency_decimals(currency))
    except CurrencyPrecisionError as exc:
        raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc
    return quantum * Decimal(max(line_count, 1)) / Decimal("2")


def create_book_currency_rounding_entry(
    context: LedgerContext,
    account_id: str,
    difference: Decimal,
    *,
    remarks: str | None = None,
) -> GLEntry:
    """Build one GL correction line expressed directly in the book currency."""
    book_currency = context.company_currency
    if not book_currency:
        raise PostingError(_("El libro contable requiere una moneda funcional configurada."))
    amount = abs(difference)
    rounding_context = cast(
        LedgerContext,
        replace(
            context,
            transaction_currency=book_currency,
            document_base_currency=book_currency,
            exchange_rate=Decimal("1"),
            document_exchange_rate=Decimal("1"),
        ),
    )
    is_debit = difference < 0
    return _create_gl_entry(
        context=rounding_context,
        params=GLEntryParams(
            account_id=account_id,
            debit=amount if is_debit else Decimal("0"),
            credit=Decimal("0") if is_debit else amount,
            debit_in_account_currency=amount if is_debit else None,
            credit_in_account_currency=None if is_debit else amount,
            exchange_rate=Decimal("1"),
            reference_type=ROUNDING_REFERENCE,
            entry_remarks=remarks or _("Ajuste de redondeo"),
        ),
    )


def append_book_rounding_entries(
    entries: list[GLEntry],
    contexts: Sequence[LedgerContext],
    document: Any,
) -> list[GLEntry]:
    """Balance legacy posting paths with the configured rounding account.

    Solo corrige diferencias acotadas por la cuantización final de cada línea.
    Una diferencia material sigue bloqueando el posting.
    """
    company = _company_for(document)
    entries_by_ledger: dict[str, list[GLEntry]] = {}
    for entry in entries:
        entries_by_ledger.setdefault(str(entry.ledger_id), []).append(entry)
    rounding_account_id: str | None = None
    for context in contexts:
        ledger_entries = entries_by_ledger.get(str(context.ledger_id), [])
        debit = sum((_decimal_value(entry.debit) for entry in ledger_entries), Decimal("0"))
        credit = sum((_decimal_value(entry.credit) for entry in ledger_entries), Decimal("0"))
        difference = debit - credit
        if difference == 0:
            continue
        line_count = sum(1 for entry in ledger_entries if _decimal_value(entry.debit) or _decimal_value(entry.credit))
        if abs(difference) > rounding_difference_bound(context.company_currency, line_count):
            raise PostingError(_("Las entradas GL generadas no balancean por libro contable."))
        if rounding_account_id is None:
            rounding_account_id = resolve_rounding_account_id(company)
        if not rounding_account_id:
            raise PostingError(_("Configure la cuenta de redondeo antes de contabilizar este documento."))
        entries.append(
            create_book_currency_rounding_entry(
                context,
                rounding_account_id,
                difference,
                remarks=_("Ajuste de redondeo"),
            )
        )
    return entries


def _inventory_currency(document: Any) -> str | None:
    """Return the functional currency used by StockBin and valuation layers.

    Sin fallback silencioso: la moneda funcional debe estar en el snapshot
    ``base_currency`` del documento persistido. Si falta, devuelve ``None``
    para que el consumidor decida como rechazar la operacion.
    """
    return getattr(document, "base_currency", None)


def _quantize_inventory_value(document: Any, amount: Decimal) -> Decimal:
    """Quantize a final Stock Ledger value to the company functional currency."""
    functional_currency = _inventory_currency(document)
    if not functional_currency:
        raise PostingError(_("El documento de inventario requiere una moneda funcional configurada."))
    try:
        return quantize_money(amount, currency_decimals(functional_currency))
    except CurrencyPrecisionError as exc:
        raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc


def _inventory_value_in_functional_currency(document: Any, amount: Decimal) -> Decimal:
    """Convert an inbound inventory value into the single stock-ledger currency.

    Refs: #758

    ``transaction_currency`` es obligatoria; el contrato de moneda la exige
    antes de llegar al posting (``_document_contexts`` valida aguas arriba).
    Si falta, se rechaza explicitamente en lugar de inferir desde
    ``base_currency`` o la moneda funcional.
    """
    functional_currency = _inventory_currency(document)
    transaction_currency = getattr(document, "transaction_currency", None)
    if not transaction_currency:
        raise PostingError(_("El documento requiere moneda transaccional explicita para valorar inventario."))
    if not functional_currency:
        raise PostingError(_("El documento de inventario requiere una moneda funcional configurada."))
    if transaction_currency == functional_currency:
        return _quantize_inventory_value(document, amount)
    document_rate = _decimal_value(getattr(document, "exchange_rate", None))
    rate = (
        document_rate
        if functional_currency == getattr(document, "base_currency", None) and document_rate > 0
        else _lookup_exchange_rate(transaction_currency, functional_currency, _posting_date_for(document))
    )
    return _to_company_currency(amount, rate, functional_currency)


def _inventory_ledger_context(context: LedgerContext, document: Any) -> LedgerContext:
    """Value functional-currency inventory costs in the destination ledger currency."""
    functional_currency = _inventory_currency(document)
    if not functional_currency or functional_currency == context.company_currency:
        return _ledger_context_with_currency(context, functional_currency, Decimal("1"))
    assert context.company_currency is not None
    return _ledger_context_with_currency(
        context,
        functional_currency,
        _lookup_exchange_rate(functional_currency, context.company_currency, context.posting_date),
    )


def _persist_stock_book_valuations(document: Any, movements: Sequence[StockLedgerEntry]) -> None:
    """Persist each stock movement's rounded value in every active book."""
    if not movements:
        return
    database.session.flush()
    contexts = [_inventory_ledger_context(context, document) for context in _document_contexts(document)]
    for context in contexts:
        rate = _decimal_value(context.exchange_rate)
        if rate <= 0:
            raise _invalid_exchange_rate_error()
        for movement in movements:
            database.session.add(
                StockLedgerBookEntry(
                    stock_ledger_entry_id=movement.id,
                    ledger_id=context.ledger_id,
                    posting_date=movement.posting_date,
                    book_currency=context.company_currency,
                    book_amount=_to_company_currency(
                        _decimal_value(movement.stock_value_difference), rate, context.company_currency
                    ),
                    exchange_rate=quantize_exchange_rate(rate),
                )
            )


def _persist_stock_book_reversals(
    original_movements: Sequence[StockLedgerEntry], reversals: Sequence[StockLedgerEntry]
) -> None:
    """Append exact book-currency countervalues for stock cancellation rows."""
    database.session.flush()
    reversal_by_original = {str(reversal.reversal_of): reversal for reversal in reversals}
    original_ids = [movement.id for movement in original_movements if movement.id]
    original_values = database.session.execute(
        select(StockLedgerBookEntry).where(StockLedgerBookEntry.stock_ledger_entry_id.in_(original_ids))
    ).scalars()
    values_by_original: dict[str, list[StockLedgerBookEntry]] = {}
    for original_value in original_values:
        original_id = str(original_value.stock_ledger_entry_id)
        values_by_original.setdefault(original_id, []).append(original_value)
        reversal = reversal_by_original.get(original_id)
        if reversal is None:
            continue
        database.session.add(
            StockLedgerBookEntry(
                stock_ledger_entry_id=reversal.id,
                ledger_id=original_value.ledger_id,
                posting_date=reversal.posting_date,
                book_currency=original_value.book_currency,
                book_amount=-_decimal_value(original_value.book_amount),
                exchange_rate=original_value.exchange_rate,
            )
        )
    ledger_sets = {frozenset(row.ledger_id for row in rows) for rows in values_by_original.values()}
    if len(values_by_original) != len(original_movements) or len(ledger_sets) != 1 or not ledger_sets:
        raise PostingError(_("No se puede reversar el inventario sin su valoración original por libro."))


def _lookup_exchange_rate_details(origin: str, destination: str, posting_date: Any) -> tuple[Decimal, date | None]:
    """Resuelve la tasa hist?rica aplicable y la fecha real de su fila."""
    from cacao_accounting.document_flow.currency_resolver import (
        InvalidConversionDateError,
        InvalidConversionRateError,
        MissingConversionRateError,
        lookup_conversion_rate_details,
    )

    try:
        return lookup_conversion_rate_details(origin, destination, posting_date)
    except InvalidConversionDateError as exc:
        raise PostingError(str(exc)) from exc
    except InvalidConversionRateError as exc:
        raise _invalid_exchange_rate_error() from exc
    except MissingConversionRateError as exc:
        raise MissingExchangeRateError(str(exc)) from exc


def _lookup_exchange_rate(origin: str, destination: str, posting_date: Any) -> Decimal:
    """Resuelve la tasa histórica aplicable en o antes de ``posting_date``."""
    return _lookup_exchange_rate_details(origin, destination, posting_date)[0]


def _add_entries(entries: list[GLEntry]) -> list[GLEntry]:
    """Valida, mapea y persiste líneas GL balanceadas."""
    if not entries:
        return []
    from cacao_accounting.contabilidad.ledger_mapping_service import LedgerMappingError, apply_ledger_mappings

    try:
        entries = apply_ledger_mappings(entries)
    except LedgerMappingError as exc:
        raise PostingError(str(exc)) from exc
    _assert_entries_balance(entries)
    for entry in entries:
        try:
            validate_gl_account_usage(entry.account_id, entry.voucher_type, entry.reference_type)
        except DefaultAccountError as exc:
            raise PostingError(str(exc)) from exc
    _lock_bank_candidate_scopes(entries)
    database.session.add_all(entries)
    return entries


def _lock_bank_candidate_scopes(entries: list[GLEntry]) -> None:
    """Serializa altas GL que pueden convertirse en candidatos bancarios."""
    from cacao_accounting.database import BankAccount
    from cacao_accounting.default_scope import lock_default_scopes

    account_ids = {str(entry.account_id) for entry in entries if entry.account_id}
    scopes: set[tuple[str, str]] = set()
    for entry in entries:
        if entry.company and getattr(entry, "bank_account_id", None):
            scopes.add((str(entry.company), str(entry.bank_account_id)))
    if account_ids:
        bank_accounts = database.session.execute(
            database.select(BankAccount).where(BankAccount.gl_account_id.in_(account_ids))
        ).scalars()
        for bank_account in bank_accounts:
            if bank_account.company:
                scopes.add((str(bank_account.company), str(bank_account.id)))
    if scopes:
        lock_default_scopes("bank_auto_reconcile", list(scopes))


def _post_with_calculation_engine_payload(document: Any, ledger_code: str | None = None) -> EnginePostingResult | None:
    """Post supported documents through the accounting-engine integration."""
    from cacao_accounting.accounting_engine.document_builders import (
        CalculationContextBuilderError,
        build_calculation_context,
    )
    from cacao_accounting.accounting_engine.gl_posting_builder import post_proforma_to_gl
    from cacao_accounting.accounting_engine.orchestrator.event_orchestrator import BusinessEventOrchestrator

    try:
        context = build_calculation_context(document)
    except CalculationContextBuilderError as exc:
        raise PostingError(str(exc)) from exc
    if context is None:
        return None
    try:
        results = BusinessEventOrchestrator().handle_event(context)
    except ValueError as exc:
        raise PostingError(str(exc)) from exc
    calculation_errors = [message for result in results.values() for message in getattr(result, "errors", [])]
    if calculation_errors:
        raise PostingError(" ".join(calculation_errors))
    proforma = results.get("proforma")
    if proforma is None:
        return None
    entries = post_proforma_to_gl(document=document, context=context, proforma=proforma, ledger_code=ledger_code)
    return EnginePostingResult(entries=entries, results=results)


def _post_with_calculation_engine(document: Any, ledger_code: str | None = None) -> list[GLEntry] | None:
    """Post supported documents through the accounting-engine integration."""
    payload = _post_with_calculation_engine_payload(document, ledger_code=ledger_code)
    return payload.entries if payload is not None else None


def _signed_amount(document: Any, amount: Decimal) -> Decimal:
    return -amount if getattr(document, "is_return", False) or getattr(document, "is_reversal", False) else amount


def _normal_entries_for_amount(
    *,
    context: LedgerContext,
    debit_account_id: str,
    credit_account_id: str,
    amount: Decimal,
    party_type: str | None = None,
    party_id: str | None = None,
    cost_center_code: str | None = None,
    unit_code: str | None = None,
    project_code: str | None = None,
    debit_bank_account_id: str | None = None,
    credit_bank_account_id: str | None = None,
    debit_remarks: str | None = None,
    credit_remarks: str | None = None,
) -> list[GLEntry]:
    if amount > 0:
        return [
            _create_gl_entry(
                context=context,
                params=GLEntryParams(
                    account_id=debit_account_id,
                    debit=amount,
                    credit=Decimal("0"),
                    party_type=party_type if not debit_bank_account_id else None,
                    party_id=party_id if not debit_bank_account_id else None,
                    bank_account_id=debit_bank_account_id,
                    cost_center_code=cost_center_code,
                    unit_code=unit_code,
                    project_code=project_code,
                    entry_remarks=debit_remarks,
                ),
            ),
            _create_gl_entry(
                context=context,
                params=GLEntryParams(
                    account_id=credit_account_id,
                    debit=Decimal("0"),
                    credit=amount,
                    party_type=party_type if not credit_bank_account_id else None,
                    party_id=party_id if not credit_bank_account_id else None,
                    bank_account_id=credit_bank_account_id,
                    cost_center_code=cost_center_code,
                    unit_code=unit_code,
                    project_code=project_code,
                    entry_remarks=credit_remarks,
                ),
            ),
        ]
    if amount < 0:
        reversed_amount = abs(amount)
        return [
            _create_gl_entry(
                context=context,
                params=GLEntryParams(
                    account_id=credit_account_id,
                    debit=reversed_amount,
                    credit=Decimal("0"),
                    party_type=party_type if not credit_bank_account_id else None,
                    party_id=party_id if not credit_bank_account_id else None,
                    bank_account_id=credit_bank_account_id,
                    cost_center_code=cost_center_code,
                    unit_code=unit_code,
                    project_code=project_code,
                    entry_remarks=credit_remarks,
                ),
            ),
            _create_gl_entry(
                context=context,
                params=GLEntryParams(
                    account_id=debit_account_id,
                    debit=Decimal("0"),
                    credit=reversed_amount,
                    party_type=party_type if not debit_bank_account_id else None,
                    party_id=party_id if not debit_bank_account_id else None,
                    bank_account_id=debit_bank_account_id,
                    cost_center_code=cost_center_code,
                    unit_code=unit_code,
                    project_code=project_code,
                    entry_remarks=debit_remarks,
                ),
            ),
        ]
    return []


def _invoice_items_total(items: Sequence[Any], document: Any) -> Decimal:
    total = sum((_decimal_value(getattr(item, "amount", None)) for item in items), Decimal("0"))
    signed_total = _signed_amount(document, total)
    if signed_total == 0:
        raise PostingError(_("El total del documento es cero y no puede contabilizarse."))
    return signed_total


def _create_receivable_entry(
    *,
    context: LedgerContext,
    receivable_account_id: str,
    amount: Decimal,
    party_id: str,
) -> GLEntry:
    is_receivable = amount > 0
    return _create_gl_entry(
        context=context,
        params=GLEntryParams(
            account_id=receivable_account_id,
            debit=amount if is_receivable else Decimal("0"),
            credit=Decimal("0") if is_receivable else abs(amount),
            party_type="customer",
            party_id=party_id,
            entry_remarks="Cuentas por cobrar",
        ),
    )


def _create_income_entry(
    *,
    context: LedgerContext,
    income_account_id: str,
    amount: Decimal,
    item_name: str | None,
    item_code: str | None,
) -> GLEntry:
    is_income = amount > 0
    return _create_gl_entry(
        context=context,
        params=GLEntryParams(
            account_id=income_account_id,
            debit=Decimal("0") if is_income else abs(amount),
            credit=amount if is_income else Decimal("0"),
            entry_remarks=item_name or item_code,
        ),
    )


def _create_expense_entry(
    *,
    context: LedgerContext,
    expense_account_id: str,
    amount: Decimal,
    item_name: str | None,
    item_code: str | None,
) -> GLEntry:
    is_expense = amount > 0
    return _create_gl_entry(
        context=context,
        params=GLEntryParams(
            account_id=expense_account_id,
            debit=amount if is_expense else Decimal("0"),
            credit=Decimal("0") if is_expense else abs(amount),
            entry_remarks=item_name or item_code,
        ),
    )


def _create_payable_entry(
    *,
    context: LedgerContext,
    payable_account_id: str,
    amount: Decimal,
    party_id: str,
) -> GLEntry:
    is_payable = amount > 0
    return _create_gl_entry(
        context=context,
        params=GLEntryParams(
            account_id=payable_account_id,
            debit=Decimal("0") if is_payable else abs(amount),
            credit=amount if is_payable else Decimal("0"),
            party_type="supplier",
            party_id=party_id,
            entry_remarks="Cuentas por pagar",
        ),
    )


def _monetary_note_tax_lines(
    document: Any,
) -> tuple[list[tuple[Any, Decimal, str]], Decimal]:
    """Resuelve las líneas fiscales de una nota monetaria y su total."""
    from cacao_accounting.fiscal_persistence_service import load_document_fiscal_lines

    document_type = str(getattr(document, "document_type", None) or "")
    persisted = load_document_fiscal_lines(document_type, str(getattr(document, "id", "")))
    normalized: list[tuple[Any, Decimal, str]] = []
    tax_total = Decimal("0")
    for tax_line in persisted:
        amount = abs(_decimal_value(getattr(tax_line, "amount", None)))
        if amount <= 0:
            continue
        account_id = getattr(tax_line, "account_id", None)
        if not account_id:
            raise PostingError(_("Falta la cuenta contable del impuesto de la nota monetaria."))
        normalized.append((tax_line, amount, str(account_id)))
        tax_total += -amount if tax_line.tax_type in {"withholding", "deduction"} else amount
    if normalized:
        return normalized, tax_total
    fallback_total = abs(_decimal_value(getattr(document, "tax_total", None)))
    if fallback_total <= 0:
        return [], Decimal("0")
    raise PostingError(_("La nota monetaria no conserva su detalle fiscal."))


def _monetary_note_party_account(document: Any, company: str, sales_note: bool) -> str:
    """Resuelve la cuenta de cartera o proveedor para la nota monetaria."""
    if sales_note:
        return _require_account(
            _resolve_party_account_id(document.customer_id, company, receivable=True),
            "No existe cuenta por cobrar configurada para el cliente.",
        )
    return _require_account(
        _resolve_party_account_id(document.supplier_id, company, receivable=False),
        "No existe cuenta por pagar configurada para el proveedor.",
    )


def _append_monetary_note_context_entries(
    entries: list[GLEntry],
    context: LedgerContext,
    *,
    document: Any,
    sales_note: bool,
    credit_note: bool,
    total: Decimal,
    base_amount: Decimal,
    tax_lines: list[tuple[Any, Decimal, str]],
    discount_account_id: str,
    party_account_id: str,
) -> None:
    """Agrega las líneas GL de una nota monetaria para un libro."""
    if sales_note:
        entries.append(
            _create_receivable_entry(
                context=context,
                receivable_account_id=party_account_id,
                amount=-total if credit_note else total,
                party_id=document.customer_id,
            )
        )
        discount_debit = base_amount if credit_note else Decimal("0")
        discount_credit = Decimal("0") if credit_note else base_amount
        tax_debit = credit_note
    else:
        entries.append(
            _create_payable_entry(
                context=context,
                payable_account_id=party_account_id,
                amount=-total if credit_note else total,
                party_id=document.supplier_id,
            )
        )
        discount_debit = Decimal("0") if credit_note else base_amount
        discount_credit = base_amount if credit_note else Decimal("0")
        tax_debit = not credit_note
    if base_amount:
        entries.append(
            _create_gl_entry(
                context=context,
                params=GLEntryParams(
                    account_id=discount_account_id,
                    debit=discount_debit,
                    credit=discount_credit,
                    reference_type=MONETARY_NOTE_ADJUSTMENT_REFERENCE,
                    entry_remarks=_("Descuento sobre ventas") if sales_note else _("Descuento sobre compras"),
                ),
            )
        )
    _append_monetary_note_tax_entries(entries, context, tax_lines=tax_lines, tax_debit=tax_debit)


def _append_monetary_note_tax_entries(
    entries: list[GLEntry],
    context: LedgerContext,
    *,
    tax_lines: list[tuple[Any, Decimal, str]],
    tax_debit: bool,
) -> None:
    """Agrega las entradas GL de impuestos de la nota monetaria."""
    for tax_line, amount, account_id in tax_lines:
        debit_tax = not tax_debit if getattr(tax_line, "tax_type", None) in {"withholding", "deduction"} else tax_debit
        entries.append(
            _create_gl_entry(
                context=context,
                params=GLEntryParams(
                    account_id=account_id,
                    debit=amount if debit_tax else Decimal("0"),
                    credit=Decimal("0") if debit_tax else amount,
                    entry_remarks=_("Impuesto de nota monetaria"),
                ),
            )
        )


def _post_monetary_note(document: Any, ledger_code: str | None = None) -> list[GLEntry]:
    """Contabiliza una nota monetaria contra la cuenta de descuento y el mayor."""
    from cacao_accounting.monetary_notes import default_discount_account_id, is_credit_note, is_sales_note

    company = _company_for(document)
    document_type = str(getattr(document, "document_type", None) or "")
    sales_note = is_sales_note(document_type)
    credit_note = is_credit_note(document_type)
    total = abs(_decimal_value(getattr(document, "grand_total", None)))
    if total <= 0:
        raise PostingError(_("La nota monetaria debe tener un monto mayor que cero."))
    discount_account_id = _require_account(
        getattr(document, "adjustment_account_id", None) or default_discount_account_id(company, document_type),
        _("Falta la cuenta de descuento configurada para la compañía."),
    )
    tax_lines, tax_total = _monetary_note_tax_lines(document)
    base_amount = total - tax_total
    if base_amount < 0:
        raise PostingError(_("Los impuestos de la nota superan el monto total del documento."))
    party_account_id = _monetary_note_party_account(document, company, sales_note)
    entries: list[GLEntry] = []
    contexts = _document_contexts(document, ledger_code=ledger_code)
    for context in contexts:
        _append_monetary_note_context_entries(
            entries,
            context,
            document=document,
            sales_note=sales_note,
            credit_note=credit_note,
            total=total,
            base_amount=base_amount,
            tax_lines=tax_lines,
            discount_account_id=discount_account_id,
            party_account_id=party_account_id,
        )
    entries = append_book_rounding_entries(entries, contexts, document)
    result = _add_entries(entries)
    from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

    refresh_outstanding_amount_cache(document)
    return result


def _tax_result_for_document(document: Any, items: Sequence[Any]) -> TaxCalculationResult | None:
    """Lee el resultado fiscal canónico, priorizando el snapshot confirmado."""
    from cacao_accounting.fiscal_resolution_service import calculate_document_fiscal_result

    item_list = list(items)
    setattr(document, "_tax_items", item_list)
    result = calculate_document_fiscal_result(
        document,
        item_list,
        company=getattr(document, "company", None),
        include_snapshot=True,
    )
    if not result.tax_lines and not result.errors:
        return None
    if result.errors:
        raise PostingError("; ".join(result.errors))
    return tax_calculation_result_from_fiscal(result)


def _signed_tax_delta(document: Any, tax_result: TaxCalculationResult | None) -> Decimal:
    if tax_result is None:
        return Decimal("0")
    return _signed_amount(document, tax_result.payable_delta)


def _tax_gl_entry_params(account_id: str, amount: Decimal, tax_line: Any, is_deductive: bool) -> GLEntryParams:
    if is_deductive:
        debit = abs(amount) if amount > 0 else Decimal("0")
        credit = abs(amount) if amount < 0 else Decimal("0")
    else:
        debit = abs(amount) if amount < 0 else Decimal("0")
        credit = abs(amount) if amount > 0 else Decimal("0")
    return GLEntryParams(account_id=account_id, debit=debit, credit=credit, entry_remarks=tax_line.name)


def _append_tax_entries(
    *,
    entries: list[GLEntry],
    context: LedgerContext,
    document: Any,
    tax_result: TaxCalculationResult | None,
    default_account_attr: str,
    error_message: str,
) -> None:
    if tax_result is None:
        return
    company = _company_for(document)
    defaults = _company_defaults(company)
    for tax_line in tax_result.lines:
        if tax_line.is_inclusive or tax_line.amount == 0:
            continue
        default_account_id = getattr(defaults, default_account_attr, None) if defaults else None
        account_id = _require_company_account(
            tax_line.account_id or default_account_id,
            company,
            error_message,
        )
        amount = _signed_amount(document, tax_line.amount)
        is_deductive = tax_line.behavior == "deductive"
        tax_params = _tax_gl_entry_params(
            account_id=account_id,
            amount=amount,
            tax_line=tax_line,
            is_deductive=is_deductive,
        )
        entries.append(_create_gl_entry(context=context, params=tax_params))


def _append_sales_tax_entries(
    *,
    entries: list[GLEntry],
    context: LedgerContext,
    document: SalesInvoice,
    tax_result: TaxCalculationResult | None,
) -> None:
    _append_tax_entries(
        entries=entries,
        context=context,
        document=document,
        tax_result=tax_result,
        default_account_attr="default_sales_tax_account_id",
        error_message="Falta la cuenta contable de impuesto de venta.",
    )


def _append_purchase_tax_entries(
    *,
    entries: list[GLEntry],
    context: LedgerContext,
    document: PurchaseInvoice,
    tax_result: TaxCalculationResult | None,
) -> None:
    _append_tax_entries(
        entries=entries,
        context=context,
        document=document,
        tax_result=tax_result,
        default_account_attr="default_purchase_tax_account_id",
        error_message="Falta la cuenta contable de impuesto de compra.",
    )


def post_sales_invoice(document: SalesInvoice, ledger_code: str | None = None) -> list[GLEntry]:
    """Genera GL para una factura o nota de venta aprobada."""
    from cacao_accounting.approval_engine import assert_execution_authorized
    from cacao_accounting.document_flow.validation import validate_sales_invoice_document_type

    assert_execution_authorized(document)
    validate_sales_invoice_document_type(document.document_type)
    if _has_active_gl_entries(document):
        raise PostingError(_ERROR_YA_TIENE_ENTRADAS_GL)
    if getattr(document, "docstatus", 0) != 1:
        raise PostingError(_("Solo se puede contabilizar una factura de venta aprobada."))
    if getattr(document, "is_monetary_adjustment", False):
        return _post_monetary_note(document, ledger_code=ledger_code)

    company = _company_for(document)
    receivable_account_id = _require_account(
        _resolve_party_account_id(document.customer_id, company, receivable=True),
        "No existe cuenta por cobrar configurada para el cliente.",
    )
    items = database.session.execute(select(SalesInvoiceItem).filter_by(sales_invoice_id=document.id)).scalars().all()
    if not items:
        raise PostingError(_("La factura de venta no contiene lineas para contabilizar."))

    result = _post_with_calculation_engine(document, ledger_code=ledger_code)
    if result is not None:
        _update_grand_total_if_needed(document, items)
        return result

    tax_result = _tax_result_for_document(document, items)
    entries: list[GLEntry] = []
    contexts = _document_contexts(document, ledger_code=ledger_code)
    for context in contexts:
        _add_sales_receivable_entry(entries, context, receivable_account_id, document, items, tax_result)
        _add_sales_income_entries(entries, context, company, document, items)
        _append_sales_tax_entries(entries=entries, context=context, document=document, tax_result=tax_result)

    entries = append_book_rounding_entries(entries, contexts, document)
    result = _add_entries(entries)
    _update_grand_total_if_needed(document, items)
    return result


def _update_grand_total_if_needed(document: SalesInvoice, items: Sequence[Any]) -> None:
    """Actualiza el grand_total del documento si no esta establecido."""
    if document.grand_total:
        return
    from cacao_accounting.document_flow.service import refresh_outstanding_amount_cache

    tax_result = _tax_result_for_document(document, items)
    document.grand_total = abs(_invoice_items_total(items, document) + _signed_tax_delta(document, tax_result))
    refresh_outstanding_amount_cache(document)


def _add_sales_receivable_entry(
    entries: list[GLEntry],
    context: LedgerContext,
    receivable_account_id: str,
    document: SalesInvoice,
    items: Sequence[Any],
    tax_result: TaxCalculationResult | None,
) -> None:
    """Agrega la entrada de receivable para una factura de venta."""
    amount_total = _invoice_items_total(items, document) + _signed_tax_delta(document, tax_result)
    entries.append(
        _create_receivable_entry(
            context=context,
            receivable_account_id=receivable_account_id,
            amount=amount_total,
            party_id=document.customer_id,
        )
    )


def _add_sales_income_entries(
    entries: list[GLEntry],
    context: LedgerContext,
    company: str,
    document: SalesInvoice,
    items: Sequence[Any],
) -> None:
    """Agrega las entradas de ingreso por cada item de la factura de venta."""
    for item in items:
        amount = _signed_amount(document, _decimal_value(getattr(item, "amount", None)))
        if amount == 0:
            continue
        income_account_id = _require_account(
            _account_id_for_item(item, company, "income"),
            "Falta la cuenta de ingresos para una linea de factura de venta.",
        )
        entries.append(
            _create_income_entry(
                context=context,
                income_account_id=income_account_id,
                amount=amount,
                item_name=getattr(item, "item_name", None),
                item_code=getattr(item, "item_code", None),
            )
        )


def post_purchase_invoice(document: PurchaseInvoice, ledger_code: str | None = None) -> list[GLEntry]:
    """Genera GL para una factura o nota de compra aprobada."""
    from cacao_accounting.approval_engine import assert_execution_authorized

    assert_execution_authorized(document)
    if _has_active_gl_entries(document):
        raise PostingError(_ERROR_YA_TIENE_ENTRADAS_GL)
    if getattr(document, "docstatus", 0) != 1:
        raise PostingError(_("Solo se puede contabilizar una factura de compra aprobada."))
    if getattr(document, "is_monetary_adjustment", False):
        return _post_monetary_note(document, ledger_code=ledger_code)
    if getattr(document, "import_landed_cost_id", None) and getattr(document, "document_type", None) != "purchase_credit_note":
        from cacao_accounting.compras.landed_cost_closure import shipment_is_administratively_closed

        if shipment_is_administratively_closed(str(document.import_landed_cost_id)):
            raise PostingError(
                _("El expediente está cerrado administrativamente; no se pueden agregar nuevas facturas de cargos.")
            )

    company = _company_for(document)
    payable_account_id = _require_account(
        _resolve_party_account_id(document.supplier_id, company, receivable=False),
        "No existe cuenta por pagar configurada para el proveedor.",
    )
    items = (
        database.session.execute(select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=document.id, is_superseded=False))
        .scalars()
        .all()
    )
    if not items:
        raise PostingError(_("La factura de compra no contiene lineas para contabilizar."))

    tax_result = _tax_result_for_document(document, items)
    item_amount_total = _invoice_items_total(items, document)
    amount_total = item_amount_total + _signed_tax_delta(document, tax_result)
    if (
        getattr(document, "purchase_receipt_id", None)
        or getattr(document, "purchase_order_id", None)
        or _purchase_invoice_receipt_ids(document)
    ):
        _record_purchase_reconciliation(document, abs(item_amount_total))
    if getattr(document, "purchase_order_id", None) and not getattr(document, "purchase_receipt_id", None):
        # A 2-way invoice may be approved after one or more partial receipts.
        # Allocate it to those already-posted receipts immediately; later
        # receipts will consume only the remaining invoice quantity.
        from cacao_accounting.compras.purchase_reconciliation_service import allocate_purchase_invoice_receipt_lines

        posted_receipts = database.session.execute(
            select(PurchaseReceipt)
            .where(
                PurchaseReceipt.company == document.company,
                PurchaseReceipt.purchase_order_id == document.purchase_order_id,
                PurchaseReceipt.docstatus == 1,
                PurchaseReceipt.is_return.is_(False),
            )
            .order_by(PurchaseReceipt.posting_date, PurchaseReceipt.id)
        ).scalars()
        for receipt in posted_receipts:
            allocate_purchase_invoice_receipt_lines(receipt.id, document.id)

    if getattr(document, "document_type", None) == "purchase_credit_note" and getattr(document, "reversal_of", None):
        from cacao_accounting.compras.purchase_reconciliation_service import (
            PurchaseReconciliationError,
            create_purchase_credit_note_allocations,
        )

        try:
            create_purchase_credit_note_allocations(document.id)
        except PurchaseReconciliationError as exc:
            raise PostingError(str(exc)) from exc

    engine_payload = _post_with_calculation_engine_payload(document, ledger_code=ledger_code)
    if engine_payload is not None:
        result = engine_payload.entries
        _persist_landed_cost_allocations(
            document=document,
            items=items,
            landed_cost_result=engine_payload.results.get("landed_cost"),
        )
    else:
        entries = _create_purchase_invoice_gl_entries(
            document=document,
            company=company,
            payable_account_id=payable_account_id,
            items=items,
            amount_total=amount_total,
            tax_result=tax_result,
            ledger_code=ledger_code,
        )
        result = _add_entries(entries)

    _update_purchase_grand_total(document, amount_total)
    _emit_purchase_invoice_event(document, company)
    from cacao_accounting.document_flow.service import refresh_source_caches_for_target

    refresh_source_caches_for_target("purchase_invoice", document.id)
    return result


def post_import_landed_cost(document: ImportLandedCost) -> list[GLEntry]:
    """Genera GL para un costo de importacion aprobado."""
    from cacao_accounting.approval_engine import assert_execution_authorized

    assert_execution_authorized(document)
    if _has_active_gl_entries(document):
        raise PostingError(_ERROR_YA_TIENE_ENTRADAS_GL)
    if getattr(document, "docstatus", 0) != 1:
        raise PostingError(_("Solo se puede contabilizar un costo de importacion aprobado."))
    charges = database.session.execute(select(ImportLandedCostCharge).filter_by(import_landed_cost_id=document.id)).scalars()
    if any(charge.accounting_treatment not in {"capitalizable_inventory_cost", "separate_tax_account"} for charge in charges):
        raise PostingError(_("El tratamiento contable del cargo de importación no es válido."))
    if not getattr(document, "purchase_order_id", None):
        raise PostingError(_("El costo de importación requiere una orden de compra."))
    from cacao_accounting.compras.services import link_existing_receipts_to_landed_cost

    link_existing_receipts_to_landed_cost(document)
    # Los costos del expediente de embarque se reconocen cuando la
    # mercancía se recibe físicamente; aprobar sus respaldos no crea GL,
    # CxP ni movimientos de inventario.
    return []


def _create_purchase_invoice_gl_entries(
    document: PurchaseInvoice,
    company: str,
    payable_account_id: str,
    items: Sequence[Any],
    amount_total: Decimal,
    tax_result: TaxCalculationResult | None,
    ledger_code: str | None,
) -> list[GLEntry]:
    """Crea las entradas GL para una factura de compra sin motor de calculo."""
    entries: list[GLEntry] = []
    contexts = _document_contexts(document, ledger_code=ledger_code)
    for context in contexts:
        _add_purchase_expense_entries(entries, context, company, document, items)
        _append_purchase_tax_entries(entries=entries, context=context, document=document, tax_result=tax_result)
        entries.append(
            _create_payable_entry(
                context=context,
                payable_account_id=payable_account_id,
                amount=amount_total,
                party_id=document.supplier_id,
            )
        )
    return append_book_rounding_entries(entries, contexts, document)


def _add_purchase_expense_entries(
    entries: list[GLEntry],
    context: LedgerContext,
    company: str,
    document: PurchaseInvoice,
    items: Sequence[Any],
) -> None:
    """Agrega las entradas de gasto por cada item de la factura de compra."""
    for item in items:
        amount = _signed_amount(document, _decimal_value(getattr(item, "amount", None)))
        if amount == 0:
            continue
        debit_account_type = "bridge" if getattr(document, "purchase_receipt_id", None) else "expense"
        debit_account_id = _require_account(
            _account_id_for_item(item, company, debit_account_type),
            "Falta la cuenta de gasto o cuenta puente para una linea de factura de compra.",
        )
        entries.append(
            _create_expense_entry(
                context=context,
                expense_account_id=debit_account_id,
                amount=amount,
                item_name=getattr(item, "item_name", None),
                item_code=getattr(item, "item_code", None),
            )
        )


def _update_purchase_grand_total(document: PurchaseInvoice, amount_total: Decimal) -> None:
    """Actualiza el grand_total del documento si no esta establecido."""
    from cacao_accounting.document_flow.service import refresh_outstanding_amount_cache

    if not document.grand_total:
        document.grand_total = abs(amount_total)
    refresh_outstanding_amount_cache(document)


def _emit_purchase_invoice_event(document: PurchaseInvoice, company: str) -> None:
    """Emitir el evento economico para factura de compra."""
    from cacao_accounting.compras.purchase_reconciliation_service import EventType, emit_economic_event

    emit_economic_event(
        event_type=EventType.INVOICE_RECEIVED,
        company=company,
        document_type="purchase_invoice",
        document_id=document.id,
        payload={
            "supplier_id": str(document.supplier_id),
            "posting_date": str(document.posting_date),
            "purchase_order_id": str(document.purchase_order_id) if document.purchase_order_id else None,
            "purchase_receipt_id": str(document.purchase_receipt_id) if document.purchase_receipt_id else None,
        },
    )


def _lock_payment_reconciliation_scope(document: PaymentEntry, company: str) -> None:
    """Serializa el pago con la conciliación automática de sus cuentas bancarias."""
    from cacao_accounting.default_scope import lock_default_scopes

    bank_scopes = [(company, None)]
    for account_id in (document.bank_account_id, document.target_bank_account_id):
        if account_id:
            bank_scopes.append((company, str(account_id)))
    lock_default_scopes("bank_auto_reconcile", bank_scopes)


def post_payment_entry(document: PaymentEntry, ledger_code: str | None = None) -> list[GLEntry]:
    """Genera GL para cobros, pagos y transferencias internas."""
    from cacao_accounting.approval_engine import assert_execution_authorized

    assert_execution_authorized(document)
    if _has_active_gl_entries(document):
        raise PostingError(_ERROR_YA_TIENE_ENTRADAS_GL)
    if getattr(document, "docstatus", 0) != 1:
        raise PostingError(_("Solo se puede contabilizar un pago aprobado."))

    company = _company_for(document)
    _validate_payment_bank_account_ownership(company, document)
    _validate_payment_treasury_account(company, document)
    _lock_payment_reconciliation_scope(document, company)
    amount = _decimal_value(document.paid_amount or document.received_amount)
    payment_type = getattr(document, "payment_type", "").lower()
    if amount < 0 or (amount == 0 and payment_type not in {"pay", "receive"}):
        raise PostingError(_("El monto del pago debe ser mayor que cero."))

    if payment_type in {"pay", "receive", "internal_transfer", "debit_note", "credit_note"}:
        return _post_payment_with_calculation_engine(document, payment_type, ledger_code)
    raise PostingError(_("Tipo de pago no soportado para contabilizacion."))


def _post_payment_with_calculation_engine(
    document: PaymentEntry,
    payment_type: str,
    ledger_code: str | None,
) -> list[GLEntry]:
    """Post a payment or transfer through the canonical calculation engine."""
    if payment_type in {"pay", "receive"}:
        from cacao_accounting.document_flow.payment import validate_payment_references_for_posting

        try:
            validate_payment_references_for_posting(document)
        except ValueError as exc:
            raise PostingError(str(exc)) from exc
    engine_payload = _post_with_calculation_engine_payload(document, ledger_code=ledger_code)
    if engine_payload is None or not engine_payload.entries:
        raise PostingError(_("No se pudo construir el contexto contable del documento."))
    if payment_type in {"pay", "receive"}:
        settlement = engine_payload.results.get("settlement")
        if settlement is None:
            raise PostingError(_("No se pudo construir el contexto contable del documento."))
        from cacao_accounting.withholding_service import create_withholding_certificate

        create_withholding_certificate(document, settlement)
    return engine_payload.entries


def _refresh_referenced_outstanding(document: PaymentEntry) -> None:
    """Sincroniza el saldo cacheado de las facturas referenciadas por el pago."""
    from cacao_accounting.document_flow.payment import (
        list_active_payment_references,
        refresh_outstanding_amount_cache,
    )

    for reference in list_active_payment_references(document):
        if not reference.reference_id:
            continue
        target_model = SalesInvoice if str(reference.reference_type).startswith("sales_") else PurchaseInvoice
        target = database.session.get(target_model, reference.reference_id)
        if target is not None:
            refresh_outstanding_amount_cache(target)


def _validate_payment_bank_account_ownership(company: str, document: PaymentEntry) -> None:
    """Reject payment bank dimensions owned by another company before any GL path."""
    for bank_account_id in (document.bank_account_id, document.target_bank_account_id):
        if not bank_account_id:
            continue
        bank_account = database.session.get(BankAccount, bank_account_id)
        if not bank_account or bank_account.company != company:
            raise PostingError(_("La cuenta bancaria debe pertenecer a la compañía del pago."))


def _expected_payment_account_kind(mode_of_payment: str) -> str | None:
    """Resuelve el tipo esperado de cuenta según el modo de pago."""
    match mode_of_payment:
        case "cash":
            return "cash"
        case "check" | "transfer":
            return "bank"
        case _:
            return None


def _validate_bank_account_treasury(company: str, currency: str, bank_account: BankAccount, expected_kind: str | None) -> None:
    """Revalidate a bank/cash account dimension and its linked GL account."""
    bank_gl = database.session.get(Accounts, bank_account.gl_account_id) if bank_account.gl_account_id else None
    account_kind = str(getattr(bank_account, "account_kind", "bank") or "bank").strip().lower()
    expected_gl_type = "cash" if (expected_kind or account_kind) == "cash" else "bank"
    if (
        not bank_account.is_active
        or bank_account.company != company
        or (expected_kind is not None and account_kind != expected_kind)
        or not bank_account.currency
        or bank_account.currency != currency
        or bank_gl is None
        or bank_gl.entity != company
        or bank_gl.account_type != expected_gl_type
        or not bank_gl.active
        or not bank_gl.enabled
        or bank_gl.group
        or not bank_gl.currency
        or bank_gl.currency != currency
    ):
        raise PostingError(_("La cuenta seleccionada del pago ya no es válida para la compañía y moneda."))


def _validate_gl_account_treasury(company: str, currency: str, account: Accounts | None, expected_gl_type: str) -> None:
    """Revalidate an explicit bank/cash GL leg resolved for a document."""
    if (
        account is None
        or account.entity != company
        or account.account_type != expected_gl_type
        or not account.active
        or not account.enabled
        or account.group
        or not account.currency
        or account.currency != currency
    ):
        raise PostingError(_("La cuenta seleccionada del pago ya no es válida para la compañía y moneda."))


def _validate_payment_treasury_account(company: str, document: PaymentEntry) -> None:
    """Revalidate the selected cash/bank account and its GL before payment posting."""
    payment_type = str(document.payment_type or "").lower()
    if payment_type not in {"pay", "receive"}:
        return
    currency = str(document.currency or "")
    mode_of_payment = str(document.mode_of_payment or "").strip().lower()
    expected_kind = _expected_payment_account_kind(mode_of_payment)
    expected_gl_type = "cash" if expected_kind == "cash" else "bank"

    bank_account = database.session.get(BankAccount, document.bank_account_id) if document.bank_account_id else None
    if bank_account is not None:
        _validate_bank_account_treasury(company, currency, bank_account, expected_kind)
        return

    # Los documentos generados por el motor documental pueden llegar con la
    # pata GL ya resuelta (cuenta bancaria predeterminada) sin dimensión de
    # cuenta. Se revalida la cuenta y se exige moneda explícita, sin inferirla.
    account_id = _resolve_bank_gl_account_id(document, payment_type == "receive")
    account = database.session.get(Accounts, account_id) if account_id else None
    _validate_gl_account_treasury(company, currency, account, expected_gl_type)


def _stock_item_for(line: Any) -> Item:
    item = database.session.get(Item, line.item_code)
    if item is None:
        item = database.session.execute(select(Item).filter_by(code=line.item_code)).scalars().first()
    if not item:
        raise PostingError(_("La linea de inventario referencia un item inexistente."))
    if item.item_type == "service" or not item.is_stock_item:
        raise PostingError(_("Solo los bienes inventariables pueden generar Stock Ledger."))
    uom_code = getattr(line, "uom", None)
    if uom_code:
        uom = database.session.execute(select(UOM).filter_by(code=uom_code)).scalars().first()
        if uom is None:
            raise PostingError(_("La unidad de medida %(uom)s no existe.") % {"uom": uom_code})
        if not uom.is_active:
            raise PostingError(
                _("La unidad de medida %(uom)s está inactiva y no puede usarse en una configuración nueva.")
                % {"uom": uom_code}
            )
    return item


def _line_qty(line: StockEntryItem) -> Decimal:
    from cacao_accounting.inventario.service import InventoryServiceError, convert_item_qty

    item = _stock_item_for(line)
    qty = _decimal_value(line.qty_in_base_uom)
    raw_qty = _decimal_value(line.qty)
    if qty <= 0 and raw_qty > 0:
        try:
            qty = convert_item_qty(line.item_code, raw_qty, line.uom, item.default_uom)
        except InventoryServiceError as exc:
            raise PostingError(str(exc)) from exc
    if qty < 0 or raw_qty < 0:
        raise PostingError(_("La cantidad de inventario no puede ser negativa."))
    amount = _decimal_value(line.amount)
    if qty == 0 and amount == 0:
        raise PostingError(_("La línea de inventario debe tener una cantidad o un monto mayor que cero."))
    line.qty_in_base_uom = qty
    return qty


def _line_rate(line: StockEntryItem) -> Decimal:
    """Calcula la tasa de valoración para una línea de inventario.

    Incluye item_code en mensajes de error para facilitar la depuración
    cuando hay múltiples líneas de inventario en un documento.
    """
    rate = _decimal_value(line.valuation_rate or line.basic_rate)
    qty_in_base_uom = _line_qty(line)
    raw_qty = _decimal_value(line.qty)
    amount = _decimal_value(line.amount)
    if amount > 0 and qty_in_base_uom <= 0:
        raise PostingError(
            _("La linea de inventario %(item_code)s requiere cantidad para valorar el monto.") % {"item_code": line.item_code}
        )
    if rate > 0 and raw_qty > 0 and raw_qty != qty_in_base_uom:
        rate = rate * raw_qty / qty_in_base_uom
    if amount > 0 and qty_in_base_uom > 0:
        rate = amount / qty_in_base_uom
    if rate <= 0 and amount > 0 and qty_in_base_uom > 0:
        rate = amount / qty_in_base_uom
    if rate <= 0:
        raise PostingError(
            _("La linea de inventario %(item_code)s requiere tasa de valuacion.") % {"item_code": line.item_code}
        )
    return rate


def _line_qty_generic(line: Any) -> Decimal:
    from cacao_accounting.inventario.service import InventoryServiceError, convert_item_qty

    item = _stock_item_for(line)
    qty = _decimal_value(getattr(line, "qty_in_base_uom", None))
    raw_qty = _decimal_value(getattr(line, "qty", None))
    if qty <= 0 and raw_qty > 0:
        try:
            qty = convert_item_qty(
                getattr(line, "item_code"),
                raw_qty,
                getattr(line, "uom", None) or item.default_uom,
                item.default_uom,
            )
        except InventoryServiceError as exc:
            raise PostingError(str(exc)) from exc
    if qty < 0 or raw_qty < 0:
        raise PostingError(_("La cantidad de inventario no puede ser negativa."))
    amount = _decimal_value(getattr(line, "amount", None))
    if qty == 0 and amount == 0:
        raise PostingError(_("La línea de inventario debe tener una cantidad o un monto mayor que cero."))
    if hasattr(line, "qty_in_base_uom"):
        line.qty_in_base_uom = qty
    return qty


def _line_rate_generic(line: Any) -> Decimal:
    """Calcula la tasa de valoración para una línea de inventario (genérica).

    Incluye item_code en mensajes de error para facilitar la depuración
    cuando hay múltiples líneas de inventario en un documento.
    """
    rate = _decimal_value(getattr(line, "valuation_rate", None) or getattr(line, "rate", None))
    qty_in_base_uom = _line_qty_generic(line)
    raw_qty = _decimal_value(getattr(line, "qty", None))
    amount = _decimal_value(getattr(line, "amount", None))
    if amount > 0 and qty_in_base_uom <= 0:
        item_code = getattr(line, "item_code", "desconocido")
        raise PostingError(
            _("La linea de inventario %(item_code)s requiere cantidad para valorar el monto.") % {"item_code": item_code}
        )
    if rate > 0 and raw_qty > 0 and raw_qty != qty_in_base_uom:
        rate = rate * raw_qty / qty_in_base_uom
    if amount > 0 and qty_in_base_uom > 0:
        rate = amount / qty_in_base_uom
    if rate <= 0 and amount > 0 and qty_in_base_uom > 0:
        rate = amount / qty_in_base_uom
    if rate <= 0:
        item_code = getattr(line, "item_code", "desconocido")
        raise PostingError(_("La linea de inventario %(item_code)s requiere tasa de valuacion.") % {"item_code": item_code})
    return rate


def _valuation_method_for_company(company_code: str) -> str:
    entity = database.session.execute(select(Entity).filter_by(code=company_code).with_for_update()).scalars().first()
    if not entity:
        raise PostingError(_("La compañía no existe."))
    return (entity.valuation_method or "moving_average").lower()


def _consume_valuation_layer(queue: list, remaining: Decimal) -> Decimal:
    """Consume cantidad desde el frente FIFO; entradas son ``[layer_id, qty, rate, attr]``."""
    while remaining > 0 and queue:
        available_qty = queue[0][1]
        consumed_qty = min(available_qty, remaining)
        remaining -= consumed_qty
        _consume_entry_attribution(queue[0], consumed_qty, available_qty)
        queue[0][1] = available_qty - consumed_qty
        if queue[0][1] <= 0:
            queue.pop(0)
    return remaining


def _consume_entry_attribution(entry: list, consumed_qty: Decimal, qty_before: Decimal) -> dict[str, Decimal]:
    """Reparte la atribución de costo capitalizado consumida y deja el remanente."""
    attribution = entry[3] if len(entry) > 3 else {}
    if not attribution or qty_before <= 0:
        return {}
    if consumed_qty >= qty_before:
        entry[3] = {}
        return dict(attribution)
    ratio = consumed_qty / qty_before
    consumed: dict[str, Decimal] = {}
    remaining: dict[str, Decimal] = {}
    for layer_id, amount in attribution.items():
        part = amount * ratio
        consumed[layer_id] = part
        remaining[layer_id] = amount - part
    entry[3] = remaining
    return consumed


def _consume_pinned_layer(queue: list, source_layer_id: str | None, remaining: Decimal) -> Decimal:
    """Consume primero de la capa origen fijada; el excedente sigue el orden FIFO.

    Fijar cada consumo a su capa real impide que un receipt retroactivo
    insertado despues del consumo reescriba la composicion ya publicada
    (AUDIT-004).
    """
    if source_layer_id is not None:
        for index, entry in enumerate(queue):
            if entry[0] == source_layer_id and entry[1] > 0:
                consumed_qty = min(entry[1], remaining)
                remaining -= consumed_qty
                _consume_entry_attribution(entry, consumed_qty, entry[1])
                entry[1] -= consumed_qty
                if entry[1] <= 0:
                    queue.pop(index)
                break
    if remaining > 0:
        remaining = _consume_valuation_layer(queue, remaining)
    return remaining


def _apply_value_only_layer(queue: list, layer_value: Decimal, layer_id: str | None) -> None:
    """Distribuye una capa de solo valor y registra el share de costo capitalizado."""
    total_qty = sum((entry[1] for entry in queue), Decimal("0"))
    if total_qty <= 0:
        return
    adjustment_rate = layer_value / total_qty
    for entry in queue:
        entry[2] += adjustment_rate
        if len(entry) <= 3:
            entry.append({})
        if layer_id:
            share = layer_value * entry[1] / total_qty
            entry[3][layer_id] = entry[3].get(layer_id, Decimal("0")) + share


def _process_valuation_layer(
    queue: list,
    negative_balance: Decimal,
    qty: Decimal,
    rate: Decimal,
    layer_value: Decimal,
    layer_id: str | None = None,
    source_layer_id: str | None = None,
    landed_costs: dict[str, Decimal] | None = None,
) -> tuple[list, Decimal, bool]:
    """Apply one valuation layer and report whether the caller should continue."""
    if qty == 0 and layer_value != 0 and queue:
        _apply_value_only_layer(queue, layer_value, layer_id)
        return queue, negative_balance, True
    if qty > 0:
        original_qty = qty
        if negative_balance > 0:
            offset = min(qty, negative_balance)
            negative_balance -= offset
            qty -= offset
        if qty > 0:
            attribution = {key: value * qty / original_qty for key, value in (landed_costs or {}).items()}
            queue.append([layer_id, qty, rate, attribution])
        return queue, negative_balance, True
    if qty < 0:
        negative_balance += _consume_pinned_layer(queue, source_layer_id, abs(qty))
    return queue, negative_balance, True


def _receipt_layer_landed_costs(layers: Sequence[StockValuationLayer]) -> dict[str, Decimal]:
    """Load confirmed landed costs included in receipt layers in functional currency."""
    layer_ids = [
        str(layer.id) for layer in layers if layer.voucher_type == "purchase_receipt" and _decimal_value(layer.qty) > 0
    ]
    if not layer_ids:
        return {}
    rows = database.session.execute(
        select(LandedCostAllocation, PurchaseReceipt)
        .join(PurchaseReceipt, PurchaseReceipt.id == LandedCostAllocation.document_id)
        .where(
            LandedCostAllocation.document_type == "purchase_receipt",
            LandedCostAllocation.stock_valuation_layer_id.in_(layer_ids),
        )
    ).all()
    totals: dict[str, Decimal] = {}
    for allocation, receipt in rows:
        key = str(allocation.stock_valuation_layer_id)
        value = _inventory_value_in_functional_currency(receipt, _decimal_value(allocation.allocated_amount))
        totals[key] = totals.get(key, Decimal("0")) + value
    return totals


def _incoming_layer_landed_costs(layer: StockValuationLayer, receipt_costs: dict[str, Decimal]) -> dict[str, Decimal]:
    """Restore receipt and transfer attribution in the destination valuation queue."""
    if _decimal_value(layer.qty) <= 0:
        return {}
    receipt_cost = receipt_costs.get(str(layer.id), Decimal("0"))
    if receipt_cost:
        return {str(layer.id): receipt_cost}
    if layer.voucher_type != "stock_entry":
        return {}
    totals: dict[str, Decimal] = {}
    for detail in _parse_consumed_layers(layer) or []:
        for key, value in (detail.get("landed_costs") or {}).items():
            totals[str(key)] = totals.get(str(key), Decimal("0")) + _decimal_value(value)
    return totals


def _remaining_receipt_landed_costs(layer: StockValuationLayer, posting_date: date) -> dict[str, Decimal]:
    """Find receipt cost still present across all warehouses at the invoice date."""
    warehouses = database.session.execute(
        select(StockValuationLayer.warehouse)
        .where(StockValuationLayer.company == layer.company, StockValuationLayer.item_code == layer.item_code)
        .distinct()
    ).scalars()
    remaining: dict[str, Decimal] = {}
    stock_values: dict[str, Decimal] = {}
    for warehouse in warehouses:
        queue = _valuation_queue(layer.company, layer.item_code, warehouse, as_of_date=posting_date)
        amount = sum((_decimal_value(entry[3].get(str(layer.id))) for entry in queue), Decimal("0"))
        if amount:
            remaining[str(warehouse)] = amount
        value = sum((_decimal_value(entry[1]) * _decimal_value(entry[2]) for entry in queue), Decimal("0"))
        if value > 0:
            stock_values[str(warehouse)] = value
    receipt_cost = _receipt_layer_landed_costs([layer]).get(str(layer.id), Decimal("0"))
    total_value = sum(stock_values.values(), Decimal("0"))
    original_value = abs(_decimal_value(layer.remaining_stock_value)) or abs(_decimal_value(layer.stock_value_difference))
    if len(stock_values) <= 1 or receipt_cost <= 0 or total_value <= 0 or original_value <= 0:
        return remaining
    # Decisión del propietario en #2748: el cargo sigue la bodega de la
    # recepción. Un traslado no se redistribuye a la bodega de destino; el
    # responsable de almacén lo regulariza con la herramienta de ajuste de
    # valores. El cociente conserva la porción consumida (vendida) en el
    # cálculo del cierre.
    remaining_total = receipt_cost * min(total_value / original_value, Decimal("1"))
    return {str(layer.warehouse): remaining_total}


def _queue_landed_cost_totals(queue: list[list]) -> dict[str, Decimal]:
    """Sum remaining cost attributions before replaying one stock movement."""
    totals: dict[str, Decimal] = {}
    for entry in queue:
        for key, value in entry[3].items():
            totals[key] = totals.get(key, Decimal("0")) + _decimal_value(value)
    return totals


def _reconcile_average_landed_costs(queue: list[list], before: dict[str, Decimal], details: list[dict[str, Any]]) -> None:
    """Reapply recorded moving-average consumption across remaining stock layers."""
    consumed: dict[str, Decimal] = {}
    for detail in details:
        for key, value in (detail.get("landed_costs") or {}).items():
            consumed[str(key)] = consumed.get(str(key), Decimal("0")) + _decimal_value(value)
    total_qty = sum((_decimal_value(entry[1]) for entry in queue), Decimal("0"))
    if total_qty <= 0:
        return
    for entry in queue:
        qty = _decimal_value(entry[1])
        entry[3] = {key: (value - consumed.get(key, Decimal("0"))) * qty / total_qty for key, value in before.items()}


def _schedule_valuation_layers(layers: Sequence[Any]) -> list[tuple[tuple, Any]]:
    """Ordena capas para reconstruir la cola FIFO con composicion historica inmutable.

    Las capas de reversa (qty > 0 con ``source_layer_id``) comparten la clave de
    orden de su capa origen con secuencia posterior, de modo que la cancelacion
    devuelve cantidad y valor exactamente a la capa consumida sin alterar el
    costo FIFO de ventas posteriores (AUDIT-004).
    """
    scheduled: list[tuple[tuple, Any]] = []
    restore_sequence = 0
    for layer in layers:
        qty = _decimal_value(layer.qty)
        if qty > 0 and layer.source_layer_id:
            src_key = next(
                (key for key, candidate in scheduled if candidate.id == layer.source_layer_id),
                None,
            )
            if src_key is not None:
                restore_sequence += 1
                scheduled.append(((src_key[0], src_key[1], restore_sequence), layer))
                continue
        scheduled.append(((layer.posting_date, str(layer.id), 0), layer))
    scheduled.sort(key=lambda item: item[0])
    return scheduled


def _filter_batch_valuation_layers(
    layers: Sequence[StockValuationLayer],
    company: str,
    item_code: str,
    warehouse: str,
    batch_id: str,
) -> list[StockValuationLayer]:
    incoming = [
        layer
        for layer in layers
        if _layer_batch_id(layer, company=company, item_code=item_code, warehouse=warehouse) == str(batch_id)
        and _decimal_value(layer.qty) > 0
    ]
    incoming_ids = {str(layer.id) for layer in incoming}
    linked_ids = {
        str(layer.id)
        for layer in layers
        if layer.source_layer_id
        and (
            str(layer.source_layer_id) in incoming_ids
            or _layer_batch_id(layer, company=company, item_code=item_code, warehouse=warehouse) == str(batch_id)
        )
    }
    return [layer for layer in layers if str(layer.id) in (incoming_ids | linked_ids)]


def _valuation_queue(
    company: str,
    item_code: str,
    warehouse: str,
    batch_id: str | None = None,
    as_of_date: Any = None,
) -> list[list]:
    """Reconstruye la cola de capas disponibles ``[layer_id, qty, rate]``.

    Cuando se indica ``as_of_date`` excluye capas posteriores: una salida no
    puede valorarse con una recepción que todavía no existía a su fecha, pues
    ocultaría una falta histórica de existencias (#1214).
    """
    query = select(StockValuationLayer).filter_by(company=company, item_code=item_code, warehouse=warehouse)
    if as_of_date is not None:
        query = query.where(StockValuationLayer.posting_date <= as_of_date)
    layers = database.session.execute(query.order_by(StockValuationLayer.posting_date, StockValuationLayer.id)).scalars().all()
    if batch_id:
        layers = _filter_batch_valuation_layers(layers, company, item_code, warehouse, batch_id)
    scheduled = _schedule_valuation_layers(layers)
    receipt_landed_costs = _receipt_layer_landed_costs(layers)
    queue: list[list] = []
    negative_balance = Decimal("0")
    for _ignored_layer, layer in scheduled:
        qty = _decimal_value(layer.qty)
        rate = _decimal_value(layer.rate)
        layer_value = _decimal_value(layer.stock_value_difference)
        if qty != 0 and layer_value != 0:
            rate = layer_value / qty
        details = _parse_consumed_layers(layer) if qty < 0 else None
        average_consumption = bool(details and any(not detail.get("layer_id") for detail in details))
        before_costs = _queue_landed_cost_totals(queue) if average_consumption else {}
        queue, negative_balance, _should_continue = _process_valuation_layer(
            queue,
            negative_balance,
            qty,
            rate,
            layer_value,
            layer_id=str(layer.id),
            source_layer_id=layer.source_layer_id,
            landed_costs=_incoming_layer_landed_costs(layer, receipt_landed_costs),
        )
        if average_consumption and details:
            _reconcile_average_landed_costs(queue, before_costs, details)
    return [entry for entry in queue if entry[1] > 0]


def _layer_batch_id(
    layer: Any,
    *,
    company: str,
    item_code: str,
    warehouse: str,
) -> str | None:
    """Resuelve el lote de una capa de valuación.

    Cuando la capa se creó sin ``batch_id`` explicito (esquemas pre-existentes,
    semillas de prueba) el lote se deriva del ``StockLedgerEntry`` de entrada
    del mismo comprobante, que registra el lote como dimensión de primer nivel
    del almacén.
    """
    explicit = getattr(layer, "batch_id", None)
    if explicit:
        return str(explicit)
    voucher_type = str(getattr(layer, "voucher_type", "") or "")
    voucher_id = str(getattr(layer, "voucher_id", "") or "")
    if not voucher_type or not voucher_id:
        return None
    sle_batch = database.session.execute(
        select(StockLedgerEntry.batch_id)
        .where(
            StockLedgerEntry.company == company,
            StockLedgerEntry.item_code == item_code,
            StockLedgerEntry.warehouse == warehouse,
            StockLedgerEntry.voucher_type == voucher_type,
            StockLedgerEntry.voucher_id == voucher_id,
            StockLedgerEntry.qty_change > 0,
            StockLedgerEntry.is_cancelled.is_(False),
            StockLedgerEntry.batch_id.is_not(None),
        )
        .limit(1)
    ).scalar_one_or_none()
    return str(sle_batch) if sle_batch is not None else None


def _quantized_shares(shares: dict[str, Decimal]) -> dict[str, str]:
    """Serializa participaciones cuantizadas preservando su suma exacta.

    Cada share se ajusta a la escala 8 de las columnas de importe y el último
    absorbe el residuo del redondeo, de modo que la suma de los valores
    persistidos coincide con la suma original cuantizada y la reversión puede
    reconciliar cabecera, detalle y evento.
    """
    if not shares:
        return {}
    total = quantize_scale(sum(shares.values(), Decimal("0")), 8)
    keys = sorted(shares)
    serialized: dict[str, str] = {}
    accumulated = Decimal("0")
    for key in keys[:-1]:
        value = quantize_scale(shares[key], 8)
        serialized[key] = str(value)
        accumulated += value
    serialized[keys[-1]] = str(total - accumulated)
    return serialized


def _moving_average_valuation(
    available: list, total_available: Decimal, quantity: Decimal
) -> tuple[Decimal, Decimal, list[dict[str, Any]]]:
    total_value = sum((entry[1] * entry[2] for entry in available), Decimal("0"))
    average_rate = total_value / total_available
    landed_totals: dict[str, Decimal] = {}
    for entry in available:
        attribution = entry[3] if len(entry) > 3 else {}
        for layer_id, amount in attribution.items():
            landed_totals[layer_id] = landed_totals.get(layer_id, Decimal("0")) + amount
    consumed_layers: list[dict[str, Any]] = []
    if landed_totals and total_available > 0:
        share = quantity / total_available
        consumed_layers.append(
            {
                "layer_id": "",
                "qty": str(quantity),
                "rate": str(average_rate),
                "landed_attributed": True,
                "landed_costs": _quantized_shares({layer_id: amount * share for layer_id, amount in landed_totals.items()}),
            }
        )
    return quantity * average_rate, average_rate, consumed_layers


def _fifo_valuation(available: list, quantity: Decimal) -> tuple[Decimal, Decimal, str | None, list[dict[str, Any]]]:
    """Consume FIFO y reporta la capa origen predominante del consumo y la composición por capa."""
    total_cost = Decimal("0")
    remaining = quantity
    queue = [list(entry) for entry in available]
    consumed_by_layer: dict[str, Decimal] = {}
    consumed_layers: list[dict[str, Any]] = []
    while remaining > 0 and queue:
        entry = queue[0]
        consume_qty = min(entry[1], remaining)
        total_cost += consume_qty * entry[2]
        remaining -= consume_qty
        landed_costs = _consume_entry_attribution(entry, consume_qty, entry[1])
        entry[1] -= consume_qty
        if entry[0]:
            layer_id = str(entry[0])
            consumed_by_layer[layer_id] = consumed_by_layer.get(layer_id, Decimal("0")) + consume_qty
            composition = {
                "layer_id": layer_id,
                "qty": str(consume_qty),
                "rate": str(entry[2]),
                "landed_attributed": True,
            }
            if landed_costs:
                composition["landed_costs"] = _quantized_shares(landed_costs)
            consumed_layers.append(composition)
        if entry[1] > 0:
            continue
        queue.pop(0)
    if remaining > 0:
        raise PostingError(_("No hay suficiente inventario para calcular el costo real."))
    primary_source: str | None = None
    primary_qty = Decimal("0")
    for layer_id, consumed_qty in consumed_by_layer.items():
        if consumed_qty > primary_qty:
            primary_source = layer_id
            primary_qty = consumed_qty
    return total_cost, total_cost / quantity, primary_source, consumed_layers


def _consume_stock_valuation_layers(
    company: str,
    item_code: str,
    warehouse: str,
    quantity: Decimal,
    batch_id: str | None = None,
    as_of_date: Any = None,
) -> tuple[Decimal, Decimal, str | None, list[dict[str, Any]]]:
    """Consume capas y retorna ``(costo, tasa, capa_origen_predominante, composicion_capas)``."""
    if quantity <= 0:
        raise PostingError(
            _("La cantidad de consumo debe ser mayor que cero para el artículo %(item_code)s en la bodega %(warehouse)s.")
            % {"item_code": item_code, "warehouse": warehouse}
        )
    # Serialize valuation against every StockBin mutation. The lock stays held
    # through the later `_upsert_stock_bin` in the same transaction, so two
    # outgoing postings cannot price the same moving-average/FIFO snapshot.
    locked_bin = _stock_bin_for(company, item_code, warehouse, lock=True)
    available = _valuation_queue(company, item_code, warehouse, batch_id=batch_id, as_of_date=as_of_date)
    total_available: Decimal = sum((entry[1] for entry in available), Decimal("0"))
    if total_available < quantity:
        raise PostingError(
            _(
                "No hay suficiente inventario para calcular el costo real para el artículo %(item_code)s "
                "en la bodega %(warehouse)s."
            )
            % {"item_code": item_code, "warehouse": warehouse}
        )

    valuation_method = _valuation_method_for_company(company)
    if valuation_method == "moving_average":
        bin_qty = _decimal_value(locked_bin.actual_qty) if locked_bin else Decimal("0")
        bin_value = _decimal_value(locked_bin.stock_value) if locked_bin else Decimal("0")
        if batch_id:
            # Una salida que selecciona un lote concreto se valora con las capas
            # de entrada de ese lote (dimension de primer nivel del almacen), no
            # con el promedio global del articulo entre todos los lotes.
            cost_amount, average_rate, consumed_layers = _moving_average_valuation(available, total_available, quantity)
            return cost_amount, average_rate, None, consumed_layers
        # En un posting histórico la tasa viva del bin puede incluir
        # recepciones posteriores al corte; solo se usa la atajo para el
        # presente. La valoración cronológica usa las capas disponibles.
        if bin_qty >= quantity and bin_qty > 0 and as_of_date is None:
            average_rate = bin_value / bin_qty
            _ignored_cost, _ignored_rate, consumed_layers = _moving_average_valuation(available, total_available, quantity)
            return quantity * average_rate, average_rate, None, consumed_layers
        cost_amount, average_rate, consumed_layers = _moving_average_valuation(available, total_available, quantity)
        return cost_amount, average_rate, None, consumed_layers

    return _fifo_valuation(available, quantity)


def _consume_available_layers_for_negative_stock(
    company: str,
    item_code: str,
    warehouse: str,
    total_qty: Decimal,
    fallback_rate: Decimal,
    batch_id: str | None = None,
    as_of_date: Any = None,
) -> Decimal:
    """Consume las capas disponibles para stock negativo, retorna la tasa promedio."""
    del total_qty
    available = _valuation_queue(company, item_code, warehouse, batch_id=batch_id, as_of_date=as_of_date)
    total_available = sum((entry[1] for entry in available), Decimal("0"))
    if total_available > 0:
        _, avg_rate, _source_layer, _consumed = _consume_stock_valuation_layers(
            company=company,
            item_code=item_code,
            warehouse=warehouse,
            quantity=total_available,
            batch_id=batch_id,
            as_of_date=as_of_date,
        )
        return avg_rate
    return fallback_rate


def _company_for(document: Any) -> str:
    company = getattr(document, "company", None) or getattr(document, "entity", None)
    if not company and isinstance(document, BankTransaction):
        company = _bank_transaction_company(document)
    if not company:
        raise PostingError(_("El documento no tiene compañía definida."))
    return str(company)


def _posting_date_for(document: Any) -> Any:
    posting_date = getattr(document, "posting_date", None) or getattr(document, "date", None)
    if not posting_date:
        raise PostingError(_("El documento no tiene fecha de contabilizacion definida."))
    return posting_date


def _bank_transaction_company(document: BankTransaction) -> str:
    bank_account = database.session.get(BankAccount, document.bank_account_id)
    if not bank_account or not bank_account.company:
        raise PostingError(_("La transacción bancaria no esta asociada a una compañía."))
    return str(bank_account.company)


def _insert_stock_bin_race_safe(company: str, item_code: str, warehouse: str) -> Any:
    """Inserta el bin, reintentando si otra transacción lo insertó antes (#332).

    En READ COMMITTED el insert perdedor del ``uq_stock_bin`` es bloqueado
    hasta que el ganador confirma y luego lanza ``IntegrityError``; con la
    savepoint del intento, la transacción externa queda usable y se lee el
    bin confirmado para aplicar el cambio encima del registro existente.
    """
    try:
        with database.session.begin_nested():
            bin_row = StockBin(
                company=company,
                item_code=item_code,
                warehouse=warehouse,
                actual_qty=Decimal("0"),
                stock_value=Decimal("0"),
            )
            database.session.add(bin_row)
            database.session.flush()
        return bin_row
    except IntegrityError:
        existing = (
            database.session.query(StockBin)
            .with_for_update()
            .filter_by(company=company, item_code=item_code, warehouse=warehouse)
            .first()
        )
        if existing is None:
            raise
        return existing


def _upsert_stock_bin(
    *,
    company: str,
    item_code: str,
    warehouse: str,
    qty_change: Decimal,
    valuation_rate: Decimal,
    value_change: Decimal,
    preserve_reserved_qty: bool = False,
    protect_reserved_qty: bool = False,
    reject_negative_stock_value: bool = False,
    allow_value_adjustment_without_stock: bool = False,
) -> tuple[Decimal, Decimal]:
    """Actualiza StockBin con FOR UPDATE para evitar condiciones de carrera.

    La validacion de stock negativo (``allow_negative_stock``) se ejecuta
    en los callers **antes** de llamar a esta funcion, no aqui.

    Cuando ``actual_qty`` llega a cero o negativo, ``valuation_rate`` se
    establece en 0 intencionalmente: sin stock no hay tasa de valuacion
    significativa. El ``stock_value`` acumulado se preserva para recalcular
    la tasa cuando el stock vuelva a ser positivo.

    Retorna ``(qty_after, stock_value_after)``.
    """
    del valuation_rate
    # INV-06: Usar SELECT FOR UPDATE para evitar condición de carrera en StockBin
    # y refrescar la instancia ya cargada: sin populate_existing la actualización
    # aplica valores obsoletos del identity map (#1868).
    bin_row = (
        database.session.query(StockBin)
        .with_for_update()
        .populate_existing()
        .filter_by(company=company, item_code=item_code, warehouse=warehouse)
        .first()
    )
    if not bin_row:
        bin_row = _insert_stock_bin_race_safe(company, item_code, warehouse)

    current_stock_value = _decimal_value(bin_row.stock_value)
    current_qty = _decimal_value(bin_row.actual_qty)
    if qty_change < 0 and protect_reserved_qty:
        from cacao_accounting.inventario.service import InsufficientStockError

        reserved_qty = _decimal_value(bin_row.reserved_qty)
        available = current_qty - reserved_qty
        required = abs(qty_change)
        if reserved_qty > 0 and available < required:
            raise InsufficientStockError(item_code, warehouse, available, required)
    if qty_change == 0 and value_change != 0 and current_qty <= 0 and not allow_value_adjustment_without_stock:
        raise PostingError(_("No se puede ajustar el valor de un inventario sin existencias positivas."))
    stock_value_after = current_stock_value + value_change
    if reject_negative_stock_value and stock_value_after < 0:
        raise PostingError(_("El ajuste de valor no puede reducir el valor del inventario por debajo de cero."))
    bin_row.actual_qty = _decimal_value(bin_row.actual_qty) + qty_change
    bin_row.stock_value = stock_value_after

    # Las reservas representan compromisos de venta, no un límite derivado del
    # stock físico. Mantenerlas permite que sobrevivan a stock cero/negativo;
    # su liberación debe ocurrir explícitamente al cancelar o entregar.
    if not preserve_reserved_qty:
        reserved_qty = _decimal_value(bin_row.reserved_qty)
        bin_row.reserved_qty = max(Decimal("0"), reserved_qty)

    if bin_row.actual_qty > 0:
        # Contrato: valuation_rate es un snapshot a la escala 9 de la columna,
        # no el cociente con precisión completa. El invariante verificable es
        # valuation_rate == quantize_scale(stock_value / actual_qty, 9); el
        # value_change conserva precisión completa porque el importe es la
        # fuente de verdad y la tasa es derivada.
        bin_row.valuation_rate = quantize_scale(bin_row.stock_value / bin_row.actual_qty, 9)
    else:
        bin_row.valuation_rate = Decimal("0")

    return bin_row.actual_qty, bin_row.stock_value


def _regularize_zero_stock_value(
    document: Any,
    line: Any,
    warehouse: str,
    qty_after: Decimal,
    stock_value_after: Decimal,
) -> StockLedgerEntry | None:
    """Regulariza con evidencia append-only el valor residual sin existencias."""
    if qty_after != 0 or stock_value_after == 0:
        return None
    residual = stock_value_after
    _upsert_stock_bin(
        company=document.company,
        item_code=line.item_code,
        warehouse=warehouse,
        qty_change=Decimal("0"),
        valuation_rate=Decimal("0"),
        value_change=-residual,
        allow_value_adjustment_without_stock=True,
    )
    database.session.add(
        StockValuationLayer(
            item_code=line.item_code,
            warehouse=warehouse,
            company=document.company,
            qty=Decimal("0"),
            rate=Decimal("0"),
            stock_value_difference=-residual,
            remaining_qty=Decimal("0"),
            remaining_stock_value=Decimal("0"),
            voucher_type=_get_voucher_type(document),
            voucher_id=_get_voucher_id(document),
            posting_date=document.posting_date,
        )
    )
    line._inventory_rounding_residual = _decimal_value(getattr(line, "_inventory_rounding_residual", None)) + residual
    return StockLedgerEntry(
        posting_date=document.posting_date,
        item_code=line.item_code,
        warehouse=warehouse,
        company=document.company,
        qty_change=Decimal("0"),
        qty_after_transaction=qty_after,
        valuation_rate=Decimal("0"),
        stock_value_difference=-residual,
        stock_value=Decimal("0"),
        voucher_type=_get_voucher_type(document),
        voucher_id=_get_voucher_id(document),
    )


def _has_landed_cost_allocations(document: Any) -> bool:
    """Return whether landed cost allocations were already persisted."""
    return (
        database.session.execute(
            select(LandedCostAllocation.id)
            .filter_by(
                company=_company_for(document),
                document_type=_get_voucher_type(document),
                document_id=_get_voucher_id(document),
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )


def _serializable_cost_details(costs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert landed cost allocation details into JSON-safe values."""
    serialized: list[dict[str, Any]] = []
    for cost in costs:
        serialized.append(
            {key: str(value) if isinstance(value, Decimal) else value for key, value in cost.items() if value is not None}
        )
    return serialized


def _stock_bin_for(company: str, item_code: str, warehouse: str, *, lock: bool = False) -> StockBin | None:
    """Fetch a stock bin, optionally locking it for a valuation transition."""
    statement = select(StockBin).filter_by(company=company, item_code=item_code, warehouse=warehouse)
    if lock:
        # #1868: refrescar fila ya cargada para no validar sobre identity map obsoleto.
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return database.session.execute(statement).scalars().first()


def _persist_landed_cost_allocations(
    *,
    document: Any,
    items: Sequence[Any],
    landed_cost_result: Any,
    create_valuation_adjustment: bool = True,
) -> None:
    """Persist landed cost allocations and their inventory valuation effect."""
    if _landed_cost_result_is_invalid(landed_cost_result):
        return
    allocations = list(getattr(landed_cost_result, "allocations", []) or [])
    if not allocations:
        return
    if _has_landed_cost_allocations(document):
        raise PostingError(_("Este documento ya tiene prorrateos de costos capitalizables contabilizados."))

    items_by_line_id = {str(item.id): item for item in items}
    for allocation in allocations:
        _persist_single_allocation(
            document=document,
            allocation=allocation,
            items_by_line_id=items_by_line_id,
            create_valuation_adjustment=create_valuation_adjustment,
        )


def _group_landed_cost_invoice_adjustments(adjustments: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Aggregate charge deltas by received item while retaining audit details."""
    from collections import defaultdict

    grouped: dict[tuple[str, str], dict[str, Any]] = defaultdict(lambda: {"amount": Decimal("0"), "details": []})
    for row in adjustments:
        item_id = str(row.get("receipt_item_id") or "")
        warehouse = str(row.get("warehouse") or "")
        amount = Decimal(str(row.get("amount", "0")))
        if not item_id or not warehouse or not amount.is_finite():
            raise PostingError(_("La corrección de costo no identifica una línea de recepción válida."))
        key = (item_id, warehouse)
        grouped[key]["amount"] += amount
        grouped[key]["details"].append(
            {
                "source_rule_id": str(row.get("charge_id") or ""),
                "concept": str(row.get("concept") or ""),
                "amount": str(amount),
            }
        )
    return dict(grouped)


def _persist_landed_cost_invoice_adjustment(
    document: Any,
    receipt_item_id: str,
    warehouse: str,
    payload: dict[str, Any],
) -> None:
    """Append stock, valuation, and allocation evidence for one receipt line."""
    amount = _quantize_inventory_value(document, payload["amount"])
    if amount == 0:
        return
    receipt_item = database.session.get(PurchaseReceiptItem, receipt_item_id)
    receipt = database.session.get(PurchaseReceipt, receipt_item.purchase_receipt_id) if receipt_item else None
    if receipt_item is None or receipt is None or receipt.company != document.company or not receipt_item.warehouse:
        raise PostingError(_("La corrección de costo no coincide con una recepción y bodega válidas."))
    bin_row = _stock_bin_for(document.company, receipt_item.item_code, warehouse, lock=True)
    if bin_row is None or _decimal_value(bin_row.actual_qty) <= 0:
        raise PostingError(_("La corrección de inventario disponible no coincide con existencias en bodega."))
    qty_after, stock_value_after = _upsert_stock_bin(
        company=document.company,
        item_code=receipt_item.item_code,
        warehouse=warehouse,
        qty_change=Decimal("0"),
        valuation_rate=_decimal_value(bin_row.valuation_rate),
        value_change=amount,
        reject_negative_stock_value=True,
    )
    database.session.flush()
    updated_bin = _stock_bin_for(document.company, receipt_item.item_code, warehouse)
    if updated_bin is None:
        raise PostingError(_("No se pudo actualizar la valuación de inventario."))
    layer, movement = _append_landed_cost_invoice_stock_movement(
        document, receipt_item, warehouse, updated_bin, qty_after, stock_value_after, amount
    )
    allocation_details = [
        *payload["details"],
        {"stock_ledger_entry_id": str(movement.id), "receipt_item_id": str(receipt_item.id)},
    ]
    database.session.add(
        LandedCostAllocation(
            company=document.company,
            document_type=LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
            document_id=document.id,
            document_line_id=movement.id,
            item_code=receipt_item.item_code,
            warehouse=warehouse,
            posting_date=document.posting_date,
            base_amount=abs(amount),
            allocated_amount=abs(amount),
            final_inventory_cost=abs(amount),
            unit_inventory_cost=Decimal("0"),
            allocation_method="by_receipt_adjustment",
            allocation_detail_json=json.dumps(allocation_details, sort_keys=True),
            stock_valuation_layer_id=layer.id,
        )
    )
    database.session.flush()
    _persist_stock_book_valuations(document, [movement])


def _append_landed_cost_invoice_stock_movement(
    document: Any,
    receipt_item: PurchaseReceiptItem,
    warehouse: str,
    bin_row: Any,
    qty_after: Decimal,
    stock_value_after: Decimal,
    amount: Decimal,
) -> tuple[StockValuationLayer, StockLedgerEntry]:
    """Append valuation-layer and stock-ledger evidence for a cost delta."""
    custom_type = LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE
    layer = StockValuationLayer(
        item_code=receipt_item.item_code,
        warehouse=warehouse,
        company=document.company,
        qty=Decimal("0"),
        rate=_decimal_value(bin_row.valuation_rate),
        stock_value_difference=amount,
        remaining_qty=max(_decimal_value(bin_row.actual_qty), Decimal("0")),
        remaining_stock_value=max(_decimal_value(bin_row.stock_value), Decimal("0")),
        voucher_type=custom_type,
        voucher_id=document.id,
        posting_date=document.posting_date,
    )
    database.session.add(layer)
    database.session.flush()
    movement = StockLedgerEntry(
        posting_date=document.posting_date,
        item_code=receipt_item.item_code,
        warehouse=warehouse,
        company=document.company,
        qty_change=Decimal("0"),
        qty_after_transaction=qty_after,
        valuation_rate=_decimal_value(bin_row.valuation_rate),
        stock_value_difference=amount,
        stock_value=stock_value_after,
        voucher_type=custom_type,
        voucher_id=document.id,
    )
    database.session.add(movement)
    database.session.flush()
    return layer, movement


def _landed_cost_result_is_invalid(landed_cost_result: Any) -> bool:
    """Check if landed cost result is None or has errors."""
    return landed_cost_result is None or bool(getattr(landed_cost_result, "errors", None))


def _persist_single_allocation(
    document: Any,
    allocation: Any,
    items_by_line_id: dict[str, Any],
    create_valuation_adjustment: bool,
) -> None:
    """Persist a single landed cost allocation and optionally create valuation layer."""
    allocated_amount = _decimal_value(getattr(allocation, "allocated_total", None))
    if allocated_amount == 0:
        return
    # La valuación de inventario vive en moneda funcional; la allocation del
    # motor está en moneda transaccional (#1793).
    functional_amount = _inventory_value_in_functional_currency(document, allocated_amount)
    item = items_by_line_id.get(str(allocation.item_line_id))
    if item is None:
        raise PostingError(_("El prorrateo de costo capitalizable no coincide con una linea de factura."))
    warehouse = getattr(item, "warehouse", None)
    if not warehouse:
        raise PostingError(_("La linea con costo capitalizable requiere almacen para ajustar valuacion."))

    stock_layer_id = _create_valuation_layer_if_needed(
        document=document,
        item=item,
        warehouse=warehouse,
        allocated_amount=functional_amount,
        create_valuation_adjustment=create_valuation_adjustment,
    )
    _persist_landed_cost_allocation_record(
        document=document,
        allocation=allocation,
        item=item,
        warehouse=warehouse,
        allocated_amount=allocated_amount,
        stock_layer_id=stock_layer_id,
    )


def _create_valuation_layer_if_needed(
    document: Any,
    item: Any,
    warehouse: str,
    allocated_amount: Decimal,
    create_valuation_adjustment: bool,
) -> Any:
    """Create stock valuation layer if adjustment flag is set."""
    if not create_valuation_adjustment:
        return getattr(item, "_stock_valuation_layer_id", None)

    bin_row = _stock_bin_for(document.company, item.item_code, warehouse)
    if bin_row is None or _decimal_value(bin_row.actual_qty) <= 0:
        raise PostingError(_("No hay inventario disponible para materializar el costo capitalizable."))

    qty_after, stock_value_after = _upsert_stock_bin(
        company=document.company,
        item_code=item.item_code,
        warehouse=warehouse,
        qty_change=Decimal("0"),
        valuation_rate=_decimal_value(bin_row.valuation_rate),
        value_change=allocated_amount,
    )
    database.session.flush()
    updated_bin = _stock_bin_for(document.company, item.item_code, warehouse)
    if updated_bin is None:
        raise PostingError(_("No se pudo actualizar la valuacion de inventario."))

    stock_layer = StockValuationLayer(
        item_code=item.item_code,
        warehouse=warehouse,
        company=document.company,
        qty=Decimal("0"),
        rate=_decimal_value(updated_bin.valuation_rate),
        stock_value_difference=allocated_amount,
        remaining_qty=max(_decimal_value(updated_bin.actual_qty), Decimal("0")),
        remaining_stock_value=max(_decimal_value(updated_bin.stock_value), Decimal("0")),
        voucher_type=_get_voucher_type(document),
        voucher_id=_get_voucher_id(document),
        posting_date=document.posting_date,
    )
    database.session.add(stock_layer)
    database.session.flush()
    # #1726: el ajuste de valor también debe quedar en el Stock Ledger para que
    # la reconstrucción de bins y la conciliación de inventario lo incluyan.
    ledger_entry = StockLedgerEntry(
        posting_date=document.posting_date,
        item_code=item.item_code,
        warehouse=warehouse,
        company=document.company,
        qty_change=Decimal("0"),
        qty_after_transaction=qty_after,
        valuation_rate=_decimal_value(updated_bin.valuation_rate),
        stock_value_difference=allocated_amount,
        stock_value=stock_value_after,
        voucher_type=_get_voucher_type(document),
        voucher_id=_get_voucher_id(document),
    )
    database.session.add(ledger_entry)
    database.session.flush()
    _persist_stock_book_valuations(document, [ledger_entry])
    return stock_layer.id


def _persist_landed_cost_allocation_record(
    document: Any,
    allocation: Any,
    item: Any,
    warehouse: str,
    allocated_amount: Decimal,
    stock_layer_id: Any,
) -> None:
    """Persist the landed cost allocation record."""
    database.session.add(
        LandedCostAllocation(
            company=document.company,
            document_type=_get_voucher_type(document),
            document_id=_get_voucher_id(document),
            document_line_id=str(item.id),
            item_code=item.item_code,
            warehouse=warehouse,
            posting_date=document.posting_date,
            base_amount=_decimal_value(getattr(allocation, "base_amount", None)),
            allocated_amount=allocated_amount,
            final_inventory_cost=_decimal_value(getattr(allocation, "final_inventory_cost", None)),
            unit_inventory_cost=_decimal_value(getattr(allocation, "unit_inventory_cost", None)),
            allocation_method=None,
            allocation_detail_json=json.dumps(
                _serializable_cost_details(list(getattr(allocation, "allocated_costs", []) or [])),
                sort_keys=True,
            ),
            stock_valuation_layer_id=stock_layer_id,
        )
    )


def _consume_outgoing_layers(
    document: Any,
    line: Any,
    warehouse: str,
    qty_change: Decimal,
    valuation_rate: Decimal,
    value_change: Decimal,
) -> tuple[Decimal, Decimal, Any, str | None]:
    """Consume capas para una salida y resuelve su costo publicado.

    Sin capas suficientes se usa la tasa de respaldo cuando el artículo
    admite stock negativo; de lo contrario la salida se rechaza. Devuelve la
    tasa, el valor, las capas consumidas y la capa origen fijada.
    """
    item = _stock_item_for(line)
    consumed_layers = None
    source_layer_id = None
    try:
        cost_amount, cost_rate, consumed_source_layer, consumed_layers = _consume_stock_valuation_layers(
            company=document.company,
            item_code=line.item_code,
            warehouse=warehouse,
            quantity=abs(qty_change),
            batch_id=getattr(line, "batch_id", None),
            as_of_date=getattr(document, "posting_date", None),
        )
        source_layer_id = consumed_source_layer
        valuation_rate = quantize_scale(cost_rate, 9)
        value_change = -cost_amount
        line._inventory_cost_amount = _quantize_inventory_value(document, cost_amount)
        line._consumed_layers = consumed_layers
    except PostingError:
        if not item.allow_negative_stock:
            raise PostingError(_negative_stock_message(item.name, warehouse))
        cost_rate = _consume_available_layers_for_negative_stock(
            company=document.company,
            item_code=line.item_code,
            warehouse=warehouse,
            total_qty=abs(qty_change),
            fallback_rate=_line_rate(line),
            batch_id=getattr(line, "batch_id", None),
            as_of_date=getattr(document, "posting_date", None),
        )
        cost_amount = cost_rate * abs(qty_change)
        line._inventory_cost_amount = _quantize_inventory_value(document, cost_amount)
        valuation_rate = quantize_scale(cost_rate, 9)
        value_change = -cost_amount
        consumed_layers = []
        line._consumed_layers = consumed_layers
    return valuation_rate, value_change, consumed_layers, source_layer_id


def _reject_backdated_stock_movement(document: Any, item_code: str, warehouse: str) -> None:
    """Rechaza un movimiento anterior a otro ya contabilizado (#2701).

    El kardex es append-only: un movimiento retroactivo no puede recalcular los
    snapshots ni el costo de salidas ya publicadas. La historia se congela
    cerrando el período contable, no reescribiendo evidencia.
    """
    posting_date = getattr(document, "posting_date", None)
    company = getattr(document, "company", None)
    if posting_date is None or not company or not item_code:
        return
    later_movement = database.session.execute(
        select(StockLedgerEntry.id)
        .where(
            StockLedgerEntry.company == company,
            StockLedgerEntry.item_code == item_code,
            StockLedgerEntry.warehouse == warehouse,
            StockLedgerEntry.is_cancelled.is_(False),
            StockLedgerEntry.posting_date > posting_date,
        )
        .limit(1)
    ).scalar_one_or_none()
    if later_movement is not None:
        raise PostingError(
            _(
                "No se puede registrar un movimiento de inventario con fecha anterior a movimientos ya "
                "contabilizados; use la fecha vigente o cierre el período."
            )
        )


def _create_stock_movement(
    *,
    document: Any,
    line: Any,
    warehouse: str | None,
    qty_change: Decimal,
    valuation_rate: Decimal,
    value_change: Decimal,
    _skip_layer_consumption: bool = False,
    source_layer_id: str | None = None,
    reject_negative_stock_value: bool = False,
) -> list[StockLedgerEntry]:
    """Crea los movimientos de inventario y regulariza el residuo sin existencias."""
    from cacao_accounting.inventario.service import InventoryServiceError, update_serial_state, validate_batch_serial

    if not warehouse:
        raise PostingError(_ERROR_INVENTARIO_REQUIERE_ALMACEN)
    _reject_backdated_stock_movement(document, str(getattr(line, "item_code", "") or ""), warehouse)
    # La tasa es un snapshot de la columna Numeric(20, 9): se cuantiza en la
    # frontera de persistencia sin alterar el valor ni el costo consumido.
    valuation_rate = quantize_scale(_decimal_value(valuation_rate), 9)
    # #2373: las salidas que reducen el valor del lote comparten el lock de
    # valor por lote con los ajustes de qty=0.
    batch_id, batch_available = _batch_value_guard(document, line, warehouse, qty_change, _skip_layer_consumption)
    try:
        validate_batch_serial(
            line,
            outgoing=qty_change < 0,
            warehouse=warehouse,
            allow_transfer=getattr(document, "purpose", None) == "material_transfer",
            allow_return=isinstance(document, DeliveryNote) and bool(document.is_return),
            posting_date=getattr(document, "posting_date", None),
        )
    except InventoryServiceError as exc:
        raise PostingError(str(exc)) from exc
    # INV-01: Falso positivo - La verificacion de stock negativo (allow_negative_stock)
    # ocurre ANTES de _upsert_stock_bin. Este check protege el consumo de capas FIFO,
    # no la actualizacion de StockBin. Ver docstring de _upsert_stock_bin.
    consumed_layers = None
    if qty_change < 0 and not _skip_layer_consumption:
        valuation_rate, value_change, consumed_layers, source_layer_id = _consume_outgoing_layers(
            document, line, warehouse, qty_change, valuation_rate, value_change
        )
    if qty_change < 0 and consumed_layers is None:
        consumed_layers = getattr(line, "_consumed_layers", None)
    if qty_change > 0 and getattr(document, "purpose", "") == "material_transfer":
        consumed_layers = getattr(line, "_consumed_layers", None)
    value_change = _quantize_inventory_value(document, value_change)
    _validate_batch_outflow_reduction(batch_id, batch_available, value_change)
    update_serial_state(line, outgoing=qty_change < 0, warehouse=warehouse)
    qty_after, stock_value_after = _upsert_stock_bin(
        company=document.company,
        item_code=line.item_code,
        warehouse=warehouse,
        qty_change=qty_change,
        valuation_rate=valuation_rate,
        value_change=value_change,
        reject_negative_stock_value=reject_negative_stock_value,
    )
    if qty_after < 0:
        item = _stock_item_for(line)
        if not item.allow_negative_stock:
            raise PostingError(_negative_stock_message(item.name, warehouse))
    database.session.add(
        StockValuationLayer(
            item_code=line.item_code,
            warehouse=warehouse,
            company=document.company,
            qty=qty_change,
            rate=max(_decimal_value(valuation_rate), Decimal("0")),
            stock_value_difference=value_change,
            remaining_qty=max(qty_after, Decimal("0")),
            remaining_stock_value=max(stock_value_after, Decimal("0")),
            voucher_type=_get_voucher_type(document),
            voucher_id=_get_voucher_id(document),
            posting_date=document.posting_date,
            source_layer_id=source_layer_id if qty_change < 0 else None,
            consumed_layers=json.dumps(consumed_layers) if consumed_layers else None,
            batch_id=getattr(line, "batch_id", None),
        )
    )
    movement = StockLedgerEntry(
        posting_date=document.posting_date,
        item_code=line.item_code,
        warehouse=warehouse,
        company=document.company,
        qty_change=qty_change,
        qty_after_transaction=qty_after,
        valuation_rate=valuation_rate,
        stock_value_difference=value_change,
        stock_value=stock_value_after,
        voucher_type=_get_voucher_type(document),
        voucher_id=_get_voucher_id(document),
        batch_id=getattr(line, "batch_id", None),
        serial_no=getattr(line, "serial_no", None),
    )
    residual = _regularize_zero_stock_value(document, line, warehouse, qty_after, stock_value_after)
    return [movement, residual] if residual is not None else [movement]


def _reconciliation_warehouse(document: StockEntry, line: StockEntryItem) -> str:
    """Resolve the warehouse used by a stock reconciliation line."""
    warehouse = line.target_warehouse or line.source_warehouse or document.to_warehouse or document.from_warehouse
    if not warehouse:
        raise PostingError(_("La conciliación requiere bodega."))
    return warehouse


def _reconciliation_snapshot(
    document: StockEntry, line: StockEntryItem, warehouse: str
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal] | None:
    """Lock current inventory and validate the requested reconciliation delta."""
    from cacao_accounting.inventario.service import InventoryServiceError, validate_batch_serial

    current_bin = (
        database.session.query(StockBin)
        .with_for_update()
        .filter_by(company=document.company, item_code=line.item_code, warehouse=warehouse)
        .first()
    )
    current_qty = _decimal_value(current_bin.actual_qty) if current_bin else Decimal("0")
    counted_qty = _decimal_value(line.counted_qty)
    # A reconciliation draft stores a snapshot for display only. Recompute the
    # delta against the locked bin so movements posted after draft creation do
    # not compound a stale quantity difference.
    qty_change = counted_qty - current_qty
    current_value = _decimal_value(current_bin.stock_value) if current_bin else Decimal("0")
    target_value = _decimal_value(line.target_stock_value)
    if qty_change != 0:
        try:
            validate_batch_serial(
                line,
                outgoing=qty_change < 0,
                warehouse=warehouse,
                posting_date=getattr(document, "posting_date", None),
            )
        except InventoryServiceError as exc:
            raise PostingError(str(exc)) from exc
    if line.target_valuation_rate is None and target_value != 0:
        raise PostingError(_("La conciliación requiere tasa de valuación objetivo."))
    target_rate = _decimal_value(line.target_valuation_rate)
    try:
        mismatch = currency_amounts_differ(target_value, counted_qty * target_rate, getattr(document, "base_currency", None))
    except CurrencyPrecisionError as exc:
        raise PostingError(_("La moneda funcional del inventario requiere precisión decimal configurada.")) from exc
    if mismatch:
        raise PostingError(_("El valor objetivo de la conciliación no coincide con cantidad por tasa."))
    value_change = target_value - current_value
    if qty_change == 0 and value_change == 0:
        return None
    if counted_qty < 0 or target_value < 0:
        raise PostingError(_("La conciliación no permite cantidad o valor objetivo negativo."))
    if current_qty <= 0 and counted_qty <= 0 and value_change != 0:
        raise PostingError(_("No se puede ajustar valor sin stock positivo o cantidad contada positiva."))
    _validate_reconciliation_value_direction(qty_change, value_change)
    if qty_change < 0 and value_change > 0:
        # A reduction can legitimately increase the remaining value when the
        # physical count also changes the unit cost. The FIFO consumer below
        # records the historical cost and a separate zero-quantity value
        # adjustment. Without a source layer there is no auditable cost to
        # consume, so retain the guard for incomplete inventory history.
        source_layer = database.session.execute(
            select(StockValuationLayer.id)
            .where(
                StockValuationLayer.company == document.company,
                StockValuationLayer.item_code == line.item_code,
                StockValuationLayer.warehouse == warehouse,
                StockValuationLayer.remaining_qty > 0,
            )
            .limit(1)
        ).scalar_one_or_none()
        if source_layer is None:
            raise PostingError(
                _(
                    "La conciliación no puede reducir cantidad mientras aumenta el valor; "
                    "registre el ajuste de valor por separado."
                )
            )
    return current_qty, counted_qty, current_value, target_value, qty_change, value_change


def _validate_reconciliation_value_direction(qty_change: Decimal, value_change: Decimal) -> None:
    """Reject mixed adjustments that cannot be represented by one stock layer.

    Increasing physical quantity while decreasing total inventory value would
    make the stock movement carry a negative unit value. The GL can post the
    total value change, but the quantity layer would only carry the incoming
    quantity at a non-negative rate, breaking the GL/kardex invariant tracked
    by issue #808.
    """
    if qty_change > 0 and value_change < 0:
        raise PostingError(
            _("La conciliación no puede aumentar cantidad mientras reduce el valor; registre el ajuste de valor por separado.")
        )


def _reconciliation_valuation(
    document: StockEntry,
    line: StockEntryItem,
    warehouse: str,
    qty_change: Decimal,
    target_value: Decimal,
    counted_qty: Decimal,
    value_change: Decimal,
) -> tuple[Decimal, Decimal]:
    """Resolve FIFO cost and valuation rate for a reconciliation movement."""
    fifo_value_change = value_change
    if qty_change < 0:
        valuation_rate, fifo_value_change = _consume_reconciliation_stock(
            document, line, warehouse, qty_change, target_value, counted_qty
        )
        # La tasa y el costo FIFO se persisten en columnas de escala 9 y 8
        # respectivamente: se ajustan en esta frontera antes de exponerlos.
        valuation_rate = quantize_scale(valuation_rate, 9)
        fifo_value_change = _quantize_inventory_value(document, fifo_value_change)
        line._inventory_cost_amount = abs(fifo_value_change)
    else:
        valuation_rate = quantize_scale(value_change / qty_change, 9) if qty_change != 0 else Decimal("0")
    return valuation_rate, fifo_value_change


def _add_reconciliation_valuation_layers(
    document: StockEntry,
    line: StockEntryItem,
    warehouse: str,
    qty_change: Decimal,
    valuation_rate: Decimal,
    fifo_value_change: Decimal,
    value_change: Decimal,
    qty_after: Decimal,
    stock_value_after: Decimal,
    current_value: Decimal,
) -> None:
    """Persist valuation layers for a reconciliation, including FIFO adjustments."""
    layer_kwargs = {
        "item_code": line.item_code,
        "warehouse": warehouse,
        "company": document.company,
        "voucher_type": _get_voucher_type(document),
        "voucher_id": _get_voucher_id(document),
        "posting_date": document.posting_date,
    }
    if qty_change < 0:
        database.session.add(
            StockValuationLayer(
                **layer_kwargs,
                qty=qty_change,
                rate=valuation_rate,
                stock_value_difference=fifo_value_change,
                remaining_qty=max(qty_after, Decimal("0")),
                remaining_stock_value=max(current_value + fifo_value_change, Decimal("0")),
                source_layer_id=getattr(line, "_inventory_source_layer_id", None),
            )
        )
        value_adjustment = value_change - fifo_value_change
        if value_adjustment:
            database.session.add(
                StockValuationLayer(
                    **layer_kwargs,
                    qty=Decimal("0"),
                    rate=quantize_scale(stock_value_after / qty_after, 9) if qty_after > 0 else Decimal("0"),
                    stock_value_difference=value_adjustment,
                    remaining_qty=max(qty_after, Decimal("0")),
                    remaining_stock_value=max(stock_value_after, Decimal("0")),
                )
            )
        return
    database.session.add(
        StockValuationLayer(
            **layer_kwargs,
            qty=qty_change,
            rate=valuation_rate,
            stock_value_difference=value_change,
            remaining_qty=max(qty_after, Decimal("0")),
            remaining_stock_value=max(stock_value_after, Decimal("0")),
        )
    )


def _create_stock_reconciliation_movement(document: StockEntry, line: StockEntryItem) -> StockLedgerEntry | None:
    """Crea movimiento de inventario para una conciliacion de cantidad/valor objetivo."""
    from cacao_accounting.inventario.service import update_serial_state

    warehouse = _reconciliation_warehouse(document, line)
    _reject_backdated_stock_movement(document, str(getattr(line, "item_code", "") or ""), warehouse)
    snapshot = _reconciliation_snapshot(document, line, warehouse)
    if snapshot is None:
        return None
    current_qty, counted_qty, current_value, target_value, qty_change, value_change = snapshot
    valuation_rate, fifo_value_change = _reconciliation_valuation(
        document, line, warehouse, qty_change, target_value, counted_qty, value_change
    )
    line.current_qty = current_qty
    line.counted_qty = counted_qty
    line.qty_difference = qty_change
    line.current_stock_value = current_value
    line.target_stock_value = target_value
    line.stock_value_difference = value_change
    line.target_valuation_rate = valuation_rate
    line.valuation_rate = valuation_rate
    line.qty = abs(qty_change)
    line.qty_in_base_uom = abs(qty_change)
    line.amount = abs(value_change)
    qty_after, stock_value_after = _upsert_stock_bin(
        company=document.company,
        item_code=line.item_code,
        warehouse=warehouse,
        qty_change=qty_change,
        valuation_rate=valuation_rate,
        value_change=value_change,
    )
    if qty_change != 0:
        update_serial_state(line, outgoing=qty_change < 0, warehouse=warehouse)
    valuation_rate_after = quantize_scale(stock_value_after / qty_after, 9) if qty_after > 0 else Decimal("0")
    _add_reconciliation_valuation_layers(
        document,
        line,
        warehouse,
        qty_change,
        valuation_rate,
        fifo_value_change,
        value_change,
        qty_after,
        stock_value_after,
        current_value,
    )
    return StockLedgerEntry(
        posting_date=document.posting_date,
        item_code=line.item_code,
        warehouse=warehouse,
        company=document.company,
        qty_change=qty_change,
        qty_after_transaction=qty_after,
        valuation_rate=valuation_rate_after,
        stock_value_difference=value_change,
        stock_value=stock_value_after,
        voucher_type=_get_voucher_type(document),
        voucher_id=_get_voucher_id(document),
        batch_id=getattr(line, "batch_id", None),
        serial_no=getattr(line, "serial_no", None),
    )


def _consume_reconciliation_stock(document, line, warehouse, qty_change, target_value, counted_qty):
    """Consume capas FIFO y resuelve el costo de una salida de conciliación.

    Con evidencia consistente, cada movimiento de cantidad crea una capa, así
    que el neto de capas iguala la cantidad del bin y una reducción no agota la
    evidencia. El respaldo por stock negativo solo cubre datos históricos
    incompletos; si no aporta valor funcional se rechaza para no descontar
    unidades sin contrapartida en GL (#2290).
    """
    item = _stock_item_for(line)
    try:
        cost_amount, rate, source_layer_id, consumed_layers = _consume_stock_valuation_layers(
            company=document.company,
            item_code=line.item_code,
            warehouse=warehouse,
            quantity=abs(qty_change),
            batch_id=getattr(line, "batch_id", None),
            as_of_date=getattr(document, "posting_date", None),
        )
        line._inventory_source_layer_id = source_layer_id
        line._consumed_layers = consumed_layers
    except PostingError:
        if not item.allow_negative_stock:
            raise PostingError(_negative_stock_message(item.name, warehouse))
        rate = _consume_available_layers_for_negative_stock(
            company=document.company,
            item_code=line.item_code,
            warehouse=warehouse,
            total_qty=abs(qty_change),
            fallback_rate=target_value / counted_qty if counted_qty > 0 else Decimal("0"),
            batch_id=getattr(line, "batch_id", None),
            as_of_date=getattr(document, "posting_date", None),
        )
        cost_amount = rate * abs(qty_change)
        # Sin capas valoradas ni tasa objetivo, el respaldo cero descontaría
        # unidades sin contrapartida en GL. Se rechaza de forma atómica igual
        # que en las salidas (#2259, #2290).
        if cost_amount <= 0:
            raise PostingError(_("La conciliación no puede reducir inventario sin un valor funcional mayor que cero."))
        line._inventory_source_layer_id = None
        line._consumed_layers = []
    line._inventory_cost_amount = _quantize_inventory_value(document, cost_amount)
    return rate, -cost_amount


def _create_stock_ledger(document: StockEntry) -> list[StockLedgerEntry]:
    if _has_stock_ledger_entries(document):
        raise PostingError(_("Este documento ya tiene movimientos de inventario contabilizados."))

    purpose = getattr(document, "purpose", "").lower()
    items = database.session.execute(select(StockEntryItem).filter_by(stock_entry_id=document.id)).scalars().all()
    if not items:
        raise PostingError(_("La entrada de stock no contiene lineas para contabilizar."))
    if purpose == "stock_reconciliation":
        from cacao_accounting.inventario.service import validate_stock_reconciliation_line_keys

        validate_stock_reconciliation_line_keys(
            document.company,
            [
                (
                    item.item_code,
                    _reconciliation_warehouse(document, item),
                    item.batch_id or item.serial_no,
                )
                for item in items
            ],
        )

    movements = _create_stock_movements_for_items(document, items, purpose)

    if not movements:
        raise PostingError(_("La conciliación no contiene diferencias de cantidad o valuacion."))
    database.session.add_all(movements)
    _persist_stock_book_valuations(document, movements)
    return movements


def _create_stock_movements_for_items(document: StockEntry, items: Sequence[Any], purpose: str) -> list[StockLedgerEntry]:
    """Crea movimientos de inventario para una lista de lineas segun el proposito."""
    movements: list[StockLedgerEntry] = []
    for line in items:
        _stock_item_for(line)
        _validate_stock_entry_warehouses(document, line)
        if purpose == "stock_reconciliation":
            movement = _create_stock_reconciliation_movement(document, line)
            if movement is not None:
                movements.append(movement)
        else:
            line_movements = _create_movement_for_purpose(document, line, purpose)
            movements.extend(line_movements)
    return movements


def _validate_stock_entry_warehouses(document: StockEntry, line: StockEntryItem) -> None:
    """Valida que las bodegas usadas por un movimiento pertenezcan a la compañía."""
    warehouse_codes = {
        getattr(document, "from_warehouse", None),
        getattr(document, "to_warehouse", None),
        getattr(line, "source_warehouse", None),
        getattr(line, "target_warehouse", None),
        getattr(line, "warehouse", None),
    }
    for warehouse_code in filter(None, warehouse_codes):
        warehouse = database.session.execute(select(Warehouse).filter_by(code=warehouse_code)).scalar_one_or_none()
        if not warehouse or warehouse.company != document.company:
            raise PostingError(
                _("La bodega %(warehouse_code)s no pertenece a la compañía %(company)s.")
                % {"warehouse_code": warehouse_code, "company": document.company}
            )
        if not warehouse.is_active:
            raise PostingError(_("La bodega %(warehouse_code)s está inactiva.") % {"warehouse_code": warehouse_code})


def _should_skip_non_stock_line(line: Any) -> bool:
    """Return True if the line item is a service or non-stock item and should be skipped for stock ledger."""
    item_code = getattr(line, "item_code", None)
    if not item_code:
        return False
    item = database.session.get(Item, item_code)
    if not item:
        item = database.session.execute(select(Item).filter_by(code=item_code)).scalar_one_or_none()
    return bool(item and (item.item_type == "service" or not item.is_stock_item))


def _lock_stock_batch_value(document: Any, line: Any, warehouse: str | None) -> tuple[str | None, Decimal | None]:
    """Serializa el valor del lote y devuelve el saldo disponible (#2373/#1878)."""
    batch_id = str(getattr(line, "batch_id", "") or "").strip() or None
    if not batch_id or not warehouse:
        return None, None
    from cacao_accounting.default_scope import lock_default_scope
    from cacao_accounting.ledger_queries import exclude_cancelled_stock_entries

    lock_default_scope("stock_batch_value", document.company, line.item_code, warehouse, batch_id)
    available = _decimal_value(
        database.session.execute(
            exclude_cancelled_stock_entries(
                select(func.coalesce(func.sum(StockLedgerEntry.stock_value_difference), 0)).where(
                    StockLedgerEntry.company == document.company,
                    StockLedgerEntry.item_code == line.item_code,
                    StockLedgerEntry.warehouse == warehouse,
                    StockLedgerEntry.batch_id == batch_id,
                )
            )
        ).scalar_one()
    )
    return batch_id, available


def _validate_stock_batch_reduction(batch_id: str | None, available: Decimal | None, reduction: Decimal) -> None:
    """Rechaza una reducción de valor que dejaría el lote por debajo de cero."""
    if not batch_id or available is None or reduction <= 0:
        return
    if reduction > available:
        raise PostingError(
            _(
                "El ajuste de valor no puede reducir el valor del lote %(batch)s por debajo de cero "
                "(valor disponible %(available)s, ajuste %(amount)s)."
            )
            % {"batch": batch_id, "available": available, "amount": reduction}
        )


def _batch_value_guard(
    document: Any, line: Any, warehouse: str | None, qty_change: Decimal, skip_layer_consumption: bool
) -> tuple[str | None, Decimal | None]:
    """Bloquea y lee el valor del lote solo cuando la salida consume capas."""
    if qty_change >= 0 or skip_layer_consumption:
        return None, None
    return _lock_stock_batch_value(document, line, warehouse)


def _validate_batch_outflow_reduction(batch_id: str | None, available: Decimal | None, value_change: Decimal) -> None:
    """Valida la reducción de valor de una salida de lote, si la hubo."""
    if value_change < 0:
        _validate_stock_batch_reduction(batch_id, available, -value_change)


def _consume_outflow_stock_valuation(
    document: Any,
    line: Any,
    source_warehouse: str,
    qty: Decimal,
) -> tuple[Decimal, Decimal, str | None, list[dict[str, Any]]]:
    """Calculate valuation cost and rate for stock outflows using valuation layers."""
    item = _stock_item_for(line)
    batch_id, batch_available = _lock_stock_batch_value(document, line, source_warehouse)
    fallback_rate = _decimal_value(getattr(line, "valuation_rate", None) or getattr(line, "basic_rate", None))
    if fallback_rate <= 0 and qty > 0:
        fallback_rate = _decimal_value(getattr(line, "amount", None)) / qty
    try:
        cost_amount, cost_rate, source_layer_id, consumed_layers = _consume_stock_valuation_layers(
            company=document.company,
            item_code=line.item_code,
            warehouse=source_warehouse,
            quantity=qty,
            batch_id=getattr(line, "batch_id", None),
            as_of_date=getattr(document, "posting_date", None),
        )
    except PostingError:
        if not item.allow_negative_stock:
            raise PostingError(_negative_stock_message(item.name, source_warehouse))
        cost_rate = _consume_available_layers_for_negative_stock(
            company=document.company,
            item_code=line.item_code,
            warehouse=source_warehouse,
            total_qty=qty,
            fallback_rate=fallback_rate,
            batch_id=getattr(line, "batch_id", None),
            as_of_date=getattr(document, "posting_date", None),
        )
        cost_amount = cost_rate * qty
        # Sin capas ni tasa de respaldo, descontar unidades a costo cero dejaría
        # Stock Ledger sin contrapartida en GL (#2259).
        if cost_amount <= 0:
            raise PostingError(_("La salida de inventario requiere un valor funcional mayor que cero."))
        source_layer_id = None
        consumed_layers = []
    _validate_stock_batch_reduction(batch_id, batch_available, cost_amount)
    # El importe viaja al GL como moneda de cuenta (escala 8): se cuantiza en
    # esta frontera; el valor de stock ya se cuantiza en _create_stock_movement.
    line._inventory_cost_amount = _quantize_inventory_value(document, cost_amount)
    line._consumed_layers = consumed_layers
    return cost_amount, cost_rate, source_layer_id, consumed_layers


def _movement_inflow_receipt(document: StockEntry, line: Any, purpose: str, qty: Decimal) -> list[StockLedgerEntry]:
    amount = _decimal_value(line.amount)
    if purpose == "adjustment_positive" and qty == 0 and amount <= 0:
        raise PostingError(_("Un ajuste de solo valor requiere un monto mayor a cero."))
    if purpose == "adjustment_positive" and qty == 0 and amount > 0:
        valuation_rate = _decimal_value(line.valuation_rate or line.basic_rate)
        value = amount
    else:
        valuation_rate = _line_rate(line)
        value = amount or (qty * valuation_rate)
    value = _inventory_value_in_functional_currency(document, value)
    # Un aumento de existencias sin valor funcional deja stock y GL
    # desalineados (#1873, #1891).
    if qty > 0 and value <= 0:
        raise PostingError(_("La entrada de inventario requiere un valor funcional mayor que cero."))
    valuation_rate = quantize_scale(value / qty, 9) if qty else valuation_rate
    line._inventory_cost_amount = value
    return _create_stock_movement(
        document=document,
        line=line,
        warehouse=line.target_warehouse or document.to_warehouse,
        qty_change=qty,
        valuation_rate=valuation_rate,
        value_change=value,
    )


def _movement_outflow_issue(document: StockEntry, line: Any, qty: Decimal) -> list[StockLedgerEntry]:
    source_warehouse = line.source_warehouse or document.from_warehouse
    if qty == 0:
        if _decimal_value(line.amount) <= 0:
            raise PostingError(_("Un ajuste de solo valor requiere un monto mayor a cero."))
        value = _inventory_value_in_functional_currency(document, _decimal_value(line.amount))
        fallback_rate = _decimal_value(line.valuation_rate or line.basic_rate)
        batch_id = str(getattr(line, "batch_id", "") or "").strip() or None
        if batch_id:
            # #1878/#2373: serializa la capacidad del lote antes de leer el
            # saldo, igual que las salidas con cantidad.
            batch_id, batch_value = _lock_stock_batch_value(document, line, source_warehouse)
            _validate_stock_batch_reduction(batch_id, batch_value, value)
        # El GL consume el costo funcional ya convertido, no el importe
        # transaccional de la l??nea (#1879).
        line._inventory_cost_amount = value
        return _create_stock_movement(
            document=document,
            line=line,
            warehouse=source_warehouse,
            qty_change=Decimal("0"),
            valuation_rate=fallback_rate,
            value_change=-value,
            reject_negative_stock_value=True,
        )
    cost_amount, cost_rate, source_layer_id, _consumed_layers = _consume_outflow_stock_valuation(
        document, line, source_warehouse, qty
    )
    return _create_stock_movement(
        document=document,
        line=line,
        warehouse=source_warehouse,
        qty_change=-qty,
        valuation_rate=cost_rate,
        value_change=-cost_amount,
        _skip_layer_consumption=True,
        source_layer_id=source_layer_id,
    )


def _movement_transfer(document: StockEntry, line: Any, qty: Decimal) -> list[StockLedgerEntry]:
    if qty == 0:
        raise PostingError(_("Las transferencias de material requieren una cantidad mayor a cero."))
    source_warehouse = line.source_warehouse or document.from_warehouse
    target_warehouse = line.target_warehouse or document.to_warehouse
    cost_amount, cost_rate, source_layer_id, _consumed_layers = _consume_outflow_stock_valuation(
        document, line, source_warehouse, qty
    )
    return [
        *_create_stock_movement(
            document=document,
            line=line,
            warehouse=source_warehouse,
            qty_change=-qty,
            valuation_rate=cost_rate,
            value_change=-cost_amount,
            _skip_layer_consumption=True,
            source_layer_id=source_layer_id,
        ),
        *_create_stock_movement(
            document=document,
            line=line,
            warehouse=target_warehouse,
            qty_change=qty,
            valuation_rate=cost_rate,
            value_change=cost_amount,
        ),
    ]


def _create_movement_for_purpose(document: StockEntry, line: Any, purpose: str) -> list[StockLedgerEntry]:
    """Crea movimientos de inventario para una linea segun el proposito."""
    qty = _line_qty(line)
    match purpose:
        case "material_receipt" | "adjustment_positive":
            return _movement_inflow_receipt(document, line, purpose, qty)
        case "material_issue" | "adjustment_negative":
            return _movement_outflow_issue(document, line, qty)
        case "material_transfer":
            return _movement_transfer(document, line, qty)
        case _:
            raise PostingError(_("Proposito de inventario no soportado para Stock Ledger."))


def _document_items(document: Any) -> list[Any]:
    if isinstance(document, PurchaseReceipt):
        return list(
            database.session.execute(
                select(PurchaseReceiptItem).filter_by(purchase_receipt_id=document.id, is_superseded=False)
            )
            .scalars()
            .all()
        )
    if isinstance(document, DeliveryNote):
        return list(database.session.execute(select(DeliveryNoteItem).filter_by(delivery_note_id=document.id)).scalars().all())
    raise PostingError(_("El documento no contiene lineas de inventario compatibles."))


def _return_source_serials(document: Any) -> dict[str, set[str]]:
    """Devuelve los seriales que pertenecen al documento origen de una devolución."""
    if isinstance(document, DeliveryNote):
        source = _delivery_return_source(document)
        source_lines = database.session.execute(select(DeliveryNoteItem).filter_by(delivery_note_id=source.id)).scalars()
    elif _is_purchase_receipt(document):
        source = _purchase_return_source(document)
        source_lines = database.session.execute(
            select(PurchaseReceiptItem).filter_by(purchase_receipt_id=source.id, is_superseded=False)
        ).scalars()
    else:
        return {}
    serials: dict[str, set[str]] = {}
    for line in source_lines:
        raw = str(getattr(line, "serial_no", None) or "").strip()
        if not raw:
            continue
        serials.setdefault(str(line.item_code), set()).update(raw.replace(",", " ").split())
    return serials


def _validate_return_serial_source(document: Any, items: list[Any]) -> None:
    """Impide devolver un serial que no salió del documento origen."""
    if not getattr(document, "is_return", False):
        return
    source_serials = _return_source_serials(document)
    for line in items:
        serial_no = str(getattr(line, "serial_no", None) or "").strip()
        if not serial_no:
            continue
        allowed = source_serials.get(str(line.item_code))
        if not allowed or serial_no not in allowed:
            raise PostingError(
                _("El serial %(serial)s no pertenece al documento origen de la devolución.") % {"serial": serial_no}
            )


def _delivery_return_source(document: DeliveryNote) -> DeliveryNote:
    """Load and validate the original delivery for a sales return."""
    source_id = getattr(document, "reversal_of", None)
    if not source_id:
        raise PostingError(_("La devolución de venta requiere la nota de entrega origen."))
    source = database.session.get(DeliveryNote, source_id)
    if not source or source.company != document.company or source.docstatus != 1 or source.is_return:
        raise PostingError(_("La nota de entrega origen de la devolución no es válida."))
    return source


def _delivery_already_returned_qty(
    document: DeliveryNote, line: DeliveryNoteItem, warehouse: str, source: DeliveryNote
) -> Any:
    """Return quantity already restored by approved returns of the source."""
    return database.session.execute(
        select(func.coalesce(func.sum(StockLedgerEntry.qty_change), 0))
        .join(DeliveryNote, DeliveryNote.id == StockLedgerEntry.voucher_id)
        .where(
            DeliveryNote.company == document.company,
            DeliveryNote.is_return.is_(True),
            DeliveryNote.reversal_of == source.id,
            DeliveryNote.docstatus == 1,
            StockLedgerEntry.company == document.company,
            StockLedgerEntry.voucher_type == "delivery_note",
            StockLedgerEntry.item_code == line.item_code,
            StockLedgerEntry.warehouse == warehouse,
            StockLedgerEntry.qty_change > 0,
        )
    ).scalar_one()


def _delivery_return_cost(document: DeliveryNote, line: DeliveryNoteItem, warehouse: str, quantity: Decimal) -> Decimal:
    """Return the historical inventory cost for a sales delivery return line.

    Uses per-layer FIFO composition when available (multi-layer deliveries);
    falls back to the aggregated stock ledger entry rate for legacy data.
    """
    composition = _delivery_return_cost_composition(document, line, warehouse, quantity)
    total_cost = Decimal("0")
    for entry in composition:
        total_cost += entry["qty"] * entry["rate"]
    return _quantize_inventory_value(document, total_cost)


def _consume_svl_entries(
    entries: list[dict[str, Any]],
    remaining_to_skip: Decimal,
    remaining: Decimal,
    composition: list[dict[str, Decimal]],
) -> tuple[Decimal, Decimal]:
    for entry in entries:
        entry_qty = Decimal(entry["qty"])
        entry_rate = Decimal(entry["rate"])
        if remaining_to_skip >= entry_qty:
            remaining_to_skip -= entry_qty
            continue
        available = entry_qty - remaining_to_skip
        take = min(available, remaining)
        composition.append({"qty": take, "rate": entry_rate})
        remaining -= take
        remaining_to_skip = Decimal("0")
        if remaining <= 0:
            break
    return remaining_to_skip, remaining


def _consume_svl_legacy(
    svl: StockValuationLayer,
    remaining_to_skip: Decimal,
    remaining: Decimal,
    composition: list[dict[str, Decimal]],
) -> tuple[Decimal, Decimal]:
    svl_qty = abs(_decimal_value(svl.qty))
    if svl_qty <= 0:
        return remaining_to_skip, remaining
    if remaining_to_skip >= svl_qty:
        return remaining_to_skip - svl_qty, remaining
    available = svl_qty - remaining_to_skip
    take = min(available, remaining)
    rate = abs(_decimal_value(svl.stock_value_difference) / svl_qty)
    composition.append({"qty": take, "rate": rate})
    return Decimal("0"), remaining - take


def _delivery_return_cost_composition(
    document: DeliveryNote, line: DeliveryNoteItem, warehouse: str, quantity: Decimal
) -> list[dict[str, Decimal]]:
    """Return per-layer cost composition for a delivery return."""
    source = _delivery_return_source(document)
    already_returned = _delivery_already_returned_qty(document, line, warehouse, source)
    outgoing_svl = list(
        database.session.execute(
            select(StockValuationLayer)
            .where(
                StockValuationLayer.company == document.company,
                StockValuationLayer.voucher_type == "delivery_note",
                StockValuationLayer.voucher_id == source.id,
                StockValuationLayer.item_code == line.item_code,
                StockValuationLayer.warehouse == warehouse,
                StockValuationLayer.qty < 0,
            )
            .order_by(StockValuationLayer.posting_date, StockValuationLayer.id)
        )
        .scalars()
        .all()
    )
    if not outgoing_svl:
        return _delivery_return_cost_from_sle(document, line, warehouse, source, already_returned, quantity)

    remaining_to_skip = _decimal_value(already_returned)
    remaining = quantity
    composition: list[dict[str, Decimal]] = []

    for svl in outgoing_svl:
        raw = getattr(svl, "consumed_layers", None)
        if raw:
            entries = json.loads(str(raw))
            remaining_to_skip, remaining = _consume_svl_entries(entries, remaining_to_skip, remaining, composition)
        else:
            remaining_to_skip, remaining = _consume_svl_legacy(svl, remaining_to_skip, remaining, composition)
        if remaining <= 0:
            break

    if remaining > 0:
        raise PostingError(_("La devolución excede la cantidad entregada pendiente de devolver."))
    return composition


def _delivery_return_cost_from_sle(
    document: DeliveryNote,
    line: DeliveryNoteItem,
    warehouse: str,
    source: DeliveryNote,
    already_returned: Any,
    quantity: Decimal,
) -> list[dict[str, Decimal]]:
    """Fallback return cost from SLE rows when SVL consumed_layers is unavailable.

    Iterates the source delivery's outgoing stock ledger entries and computes
    cost at the aggregated rate (stock_value_difference / qty_change) for each
    row, skipping previously-returned quantities.
    """
    outgoing_rows = (
        database.session.execute(
            select(StockLedgerEntry)
            .where(
                StockLedgerEntry.company == document.company,
                StockLedgerEntry.voucher_type == "delivery_note",
                StockLedgerEntry.voucher_id == source.id,
                StockLedgerEntry.item_code == line.item_code,
                StockLedgerEntry.warehouse == warehouse,
                StockLedgerEntry.qty_change < 0,
                StockLedgerEntry.is_cancelled.is_(False),
            )
            .order_by(StockLedgerEntry.posting_date, StockLedgerEntry.id)
        )
        .scalars()
        .all()
    )
    remaining_to_skip = _decimal_value(already_returned)
    remaining = quantity
    composition: list[dict[str, Decimal]] = []
    for row in outgoing_rows:
        row_qty = abs(_decimal_value(row.qty_change))
        if remaining_to_skip >= row_qty:
            remaining_to_skip -= row_qty
            continue
        available = row_qty - remaining_to_skip
        take = min(available, remaining)
        rate = abs(_decimal_value(row.stock_value_difference) / row_qty)
        composition.append({"qty": take, "rate": rate})
        remaining -= take
        remaining_to_skip = Decimal("0")
        if remaining <= 0:
            break
    if remaining > 0:
        raise PostingError(_("La devolución excede la cantidad entregada pendiente de devolver."))
    return composition


def _purchase_return_source(document: Any) -> Any:
    """Load and validate the original receipt for a purchase return."""
    from cacao_accounting.database import PurchaseReceipt

    source_id = getattr(document, "reversal_of", None)
    if not source_id:
        raise PostingError(_("La devolución de compra requiere la recepción origen."))
    source = database.session.get(PurchaseReceipt, source_id)
    if not source or source.company != document.company or source.docstatus != 1 or source.is_return:
        raise PostingError(_("La recepción origen de la devolución no es válida."))
    return source


def _purchase_already_returned_qty(document: Any, line: Any, warehouse: str, source: Any) -> Any:
    """Return quantity already restored by approved returns of the source."""
    from cacao_accounting.database import PurchaseReceipt, StockLedgerEntry

    return database.session.execute(
        select(func.coalesce(func.sum(-StockLedgerEntry.qty_change), 0))
        .join(PurchaseReceipt, PurchaseReceipt.id == StockLedgerEntry.voucher_id)
        .where(
            PurchaseReceipt.company == document.company,
            PurchaseReceipt.is_return.is_(True),
            PurchaseReceipt.reversal_of == source.id,
            PurchaseReceipt.docstatus == 1,
            StockLedgerEntry.company == document.company,
            StockLedgerEntry.voucher_type == "purchase_receipt",
            StockLedgerEntry.item_code == line.item_code,
            StockLedgerEntry.warehouse == warehouse,
            StockLedgerEntry.qty_change < 0,
        )
    ).scalar_one()


def _purchase_return_cost(document: Any, line: Any, warehouse: str, quantity: Decimal) -> tuple[Decimal, str | None]:
    """Return historical cost using the source receipt's valuation layers.

    A purchase return must consume the original receipt's valuation layers
    at historical cost, not trigger FIFO consumption as a normal outflow.
    Returns (cost, source_layer_id) where source_layer_id is the predominant
    layer consumed.
    """
    source = _purchase_return_source(document)
    already_returned = _purchase_already_returned_qty(document, line, warehouse, source)
    incoming_layers = (
        database.session.execute(
            select(StockValuationLayer)
            .where(
                StockValuationLayer.company == document.company,
                StockValuationLayer.item_code == line.item_code,
                StockValuationLayer.warehouse == warehouse,
                StockValuationLayer.voucher_type == "purchase_receipt",
                StockValuationLayer.voucher_id == source.id,
                StockValuationLayer.qty > 0,
            )
            .order_by(StockValuationLayer.posting_date, StockValuationLayer.id)
        )
        .scalars()
        .all()
    )
    if not incoming_layers:
        raise PostingError(_("La recepción origen no tiene capas de valuación para la devolución."))
    # ``remaining_qty`` es un snapshot de la existencia global de la capa.
    # Los consumos FIFO posteriores viven en ``consumed_layers`` de las capas
    # negativas; la cola de valuación es la fuente que refleja la cantidad
    # realmente disponible de cada capa origen (#1133).
    valuation_queue = _valuation_queue(
        document.company,
        line.item_code,
        warehouse,
        as_of_date=getattr(document, "posting_date", None),
    )
    available_by_layer = {str(entry[0]): _decimal_value(entry[1]) for entry in valuation_queue}
    total_available = sum(
        min(_decimal_value(layer.remaining_qty), available_by_layer.get(str(layer.id), Decimal("0")))
        for layer in incoming_layers
    )
    if total_available < quantity:
        raise PostingError(
            _("La devolución (%(quantity)s) excede la cantidad disponible en la recepción origen (%(total_available)s).")
            % {"quantity": quantity, "total_available": total_available}
        )
    remaining_to_skip = _decimal_value(already_returned)
    remaining = quantity
    cost = Decimal("0")
    consumed_by_layer: dict[str, Decimal] = {}
    for layer in incoming_layers:
        layer_qty = min(
            _decimal_value(layer.remaining_qty),
            available_by_layer.get(str(layer.id), Decimal("0")),
        )
        if layer_qty <= 0:
            continue
        if remaining_to_skip >= layer_qty:
            remaining_to_skip -= layer_qty
            continue
        available = layer_qty - remaining_to_skip
        take = min(available, remaining)
        cost += take * _decimal_value(layer.rate)
        consumed_by_layer[str(layer.id)] = consumed_by_layer.get(str(layer.id), Decimal("0")) + take
        remaining -= take
        remaining_to_skip = Decimal("0")
        if remaining <= 0:
            break
    if remaining > 0:
        raise PostingError(_("La devolución excede la cantidad disponible en la recepción origen."))
    primary_source: str | None = None
    primary_qty = Decimal("0")
    for layer_id, consumed_qty in consumed_by_layer.items():
        if consumed_qty > primary_qty:
            primary_source = layer_id
            primary_qty = consumed_qty
    # Landed-cost postings adjust the stock bin with zero-quantity valuation
    # layers.  They therefore do not appear in the source receipt's positive
    # layers above, but remain part of the historical inventory value that a
    # return must reverse.  Apply the source receipt's capitalized amount
    # proportionally to the returned quantity.
    landed_per_unit = _purchase_return_landed_cost_per_unit(document, line, warehouse, source)
    cost += quantity * landed_per_unit
    return _quantize_inventory_value(document, cost), primary_source


def _purchase_return_landed_cost_per_unit(document: Any, line: Any, warehouse: str, source: Any) -> Decimal:
    """Return capitalized landed cost per base unit for a source receipt."""
    from cacao_accounting.database import (
        ImportLandedCost,
        PurchaseInvoice,
        PurchaseInvoiceItem,
        PurchaseInvoiceReceiptAllocation,
    )

    source_item_ids = list(
        database.session.execute(
            select(PurchaseReceiptItem.id).where(
                PurchaseReceiptItem.purchase_receipt_id == source.id, PurchaseReceiptItem.is_superseded.is_(False)
            )
        ).scalars()
    )
    source_qty = database.session.execute(
        select(func.coalesce(func.sum(PurchaseReceiptItem.qty_in_base_uom), 0)).where(
            PurchaseReceiptItem.id.in_(source_item_ids),
            PurchaseReceiptItem.item_code == line.item_code,
            PurchaseReceiptItem.warehouse == warehouse,
        )
    ).scalar_one()
    source_qty = _decimal_value(source_qty)
    if source_qty <= 0:
        return Decimal("0")

    invoice_ids = set(
        database.session.execute(
            select(PurchaseInvoice.id).where(
                PurchaseInvoice.purchase_receipt_id == source.id,
                PurchaseInvoice.docstatus == 1,
            )
        ).scalars()
    )
    if source_item_ids:
        invoice_ids.update(
            database.session.execute(
                select(PurchaseInvoiceItem.purchase_invoice_id)
                .join(
                    PurchaseInvoiceReceiptAllocation,
                    PurchaseInvoiceReceiptAllocation.invoice_item_id == PurchaseInvoiceItem.id,
                )
                .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceItem.purchase_invoice_id)
                .where(
                    PurchaseInvoiceReceiptAllocation.receipt_item_id.in_(source_item_ids),
                    PurchaseInvoiceReceiptAllocation.status == "active",
                    PurchaseInvoice.docstatus == 1,
                )
            ).scalars()
        )
    import_ids: set[str] = set()
    if invoice_ids:
        import_ids.update(
            database.session.execute(
                select(ImportLandedCost.id).where(
                    ImportLandedCost.purchase_invoice_id.in_(invoice_ids),
                    ImportLandedCost.docstatus == 1,
                    ImportLandedCost.is_reversal.is_(False),
                )
            ).scalars()
        )
    criteria = [
        (LandedCostAllocation.document_type == "purchase_receipt")
        & (LandedCostAllocation.document_id == source.id)
        & LandedCostAllocation.stock_valuation_layer_id.is_(None),
    ]
    other_criteria = []
    if invoice_ids:
        other_criteria.append(
            (LandedCostAllocation.document_type == "purchase_invoice") & LandedCostAllocation.document_id.in_(invoice_ids)
        )
    if import_ids:
        other_criteria.append(
            (LandedCostAllocation.document_type == "import_landed_cost") & LandedCostAllocation.document_id.in_(import_ids)
        )
    receipt_landed_total = database.session.execute(
        select(func.coalesce(func.sum(LandedCostAllocation.allocated_amount), 0)).where(
            LandedCostAllocation.company == document.company,
            LandedCostAllocation.item_code == line.item_code,
            LandedCostAllocation.warehouse == warehouse,
            or_(*criteria),
        )
    ).scalar_one()
    other_landed_total = Decimal("0")
    allocated_total = source_qty
    if other_criteria:
        other_landed_total = database.session.execute(
            select(func.coalesce(func.sum(LandedCostAllocation.allocated_amount), 0)).where(
                LandedCostAllocation.company == document.company,
                LandedCostAllocation.item_code == line.item_code,
                LandedCostAllocation.warehouse == warehouse,
                or_(*other_criteria),
            )
        ).scalar_one()
        if invoice_ids:
            allocated_total = database.session.execute(
                select(func.coalesce(func.sum(PurchaseInvoiceReceiptAllocation.qty_in_base_uom), 0))
                .join(PurchaseInvoiceItem, PurchaseInvoiceItem.id == PurchaseInvoiceReceiptAllocation.invoice_item_id)
                .join(PurchaseReceiptItem, PurchaseReceiptItem.id == PurchaseInvoiceReceiptAllocation.receipt_item_id)
                .where(
                    PurchaseInvoiceItem.purchase_invoice_id.in_(invoice_ids),
                    PurchaseInvoiceReceiptAllocation.status == "active",
                    PurchaseInvoiceItem.item_code == line.item_code,
                    PurchaseReceiptItem.warehouse == warehouse,
                )
            ).scalar_one()
            allocated_total = _decimal_value(allocated_total)
            if allocated_total <= 0:
                allocated_total = source_qty
    return (
        (_decimal_value(receipt_landed_total) / source_qty) + (_decimal_value(other_landed_total) / allocated_total)
    ).quantize(Decimal("0.000000001"))


def _purchase_return_commercial_unit_rate(line: Any, source: Any) -> Decimal:
    """Tasa comercial por unidad base según las facturas de la recepción origen."""
    from cacao_accounting.database import PurchaseInvoice, PurchaseInvoiceItem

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
            PurchaseInvoiceItem.item_code == line.item_code,
            PurchaseInvoiceItem.is_superseded.is_(False),
        )
    ).one()
    qty = _decimal_value(total_qty)
    return _decimal_value(total_amount) / qty if qty > 0 else Decimal("0")


def _purchase_return_bridge_split(return_cost: Decimal, commercial_value: Decimal) -> tuple[Decimal, Decimal]:
    """Divide el costo devuelto entre crédito comercial a puente y gasto no recuperado."""
    cost = _decimal_value(return_cost)
    commercial = min(max(_decimal_value(commercial_value), Decimal("0")), cost)
    return commercial, cost - commercial


def _prepare_purchase_return_inventory_costs(document: Any) -> None:
    """Compute historical return values before building GL context."""
    for line in _document_items(document):
        if _should_skip_non_stock_line(line):
            continue
        warehouse = getattr(line, "warehouse", None)
        if not warehouse:
            continue
        cost, _ = _purchase_return_cost(document, line, warehouse, _line_qty_generic(line))
        line._inventory_cost_amount = cost


def _comprobante_lines(document: ComprobanteContable) -> list[ComprobanteContableDetalle]:
    return list(
        database.session.execute(
            select(ComprobanteContableDetalle).filter_by(transaction=JOURNAL_TRANSACTION_TYPE, transaction_id=document.id)
        )
        .scalars()
        .all()
    )


def _required_stock_warehouse(document: Any, line: Any, warehouse: str | None) -> str:
    """Valida la bodega de una línea y devuelve su valor no nulo."""
    _validate_stock_entry_warehouses(document, line)
    if not warehouse:
        raise PostingError(_ERROR_INVENTARIO_REQUIERE_ALMACEN)
    return warehouse


def _outgoing_stock_values(
    document: Any, line: Any, warehouse: str, qty_change: Decimal, item: Any
) -> tuple[Decimal, Decimal, str | None, list[dict[str, Any]]]:
    """Valida una salida y obtiene su costo desde las capas de valoración."""
    from cacao_accounting.inventario.service import InventoryServiceError, validate_batch_serial

    try:
        validate_batch_serial(
            line,
            outgoing=True,
            warehouse=warehouse,
            posting_date=getattr(document, "posting_date", None),
        )
    except InventoryServiceError as exc:
        raise PostingError(str(exc)) from exc
    try:
        cost_amount, cost_rate, source_layer_id, consumed_layers = _consume_stock_valuation_layers(
            company=document.company,
            item_code=line.item_code,
            warehouse=warehouse,
            quantity=abs(qty_change),
            batch_id=getattr(line, "batch_id", None),
            as_of_date=getattr(document, "posting_date", None),
        )
    except PostingError:
        if not item.allow_negative_stock:
            raise
        cost_rate = _consume_available_layers_for_negative_stock(
            company=document.company,
            item_code=line.item_code,
            warehouse=warehouse,
            total_qty=abs(qty_change),
            fallback_rate=_line_rate_generic(line),
            batch_id=getattr(line, "batch_id", None),
            as_of_date=getattr(document, "posting_date", None),
        )
        cost_amount = cost_rate * abs(qty_change)
        source_layer_id = None
        consumed_layers = []
    line._inventory_cost_amount = _quantize_inventory_value(document, cost_amount)
    line._consumed_layers = consumed_layers
    return cost_amount, cost_rate, source_layer_id, consumed_layers


def _incoming_stock_values(
    document: Any, line: Any, warehouse: str, qty_change: Decimal, value_change: Decimal
) -> tuple[Decimal, Decimal]:
    """Valida una entrada y resuelve su valor y tasa de inventario."""
    from cacao_accounting.inventario.service import InventoryServiceError, validate_batch_serial

    try:
        validate_batch_serial(
            line,
            outgoing=False,
            warehouse=warehouse,
            allow_transfer=getattr(document, "purpose", None) == "material_transfer",
            allow_return=isinstance(document, DeliveryNote) and bool(document.is_return),
            posting_date=getattr(document, "posting_date", None),
        )
    except InventoryServiceError as exc:
        raise PostingError(str(exc)) from exc
    if isinstance(document, DeliveryNote) and bool(document.is_return):
        value_change = _quantize_inventory_value(document, _delivery_return_cost(document, line, warehouse, qty_change))
        line._inventory_cost_amount = value_change
    valuation_rate = (
        quantize_scale(value_change / qty_change, 9)
        if qty_change != 0
        else _decimal_value(line.valuation_rate or getattr(line, "rate", None) or 0)
    )
    return value_change, valuation_rate


def _create_stock_ledger_for_document(
    document: Any,
    qty_change: Decimal,
    value_change: Decimal,
    warehouse: str | None,
    line: Any,
) -> StockLedgerEntry:
    from cacao_accounting.inventario.service import (
        InventoryServiceError,
        update_serial_state,
        validate_batch_item_ownership,
    )

    warehouse = _required_stock_warehouse(document, line, warehouse)
    item = _stock_item_for(line)
    try:
        validate_batch_item_ownership(line, item)
    except InventoryServiceError as exc:
        raise PostingError(str(exc)) from exc
    source_layer_id = None
    consumed_layers = None
    is_purchase_return = getattr(document, "is_return", False) and _is_purchase_receipt(document)
    if qty_change < 0:
        if is_purchase_return:
            cost_amount, source_layer_id = _purchase_return_cost(document, line, warehouse, abs(qty_change))
            cost_rate = (cost_amount / abs(qty_change)) if qty_change != 0 else Decimal("0")
            valuation_rate = quantize_scale(cost_rate, 9)
            value_change = -cost_amount
        else:
            cost_amount, cost_rate, source_layer_id, consumed_layers = _outgoing_stock_values(
                document, line, warehouse, qty_change, item
            )
            valuation_rate = quantize_scale(cost_rate, 9)
            value_change = -cost_amount
    else:
        value_change, valuation_rate = _incoming_stock_values(document, line, warehouse, qty_change, value_change)
        valuation_rate = quantize_scale(valuation_rate, 9)

    # El importe de inventario se persiste en columnas Numeric(24, 8) (stock bin,
    # capas de valoración y libro de stock): se cuantiza a la moneda funcional en
    # esta única frontera, con la tasa conservada para el cálculo.
    value_change = _quantize_inventory_value(document, value_change)

    update_serial_state(line, outgoing=qty_change < 0, warehouse=warehouse)
    delivery_order_id = document.sales_order_id if isinstance(document, (DeliveryNote, SalesInvoice)) else None
    order_has_reservation = False
    if delivery_order_id:
        order_has_reservation = (
            database.session.execute(
                select(SalesOrder.stock_reservation_status).where(SalesOrder.id == delivery_order_id)
            ).scalar_one_or_none()
            == "reserved"
        )
    qty_after, stock_value_after = _upsert_stock_bin(
        company=document.company,
        item_code=line.item_code,
        warehouse=warehouse,
        qty_change=qty_change,
        valuation_rate=valuation_rate,
        value_change=value_change,
        preserve_reserved_qty=bool(delivery_order_id),
        protect_reserved_qty=isinstance(document, (DeliveryNote, SalesInvoice)) and not order_has_reservation,
    )
    if qty_after < 0 and not item.allow_negative_stock:
        raise PostingError(_negative_stock_message(item.name, warehouse))
    stock_layer = StockValuationLayer(
        item_code=line.item_code,
        warehouse=warehouse,
        company=document.company,
        qty=qty_change,
        rate=valuation_rate,
        stock_value_difference=value_change,
        remaining_qty=max(qty_after, Decimal("0")),
        remaining_stock_value=max(stock_value_after, Decimal("0")),
        voucher_type=_get_voucher_type(document),
        voucher_id=_get_voucher_id(document),
        posting_date=document.posting_date,
        source_layer_id=source_layer_id if qty_change < 0 else None,
        consumed_layers=json.dumps(consumed_layers) if (qty_change < 0 and consumed_layers) else None,
        batch_id=getattr(line, "batch_id", None),
    )
    database.session.add(stock_layer)
    database.session.flush()
    line._stock_valuation_layer_id = stock_layer.id
    return StockLedgerEntry(
        posting_date=document.posting_date,
        item_code=line.item_code,
        warehouse=warehouse,
        company=document.company,
        qty_change=qty_change,
        qty_after_transaction=qty_after,
        valuation_rate=valuation_rate,
        stock_value_difference=value_change,
        stock_value=stock_value_after,
        voucher_type=_get_voucher_type(document),
        voucher_id=_get_voucher_id(document),
        batch_id=getattr(line, "batch_id", None),
        serial_no=getattr(line, "serial_no", None),
    )


def _allocation_by_line_id(landed_cost_result: Any) -> dict[str, Any]:
    """Index landed cost allocations by document line id."""
    if landed_cost_result is None or getattr(landed_cost_result, "errors", None):
        return {}
    return {str(allocation.item_line_id): allocation for allocation in getattr(landed_cost_result, "allocations", []) or []}


def _create_delivery_return_movements(
    document: Any,
    line: Any,
    warehouse: str,
    qty_change: Decimal,
) -> list[StockLedgerEntry]:
    composition = _delivery_return_cost_composition(document, line, warehouse, qty_change)
    line._inventory_cost_amount = sum(
        (_quantize_inventory_value(document, entry["qty"] * entry["rate"]) for entry in composition), Decimal("0")
    )
    movements = []
    for entry in composition:
        entry_qty = entry["qty"]
        entry_cost = _quantize_inventory_value(document, entry["qty"] * entry["rate"])
        entry_rate = quantize_scale(entry_cost / entry_qty, 9) if entry_qty else Decimal("0")
        movements.extend(
            _create_stock_movement(
                document=document,
                line=line,
                warehouse=warehouse,
                qty_change=entry_qty,
                valuation_rate=entry_rate,
                value_change=entry_cost,
            )
        )
    return movements


def _process_line_stock_ledger(
    document: Any,
    line: Any,
    sign: Decimal,
    allocations_by_line_id: dict[str, Any],
    is_delivery_return: bool,
) -> list[StockLedgerEntry]:
    if _should_skip_non_stock_line(line):
        return []
    qty = _line_qty_generic(line)
    rate = _line_rate_generic(line)
    amount = _decimal_value(getattr(line, "amount", None)) or _quantize_gl_amount(qty * rate)
    allocation = allocations_by_line_id.get(str(getattr(line, "id", "")))
    if allocation is not None and sign > 0:
        amount = _decimal_value(getattr(allocation, "final_inventory_cost", None))
    qty_change = _signed_amount(document, sign * qty)
    value_change = _signed_amount(document, sign * (amount or Decimal("0")))
    if qty_change > 0:
        value_change = _inventory_value_in_functional_currency(document, value_change)
    warehouse = getattr(line, "warehouse", None)
    if not warehouse:
        raise PostingError(_ERROR_INVENTARIO_REQUIERE_ALMACEN)
    if is_delivery_return and qty_change > 0:
        return _create_delivery_return_movements(document, line, warehouse, qty_change)
    return [
        _create_stock_ledger_for_document(
            document=document,
            line=line,
            warehouse=warehouse,
            qty_change=qty_change,
            value_change=value_change,
        )
    ]


def _create_stock_ledger_for_document_type(
    document: Any,
    sign: Decimal,
    landed_cost_result: Any = None,
) -> list[StockLedgerEntry]:
    if _has_stock_ledger_entries(document):
        raise PostingError(_("Este documento ya tiene movimientos de inventario contabilizados."))

    items = _document_items(document)
    if not items:
        raise PostingError(_("El documento no contiene lineas de inventario para contabilizar."))
    if getattr(document, "is_return", False):
        _validate_return_serial_source(document, items)
    document._inventory_posting_items = items

    allocations_by_line_id = _allocation_by_line_id(landed_cost_result)
    is_delivery_return = isinstance(document, DeliveryNote) and bool(document.is_return)
    movements: list[StockLedgerEntry] = []
    for line in items:
        line_movements = _process_line_stock_ledger(document, line, sign, allocations_by_line_id, is_delivery_return)
        movements.extend(line_movements)
    database.session.add_all(movements)
    _persist_stock_book_valuations(document, movements)
    return movements


def _should_reconcile_purchase_receipt(document: PurchaseInvoice) -> bool:
    """Check if purchase receipt should be reconciled and validate it."""
    receipt_ids = _purchase_invoice_receipt_ids(document)
    if receipt_ids:
        for purchase_receipt_id in receipt_ids:
            _validate_purchase_receipt_for_reconciliation(document, purchase_receipt_id)
        return True
    return bool(getattr(document, "purchase_order_id", None))


def _purchase_invoice_receipt_ids(document: PurchaseInvoice) -> list[str]:
    """Return receipt sources linked to an invoice line or header."""
    receipt_ids = set(
        database.session.execute(
            select(DocumentRelation.source_id).where(
                DocumentRelation.source_type == "purchase_receipt",
                DocumentRelation.target_type == "purchase_invoice",
                DocumentRelation.target_id == document.id,
                DocumentRelation.status == "active",
            )
        ).scalars()
    )
    if document.purchase_receipt_id:
        receipt_ids.add(str(document.purchase_receipt_id))
    return sorted(receipt_ids)


def _validate_purchase_receipt_for_reconciliation(document: PurchaseInvoice, purchase_receipt_id: str) -> None:
    """Validate purchase receipt exists and is in valid state for reconciliation."""
    purchase_receipt = database.session.get(PurchaseReceipt, purchase_receipt_id)
    if not purchase_receipt:
        raise PostingError(_("La recepción de compra referenciada no existe."))
    if purchase_receipt.company != document.company:
        raise PostingError(_("La factura de compra y la recepción de compra deben pertenecer a la misma compañía."))
    if getattr(purchase_receipt, "docstatus", 0) != 1:
        raise PostingError(_("La recepción de compra referenciada debe estar aprobada."))
    if not _has_active_gl_entries(purchase_receipt) or not _has_stock_ledger_entries(purchase_receipt):
        raise PostingError(_("La recepción de compra referenciada debe estar contabilizada antes de facturarse."))


def _record_purchase_reconciliation(document: PurchaseInvoice, matched_amount: Decimal) -> None:
    from cacao_accounting.compras.purchase_reconciliation_service import (
        MatchingResult,
        PurchaseReconciliationError,
        get_matching_config,
        reconcile_purchase_invoice,
    )

    del matched_amount  # Parámetro historico ya no usado por la conciliación.
    if document.is_return or getattr(document, "document_type", None) in {"purchase_credit_note", "purchase_debit_note"}:
        return
    config = get_matching_config(str(document.company))
    if not config.auto_reconcile:
        return

    if not _should_reconcile_purchase_receipt(document):
        return

    try:
        result = reconcile_purchase_invoice(document.id)
        if isinstance(document, PurchaseInvoice):
            from cacao_accounting.compras.purchase_reconciliation_service import allocate_purchase_invoice_receipt_lines

            for receipt_id in _purchase_invoice_receipt_ids(document):
                allocate_purchase_invoice_receipt_lines(receipt_id, document.id)
    except PurchaseReconciliationError as exc:
        raise PostingError(str(exc)) from exc
    if result.matching_result == MatchingResult.MATCH_FAILED.value:
        # Fail-closed: la factura en desacuerdo (cantidad/importe fuera de la
        # tolerancia) no contabiliza; si entrara al GL, AP/AR e inventario
        # dejarían de reconciliar contra el ledger financiero y el pago podría
        # avanzar sin resolver la discrepancia. Corregir y conciliar de nuevo.
        raise PostingError(_("La conciliación falló; corrija las discrepancias antes de contabilizar."))


def _restored_source_layer_id(movement: StockLedgerEntry) -> str | None:
    """Resuelve la capa origen a la que una reversa debe devolver cantidad/valor.

    Busca en las capas de consumo (qty < 0) del voucher revertido su capa de
    ingreso fijada (``source_layer_id``). Solo se fija la reversa cuando el
    consumo proviene de una unica capa; con multiples capas la composicion
    mixta no puede restaurarse con una sola capa y se usa el legado.
    """
    source_ids = (
        database.session.execute(
            select(StockValuationLayer.source_layer_id)
            .where(
                StockValuationLayer.company == movement.company,
                StockValuationLayer.item_code == movement.item_code,
                StockValuationLayer.warehouse == movement.warehouse,
                StockValuationLayer.voucher_type == movement.voucher_type,
                StockValuationLayer.voucher_id == movement.voucher_id,
                StockValuationLayer.qty < 0,
                StockValuationLayer.source_layer_id.is_not(None),
            )
            .distinct()
        )
        .scalars()
        .all()
    )
    if len(source_ids) == 1:
        return str(source_ids[0])
    return None


def _restored_consumed_layers(movement: StockLedgerEntry) -> list[dict[str, Any]]:
    """Devuelve la composición de capas consumidas por una salida reversible.

    La reversa de una salida que consumió varias capas debe devolver cantidad y
    valor a cada capa original, no concentrarlos en la capa predominante.
    """
    layers = (
        database.session.execute(
            select(StockValuationLayer).where(
                StockValuationLayer.company == movement.company,
                StockValuationLayer.item_code == movement.item_code,
                StockValuationLayer.warehouse == movement.warehouse,
                StockValuationLayer.voucher_type == movement.voucher_type,
                StockValuationLayer.voucher_id == movement.voucher_id,
                StockValuationLayer.qty < 0,
            )
        )
        .scalars()
        .all()
    )
    composition: list[dict[str, Any]] = []
    for layer in layers:
        raw = getattr(layer, "consumed_layers", None)
        if not raw:
            continue
        try:
            entries = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("layer_id"):
                continue
            qty = _decimal_value(entry.get("qty"))
            if qty > 0:
                composition.append(
                    {
                        "layer_id": str(entry["layer_id"]),
                        "qty": qty,
                        "rate": _decimal_value(entry.get("rate")),
                    }
                )
    return composition


def _add_multi_layer_restoration(
    *,
    movement: StockLedgerEntry,
    composition: list[dict[str, Any]],
    qty_change: Decimal,
    value_change: Decimal,
    posting_date: Any,
    qty_after: Decimal,
    stock_value_after: Decimal,
) -> None:
    """Persist one positive valuation layer for each consumed layer."""
    del qty_after, stock_value_after
    remaining_qty = qty_change
    remaining_value = value_change
    for index, part in enumerate(composition):
        is_last = index == len(composition) - 1
        qty = remaining_qty if is_last else min(Decimal(str(part["qty"])), remaining_qty)
        value = remaining_value if is_last else min(qty * Decimal(str(part["rate"])), remaining_value)
        if qty <= 0:
            continue
        # El valor de la capa se persiste en Numeric(24, 8): la composición
        # (cantidad x tasa exacta) se cuantiza a la moneda funcional.
        from cacao_accounting.document_flow.context import company_currency

        functional_currency = company_currency(str(movement.company))
        if not functional_currency:
            raise PostingError(_("El movimiento de inventario requiere una moneda funcional configurada."))
        try:
            value = quantize_money(value, currency_decimals(functional_currency))
        except CurrencyPrecisionError as exc:
            raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc
        rate = quantize_scale(value / qty, 9) if qty else Decimal("0")
        database.session.add(
            StockValuationLayer(
                item_code=movement.item_code,
                warehouse=movement.warehouse,
                company=movement.company,
                qty=qty,
                rate=rate,
                stock_value_difference=value,
                remaining_qty=qty,
                remaining_stock_value=value,
                voucher_type=movement.voucher_type,
                voucher_id=movement.voucher_id,
                posting_date=posting_date,
                source_layer_id=str(part["layer_id"]),
                batch_id=movement.batch_id,
            )
        )
        remaining_qty -= qty
        remaining_value -= value


def _reversed_stock_layer_id(movement: StockLedgerEntry) -> str | None:
    """Return the valuation layer created by the exact stock movement cancelled.

    Cuando un voucher contiene líneas idénticas (misma cantidad y valor), el
    primer layer no identifica la línea correcta. Se usa el orden estable de
    movimientos y capas del mismo voucher para asociar cada movimiento con su
    capa correspondiente, sin reutilizar ``first()`` (#1858-B).
    """
    movement_ids = list(
        database.session.execute(
            select(StockLedgerEntry.id)
            .where(
                StockLedgerEntry.company == movement.company,
                StockLedgerEntry.item_code == movement.item_code,
                StockLedgerEntry.warehouse == movement.warehouse,
                StockLedgerEntry.voucher_type == movement.voucher_type,
                StockLedgerEntry.voucher_id == movement.voucher_id,
                StockLedgerEntry.qty_change == movement.qty_change,
                StockLedgerEntry.stock_value_difference == movement.stock_value_difference,
            )
            .order_by(StockLedgerEntry.created, StockLedgerEntry.id)
        )
        .scalars()
        .all()
    )
    try:
        ordinal = movement_ids.index(movement.id)
    except ValueError:
        return None
    layer_ids = list(
        database.session.execute(
            select(StockValuationLayer.id)
            .where(
                StockValuationLayer.company == movement.company,
                StockValuationLayer.item_code == movement.item_code,
                StockValuationLayer.warehouse == movement.warehouse,
                StockValuationLayer.voucher_type == movement.voucher_type,
                StockValuationLayer.voucher_id == movement.voucher_id,
                StockValuationLayer.qty == movement.qty_change,
                StockValuationLayer.stock_value_difference == movement.stock_value_difference,
            )
            .order_by(StockValuationLayer.created, StockValuationLayer.id)
        )
        .scalars()
        .all()
    )
    return str(layer_ids[ordinal]) if ordinal < len(layer_ids) else None


def _create_stock_reversal(
    document: Any,
    movement: StockLedgerEntry,
    cancellation_date: Any,
    *,
    capacity_validated: bool = False,
) -> StockLedgerEntry:
    """Crea una contrapartida y valida su prefijo salvo que el lote ya esté validado."""
    del document
    qty_change = -_decimal_value(movement.qty_change)
    value_change = -_decimal_value(movement.stock_value_difference)
    valuation_rate = _decimal_value(movement.valuation_rate)
    # A cancelled outbound movement may have been created after the bin was
    # exhausted, when the bin's derived rate was zero.  The reversal restores
    # both quantity and value, so its layer rate must come from that restored
    # value rather than from the exhausted bin snapshot.
    if qty_change > 0 and value_change > 0:
        valuation_rate = quantize_scale(value_change / qty_change, 9)
    posting_date = cancellation_date
    # La ruta de cancelación valida el conjunto completo bajo lock. Un caller
    # directo conserva la guarda individual para no crear un prefijo negativo.
    if qty_change < 0 and not capacity_validated:
        bin_row = _stock_bin_for(movement.company, movement.item_code, movement.warehouse, lock=True)
        current_qty = _decimal_value(bin_row.actual_qty) if bin_row else Decimal("0")
        item = database.session.get(Item, movement.item_code)
        if item is None:
            item = database.session.execute(select(Item).filter_by(code=movement.item_code)).scalar_one_or_none()
        allow_negative = bool(getattr(item, "allow_negative_stock", False)) if item else False
        if not allow_negative and current_qty + qty_change < 0:
            raise PostingError(
                _("La reversa de stock dejaría el bin con cantidad negativa para %(item)s en %(wh)s.")
                % {"item": movement.item_code, "wh": movement.warehouse}
            )
    qty_after, stock_value_after = _upsert_stock_bin(
        company=movement.company,
        item_code=movement.item_code,
        warehouse=movement.warehouse,
        qty_change=qty_change,
        valuation_rate=valuation_rate,
        value_change=value_change,
        allow_value_adjustment_without_stock=_decimal_value(movement.qty_change) == 0,
    )
    restored_composition = _restored_consumed_layers(movement) if qty_change > 0 else []
    if len(restored_composition) > 1:
        _add_multi_layer_restoration(
            movement=movement,
            composition=restored_composition,
            qty_change=qty_change,
            value_change=value_change,
            posting_date=posting_date,
            qty_after=qty_after,
            stock_value_after=stock_value_after,
        )
    else:
        database.session.add(
            StockValuationLayer(
                item_code=movement.item_code,
                warehouse=movement.warehouse,
                company=movement.company,
                qty=qty_change,
                rate=valuation_rate,
                stock_value_difference=value_change,
                remaining_qty=max(qty_after, Decimal("0")),
                remaining_stock_value=max(stock_value_after, Decimal("0")),
                voucher_type=movement.voucher_type,
                voucher_id=movement.voucher_id,
                posting_date=posting_date,
                source_layer_id=(
                    _restored_source_layer_id(movement) if qty_change > 0 else _reversed_stock_layer_id(movement)
                ),
                batch_id=movement.batch_id,
            )
        )
    if movement.serial_no:
        from cacao_accounting.inventario.service import update_serial_state

        update_serial_state(
            movement,
            outgoing=qty_change < 0,
            warehouse=movement.warehouse,
            cancel_entry=_decimal_value(movement.qty_change) > 0,
        )
    return StockLedgerEntry(
        posting_date=posting_date,
        item_code=movement.item_code,
        warehouse=movement.warehouse,
        company=movement.company,
        qty_change=qty_change,
        qty_after_transaction=qty_after,
        valuation_rate=valuation_rate,
        stock_value_difference=value_change,
        stock_value=stock_value_after,
        voucher_type=movement.voucher_type,
        voucher_id=movement.voucher_id,
        batch_id=movement.batch_id,
        serial_no=movement.serial_no,
        is_reversal=True,
        reversal_of=movement.id,
    )


def _stock_reversal_item(item_code: str) -> Item:
    """Resuelve el artículo de un movimiento o falla con error de dominio."""
    item = database.session.get(Item, item_code)
    if item is None:
        item = database.session.execute(select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if item is None:
        raise PostingError(_("El art?culo %(item_code)s no existe.") % {"item_code": item_code})
    return item


def _project_stock_reversal_bins(
    movements: Sequence[StockLedgerEntry],
) -> tuple[dict[tuple[str, str, str], Decimal], dict[tuple[str, str, str], Decimal], dict[tuple[str, str, str], Item]]:
    """Proyecta cantidad y valor finales por artículo/bodega y conserva el artículo."""
    projected: dict[tuple[str, str, str], Decimal] = {}
    projected_value: dict[tuple[str, str, str], Decimal] = {}
    items: dict[tuple[str, str, str], Item] = {}
    for movement in movements:
        key = (str(movement.company), str(movement.item_code), str(movement.warehouse))
        if key not in projected:
            bin_row = _stock_bin_for(movement.company, movement.item_code, movement.warehouse, lock=True)
            projected[key] = _decimal_value(bin_row.actual_qty) if bin_row else Decimal("0")
            projected_value[key] = _decimal_value(bin_row.stock_value) if bin_row else Decimal("0")
            items[key] = _stock_reversal_item(movement.item_code)
        projected[key] -= _decimal_value(movement.qty_change)
        projected_value[key] -= _decimal_value(movement.stock_value_difference)
    return projected, projected_value, items


def _project_stock_reversal_batches(
    movements: Sequence[StockLedgerEntry],
) -> dict[tuple[str, str, str, str], Decimal]:
    """Proyecta la cantidad final por lote cuando el movimiento lo referencia."""
    from cacao_accounting.inventario.service import get_batch_qty

    batch_projected: dict[tuple[str, str, str, str], Decimal] = {}
    for movement in movements:
        batch_id = getattr(movement, "batch_id", None)
        if not batch_id:
            continue
        key = (str(movement.company), str(movement.item_code), str(movement.warehouse))
        bkey = (*key, str(batch_id))
        if bkey not in batch_projected:
            batch_projected[bkey] = _decimal_value(get_batch_qty(str(batch_id), key[2], company=key[0]))
        batch_projected[bkey] -= _decimal_value(movement.qty_change)
    return batch_projected


def _reject_negative_stock(projected: dict[tuple[str, str, str], Decimal], items: dict[tuple[str, str, str], Item]) -> None:
    """Bloquea una reversa que dejaría stock negativo en una bodega."""
    for key, value in projected.items():
        item = items[key]
        if value < 0 and not item.allow_negative_stock:
            raise PostingError(
                _(
                    "No se puede cancelar el movimiento de %(item_name)s: "
                    "la bodega %(warehouse)s quedaría con stock negativo."
                )
                % {"item_name": item.name, "warehouse": key[2]}
            )


def _reject_negative_batch_stock(
    batch_projected: dict[tuple[str, str, str, str], Decimal],
    items: dict[tuple[str, str, str], Item],
) -> None:
    """Bloquea una reversa que dejaría stock negativo en un lote."""
    for bkey, value in batch_projected.items():
        company, item_code, warehouse, batch_id = bkey
        item = items[(company, item_code, warehouse)]
        if value < 0 and not item.allow_negative_stock:
            raise PostingError(
                _(
                    "No se puede cancelar el movimiento de %(item_name)s: "
                    "el lote %(batch)s en la bodega %(warehouse)s quedar?a con stock negativo."
                )
                % {"item_name": item.name, "batch": batch_id, "warehouse": warehouse}
            )


def _reject_negative_stock_value(
    projected: dict[tuple[str, str, str], Decimal],
    projected_value: dict[tuple[str, str, str], Decimal],
    items: dict[tuple[str, str, str], Item],
) -> None:
    """Bloquea una reversa que dejaría valor negativo con cantidad no negativa.

    Una bodega con unidades disponibles no puede quedar valuada por debajo de
    cero: la evidencia de costo dejaría de ser interpretable (#2343).
    """
    for key, value in projected_value.items():
        if value < 0 and projected[key] >= 0:
            raise PostingError(
                _(
                    "No se puede cancelar el movimiento de %(item_name)s: "
                    "la bodega %(warehouse)s quedaría con un valor de inventario negativo."
                )
                % {"item_name": items[key].name, "warehouse": key[2]}
            )


def _validate_stock_reversal_capacity(movements: Sequence[StockLedgerEntry]) -> None:
    """Reject reversals that leave a bin or batch with forbidden negative stock.

    Valida el resultado final por art?culo/bodega y por lote cuando aplica.
    Bloquea el bin para serializar con otras reversas concurrentes (#1868).
    """
    projected, projected_value, items = _project_stock_reversal_bins(movements)
    batch_projected = _project_stock_reversal_batches(movements)
    _reject_negative_stock(projected, items)
    _reject_negative_stock_value(projected, projected_value, items)
    _reject_negative_batch_stock(batch_projected, items)


def _build_purchase_receipt_ledger_entries(document, company, bridge_account_id, ledger_code):

    entries: list[GLEntry] = []
    for context in _document_contexts(document, ledger_code=ledger_code):
        context = _inventory_ledger_context(context, document)
        for line in _document_items(document):
            if _should_skip_non_stock_line(line):
                continue
            qty = _line_qty_generic(line)
            rate = _line_rate_generic(line)
            amount = _decimal_value(getattr(line, "amount", None)) or _quantize_gl_amount(qty * rate)
            if getattr(document, "is_return", False) and getattr(line, "_inventory_cost_amount", None) is not None:
                amount = _decimal_value(line._inventory_cost_amount)
            value = _signed_amount(document, amount)
            inventory_account_id = _require_account(
                _warehouse_inventory_account_id(document, line, company),
                "Falta la cuenta de inventario para una linea de recepcion de compra.",
            )
            entries.extend(
                _normal_entries_for_amount(
                    context=context,
                    debit_account_id=inventory_account_id,
                    credit_account_id=bridge_account_id,
                    amount=value,
                    debit_remarks="Recepción de compra",
                    credit_remarks="Cuenta puente compras",
                )
            )
    return _add_entries(entries)


def post_purchase_receipt(document: PurchaseReceipt, ledger_code: str | None = None) -> list[GLEntry]:
    """Genera Stock Ledger y GL para una recepción de compra aprobada."""
    from cacao_accounting.approval_engine import assert_execution_authorized

    assert_execution_authorized(document)
    if getattr(document, "docstatus", 0) != 1:
        raise PostingError(_("Solo se puede contabilizar una recepción de compra aprobada."))
    if _has_active_gl_entries(document):
        raise PostingError(_DOCUMENTO_YA_CONTABILIZADO_MSG)

    company = _company_for(document)
    # #2374: la recepción comparte el lock de Entity con el cambio de método de
    # valuación antes de crear SLE/SVL; así el guard ve la actividad y rechaza
    # el cambio, o el posting espera al cambio ya confirmado.
    _valuation_method_for_company(company)
    from cacao_accounting.compras.purchase_reconciliation_service import get_matching_config
    from cacao_accounting.compras.purchase_reconciliation_service import (
        allocate_purchase_invoice_receipt_lines,
        create_purchase_receipt_return_allocations,
    )

    get_matching_config(company)
    bridge_account_id = _resolve_item_account_id(None, company, "bridge")
    bridge_account_id = _require_account(
        bridge_account_id,
        "Falta la cuenta puente configurada para la compañía.",
    )
    if document.is_return:
        create_purchase_receipt_return_allocations(document.id)
        _prepare_purchase_return_inventory_costs(document)
    else:
        allocate_purchase_invoice_receipt_lines(document.id)
    from cacao_accounting.document_flow.service import refresh_source_caches_for_target

    refresh_source_caches_for_target("purchase_receipt", document.id)
    engine_payload = _post_with_calculation_engine_payload(document, ledger_code=ledger_code) if bridge_account_id else None
    landed_cost_result = engine_payload.results.get("landed_cost") if engine_payload is not None else None
    movements = _create_stock_ledger_for_document_type(document, Decimal("1"), landed_cost_result=landed_cost_result)
    if not movements:
        raise PostingError(_("No se generaron movimientos de inventario para esta recepción de compra."))
    if landed_cost_result is not None:
        _persist_landed_cost_allocations(
            document=document,
            items=list(getattr(document, "_inventory_posting_items", []) or _document_items(document)),
            landed_cost_result=landed_cost_result,
            create_valuation_adjustment=False,
        )

    if bridge_account_id and engine_payload is not None:
        result = engine_payload.entries
    elif bridge_account_id:
        result = _build_purchase_receipt_ledger_entries(document, company, bridge_account_id, ledger_code)
    else:
        result = []

    from cacao_accounting.compras.purchase_reconciliation_service import EventType, emit_economic_event

    emit_economic_event(
        event_type=EventType.GOODS_RECEIVED,
        company=company,
        document_type="purchase_receipt",
        document_id=document.id,
        payload={"supplier_id": str(document.supplier_id), "posting_date": str(document.posting_date)},
    )

    return result


def _persisted_outbound_cost(document: Any, line: Any) -> Decimal | None:
    """Costo de salida del mayor de inventario persistido para la linea.

    AUDIT-004: el GL de salidas no debe depender del atributo transitorio de
    sesion ``_inventory_cost_amount``; resuelve el monto desde el
    StockLedgerEntry publicado (columna persistida) cuando el atributo no esta
    disponible. Devuelve None si el voucher no tiene salidas registradas.
    """
    voucher_type = _get_voucher_type(document)
    voucher_id = _get_voucher_id(document)
    item_code = getattr(line, "item_code", None)
    if not item_code or not voucher_id:
        return None
    warehouse = (
        getattr(line, "warehouse", None)
        or getattr(line, "source_warehouse", None)
        or getattr(document, "from_warehouse", None)
    )
    query = select(func.coalesce(func.sum(-StockLedgerEntry.stock_value_difference), 0)).where(
        StockLedgerEntry.company == document.company,
        StockLedgerEntry.voucher_type == voucher_type,
        StockLedgerEntry.voucher_id == voucher_id,
        StockLedgerEntry.item_code == item_code,
        StockLedgerEntry.qty_change < 0,
    )
    if warehouse:
        query = query.where(StockLedgerEntry.warehouse == warehouse)
    total = _decimal_value(database.session.execute(query).scalar_one())
    return total if total > 0 else None


def _get_delivery_note_line_value(document: DeliveryNote, line: Any) -> Decimal:
    """Get the value for a delivery note line."""
    qty = _line_qty_generic(line)
    rate = _line_rate_generic(line)
    amount = _decimal_value(getattr(line, "amount", None)) or _quantize_gl_amount(qty * rate)
    cost_amount = getattr(line, "_inventory_cost_amount", None)
    if cost_amount is None:
        cost_amount = _persisted_outbound_cost(document, line)
    return _signed_amount(document, cost_amount if cost_amount is not None else amount)


def _create_delivery_note_gl_entries(
    document: DeliveryNote,
    company: str,
    ledger_code: str | None,
) -> list[GLEntry]:
    """Create GL entries for delivery note."""
    entries: list[GLEntry] = []
    for context in _document_contexts(document, ledger_code=ledger_code):
        context = _inventory_ledger_context(context, document)
        for line in _document_items(document):
            if _should_skip_non_stock_line(line):
                continue
            value = _get_delivery_note_line_value(document, line)
            inventory_account_id = _require_account(
                _warehouse_inventory_account_id(document, line, company),
                "Falta la cuenta de inventario para una linea de nota de entrega.",
            )
            expense_account_id = _require_account(
                _account_id_for_item(line, company, "cogs"),
                "Falta la cuenta de costo de ventas para una linea de nota de entrega.",
            )
            entries.extend(
                _normal_entries_for_amount(
                    context=context,
                    debit_account_id=expense_account_id,
                    credit_account_id=inventory_account_id,
                    amount=value,
                    debit_remarks="Costo de ventas",
                )
            )
    return entries


def post_delivery_note(document: DeliveryNote, ledger_code: str | None = None) -> list[GLEntry]:
    """Genera Stock Ledger y GL para una nota de entrega aprobada."""
    from cacao_accounting.approval_engine import assert_execution_authorized

    assert_execution_authorized(document)
    if getattr(document, "docstatus", 0) != 1:
        raise PostingError(_("Solo se puede contabilizar una nota de entrega aprobada."))
    if _has_active_gl_entries(document):
        raise PostingError(_DOCUMENTO_YA_CONTABILIZADO_MSG)

    company = _company_for(document)
    movements = _create_stock_ledger_for_document_type(document, Decimal("-1"))
    if not movements:
        raise PostingError(_("No se generaron movimientos de inventario para esta nota de entrega."))

    entries = _create_delivery_note_gl_entries(document, company, ledger_code)
    return _add_entries(entries)


def _journal_line_book_rate(
    *,
    line_currency: str,
    book_currency: str,
    header_currency: str,
    base_currency: str,
    line_exchange_rate: Decimal | None,
    header_exchange_rate: Decimal | None,
    document_exchange_rate: Decimal | None,
    posting_date: date,
) -> Decimal:
    """Resuelve la tasa efectiva de una línea a la moneda de un libro."""
    if line_currency == book_currency:
        return Decimal("1")
    if line_currency == header_currency:
        line_to_header_rate = Decimal("1")
    elif line_currency == base_currency:
        line_to_header_rate = _lookup_exchange_rate(line_currency, header_currency, posting_date)
    else:
        line_to_header_rate = line_exchange_rate or _lookup_exchange_rate(line_currency, header_currency, posting_date)

    if book_currency == header_currency:
        header_to_book_rate = Decimal("1")
    elif header_exchange_rate is not None:
        header_to_book_rate = header_exchange_rate
    elif document_exchange_rate is not None and base_currency != book_currency:
        header_to_book_rate = document_exchange_rate * _lookup_exchange_rate(base_currency, book_currency, posting_date)
    else:
        header_to_book_rate = _lookup_exchange_rate(header_currency, book_currency, posting_date)

    effective_rate = line_to_header_rate * header_to_book_rate
    if effective_rate <= 0:
        raise _invalid_exchange_rate_error()
    return effective_rate


def _comprobante_line_value(
    context: LedgerContext,
    original_value: Decimal,
    document_context: LedgerContext | None = None,
) -> tuple[LedgerContext, Decimal]:
    """Convert a journal line to the destination book currency.

    Las tasas específicas de una línea se expresan contra la moneda
    transaccional de la cabecera. La conversión continúa desde esa moneda a
    la moneda de cada libro usando su tasa histórica directa; si no existe,
    utiliza la moneda base del documento como puente.
    """
    if not context.transaction_currency or not context.company_currency:
        return context, original_value
    base_context = document_context or context
    line_currency = context.transaction_currency
    book_currency = context.company_currency
    base_currency = base_context.document_base_currency
    if not base_currency:
        raise PostingError(_("El comprobante requiere moneda base para convertir sus líneas."))
    header_currency = base_context.transaction_currency
    if not header_currency:
        raise PostingError(_("El comprobante requiere moneda transaccional para convertir sus líneas."))

    effective_rate = _journal_line_book_rate(
        line_currency=line_currency,
        book_currency=book_currency,
        header_currency=header_currency,
        base_currency=base_currency,
        line_exchange_rate=context.exchange_rate,
        header_exchange_rate=base_context.exchange_rate,
        document_exchange_rate=base_context.document_exchange_rate,
        posting_date=context.posting_date,
    )
    converted_value = _to_company_currency(original_value, effective_rate, book_currency)
    line_context = context.__class__(**{**context.__dict__, "exchange_rate": effective_rate})
    return line_context, converted_value


def _comprobante_entry_params(
    context: LedgerContext,
    line: Any,
    account_id: str,
    company_value: Decimal,
    original_value: Decimal,
    is_fy_closing: bool,
    *,
    is_reversal: bool = False,
    reversal_of: str | None = None,
) -> GLEntryParams:
    is_debit = company_value > 0
    return GLEntryParams(
        account_id=account_id,
        debit=company_value if is_debit else Decimal("0"),
        credit=Decimal("0") if is_debit else abs(company_value),
        debit_in_account_currency=original_value if is_debit and context.transaction_currency else None,
        credit_in_account_currency=abs(original_value) if not is_debit and context.transaction_currency else None,
        party_type=getattr(line, "third_type", None),
        party_id=getattr(line, "third_code", None),
        reference_type=getattr(line, "reference_type", None) or getattr(line, "internal_reference", None),
        reference_name=getattr(line, "reference_name", None)
        or getattr(line, "reference_open_item_id", None)
        or getattr(line, "internal_reference_id", None)
        or getattr(line, "reference", None),
        reference_open_item_id=getattr(line, "reference_open_item_id", None),
        economic_line_id=getattr(line, "economic_line_id", None) or getattr(line, "id", None),
        bank_account_id=getattr(line, "bank_account_id", None),
        is_advance=bool(getattr(line, "is_advance", False)),
        cost_center_code=getattr(line, "cost_center", None),
        unit_code=getattr(line, "unit", None),
        project_code=getattr(line, "project", None),
        entry_remarks=getattr(line, "memo", None) or getattr(line, "line_memo", None),
        is_reversal=is_reversal,
        reversal_of=reversal_of,
        is_fiscal_year_closing=is_fy_closing,
    )


def _manual_reversal_source_entry(
    document: ComprobanteContable,
    line: Any,
    context: LedgerContext,
) -> GLEntry | None:
    """Find the GL row corresponding to one line of a manual journal reversal."""
    if not document.reversal_of:
        return None
    economic_line_id = getattr(line, "economic_line_id", None)
    if not economic_line_id:
        raise PostingError(_("La línea de reversión no conserva su identidad contable de origen."))
    source_entries = (
        database.session.execute(
            select(GLEntry).where(
                GLEntry.voucher_type == JOURNAL_TRANSACTION_TYPE,
                GLEntry.voucher_id == document.reversal_of,
                GLEntry.company == document.entity,
                GLEntry.ledger_id == context.ledger_id,
                GLEntry.economic_line_id == economic_line_id,
                GLEntry.is_cancelled.is_(False),
            )
        )
        .scalars()
        .all()
    )
    if len(source_entries) != 1:
        raise PostingError(_("No se encontró una línea GL de origen única para la reversión."))
    return source_entries[0]


def _manual_reversal_matches_source(
    source_entry: GLEntry,
    line: Any,
    context: LedgerContext,
    account_id: str,
    original_value: Decimal,
) -> bool:
    """Confirm the reversal preserves the source line's accounting effect."""
    expected_reference_type = getattr(line, "reference_type", None) or getattr(line, "internal_reference", None)
    expected_reference_name = (
        getattr(line, "reference_name", None)
        or getattr(line, "reference_open_item_id", None)
        or getattr(line, "internal_reference_id", None)
        or getattr(line, "reference", None)
    )
    source_original_value = (source_entry.credit_in_account_currency or Decimal("0")) - (
        source_entry.debit_in_account_currency or Decimal("0")
    )
    return all(
        (
            source_entry.account_id == account_id,
            source_original_value == original_value,
            source_entry.account_currency == context.transaction_currency,
            source_entry.company_currency == context.company_currency,
            source_entry.party_type == getattr(line, "third_type", None),
            source_entry.party_id == getattr(line, "third_code", None),
            source_entry.reference_type == expected_reference_type,
            source_entry.reference_name == expected_reference_name,
            source_entry.reference_open_item_id == getattr(line, "reference_open_item_id", None),
            source_entry.bank_account_id == getattr(line, "bank_account_id", None),
            source_entry.is_advance == bool(getattr(line, "is_advance", False)),
            source_entry.cost_center_code == getattr(line, "cost_center", None),
            source_entry.unit_code == getattr(line, "unit", None),
            source_entry.project_code == getattr(line, "project", None),
        )
    )


def _validate_manual_reversal_ledgers(
    document: ComprobanteContable,
    lines: list[Any],
    contexts: list[LedgerContext],
) -> None:
    """Ensure every source ledger line is represented in the reversal."""
    if not document.reversal_of:
        return
    for line in lines:
        economic_line_id = getattr(line, "economic_line_id", None)
        if not economic_line_id:
            raise PostingError(_("La línea de reversión no conserva su identidad contable de origen."))
        source_ledgers = set(
            database.session.execute(
                select(GLEntry.ledger_id).where(
                    GLEntry.voucher_type == JOURNAL_TRANSACTION_TYPE,
                    GLEntry.voucher_id == document.reversal_of,
                    GLEntry.company == document.entity,
                    GLEntry.economic_line_id == economic_line_id,
                    GLEntry.is_cancelled.is_(False),
                )
            )
            .scalars()
            .all()
        )
        line_book = str(getattr(line, "book", None) or "")
        reversal_ledgers = {
            context.ledger_id
            for context in contexts
            if not line_book
            or not (book := database.session.get(Book, context.ledger_id))
            or line_book in {book.id, book.code}
        }
        if source_ledgers and source_ledgers != reversal_ledgers:
            raise PostingError(_("La reversión debe incluir cada libro contable de la línea de origen."))

        for context in contexts:
            if context.ledger_id not in reversal_ledgers:
                continue
            _manual_reversal_source_entry(document, line, context)

    transition_types = database.session.execute(
        select(DocumentTransition.transition_type).where(
            DocumentTransition.source_type == JOURNAL_TRANSACTION_TYPE,
            DocumentTransition.source_id == document.reversal_of,
            DocumentTransition.target_type == JOURNAL_TRANSACTION_TYPE,
            DocumentTransition.target_id == document.id,
        )
    ).scalars()
    has_reversal_transition = any(
        transition_type == "reversal"
        or (
            transition_type.startswith(JOURNAL_REVERSAL_RETRY_PREFIX)
            and transition_type.removeprefix(JOURNAL_REVERSAL_RETRY_PREFIX).isdigit()
            and len(transition_type.removeprefix(JOURNAL_REVERSAL_RETRY_PREFIX)) == 5
        )
        for transition_type in transition_types
    )
    if not has_reversal_transition:
        raise PostingError(_("La reversión manual no tiene una transición válida."))


def _post_comprobante_line(
    document: ComprobanteContable,
    line: ComprobanteContableDetalle,
    context: LedgerContext,
    company: str,
    is_fy_closing: bool,
) -> tuple[GLEntry, Decimal]:
    """Build one GL row, retaining exact source amounts for a manual reversal."""
    original_value = _decimal_value(getattr(line, "value", None))
    if original_value == 0:
        raise PostingError(_("Las lineas del comprobante contable deben tener un valor distinto de cero."))
    account_id = _account_id_for_comprobante_line(line, company, allow_inactive=bool(document.reversal_of))
    line_currency = getattr(line, "currency_id", None) or context.transaction_currency
    line_context = _ledger_context_with_currency(context, line_currency, getattr(line, "exchange_rate", None))
    line_context, company_value = _comprobante_line_value(line_context, original_value, document_context=context)
    source_entry = _manual_reversal_source_entry(document, line, line_context)
    reversal_entry_id = None
    if source_entry:
        if not _manual_reversal_matches_source(source_entry, line, line_context, account_id, original_value):
            raise PostingError(_("La línea de reversión no coincide con su línea GL de origen."))
        original_value = (source_entry.credit_in_account_currency or Decimal("0")) - (
            source_entry.debit_in_account_currency or Decimal("0")
        )
        company_value = source_entry.credit - source_entry.debit
        line_context = line_context.__class__(**{**line_context.__dict__, "exchange_rate": source_entry.exchange_rate})
        reversal_entry_id = str(source_entry.id)
    params = _comprobante_entry_params(
        line_context,
        line,
        account_id,
        company_value,
        original_value,
        is_fy_closing,
        is_reversal=bool(document.reversal_of),
        reversal_of=reversal_entry_id,
    )
    return _create_gl_entry(context=line_context, params=params), company_value


def post_comprobante_contable(document: ComprobanteContable, ledger_code: str | Sequence[str] | None = None) -> list[GLEntry]:
    """Genera GL para un comprobante contable manual."""
    from cacao_accounting.approval_engine import assert_execution_authorized

    assert_execution_authorized(document)
    if _has_active_gl_entries(document):
        raise PostingError(_DOCUMENTO_YA_CONTABILIZADO_MSG)

    company = _company_for(document)
    lines = _comprobante_lines(document)
    if not lines:
        raise PostingError(_("El comprobante contable no contiene lineas."))
    _validate_manual_journal_dimensions(company, lines)

    entries: list[GLEntry] = []
    is_fy_closing = bool(getattr(document, "is_fiscal_year_closing", False))
    contexts = _document_contexts(document, ledger_code=ledger_code)
    _validate_manual_reversal_ledgers(document, lines, contexts)
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, append_journal_rounding_lines

    try:
        lines = append_journal_rounding_lines(document, lines)
    except JournalValidationError as exc:
        raise PostingError(str(exc)) from exc
    for context in contexts:
        context_book = database.session.get(Book, context.ledger_id) if context.ledger_id else None
        total_value = Decimal("0")
        for line in lines:
            line_book = str(getattr(line, "book", None) or "")
            if line_book and context_book and line_book not in {context_book.id, context_book.code}:
                continue
            entry, company_value = _post_comprobante_line(document, line, context, company, is_fy_closing)
            entries.append(entry)
            total_value += company_value
        if total_value != 0:
            raise PostingError(_("El comprobante contable no está balanceado en la moneda del libro."))

    if not entries:
        raise PostingError(_("El comprobante contable no generó ninguna entrada en los libros activos."))
    return _add_entries(entries)


def _validate_manual_journal_dimensions(company: str, lines: Sequence[Any]) -> None:
    """Prevent posting journal lines with dimensions owned by another company."""
    for line in lines:
        bank_account_id = getattr(line, "bank_account_id", None)
        _validate_manual_journal_bank_account(company, bank_account_id)
        _validate_journal_dimension(
            company,
            getattr(line, "cost_center", None),
            CostCenter,
            _("El centro de costo no existe."),
        )
        _validate_journal_dimension(
            company,
            getattr(line, "unit_code", None) or getattr(line, "unit", None),
            Unit,
            _("La unidad no existe o no pertenece a la compañía del comprobante."),
        )
        _validate_journal_dimension(
            company,
            getattr(line, "project_code", None) or getattr(line, "project", None),
            Project,
            _("El proyecto no existe o no pertenece a la compañía del comprobante."),
        )


def _validate_manual_journal_bank_account(company: str, bank_account_id: str | None) -> None:
    """Reject a bank account that is missing or belongs to another company."""
    if not bank_account_id:
        return
    bank_account = database.session.get(BankAccount, bank_account_id)
    if not bank_account or bank_account.company != company:
        raise PostingError(_("La cuenta bancaria no existe o no pertenece a la compañía del comprobante."))


def _validate_journal_dimension(company: str, code: str | None, model: Any, error_message: str) -> None:
    """Validate a journal dimension against the owning company."""
    if not code:
        return
    dimension = database.session.query(model).filter_by(code=code, entity=company).first()
    if not dimension:
        raise PostingError(error_message)


def post_stock_entry(document: StockEntry, ledger_code: str | None = None) -> list[GLEntry]:
    """Genera Stock Ledger y GL para movimientos de inventario valuado."""
    from cacao_accounting.approval_engine import assert_execution_authorized

    assert_execution_authorized(document)
    if getattr(document, "docstatus", 0) != 1:
        raise PostingError(_("Solo se puede contabilizar una entrada de stock aprobada."))
    if _has_active_gl_entries(document):
        raise PostingError(_ERROR_YA_TIENE_ENTRADAS_GL)

    company = _company_for(document)
    # Todas las rutas de actividad comparten el lock de Entity con el cambio
    # de método de valuación; no solo los consumos FIFO (#1881).
    _valuation_method_for_company(company)
    purpose = getattr(document, "purpose", "").lower()
    for line in database.session.execute(select(StockEntryItem).filter_by(stock_entry_id=document.id)).scalars():
        _validate_stock_entry_warehouses(document, line)
    if purpose == "material_transfer":
        _validate_material_transfer_accounts(document, company)

    _validate_stock_reconciliation_dimensions(document, company)

    movements = _create_stock_ledger(document)

    # In Material Transfer, we only generate GL if source and target warehouses
    # use different GL accounts. Otherwise, it's just a stock movement.
    if purpose == "material_transfer" and not _is_cross_account_transfer(document, company):
        _document_contexts(document, ledger_code=ledger_code)
        return []

    entries = _create_stock_entry_gl_entries(document, company, purpose, ledger_code)

    _add_entries(entries)
    if not movements and not entries:
        raise PostingError(_("No se generan movimientos para este documento de inventario."))
    return entries


def _validate_material_transfer_accounts(document: StockEntry, company: str) -> None:
    """Require both warehouse inventory accounts before moving physical stock."""
    if document.purpose != "material_transfer":
        return
    items = database.session.execute(select(StockEntryItem).filter_by(stock_entry_id=document.id)).scalars().all()
    for line in items:
        _validate_stock_entry_warehouses(document, line)
        source_warehouse = line.source_warehouse or document.from_warehouse
        target_warehouse = line.target_warehouse or document.to_warehouse
        if source_warehouse == target_warehouse:
            raise PostingError(_("La transferencia de material requiere bodegas de origen y destino distintas."))
        source_acc = warehouse_inventory_account_id(source_warehouse, company)
        target_acc = warehouse_inventory_account_id(target_warehouse, company)
        if not source_acc or not target_acc:
            raise PostingError(_("La transferencia requiere cuenta de inventario en ambas bodegas."))


def _is_cross_account_transfer(document: StockEntry, company: str) -> bool:
    """Check if any line in a transfer moves goods between warehouses with different GL accounts."""
    if document.purpose != "material_transfer":
        return False
    items = database.session.execute(select(StockEntryItem).filter_by(stock_entry_id=document.id)).scalars().all()
    for line in items:
        source_acc = warehouse_inventory_account_id(line.source_warehouse or document.from_warehouse, company)
        target_acc = warehouse_inventory_account_id(line.target_warehouse or document.to_warehouse, company)
        if source_acc and target_acc and source_acc != target_acc:
            return True
    return False


def _create_stock_entry_gl_entries(
    document: StockEntry,
    company: str,
    purpose: str,
    ledger_code: str | None,
) -> list[GLEntry]:
    """Create GL entries for a stock entry document."""
    entries: list[GLEntry] = []
    items = database.session.execute(select(StockEntryItem).filter_by(stock_entry_id=document.id)).scalars().all()
    for context in _document_contexts(document, ledger_code=ledger_code):
        context = _inventory_ledger_context(context, document)
        for line in items:
            _add_stock_entry_line_gl_entries(
                entries=entries,
                context=context,
                document=document,
                company=company,
                line=line,
                purpose=purpose,
            )
    return entries


def _inventory_rounding_account_id(document: Any, line: StockEntryItem, company: str, purpose: str) -> str:
    """Resuelve la cuenta de regularización o el offset del documento."""
    from cacao_accounting.database import CompanyDefaultAccount

    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company=company)).scalar_one_or_none()
    rounding_account_id = getattr(defaults, "default_rounding_account_id", None)
    if rounding_account_id:
        return str(rounding_account_id)
    return _get_offset_account_for_line(document, line, company, purpose)


def _add_stock_entry_line_gl_entries(
    entries: list[GLEntry],
    context: LedgerContext,
    document: StockEntry,
    company: str,
    line: StockEntryItem,
    purpose: str,
) -> None:
    """Add GL entries for a single stock entry line y su residuo de redondeo."""
    amount = _get_stock_entry_line_amount(document, line, purpose)
    residual = _decimal_value(getattr(line, "_inventory_rounding_residual", None))
    if amount <= 0 and residual == 0:
        return

    _validate_stock_line_dimensions(line, company)
    dimension_kwargs = _get_dimension_kwargs(document, line)

    if purpose == "material_transfer":
        source_acc = warehouse_inventory_account_id(line.source_warehouse or document.from_warehouse, company)
        target_acc = warehouse_inventory_account_id(line.target_warehouse or document.to_warehouse, company)
        if source_acc and target_acc and source_acc != target_acc:
            entries.extend(
                _normal_entries_for_amount(
                    context=context,
                    debit_account_id=target_acc,
                    credit_account_id=source_acc,
                    amount=amount,
                    **dimension_kwargs,
                    debit_remarks="Transferencia inventario (Entrada)",
                    credit_remarks="Transferencia inventario (Salida)",
                )
            )
        return

    inventory_account_id = _get_inventory_account_for_line(document, line, company, purpose)
    offset_account_id = _get_offset_account_for_line(document, line, company, purpose)

    if purpose == "stock_reconciliation":
        _add_reconciliation_entries(entries, context, inventory_account_id, offset_account_id, amount, line, dimension_kwargs)
    elif purpose in ("material_receipt", "adjustment_positive"):
        entries.extend(
            _normal_entries_for_amount(
                context=context,
                debit_account_id=inventory_account_id,
                credit_account_id=offset_account_id,
                amount=amount,
                **dimension_kwargs,
                debit_remarks="Ingreso de inventario",
                credit_remarks="Cuenta puente compras",
            )
        )
    else:
        entries.extend(
            _normal_entries_for_amount(
                context=context,
                debit_account_id=offset_account_id,
                credit_account_id=inventory_account_id,
                amount=amount,
                **dimension_kwargs,
                debit_remarks="Costo de material",
                credit_remarks="Salida de inventario",
            )
        )

    if residual != 0:
        rounding_account_id = _inventory_rounding_account_id(document, line, company, purpose)
        if residual > 0:
            debit_account_id, credit_account_id = rounding_account_id, inventory_account_id
        else:
            debit_account_id, credit_account_id = inventory_account_id, rounding_account_id
        entries.extend(
            _normal_entries_for_amount(
                context=context,
                debit_account_id=debit_account_id,
                credit_account_id=credit_account_id,
                amount=abs(residual),
                **dimension_kwargs,
                debit_remarks=_("Regularización de residuo de inventario"),
                credit_remarks=_("Regularización de residuo de inventario"),
            )
        )


def _get_stock_entry_line_amount(document: StockEntry, line: StockEntryItem, purpose: str) -> Decimal:
    """Get the amount for a stock entry line based on its purpose."""
    if purpose == "stock_reconciliation":
        return abs(_decimal_value(line.stock_value_difference))

    cost_amount = getattr(line, "_inventory_cost_amount", None)
    if cost_amount is None:
        if purpose == "adjustment_negative" and _line_qty(line) == 0:
            cost_amount = _inventory_value_in_functional_currency(document, _decimal_value(line.amount))
        else:
            # AUDIT-004: resolver desde el mayor persistido cuando la sesion de
            # posting no sembro el atributo transitorio de costo de salida.
            cost_amount = _persisted_outbound_cost(document, line)
    if cost_amount is not None:
        return _decimal_value(cost_amount)

    if _decimal_value(line.amount) > 0:
        return _decimal_value(line.amount)

    rate = _decimal_value(line.valuation_rate or line.basic_rate)
    if rate > 0:
        return _line_qty(line) * rate

    return Decimal("0")


def _inventory_warehouse_for_purpose(document: StockEntry, line: StockEntryItem, purpose: str) -> str | None:
    """Resuelve la bodega efectiva del movimiento para la cuenta de inventario."""
    if purpose in {"material_issue", "adjustment_negative"}:
        return line.source_warehouse or document.from_warehouse
    if purpose in {"material_receipt", "adjustment_positive"}:
        return line.target_warehouse or document.to_warehouse
    return (
        getattr(line, "warehouse", None)
        or line.target_warehouse
        or line.source_warehouse
        or document.to_warehouse
        or document.from_warehouse
    )


def _get_inventory_account_for_line(document: StockEntry, line: StockEntryItem, company: str, purpose: str) -> str:
    """Get the inventory account for a stock entry line."""
    warehouse = _inventory_warehouse_for_purpose(document, line, purpose)
    account = warehouse_inventory_account_id(warehouse, company)
    return _require_account(account, "Falta la cuenta de inventario para la linea de stock.")


def _get_offset_account_for_line(document: StockEntry, line: StockEntryItem, company: str, purpose: str) -> str:
    """Get the offset account for a stock entry line."""
    # INV-04: Recepción manual sin origen documental debe usar cuenta de ajuste
    if purpose == "material_receipt":
        has_source = database.session.execute(
            select(DocumentRelation.id)
            .filter_by(target_type="stock_entry", target_id=document.id, target_item_id=line.id, status="active")
            .limit(1)
        ).scalar_one_or_none()
        offset_type = "inventory_adjustment" if not has_source else "bridge"
    else:
        offset_type = "inventory_adjustment"
    if purpose == "stock_reconciliation":
        account = getattr(document, "adjustment_account_id", None)
        if account:
            return _require_company_account(
                account,
                company,
                "La cuenta de ajuste de conciliación debe pertenecer a la compañía del documento.",
            )
    else:
        account = _account_id_for_item(line, company, offset_type)
    return _require_company_account(
        account or _account_id_for_item(line, company, offset_type),
        company,
        "Falta la cuenta de contrapartida para la linea de stock.",
    )


def _validate_stock_reconciliation_dimensions(document: StockEntry, company: str) -> None:
    """Valida que las dimensiones del documento pertenezcan a la compañía."""
    dimensions = (
        (CostCenter, getattr(document, "cost_center_code", None), "centro de costo"),
        (Unit, getattr(document, "unit_code", None), "unidad"),
        (Project, getattr(document, "project_code", None), "proyecto"),
    )
    for model, code, label in dimensions:
        if not code:
            continue
        exists = database.session.execute(
            select(model.id).where(model.entity == company, model.code == code)
        ).scalar_one_or_none()
        if exists is None:
            raise PostingError(_("El %(label)s del documento no pertenece a la compañía.") % {"label": label})


def _validate_stock_line_dimensions(line: StockEntryItem, company: str) -> None:
    """Exige que las dimensiones del detalle pertenezcan a la compañía (#1888)."""
    checks = (
        (CostCenter, getattr(line, "cost_center_code", None), _("centro de costo")),
        (Project, getattr(line, "project_code", None), _("proyecto")),
    )
    for model, code, label in checks:
        if not code:
            continue
        exists = database.session.execute(
            select(model.id).where(model.entity == company, model.code == code)
        ).scalar_one_or_none()
        if exists is None:
            raise PostingError(_("La dimensión %(label)s no pertenece a la compañía del documento.") % {"label": label})


def _get_dimension_kwargs(document: StockEntry, line: StockEntryItem | None = None) -> dict[str, Any]:
    """Get dimension kwargs, donde el detalle de línea precede a la cabecera."""
    line_cost_center = getattr(line, "cost_center_code", None)
    line_project = getattr(line, "project_code", None)
    return {
        "cost_center_code": line_cost_center or getattr(document, "cost_center_code", None),
        "unit_code": getattr(document, "unit_code", None),
        "project_code": line_project or getattr(document, "project_code", None),
    }


def _add_reconciliation_entries(
    entries: list[GLEntry],
    context: LedgerContext,
    inventory_account_id: str,
    offset_account_id: str,
    amount: Decimal,
    line: StockEntryItem,
    dimension_kwargs: dict[str, Any],
) -> None:
    """Add GL entries for stock reconciliation purpose."""
    value_difference = _decimal_value(line.stock_value_difference)
    if value_difference > 0:
        entries.extend(
            _normal_entries_for_amount(
                context=context,
                debit_account_id=inventory_account_id,
                credit_account_id=offset_account_id,
                amount=amount,
                **dimension_kwargs,
                debit_remarks="Ajuste de valor de inventario",
                credit_remarks="Conciliación de inventario",
            )
        )
    else:
        entries.extend(
            _normal_entries_for_amount(
                context=context,
                debit_account_id=offset_account_id,
                credit_account_id=inventory_account_id,
                amount=amount,
                **dimension_kwargs,
                debit_remarks="Conciliación de inventario",
                credit_remarks="Ajuste de valor de inventario",
            )
        )


def post_document_to_gl(document: Any, ledger_code: str | None = None) -> list[GLEntry]:
    """Genera entradas contables para un documento ya aprobado.

    Además de las líneas GL, mantiene el subledger documental AR/AP
    consistente para los documentos que abren saldos de tercero (facturas,
    notas de crédito/débito y comprobantes con líneas de tercero). La apertura
    es idempotente; ``submit_document`` sigue llamando a los servicios del
    subledger sin duplicar movimientos.
    """
    from cacao_accounting.approval_engine import assert_execution_authorized

    assert_execution_authorized(document)
    if not isinstance(document, StockEntry) and _has_active_gl_entries(document):
        raise PostingError(_ERROR_YA_TIENE_ENTRADAS_GL)
    if isinstance(document, SalesInvoice):
        entries = post_sales_invoice(document, ledger_code=ledger_code)
    elif isinstance(document, PurchaseInvoice):
        entries = post_purchase_invoice(document, ledger_code=ledger_code)
    elif isinstance(document, PurchaseReceipt):
        entries = post_purchase_receipt(document, ledger_code=ledger_code)
    elif isinstance(document, DeliveryNote):
        entries = post_delivery_note(document, ledger_code=ledger_code)
    elif isinstance(document, PaymentEntry):
        entries = post_payment_entry(document, ledger_code=ledger_code)
    elif isinstance(document, StockEntry):
        entries = post_stock_entry(document, ledger_code=ledger_code)
    elif isinstance(document, ComprobanteContable):
        entries = post_comprobante_contable(document, ledger_code=ledger_code)
    elif isinstance(document, ImportLandedCost):
        entries = post_import_landed_cost(document)
    else:
        raise PostingError(_("Tipo de documento no soportado para posting contable."))
    _post_document_ar_ap(document, entries)
    return entries


def _post_document_ar_ap(document: Any, entries: Iterable[GLEntry]) -> None:
    """Mantiene el subledger AR/AP consistente con las líneas GL generadas.

    Facturas, notas y pagos mantienen su subledger documental desde
    ``post_document_to_gl``. Las funciones son idempotentes por documento, de
    modo que la conciliación posterior (``post_payment_application_ar_ap``) no
    duplica movimientos.
    """
    from cacao_accounting.contabilidad.arap_ledger_service import (
        post_document_ar_ap,
        post_journal_ar_ap,
        post_payment_ar_ap,
    )

    if isinstance(document, PaymentEntry):
        post_payment_ar_ap(document, entries)
        # #1512: el saldo de las facturas se refresca después de aplicar el
        # pago al subledger; hacerlo antes descontaba dos veces la referencia.
        _refresh_referenced_outstanding(document)
    elif isinstance(document, ComprobanteContable) and getattr(document, "voucher_type", None) == "advance_settlement":
        # #2704: el neteo de anticipo solo publica GL; la aplicación AR/AP ya
        # la registró el flujo de conciliación y volver a moverla duplicaría
        # el subledger.
        return
    elif isinstance(document, ComprobanteContable):
        post_journal_ar_ap(document, entries)
    else:
        post_document_ar_ap(document, entries)
        from cacao_accounting.monetary_notes import post_initial_monetary_allocations

        post_initial_monetary_allocations(document)


def submit_document(document: Any, ledger_code: str | None = None) -> list[GLEntry]:
    """Aprueba y contabiliza un documento operativo de forma idempotente.

    Esta funcion es un primitiva de posting: genera GL entries y
    actualiza docstatus. No registra eventos de auditoria.
    ``log_submit()`` / ``log_cancel()`` son llamados por los handlers
    de ruta que invocan esta funcion (ej. ``ventas_entrega_submit``,
    ``bancos_pago_submit``).
    """
    document = _lock_document_for_transition(document)
    if getattr(document, "docstatus", 0) != 0:
        raise PostingError(_("Solo se puede aprobar un documento en borrador."))
    if _has_active_gl_entries(document):
        raise PostingError(_ERROR_YA_TIENE_ENTRADAS_GL)
    from cacao_accounting.internal_control_service import authorized_posting

    # #1877 + #2438: el allowance para escribir líneas internas solo existe dentro
    # del alcance del servicio de posting. La guardia resuelve el estado posteado
    # contra el valor persistido y el listener de transición recuerda el documento
    # en la transacción al primer flush; las líneas append-only legítimas se
    # autorizan en _guard_new_lines contra los documentos exactos del posting
    # (conciliación 2-way/3-way), sin recordar aquí documentos ya posteados en
    # transacciones anteriores.
    with authorized_posting(), database.session.begin_nested():
        document.docstatus = 1
        entries = post_document_to_gl(document, ledger_code=ledger_code)
        _validate_arap_gl_transition(document)
        # QR Validation support
        from cacao_accounting.printing.validation import ValidationService

        ValidationService().update_validation_from_document(document)
    return entries


def cancel_document(
    document: Any,
    *,
    reason: str | None = None,
    actor_user_id: str | None = None,
    cancellation_date: Any = None,
    requested_at: Any = None,
    authorization: str | None = None,
) -> list[GLEntry]:
    """Cancela un documento aprobado mediante reversos append-only.

    La fecha, periodo y tasas de las contrapartidas se toman de cada asiento
    original. ``reason`` y ``actor_user_id`` permiten registrar la transición
    de negocio sin alterar el documento ni el ledger histórico. La autorización
    ``pos`` permite al servicio POS cancelar facturas, entregas y cobros POS
    después de validar el permiso explícito ``anular`` y la compañía.
    """
    if authorization is None:
        return _cancel_document(
            document,
            reason=reason,
            actor_user_id=actor_user_id,
            cancellation_date=cancellation_date,
            requested_at=requested_at,
        )
    if authorization != "pos":
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))

    _authorize_pos_cancellation(document, actor_user_id)
    from cacao_accounting.approval_engine import approved_execution

    with approved_execution(document, str(actor_user_id)):
        return _cancel_document(
            document,
            reason=reason,
            actor_user_id=actor_user_id,
            cancellation_date=cancellation_date,
            requested_at=requested_at,
        )


def _authorize_pos_cancellation(document: Any, actor_user_id: str | None) -> None:
    """Authorize the explicit POS cancellation channel for a POS sale document."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    company = str(getattr(document, "company", None) or "")
    module_id = obtener_id_modulo_por_nombre("pos")
    actor = database.session.get(User, actor_user_id) if actor_user_id else None
    permissions = Permisos(modulo=module_id, usuario=str(actor.id)) if module_id and actor else None
    if (
        actor is None
        or actor.active is not True
        or permissions is None
        or not permissions.autorizado
        or not permissions.anular
        or not permissions.tiene_acceso_compania(company)
    ):
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
    if not _is_pos_cancellation_document(document, company):
        raise PostingError(_("No se encuentra autorizado para ejecutar esta acción."))


def _is_pos_cancellation_document(document: Any, company: str) -> bool:
    """Confirm the document is an invoice, delivery, or POS-created payment."""
    if isinstance(document, SalesInvoice):
        return bool(document.is_pos) and str(document.company or "") == company
    if isinstance(document, DeliveryNote):
        invoice_id = database.session.execute(
            select(SalesInvoice.id).where(
                SalesInvoice.company == company,
                SalesInvoice.is_pos.is_(True),
                SalesInvoice.delivery_note_id == document.id,
            )
        ).scalar_one_or_none()
        return invoice_id is not None
    if isinstance(document, PaymentEntry):
        reference_id = database.session.execute(
            select(PaymentReference.id)
            .join(SalesInvoice, SalesInvoice.id == PaymentReference.reference_id)
            .where(
                PaymentReference.payment_id == document.id,
                PaymentReference.reference_type == "sales_invoice",
                SalesInvoice.company == company,
                SalesInvoice.is_pos.is_(True),
            )
            .limit(1)
        ).scalar_one_or_none()
        return reference_id is not None and str(document.company or "") == company
    return False


def assert_purchase_receipt_cancellation_allowed(document: PurchaseReceipt) -> None:
    """Block receipt cancellation while an associated import charge closure is posted."""
    landed_cost_ids = {str(document.import_landed_cost_id)} if document.import_landed_cost_id else set()
    relation_ids = database.session.execute(
        select(DocumentRelation.source_id).where(
            DocumentRelation.source_type == "import_landed_cost",
            DocumentRelation.target_type == "purchase_receipt",
            DocumentRelation.target_id == document.id,
            DocumentRelation.status == "active",
        )
    ).scalars()
    landed_cost_ids.update(str(source_id) for source_id in relation_ids if source_id)
    if not landed_cost_ids:
        return

    charge_ids = list(
        database.session.execute(
            select(ImportLandedCostCharge.id).where(ImportLandedCostCharge.import_landed_cost_id.in_(landed_cost_ids))
        ).scalars()
    )
    if not charge_ids:
        return

    posted_closure = database.session.execute(
        select(ImportLandedCostChargeClosure.id)
        .where(
            ImportLandedCostChargeClosure.charge_id.in_(charge_ids),
            ImportLandedCostChargeClosure.docstatus == 1,
        )
        .limit(1)
    ).scalar_one_or_none()
    if posted_closure is not None:
        raise PostingError(_("Anule primero el cierre contabilizado del cargo de importación antes de cancelar la recepción."))


def _assert_document_cancellation_dependencies(document: Any) -> None:
    """Reject cancellation when another posted document still depends on the source."""
    if isinstance(document, PurchaseReceipt):
        from cacao_accounting.database import PurchaseReceiptReturnAllocation

        active_return = database.session.execute(
            database.select(PurchaseReceiptReturnAllocation.id).where(
                PurchaseReceiptReturnAllocation.original_receipt_item_id.in_(
                    database.select(PurchaseReceiptItem.id).where(PurchaseReceiptItem.purchase_receipt_id == document.id)
                ),
                PurchaseReceiptReturnAllocation.status == "active",
            )
        ).first()
        if active_return is not None:
            raise PostingError(_("No se puede cancelar la recepción porque tiene devoluciones activas."))
        assert_purchase_receipt_cancellation_allowed(document)

    if isinstance(document, PurchaseInvoice) and getattr(document, "import_landed_cost_id", None):
        from cacao_accounting.compras.landed_cost_closure import _charge_invoice_closure_ids

        if _charge_invoice_closure_ids(str(document.id)):
            raise PostingError(_("Anule primero el cierre de facturación del cargo antes de cancelar esta factura."))

    if type(document).__name__ == "ComprobanteContable":
        if getattr(document, "voucher_type", None) == "Capitalización Automática de Proyecto":
            raise PostingError(_("No se puede anular un comprobante de capitalización automática."))
        if getattr(document, "capitalized_by_id", None) is not None:
            raise PostingError(
                _("No se puede anular una transacción que ya ha sido capitalizada. Bloquear anular pero permitir revertir.")
            )


def _cancel_document(
    document: Any,
    *,
    reason: str | None = None,
    actor_user_id: str | None = None,
    cancellation_date: Any = None,
    requested_at: Any = None,
) -> list[GLEntry]:
    """Execute cancellation while the public service owns ledger authorization."""
    from cacao_accounting.approval_engine import assert_execution_authorized

    assert_execution_authorized(document, actor_id=actor_user_id, action="set_null")
    from cacao_accounting.contabilidad.arap_ledger_service import _reserve_sqlite_open_item_writer

    _reserve_sqlite_open_item_writer()
    document = _lock_document_for_transition(document)
    if getattr(document, "docstatus", 0) != 1:
        raise PostingError(_("Solo se puede cancelar un documento aprobado."))

    _assert_document_cancellation_dependencies(document)

    if getattr(document, "is_fiscal_year_closing", False):
        return _cancel_fiscal_year_closing_document(
            document,
            reason=reason,
            actor_user_id=actor_user_id,
            cancellation_date=cancellation_date,
            requested_at=requested_at,
        )

    voucher_type = _get_voucher_type(document)
    voucher_id = _get_voucher_id(document)
    try:
        cancellation_context = resolve_cancellation(
            CancellationRequest(
                document=document,
                effective_date=cancellation_date,
                actor_user_id=actor_user_id,
                reason=reason,
                requested_at=requested_at,
            ),
            source_type=voucher_type,
            source_id=voucher_id,
        )
    except CancellationPolicyError as exc:
        raise PostingError(str(exc)) from exc
    company = cancellation_context.company
    original_entries = _get_original_gl_entries(company, voucher_type, voucher_id, document)

    from cacao_accounting.internal_control_service import _LEDGER_CANCELLATION_ACTIVE

    token = _LEDGER_CANCELLATION_ACTIVE.set(frozenset({(voucher_type, voucher_id)}))
    try:
        with database.session.begin_nested():
            _record_cancellation_transition(document, cancellation_context)
            document.docstatus = 2
            document.cancelled_at = utcnow()
            document.cancelled_by = cancellation_context.actor_user_id
            document.cancel_reason = cancellation_context.reason
            if isinstance(document, PaymentEntry):
                from cacao_accounting.withholding_service import cancel_withholding_certificate

                cancel_withholding_certificate(document.id)
            _update_validation_service(document)

            reversals = _create_gl_reversals(
                document, original_entries, voucher_type, voucher_id, cancellation_context.effective_date
            )

            stock_adjustments = _cancel_stock_movements_if_needed(
                document, company, voucher_type, voucher_id, cancellation_context.effective_date
            )
            _emit_cancel_events(document, voucher_id, company)
            if isinstance(document, PaymentEntry):
                from cacao_accounting.document_flow.payment import run_payment_cancellation_hooks

                run_payment_cancellation_hooks(document)

            result = _add_entries(reversals)
            if stock_adjustments:
                result = [*result, *_add_entries(stock_adjustments)]
            from cacao_accounting.contabilidad.arap_ledger_service import cancel_document_ar_ap

            cancel_document_ar_ap(document, cancellation_date=cancellation_context.effective_date)
            _validate_arap_gl_transition(document, as_of_date=cancellation_context.effective_date)
            return result
    finally:
        _LEDGER_CANCELLATION_ACTIVE.reset(token)


def _validate_arap_gl_transition(document: Any, *, as_of_date: Any = None) -> None:
    """Validate AR/AP against GL before the surrounding savepoint can commit."""
    from cacao_accounting.contabilidad.arap_gl_reconciliation import (
        ARAPGLReconciliationError,
        reconcile_arap_to_gl,
    )

    effective_date = as_of_date or _posting_date_for(document)
    company = _company_for(document)
    voucher_type = _get_voucher_type(document)
    voucher_id = _get_voucher_id(document)
    dimensions = database.session.execute(
        select(GLEntry.party_type, GLEntry.party_id, GLEntry.ledger_id).where(
            GLEntry.company == company,
            GLEntry.voucher_type == voucher_type,
            GLEntry.voucher_id == voucher_id,
            GLEntry.party_id.is_not(None),
        )
    ).all()
    grouped: dict[tuple[str, str], set[str]] = {}
    for party_type, party_id, ledger_id in dimensions:
        if party_type and party_id:
            grouped.setdefault((str(party_type), str(party_id)), set()).add(str(ledger_id))
    if not grouped:
        return
    try:
        for (party_type, party_id), ledger_ids in grouped.items():
            reconcile_arap_to_gl(
                company=company,
                as_of_date=effective_date,
                party_type=party_type,
                party_id=party_id,
                ledger_ids=ledger_ids,
            )
    except ARAPGLReconciliationError as exc:
        raise PostingError(str(exc)) from exc


def _cancel_fiscal_year_closing_document(
    document: Any,
    *,
    reason: str | None,
    actor_user_id: str | None,
    cancellation_date: Any,
    requested_at: Any,
) -> list[GLEntry]:
    """Reverse a fiscal closing through its dedicated administrative flow.

    Fiscal closing is intentionally outside the ordinary cancellation policy:
    it may be posted on the fiscal year boundary without a monthly period and
    is undone only by reopening that fiscal year. The GL remains append-only;
    the normal cancellation transition is not fabricated for this special
    flow because its period invariant does not apply.
    """
    del cancellation_date, requested_at
    normalized_reason = str(reason or "").strip()
    if not normalized_reason:
        raise PostingError(_("Debe indicar el motivo de la anulación."))
    normalized_actor = str(actor_user_id or "").strip()
    if not normalized_actor:
        raise PostingError(_("Debe indicar el usuario que ejecuta la anulación."))

    voucher_type = _get_voucher_type(document)
    voucher_id = _get_voucher_id(document)
    company = _company_for(document)
    original_entries = _get_original_gl_entries(company, voucher_type, voucher_id, document)
    posting_date = _posting_date_for(document)

    from cacao_accounting.internal_control_service import _LEDGER_CANCELLATION_ACTIVE

    token = _LEDGER_CANCELLATION_ACTIVE.set(frozenset({(voucher_type, voucher_id)}))
    try:
        with database.session.begin_nested():
            document.docstatus = 2
            document.cancelled_at = utcnow()
            document.cancelled_by = normalized_actor
            document.cancel_reason = normalized_reason
            _update_validation_service(document)
            reversals = _create_gl_reversals(document, original_entries, voucher_type, voucher_id, posting_date)
            _emit_cancel_events(document, voucher_id, company)
            result = _add_entries(reversals)
            from cacao_accounting.contabilidad.arap_ledger_service import cancel_document_ar_ap

            cancel_document_ar_ap(document, cancellation_date=posting_date)
            _validate_arap_gl_transition(document, as_of_date=posting_date)
            return result
    finally:
        _LEDGER_CANCELLATION_ACTIVE.reset(token)


def _lock_document_for_transition(document: Any) -> Any:
    """Lock and refresh a persistent document before a state transition.

    En PostgreSQL serializa escritores concurrentes; SQLite ignora
    ``FOR UPDATE``. ``populate_existing`` evita validar sobre una instancia
    obsoleta del identity map: la guardia ve la fila comprometida viva.
    """
    document_id = getattr(document, "id", None)
    if not document_id:
        raise PostingError(_("El documento debe estar persistido antes de cambiar su estado."))
    model = type(document)
    locked = database.session.execute(
        select(model).where(model.id == document_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked is None:
        raise PostingError(_("El documento no existe."))
    return locked


def _record_cancellation_transition(document: Any, context: CancellationContext) -> None:
    """Persist mandatory cancellation metadata in the same transaction."""
    source_type = _get_voucher_type(document)
    source_id = _get_voucher_id(document)
    database.session.add(
        DocumentTransition(
            source_type=source_type,
            source_id=source_id,
            transition_type="cancellation",
            company=context.company,
            posting_date=context.effective_date,
            accounting_period_id=context.accounting_period_id,
            actor_user_id=context.actor_user_id,
            reason=context.reason,
            requested_at=context.requested_at,
        )
    )


def _get_original_gl_entries(company: str, voucher_type: str, voucher_id: str, document: Any) -> list[GLEntry]:
    """Obtiene las entradas GL originales para reversar."""
    original_entries = list(
        database.session.execute(
            select(GLEntry).filter_by(
                company=company,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                is_reversal=False,
                is_cancelled=False,
            )
        )
        .scalars()
        .all()
    )
    # Un expediente aprobado puede no haber generado GL todavía (sin recepción
    # ni facturación); su anulación no tiene asientos que reversar.
    if not original_entries and not isinstance(document, (StockEntry, ImportLandedCost)):
        raise PostingError(_("El documento no tiene entradas GL para reversar."))
    return original_entries


def _update_validation_service(document: Any) -> None:
    """Actualiza el servicio de validacion QR."""
    from cacao_accounting.printing.validation import ValidationService

    ValidationService().update_validation_from_document(document)


def _create_gl_reversals(
    document: Any,
    original_entries: list[GLEntry],
    voucher_type: str,
    voucher_id: str,
    cancellation_date: Any,
) -> list[GLEntry]:
    """Crea entradas de reversal para las entradas GL originales."""
    reversals: list[GLEntry] = []
    for entry in original_entries:
        context = LedgerContext(
            company=entry.company,
            posting_date=cancellation_date,
            ledger_id=entry.ledger_id,
            voucher_type=voucher_type,
            voucher_id=voucher_id,
            document_no=getattr(document, "document_no", None),
            naming_series_id=getattr(document, "naming_series_id", None),
            accounting_period_id=entry.accounting_period_id,
            fiscal_year_id=entry.fiscal_year_id,
            transaction_currency=entry.account_currency,
            company_currency=entry.company_currency,
            document_base_currency=entry.company_currency,
            exchange_rate=entry.exchange_rate,
            document_remarks=getattr(document, "remarks", None),
        )
        reversal = _create_gl_entry(
            context=context,
            params=GLEntryParams(
                account_id=entry.account_id,
                debit=_decimal_value(entry.credit),
                credit=_decimal_value(entry.debit),
                debit_in_account_currency=entry.credit_in_account_currency,
                credit_in_account_currency=entry.debit_in_account_currency,
                party_type=entry.party_type,
                party_id=entry.party_id,
                cost_center_code=entry.cost_center_code,
                unit_code=entry.unit_code,
                project_code=entry.project_code,
                bank_account_id=entry.bank_account_id,
                entry_remarks="Reversion " + (entry.remarks or ""),
                is_reversal=True,
                reversal_of=entry.id,
                is_fiscal_year_closing=entry.is_fiscal_year_closing,
                reference_type=(
                    entry.reference_type
                    if entry.reference_type
                    in {
                        ROUNDING_REFERENCE,
                        CAPITALIZED_INVENTORY_REFERENCE,
                        MONETARY_NOTE_ADJUSTMENT_REFERENCE,
                    }
                    else None
                ),
            ),
        )
        reversals.append(reversal)
        entry.is_cancelled = True
    return reversals


def _reversal_order(movements: list[StockLedgerEntry]) -> list[StockLedgerEntry]:
    """Ordena las reversas para fijar un estado de serial determinista (#1177).

    Las entradas se reversan antes que las salidas: al cancelar una
    transferencia, la entrada de destino deja el serial ``cancelled`` y la
    salida de origen lo restaura en su bodega, sin depender del orden que
    devuelva la base de datos.
    """
    return sorted(movements, key=lambda movement: (-_decimal_value(movement.qty_change), movement.id))


def _cancel_stock_movements_if_needed(
    document: Any, company: str, voucher_type: str, voucher_id: str, cancellation_date: Any
) -> list[GLEntry]:
    """Cancela movimientos de inventario si el documento tiene stock."""
    if isinstance(document, PurchaseInvoice):
        adjustments = _cancel_landed_cost_valuations(document, company, voucher_type, voucher_id, cancellation_date)
        if document.import_landed_cost_id:
            adjustments.extend(_cancel_import_landed_cost_invoice_adjustments(document, company, cancellation_date))
        return adjustments
    if isinstance(document, ImportLandedCost):
        return _cancel_landed_cost_valuations(document, company, voucher_type, voucher_id, cancellation_date)
    if isinstance(document, ImportLandedCostChargeClosure):
        return _cancel_import_landed_cost_invoice_adjustments(document, company, cancellation_date)
    if not isinstance(document, (StockEntry, PurchaseReceipt, DeliveryNote)):
        return []

    original_movements = (
        database.session.execute(
            select(StockLedgerEntry).filter_by(
                company=company,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                is_cancelled=False,
            )
        )
        .scalars()
        .all()
    )
    if not original_movements:
        raise PostingError(_("El documento no tiene movimientos de inventario para reversar."))

    # La validación por lote toma los locks de los bins y se mantiene sobre el
    # neto del documento. Revalidar prefijos individuales reintroduciría el
    # bloqueo dependiente del orden que corrige #1857.
    _validate_stock_reversal_capacity(original_movements)
    stock_reversals: list[StockLedgerEntry] = []
    for movement in _reversal_order(original_movements):
        stock_reversals.append(_create_stock_reversal(document, movement, cancellation_date, capacity_validated=True))
        movement.is_cancelled = True
    database.session.add_all(stock_reversals)
    _persist_stock_book_reversals(original_movements, stock_reversals)
    return []


def _cancel_landed_cost_valuations(
    document: Any, company: str, voucher_type: str, voucher_id: str, cancellation_date: Any = None
) -> list[GLEntry]:
    """Revierte ajustes de valoración capitalizados por una factura o landed cost."""
    cancellation_date = cancellation_date or _posting_date_for(document)
    allocations = (
        database.session.execute(
            select(LandedCostAllocation).filter_by(
                company=company,
                document_type=voucher_type,
                document_id=voucher_id,
            )
        )
        .scalars()
        .all()
    )
    prepared = _prepare_landed_cost_valuation_reversals(allocations, voucher_type, voucher_id)
    for allocation, _layer, bin_row, remaining, _consumed, _consumers in prepared:
        if remaining <= 0:
            continue
        _upsert_stock_bin(
            company=company,
            item_code=allocation.item_code,
            warehouse=allocation.warehouse,
            qty_change=Decimal("0"),
            valuation_rate=_decimal_value(bin_row.valuation_rate),
            value_change=-remaining,
            reject_negative_stock_value=True,
        )
        database.session.flush()
        updated_bin = _stock_bin_for(company, allocation.item_code, allocation.warehouse)
        database.session.add(
            StockValuationLayer(
                item_code=allocation.item_code,
                warehouse=allocation.warehouse,
                company=company,
                qty=Decimal("0"),
                rate=_decimal_value(updated_bin.valuation_rate) if updated_bin else Decimal("0"),
                stock_value_difference=-remaining,
                remaining_qty=max(_decimal_value(updated_bin.actual_qty) if updated_bin else Decimal("0"), Decimal("0")),
                remaining_stock_value=max(
                    _decimal_value(updated_bin.stock_value) if updated_bin else Decimal("0"), Decimal("0")
                ),
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                posting_date=cancellation_date,
            )
        )
        # #1726: la contrapartida también se registra en el Stock Ledger para que
        # la anulación deje el subledger de inventario conciliado con GL.
        reversal = StockLedgerEntry(
            posting_date=cancellation_date,
            item_code=allocation.item_code,
            warehouse=allocation.warehouse,
            company=company,
            qty_change=Decimal("0"),
            qty_after_transaction=_decimal_value(updated_bin.actual_qty) if updated_bin else Decimal("0"),
            valuation_rate=_decimal_value(updated_bin.valuation_rate) if updated_bin else Decimal("0"),
            stock_value_difference=-remaining,
            stock_value=max(_decimal_value(updated_bin.stock_value), Decimal("0")) if updated_bin else Decimal("0"),
            voucher_type=voucher_type,
            voucher_id=voucher_id,
        )
        database.session.add(reversal)
        database.session.flush()
        _persist_stock_book_valuations(document, [reversal])
    return _post_landed_cost_consumed_adjustments(
        prepared,
        company=company,
        voucher_type=voucher_type,
        voucher_id=voucher_id,
        posting_date=cancellation_date,
    )


def _cancel_import_landed_cost_invoice_adjustments(
    document: PurchaseInvoice,
    company: str,
    cancellation_date: Any,
) -> list[GLEntry]:
    """Reverse the received-stock portion of a shipment's final invoice adjustment."""
    custom_type = LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE
    allocations = (
        database.session.execute(
            select(LandedCostAllocation).filter_by(
                company=company,
                document_type=custom_type,
                document_id=document.id,
            )
        )
        .scalars()
        .all()
    )
    if not allocations:
        return []

    _require_landed_cost_reversal_currency(company)
    prepared = [
        _prepare_landed_cost_invoice_adjustment_reversal(document, company, custom_type, allocation)
        for allocation in allocations
    ]
    _validate_landed_cost_invoice_reversal_bins(prepared, company)
    from cacao_accounting.internal_control_service import ledger_cancellation_scope

    with ledger_cancellation_scope((custom_type, str(document.id))):
        reversal_entries = _append_landed_cost_invoice_adjustment_reversals(document, prepared, cancellation_date)
    stock_reversals = [entry for entry in reversal_entries if isinstance(entry, StockLedgerEntry)]
    gl_entries = [entry for entry in reversal_entries if isinstance(entry, GLEntry)]
    if stock_reversals:
        _persist_import_landed_cost_stock_book_reversals(prepared, stock_reversals)
    return gl_entries


LandedCostInvoiceReversal = tuple[
    LandedCostAllocation,
    StockValuationLayer,
    StockLedgerEntry,
    Decimal,
    list[tuple[Any, Decimal]],
]


def _require_landed_cost_reversal_currency(company: str) -> str:
    """Require the functional currency needed to reconstruct inventory reversal values."""
    from cacao_accounting.document_flow.context import company_currency

    functional_currency = company_currency(company)
    if not functional_currency:
        raise PostingError(_("La reversa del ajuste requiere una moneda funcional configurada."))
    return functional_currency


def _prepare_landed_cost_invoice_adjustment_reversal(
    document: PurchaseInvoice,
    company: str,
    custom_type: str,
    allocation: LandedCostAllocation,
) -> LandedCostInvoiceReversal:
    """Validate one adjustment's append-only evidence and calculate its remaining value."""
    layer = database.session.get(StockValuationLayer, allocation.stock_valuation_layer_id)
    if (
        layer is None
        or layer.company != company
        or layer.item_code != allocation.item_code
        or layer.warehouse != allocation.warehouse
        or layer.voucher_type != custom_type
        or layer.voucher_id != document.id
    ):
        raise _landed_cost_reversal_not_reconstructible()
    original = _decimal_value(layer.stock_value_difference)
    if original == 0:
        raise _landed_cost_reversal_not_reconstructible()
    source_movement_id = _landed_cost_invoice_stock_movement_id(allocation)
    source_movement = database.session.get(StockLedgerEntry, source_movement_id) if source_movement_id else None
    if not _landed_cost_invoice_source_movement_matches(source_movement, allocation, company, custom_type, document, original):
        raise _landed_cost_reversal_not_reconstructible()
    assert source_movement is not None
    consumed, consumers = _signed_landed_cost_invoice_consumption(layer, original)
    try:
        remaining = _quantize_inventory_value(document, original - consumed)
    except (PostingError, CurrencyPrecisionError) as exc:
        raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc
    return allocation, layer, source_movement, remaining, consumers


def _landed_cost_invoice_source_movement_matches(
    movement: StockLedgerEntry | None,
    allocation: LandedCostAllocation,
    company: str,
    custom_type: str,
    document: PurchaseInvoice,
    original: Decimal,
) -> bool:
    """Verify that an adjustment allocation points to its exact stock movement."""
    return bool(
        movement is not None
        and movement.company == company
        and movement.voucher_type == custom_type
        and movement.voucher_id == document.id
        and movement.item_code == allocation.item_code
        and movement.warehouse == allocation.warehouse
        and _decimal_value(movement.stock_value_difference) == original
        and not movement.is_reversal
    )


def _validate_landed_cost_invoice_reversal_bins(prepared: list[LandedCostInvoiceReversal], company: str) -> None:
    """Ensure each stock bin can absorb the signed value reversals atomically."""
    value_by_bin: dict[tuple[str, str, str], Decimal] = {}
    for allocation, _layer, _movement, remaining, _consumers in prepared:
        key = (str(company), str(allocation.item_code), str(allocation.warehouse))
        value_by_bin[key] = value_by_bin.get(key, Decimal("0")) + remaining
    for allocation, _layer, _movement, remaining, _consumers in prepared:
        key = (str(company), str(allocation.item_code), str(allocation.warehouse))
        bin_row = _stock_bin_for(company, allocation.item_code, allocation.warehouse, lock=True)
        if remaining > 0 and (bin_row is None or _decimal_value(bin_row.stock_value) < value_by_bin[key]):
            raise _landed_cost_reversal_not_reconstructible()


def _append_landed_cost_invoice_adjustment_reversals(
    document: PurchaseInvoice,
    prepared: list[LandedCostInvoiceReversal],
    cancellation_date: Any,
) -> list[Any]:
    """Append the stock and COGS reversals reconstructed from adjustment evidence."""
    reversal_entries: list[Any] = []
    for allocation, layer, source_movement, remaining, consumers in prepared:
        if remaining:
            reversal_entries.append(
                _append_landed_cost_invoice_stock_reversal(
                    document, layer, source_movement, allocation, remaining, cancellation_date
                )
            )
        reversal_entries.extend(
            _landed_cost_invoice_consumption_reversal_entries(
                document=document,
                allocation=allocation,
                consumers=consumers,
                cancellation_date=cancellation_date,
            )
        )
    return reversal_entries


def _landed_cost_invoice_stock_movement_id(allocation: LandedCostAllocation) -> str | None:
    """Read the exact stock-ledger link from the adjustment audit details."""
    try:
        details = json.loads(allocation.allocation_detail_json or "[]")
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(details, list):
        return None
    return next(
        (
            str(detail["stock_ledger_entry_id"])
            for detail in details
            if isinstance(detail, dict) and detail.get("stock_ledger_entry_id")
        ),
        None,
    )


def _signed_landed_cost_invoice_consumption(
    layer: StockValuationLayer,
    original: Decimal,
) -> tuple[Decimal, list[tuple[Any, Decimal]]]:
    """Read signed value attribution consumed by later outbound stock movements."""
    later = (
        database.session.execute(
            select(StockValuationLayer).where(
                StockValuationLayer.company == layer.company,
                StockValuationLayer.item_code == layer.item_code,
                StockValuationLayer.warehouse == layer.warehouse,
                StockValuationLayer.qty < 0,
                or_(
                    StockValuationLayer.posting_date > layer.posting_date,
                    and_(StockValuationLayer.posting_date == layer.posting_date, StockValuationLayer.id > layer.id),
                ),
            )
        )
        .scalars()
        .all()
    )
    consumed = Decimal("0")
    consumers: list[tuple[Any, Decimal]] = []
    for movement in later:
        details = _parse_consumed_layers(movement)
        if not details or not all(detail.get("landed_attributed") for detail in details):
            raise _landed_cost_reversal_not_reconstructible()
        share = sum(
            (Decimal(str((detail.get("landed_costs") or {}).get(str(layer.id), "0"))) for detail in details),
            Decimal("0"),
        )
        if share == 0:
            continue
        if (share > 0) != (original > 0):
            raise _landed_cost_reversal_not_reconstructible()
        consumed += share
        consumers.append((movement, share))
    if abs(consumed) > abs(original):
        raise _landed_cost_reversal_not_reconstructible()
    return consumed, consumers


def _append_landed_cost_invoice_stock_reversal(
    document: PurchaseInvoice,
    layer: StockValuationLayer,
    source_movement: StockLedgerEntry,
    allocation: LandedCostAllocation,
    remaining: Decimal,
    cancellation_date: Any,
) -> StockLedgerEntry:
    """Append the still-on-hand countervalue without rewriting receipt or invoice rows."""
    value_change = -remaining
    bin_row = _stock_bin_for(document.company, allocation.item_code, allocation.warehouse, lock=True)
    qty_after, stock_value_after = _upsert_stock_bin(
        company=document.company,
        item_code=allocation.item_code,
        warehouse=allocation.warehouse,
        qty_change=Decimal("0"),
        valuation_rate=_decimal_value(bin_row.valuation_rate) if bin_row else Decimal("0"),
        value_change=value_change,
        reject_negative_stock_value=True,
        allow_value_adjustment_without_stock=True,
    )
    database.session.flush()
    updated_bin = _stock_bin_for(document.company, allocation.item_code, allocation.warehouse)
    reversal_layer = StockValuationLayer(
        item_code=allocation.item_code,
        warehouse=allocation.warehouse,
        company=document.company,
        qty=Decimal("0"),
        rate=_decimal_value(updated_bin.valuation_rate) if updated_bin else Decimal("0"),
        stock_value_difference=value_change,
        remaining_qty=max(_decimal_value(updated_bin.actual_qty) if updated_bin else Decimal("0"), Decimal("0")),
        remaining_stock_value=max(_decimal_value(updated_bin.stock_value) if updated_bin else Decimal("0"), Decimal("0")),
        voucher_type=layer.voucher_type,
        voucher_id=layer.voucher_id,
        posting_date=cancellation_date,
    )
    database.session.add(reversal_layer)
    reversal = StockLedgerEntry(
        posting_date=cancellation_date,
        item_code=allocation.item_code,
        warehouse=allocation.warehouse,
        company=document.company,
        qty_change=Decimal("0"),
        qty_after_transaction=qty_after,
        valuation_rate=_decimal_value(updated_bin.valuation_rate) if updated_bin else Decimal("0"),
        stock_value_difference=value_change,
        stock_value=stock_value_after,
        voucher_type=layer.voucher_type,
        voucher_id=layer.voucher_id,
        is_reversal=True,
        reversal_of=source_movement.id,
    )
    source_movement.is_cancelled = True
    database.session.add(reversal)
    database.session.flush()
    return reversal


def _persist_import_landed_cost_stock_book_reversals(
    prepared: Sequence[tuple[LandedCostAllocation, StockValuationLayer, StockLedgerEntry, Decimal, list[tuple[Any, Decimal]]]],
    reversals: Sequence[StockLedgerEntry],
) -> None:
    """Reverse only the remaining share of invoice adjustment in every book."""
    reversal_by_original = {str(row.reversal_of): row for row in reversals}
    for _allocation, layer, movement, remaining, _consumers in prepared:
        reversal = reversal_by_original.get(str(movement.id))
        if reversal is None:
            continue
        original = _decimal_value(layer.stock_value_difference)
        for book_row in database.session.execute(
            select(StockLedgerBookEntry).filter_by(stock_ledger_entry_id=movement.id)
        ).scalars():
            try:
                amount = quantize_money(
                    -_decimal_value(book_row.book_amount) * remaining / original,
                    currency_decimals(book_row.book_currency),
                )
            except CurrencyPrecisionError as exc:
                raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc
            database.session.add(
                StockLedgerBookEntry(
                    stock_ledger_entry_id=reversal.id,
                    ledger_id=book_row.ledger_id,
                    posting_date=reversal.posting_date,
                    book_currency=book_row.book_currency,
                    book_amount=amount,
                    exchange_rate=book_row.exchange_rate,
                )
            )


def _landed_cost_invoice_consumption_reversal_entries(
    *,
    document: PurchaseInvoice,
    allocation: LandedCostAllocation,
    consumers: list[tuple[Any, Decimal]],
    cancellation_date: Any,
) -> list[GLEntry]:
    """Reclass later COGS for any signed invoice adjustment consumed after billing."""
    entries: list[GLEntry] = []
    inventory_account = warehouse_inventory_account_id(allocation.warehouse, str(document.company))
    if not inventory_account and consumers:
        raise _landed_cost_reversal_not_reconstructible()
    for consumer, share in consumers:
        source_movements = (
            database.session.execute(
                select(StockLedgerEntry).where(
                    StockLedgerEntry.company == consumer.company,
                    StockLedgerEntry.item_code == consumer.item_code,
                    StockLedgerEntry.warehouse == consumer.warehouse,
                    StockLedgerEntry.voucher_type == consumer.voucher_type,
                    StockLedgerEntry.voucher_id == consumer.voucher_id,
                    StockLedgerEntry.posting_date == consumer.posting_date,
                    StockLedgerEntry.qty_change < 0,
                    StockLedgerEntry.stock_value_difference == consumer.stock_value_difference,
                )
            )
            .scalars()
            .all()
        )
        if len(source_movements) != 1:
            raise _landed_cost_reversal_not_reconstructible()
        stock_book_rows = (
            database.session.execute(select(StockLedgerBookEntry).filter_by(stock_ledger_entry_id=source_movements[0].id))
            .scalars()
            .all()
        )
        if not stock_book_rows or _decimal_value(consumer.stock_value_difference) == 0:
            raise _landed_cost_reversal_not_reconstructible()
        for stock_book in stock_book_rows:
            try:
                book_share = quantize_money(
                    abs(_decimal_value(stock_book.book_amount)) * share / abs(_decimal_value(consumer.stock_value_difference)),
                    currency_decimals(stock_book.book_currency),
                )
            except CurrencyPrecisionError as exc:
                raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc
            if book_share == 0:
                continue
            entries.extend(
                _signed_landed_cost_consumer_gl_pair(
                    consumer=consumer,
                    ledger_id=str(stock_book.ledger_id),
                    inventory_account=str(inventory_account),
                    amount=abs(book_share),
                    positive_share=share > 0,
                    company=str(document.company),
                    voucher_type=_get_voucher_type(document),
                    voucher_id=document.id,
                    posting_date=cancellation_date,
                )
            )
    return entries


def _signed_landed_cost_consumer_gl_pair(
    *,
    consumer: StockValuationLayer,
    ledger_id: str,
    inventory_account: str,
    amount: Decimal,
    positive_share: bool,
    company: str,
    voucher_type: str,
    voucher_id: str,
    posting_date: Any,
) -> list[GLEntry]:
    """Create book-currency inventory/COGS counterlines for one consumed share."""
    inventory_templates = (
        database.session.execute(
            select(GLEntry).where(
                GLEntry.company == company,
                GLEntry.ledger_id == ledger_id,
                GLEntry.voucher_type == consumer.voucher_type,
                GLEntry.voucher_id == consumer.voucher_id,
                GLEntry.account_id == inventory_account,
            )
        )
        .scalars()
        .all()
    )
    inventory_template = next((row for row in inventory_templates if _decimal_value(row.credit) > 0), None)
    destinations = (
        database.session.execute(
            select(GLEntry).where(
                GLEntry.company == company,
                GLEntry.ledger_id == ledger_id,
                GLEntry.voucher_type == consumer.voucher_type,
                GLEntry.voucher_id == consumer.voucher_id,
                GLEntry.account_id != inventory_account,
                GLEntry.debit > 0,
            )
        )
        .scalars()
        .all()
    )
    total_destination_debit = sum((_decimal_value(row.debit) for row in destinations), Decimal("0"))
    if inventory_template is None or not destinations or total_destination_debit <= 0:
        raise _landed_cost_reversal_not_reconstructible()
    output: list[GLEntry] = []
    remaining = amount
    for index, destination in enumerate(destinations):
        destination_amount = (
            remaining
            if index == len(destinations) - 1
            else quantize_money(
                amount * _decimal_value(destination.debit) / total_destination_debit,
                currency_decimals(destination.company_currency),
            )
        )
        remaining -= destination_amount
        inventory_currency_amount = _landed_adjustment_account_amount(inventory_template, destination_amount, "credit")
        destination_currency_amount = _landed_adjustment_account_amount(destination, destination_amount, "debit")
        if positive_share:
            inventory_debit, inventory_credit = destination_amount, Decimal("0")
            destination_debit, destination_credit = Decimal("0"), destination_amount
            inventory_debit_account, inventory_credit_account = inventory_currency_amount, Decimal("0")
            destination_debit_account, destination_credit_account = Decimal("0"), destination_currency_amount
        else:
            inventory_debit, inventory_credit = Decimal("0"), destination_amount
            destination_debit, destination_credit = destination_amount, Decimal("0")
            inventory_debit_account, inventory_credit_account = Decimal("0"), inventory_currency_amount
            destination_debit_account, destination_credit_account = destination_currency_amount, Decimal("0")
        output.extend(
            [
                GLEntry(
                    posting_date=posting_date,
                    company=company,
                    ledger_id=ledger_id,
                    account_id=inventory_template.account_id,
                    account_code=inventory_template.account_code,
                    debit=inventory_debit,
                    credit=inventory_credit,
                    debit_in_account_currency=inventory_debit_account,
                    credit_in_account_currency=inventory_credit_account,
                    account_currency=inventory_template.account_currency,
                    company_currency=inventory_template.company_currency,
                    exchange_rate=inventory_template.exchange_rate,
                    voucher_type=voucher_type,
                    voucher_id=voucher_id,
                    is_cancelled=False,
                ),
                GLEntry(
                    posting_date=posting_date,
                    company=company,
                    ledger_id=ledger_id,
                    account_id=destination.account_id,
                    account_code=destination.account_code,
                    debit=destination_debit,
                    credit=destination_credit,
                    debit_in_account_currency=destination_debit_account,
                    credit_in_account_currency=destination_credit_account,
                    account_currency=destination.account_currency,
                    company_currency=destination.company_currency,
                    exchange_rate=destination.exchange_rate,
                    voucher_type=voucher_type,
                    voucher_id=voucher_id,
                    is_cancelled=False,
                ),
            ]
        )
    return output


def _landed_adjustment_account_amount(template: GLEntry, amount: Decimal, source_side: str) -> Decimal:
    """Scale an account-currency counterline from its original posted side."""
    ledger_amount = _decimal_value(template.debit if source_side == "debit" else template.credit)
    account_amount = _decimal_value(
        template.debit_in_account_currency if source_side == "debit" else template.credit_in_account_currency
    )
    if ledger_amount <= 0:
        raise _landed_cost_reversal_not_reconstructible()
    try:
        return quantize_money(
            amount * account_amount / ledger_amount,
            currency_decimals(str(template.account_currency or template.company_currency)),
        )
    except CurrencyPrecisionError as exc:
        raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc


def _prepare_landed_cost_valuation_reversals(
    allocations: Sequence[LandedCostAllocation], voucher_type: str, voucher_id: str
) -> list[tuple[LandedCostAllocation, StockValuationLayer, StockBin, Decimal, Decimal, list[tuple[Any, Decimal]]]]:
    """Validate consumed attribution and remaining stock before changing values."""
    prepared: list[tuple[LandedCostAllocation, StockValuationLayer, StockBin, Decimal, Decimal, list[tuple[Any, Decimal]]]] = (
        []
    )
    value_by_bin: dict[tuple[str, str, str], Decimal] = {}
    ordered_allocations = sorted(
        allocations,
        key=lambda row: (str(row.item_code), str(row.warehouse or ""), str(row.id)),
    )
    for allocation in ordered_allocations:
        if _decimal_value(allocation.allocated_amount) <= 0 or not allocation.warehouse:
            continue
        layer = database.session.get(StockValuationLayer, allocation.stock_valuation_layer_id)
        if layer is None:
            raise PostingError(_("El costo capitalizable no tiene capa de valoración para reversar."))
        if not _landed_cost_layer_matches_allocation(allocation, layer, voucher_type, voucher_id):
            raise _landed_cost_reversal_not_reconstructible()
        original = _decimal_value(layer.stock_value_difference)
        if original <= 0:
            raise _landed_cost_reversal_not_reconstructible()
        consumed, consumers = _landed_cost_consumption(layer)
        # `remaining` se persiste en columnas Numeric(24, 8): la diferencia de
        # importes con la atribución consumida se cuantiza a la moneda funcional.
        from cacao_accounting.document_flow.context import company_currency

        functional_currency = company_currency(str(allocation.company))
        if not functional_currency:
            raise PostingError(_("La reversa de costo capitalizado requiere una moneda funcional configurada."))
        try:
            remaining = quantize_money(original - consumed, currency_decimals(functional_currency))
        except CurrencyPrecisionError as exc:
            raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc
        bin_row = _stock_bin_for(allocation.company, allocation.item_code, allocation.warehouse, lock=True)
        if remaining > 0 and bin_row is None:
            raise _landed_cost_reversal_not_reconstructible()
        key = (str(allocation.company), str(allocation.item_code), str(allocation.warehouse))
        value_by_bin[key] = value_by_bin.get(key, Decimal("0")) + remaining
        prepared.append((allocation, layer, bin_row, remaining, consumed, consumers))
    _validate_landed_cost_reversal_capacity(prepared, value_by_bin)
    return prepared


def _landed_cost_consumption(layer: StockValuationLayer) -> tuple[Decimal, list[tuple[Any, Decimal]]]:
    """Suma la atribución consumida y exige evidencia forward-only en cada salida."""
    consumed = Decimal("0")
    consumers: list[tuple[Any, Decimal]] = []
    later = (
        database.session.execute(
            select(StockValuationLayer).where(
                StockValuationLayer.company == layer.company,
                StockValuationLayer.item_code == layer.item_code,
                StockValuationLayer.warehouse == layer.warehouse,
                StockValuationLayer.qty < 0,
                or_(
                    StockValuationLayer.posting_date > layer.posting_date,
                    and_(
                        StockValuationLayer.posting_date == layer.posting_date,
                        StockValuationLayer.id > layer.id,
                    ),
                ),
            )
        )
        .scalars()
        .all()
    )
    for movement in later:
        entries = _parse_consumed_layers(movement)
        if not entries or not all(entry.get("landed_attributed") for entry in entries):
            raise _landed_cost_reversal_not_reconstructible()
        share = Decimal("0")
        for entry in entries:
            raw = (entry.get("landed_costs") or {}).get(str(layer.id))
            if raw is not None:
                share += Decimal(str(raw))
        if share > 0:
            consumed += share
            consumers.append((movement, share))
    if consumed > _decimal_value(layer.stock_value_difference):
        raise _landed_cost_reversal_not_reconstructible()
    return consumed, consumers


def _parse_consumed_layers(movement: StockValuationLayer) -> list[dict[str, Any]] | None:
    """Devuelve la composición JSON de una salida o ``None`` si no es legible."""
    raw = getattr(movement, "consumed_layers", None)
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, list) or not all(isinstance(entry, dict) for entry in payload):
        return None
    return payload


def _landed_cost_layer_matches_allocation(
    allocation: LandedCostAllocation, layer: StockValuationLayer, voucher_type: str, voucher_id: str
) -> bool:
    """Ensure a persisted allocation points to its own item and voucher layer."""
    return (
        layer.company == allocation.company
        and layer.item_code == allocation.item_code
        and layer.warehouse == allocation.warehouse
        and layer.voucher_type == voucher_type
        and layer.voucher_id == voucher_id
    )


def _validate_landed_cost_reversal_capacity(
    prepared: Sequence[
        tuple[LandedCostAllocation, StockValuationLayer, StockBin, Decimal, Decimal, list[tuple[Any, Decimal]]]
    ],
    value_by_bin: dict[tuple[str, str, str], Decimal],
) -> None:
    """Reject a reversal when available stock value cannot cover the remaining amount."""
    for allocation, _layer, bin_row, remaining, _consumed, _consumers in prepared:
        if remaining <= 0:
            continue
        key = (str(allocation.company), str(allocation.item_code), str(allocation.warehouse))
        if bin_row is None or _decimal_value(bin_row.stock_value) < value_by_bin[key]:
            raise _landed_cost_reversal_not_reconstructible()


def _post_landed_cost_consumed_adjustments(
    prepared: Sequence[
        tuple[LandedCostAllocation, StockValuationLayer, StockBin, Decimal, Decimal, list[tuple[Any, Decimal]]]
    ],
    *,
    company: str,
    voucher_type: str,
    voucher_id: str,
    posting_date: Any,
) -> list[GLEntry]:
    """Contrapartida por libro: devuelve inventario consumido y descarga COGS/gasto.

    El reverso genérico ya acreditó inventario por el importe completo del costo
    capitalizado. Aquí se devuelve la parte consumida al inventario y se descarga
    la cuenta de costo que la recibió en cada salida, por libro y moneda histórica.
    """
    functional_by_account: dict[str, Decimal] = {}
    for allocation, layer, _bin_row, _remaining, _consumed, _consumers in prepared:
        account = warehouse_inventory_account_id(allocation.warehouse, company)
        if not account:
            raise _landed_cost_reversal_not_reconstructible()
        functional_by_account[account] = functional_by_account.get(account, Decimal("0")) + _decimal_value(
            layer.stock_value_difference
        )

    adjustments: dict[tuple[str, str, str], Decimal] = {}
    ledger_templates: dict[tuple[str, str], Any] = {}
    destination_templates: dict[tuple[str, str, str], Any] = {}
    for allocation, layer, _bin_row, _remaining, consumed, consumers in prepared:
        if consumed <= 0:
            continue
        account = warehouse_inventory_account_id(allocation.warehouse, company)
        original = _decimal_value(layer.stock_value_difference)
        original_rows = (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.voucher_type == voucher_type,
                    GLEntry.voucher_id == voucher_id,
                    GLEntry.account_id == account,
                    GLEntry.debit > 0,
                )
            )
            .scalars()
            .all()
        )
        by_ledger: dict[str, Decimal] = {}
        for row in original_rows:
            by_ledger[str(row.ledger_id)] = by_ledger.get(str(row.ledger_id), Decimal("0")) + Decimal(row.debit)
            ledger_templates.setdefault((str(row.ledger_id), account), row)
        if not by_ledger:
            raise _landed_cost_reversal_not_reconstructible()
        for ledger_id, book_total in by_ledger.items():
            allocation_book = book_total * original / functional_by_account[account]
            for consumer, share in consumers:
                consumer_book = allocation_book * share / original
                for destination, amount in _consumer_destination_amounts(consumer, ledger_id, account, consumer_book):
                    key = (ledger_id, account, str(destination.account_id))
                    adjustments[key] = adjustments.get(key, Decimal("0")) + amount
                    destination_templates.setdefault(key, destination)
    return _landed_adjustment_entries(
        adjustments,
        ledger_templates,
        destination_templates,
        company=company,
        voucher_type=voucher_type,
        voucher_id=voucher_id,
        posting_date=posting_date,
    )


def _consumer_destination_amounts(
    consumer: Any, ledger_id: str, inventory_account: str, consumer_book: Decimal
) -> list[tuple[Any, Decimal]]:
    """Reparte el importe consumido entre las cuentas de costo de la salida."""
    destinations = (
        database.session.execute(
            select(GLEntry).where(
                GLEntry.voucher_type == consumer.voucher_type,
                GLEntry.voucher_id == consumer.voucher_id,
                GLEntry.ledger_id == ledger_id,
                GLEntry.debit > 0,
                GLEntry.account_id != inventory_account,
            )
        )
        .scalars()
        .all()
    )
    total_debit = sum((Decimal(row.debit) for row in destinations), Decimal("0"))
    if not destinations or total_debit <= 0:
        raise _landed_cost_reversal_not_reconstructible()
    return [(row, consumer_book * Decimal(row.debit) / total_debit) for row in destinations]


def _landed_adjustment_entries(
    adjustments: dict[tuple[str, str, str], Decimal],
    ledger_templates: dict[tuple[str, str], Any],
    destination_templates: dict[tuple[str, str, str], Any],
    *,
    company: str,
    voucher_type: str,
    voucher_id: str,
    posting_date: Any,
) -> list[GLEntry]:
    """Construye las contrapartidas balanceadas por libro y cuenta."""
    entries: list[GLEntry] = []
    for (ledger_id, inventory_account, _destination_account), amount in adjustments.items():
        if amount == 0:
            continue
        inventory_template = ledger_templates[(ledger_id, inventory_account)]
        destination = destination_templates[(ledger_id, inventory_account, _destination_account)]
        try:
            amount = quantize_money(amount, currency_decimals(str(inventory_template.company_currency)))
            account_amount = quantize_money(
                amount, currency_decimals(str(inventory_template.account_currency or inventory_template.company_currency))
            )
        except CurrencyPrecisionError as exc:
            raise PostingError(_(LA_MONEDA_DE_DESTINO_REQUIERE_PRECISION_DECIMAL_)) from exc
        entries.append(
            GLEntry(
                posting_date=posting_date,
                company=company,
                ledger_id=ledger_id,
                account_id=inventory_account,
                account_code=inventory_template.account_code,
                debit=amount,
                credit=Decimal("0"),
                debit_in_account_currency=account_amount,
                credit_in_account_currency=Decimal("0"),
                account_currency=inventory_template.account_currency,
                company_currency=inventory_template.company_currency,
                exchange_rate=inventory_template.exchange_rate,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                is_cancelled=False,
            )
        )
        entries.append(
            GLEntry(
                posting_date=posting_date,
                company=company,
                ledger_id=ledger_id,
                account_id=destination.account_id,
                account_code=destination.account_code,
                debit=Decimal("0"),
                credit=amount,
                debit_in_account_currency=Decimal("0"),
                credit_in_account_currency=account_amount,
                account_currency=destination.account_currency,
                company_currency=destination.company_currency,
                exchange_rate=destination.exchange_rate,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                is_cancelled=False,
            )
        )
    return entries


def _landed_cost_reversal_not_reconstructible() -> PostingError:
    """Return the controlled error used when a book-level reversal is ambiguous."""
    return PostingError(
        _(
            "No se puede anular el costo capitalizado: la evidencia disponible no permite reconstruir "
            "su distribución por libro."
        )
    )


def _has_later_stock_valuation_layer(layer: StockValuationLayer, *, voucher_type: str, voucher_id: str) -> bool:
    """Find later valuation evidence without per-book attribution, excluding sibling allocations."""
    later_layer_id = database.session.execute(
        select(StockValuationLayer.id)
        .where(
            StockValuationLayer.company == layer.company,
            StockValuationLayer.item_code == layer.item_code,
            StockValuationLayer.warehouse == layer.warehouse,
            or_(
                StockValuationLayer.voucher_type != voucher_type,
                StockValuationLayer.voucher_id != voucher_id,
            ),
            or_(
                StockValuationLayer.posting_date > layer.posting_date,
                and_(StockValuationLayer.posting_date == layer.posting_date, StockValuationLayer.id > layer.id),
            ),
        )
        .limit(1)
    ).scalar_one_or_none()
    return later_layer_id is not None


def _emit_cancel_events(document: Any, voucher_id: str, company: str) -> None:
    """Emitir eventos de cancelacion especificos por tipo de documento."""
    if isinstance(document, PurchaseReceipt):
        from cacao_accounting.compras.purchase_reconciliation_service import (
            cancel_purchase_settlement_allocations,
            emit_goods_received_cancelled,
        )
        from cacao_accounting.document_flow.service import refresh_source_caches_for_target

        cancel_purchase_settlement_allocations(receipt_id=document.id)
        refresh_source_caches_for_target("purchase_receipt", document.id)
        emit_goods_received_cancelled(voucher_id, company)

    if isinstance(document, PurchaseInvoice):
        from cacao_accounting.compras.purchase_reconciliation_service import (
            cancel_purchase_credit_note_allocations,
            cancel_purchase_reconciliation,
            cancel_purchase_settlement_allocations,
        )

        if getattr(document, "document_type", None) == "purchase_credit_note":
            cancel_purchase_credit_note_allocations(document.id)
        elif getattr(document, "purchase_receipt_id", None) or getattr(document, "purchase_order_id", None):
            cancel_purchase_settlement_allocations(invoice_id=document.id)
            cancel_purchase_reconciliation(document.id)
