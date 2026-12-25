# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de pago, conciliacion AR/AP y referencias de pago.

Convencion de naming para referencias de pago:
- ``flow_source_type``: tipo logico del documento fuente (e.g. ``purchase_credit_note``).
- ``model_type``: tipo fisico del modelo SQLAlchemy (e.g. ``purchase_invoice``).
- ``document_id``: identificador del documento referenciado.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import aliased

from cacao_accounting.database import (
    Accounts,
    ARAPOpenItem,
    AuditTrail,
    BankAccount,
    Book,
    CompanyParty,
    ComprobanteContable,
    ComprobanteContableDetalle,
    Currency,
    DocumentRelation,
    DocumentTransition,
    Entity,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    PurchaseOrder,
    Reconciliation,
    ReconciliationItem,
    SalesInvoice,
    SalesOrder,
    database,
)
from cacao_accounting.database.utc import utcnow
from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_amount_exceeds, quantize_currency_amount
from cacao_accounting.document_flow.registry import normalize_doctype, payment_reference_affects_arap
from cacao_accounting.document_flow.repository import decimal_or_zero, document_matches_type

from cacao_accounting.i18n import LazyText, _, _l
from cacao_accounting.numbers import quantize_exchange_rate

if TYPE_CHECKING:
    from cacao_accounting.accounting_engine.settlement.engine import PaymentReferenceAmounts
    from cacao_accounting.contabilidad.arap_allocation import AllocationLine


_MSG_MONTO_MAYOR_CERO = _l("El monto aplicado debe ser mayor que cero.")
_MSG_TASA_PAGO_POSITIVA = _l("Se requiere una tasa positiva entre la moneda del documento y la del pago.")
_MSG_TASA_PAGO_NO_DISPONIBLE = _l(
    "No existe una tasa registrada para la moneda del documento y la del pago en la fecha de conciliación."
)
_MSG_TIPO_REFERENCIA_INVALIDO = _l("Tipo de referencia inválido.")
_MSG_FACTURA_ORIGEN_NO_COINCIDE = _l("La factura origen no coincide con el tercero del pago.")

PaymentCancellationHook = Callable[[PaymentEntry], None]
_PAYMENT_CANCELLATION_HOOKS: list[PaymentCancellationHook] = []


def register_payment_cancellation_hook(hook: PaymentCancellationHook) -> None:
    """Registra un hook de limpieza que un módulo operativo ejecuta al cancelar un pago."""
    if hook not in _PAYMENT_CANCELLATION_HOOKS:
        _PAYMENT_CANCELLATION_HOOKS.append(hook)


def run_payment_cancellation_hooks(payment: PaymentEntry) -> None:
    """Ejecuta los hooks registrados para un pago cancelado, en orden de registro."""
    if not _PAYMENT_CANCELLATION_HOOKS:
        raise _document_flow_error(_("No hay manejadores registrados para cancelar pagos."), 500)
    for hook in tuple(_PAYMENT_CANCELLATION_HOOKS):
        hook(payment)


def _require_available_reconciliation_rate(
    document_currency: str,
    payment_currency: str,
    declared_rate: Decimal,
    allocation_date: date,
) -> Decimal:
    """Resuelve la tasa vigente y bloquea la conciliación si no existe.

    AGENTS.md exige multimoneda real contra la moneda del libro y bloquear el
    registro cuando falta la tasa. Por eso la tasa efectiva es la **resuelta**
    para el par y la fecha (directa o inversa), no una tasa arbitraria
    declarada por el cliente: una tasa declarada distinta no debe determinar el
    importe AR/AP. Se exige una tasa declarada positiva para dejar explícita la
    intención de conversión, pero el valor aplicado sale del catálogo histórico.
    """
    if not document_currency or not payment_currency or document_currency == payment_currency:
        return Decimal("1")
    if declared_rate <= 0:
        raise _document_flow_error(_MSG_TASA_PAGO_POSITIVA, 409)
    from cacao_accounting.document_flow.currency_resolver import CurrencyResolverError, resolve_conversion_rate

    try:
        resolved_rate = resolve_conversion_rate(document_currency, payment_currency, allocation_date)
    except CurrencyResolverError as exc:
        raise _document_flow_error(_MSG_TASA_PAGO_NO_DISPONIBLE, 409) from exc
    if resolved_rate <= 0:
        raise _document_flow_error(_MSG_TASA_PAGO_NO_DISPONIBLE, 409)
    return resolved_rate


_MSG_PAGO_EXCEDE_SALDO = _l("El monto aplicado excede el saldo disponible del pago.")

MAX_RECONCILIATION_LINES = 100


def _document_flow_error(message: LazyText, status_code: int = 400) -> ValueError:
    """Resuelve DocumentFlowError via import tardio para evitar circular."""
    from cacao_accounting.document_flow.service import DocumentFlowError as _DFE

    return _DFE(str(message), status_code)


@dataclass
class PaymentAllocationContext:
    """Contexto de asignacion de pago para crear referencias y relaciones."""

    allocation_date: date
    allocated: Decimal
    discount: Decimal
    gain_loss: Decimal
    difference: Decimal
    outstanding: Decimal


@dataclass(frozen=True)
class _ReconciliationLineValues:
    """Valores normalizados de una línea de conciliación de pago."""

    payment_id: str
    document_id: str
    flow_source_type: str
    model_type: str
    allocated: Decimal
    discount: Decimal
    gain_loss: Decimal
    difference: Decimal


@dataclass(frozen=True)
class PaymentReferenceValuationContext:
    """Moneda y fecha usadas para valorar candidatos de pago."""

    payment_type: str | None = None
    currency: str | None = None
    posting_date: date | None = None


@dataclass(frozen=True)
class PaymentReferenceCandidateRequest:
    """Filtros de elegibilidad y valoración del selector de referencias."""

    company: str
    party_type: str
    party_id: str
    source_types: list[str]
    include_orders: bool = False
    valuation: PaymentReferenceValuationContext = PaymentReferenceValuationContext()


def _to_json_number(value: Any) -> str:
    """Serializa montos exactos sin convertirlos a ``float``."""
    return str(decimal_or_zero(value))


def _document_exchange_rate(document: Any) -> Decimal:
    """Resuelve el tipo de cambio del documento, default 1 si no aplica."""
    rate = getattr(document, "exchange_rate", None)
    return decimal_or_zero(rate) if rate else Decimal("1")


def _quantize_reference_amount(amount: Decimal, currency: str | None) -> Decimal:
    """Cuantiza un importe persistido de referencia a la escala de su moneda."""
    if not currency:
        return amount
    try:
        return quantize_currency_amount(amount, str(currency))
    except CurrencyPrecisionError as exc:
        raise _document_flow_error(
            _("La moneda de la referencia requiere precisión decimal configurada."),
            409,
        ) from exc


def _base_amount(amount: Decimal, document: Any) -> Decimal:
    """Convierte un monto en moneda del documento a moneda base."""
    converted = amount * _document_exchange_rate(document)
    return _quantize_reference_amount(converted, getattr(document, "base_currency", None))


def _payment_candidate_physical_type(flow_source_type: str) -> str:
    """Devuelve el tipo fisico del modelo SQLAlchemy para una referencia de pago."""
    source_key = normalize_doctype(flow_source_type)
    if source_key in {"purchase_credit_note", "purchase_debit_note"}:
        return "purchase_invoice"
    if source_key in {"sales_credit_note", "sales_debit_note", "sales_return"}:
        return "sales_invoice"
    return source_key


def _payment_candidate_date(document: Any) -> date | None:
    """Resuelve la fecha representativa de un candidato de pago."""
    value = (
        getattr(document, "posting_date", None)
        or getattr(document, "bill_date", None)
        or getattr(document, "transaction_date", None)
        or getattr(document, "due_date", None)
    )
    return value if isinstance(value, date) else None


def _document_transaction_currency(document: Any) -> str | None:
    """Resolve a document's currency without silent fallback.

    Solo se considera ``transaction_currency`` explicita. Los campos
    ``currency`` y ``base_currency`` quedan disponibles pero no se usan como
    inferencia silenciosa para preservar el contrato de moneda completa.
    """
    currency = getattr(document, "transaction_currency", None)
    return str(currency) if currency else None


def _payment_candidate_party(document: Any, flow_source_type: str) -> tuple[str, str | None]:
    """Resuelve tipo e id de tercero para un candidato de pago."""
    source_key = normalize_doctype(flow_source_type)
    if source_key.startswith("purchase_"):
        return "supplier", getattr(document, "supplier_id", None)
    return "customer", getattr(document, "customer_id", None)


def payment_reference_outstanding(document: Any, flow_source_type: str, *, exclude_payment_id: str | None = None) -> Decimal:
    """Calcula el saldo disponible de un candidato para referencia de pago."""
    source_key = normalize_doctype(flow_source_type)
    total = decimal_or_zero(getattr(document, "grand_total", None))
    if source_key in {"purchase_order", "sales_order"}:
        pending = total - _payment_order_allocated(
            source_key,
            str(getattr(document, "id", "")),
            company=getattr(document, "company", None),
            exclude_payment_id=exclude_payment_id,
        )
        return pending if pending > 0 else Decimal("0")
    return compute_outstanding_amount(document, exclude_payment_id=exclude_payment_id)


def payment_discount_limit(payment: PaymentEntry, document: Any, allocated: Decimal) -> Decimal:
    """Resuelve condiciones vigentes y delega el límite al motor de liquidación."""
    from cacao_accounting.accounting_engine.settlement.engine import SettlementEngine
    from cacao_accounting.database import CompanyParty, PaymentTerms

    company_party = database.session.execute(
        select(CompanyParty).filter_by(company=payment.company, party_id=payment.party_id, is_active=True)
    ).scalar_one_or_none()
    terms = (
        database.session.get(PaymentTerms, company_party.payment_terms_id)
        if company_party and company_party.payment_terms_id
        else None
    )
    return SettlementEngine().early_payment_discount_limit(
        allocated=allocated,
        invoice_date=getattr(document, "posting_date", None),
        payment_date=payment.posting_date or date.today(),
        discount_days=terms.discount_days if terms else None,
        discount_percent=decimal_or_zero(terms.discount_percent) if terms and terms.discount_percent is not None else None,
    )


def _payment_order_allocated(
    flow_source_type: str, source_id: str, company: str | None = None, exclude_payment_id: str | None = None
) -> Decimal:
    """Calcula anticipos activos ya vinculados a una orden."""
    query = (
        select(PaymentReference.allocated_amount)
        .join(DocumentRelation, DocumentRelation.target_item_id == PaymentReference.id)
        .join(PaymentEntry, PaymentEntry.id == PaymentReference.payment_id)
        .where(
            DocumentRelation.source_type == flow_source_type,
            DocumentRelation.source_id == source_id,
            DocumentRelation.target_type == "payment_entry",
            DocumentRelation.status == "active",
            PaymentEntry.docstatus == 1,
        )
    )
    if company:
        query = query.where(PaymentEntry.company == company)
    if exclude_payment_id:
        query = query.where(PaymentEntry.id != exclude_payment_id)
    rows = database.session.execute(query).scalars()
    return sum((decimal_or_zero(amount) for amount in rows), Decimal("0"))


def _cutoff_exclusive_start(as_of_date: date) -> datetime:
    """Return UTC midnight immediately after a date-only reporting cutoff."""
    return datetime.combine(as_of_date + timedelta(days=1), time.min, tzinfo=timezone.utc)


def _document_active_at_cutoff(model: Any, as_of_date: date | None) -> Any:
    """Include documents cancelled after the historical reporting cutoff."""
    if as_of_date is None:
        return model.docstatus == 1
    document_type_values = [model.__tablename__]
    for attribute in ("document_type", "voucher_type"):
        value = getattr(model, attribute, None)
        if value is not None:
            document_type_values.append(value)
    source_ids = [DocumentTransition.source_id == model.id]
    voucher_id = getattr(model, "voucher_id", None)
    if voucher_id is not None:
        source_ids.append(DocumentTransition.source_id == voucher_id)
    transition_date = (
        select(func.min(DocumentTransition.posting_date))
        .where(
            DocumentTransition.transition_type == "cancellation",
            DocumentTransition.source_type.in_(document_type_values),
            or_(*source_ids),
        )
        .correlate(model)
        .scalar_subquery()
    )
    audit_document_type = model.document_type if hasattr(model, "document_type") else model.__tablename__
    audit_cancellation = (
        select(func.min(AuditTrail.timestamp))
        .where(
            AuditTrail.document_type == audit_document_type,
            AuditTrail.document_id == model.id,
            AuditTrail.action == "cancelled",
        )
        .correlate(model)
        .scalar_subquery()
    )
    cancelled_at = cast(Any, func.coalesce(model.cancelled_at, audit_cancellation))
    cancellation_after_cutoff = or_(
        transition_date > as_of_date,
        (transition_date.is_(None)) & (cancelled_at >= _cutoff_exclusive_start(as_of_date)),
    )
    return or_(
        model.docstatus == 1,
        (model.docstatus == 2) & cancellation_after_cutoff,
    )


def _relation_active_at_cutoff(as_of_date: date | None) -> Any:
    """Include a relation reverted or cancelled after the reporting cutoff."""
    if as_of_date is None:
        return DocumentRelation.status == "active"
    cutoff_start = _cutoff_exclusive_start(as_of_date)
    source_cancellation = _relation_endpoint_cancellation_date(DocumentRelation.source_type, DocumentRelation.source_id)
    target_cancellation = _relation_endpoint_cancellation_date(DocumentRelation.target_type, DocumentRelation.target_id)
    has_effective_transition = or_(source_cancellation.is_not(None), target_cancellation.is_not(None))
    transition_reason = DocumentRelation.reversal_reason.in_(("payment_cancelled", "target_cancelled"))
    use_effective_transition = and_(transition_reason.is_(True), has_effective_transition)
    transitions_after_cutoff = and_(
        or_(source_cancellation.is_(None), source_cancellation > as_of_date),
        or_(target_cancellation.is_(None), target_cancellation > as_of_date),
    )
    cancellation_after_cutoff = or_(
        and_(use_effective_transition, transitions_after_cutoff),
        and_(~use_effective_transition, DocumentRelation.cancelled_at >= cutoff_start),
    )
    reversal_after_cutoff = or_(
        and_(use_effective_transition, transitions_after_cutoff),
        and_(~use_effective_transition, DocumentRelation.reversed_at >= cutoff_start),
    )
    return or_(
        DocumentRelation.status == "active",
        and_(DocumentRelation.status == "cancelled", cancellation_after_cutoff),
        and_(DocumentRelation.status == "reverted", reversal_after_cutoff),
    )


def _relation_endpoint_cancellation_date(source_type: Any, source_id: Any) -> Any:
    """Return a document endpoint's effective cancellation date, if recorded."""
    return (
        select(func.min(DocumentTransition.posting_date))
        .where(
            DocumentTransition.transition_type == "cancellation",
            DocumentTransition.source_type == source_type,
            DocumentTransition.source_id == source_id,
        )
        .correlate(DocumentRelation)
        .scalar_subquery()
    )


def _document_payment_references(
    document: Any, as_of_date: date | None = None, exclude_payment_id: str | None = None
) -> list[PaymentReference]:
    """Devuelve las referencias de pago asociadas a una factura."""
    raw_document_type = getattr(document, "document_type", None) or getattr(document, "__tablename__", "")
    document_type = normalize_doctype(str(raw_document_type or ""))
    document_id = getattr(document, "id", "")
    if document_type not in {
        "sales_invoice",
        "purchase_invoice",
        "sales_credit_note",
        "sales_return",
        "purchase_credit_note",
        "sales_debit_note",
        "purchase_debit_note",
    }:
        return []

    relation_query = (
        select(PaymentReference)
        .join(PaymentEntry, PaymentEntry.id == PaymentReference.payment_id)
        .join(
            DocumentRelation,
            DocumentRelation.target_item_id == PaymentReference.id,
        )
        .where(
            DocumentRelation.target_id == PaymentEntry.id,
            DocumentRelation.source_type == document_type,
            DocumentRelation.source_id == document_id,
            DocumentRelation.target_type == "payment_entry",
            _relation_active_at_cutoff(as_of_date),
            _document_active_at_cutoff(PaymentEntry, as_of_date),
            PaymentEntry.company == document.company,
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == document.company),
        )
    )
    if as_of_date is not None:
        relation_query = relation_query.where(
            or_(
                PaymentReference.allocation_date.is_(None),
                PaymentReference.allocation_date <= as_of_date,
            ),
            PaymentEntry.posting_date <= as_of_date,
        )
    if exclude_payment_id:
        relation_query = relation_query.where(PaymentEntry.id != exclude_payment_id)
    references = list(database.session.execute(relation_query).scalars().all())
    # #1304: DocumentRelation es el vínculo canónico. Una referencia huérfana
    # (sin relación activa) no representa una aplicación del subledger y no
    # debe alterar el saldo financiero.
    return references


def compute_outstanding_amount(
    document: Any,
    as_of_date: date | None = None,
    *,
    signed: bool = False,
    exclude_payment_id: str | None = None,
    exclude_note_id: str | None = None,
) -> Decimal:
    """Calcula el saldo vivo de un documento y opcionalmente conserva su signo contable.

    El valor predeterminado es positivo para mantener el contrato de los
    flujos de asignación; ``signed=True`` expone como crédito negativo el
    saldo pendiente de una nota de crédito o devolución.

    ``exclude_note_id`` permite medir el saldo previo a una nota cuando sus
    relaciones de línea ya existen y todavía se calcula su aplicación de cabecera.
    """
    current_view = as_of_date is None or as_of_date >= date.today()
    if as_of_date is None:
        as_of_date = date.today()
    if current_view and getattr(document, "docstatus", None) == 2:
        return Decimal("0")
    posting_date = getattr(document, "posting_date", None)
    if posting_date is not None and posting_date > as_of_date:
        return Decimal("0")
    from cacao_accounting.database import ARAPLedgerEntry

    document_type = normalize_doctype(str(getattr(document, "document_type", None) or getattr(document, "__tablename__", "")))
    is_return = bool(getattr(document, "is_return", False)) or "credit_note" in document_type or "return" in document_type
    # Ni SQLite ni PostgreSQL (READ COMMITTED) requieren una lectura
    # adicional FOR UPDATE tras el lock.
    ledger_query = select(func.sum(ARAPLedgerEntry.document_amount)).where(
        ARAPLedgerEntry.document_type == document_type,
        ARAPLedgerEntry.document_id == str(getattr(document, "id", "")),
        ARAPLedgerEntry.posting_date <= as_of_date,
    )
    grand_total = decimal_or_zero(getattr(document, "grand_total", None))
    ledger_rows = database.session.execute(ledger_query).scalar_one_or_none()
    if ledger_rows is not None:
        opening_query = (
            select(ARAPLedgerEntry.id)
            .where(
                ARAPLedgerEntry.document_type == document_type,
                ARAPLedgerEntry.document_id == str(getattr(document, "id", "")),
                ARAPLedgerEntry.event_type == "opening",
            )
            .limit(1)
        )
        opening_exists = database.session.execute(opening_query).scalar_one_or_none()
        balance = decimal_or_zero(ledger_rows) if opening_exists else grand_total + decimal_or_zero(ledger_rows)
        # Pagos/anticipos legacy pueden haberse aplicado después del posting
        # del documento y todavía no tener un evento documental. Se agregan
        # solo las referencias cuyo pago no aparece ya en el ledger, evitando
        # doble descuento de aplicaciones que sí fueron posteadas.
        represented_query = select(ARAPLedgerEntry.reference_id).where(
            ARAPLedgerEntry.document_type == document_type,
            ARAPLedgerEntry.document_id == str(getattr(document, "id", "")),
            ARAPLedgerEntry.event_type == "allocation",
            ARAPLedgerEntry.posting_date <= as_of_date,
        )
        represented_payment_ids = set(database.session.execute(represented_query).scalars())
        pending_references = [
            reference
            for reference in _document_payment_references(
                document, as_of_date=as_of_date, exclude_payment_id=exclude_payment_id
            )
            if str(reference.payment_id) not in represented_payment_ids
        ]
        pending_amount = sum((decimal_or_zero(reference.allocated_amount) for reference in pending_references), Decimal("0"))
        # Un reembolso incrementa el saldo firmado negativo de una nota hasta
        # llevarlo a cero; tratarlo como un pago normal lo alejaba de cero y
        # permitía que el mismo crédito se ofreciera nuevamente.
        balance += pending_amount if is_return else -pending_amount
        # Una aplicación reduce la factura origen y acerca a cero el saldo
        # firmado negativo de la nota de crédito aplicada.
        allocated_notes = _compute_allocated_notes_amount(
            document,
            as_of_date=as_of_date,
            current_view=current_view,
            exclude_note_id=exclude_note_id,
        )
        if is_return:
            allocated_notes = _compute_applied_credit_amount(document, as_of_date=as_of_date, current_view=current_view)
        balance += allocated_notes if is_return else -allocated_notes
        balance = _apply_monetary_debit_note_allocations(
            balance,
            document,
            document_type=document_type,
            as_of_date=as_of_date,
            current_view=current_view,
        )
        return _outstanding_result(balance, is_return=is_return, signed=signed)
    allocated_payments = sum(
        decimal_or_zero(reference.allocated_amount)
        for reference in _document_payment_references(document, as_of_date=as_of_date, exclude_payment_id=exclude_payment_id)
    )
    allocated_notes = _compute_allocated_notes_amount(
        document,
        as_of_date=as_of_date,
        current_view=current_view,
        exclude_note_id=exclude_note_id,
    )
    if is_return:
        allocated_notes = _compute_applied_credit_amount(document, as_of_date=as_of_date, current_view=current_view)
    outstanding = grand_total - allocated_payments - allocated_notes
    outstanding = _apply_monetary_debit_note_allocations(
        outstanding,
        document,
        document_type=document_type,
        as_of_date=as_of_date,
        current_view=current_view,
    )
    return _outstanding_result(outstanding, is_return=is_return, signed=signed)


def _outstanding_result(balance: Decimal, *, is_return: bool, signed: bool) -> Decimal:
    """Normaliza un saldo documental para asignación o presentación contable."""
    outstanding = abs(balance) if is_return else max(balance, Decimal("0"))
    if signed and is_return and outstanding:
        return -outstanding
    return outstanding


def _note_relation_amount_subquery(
    *,
    document_type: str,
    document_id: str,
    company: str | None,
    as_of_date: date,
    invoice_model: Any,
    relation_types: tuple[str, ...],
    target_types: tuple[str, ...],
    current_view: bool,
    exclude_note_id: str | None = None,
):
    """Construye la subconsulta de importes de notas aplicadas a un documento."""
    query = (
        select(
            DocumentRelation.source_id.label("source_id"),
            DocumentRelation.target_id.label("target_id"),
            case(
                (
                    func.sum(case((DocumentRelation.relation_type == "invoice_reversal", 1), else_=0)) > 0,
                    func.max(
                        case((DocumentRelation.relation_type == "invoice_reversal", DocumentRelation.amount), else_=None)
                    ),
                ),
                (
                    func.sum(case((DocumentRelation.source_item_id != "", 1), else_=0)) > 0,
                    func.sum(case((DocumentRelation.source_item_id != "", DocumentRelation.amount), else_=0)),
                ),
                else_=func.sum(DocumentRelation.amount),
            ).label("amount"),
        )
        .join(
            invoice_model,
            (DocumentRelation.target_id == invoice_model.id) & DocumentRelation.target_type.in_(relation_types),
        )
        .where(
            DocumentRelation.source_type == document_type,
            DocumentRelation.source_id == document_id,
            _relation_active_at_cutoff(as_of_date),
            (
                DocumentRelation.created <= utcnow()
                if current_view
                else DocumentRelation.created < _cutoff_exclusive_start(as_of_date)
            ),
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == company),
            _document_active_at_cutoff(invoice_model, as_of_date),
            invoice_model.company == company,
            invoice_model.document_type.in_(target_types),
            invoice_model.posting_date <= as_of_date,
        )
        .group_by(DocumentRelation.source_id, DocumentRelation.target_id)
    )
    if exclude_note_id:
        query = query.where(DocumentRelation.target_id != exclude_note_id)
    return query.subquery()


def _sum_applied_note_amounts(
    *,
    document_type: str,
    document_id: str,
    company: str | None,
    as_of_date: date,
    target_types: tuple[str, ...],
    current_view: bool,
    exclude_note_id: str | None = None,
) -> Decimal:
    """Suma las notas aplicadas en ventas y compras para los tipos indicados."""
    total = Decimal("0")
    invoice_models = (
        (SalesInvoice, ("sales_invoice", "sales_credit_note", "sales_debit_note", "sales_return")),
        (PurchaseInvoice, ("purchase_invoice", "purchase_credit_note", "purchase_debit_note")),
    )
    for invoice_model, relation_types in invoice_models:
        subquery = _note_relation_amount_subquery(
            document_type=document_type,
            document_id=document_id,
            company=company,
            as_of_date=as_of_date,
            invoice_model=invoice_model,
            relation_types=relation_types,
            target_types=target_types,
            current_view=current_view,
            exclude_note_id=exclude_note_id,
        )
        total += decimal_or_zero(database.session.execute(select(func.sum(subquery.c.amount))).scalar())
    return total


def _compute_allocated_notes_amount(
    document: Any,
    as_of_date: date,
    *,
    current_view: bool = False,
    exclude_note_id: str | None = None,
) -> Decimal:
    """Suma el monto de notas de credito aplicadas y posteadas al documento.

    Las notas de debito son documentos AR/AP independientes con su propio
    saldo documental: su apertura vive en el ledger bajo su propio tipo de
    documento. Netearlas contra la factura origen duplicaba el saldo a nivel
    de tercero y hacia que el cache divergiera del ledger (#2538).
    """
    raw_document_type = getattr(document, "document_type", None) or getattr(document, "__tablename__", "")
    document_type = normalize_doctype(str(raw_document_type or ""))
    document_id = getattr(document, "id", "")
    company = getattr(document, "company", None)
    return _sum_applied_note_amounts(
        document_type=document_type,
        document_id=document_id,
        company=company,
        as_of_date=as_of_date,
        target_types=("sales_credit_note", "sales_return", "purchase_credit_note"),
        current_view=current_view,
        exclude_note_id=exclude_note_id,
    )


def _compute_applied_credit_amount(document: Any, as_of_date: date, *, current_view: bool = False) -> Decimal:
    """Sum posted credit-note applications recorded against this document."""
    from cacao_accounting.database import ARAPLedgerEntry

    document_type = normalize_doctype(str(getattr(document, "document_type", None) or getattr(document, "__tablename__", "")))
    document_id = str(getattr(document, "id", ""))
    company = getattr(document, "company", None)
    reversal = aliased(ARAPLedgerEntry)
    reversed_allocation = (
        select(reversal.id)
        .where(
            reversal.reversal_of == ARAPLedgerEntry.id,
            reversal.is_reversal.is_(True),
            reversal.posting_date <= as_of_date,
        )
        .correlate(ARAPLedgerEntry)
        .exists()
    )
    represented_query = select(func.sum(ARAPLedgerEntry.document_amount)).where(
        ARAPLedgerEntry.document_type == document_type,
        ARAPLedgerEntry.document_id == document_id,
        ARAPLedgerEntry.event_type == "allocation",
        ARAPLedgerEntry.document_amount > 0,
        ARAPLedgerEntry.posting_date <= as_of_date,
        ~reversed_allocation,
    )
    if document_type in {"sales_credit_note", "sales_return"}:
        represented_query = represented_query.where(
            or_(ARAPLedgerEntry.reference_type.is_(None), ARAPLedgerEntry.reference_type != "payment_entry")
        )
    represented_amount = database.session.execute(represented_query).scalar_one_or_none()

    def _sum_applications(source_model: Any, source_type: str, credit_types: tuple[str, ...]) -> Decimal:
        query = (
            select(func.sum(DocumentRelation.amount))
            .join(source_model, DocumentRelation.source_id == source_model.id)
            .where(
                DocumentRelation.source_type == source_type,
                DocumentRelation.target_type == document_type,
                DocumentRelation.target_id == document_id,
                DocumentRelation.relation_type == "invoice_reversal",
                _relation_active_at_cutoff(as_of_date),
                (
                    DocumentRelation.created <= utcnow()
                    if current_view
                    else DocumentRelation.created < _cutoff_exclusive_start(as_of_date)
                ),
                or_(DocumentRelation.company.is_(None), DocumentRelation.company == company),
                _document_active_at_cutoff(source_model, as_of_date),
                source_model.company == company,
                source_model.posting_date <= as_of_date,
                source_model.document_type.notin_(credit_types),
            )
        )
        return decimal_or_zero(database.session.execute(query).scalar_one())

    sales = _sum_applications(
        SalesInvoice,
        "sales_invoice",
        ("sales_credit_note", "sales_debit_note", "sales_return"),
    )
    purchases = _sum_applications(
        PurchaseInvoice,
        "purchase_invoice",
        ("purchase_credit_note", "purchase_debit_note"),
    )
    return max(sales + purchases - decimal_or_zero(represented_amount), Decimal("0"))


def _compute_monetary_debit_note_allocations(
    document: Any,
    *,
    document_type: str,
    as_of_date: date,
    current_view: bool,
) -> Decimal:
    """Suma las aplicaciones de notas de débito monetarias al documento."""
    from cacao_accounting.monetary_notes import DEBIT_NOTE_TYPES, MONETARY_DEBIT_NOTE_RELATION

    document_id = str(getattr(document, "id", ""))
    company = getattr(document, "company", None)
    if not document_id or not company:
        return Decimal("0")
    if document_type in DEBIT_NOTE_TYPES:
        invoice_type = "sales_invoice" if document_type.startswith("sales_") else "purchase_invoice"
        invoice_model = SalesInvoice if invoice_type == "sales_invoice" else PurchaseInvoice
        query = (
            select(func.sum(DocumentRelation.amount))
            .join(
                invoice_model,
                (invoice_model.id == DocumentRelation.source_id) & (DocumentRelation.source_type == invoice_type),
            )
            .where(
                DocumentRelation.target_type == document_type,
                DocumentRelation.target_id == document_id,
                DocumentRelation.relation_type == MONETARY_DEBIT_NOTE_RELATION,
                _relation_active_at_cutoff(as_of_date),
                (
                    DocumentRelation.created <= utcnow()
                    if current_view
                    else DocumentRelation.created < _cutoff_exclusive_start(as_of_date)
                ),
                or_(DocumentRelation.company.is_(None), DocumentRelation.company == company),
                _document_active_at_cutoff(invoice_model, as_of_date),
                invoice_model.company == company,
                invoice_model.posting_date <= as_of_date,
            )
        )
        return decimal_or_zero(database.session.execute(query).scalar_one())
    if document_type in {"sales_invoice", "purchase_invoice"}:
        note_type = "sales_debit_note" if document_type == "sales_invoice" else "purchase_debit_note"
        note_model = SalesInvoice if document_type == "sales_invoice" else PurchaseInvoice
        query = (
            select(func.sum(DocumentRelation.amount))
            .join(
                note_model,
                (note_model.id == DocumentRelation.target_id) & (DocumentRelation.target_type == note_type),
            )
            .where(
                DocumentRelation.source_type == document_type,
                DocumentRelation.source_id == document_id,
                DocumentRelation.relation_type == MONETARY_DEBIT_NOTE_RELATION,
                _relation_active_at_cutoff(as_of_date),
                (
                    DocumentRelation.created <= utcnow()
                    if current_view
                    else DocumentRelation.created < _cutoff_exclusive_start(as_of_date)
                ),
                or_(DocumentRelation.company.is_(None), DocumentRelation.company == company),
                _document_active_at_cutoff(note_model, as_of_date),
                note_model.company == company,
                note_model.posting_date <= as_of_date,
            )
        )
        return decimal_or_zero(database.session.execute(query).scalar_one())
    return Decimal("0")


def _apply_monetary_debit_note_allocations(
    balance: Decimal,
    document: Any,
    *,
    document_type: str,
    as_of_date: date,
    current_view: bool,
) -> Decimal:
    """Ajusta el saldo por aplicaciones de notas de débito monetarias."""
    from cacao_accounting.monetary_notes import DEBIT_NOTE_TYPES

    allocated = _compute_monetary_debit_note_allocations(
        document,
        document_type=document_type,
        as_of_date=as_of_date,
        current_view=current_view,
    )
    if not allocated:
        return balance
    if document_type in DEBIT_NOTE_TYPES:
        return balance - allocated
    if document_type in {"sales_invoice", "purchase_invoice"}:
        return balance + allocated
    return balance


def _compute_cash_consumed_from_reference(
    reference_id,
    reference_type,
    flow_source_type,
    allocated_amount,
    discount_amount,
    gain_loss_amount,
    relation_status,
    payment_amount=None,
):
    """Calcula el efectivo consumido por una referencia de pago."""
    del reference_id
    if not payment_reference_affects_arap(
        str(flow_source_type) if flow_source_type else None,
        str(reference_type) if reference_type else None,
    ):
        return Decimal("0"), None
    cash_consumed = decimal_or_zero(payment_amount) or decimal_or_zero(allocated_amount) - decimal_or_zero(
        discount_amount
    ) - decimal_or_zero(gain_loss_amount)
    if cash_consumed < 0:
        cash_consumed = Decimal("0")
    return cash_consumed, str(relation_status) if relation_status else None


def _payment_allocation_sign(payment: PaymentEntry) -> Decimal:
    """Signo del saldo documental de un pago según su dirección (#1143).

    Debe coincidir con ``arap_ledger_service._payment_party_sign``: un pago a
    proveedor o cobro de cliente abre en negativo (liquida), mientras un
    reembolso de proveedor o pago a cliente abre en positivo.
    """
    receive = str(getattr(payment, "payment_type", "") or "").lower() == "receive"
    if str(getattr(payment, "party_type", "") or "").lower() == "customer":
        return Decimal("-1") if receive else Decimal("1")
    return Decimal("1") if receive else Decimal("-1")


def list_active_payment_references(payment: PaymentEntry) -> list[PaymentReference]:
    """Devuelve referencias con relación canónica activa y ambos endpoints válidos."""
    query = (
        select(PaymentReference)
        .join(PaymentEntry, PaymentEntry.id == PaymentReference.payment_id)
        .join(
            DocumentRelation,
            (DocumentRelation.target_item_id == PaymentReference.id)
            & (DocumentRelation.target_type == "payment_entry")
            & (
                DocumentRelation.source_type
                == func.coalesce(func.nullif(PaymentReference.flow_source_type, ""), PaymentReference.reference_type)
            )
            & (DocumentRelation.source_id == PaymentReference.reference_id),
        )
        .where(
            DocumentRelation.target_id == PaymentEntry.id,
            PaymentReference.payment_id == payment.id,
            PaymentEntry.company == payment.company,
            DocumentRelation.status == "active",
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == payment.company),
        )
    )
    return list(database.session.execute(query).scalars().all())


def compute_payment_unallocated_amount(payment: PaymentEntry) -> Decimal:
    """Calcula el saldo no aplicado (abierto) de un pago."""
    if getattr(payment, "docstatus", 0) == 2:
        return Decimal("0")
    payment_total = decimal_or_zero(payment.paid_amount or payment.received_amount)
    if payment_total <= 0:
        return Decimal("0")
    from cacao_accounting.database import ARAPLedgerEntry

    ledger_balance = database.session.execute(
        select(func.sum(ARAPLedgerEntry.document_amount)).where(
            ARAPLedgerEntry.document_type == "payment_entry",
            ARAPLedgerEntry.document_id == str(payment.id),
        )
    ).scalar_one_or_none()
    if ledger_balance is not None:
        # #1143: la apertura normal abre en negativo y el reembolso en positivo;
        # el remanente se orienta con el signo de la dirección del pago.
        remaining = _payment_allocation_sign(payment) * decimal_or_zero(ledger_balance)
        represented_reference_ids = set(
            database.session.execute(
                select(ARAPLedgerEntry.reference_id).where(
                    ARAPLedgerEntry.document_type == "payment_entry",
                    ARAPLedgerEntry.document_id == str(payment.id),
                    ARAPLedgerEntry.event_type == "allocation",
                )
            ).scalars()
        )
        pending_reference_amount = _pending_payment_reference_amount(payment, represented_reference_ids)
        remaining -= decimal_or_zero(pending_reference_amount)
        return remaining if remaining > 0 else Decimal("0")
    reference_rows = database.session.execute(
        select(
            PaymentReference.id,
            PaymentReference.reference_type,
            PaymentReference.flow_source_type,
            PaymentReference.allocated_amount,
            PaymentReference.discount_amount,
            PaymentReference.gain_loss_amount,
            PaymentReference.payment_amount,
            DocumentRelation.status,
        )
        .join(
            DocumentRelation,
            (DocumentRelation.target_item_id == PaymentReference.id)
            & (DocumentRelation.target_type == "payment_entry")
            & (DocumentRelation.target_id == payment.id),
        )
        .where(
            PaymentReference.payment_id == payment.id,
            DocumentRelation.status == "active",
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == payment.company),
        )
    ).all()
    if not reference_rows:
        return payment_total
    consumed_by_reference: dict[str, Decimal] = {}
    relation_status_by_reference: dict[str, set[str]] = {}
    for row in reference_rows:
        cash_consumed, relation_status = _compute_cash_consumed_from_reference(
            row[0], row[1], row[2], row[3], row[4], row[5], row[7], payment_amount=row[6]
        )
        if cash_consumed == Decimal("0") and relation_status is None:
            continue
        reference_id_str = str(row[0])
        consumed_by_reference[reference_id_str] = consumed_by_reference.get(reference_id_str, Decimal("0")) + cash_consumed
        if relation_status:
            relation_status_by_reference.setdefault(reference_id_str, set()).add(relation_status)
    consumed = sum(
        cash
        for ref_id, cash in consumed_by_reference.items()
        if not relation_status_by_reference.get(ref_id) or "active" in relation_status_by_reference[ref_id]
    )
    remaining = payment_total - consumed
    return remaining if remaining > 0 else Decimal("0")


def mark_payment_as_advance_if_unallocated(payment: PaymentEntry, unallocated_amount: Decimal) -> None:
    """Clasifica como anticipo el saldo abierto de un pago/cobro operativo."""
    if payment.payment_type not in {"pay", "receive"}:
        return
    if payment.party_type not in {"supplier", "customer"} or not payment.party_id:
        return
    if decimal_or_zero(unallocated_amount) > 0:
        payment.is_advance = True


def _pending_payment_reference_amount(payment: PaymentEntry, represented_reference_ids: set[Any]) -> Decimal:
    """Suma referencias AR/AP pendientes con relación canónica activa.

    Una referencia revertida, cancelada o huérfana no consume efectivo del pago
    aunque todavía no tenga un evento ``allocation`` en AR/AP (#1304, #1404).
    """
    pending_reference_rows = database.session.execute(
        select(
            PaymentReference.id,
            PaymentReference.flow_source_type,
            PaymentReference.reference_type,
            PaymentReference.payment_amount,
            PaymentReference.allocated_amount,
        )
        .join(
            DocumentRelation,
            (DocumentRelation.target_item_id == PaymentReference.id)
            & (DocumentRelation.target_type == "payment_entry")
            & (DocumentRelation.target_id == payment.id)
            & (
                DocumentRelation.source_type
                == func.coalesce(func.nullif(PaymentReference.flow_source_type, ""), PaymentReference.reference_type)
            )
            & (DocumentRelation.source_id == PaymentReference.reference_id),
        )
        .where(
            PaymentReference.payment_id == payment.id,
            ~PaymentReference.reference_id.in_(represented_reference_ids or {"__none__"}),
            DocumentRelation.status == "active",
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == payment.company),
        )
    ).all()
    return sum(
        (
            decimal_or_zero(row.payment_amount or row.allocated_amount)
            for row in pending_reference_rows
            if payment_reference_affects_arap(row.flow_source_type, row.reference_type)
        ),
        Decimal("0"),
    )


def refresh_outstanding_amount_cache(
    document: Any,
    as_of_date: date | None = None,
) -> Decimal:
    """Sincroniza los saldos derivados del documento con su saldo abierto efectivo."""
    outstanding = _quantize_reference_amount(
        compute_outstanding_amount(document, as_of_date=as_of_date),
        _document_transaction_currency(document),
    )
    if hasattr(document, "outstanding_amount"):
        document.outstanding_amount = outstanding
    if hasattr(document, "base_outstanding_amount"):
        document.base_outstanding_amount = _base_amount(outstanding, document)
    if as_of_date is None:
        _refresh_open_item_cache(document, outstanding)
    return outstanding


def _refresh_open_item_cache(document: Any, outstanding: Decimal) -> None:
    """Sincroniza la fila documental del selector de partidas abiertas."""
    document_type = normalize_doctype(str(getattr(document, "document_type", None) or getattr(document, "__tablename__", "")))
    document_id = str(getattr(document, "id", ""))
    row = database.session.execute(
        select(ARAPOpenItem)
        .where(
            ARAPOpenItem.document_type == document_type,
            ARAPOpenItem.document_id == document_id,
            ARAPOpenItem.economic_line_id == document_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if row is None:
        return
    value = abs(outstanding)
    if row.unallocated_amount == value and row.status == ("open" if value else "closed"):
        return
    row.unallocated_amount = value
    row.status = "open" if value else "closed"
    row.version = int(row.version or 1) + 1


def payment_reference_candidates(request: PaymentReferenceCandidateRequest) -> list[dict[str, Any]]:
    """Devuelve documentos candidatos para la tabla de referencias de pago."""
    company = request.company
    party_type = request.party_type
    party_id = request.party_id
    if not company or party_type not in {"supplier", "customer"} or not party_id:
        raise _document_flow_error(_("Debe indicar compañía, tipo de tercero y tercero."))
    allowed_by_party = (
        {"purchase_invoice", "purchase_debit_note", "purchase_credit_note", "purchase_order"}
        if party_type == "supplier"
        else {"sales_invoice", "sales_debit_note", "sales_credit_note", "sales_return", "sales_order"}
    )
    model_by_type = _get_model_by_type()
    rows: list[dict[str, Any]] = []
    for raw_source_type in request.source_types:
        source_type = normalize_doctype(raw_source_type)
        if source_type not in allowed_by_party:
            continue
        if not _should_include_orders(source_type, request.include_orders):
            continue
        if request.valuation.payment_type and not _payment_type_matches_source(request.valuation.payment_type, source_type):
            continue
        query = _build_candidate_query(model_by_type, source_type, company, party_type, party_id)
        if query is None:
            continue
        rows.extend(_collect_candidates_from_documents(query, source_type, request))
    return rows


def _get_model_by_type() -> dict[str, Any]:
    return {
        "purchase_invoice": PurchaseInvoice,
        "purchase_debit_note": PurchaseInvoice,
        "purchase_credit_note": PurchaseInvoice,
        "purchase_order": PurchaseOrder,
        "sales_invoice": SalesInvoice,
        "sales_debit_note": SalesInvoice,
        "sales_credit_note": SalesInvoice,
        "sales_return": SalesInvoice,
        "sales_order": SalesOrder,
    }


def _should_include_orders(source_type: str, include_orders: bool) -> bool:
    if source_type in {"purchase_order", "sales_order"} and not include_orders:
        return False
    return True


def _build_candidate_query(
    model_by_type: dict[str, Any], source_type: str, company: str, party_type: str, party_id: str
) -> Any | None:
    model = model_by_type.get(source_type)
    if model is None:
        return None
    query = database.select(model).filter_by(company=company, docstatus=1)
    if hasattr(model, "document_type"):
        query = query.filter_by(document_type=source_type)
    return _apply_candidate_party_filter(query, party_type, party_id)


def _apply_candidate_party_filter(query: Any, party_type: str, party_id: str) -> Any:
    """Aplica el filtro de tercero esperado a la consulta de candidatos."""
    if party_type == "supplier":
        return query.filter_by(supplier_id=party_id)
    return query.filter_by(customer_id=party_id)


def _collect_candidates_from_documents(
    query: Any,
    source_type: str,
    request: PaymentReferenceCandidateRequest,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for document in database.session.execute(query).scalars().all():
        prepared = prepare_payment_derived_document(
            source_type,
            str(document.id),
            company=request.company,
            posting_date=request.valuation.posting_date,
            payload={"currency": request.valuation.currency, "party_id": request.party_id},
        )
        rows.extend(prepared["lines"])
    return rows


def prepare_payment_derived_document(
    source_type: str,
    source_id: str,
    *,
    company: str | None = None,
    posting_date: date | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extiende la hidratación canónica con el proyector de referencias de pago."""
    from cacao_accounting.document_flow.hydration import prepare_derived_document

    return prepare_derived_document(
        source_type,
        source_id,
        "payment_entry",
        company=company,
        posting_date=posting_date,
        payload=payload,
        payment_projector=project_payment_reference,
    )


def prepare_payment_append_source_lines(
    target_context: dict[str, Any],
    sources: list[dict[str, Any]],
    *,
    company: str | None = None,
) -> dict[str, Any]:
    """Prepara referencias de pago y su total mediante los servicios canónicos."""
    from cacao_accounting.accounting_engine.settlement.engine import SettlementEngine
    from cacao_accounting.document_flow.hydration import prepare_append_source_lines

    result = prepare_append_source_lines(
        "payment_entry",
        target_context,
        sources,
        company=company,
        payment_projector=project_payment_reference,
    )
    header = result["header"]
    currency = str(header.get("currency") or "")
    if currency:
        posting_date = header.get("posting_date")
        if not isinstance(posting_date, date):
            try:
                posting_date = date.fromisoformat(str(posting_date))
            except ValueError:
                posting_date = date.today()
        total, warnings = SettlementEngine().payment_reference_total(result["lines"], currency, posting_date)
        result["payment_total"] = total
        result["conversion_warnings"] = warnings
    return result


def project_payment_reference(
    document: Any, source_type: str, party_type: str, party_id: str, company: str
) -> dict[str, Any] | None:
    """Project an approved document using its effective balance, without writes."""
    if getattr(document, "docstatus", None) != 1:
        return None
    outstanding = payment_reference_outstanding(document, source_type)
    if outstanding <= 0:
        return None
    return _build_candidate_row(document, source_type, party_type, party_id, company, outstanding=outstanding)


def validate_payment_references_for_posting(payment: PaymentEntry) -> None:
    """Revalida aplicaciones agregadas contra saldos vigentes bajo bloqueo."""
    requested: dict[tuple[str, str], Decimal] = {}
    discounts: dict[tuple[str, str], Decimal] = {}
    for reference in list_active_payment_references(payment):
        source_type = normalize_doctype(str(reference.flow_source_type or reference.reference_type or ""))
        key = (source_type, str(reference.reference_id or ""))
        requested[key] = requested.get(key, Decimal("0")) + decimal_or_zero(reference.allocated_amount)
        discounts[key] = discounts.get(key, Decimal("0")) + decimal_or_zero(reference.discount_amount)
    for (source_type, source_id), allocated in sorted(requested.items()):
        source = _locked_payment_reference_source(payment, source_type, source_id)
        _validate_posting_reference_amounts(payment, source, source_type, allocated, discounts[(source_type, source_id)])


def _locked_payment_reference_source(payment: PaymentEntry, source_type: str, source_id: str) -> Any:
    """Bloquea el origen y valida su identidad, compañía y sentido."""
    model = _get_model_by_type().get(source_type)
    if model is None or not source_id:
        raise _document_flow_error(_MSG_TIPO_REFERENCIA_INVALIDO, 409)
    source = database.session.execute(
        select(model).where(model.id == source_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if (
        source is None
        or not document_matches_type(source_type, source)
        or source.docstatus != 1
        or source.company != payment.company
    ):
        raise _document_flow_error(_("El documento referenciado debe estar aprobado."), 409)
    party_type, party_id = _payment_candidate_party(source, source_type)
    if party_type != payment.party_type or str(party_id or "") != str(payment.party_id or ""):
        raise _document_flow_error(_MSG_FACTURA_ORIGEN_NO_COINCIDE, 409)
    if not _payment_type_matches_source(str(payment.payment_type or ""), source_type):
        raise _document_flow_error(_("El tipo de pago no corresponde con la factura origen."), 409)
    return source


def _validate_posting_reference_amounts(
    payment: PaymentEntry, source: Any, source_type: str, allocated: Decimal, discount: Decimal
) -> None:
    """Valida saldos y descuentos agregados para un origen bloqueado."""
    currency = _document_transaction_currency(source)
    outstanding = payment_reference_outstanding(source, source_type, exclude_payment_id=str(payment.id))
    if allocated <= 0 or currency_amount_exceeds(allocated, outstanding, currency):
        raise _document_flow_error(_("El monto aplicado excede el saldo pendiente."), 409)
    if discount > 0 and currency_amount_exceeds(discount, payment_discount_limit(payment, source, allocated), currency):
        raise _document_flow_error(_("El descuento por pronto pago no está permitido para esta fecha o importe."), 409)


def _build_candidate_row(
    document: Any,
    flow_source_type: str,
    party_type: str,
    party_id: str,
    company: str,
    *,
    outstanding: Decimal | None = None,
) -> dict[str, Any]:
    """Serializa un documento candidato para conciliacion AR/AP."""
    document_date = _payment_candidate_date(document)
    physical_type = _payment_candidate_physical_type(flow_source_type)
    return {
        "flow_source_type": flow_source_type,
        "model_type": physical_type,
        "document_id": document.id,
        "reference_type": physical_type,
        "reference_id": document.id,
        "document_no": getattr(document, "document_no", None) or document.id,
        "document_date": document_date.isoformat() if document_date else "",
        "party_type": party_type,
        "party_id": party_id,
        "company": company,
        "currency": _document_transaction_currency(document) or "",
        "grand_total": _to_json_number(getattr(document, "grand_total", None)),
        "pending_amount": _to_json_number(
            outstanding if outstanding is not None else payment_reference_outstanding(document, flow_source_type)
        ),
    }


def payment_reconciliation_candidates(
    *,
    company: str,
    party_type: str,
    party_id: str | None = None,
    currency: str | None = None,
    include_monetary_notes: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Devuelve pagos abiertos y documentos pendientes para conciliacion AR/AP."""
    if not company or party_type not in {"supplier", "customer"}:
        raise _document_flow_error(_("Debe indicar compañía y tipo de tercero."))

    payments = _candidate_payments(company, party_type, party_id, currency)
    documents = _candidate_documents(company, party_type, party_id, currency)
    result: dict[str, list[dict[str, Any]]] = {"payments": payments, "documents": documents}
    if include_monetary_notes:
        result["notes"] = _candidate_monetary_notes(company, party_type, party_id, currency)
    return result


def _monetary_note_candidate_row(
    note: SalesInvoice | PurchaseInvoice,
    party_type: str,
    party_id: str | None,
    available: Decimal,
) -> dict[str, Any]:
    """Construye la fila de candidato de una nota monetaria abierta."""
    from cacao_accounting.monetary_notes import DEBIT_NOTE_TYPES

    is_customer = party_type == "customer"
    note_type = "debit" if str(note.document_type) in DEBIT_NOTE_TYPES else "credit"
    note_party = getattr(note, "customer_id" if is_customer else "supplier_id", "")
    note_party_name = getattr(note, "customer_name" if is_customer else "supplier_name", "")
    return {
        "note_id": str(note.id),
        "document_no": getattr(note, "document_no", None) or str(note.id),
        "document_type": str(note.document_type or ""),
        "note_type": note_type,
        "posting_date": note.posting_date.isoformat() if note.posting_date else "",
        "party_type": party_type,
        "party_id": str(party_id or note_party or ""),
        "party_name": str(note_party_name or ""),
        "company": note.company,
        "currency": note.transaction_currency or "",
        "unallocated_amount": _to_json_number(available),
    }


def _candidate_monetary_notes(
    company: str,
    party_type: str,
    party_id: str | None,
    currency: str | None,
) -> list[dict[str, Any]]:
    """Devuelve notas monetarias abiertas disponibles para conciliar."""
    from cacao_accounting.monetary_notes import PURCHASE_MONETARY_TYPES, SALES_MONETARY_TYPES

    is_customer = party_type == "customer"
    model = SalesInvoice if is_customer else PurchaseInvoice
    note_types = SALES_MONETARY_TYPES if is_customer else PURCHASE_MONETARY_TYPES
    party_field = model.customer_id if is_customer else model.supplier_id
    query = (
        select(model)
        .where(model.company == company)
        .where(model.docstatus == 1)
        .where(model.is_monetary_adjustment.is_(True))
        .where(model.document_type.in_(sorted(note_types)))
        .order_by(model.posting_date, model.id)
    )
    if party_id:
        query = query.where(party_field == party_id)
    if currency:
        query = query.where(model.transaction_currency == currency)
    rows: list[dict[str, Any]] = []
    for note in database.session.execute(query).scalars():
        available = compute_outstanding_amount(note)
        if available > 0:
            rows.append(_monetary_note_candidate_row(note, party_type, party_id, available))
    return rows


def _candidate_payments(
    company: str,
    party_type: str,
    party_id: str | None,
    currency: str | None,
) -> list[dict[str, Any]]:
    """Devuelve pagos abiertos candidatos para conciliacion."""
    payment_query = (
        select(PaymentEntry)
        .filter_by(company=company, party_type=party_type, docstatus=1)
        .where(PaymentEntry.payment_type.in_(("pay", "receive")))
    )
    if party_id:
        payment_query = payment_query.filter_by(party_id=party_id)
    if currency:
        payment_query = payment_query.filter_by(currency=currency)

    rows: list[dict[str, Any]] = []
    for payment in database.session.execute(payment_query.order_by(PaymentEntry.posting_date, PaymentEntry.id)).scalars():
        unallocated = compute_payment_unallocated_amount(payment)
        if unallocated <= 0:
            continue
        rows.append(
            {
                "payment_id": payment.id,
                "document_no": getattr(payment, "document_no", None) or payment.id,
                "payment_type": payment.payment_type,
                "posting_date": payment.posting_date.isoformat() if payment.posting_date else "",
                "party_type": payment.party_type,
                "party_id": payment.party_id,
                "party_name": payment.party_name or "",
                "company": payment.company,
                "currency": payment.currency or "",
                "unallocated_amount": _to_json_number(unallocated),
            }
        )
    return rows


def _candidate_documents(
    company: str,
    party_type: str,
    party_id: str | None,
    currency: str | None,
) -> list[dict[str, Any]]:
    """Devuelve documentos origen candidatos para conciliacion."""
    if not party_id:
        return []

    source_types = _candidate_source_types(party_type)
    documents = payment_reference_candidates(PaymentReferenceCandidateRequest(company, party_type, party_id, source_types))
    return _filter_candidates_by_currency(documents, currency)


def _candidate_source_types(party_type: str) -> list[str]:
    """Resuelve los doctypes origen validos para el tipo de tercero."""
    if party_type == "supplier":
        return ["purchase_invoice", "purchase_debit_note", "purchase_credit_note"]
    return ["sales_invoice", "sales_debit_note", "sales_credit_note", "sales_return"]


def _filter_candidates_by_currency(
    documents: list[dict[str, Any]],
    currency: str | None,
) -> list[dict[str, Any]]:
    """Filtra documentos candidatos por moneda si aplica."""
    if not currency:
        return documents
    return [document for document in documents if document.get("currency") in {"", currency}]


def payment_reference_model(
    flow_source_type: str,
) -> type[PurchaseInvoice] | type[SalesInvoice] | type[PurchaseOrder] | type[SalesOrder]:
    """Devuelve el modelo fisico de una referencia AR/AP u orden de compra/venta."""
    source_key = normalize_doctype(flow_source_type)
    if source_key in {"purchase_invoice", "purchase_credit_note", "purchase_debit_note"}:
        return PurchaseInvoice
    if source_key in {"sales_invoice", "sales_credit_note", "sales_debit_note", "sales_return"}:
        return SalesInvoice
    if source_key == "purchase_order":
        return PurchaseOrder
    if source_key == "sales_order":
        return SalesOrder
    raise _document_flow_error(_MSG_TIPO_REFERENCIA_INVALIDO)


def _payment_reference_party(document: Any, flow_source_type: str) -> tuple[str, str | None]:
    """Resuelve el tercero esperado para una referencia AR/AP."""
    return _payment_candidate_party(document, flow_source_type)


def _payment_type_matches_source(payment_type: str, flow_source_type: str) -> bool:
    """Valida que el tipo de pago sea compatible con factura o nota."""
    source_type = normalize_doctype(flow_source_type)
    if source_type == "purchase_return":
        return False
    if source_type == "purchase_debit_note":
        # A supplier can return funds against the debit note restoring a closed-period payable.
        return payment_type in {"pay", "receive"}
    expected = {
        "purchase_invoice": "pay",
        "purchase_order": "pay",
        "purchase_credit_note": "receive",
        "sales_invoice": "receive",
        "sales_order": "receive",
        "sales_debit_note": "receive",
        "sales_credit_note": "pay",
        "sales_return": "pay",
    }.get(normalize_doctype(flow_source_type))
    return expected is None or payment_type == expected


def _cash_consumed(allocated: Decimal, discount: Decimal, gain_loss: Decimal) -> Decimal:
    """Calcula el efectivo consumido por una aplicacion de pago."""
    consumed = allocated - discount - gain_loss
    return consumed if consumed > 0 else Decimal("0")


def apply_payment_reconciliation(
    *,
    company: str,
    party_type: str,
    party_id: str,
    allocation_date: date,
    lines: list[dict[str, Any]],
) -> Reconciliation:
    """Aplica pagos existentes contra documentos AR/AP abiertos."""
    if not lines:
        raise _document_flow_error(_("La conciliación requiere al menos una línea."))
    if len(lines) > MAX_RECONCILIATION_LINES:
        raise _document_flow_error(
            _("El número de líneas excede el máximo permitido ({0}).").format(MAX_RECONCILIATION_LINES),
        )
    if not company or party_type not in {"supplier", "customer"} or not party_id:
        raise _document_flow_error(_("Debe indicar compañía, tipo de tercero y tercero."))
    latest_allocation = database.session.execute(
        select(func.max(PaymentReference.allocation_date))
        .join(PaymentEntry, PaymentEntry.id == PaymentReference.payment_id)
        .where(
            PaymentEntry.company == company,
            PaymentEntry.party_type == party_type,
            PaymentEntry.party_id == party_id,
            PaymentEntry.docstatus == 1,
        )
    ).scalar_one()
    if latest_allocation and allocation_date < latest_allocation:
        raise _document_flow_error(
            _("La fecha de conciliación no puede ser anterior a una aplicación existente (%(latest_allocation)s).")
            % {"latest_allocation": latest_allocation}
        )

    reconciliation = Reconciliation(
        company=company,
        party_id=party_id,
        recon_date=allocation_date,
        recon_type="AP" if party_type == "supplier" else "AR",
    )
    database.session.add(reconciliation)
    database.session.flush()

    processed: set[tuple[str, str, str]] = set()
    payment_remaining: dict[str, Decimal] = {}
    for raw_line in lines:
        if str(raw_line.get("source_kind") or "") == "monetary_note" or raw_line.get("note_id"):
            _process_monetary_note_reconciliation_line(raw_line, company, party_type, party_id, allocation_date, processed)
            continue
        _process_reconciliation_line(
            raw_line, company, party_type, party_id, allocation_date, reconciliation.id, processed, payment_remaining
        )
    from cacao_accounting.contabilidad.arap_gl_reconciliation import ARAPGLReconciliationError, reconcile_arap_to_gl

    # Si alguno de los pagos aplicados aun no esta contabilizado en GL la vista
    # subledger/GL es transitoria (el pago se contabiliza despues de la
    # conciliacion) y la reconciliacion estricta abortaria flujos validos. Solo
    # se exige la igualdad cuando todos los pagos involucrados ya estan en GL.
    payment_ids = {str(raw_line.get("payment_id") or "") for raw_line in lines if raw_line.get("payment_id")}
    posted_payment_ids = {
        str(voucher_id)
        for voucher_id in database.session.execute(
            select(GLEntry.voucher_id).where(
                GLEntry.company == company,
                GLEntry.voucher_type == "payment_entry",
                GLEntry.voucher_id.in_(payment_ids),
            )
        ).scalars()
    }
    if payment_ids and posted_payment_ids == payment_ids:
        try:
            reconcile_arap_to_gl(
                company=company,
                party_type=party_type,
                party_id=party_id,
                as_of_date=allocation_date,
            )
        except ARAPGLReconciliationError as exc:
            raise _document_flow_error(str(exc), 409) from exc
    return reconciliation


def _load_reconciliation_monetary_note(
    raw_line: dict[str, Any],
    company: str,
    party_type: str,
    party_id: str,
) -> tuple[SalesInvoice | PurchaseInvoice, str]:
    """Carga y valida la nota monetaria origen de una conciliación."""
    from cacao_accounting.monetary_notes import is_monetary_note, is_sales_note

    note_id = str(raw_line.get("note_id") or raw_line.get("payment_id") or "").strip()
    if not note_id:
        raise _document_flow_error(_("La nota monetaria es obligatoria."), 409)
    note = database.session.get(SalesInvoice, note_id) or database.session.get(PurchaseInvoice, note_id)
    if note is None or not is_monetary_note(note):
        raise _document_flow_error(_("La nota monetaria no existe o no es válida."), 404)
    if str(note.company) != str(company) or getattr(note, "docstatus", 0) != 1:
        raise _document_flow_error(_("La nota monetaria no está aprobada en la compañía indicada."), 409)
    note_party = getattr(note, "customer_id", None) if party_type == "customer" else getattr(note, "supplier_id", None)
    if not note_party or str(note_party) != str(party_id):
        raise _document_flow_error(_("La nota monetaria no coincide con el tercero indicado."), 409)
    if (party_type == "customer") != is_sales_note(str(note.document_type or "")):
        raise _document_flow_error(_("La nota monetaria no corresponde al tipo de tercero."), 409)
    return note, note_id


def _load_reconciliation_invoice(
    raw_line: dict[str, Any],
    company: str,
    party_type: str,
) -> tuple[str, str, SalesInvoice | PurchaseInvoice]:
    """Carga la factura destino validando tipo, compañía y tercero."""
    from cacao_accounting.monetary_notes import INVOICE_TYPES

    flow_source_type = normalize_doctype(str(raw_line.get("flow_source_type") or raw_line.get("reference_type") or ""))
    if flow_source_type not in INVOICE_TYPES:
        raise _document_flow_error(_("La nota monetaria solo puede aplicarse a facturas."), 409)
    if (party_type == "customer") != (flow_source_type == "sales_invoice"):
        raise _document_flow_error(_("La factura no corresponde al tipo de tercero."), 409)
    document_id = str(raw_line.get("reference_id") or raw_line.get("document_id") or "").strip()
    invoice_model = SalesInvoice if flow_source_type == "sales_invoice" else PurchaseInvoice
    invoice = database.session.get(invoice_model, document_id) if document_id else None
    if invoice is None or str(invoice.company) != str(company) or str(invoice.document_type or "") != flow_source_type:
        raise _document_flow_error(_("La factura indicada no existe o no corresponde a la compañía."), 404)
    return flow_source_type, document_id, invoice


def _process_monetary_note_reconciliation_line(
    raw_line: dict[str, Any],
    company: str,
    party_type: str,
    party_id: str,
    allocation_date: date,
    processed: set[tuple[str, str, str]],
) -> None:
    """Aplica una línea de conciliación cuyo origen es una nota monetaria."""
    from cacao_accounting.monetary_notes import apply_monetary_note_to_invoice

    note, note_id = _load_reconciliation_monetary_note(raw_line, company, party_type, party_id)
    flow_source_type, document_id, invoice = _load_reconciliation_invoice(raw_line, company, party_type)
    allocated = decimal_or_zero(raw_line.get("allocated_amount"))
    if allocated <= 0:
        raise _document_flow_error(_MSG_MONTO_MAYOR_CERO, 409)
    key = (note_id, flow_source_type, document_id)
    if key in processed:
        raise _document_flow_error(_("No se puede aplicar la misma factura dos veces en la conciliación."), 409)
    processed.add(key)
    try:
        apply_monetary_note_to_invoice(note, invoice, allocated, allocation_date=allocation_date)
    except ValueError as exc:
        raise _document_flow_error(str(exc), 409) from exc


def _parse_reconciliation_line(raw_line: dict[str, Any]) -> _ReconciliationLineValues:
    """Normalize identifiers and amounts from a reconciliation request row."""
    flow_source_type = normalize_doctype(str(raw_line.get("flow_source_type") or raw_line.get("reference_type") or ""))
    return _ReconciliationLineValues(
        payment_id=str(raw_line.get("payment_id") or ""),
        document_id=str(raw_line.get("reference_id") or raw_line.get("document_id") or ""),
        flow_source_type=flow_source_type,
        model_type=normalize_doctype(
            str(
                raw_line.get("reference_type")
                or raw_line.get("model_type")
                or _payment_candidate_physical_type(flow_source_type)
            )
        ),
        allocated=decimal_or_zero(raw_line.get("allocated_amount")),
        discount=decimal_or_zero(raw_line.get("discount_amount")),
        gain_loss=decimal_or_zero(raw_line.get("gain_loss_amount")),
        difference=decimal_or_zero(raw_line.get("difference_amount") or raw_line.get("gain_loss_amount")),
    )


def _validate_reconciliation_line(values: _ReconciliationLineValues, processed: set[tuple[str, str, str]]) -> None:
    """Validate amounts and prevent duplicate payment/document applications."""
    if values.discount < 0:
        raise _document_flow_error(_("El descuento no puede ser negativo."), 409)
    if values.gain_loss < 0 or values.difference < 0:
        raise _document_flow_error(_("La diferencia de cambio no puede ser negativa."), 409)
    if values.allocated <= 0:
        raise _document_flow_error(_MSG_MONTO_MAYOR_CERO, 409)
    if values.discount + values.gain_loss >= values.allocated:
        raise _document_flow_error(
            _("El descuento + diferencia de cambio ({0}) no puede ser igual o mayor al monto asignado ({1}).").format(
                values.discount + values.gain_loss, values.allocated
            ),
            409,
        )
    key = (values.payment_id, values.flow_source_type, values.document_id)
    if key in processed:
        raise _document_flow_error(_("No se puede aplicar la misma factura dos veces en un pago."), 409)
    processed.add(key)


def _discount_allocation_line(
    raw_line: dict[str, Any],
    payment: PaymentEntry,
    document: Any,
    values: _ReconciliationLineValues,
    available: Decimal,
    allocation_date: date,
) -> Any:
    """Build a payment allocation line for discounts or exchange differences."""
    from cacao_accounting.contabilidad.arap_allocation import AllocationLine

    payment_currency = str(getattr(payment, "currency", None) or "")
    document_currency = _document_transaction_currency(document) or payment_currency
    requested_rate = raw_line.get("payment_exchange_rate") or raw_line.get("exchange_rate")
    if document_currency == payment_currency:
        effective_rate = Decimal("1")
    else:
        effective_rate = _require_available_reconciliation_rate(
            document_currency, payment_currency, decimal_or_zero(requested_rate), allocation_date
        )
    consumed = _cash_consumed(values.allocated, values.discount, values.gain_loss) * effective_rate
    if currency_amount_exceeds(consumed, available, payment_currency):
        raise _document_flow_error(_MSG_PAGO_EXCEDE_SALDO, 409)
    return AllocationLine(
        document_id=values.document_id,
        document_type=values.flow_source_type,
        document_currency=str(_document_transaction_currency(document) or payment.currency),
        source_currency=str(payment.currency),
        document_amount=values.allocated,
        source_amount=consumed,
        rate=effective_rate,
        idempotency_key=f"{payment.id}:{values.flow_source_type}:{values.document_id}",
    )


def _apply_standard_reconciliation_allocation(
    *,
    raw_line: dict[str, Any],
    payment: PaymentEntry,
    document: Any,
    values: _ReconciliationLineValues,
    allocation_ctx: PaymentAllocationContext,
    company: str,
    party_type: str,
    party_id: str,
    available: Decimal,
    outstanding: Decimal,
    reconciliation_id: str,
) -> tuple[AllocationLine, bool]:
    """Plan and persist a standard AR/AP allocation through the allocation engine."""
    from cacao_accounting.contabilidad.arap_allocation import (
        ARAPOpenItem,
        AllocationRequest,
        OpenItemResolver,
        apply_allocation,
        load_existing_allocation_fingerprints,
        plan_allocation,
    )

    allocation_line, replayed = _plan_reconciliation_allocation(
        raw_line=raw_line,
        payment=payment,
        document=document,
        flow_source_type=values.flow_source_type,
        document_id=values.document_id,
        outstanding=outstanding,
        allocated=values.allocated,
        available=available,
        allocation_date=allocation_ctx.allocation_date,
    )
    resolver = OpenItemResolver(
        [
            ARAPOpenItem(
                document_id=values.document_id,
                document_type=values.flow_source_type,
                currency=allocation_line.document_currency,
                outstanding=outstanding,
                company=company,
                party_type=party_type,
                party_id=party_id,
            )
        ]
    )
    plan = plan_allocation(
        available,
        allocation_line.source_currency,
        [
            AllocationRequest(
                document_id=values.document_id,
                amount=values.allocated,
                rate=allocation_line.rate,
                idempotency_key=allocation_line.idempotency_key,
            )
        ],
        resolver=resolver,
        existing_keys=load_existing_allocation_fingerprints(payment.id),
    )
    apply_allocation(
        plan,
        resolver=resolver,
        persist=lambda line: _persist_reconciliation_allocation(
            raw_line=raw_line,
            payment=payment,
            document=document,
            flow_source_type=values.flow_source_type,
            model_type=values.model_type,
            document_id=values.document_id,
            allocation_ctx=allocation_ctx,
            allocation_line=line,
            reconciliation_id=reconciliation_id,
        ),
    )
    return allocation_line, replayed


def _process_reconciliation_line(
    raw_line: dict[str, Any],
    company: str,
    party_type: str,
    party_id: str,
    allocation_date: date,
    reconciliation_id: str,
    processed: set[tuple[str, str, str]],
    payment_remaining: dict[str, Decimal],
) -> None:
    """Validate, plan and persist one AR/AP payment reconciliation line."""
    values = _parse_reconciliation_line(raw_line)
    _validate_reconciliation_line(values, processed)
    payment = database.session.get(PaymentEntry, values.payment_id, with_for_update=True)
    _validate_payment(payment, company, party_type, party_id, values.flow_source_type)
    assert payment is not None
    if values.payment_id not in payment_remaining:
        payment_remaining[values.payment_id] = compute_payment_unallocated_amount(payment)
    document = _get_reference_document(values.flow_source_type, values.document_id, company, party_type, party_id)
    _check_duplicate_application(payment.id, values.flow_source_type, values.document_id)
    outstanding = _validate_and_get_outstanding(document, values.allocated, allocation_date)
    allocation_ctx = PaymentAllocationContext(
        allocation_date=allocation_date,
        allocated=values.allocated,
        discount=values.discount,
        gain_loss=values.gain_loss,
        difference=values.difference,
        outstanding=outstanding,
    )
    if values.discount or values.gain_loss:
        allocation_line = _discount_allocation_line(
            raw_line, payment, document, values, payment_remaining[values.payment_id], allocation_date
        )
        _persist_reconciliation_allocation(
            raw_line=raw_line,
            payment=payment,
            document=document,
            flow_source_type=values.flow_source_type,
            model_type=values.model_type,
            document_id=values.document_id,
            allocation_ctx=allocation_ctx,
            allocation_line=allocation_line,
            reconciliation_id=reconciliation_id,
        )
    else:
        allocation_line, replayed = _apply_standard_reconciliation_allocation(
            raw_line=raw_line,
            payment=payment,
            document=document,
            values=values,
            allocation_ctx=allocation_ctx,
            company=company,
            party_type=party_type,
            party_id=party_id,
            available=payment_remaining[values.payment_id],
            outstanding=outstanding,
            reconciliation_id=reconciliation_id,
        )
        if replayed:
            return
    if payment.is_advance and values.flow_source_type in {
        "sales_invoice",
        "purchase_invoice",
        "sales_credit_note",
        "purchase_credit_note",
    }:
        _maybe_settle_advance_against_invoice(
            payment,
            document,
            values.flow_source_type,
            values.allocated,
            allocation_date,
            payment_amount=allocation_line.source_amount,
        )
    payment_remaining[values.payment_id] -= allocation_line.source_amount
    payment.unallocated_amount = compute_payment_unallocated_amount(payment)


def _plan_reconciliation_allocation(
    *,
    raw_line: dict[str, Any],
    payment: PaymentEntry,
    document: Any,
    flow_source_type: str,
    document_id: str,
    outstanding: Decimal,
    allocated: Decimal,
    available: Decimal,
    allocation_date: date,
) -> tuple[AllocationLine, bool]:
    """Valida una línea con el motor AR/AP y devuelve importes en ambas monedas."""
    from cacao_accounting.contabilidad.arap_allocation import (
        ARAPOpenItem,
        AllocationError,
        AllocationOverpaymentError,
        AllocationRequest,
        OpenItemResolver,
        load_existing_allocation_fingerprints,
        plan_allocation,
    )

    payment_currency = str(getattr(payment, "currency", None) or "")
    # Las filas legacy pueden no tener snapshot documental. Conservamos esa
    # compatibilidad únicamente cuando no se solicita una conversión; los
    # documentos nuevos siguen llegando con ``transaction_currency``.
    document_currency = _document_transaction_currency(document) or payment_currency
    if not payment_currency:
        raise _document_flow_error(_("La conciliación requiere moneda explícita en el pago."), 409)
    requested_rate = raw_line.get("payment_exchange_rate")
    if requested_rate is None and document_currency != payment_currency:
        requested_rate = raw_line.get("exchange_rate")
    if document_currency == payment_currency:
        effective_rate = Decimal("1")
    else:
        effective_rate = _require_available_reconciliation_rate(
            document_currency, payment_currency, decimal_or_zero(requested_rate), allocation_date
        )
    resolver = OpenItemResolver(
        [
            ARAPOpenItem(
                document_id=document_id,
                document_type=flow_source_type,
                currency=document_currency,
                outstanding=outstanding,
            )
        ]
    )
    try:
        plan = plan_allocation(
            available,
            payment_currency,
            [
                AllocationRequest(
                    document_id=document_id,
                    amount=allocated,
                    rate=effective_rate,
                    idempotency_key=f"{payment.id}:{flow_source_type}:{document_id}",
                )
            ],
            resolver=resolver,
            existing_keys=load_existing_allocation_fingerprints(payment.id),
        )
    except AllocationError as exc:
        message = str(exc)
        if isinstance(exc, AllocationOverpaymentError) and "efectivo" in message.lower():
            message = str(_MSG_PAGO_EXCEDE_SALDO)
        raise _document_flow_error(message, 409) from exc
    if plan.lines:
        line = plan.lines[0]
        replayed = False
    elif plan.replayed_lines:
        line = plan.replayed_lines[0]
        replayed = True
    else:  # pragma: no cover - el planner solo omite líneas en un replay validado
        raise _document_flow_error(_("La asignación del pago no produjo una línea."), 409)
    if currency_amount_exceeds(line.source_amount, available, line.source_currency or payment.currency):
        raise _document_flow_error(_MSG_PAGO_EXCEDE_SALDO, 409)
    return line, replayed


def _persist_reconciliation_allocation(
    *,
    raw_line: dict[str, Any],
    payment: PaymentEntry,
    document: Any,
    flow_source_type: str,
    model_type: str,
    document_id: str,
    allocation_ctx: PaymentAllocationContext,
    allocation_line: AllocationLine,
    reconciliation_id: str,
) -> None:
    """Persist legacy artifacts from an already validated AR/AP line."""
    enriched_line = {
        **raw_line,
        "payment_currency": allocation_line.source_currency,
        "payment_amount": allocation_line.source_amount,
        "payment_exchange_rate": allocation_line.rate,
    }
    _create_payment_reference_and_relation(
        enriched_line,
        payment,
        document,
        flow_source_type,
        model_type,
        document_id,
        allocation_ctx,
        allocation_line,
    )
    if getattr(payment, "docstatus", 0) == 1:
        from cacao_accounting.contabilidad.arap_ledger_service import post_payment_application_ar_ap

        post_payment_application_ar_ap(
            payment,
            document,
            document_amount=allocation_line.document_amount,
            payment_amount=allocation_line.source_amount,
            allocation_date=allocation_ctx.allocation_date,
            reference_type=flow_source_type,
        )
        from cacao_accounting.contabilidad.posting_service import _validate_arap_gl_transition

        _validate_arap_gl_transition(payment, as_of_date=allocation_ctx.allocation_date)
    _update_document_outstanding(document, allocation_ctx.outstanding, allocation_ctx.allocated)
    _create_reconciliation_item(
        reconciliation_id,
        flow_source_type,
        document_id,
        payment.id,
        allocation_ctx.allocated,
        allocation_ctx.allocation_date,
    )


def _validate_payment(payment: Any, company: str, party_type: str, party_id: str, flow_source_type: str) -> None:
    if not payment or payment.docstatus != 1:
        raise _document_flow_error(_("El pago debe existir y estar aprobado."), 404)
    if payment.company != company or payment.party_type != party_type or payment.party_id != party_id:
        raise _document_flow_error(_("El pago no coincide con la compañía o tercero de la conciliación."), 409)
    if not _payment_type_matches_source(payment.payment_type, flow_source_type):
        raise _document_flow_error(_("El tipo de pago no corresponde con el documento referenciado."), 409)


def _get_reference_document(flow_source_type: str, document_id: str, company: str, party_type: str, party_id: str) -> Any:
    # Las ordenes se referencian unicamente como anticipo (PaymentReference);
    # no son documentos AR/AP y no deben liquidarse contra facturas o notas.
    if normalize_doctype(flow_source_type) in {"purchase_order", "sales_order"}:
        raise _document_flow_error(_("Las órdenes solo pueden referenciarse en flujo de anticipo."), 409)
    model = payment_reference_model(flow_source_type)
    document = database.session.get(model, document_id, with_for_update=True)
    if not document or getattr(document, "docstatus", 0) != 1:
        raise _document_flow_error(_("El documento referenciado debe existir y estar aprobado."), 404)
    if getattr(document, "company", None) != company:
        raise _document_flow_error(_("El documento referenciado no pertenece a la misma compañía."), 409)
    actual_type = normalize_doctype(str(getattr(document, "document_type", "") or ""))
    if actual_type != normalize_doctype(flow_source_type):
        raise _document_flow_error(_("El subtipo del documento no coincide con la referencia."), 409)
    expected_party_type, expected_party_id = _payment_reference_party(document, flow_source_type)
    if expected_party_type != party_type or expected_party_id != party_id:
        raise _document_flow_error(_("El documento referenciado no coincide con el tercero."), 409)
    return document


def _check_duplicate_application(payment_id: str, flow_source_type: str, document_id: str) -> None:
    existing = database.session.execute(
        select(PaymentReference.id)
        .join(DocumentRelation, DocumentRelation.target_item_id == PaymentReference.id)
        .where(
            PaymentReference.payment_id == payment_id,
            DocumentRelation.source_type == flow_source_type,
            DocumentRelation.source_id == document_id,
            DocumentRelation.target_type == "payment_entry",
            DocumentRelation.status == "active",
        )
        .limit(1)
    ).scalar_one_or_none()
    if existing:
        raise _document_flow_error(_("El documento ya está aplicado a este pago."), 409)


def _validate_and_get_outstanding(document: Any, allocated: Decimal, allocation_date: date) -> Decimal:
    outstanding = compute_outstanding_amount(document, as_of_date=allocation_date)
    if outstanding <= 0:
        raise _document_flow_error(_("El documento referenciado no tiene saldo pendiente."), 409)
    if currency_amount_exceeds(allocated, outstanding, _document_transaction_currency(document)):
        raise _document_flow_error(_("El monto aplicado excede el saldo pendiente del documento."), 409)
    return outstanding


def _create_payment_reference_and_relation(
    raw_line: dict[str, Any],
    payment: Any,
    document: Any,
    flow_source_type: str,
    model_type: str,
    document_id: str,
    allocation_ctx: PaymentAllocationContext,
    allocation_line: AllocationLine,
) -> None:
    """Persist the reference together with its idempotency key and fingerprint (#1836)."""
    from cacao_accounting.contabilidad.arap_allocation import allocation_fingerprint

    physical_type = _payment_candidate_physical_type(flow_source_type)
    reference_currency = _document_transaction_currency(document) or getattr(payment, "currency", None)
    payment_currency_code = str(raw_line.get("payment_currency") or getattr(payment, "currency", None) or "")
    outstanding_amount = _quantize_reference_amount(allocation_ctx.outstanding, reference_currency)
    allocated_amount = _quantize_reference_amount(allocation_ctx.allocated, reference_currency)
    outstanding_after = _quantize_reference_amount(
        outstanding_amount - allocated_amount,
        reference_currency,
    )
    reference = PaymentReference(
        payment_id=payment.id,
        reference_type=physical_type or model_type,
        flow_source_type=flow_source_type,
        reference_id=document_id,
        reference_document_no=getattr(document, "document_no", None) or document_id,
        reference_date=_payment_candidate_date(document),
        party_type=payment.party_type,
        party_id=payment.party_id,
        company=payment.company,
        currency=reference_currency,
        total_amount=_quantize_reference_amount(
            decimal_or_zero(getattr(document, "grand_total", None)),
            reference_currency,
        ),
        outstanding_amount=outstanding_amount,
        outstanding_amount_after=outstanding_after,
        allocated_amount=allocated_amount,
        payment_currency=raw_line.get("payment_currency"),
        payment_amount=_quantize_reference_amount(
            decimal_or_zero(raw_line.get("payment_amount")),
            payment_currency_code or None,
        ),
        payment_exchange_rate=(
            quantize_exchange_rate(decimal_or_zero(raw_line.get("payment_exchange_rate")))
            if raw_line.get("payment_exchange_rate")
            else decimal_or_zero(raw_line.get("payment_exchange_rate"))
        ),
        exchange_rate=quantize_exchange_rate(
            decimal_or_zero(raw_line.get("exchange_rate"))
            or decimal_or_zero(getattr(document, "exchange_rate", None))
            or Decimal("1")
        ),
        difference_amount=_quantize_reference_amount(allocation_ctx.difference, reference_currency),
        allocation_date=allocation_ctx.allocation_date,
        discount_amount=_quantize_reference_amount(allocation_ctx.discount, reference_currency),
        gain_loss_amount=_quantize_reference_amount(allocation_ctx.gain_loss, reference_currency),
        notes=raw_line.get("notes"),
        idempotency_key=allocation_line.idempotency_key,
        allocation_fingerprint=(allocation_fingerprint(allocation_line) if allocation_line.idempotency_key else None),
    )
    from cacao_accounting.document_flow.service import create_document_relation
    from cacao_accounting.internal_control_service import payment_reconciliation_transition

    with payment_reconciliation_transition(payment):
        database.session.add(reference)
        database.session.flush()
        create_document_relation(
            source_type=flow_source_type,
            source_id=document_id,
            source_item_id=None,
            target_type="payment_entry",
            target_id=payment.id,
            target_item_id=reference.id,
            qty=Decimal("1"),
            rate=allocated_amount,
            amount=allocated_amount,
        )


def _update_document_outstanding(document: Any, outstanding: Decimal, allocated: Decimal) -> None:
    outstanding_after = _quantize_reference_amount(
        outstanding - allocated,
        _document_transaction_currency(document),
    )
    setattr(document, "outstanding_amount", outstanding_after)
    setattr(document, "base_outstanding_amount", _base_amount(outstanding_after, document))


def _create_reconciliation_item(
    reconciliation_id: str,
    flow_source_type: str,
    document_id: str,
    payment_id: str,
    allocated: Decimal,
    allocation_date: date,
) -> None:
    database.session.add(
        ReconciliationItem(
            reconciliation_id=reconciliation_id,
            reference_type=flow_source_type,
            reference_id=document_id,
            amount=allocated,
            allocated_amount=allocated,
            reconciliation_date=allocation_date,
            source_type="payment_entry",
            source_id=payment_id,
            target_type=flow_source_type,
            target_id=document_id,
        )
    )


def _load_advance_invoice(invoice_id: str) -> tuple[SalesInvoice | PurchaseInvoice, str, str | None]:
    """Carga la factura de un anticipo y devuelve su tipo de referencia y tercero."""
    invoice: SalesInvoice | PurchaseInvoice | None = database.session.get(SalesInvoice, invoice_id, with_for_update=True)
    reference_type = "sales_invoice"
    party_id = getattr(invoice, "customer_id", None) if invoice else None
    if invoice is None:
        invoice = database.session.get(PurchaseInvoice, invoice_id, with_for_update=True)
        reference_type = "purchase_invoice"
        party_id = getattr(invoice, "supplier_id", None) if invoice else None
    if invoice is None:
        raise _document_flow_error(_("La factura no existe."), 404)
    if invoice.docstatus != 1:
        raise _document_flow_error(_("La factura debe estar aprobada para aplicar un anticipo."), 409)
    persisted_type = normalize_doctype(str(getattr(invoice, "document_type", "") or reference_type))
    if persisted_type != reference_type:
        raise _document_flow_error(_("El subtipo del documento no coincide con la referencia."), 409)
    return invoice, reference_type, party_id


def _advance_allocated_amount(payment_id: str) -> Decimal:
    """Suma aplicaciones de anticipo con relación documental activa."""
    allocated = database.session.execute(
        select(func.coalesce(func.sum(func.coalesce(PaymentReference.payment_amount, PaymentReference.allocated_amount)), 0))
        .join(
            DocumentRelation,
            (DocumentRelation.target_item_id == PaymentReference.id)
            & (DocumentRelation.target_type == "payment_entry")
            & (DocumentRelation.target_id == payment_id),
        )
        .where(
            PaymentReference.payment_id == payment_id,
            DocumentRelation.status == "active",
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == PaymentReference.company),
        )
    ).scalar_one()
    return decimal_or_zero(allocated)


def _validate_advance_parties(
    payment: PaymentEntry,
    invoice: SalesInvoice | PurchaseInvoice,
    party_id: str | None,
) -> None:
    """Valida compañía, dirección y tercero del anticipo contra la factura (#1495)."""
    if payment.company != invoice.company:
        raise _document_flow_error(_("El anticipo y la factura pertenecen a companias distintas."), 409)
    reference_type = "sales_invoice" if isinstance(invoice, SalesInvoice) else "purchase_invoice"
    if not _payment_type_matches_source(str(getattr(payment, "payment_type", "") or ""), reference_type):
        raise _document_flow_error(_("El tipo de pago no corresponde con el documento referenciado."), 409)
    expected_party_type = "customer" if reference_type == "sales_invoice" else "supplier"
    if str(getattr(payment, "party_type", "") or "") != expected_party_type:
        raise _document_flow_error(_("El tipo de tercero del anticipo no corresponde con la factura."), 409)
    if payment.party_id and party_id and payment.party_id != party_id:
        raise _document_flow_error(_("El anticipo pertenece a otro tercero."), 409)


def _validate_advance_allocation(
    payment: PaymentEntry,
    invoice: SalesInvoice | PurchaseInvoice,
    party_id: str | None,
    amount: Decimal,
    allocation_date: date,
    exchange_rate: Decimal | None = None,
) -> tuple[Decimal, Decimal, Decimal]:
    """Valida la aplicacion del anticipo y devuelve el outstanding antes/despues."""
    _validate_advance_parties(payment, invoice, party_id)
    allocated_before = _advance_allocated_amount(payment.id)
    payment_total = decimal_or_zero(payment.paid_amount or payment.received_amount)
    outstanding = compute_outstanding_amount(invoice, as_of_date=allocation_date)
    current_outstanding = compute_outstanding_amount(invoice)
    if amount <= 0:
        raise _document_flow_error(_MSG_MONTO_MAYOR_CERO, 409)
    payment_currency = str(getattr(payment, "currency", None) or "")
    document_currency = _document_transaction_currency(invoice) or payment_currency
    if payment_currency and document_currency and payment_currency != document_currency:
        rate = decimal_or_zero(exchange_rate)
        if rate <= 0:
            raise _document_flow_error(_MSG_TASA_PAGO_POSITIVA, 409)
    else:
        rate = Decimal("1")
    payment_consumed = amount * rate
    if payment_consumed > payment_total - allocated_before:
        raise _document_flow_error(_("El monto excede el remanente del anticipo."), 409)
    if amount > outstanding:
        raise _document_flow_error(_("El monto excede el saldo pendiente de la factura."), 409)
    if amount > current_outstanding:
        raise _document_flow_error(_("El monto excede el saldo pendiente vigente de la factura."), 409)
    return outstanding, outstanding - amount, rate


def apply_advance_to_invoice(
    payment_entry_id: str,
    invoice_id: str,
    amount: Decimal,
    allocation_date: date,
    exchange_rate: Decimal | None = None,
) -> PaymentReference:
    """Aplica un anticipo existente contra una factura AR/AP."""
    payment = database.session.get(PaymentEntry, payment_entry_id, with_for_update=True)
    if not payment:
        raise _document_flow_error(_("El pago/anticipo no existe."), 404)
    if payment.docstatus != 1:
        raise _document_flow_error(_("El pago/anticipo debe estar aprobado."), 409)
    if not payment.is_advance:
        raise _document_flow_error(_("El pago no está marcado como anticipo."), 409)
    invoice, reference_type, party_id = _load_advance_invoice(invoice_id)
    outstanding, outstanding_after, effective_rate = _validate_advance_allocation(
        payment, invoice, party_id, amount, allocation_date, exchange_rate
    )
    reference_currency = _document_transaction_currency(invoice) or getattr(payment, "currency", None)
    amount = _quantize_reference_amount(amount, reference_currency)
    outstanding = _quantize_reference_amount(outstanding, reference_currency)
    outstanding_after = _quantize_reference_amount(outstanding_after, reference_currency)
    payment_amount = _quantize_reference_amount(
        amount * effective_rate,
        getattr(payment, "currency", None),
    )
    reference = PaymentReference(
        payment_id=payment.id,
        reference_type=reference_type,
        reference_id=invoice.id,
        reference_document_no=getattr(invoice, "document_no", None) or invoice.id,
        reference_date=getattr(invoice, "posting_date", None),
        party_type="customer" if reference_type == "sales_invoice" else "supplier",
        party_id=party_id,
        company=invoice.company,
        currency=reference_currency,
        total_amount=_quantize_reference_amount(
            decimal_or_zero(getattr(invoice, "grand_total", None)),
            reference_currency,
        ),
        outstanding_amount=outstanding,
        outstanding_amount_after=outstanding_after,
        allocated_amount=amount,
        payment_currency=getattr(payment, "currency", None),
        payment_amount=payment_amount,
        payment_exchange_rate=quantize_exchange_rate(effective_rate),
        allocation_date=allocation_date,
    )
    database.session.add(reference)
    database.session.flush()
    from cacao_accounting.document_flow.service import create_document_relation

    create_document_relation(
        source_type=reference_type,
        source_id=invoice.id,
        source_item_id=None,
        target_type="payment_entry",
        target_id=payment.id,
        target_item_id=reference.id,
        qty=Decimal("1"),
        rate=amount,
        amount=amount,
    )
    if getattr(payment, "docstatus", 0) == 1 and party_id:
        from cacao_accounting.contabilidad.arap_ledger_service import post_payment_application_ar_ap

        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=amount,
            payment_amount=payment_amount,
            allocation_date=allocation_date,
            reference_type=reference_type,
        )
        from cacao_accounting.contabilidad.posting_service import _validate_arap_gl_transition

        _validate_arap_gl_transition(payment, as_of_date=allocation_date)
        # Un pago en borrador aún no es evidencia contable: refrescar aquí el
        # saldo de la factura incluiría la referencia pendiente y luego la
        # aplicación publicada la descontaría otra vez del open item.
        refresh_outstanding_amount_cache(invoice)
    _maybe_settle_advance_against_invoice(
        payment,
        invoice,
        reference_type,
        amount,
        allocation_date,
        payment_amount=payment_amount,
    )
    return reference


def _maybe_settle_advance_against_invoice(
    payment: PaymentEntry,
    invoice: SalesInvoice | PurchaseInvoice,
    reference_type: str,
    amount: Decimal,
    allocation_date: date,
    payment_amount: Decimal | None = None,
) -> None:
    """Netea el anticipo contra la cuenta por pagar/cobrar en GL.

    ``amount`` está en moneda del documento; ``payment_amount`` expresa la
    misma aplicación en moneda del pago para valorar el anticipo.

    El neteo solo se genera cuando la compañía habilita la aplicación automática
    de anticipos. La referencia del subledger se conserva aunque la opción esté
    desactivada, pero el asiento de compensación no se publica en GL.
    """
    from cacao_accounting.contabilidad.default_accounts import get_company_default_accounts

    company = invoice.company
    defaults = get_company_default_accounts(company)
    if not defaults:
        return
    if not defaults.apply_advances_automatically:
        return
    if amount <= 0:
        return

    is_purchase = reference_type.startswith("purchase_")
    is_credit_note = reference_type in {"purchase_credit_note", "sales_credit_note"}
    party_account_id = defaults.default_payable if is_purchase else defaults.default_receivable
    advance_account_id = defaults.supplier_advance_account_id if is_purchase else defaults.customer_advance_account_id
    if not party_account_id or not advance_account_id:
        return

    _post_advance_settlement_journal(
        company=company,
        is_purchase=is_purchase,
        is_credit_note=is_credit_note,
        party_account_id=party_account_id,
        advance_account_id=advance_account_id,
        payment=payment,
        invoice=invoice,
        amount=amount,
        payment_amount=payment_amount if payment_amount is not None else amount,
        allocation_date=allocation_date,
        exchange_gain_account_id=defaults.exchange_gain_account_id,
        exchange_loss_account_id=defaults.exchange_loss_account_id,
    )


def _post_advance_settlement_journal(
    *,
    company: str,
    is_purchase: bool,
    is_credit_note: bool = False,
    party_account_id: str,
    advance_account_id: str,
    payment: PaymentEntry,
    invoice: SalesInvoice | PurchaseInvoice,
    amount: Decimal,
    payment_amount: Decimal,
    allocation_date: date,
    exchange_gain_account_id: str | None,
    exchange_loss_account_id: str | None,
) -> None:
    """Crea y publica el asiento de neteo de anticipo contra factura."""
    from cacao_accounting.document_identifiers import IdentifierConfigurationError, assign_document_identifier

    books = list(
        database.session.execute(
            select(Book).where(Book.entity == company, Book.status == "activo").order_by(Book.is_primary.desc(), Book.code)
        ).scalars()
    )
    user_id = getattr(payment, "created_by", None) or "system"
    journal = ComprobanteContable(
        entity=company,
        book=books[0].code if books else None,
        user_id=str(user_id),
        date=allocation_date,
        reference=payment.document_no or payment.id,
        memo="Neteo de anticipo contra factura",
        status="draft",
        # Identifica el neteo ante el dispatcher de posting: es un comprobante
        # interno que no debe volver a mover el subledger AR/AP (#2704).
        voucher_type="advance_settlement",
        book_codes=json.dumps([book.code for book in books]) if books else None,
        transaction_currency=payment.transaction_currency or invoice.transaction_currency,
        base_currency=payment.base_currency or invoice.base_currency,
        exchange_rate=payment.exchange_rate or invoice.exchange_rate,
    )
    database.session.add(journal)
    database.session.flush()
    try:
        assign_document_identifier(
            document=journal,
            entity_type="journal_entry",
            posting_date_raw=allocation_date,
            naming_series_id=None,
            allow_closing=True,
        )
    except IdentifierConfigurationError:
        journal.document_no = f"{company}-ADV-{journal.id[-8:]}"
    _create_advance_settlement_lines(
        company=company,
        journal=journal,
        party_account_id=party_account_id,
        advance_account_id=advance_account_id,
        is_purchase=is_purchase,
        is_credit_note=is_credit_note,
        payment=payment,
        invoice=invoice,
        amount=amount,
        payment_amount=payment_amount,
        allocation_date=allocation_date,
        books=books,
        exchange_gain_account_id=exchange_gain_account_id,
        exchange_loss_account_id=exchange_loss_account_id,
    )
    from cacao_accounting.approval_engine import approved_child_execution
    from cacao_accounting.contabilidad.posting_service import post_document_to_gl

    with approved_child_execution(payment, journal, "journal_entry"):
        post_document_to_gl(journal, ledger_code=[book.code for book in books] or None)
    journal.status = "submitted"
    database.session.add(journal)
    from cacao_accounting.document_flow.service import create_document_relation

    create_document_relation(
        source_type="payment_entry",
        source_id=str(payment.id),
        source_item_id=None,
        target_type="journal_entry",
        target_id=str(journal.id),
        target_item_id=None,
        qty=Decimal("1"),
        rate=amount,
        amount=amount,
        relation_type="advance_settlement",
    )


def _document_total_for_allocation(document: Any) -> Decimal:
    """Resuelve el total nominal usado para prorratear el valor en libros."""
    return decimal_or_zero(
        getattr(document, "grand_total", None)
        or getattr(document, "paid_amount", None)
        or getattr(document, "received_amount", None)
    )


def _document_currency_for_settlement(document: Any, company: str) -> str | None:
    """Resuelve la moneda original, incluyendo columnas legacy de pagos."""
    currency = _document_transaction_currency(document)
    if currency:
        return str(currency)
    entity = database.session.execute(select(Entity).where(Entity.code == company)).scalars().first()
    return str(entity.currency) if entity and entity.currency else None


def _fallback_settlement_value(
    document: Any,
    company: str,
    book: Book,
    amount: Decimal,
    allocation_date: date,
) -> Decimal:
    """Convierte el monto cuando todavía no existen entradas GL de soporte."""
    source_currency = _document_currency_for_settlement(document, company)
    if not source_currency or not book.currency or source_currency == book.currency:
        return amount
    base_currency = getattr(document, "base_currency", None)
    exchange_rate = decimal_or_zero(getattr(document, "exchange_rate", None))
    if base_currency == book.currency and exchange_rate > 0:
        return amount * exchange_rate
    from cacao_accounting.document_flow.currency_resolver import resolve_conversion_rate

    return amount * resolve_conversion_rate(source_currency, book.currency, allocation_date)


def _allocated_carrying_value(
    document: Any,
    account_id: str,
    company: str,
    book: Book,
    amount: Decimal,
    allocation_date: date,
) -> Decimal:
    """Prorratea el saldo histórico real del documento en un libro."""
    net = database.session.execute(
        select(func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0)).where(
            GLEntry.company == company,
            GLEntry.ledger_id == book.id,
            GLEntry.voucher_id == document.id,
            GLEntry.account_id == account_id,
            GLEntry.is_cancelled.is_(False),
            GLEntry.is_reversal.is_(False),
        )
    ).scalar_one()
    carrying_total = abs(decimal_or_zero(net))
    nominal_total = _document_total_for_allocation(document)
    if carrying_total > 0 and nominal_total > 0:
        return carrying_total * amount / nominal_total
    return _fallback_settlement_value(document, company, book, amount, allocation_date)


def _add_settlement_line(
    *,
    journal: ComprobanteContable,
    company: str,
    account_code: str,
    book: Book,
    value: Decimal,
    allocation_date: date,
    memo: str,
    third_type: str | None = None,
    third_code: str | None = None,
) -> None:
    """Agrega una línea funcional dirigida a un libro específico."""
    database.session.add(
        ComprobanteContableDetalle(
            entity=company,
            account=account_code,
            book=book.code,
            date=allocation_date,
            transaction="journal_entry",
            transaction_id=journal.id,
            value=value,
            value_default=value,
            currency_id=book.currency,
            memo=memo,
            voucher_type="journal_entry",
            third_type=third_type,
            third_code=third_code,
        )
    )


def _carrying_net_in_book(document: Any, account_id: str, company: str, ledger_id: str) -> Decimal:
    """Devuelve el saldo firmado del documento en la cuenta del libro."""
    net = database.session.execute(
        select(func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0)).where(
            GLEntry.company == company,
            GLEntry.ledger_id == ledger_id,
            GLEntry.voucher_id == document.id,
            GLEntry.account_id == account_id,
            GLEntry.is_cancelled.is_(False),
            GLEntry.is_reversal.is_(False),
        )
    ).scalar_one()
    return decimal_or_zero(net)


def _settlement_accounts(
    *,
    party_account: Any,
    advance_account: Any,
    party_value: Decimal,
    advance_value: Decimal,
    party_net: Decimal,
    is_purchase: bool,
    is_credit_note: bool,
) -> tuple[Any, Decimal, Any, Decimal]:
    """Determina qué cuenta queda al debe para compensar el saldo del documento."""
    if party_net < 0:
        party_debit = True
    elif party_net > 0:
        party_debit = False
    else:
        party_debit = (not is_purchase) if is_credit_note else is_purchase
    if party_debit:
        return party_account, party_value, advance_account, advance_value
    return advance_account, advance_value, party_account, party_value


def _create_advance_settlement_lines(
    *,
    company: str,
    journal: ComprobanteContable,
    party_account_id: str,
    advance_account_id: str,
    is_purchase: bool,
    is_credit_note: bool = False,
    payment: PaymentEntry,
    invoice: SalesInvoice | PurchaseInvoice,
    amount: Decimal,
    payment_amount: Decimal,
    allocation_date: date,
    books: list[Book],
    exchange_gain_account_id: str | None,
    exchange_loss_account_id: str | None,
) -> None:
    """Crea el neteo por libro y reconoce la diferencia cambiaria realizada."""
    accounts = {
        account.id: account
        for account in database.session.execute(
            select(Accounts).where(
                Accounts.entity == company,
                Accounts.id.in_(
                    [
                        party_account_id,
                        advance_account_id,
                        exchange_gain_account_id,
                        exchange_loss_account_id,
                    ]
                ),
            )
        ).scalars()
    }
    party_account = accounts.get(party_account_id)
    advance_account = accounts.get(advance_account_id)
    if not party_account or not advance_account:
        raise _document_flow_error(_("Las cuentas de anticipo y del tercero no son válidas para la compañía."))

    from cacao_accounting.currency_precision import quantize_currency_amount

    party_type = "supplier" if is_purchase else "customer"
    party_id = (getattr(invoice, "supplier_id", None) if is_purchase else getattr(invoice, "customer_id", None)) or getattr(
        payment, "party_id", None
    )
    for book in books:
        party_value = quantize_currency_amount(
            _allocated_carrying_value(invoice, party_account_id, company, book, amount, allocation_date), book.currency
        )
        advance_value = quantize_currency_amount(
            _allocated_carrying_value(payment, advance_account_id, company, book, payment_amount, allocation_date),
            book.currency,
        )
        party_net = _carrying_net_in_book(invoice, party_account_id, company, book.id)
        debit_account, debit_value, credit_account, credit_value = _settlement_accounts(
            party_account=party_account,
            advance_account=advance_account,
            party_value=party_value,
            advance_value=advance_value,
            party_net=party_net,
            is_purchase=is_purchase,
            is_credit_note=is_credit_note,
        )
        _add_settlement_line(
            journal=journal,
            company=company,
            account_code=debit_account.code,
            book=book,
            value=debit_value,
            allocation_date=allocation_date,
            memo="Neteo de anticipo",
            third_type=party_type,
            third_code=party_id,
        )
        _add_settlement_line(
            journal=journal,
            company=company,
            account_code=credit_account.code,
            book=book,
            value=-credit_value,
            allocation_date=allocation_date,
            memo="Neteo de anticipo",
            third_type=party_type,
            third_code=party_id,
        )
        difference = debit_value - credit_value
        if difference == 0:
            continue
        fx_account_id = exchange_gain_account_id if difference > 0 else exchange_loss_account_id
        fx_account = accounts.get(fx_account_id) if fx_account_id else None
        if not fx_account:
            raise _document_flow_error(_("Falta la cuenta de diferencia cambiaria para netear el anticipo."))
        _add_settlement_line(
            journal=journal,
            company=company,
            account_code=fx_account.code,
            book=book,
            value=-difference,
            allocation_date=allocation_date,
            memo="Diferencia cambiaria realizada en neteo de anticipo",
        )


def _create_payment_target(payload: dict[str, Any], *, commit: bool = True) -> dict[str, Any]:
    """Crea un pago generico desde facturas fuente."""
    company = payload.get("company") or payload.get("company_id")
    from cacao_accounting.decorators import exige_acceso_compania
    from cacao_accounting.document_identifiers import IdentifierConfigurationError, parse_posting_date

    # La autorización del documento origen no concede por sí sola permiso
    # para crear documentos del módulo bancario.
    exige_acceso_compania("cash", company, "crear", allow_unauthenticated=True)
    try:
        posting_date = parse_posting_date(payload.get("posting_date"))
    except IdentifierConfigurationError as exc:
        raise _document_flow_error(str(exc), 400) from exc
    bank_account = _load_payment_target_bank_account(company, payload.get("bank_account_id"))
    selected_lines = payload.get("lines") or []
    sources = [
        {
            "source_type": str(line.get("source_document_type") or line.get("source_type") or ""),
            "source_id": str(line.get("source_document_id") or line.get("source_id") or ""),
        }
        for line in selected_lines
    ]
    if any(source["source_type"] in {"purchase_order", "sales_order"} for source in sources) and not payload.get(
        "advance_mode"
    ):
        raise _document_flow_error(_("Las órdenes solo pueden referenciarse en flujo de anticipo."), 409)
    context = {key: value for key, value in payload.items() if key != "lines"}
    prepared = prepare_payment_append_source_lines(context, sources, company=company)
    if prepared["conflicts"] or len(prepared["lines"]) != len(selected_lines):
        raise _document_flow_error(_MSG_FACTURA_ORIGEN_NO_COINCIDE, 409)
    payload = {**prepared["header"], **payload}
    payment = _build_payment_target_payment(company, posting_date, payload)
    assign_payment_identifier(payment, bank_account, posting_date, payload)
    total = _apply_payment_target_lines(payment, company, payload, prepared["lines"])
    update_payment_amounts(payment, payment.payment_type, total)
    unallocated_amount = compute_payment_unallocated_amount(payment)
    payment.unallocated_amount = unallocated_amount
    mark_payment_as_advance_if_unallocated(payment, unallocated_amount)
    if commit:
        database.session.commit()
    return _payment_target_result(payment)


def _build_payment_target_payment(company: str | None, posting_date: Any, payload: dict[str, Any]) -> PaymentEntry:
    """Construye el pago destino a partir del payload validado."""
    from cacao_accounting.database import Party

    paid_from_account_id, paid_to_account_id = _resolve_payment_target_gl_accounts(company, payload)
    party_id = payload.get("party_id")
    party = database.session.get(Party, party_id) if party_id else None
    party_name = str(party.fiscal_name or party.name) if party else None
    payment_type = str(payload.get("payment_type") or "receive")
    payment = PaymentEntry(
        company=company,
        docstatus=0,
        posting_date=posting_date,
        payment_type=payment_type,
        party_type=payload.get("party_type"),
        party_id=payload.get("party_id"),
        party_name=party_name,
        mode_of_payment=str(payload.get("mode_of_payment") or "transfer").strip().lower(),
        bank_account_id=payload.get("bank_account_id"),
        currency=payload.get("currency"),
        transaction_currency=payload.get("currency"),
        base_currency=payload.get("base_currency"),
        exchange_rate=(
            quantize_exchange_rate(payload.get("exchange_rate"))
            if payload.get("exchange_rate")
            else payload.get("exchange_rate")
        ),
        paid_from_account_id=paid_from_account_id,
        paid_to_account_id=paid_to_account_id,
        remarks=payload.get("remarks"),
        is_advance=bool(payload.get("advance_mode")),
    )
    database.session.add(payment)
    database.session.flush()
    return payment


def _resolve_payment_target_gl_accounts(company: str | None, payload: dict[str, Any]) -> tuple[str | None, str | None]:
    """Resuelve y valida las cuentas GL de una transferencia interna destino.

    El flujo documental no pasa por el formulario bancario, por lo que debe
    aplicar aquí la misma garantía: cada pata usa la cuenta GL de su cuenta
    bancaria y ambas cuentas pertenecen a la compañía del pago.
    """
    payment_type = str(payload.get("payment_type") or "")
    source_id = payload.get("bank_account_id")
    source_bank = _load_payment_target_bank_account(company, source_id)
    if payment_type != "internal_transfer":
        return None, None

    from cacao_accounting.database import BankAccount

    target_id = payload.get("target_bank_account_id")
    target_bank = database.session.get(BankAccount, target_id) if target_id else None
    if not source_bank or not target_bank:
        raise _document_flow_error(_("La transferencia interna requiere cuentas bancarias válidas."), 409)
    if source_bank.id == target_bank.id:
        raise _document_flow_error(_("La cuenta bancaria de origen y destino deben ser distintas."), 409)
    if company and target_bank.company != company:
        raise _document_flow_error(_("Las cuentas bancarias deben pertenecer a la compañía del pago."), 409)

    source_account_id = payload.get("paid_from_account_id") or source_bank.gl_account_id
    target_account_id = payload.get("paid_to_account_id") or target_bank.gl_account_id
    if not source_account_id or not target_account_id:
        raise _document_flow_error(_("Ambas cuentas bancarias deben tener una cuenta contable configurada."), 409)
    if payload.get("paid_from_account_id") and payload["paid_from_account_id"] != source_bank.gl_account_id:
        raise _document_flow_error(_("La cuenta contable de origen no coincide con la cuenta bancaria."), 409)
    if payload.get("paid_to_account_id") and payload["paid_to_account_id"] != target_bank.gl_account_id:
        raise _document_flow_error(_("La cuenta contable de destino no coincide con la cuenta bancaria."), 409)
    return str(source_account_id), str(target_account_id)


def _load_payment_target_bank_account(company: str | None, bank_account_id: Any) -> Any:
    """Load an optional payment account and verify its company ownership."""
    from cacao_accounting.database import BankAccount

    if not bank_account_id:
        return None
    bank_account = database.session.get(BankAccount, bank_account_id)
    if not bank_account or not company or bank_account.company != company:
        raise _document_flow_error(_("La cuenta bancaria debe pertenecer a la compañía del pago."), 409)
    return bank_account


def assign_payment_identifier(
    payment: PaymentEntry,
    bank_account: Any,
    posting_date: Any,
    payload: dict[str, Any],
) -> None:
    """Asigna el identificador fisico al pago destino."""
    from cacao_accounting.document_identifiers import assign_document_identifier

    assign_document_identifier(
        document=payment,
        entity_type="payment_entry",
        posting_date_raw=posting_date,
        naming_series_id=payload.get("naming_series_id") or (bank_account.default_naming_series_id if bank_account else None),
        external_counter_id=payload.get("external_counter_id")
        or (bank_account.default_external_counter_id if bank_account else None),
        external_number=payload.get("external_number"),
        external_context={"bank_account_id": payment.bank_account_id},
    )


def _apply_payment_target_lines(
    payment: PaymentEntry, company: str | None, payload: dict[str, Any], projected: list[dict[str, Any]]
) -> Decimal:
    """Aplica las lineas de conciliacion al pago destino y devuelve el total."""
    total = Decimal("0")
    processed_reference_keys: set[tuple[str, str]] = set()
    projected_balances = {
        (str(line["flow_source_type"]), str(line["reference_id"])): decimal_or_zero(line["pending_amount"])
        for line in projected
    }
    for selected in payload.get("lines") or []:
        total += _apply_payment_target_line(payment, company, selected, processed_reference_keys, projected_balances)
    return total


def _load_payment_target_invoice(payment: PaymentEntry, company: str | None, reference_type: str, reference_id: str) -> Any:
    """Carga y valida la factura origen de una línea de conciliación."""
    model = _get_model_by_type().get(reference_type)
    if model is None:
        raise _document_flow_error(_MSG_TIPO_REFERENCIA_INVALIDO, 400)
    invoice = database.session.get(model, reference_id, with_for_update=True)
    if not invoice:
        raise _document_flow_error(_("Factura origen no encontrada."), 404)
    if company and getattr(invoice, "company", None) and getattr(invoice, "company") != company:
        raise _document_flow_error(_("No se pueden mezclar companias incompatibles."), 409)
    if getattr(invoice, "docstatus", 0) != 1:
        raise _document_flow_error(_("La factura origen debe estar aprobada."), 409)
    expected_party_type, expected_party_id = _payment_reference_party(invoice, reference_type)
    if payment.party_type != expected_party_type or payment.party_id != expected_party_id:
        raise _document_flow_error(_MSG_FACTURA_ORIGEN_NO_COINCIDE, 409)
    if not _payment_type_matches_source(payment.payment_type, reference_type):
        raise _document_flow_error(_("El tipo de pago no corresponde con la factura origen."), 409)
    return invoice


def _payment_target_exchange_rate(payment: PaymentEntry, invoice: Any, selected: dict[str, Any]) -> Decimal:
    """Resuelve la tasa efectiva de una línea y completa la moneda del pago si falta."""
    allocated_currency = str(getattr(payment, "currency", None) or "")
    document_currency = _document_transaction_currency(invoice) or allocated_currency
    if not allocated_currency and document_currency:
        payment.currency = document_currency
        payment.transaction_currency = document_currency
        allocated_currency = document_currency
    if allocated_currency == document_currency:
        return Decimal("1")
    requested_rate = selected.get("payment_exchange_rate") or selected.get("exchange_rate")
    allocation_date = getattr(payment, "posting_date", None) or date.today()
    return _require_available_reconciliation_rate(
        document_currency, allocated_currency, decimal_or_zero(requested_rate), allocation_date
    )


def _apply_payment_target_line(
    payment: PaymentEntry,
    company: str | None,
    selected: dict[str, Any],
    processed_reference_keys: set[tuple[str, str]],
    projected_balances: dict[tuple[str, str], Decimal],
) -> Decimal:
    """Aplica una linea de conciliacion a un pago destino."""
    reference_type = normalize_doctype(str(selected.get("source_document_type") or selected.get("source_type") or ""))
    reference_id = str(selected.get("source_document_id") or selected.get("source_id") or "")
    reference_key = (reference_type, reference_id)
    if reference_key in processed_reference_keys:
        raise _document_flow_error(_("No se puede repetir la misma factura en un solo pago."), 409)
    processed_reference_keys.add(reference_key)

    invoice = _load_payment_target_invoice(payment, company, reference_type, reference_id)

    allocated = decimal_or_zero(selected.get("qty") or selected.get("allocated_amount"))
    _validate_payment_target_allocation(allocated, projected_balances[reference_key])
    effective_rate = _payment_target_exchange_rate(payment, invoice, selected)
    outstanding = payment_reference_outstanding(invoice, reference_type)
    _validate_payment_target_allocation(allocated, outstanding)
    amounts = _calculate_payment_target_reference(payment, invoice, allocated, effective_rate)
    _persist_payment_target_allocation(payment, reference_type, reference_id, invoice, allocated, outstanding, amounts)
    return amounts.payment_amount


def _validate_payment_target_allocation(allocated: Decimal, outstanding: Decimal) -> None:
    """Valida la cantidad a aplicar contra una factura origen."""
    if allocated <= 0:
        raise _document_flow_error(_MSG_MONTO_MAYOR_CERO, 409)
    if allocated > outstanding:
        raise _document_flow_error(_("El monto aplicado excede el saldo pendiente."), 409)


def _calculate_payment_target_reference(
    payment: PaymentEntry, invoice: Any, allocated: Decimal, rate: Decimal
) -> PaymentReferenceAmounts:
    """Delega la valoración monetaria de la referencia al motor de liquidación."""
    from cacao_accounting.accounting_engine.settlement.engine import PaymentReferenceOptions, SettlementEngine

    options = PaymentReferenceOptions(
        document_currency=str(_document_transaction_currency(invoice) or ""),
        payment_currency=str(payment.currency or ""),
        base_currency=str(payment.base_currency or ""),
        document_rate=_document_exchange_rate(invoice),
        payment_rate=_document_exchange_rate(payment),
        cross_rate=rate,
        declared_cross_rate=rate,
    )
    return SettlementEngine().calculate_payment_reference(allocated, Decimal("0"), Decimal("0"), Decimal("0"), options)


def _persist_payment_target_allocation(
    payment: PaymentEntry,
    reference_type: str,
    reference_id: str,
    invoice: Any,
    allocated: Decimal,
    outstanding: Decimal,
    amounts: PaymentReferenceAmounts,
) -> None:
    """Persist the payment reference and document relation for an allocation."""
    document_currency = _document_transaction_currency(invoice) or getattr(payment, "currency", None)
    payment_currency = getattr(payment, "currency", None) or document_currency
    document_rate = _document_exchange_rate(invoice)
    reference = PaymentReference(
        payment_id=payment.id,
        reference_type=_payment_candidate_physical_type(reference_type),
        flow_source_type=reference_type,
        reference_id=reference_id,
        reference_document_no=getattr(invoice, "document_no", None) or reference_id,
        reference_date=_payment_candidate_date(invoice),
        party_type=payment.party_type,
        party_id=payment.party_id,
        company=getattr(payment, "company", None),
        currency=document_currency,
        total_amount=getattr(invoice, "grand_total", None),
        outstanding_amount=outstanding,
        outstanding_amount_after=outstanding - allocated,
        allocated_amount=allocated,
        payment_currency=payment_currency,
        payment_amount=amounts.payment_amount,
        payment_exchange_rate=quantize_exchange_rate(amounts.cross_rate),
        base_allocated_amount=amounts.base.allocated,
        base_payment_amount=amounts.base.payment,
        fx_difference_amount=amounts.base.exchange_difference,
        allocation_date=payment.posting_date,
        exchange_rate=document_rate,
        discount_amount=getattr(payment, "discount_amount", None),
        gain_loss_amount=getattr(payment, "gain_loss_amount", None),
        difference_amount=None,
    )
    database.session.add(reference)
    database.session.flush()
    from cacao_accounting.document_flow.service import create_document_relation

    create_document_relation(
        source_type=reference_type,
        source_id=reference_id,
        source_item_id=None,
        target_type="payment_entry",
        target_id=payment.id,
        target_item_id=reference.id,
        qty=Decimal("1"),
        uom=None,
        rate=allocated,
        amount=allocated,
    )


def update_payment_amounts(payment: PaymentEntry, payment_type: str, amount: Decimal) -> None:
    """Actualiza los importes del documento en moneda transaccional y base."""
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency

    amount = quantize_currency_amount(amount, payment.currency)
    base_currency = payment.base_currency or company_functional_currency(payment.company) or payment.currency
    base_amount = quantize_currency_amount(amount * (decimal_or_zero(payment.exchange_rate) or Decimal("1")), base_currency)
    if payment_type in {"pay", "debit_note", "internal_transfer"}:
        payment.paid_amount = amount
        payment.base_paid_amount = base_amount
    if payment_type in {"receive", "credit_note", "internal_transfer"}:
        payment.received_amount = amount
        payment.base_received_amount = base_amount


def _payment_target_result(payment: PaymentEntry) -> dict[str, Any]:
    """Construye la respuesta final del pago destino."""
    return {"target_type": "payment_entry", "target_id": payment.id, "document_no": payment.document_no, "lines": []}


def validate_payment_header(
    *,
    payment_type: str,
    company: str | None,
    bank_account_id: str | None,
    posting_date_raw: str | None,
    amount: Decimal,
    party_type: str | None,
    party_id: str | None,
    mode_of_payment: str,
    currency: str | None,
    target_bank_account_id: str | None = None,
    allow_zero_amount: bool = False,
) -> None:
    """Validate the required Payment Entry header fields."""
    validate_payment_header_required_fields(
        company=company,
        bank_account_id=bank_account_id,
        mode_of_payment=mode_of_payment,
        posting_date_raw=posting_date_raw,
        amount=amount,
        allow_zero_amount=allow_zero_amount,
    )
    validated_company = cast(str, company)
    validate_payment_currency(currency)
    expected_kind = "cash" if mode_of_payment == "cash" else "bank"
    validate_payment_bank_account(
        company=validated_company,
        bank_account_id=cast(str, bank_account_id),
        currency=cast(str, currency),
        account_kind=expected_kind,
    )
    validate_payment_target_bank_account(
        company=validated_company,
        bank_account_id=bank_account_id or "",
        payment_type=payment_type,
        target_bank_account_id=target_bank_account_id,
    )
    validate_payment_party(
        payment_type=payment_type,
        party_type=party_type,
        party_id=party_id,
        company=validated_company,
    )


def validate_payment_header_required_fields(
    *,
    company: str | None,
    bank_account_id: str | None,
    mode_of_payment: str,
    posting_date_raw: str | None,
    amount: Decimal,
    allow_zero_amount: bool = False,
) -> None:
    """Validate the required payment header fields that are independent."""
    if not company:
        raise ValueError(_("La compañía es obligatoria."))
    if mode_of_payment not in {"cash", "check", "transfer"}:
        raise ValueError(_("La forma de pago no es válida."))
    if not bank_account_id:
        raise ValueError(_("La cuenta es obligatoria."))
    if not posting_date_raw:
        raise ValueError(_("La fecha del pago es obligatoria."))
    if amount < 0 or (amount == 0 and not allow_zero_amount):
        raise ValueError(_("El monto del pago debe ser mayor que cero."))


def validate_payment_currency(currency: str | None) -> None:
    """Require an explicitly selected active payment currency."""
    if not currency:
        raise ValueError(_("La moneda del pago es obligatoria."))
    currency_record = database.session.execute(database.select(Currency).filter_by(code=currency)).scalar_one_or_none()
    if not currency_record or not currency_record.active:
        raise ValueError(_("La moneda seleccionada no existe o está inactiva."))


def validate_payment_bank_account(*, company: str, bank_account_id: str, currency: str, account_kind: str = "bank") -> None:
    """Validate the selected bank/cash account and its GL account against the payment context."""
    bank_account = database.session.get(BankAccount, bank_account_id)
    if not bank_account:
        raise ValueError(_("La cuenta seleccionada no existe."))
    if bank_account.company != company:
        raise ValueError(_("La cuenta seleccionada no pertenece a la misma compañía del pago."))
    if not bank_account.is_active:
        raise ValueError(_("La cuenta seleccionada está inactiva."))
    kind = (getattr(bank_account, "account_kind", None) or "bank").strip().lower()
    if kind != account_kind:
        raise ValueError(_("El tipo de cuenta seleccionada no corresponde al modo de pago."))
    if not bank_account.currency or bank_account.currency != currency:
        raise ValueError(_("La moneda de la cuenta seleccionada debe coincidir con la moneda del pago."))
    expected_gl_type = "cash" if kind == "cash" else "bank"
    account = database.session.get(Accounts, bank_account.gl_account_id) if bank_account.gl_account_id else None
    if (
        account is None
        or account.entity != company
        or account.account_type != expected_gl_type
        or not account.active
        or not account.enabled
        or account.group
        or (account.currency is not None and account.currency != currency)
    ):
        raise ValueError(_("La cuenta seleccionada debe tener una cuenta GL activa y en la moneda del pago."))


def validate_payment_target_bank_account(
    *, company: str, bank_account_id: str, payment_type: str, target_bank_account_id: str | None
) -> None:
    """Validate that the target bank account is active and belongs to the company."""
    if not target_bank_account_id:
        return
    target_bank_account = database.session.get(BankAccount, target_bank_account_id)
    if not target_bank_account:
        raise ValueError(_("La cuenta bancaria destino no existe."))
    if target_bank_account.company != company:
        raise ValueError(_("La cuenta bancaria destino no pertenece a la misma compañía del pago."))
    if not target_bank_account.is_active:
        raise ValueError(_("La cuenta bancaria destino está inactiva."))
    target_kind = (getattr(target_bank_account, "account_kind", None) or "bank").strip().lower()
    if target_kind != "bank":
        raise ValueError(_("La cuenta destino debe ser una cuenta bancaria."))
    if payment_type == "internal_transfer":
        source_bank_account = database.session.get(BankAccount, bank_account_id)
        if source_bank_account and source_bank_account.id == target_bank_account.id:
            raise ValueError(_("La cuenta bancaria de origen y destino deben ser distintas."))
        if not target_bank_account.currency:
            raise ValueError(_("La cuenta bancaria destino no tiene moneda configurada."))


def validate_payment_party(
    *, payment_type: str, party_type: str | None, party_id: str | None, company: str | None = None
) -> None:
    """Validate party role, activity, and company authorization for a payment."""
    if payment_type in ("pay", "receive") and (not party_type or not party_id):
        raise ValueError(_("El tercero es obligatorio para pagos y cobros."))
    if party_id and party_type not in ("supplier", "customer"):
        raise ValueError(_("El tipo de tercero del pago no es válido."))
    if not party_id:
        return
    party = database.session.get(Party, party_id)
    role_is_valid = bool(party and party_type and (party.is_supplier if party_type == "supplier" else party.is_customer))
    if not party or not party.is_active or not role_is_valid:
        raise ValueError(_("El tercero seleccionado no está activo o no tiene el rol indicado."))
    company_party = database.session.execute(
        database.select(CompanyParty).filter_by(company=company, party_id=party_id, is_active=True)
    ).scalar_one_or_none()
    if company_party is None:
        raise ValueError(_("El tercero no está habilitado para la compañía del pago."))
