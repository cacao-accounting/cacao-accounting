# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio de comprobantes contables manuales."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Sequence, cast

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from cacao_accounting.contabilidad.journal_repository import (
    add_journal,
    get_journal,
    list_journal_lines,
    replace_journal_lines,
)
from cacao_accounting.contabilidad.journal_constants import JOURNAL_REVERSAL_RETRY_PREFIX
from cacao_accounting.contabilidad.posting import (
    PostingError,
    _journal_line_book_rate,
    _ledger_exchange_rate,
    _to_company_currency,
    cancel_document,
    post_comprobante_contable,
)
from cacao_accounting.contabilidad.posting_service import (
    resolve_rounding_account_id,
    rounding_difference_bound,
)
from cacao_accounting.audit_trail_service import (
    log_cancel,
    log_comment,
    log_create,
    log_reject,
    log_reversal_draft_created,
    log_submit,
    log_update,
)
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    BankAccount,
    Book,
    ComprobanteContable,
    ComprobanteContableDetalle,
    CostCenter,
    Currency,
    DocumentTransition,
    DocumentRelation,
    Entity,
    FiscalYear,
    GLEntry,
    NamingSeries,
    Party,
    Project,
    RecurringJournalApplication,
    RecurringJournalTemplate,
    Unit,
    User,
    database,
)
from cacao_accounting.document_identifiers import IdentifierConfigurationError, assign_document_identifier, parse_posting_date
from cacao_accounting.document_flow import DocumentFlowError, create_document_relation, revert_relations_for_target
from cacao_accounting.document_flow.registry import DOCUMENT_TYPES, normalize_doctype
from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

from cacao_accounting.i18n import _
from cacao_accounting.numbers import coerce_boolean, quantize_exchange_rate

EL_COMPROBANTE_CONTABLE_NO_ESTA_BALANCEADO_POR_L = "El comprobante contable no esta balanceado por libro."
EL_COMPROBANTE_YA_TIENE_UNA_REVERSION_REGISTRADA = "El comprobante ya tiene una reversión registrada."
LA_COMPANIA_NO_TIENE_LIBRO_CONTABLE_ACTIVO = "La compañía no tiene libro contable activo."
LA_REVERSION_DEBE_CONSERVAR_LA_IDENTIDAD_DE_CADA = "La reversión debe conservar la identidad de cada línea de origen."


JOURNAL_ENTITY_TYPE = "journal_entry"
JOURNAL_TRANSACTION_TYPE = "journal_entry"
JOURNAL_STATUS_DRAFT = "draft"
JOURNAL_STATUS_REJECTED = "rejected"
JOURNAL_STATUS_SUBMITTED = "submitted"
JOURNAL_STATUS_CANCELLED = "cancelled"
JOURNAL_DUPLICABLE_STATUSES = {JOURNAL_STATUS_DRAFT, JOURNAL_STATUS_REJECTED, JOURNAL_STATUS_SUBMITTED}
JOURNAL_REVERSAL_RETRY_LIMIT = 99_999
JOURNAL_ROUNDING_LINE_MARKER = "__cacao_rounding__"
AR_AP_ACCOUNT_TYPES = {"receivable", "payable", "customer_advance", "supplier_advance"}
CUSTOMER_AR_AP_ACCOUNT_TYPES = {"receivable", "customer_advance"}

EL_COMPROBANTE_INDICADO_NO_EXISTE = "El comprobante indicado no existe."


class JournalValidationError(ValueError):
    """Error validado en la captura de comprobantes manuales."""


@dataclass(frozen=True)
class JournalLineInput:
    """Linea normalizada de comprobante contable manual."""

    order: int
    book: str | None
    account: str
    cost_center: str | None
    party_type: str | None
    party: str | None
    debit: Decimal
    credit: Decimal
    unit: str | None
    project: str | None
    currency: str | None
    exchange_rate: Decimal | None
    reference_type: str | None
    reference_name: str | None
    reference_open_item_id: str | None
    reference_exchange_rate: Decimal | None
    reference1: str | None
    reference2: str | None
    remarks: str | None
    is_advance: bool
    bank_account_id: str | None
    economic_line_id: str | None = None


@dataclass(frozen=True)
class JournalDraftInput:
    """Datos normalizados de cabecera y lineas de un comprobante."""

    company: str
    posting_date: date
    books: list[str] | None
    naming_series_id: str | None
    reference: str | None
    memo: str | None
    transaction_currency: str | None
    base_currency: str | None
    exchange_rate: Decimal | None
    is_closing: bool
    is_fiscal_year_closing: bool
    fiscal_year_id: str | None
    lines: list[JournalLineInput]


def validate_journal_preview(
    payload: dict[str, Any], user_id: str, *, journal: ComprobanteContable | None = None, allow_closing: bool = False
) -> None:
    """Validate a journal without persisting a draft, numbering or ledger entries."""
    data = _normalize_journal_payload(payload)
    if journal is None:
        if data.is_closing and not allow_closing:
            raise JournalValidationError(_("El comprobante de cierre solo puede crearse desde un flujo autorizado."))
        if data.is_fiscal_year_closing:
            raise JournalValidationError(_("El cierre fiscal solo puede crearse desde el servicio de cierre."))
    else:
        if journal.status != JOURNAL_STATUS_DRAFT:
            raise JournalValidationError(_("Solo se puede editar un comprobante en borrador."))
        if data.is_closing != bool(journal.is_closing) or data.is_fiscal_year_closing != bool(journal.is_fiscal_year_closing):
            raise JournalValidationError(_("Los flags de cierre no pueden cambiarse al editar un borrador."))
        if journal.reversal_of:
            data = _preserve_reversal_line_identities(journal, data)
            _validate_reversal_line_currencies(journal, data)
        data = replace(data, exchange_rate=_journal_edit_exchange_rate(journal, data))
    action = "editar" if journal is not None else "crear"
    data = replace(data, books=_authorized_journal_books(data.company, data.books, user_id, action))
    is_reversal = bool(journal and journal.reversal_of)
    _validate_journal_lines(data, allow_inactive_accounts=is_reversal)
    books = _resolve_journal_books(data)
    data = _apply_journal_rounding(data, books, preserve_existing=is_reversal)
    _validate_balanced_lines(data, books=books, allow_inactive_accounts=is_reversal)
    _validate_line_books(data.company, data.books, data.lines)
    _validate_ar_ap_lines(data.company, data.lines, validate_references=not is_reversal)


def create_journal_draft(
    payload: dict[str, Any],
    user_id: str,
    assign_identifier: bool = True,
    *,
    allow_closing: bool = False,
    allow_fiscal_year_closing: bool = False,
    commit: bool = True,
    source_economic_line_ids: Sequence[str] | None = None,
) -> ComprobanteContable:
    """Crea un comprobante contable manual en borrador.

    ``commit=False`` permite componer el borrador dentro de una transacción
    mayor, de modo que quien lo invoca controle el límite transaccional y sus
    bloqueos. El comportamiento predeterminado sigue confirmando el borrador.
    ``source_economic_line_ids`` solo lo usa el servicio interno de reversión
    para conservar la relación de cada línea con su origen.
    """
    data = _normalize_journal_payload(payload)
    if source_economic_line_ids is not None:
        if len(source_economic_line_ids) != len(data.lines) or any(not line_id for line_id in source_economic_line_ids):
            raise JournalValidationError(_(LA_REVERSION_DEBE_CONSERVAR_LA_IDENTIDAD_DE_CADA))
        data = replace(
            data,
            lines=[
                replace(line, economic_line_id=str(line_id)) for line, line_id in zip(data.lines, source_economic_line_ids)
            ],
        )
    if data.is_closing and not allow_closing:
        raise JournalValidationError(_("El comprobante de cierre solo puede crearse desde un flujo autorizado."))
    if data.is_fiscal_year_closing and not allow_fiscal_year_closing:
        raise JournalValidationError(_("El cierre fiscal solo puede crearse desde el servicio de cierre."))
    if data.is_fiscal_year_closing and not data.is_closing:
        raise JournalValidationError(_("El cierre fiscal debe marcarse también como comprobante de cierre."))
    data = cast(
        JournalDraftInput,
        replace(
            data,
            books=_authorized_journal_books(data.company, data.books, user_id, "crear"),
        ),
    )
    _validate_journal_lines(data, allow_inactive_accounts=source_economic_line_ids is not None)
    books = _resolve_journal_books(data)
    data = cast(
        JournalDraftInput, _apply_journal_rounding(data, books, preserve_existing=source_economic_line_ids is not None)
    )
    _validate_balanced_lines(data, books=books, allow_inactive_accounts=source_economic_line_ids is not None)
    _validate_line_books(data.company, data.books, data.lines)
    _validate_ar_ap_lines(data.company, data.lines, validate_references=source_economic_line_ids is None)
    primary_book = data.books[0] if data.books else None
    journal = ComprobanteContable(
        entity=data.company,
        book=primary_book,
        user_id=user_id,
        date=data.posting_date,
        reference=data.reference,
        memo=data.memo,
        status=JOURNAL_STATUS_DRAFT,
        voucher_type=JOURNAL_TRANSACTION_TYPE,
        naming_series_id=data.naming_series_id,
        book_codes=_serialize_book_codes(data.books),
        transaction_currency=data.transaction_currency,
        base_currency=data.base_currency,
        exchange_rate=data.exchange_rate,
        is_closing=data.is_closing,
        is_fiscal_year_closing=data.is_fiscal_year_closing,
        fiscal_year_id=data.fiscal_year_id,
    )
    lines = [_line_model(data.company, data.posting_date, data.transaction_currency, line) for line in data.lines]
    journal = add_journal(journal, lines, commit=commit)
    if assign_identifier:
        _assign_identifier_if_needed(journal, data.naming_series_id)
    log_create(journal)
    if commit:
        database.session.commit()
    else:
        database.session.flush()
    return journal


def _validate_fiscal_year_closing(journal: ComprobanteContable) -> FiscalYear | None:
    """Valida los requisitos para el cierre de año fiscal."""
    if not journal.is_fiscal_year_closing:
        return None
    if not journal.fiscal_year_id:
        raise JournalValidationError(_("El cierre fiscal debe indicar un año fiscal."))
    fiscal_year = database.session.get(FiscalYear, journal.fiscal_year_id, with_for_update=True)
    if not fiscal_year or fiscal_year.entity != journal.entity or not fiscal_year.is_closed:
        raise JournalValidationError(_("El año fiscal del cierre no es válido o no está cerrado administrativamente."))
    if fiscal_year.financial_closed and fiscal_year.closing_voucher_id != journal.id:
        raise JournalValidationError(_("El año fiscal ya tiene un cierre contable."))
    from cacao_accounting.contabilidad.fiscal_year_closing import _cross_year_reversal_pairs

    reversal_pairs = _cross_year_reversal_pairs(journal.entity, fiscal_year)
    if reversal_pairs:
        details = ", ".join(f"{original} → {reversal}" for original, reversal in reversal_pairs)
        raise JournalValidationError(
            _("No se puede cerrar el año fiscal: existen reversas publicadas posteriormente (%(details)s).")
            % {"details": details}
        )
    return fiscal_year


def _lock_reversal_origin_fiscal_year(journal: ComprobanteContable) -> None:
    """Serialize reversals against approval of a fiscal-year close."""
    if not journal.reversal_of:
        return

    source = database.session.execute(
        select(ComprobanteContable)
        .where(ComprobanteContable.id == journal.reversal_of)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if source is None:
        return

    fiscal_year_id = source.fiscal_year_id
    if not fiscal_year_id:
        fiscal_year_id = database.session.execute(
            select(GLEntry.fiscal_year_id).where(GLEntry.voucher_id == source.id, GLEntry.fiscal_year_id.is_not(None)).limit(1)
        ).scalar_one_or_none()
    if fiscal_year_id:
        database.session.execute(
            select(FiscalYear.id)
            .where(FiscalYear.id == fiscal_year_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()


def _post_and_sync_journal(journal: ComprobanteContable, commit: bool) -> list[Any]:
    """Realiza la contabilización y sincronización del comprobante contable."""
    try:
        entries = post_comprobante_contable(journal)  # type: ignore[misc]
        from cacao_accounting.contabilidad.arap_ledger_service import post_journal_ar_ap

        post_journal_ar_ap(journal, entries)
        from cacao_accounting.contabilidad.posting_service import _validate_arap_gl_transition

        _validate_arap_gl_transition(journal)
        sync_journal_document_relations(journal)
        return entries
    except ValueError as exc:
        if commit:
            database.session.rollback()
        raise JournalValidationError(str(exc)) from exc


def _process_recurrent_application(journal: ComprobanteContable, commit: bool) -> None:
    """Procesa y actualiza la aplicación recurrente del comprobante."""
    if not journal.recurrent_application_id:
        return
    application = database.session.get(RecurringJournalApplication, journal.recurrent_application_id, with_for_update=True)
    if not application or application.journal_id != journal.id:
        if commit:
            database.session.rollback()
        raise JournalValidationError(_("La aplicación recurrente del comprobante no es válida."))
    application.status = "applied"
    template = database.session.get(RecurringJournalTemplate, application.template_id)
    if template:
        template.last_applied_date = application.application_date
        if application.application_date >= template.end_date:
            template.is_completed = True
            template.status = "completed"
            template.docstatus = 3
        database.session.add(template)
    database.session.add(application)


def submit_journal(journal_id: str, commit: bool = True, user_id: str | None = None) -> list[Any]:
    """Contabiliza un comprobante en borrador o tras su aprobación independiente."""
    journal = get_journal(journal_id)
    if journal is None:
        raise JournalValidationError(EL_COMPROBANTE_INDICADO_NO_EXISTE)

    from cacao_accounting.internal_control_service import audit_actor, current_audit_actor

    actor_id = user_id or current_audit_actor()[0]
    from cacao_accounting.approval_engine import PENDING_APPROVAL_STATUS, assert_execution_authorized, execution_actor

    approved_pending_submission = journal.status == PENDING_APPROVAL_STATUS and execution_actor(str(journal.id)) == str(
        actor_id
    )
    if journal.status != JOURNAL_STATUS_DRAFT and not approved_pending_submission:
        raise JournalValidationError(_("Solo se puede contabilizar un comprobante en borrador."))

    assert_execution_authorized(journal, actor_id=actor_id)
    if not actor_id:
        raise JournalValidationError(_("El comprobante requiere un usuario autorizado para contabilizarse."))
    _validate_journal_book_access(
        journal.entity,
        _selected_books_for_journal(journal),
        str(actor_id),
        "autorizar",
    )

    actor = database.session.get(User, actor_id)
    actor_name = str((actor.name or actor.user) if actor else actor_id)
    from cacao_accounting.contabilidad.arap_ledger_service import lock_journal_open_item_references

    lock_journal_open_item_references(journal)
    with audit_actor(str(actor_id), actor_name):
        _lock_reversal_origin_fiscal_year(journal)
        fiscal_year = _validate_fiscal_year_closing(journal)

        if not journal.document_no:
            _assign_identifier_if_needed(journal, journal.naming_series_id)

        entries = _post_and_sync_journal(journal, commit)
        journal.status = JOURNAL_STATUS_SUBMITTED

        # Hook para cierre de año fiscal
        if fiscal_year is not None:
            fiscal_year.financial_closed = True
            fiscal_year.closing_voucher_id = journal.id
            database.session.add(fiscal_year)

        _process_recurrent_application(journal, commit)

        database.session.add(journal)
        log_submit(journal)

        # QR Validation support
        from cacao_accounting.printing.validation import ValidationService

        ValidationService().update_validation_from_document(journal)
        if commit:
            database.session.commit()
        else:
            database.session.flush()
        return entries


def reject_journal_draft(journal_id: str, user_id: str | None = None) -> ComprobanteContable:
    """Marca un comprobante manual en borrador como rechazado sin afectar ledger."""
    journal = get_journal(journal_id)
    if journal is None:
        raise JournalValidationError(EL_COMPROBANTE_INDICADO_NO_EXISTE)
    if journal.status != JOURNAL_STATUS_DRAFT:
        raise JournalValidationError(_("Solo se puede rechazar un comprobante en borrador."))
    journal.status = JOURNAL_STATUS_REJECTED
    if user_id:
        journal.modified_by = user_id
    database.session.add(journal)
    log_reject(journal)
    database.session.commit()
    return journal


def _reopen_fiscal_year_for_cancelled_journal(journal: ComprobanteContable) -> None:
    """Reopen the fiscal year closed by this journal, if any."""
    if not (journal.is_fiscal_year_closing and journal.fiscal_year_id):
        return
    fiscal_year = database.session.get(FiscalYear, journal.fiscal_year_id)
    if fiscal_year:
        fiscal_year.financial_closed = False
        fiscal_year.closing_voucher_id = None
        database.session.add(fiscal_year)


def _reverse_recurring_application(journal: ComprobanteContable) -> None:
    """Mark the recurring application reversed and roll back the template cursor."""
    if not journal.recurrent_application_id:
        return
    application = database.session.get(RecurringJournalApplication, journal.recurrent_application_id, with_for_update=True)
    if not application or application.journal_id != journal.id:
        return
    application.status = "reversed"
    database.session.add(application)
    template = database.session.get(RecurringJournalTemplate, application.template_id)
    if not template or template.last_applied_date != application.application_date:
        return
    latest_date = database.session.execute(
        select(RecurringJournalApplication.application_date)
        .where(
            RecurringJournalApplication.template_id == template.id,
            RecurringJournalApplication.status == "applied",
        )
        .order_by(RecurringJournalApplication.application_date.desc())
        .limit(1)
    ).scalar_one_or_none()
    template.last_applied_date = latest_date
    if template.status == "completed":
        template.is_completed = False
        template.status = "approved"
        template.docstatus = 1
    database.session.add(template)


def cancel_submitted_journal(
    journal_id: str,
    user_id: str | None = None,
    reason: str | None = None,
    cancellation_date: date | str | None = None,
    requested_at: Any = None,
    commit: bool = True,
) -> list[Any]:
    """Anula un comprobante contabilizado mediante reversa GL append-only."""
    journal = get_journal(journal_id)
    if journal is None:
        raise JournalValidationError(EL_COMPROBANTE_INDICADO_NO_EXISTE)
    if journal.status != JOURNAL_STATUS_SUBMITTED:
        raise JournalValidationError(_("Solo se puede anular un comprobante contabilizado."))
    from cacao_accounting.contabilidad.exchange_revaluation_service import EXCHANGE_REVALUATION_ENTITY_TYPE

    if str(getattr(journal, "voucher_type", "") or "") == EXCHANGE_REVALUATION_ENTITY_TYPE:
        raise JournalValidationError(_("La revaluación cambiaria se anula desde su flujo dedicado."))
    # Manual journal posting predates DocBase transitions and may leave this
    # flag at draft; cancel_document requires the approved state as a guard.
    journal.docstatus = 1
    try:
        entries = cancel_document(
            journal,
            reason=reason,
            actor_user_id=user_id,
            cancellation_date=cancellation_date,
            requested_at=requested_at,
        )  # type: ignore[misc]
        revert_relations_for_target(JOURNAL_TRANSACTION_TYPE, journal.id, reason="journal_cancelled")
    except (PostingError, IdentifierConfigurationError, DocumentFlowError) as exc:
        database.session.rollback()
        raise JournalValidationError(str(exc)) from exc
    journal.docstatus = 2
    journal.status = JOURNAL_STATUS_CANCELLED
    if user_id:
        journal.modified_by = user_id

    _reopen_fiscal_year_for_cancelled_journal(journal)
    _reverse_recurring_application(journal)

    database.session.add(journal)
    log_cancel(journal)
    # QR Validation support
    from cacao_accounting.printing.validation import ValidationService

    ValidationService().update_validation_from_document(journal)

    if commit:
        database.session.commit()
    else:
        database.session.flush()
    return entries


def sync_journal_document_relations(journal: ComprobanteContable) -> int:
    """Crea relaciones de documentos operativos hacia un comprobante manual."""
    created = 0
    for line in list_journal_lines(journal.id):
        source_type_raw = getattr(line, "internal_reference", None)
        source_id = getattr(line, "internal_reference_id", None)
        if not source_type_raw or not source_id:
            continue
        source_type = normalize_doctype(str(source_type_raw))
        if source_type not in DOCUMENT_TYPES:
            continue
        existing = database.session.execute(
            select(DocumentRelation).filter_by(
                source_type=source_type,
                source_id=str(source_id),
                source_item_id=None,
                target_type=JOURNAL_TRANSACTION_TYPE,
                target_id=journal.id,
                target_item_id=line.id,
                relation_type="accounting",
            )
        ).scalar_one_or_none()
        if existing:
            continue
        create_document_relation(
            source_type=source_type,
            source_id=str(source_id),
            source_item_id=None,
            target_type=JOURNAL_TRANSACTION_TYPE,
            target_id=journal.id,
            target_item_id=line.id,
            qty=Decimal("1"),
            amount=abs(getattr(line, "value", Decimal("0")) or Decimal("0")),
        )
        created += 1
    return created


def duplicate_journal_as_draft(journal_id: str, user_id: str) -> ComprobanteContable:
    """Duplica un comprobante existente creando uno nuevo en borrador."""
    source = get_journal(journal_id)
    if source is None:
        raise JournalValidationError(EL_COMPROBANTE_INDICADO_NO_EXISTE)
    if source.status not in JOURNAL_DUPLICABLE_STATUSES:
        raise JournalValidationError(_("Solo se puede duplicar un comprobante en borrador, rechazado o contabilizado."))

    payload = serialize_journal_for_form(source)
    payload["reference"] = source.document_no or source.id
    payload["memo"] = f"Duplicado de {source.document_no or source.id}"
    duplicated = create_journal_draft(payload, user_id=user_id, assign_identifier=False)
    duplicated.status = JOURNAL_STATUS_DRAFT
    duplicated.document_no = None
    duplicated.serie = None
    database.session.add(duplicated)
    log_comment(duplicated, f"Duplicado desde comprobante {source.document_no or source.id}.")
    database.session.commit()
    return duplicated


def duplicate_journal_as_reversal_draft(
    journal_id: str,
    user_id: str,
    reversal_date_raw: date | str,
    reason: str | None = None,
) -> ComprobanteContable:
    """Genera borrador de reversión invirtiendo debe/haber del comprobante origen."""
    try:
        _reserve_sqlite_reversal_writer()
        return _create_journal_reversal_draft(journal_id, user_id, reversal_date_raw, reason)
    except Exception:
        database.session.rollback()
        raise


def _create_journal_reversal_draft(
    journal_id: str,
    user_id: str,
    reversal_date_raw: date | str,
    reason: str | None = None,
) -> ComprobanteContable:
    """Validate and persist a reversal attempt inside the reserved transaction."""
    source = database.session.execute(
        select(ComprobanteContable)
        .where(ComprobanteContable.id == journal_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if source is None:
        raise JournalValidationError(EL_COMPROBANTE_INDICADO_NO_EXISTE)
    if source.status != JOURNAL_STATUS_SUBMITTED:
        raise JournalValidationError(_("Solo se puede revertir un comprobante contabilizado."))
    transitions = _journal_reversal_transitions(source.id)
    if _journal_reversal_transition_exists(source.id, transitions):
        raise JournalValidationError(_(EL_COMPROBANTE_YA_TIENE_UNA_REVERSION_REGISTRADA))
    active_reversal = database.session.execute(
        select(ComprobanteContable.id).where(
            ComprobanteContable.reversal_of == source.id,
            ComprobanteContable.status.in_((JOURNAL_STATUS_DRAFT, JOURNAL_STATUS_SUBMITTED)),
        )
    ).scalar_one_or_none()
    if active_reversal is not None:
        raise JournalValidationError(_(EL_COMPROBANTE_YA_TIENE_UNA_REVERSION_REGISTRADA))
    transition_type = _next_journal_reversal_transition_type(transitions)
    normalized_reason = (reason or "").strip()
    if not normalized_reason:
        raise JournalValidationError(_("Debe indicar el motivo de la reversión."))

    reversal_date = parse_posting_date(reversal_date_raw)
    source_period = _accounting_period_for_date(source.entity, source.date)
    reversal_period = _accounting_period_for_date(source.entity, reversal_date)
    # NOTA: La validación de periodo distinto es INTENCIONAL y CORRECTA (NO es un issue).
    # R2R-04 (ISSUE #174) fue verificado como FALSO POSITIVO por auditoría independiente.
    # Según IAS/IFRS, las reversiones se registran en periodo distinto al origen.
    # Para corregir en el mismo periodo, usar cancel_submitted_journal (ver R2R-03 / ISSUE #128).
    if source_period.id == reversal_period.id:
        raise JournalValidationError(_("La reversión debe registrarse en un periodo contable distinto al comprobante origen."))
    if bool(reversal_period.is_closed) or not bool(reversal_period.enabled):
        raise JournalValidationError(_("No puede crear una reversión en un periodo contable cerrado o deshabilitado."))
    if source.is_fiscal_year_closing:
        raise JournalValidationError(_("El cierre fiscal debe revertirse desde el flujo de cierre fiscal."))
    source_lines = list_journal_lines(source.id)
    payload = serialize_journal_for_form(source, lines=source_lines)
    payload["posting_date"] = reversal_date.isoformat()
    payload["reference"] = source.document_no or source.id
    payload["memo"] = f"Reversión de {source.document_no or source.id}"
    payload["is_closing"] = False
    payload["is_fiscal_year_closing"] = False
    payload["fiscal_year_id"] = None
    payload["reversal_of"] = source.id
    payload["lines"] = _reversed_payload_lines(payload.get("lines", []))

    try:
        reversed_draft = create_journal_draft(
            payload,
            user_id=user_id,
            assign_identifier=False,
            commit=False,
            source_economic_line_ids=[str(line.economic_line_id or line.id) for line in source_lines],
        )
        reversed_draft.status = JOURNAL_STATUS_DRAFT
        reversed_draft.reversal_of = source.id
        _assign_identifier_if_needed(reversed_draft, source.naming_series_id or reversed_draft.naming_series_id)
        database.session.add(reversed_draft)
        database.session.flush()
        database.session.add(
            DocumentTransition(
                source_type=JOURNAL_TRANSACTION_TYPE,
                source_id=source.id,
                target_type=JOURNAL_TRANSACTION_TYPE,
                target_id=reversed_draft.id,
                transition_type=transition_type,
                company=source.entity,
                posting_date=reversal_date,
                accounting_period_id=reversal_period.id,
                actor_user_id=user_id,
                reason=normalized_reason,
            )
        )
        log_reversal_draft_created(reversed_draft)
        database.session.commit()
    except DBAPIError as exc:
        database.session.rollback()
        if _journal_reversal_transition_exists(source.id):
            raise JournalValidationError(_(EL_COMPROBANTE_YA_TIENE_UNA_REVERSION_REGISTRADA)) from exc
        raise
    except Exception:
        database.session.rollback()
        raise
    return reversed_draft


def _reserve_sqlite_reversal_writer() -> None:
    """Reserve SQLite's writer before reading source reversal attempts."""
    if database.engine.dialect.name != "sqlite":
        return
    connection = database.session.connection()
    raw_connection = connection.connection.driver_connection
    if raw_connection is not None and not raw_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def _journal_reversal_transitions(source_id: str) -> list[DocumentTransition]:
    """Return immutable reversal attempts recorded for a source journal."""
    transitions = database.session.execute(
        select(DocumentTransition)
        .where(
            DocumentTransition.source_type == JOURNAL_TRANSACTION_TYPE,
            DocumentTransition.source_id == source_id,
        )
        .with_for_update()
    ).scalars()
    return [row for row in transitions if _is_journal_reversal_transition_type(row.transition_type)]


def _is_journal_reversal_transition_type(transition_type: str) -> bool:
    """Identify the original reservation and append-only retry event types."""
    return transition_type == "reversal" or transition_type.startswith(JOURNAL_REVERSAL_RETRY_PREFIX)


def _journal_reversal_transition_exists(source_id: str, transitions: list[DocumentTransition] | None = None) -> bool:
    """Return whether a non-rejected attempt still reserves or reversed its source."""
    for transition in transitions if transitions is not None else _journal_reversal_transitions(source_id):
        if transition.target_type != JOURNAL_TRANSACTION_TYPE or not transition.target_id:
            return True
        target_status = database.session.execute(
            select(ComprobanteContable.status).where(ComprobanteContable.id == transition.target_id)
        ).scalar_one_or_none()
        if target_status != JOURNAL_STATUS_REJECTED:
            return True
    return False


def _next_journal_reversal_transition_type(transitions: list[DocumentTransition]) -> str:
    """Choose a unique append-only transition type for the next retry attempt."""
    if not transitions:
        return "reversal"
    retry_numbers = []
    for transition in transitions:
        if transition.transition_type == "reversal":
            continue
        suffix = transition.transition_type.removeprefix(JOURNAL_REVERSAL_RETRY_PREFIX)
        if not suffix.isdigit() or len(suffix) != 5:
            raise JournalValidationError(_("El historial de reversión del comprobante no es válido."))
        retry_numbers.append(int(suffix))
    next_number = max(retry_numbers, default=0) + 1
    if next_number > JOURNAL_REVERSAL_RETRY_LIMIT:
        raise JournalValidationError(_("El comprobante alcanzó el límite de intentos de reversión."))
    return f"{JOURNAL_REVERSAL_RETRY_PREFIX}{next_number:05d}"


def _journal_edit_exchange_rate(journal: ComprobanteContable, data: JournalDraftInput) -> Decimal | None:
    """Resuelve la tasa efectiva al editar sin confundir una tasa nueva con la obsoleta."""
    basis_changed = journal.transaction_currency != data.transaction_currency or journal.base_currency != data.base_currency
    if basis_changed:
        if data.exchange_rate is None or data.exchange_rate == journal.exchange_rate:
            return None
        return data.exchange_rate
    return data.exchange_rate if data.exchange_rate is not None else journal.exchange_rate


def update_journal_draft(journal_id: str, payload: dict[str, Any], user_id: str) -> ComprobanteContable:
    """Actualiza un comprobante manual en borrador."""
    journal = get_journal(journal_id)
    if journal is None:
        raise JournalValidationError(EL_COMPROBANTE_INDICADO_NO_EXISTE)
    if journal.status != JOURNAL_STATUS_DRAFT:
        raise JournalValidationError(_("Solo se puede editar un comprobante en borrador."))
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(journal)
    except ValueError as exc:
        raise JournalValidationError(str(exc)) from exc

    before = serialize_journal_for_form(journal)
    previous_posting_date = journal.date
    previous_naming_series_id = journal.naming_series_id
    data = _normalize_journal_payload(payload)
    if journal.reversal_of:
        data = _preserve_reversal_line_identities(journal, data)
        _validate_reversal_line_currencies(journal, data)
    if data.is_closing != bool(journal.is_closing) or data.is_fiscal_year_closing != bool(journal.is_fiscal_year_closing):
        raise JournalValidationError(_("Los flags de cierre no pueden cambiarse al editar un borrador."))
    data = replace(
        data,
        books=_authorized_journal_books(data.company, data.books, user_id, "editar"),
    )
    exchange_rate = _journal_edit_exchange_rate(journal, data)
    data = replace(data, exchange_rate=exchange_rate)
    _validate_journal_lines(data, allow_inactive_accounts=bool(journal.reversal_of))
    books = _resolve_journal_books(data)
    data = _apply_journal_rounding(data, books, preserve_existing=bool(journal.reversal_of))
    _validate_balanced_lines(data, books=books, allow_inactive_accounts=bool(journal.reversal_of))
    _validate_line_books(data.company, data.books, data.lines)
    _validate_ar_ap_lines(data.company, data.lines, validate_references=not bool(journal.reversal_of))
    primary_book = data.books[0] if data.books else None

    journal.entity = data.company
    journal.book = primary_book
    journal.book_codes = _serialize_book_codes(data.books)
    journal.date = data.posting_date
    journal.reference = data.reference
    journal.memo = data.memo
    journal.naming_series_id = data.naming_series_id
    journal.transaction_currency = data.transaction_currency
    journal.base_currency = data.base_currency
    journal.exchange_rate = exchange_rate
    journal.is_closing = data.is_closing
    journal.is_fiscal_year_closing = data.is_fiscal_year_closing
    journal.fiscal_year_id = data.fiscal_year_id
    journal.user_id = user_id

    lines = [_line_model(data.company, data.posting_date, data.transaction_currency, line) for line in data.lines]
    journal = replace_journal_lines(journal, lines)
    should_renumber = bool(journal.document_no) and (
        previous_posting_date != data.posting_date or previous_naming_series_id != data.naming_series_id
    )
    if should_renumber:
        journal.document_no = None
        journal.serie = None
    if not journal.document_no:
        _assign_identifier_if_needed(journal, data.naming_series_id)
    after = serialize_journal_for_form(journal)
    log_update(journal, before=before, after=after)
    database.session.commit()
    return journal


def serialize_journal_for_form(
    journal: ComprobanteContable,
    *,
    lines: Sequence[ComprobanteContableDetalle] | None = None,
) -> dict[str, Any]:
    """Convierte un comprobante manual a un payload compatible con el formulario."""
    lines = list(lines) if lines is not None else list_journal_lines(journal.id)
    selected_books = _selected_books_for_journal(journal)
    account_codes = {line.account for line in lines if line.account}
    cost_center_codes = {line.cost_center for line in lines if line.cost_center}
    account_labels, account_types = _account_details_for_company(journal.entity, account_codes)
    cost_center_labels = _cost_center_labels_for_company(journal.entity, cost_center_codes)
    return {
        "company": journal.entity,
        "company_label": journal.entity,
        "posting_date": journal.date.isoformat() if journal.date else None,
        "books": selected_books or [],
        "naming_series_id": journal.naming_series_id,
        "naming_series_label": _naming_series_label(journal.naming_series_id),
        "reference": journal.reference or "",
        "memo": journal.memo or "",
        "transaction_currency": journal.transaction_currency,
        "transaction_currency_label": journal.transaction_currency,
        "exchange_rate": str(journal.exchange_rate) if journal.exchange_rate is not None else "",
        "is_closing": bool(getattr(journal, "is_closing", False)),
        "is_fiscal_year_closing": bool(getattr(journal, "is_fiscal_year_closing", False)),
        "fiscal_year_id": getattr(journal, "fiscal_year_id", None),
        "lines": [_serialize_journal_line(line, account_labels, cost_center_labels, account_types) for line in lines],
    }


def journal_display_document_name(journal: ComprobanteContable) -> str:
    """Devuelve el nombre visible del comprobante para listados."""
    if journal.document_no:
        return str(journal.document_no)
    if journal.serie:
        return str(journal.serie)
    memo = str(journal.memo or "")
    if memo.startswith("Reversión de "):
        date_str = journal.date.isoformat() if journal.date else ""
        return f"Borrador de reversión — {date_str}" if date_str else "Borrador de reversión"
    if journal.reference and memo.startswith("Duplicado de "):
        return str(journal.reference)
    return "Borrador sin numerar"


def _naming_series_label(naming_series_id: str | None) -> str:
    if not naming_series_id:
        return ""
    naming_series = database.session.get(NamingSeries, naming_series_id)
    if naming_series is None:
        return ""
    return f"{naming_series.name} ({naming_series.prefix_template})"


def _accounting_period_for_date(company: str, posting_date: date) -> AccountingPeriod:
    period = (
        database.session.execute(
            select(AccountingPeriod)
            .filter(AccountingPeriod.entity == company)
            .where(AccountingPeriod.start <= posting_date)
            .where(AccountingPeriod.end >= posting_date)
            .order_by(AccountingPeriod.start.desc())
        )
        .scalars()
        .first()
    )
    if period is None:
        raise JournalValidationError(_("No existe un periodo contable configurado para la fecha indicada."))
    return period


def parse_journal_form(form_data: Any) -> dict[str, Any]:
    """Convierte datos del formulario HTML en payload de servicio."""
    raw_payload = form_data.get("journal_payload")
    if raw_payload:
        try:
            parsed_payload = json.loads(raw_payload)
        except json.JSONDecodeError as exc:
            raise JournalValidationError(_("El detalle del comprobante no tiene un formato valido.")) from exc
        if not isinstance(parsed_payload, dict):
            raise JournalValidationError(_("El detalle del comprobante no tiene un formato valido."))
        return parsed_payload
    return {
        "company": form_data.get("company"),
        "posting_date": form_data.get("posting_date"),
        "book": form_data.get("book"),
        "books": form_data.getlist("books") if hasattr(form_data, "getlist") else [],
        "naming_series_id": form_data.get("naming_series_id"),
        "reference": form_data.get("reference"),
        "memo": form_data.get("memo"),
        "transaction_currency": form_data.get("transaction_currency"),
        "exchange_rate": form_data.get("exchange_rate"),
        "is_closing": form_data.get("is_closing") in ("true", "True", "1", "on"),
        "is_fiscal_year_closing": form_data.get("is_fiscal_year_closing") in ("true", "True", "1", "on"),
        "fiscal_year_id": form_data.get("fiscal_year_id"),
        "lines": [],
    }


def _normalize_journal_currency_fields(
    payload: dict[str, Any],
    lines_payload: list[Any],
    lines: list[JournalLineInput],
    company: str,
) -> tuple[str | None, str | None, Decimal | None, list[JournalLineInput]]:
    """Normalize header currency, base currency, exchange rate, and line currencies."""
    transaction_currency, lines = _normalize_transaction_currency(_optional_text(payload.get("transaction_currency")), lines)
    company_currency = database.session.execute(database.select(Entity.currency).filter_by(code=company)).scalar_one()
    if transaction_currency is None and company_currency:
        transaction_currency = str(company_currency)
        if not any(line.currency for line in lines):
            lines = _apply_currency_to_lines(lines, transaction_currency)

    explicit_currency = _optional_text(payload.get("transaction_currency")) or any(
        _optional_text(line.get("currency")) for line in lines_payload if isinstance(line, dict)
    )
    if explicit_currency:
        _validate_active_transaction_currency(transaction_currency)
    base_currency = _optional_text(payload.get("base_currency")) or str(company_currency or "") or None
    if _optional_text(payload.get("base_currency")):
        _validate_active_transaction_currency(base_currency)
    exchange_rate = _optional_decimal(payload.get("exchange_rate"))
    if exchange_rate is not None and exchange_rate <= 0:
        raise JournalValidationError(_("El tipo de cambio debe ser mayor que cero."))
    if exchange_rate is not None:
        # Se persiste en una columna de escala 9: se cuantiza en la frontera.
        exchange_rate = quantize_exchange_rate(exchange_rate)
    return transaction_currency, base_currency, exchange_rate, lines


def _normalize_journal_payload(payload: dict[str, Any]) -> JournalDraftInput:
    company = _required_text(payload.get("company"), "La compañia es obligatoria.")
    _validate_active_company(company)
    posting_date = _parse_date(payload.get("posting_date"))
    lines_payload = payload.get("lines") or []
    if not isinstance(lines_payload, list):
        raise JournalValidationError(_("Las lineas del comprobante no tienen un formato valido."))
    lines = [_normalize_line(line, index + 1) for index, line in enumerate(lines_payload)]
    lines = [line for line in lines if line.account or line.debit or line.credit]
    if not lines:
        raise JournalValidationError(_("El comprobante debe contener al menos una linea."))
    books = _normalize_books(payload.get("books"))
    if books is None and (book := _optional_text(payload.get("book"))):
        books = [book]
    transaction_currency, base_currency, exchange_rate, lines = _normalize_journal_currency_fields(
        payload, lines_payload, lines, company
    )
    return JournalDraftInput(
        company=company,
        posting_date=posting_date,
        books=books,
        naming_series_id=_optional_text(payload.get("naming_series_id")),
        reference=_optional_text(payload.get("reference")),
        memo=_optional_text(payload.get("memo")),
        transaction_currency=transaction_currency,
        base_currency=base_currency,
        exchange_rate=exchange_rate,
        is_closing=_optional_bool(payload.get("is_closing")),
        is_fiscal_year_closing=_optional_bool(payload.get("is_fiscal_year_closing")),
        fiscal_year_id=_optional_text(payload.get("fiscal_year_id")),
        lines=lines,
    )


def _normalize_line(raw_line: Any, fallback_order: int) -> JournalLineInput:
    if not isinstance(raw_line, dict):
        raise JournalValidationError(_("Cada linea del comprobante debe ser un objeto."))
    debit = _decimal(raw_line.get("debit"))
    credit = _decimal(raw_line.get("credit"))
    raw_order = raw_line.get("order")
    order = _parse_line_order(raw_order, fallback_order)
    try:
        is_advance = coerce_boolean(raw_line.get("is_advance"), "is_advance")
    except ValueError as exc:
        raise JournalValidationError(str(exc)) from exc
    return JournalLineInput(
        order=order,
        book=_optional_text(raw_line.get("book")),
        account=_optional_text(raw_line.get("account")) or "",
        cost_center=_optional_text(raw_line.get("cost_center")),
        party_type=_optional_text(raw_line.get("party_type")),
        party=_optional_text(raw_line.get("party")),
        debit=debit,
        credit=credit,
        unit=_optional_text(raw_line.get("unit")),
        project=_optional_text(raw_line.get("project")),
        currency=_optional_text(raw_line.get("currency")),
        exchange_rate=_optional_decimal(raw_line.get("exchange_rate")),
        reference_type=_optional_text(raw_line.get("reference_type")),
        reference_name=_optional_text(raw_line.get("reference_name")),
        reference_open_item_id=_optional_text(raw_line.get("reference_open_item_id")),
        reference_exchange_rate=_optional_decimal(raw_line.get("reference_exchange_rate")),
        reference1=_optional_text(raw_line.get("reference1")),
        reference2=_optional_text(raw_line.get("reference2")),
        remarks=_optional_text(raw_line.get("remarks")),
        is_advance=is_advance,
        bank_account_id=_optional_text(raw_line.get("bank_account") or raw_line.get("bank_account_id")),
    )


def _validate_journal_line_amounts(line: JournalLineInput, *, allow_inactive_currency: bool = False) -> None:
    """Validate the amount, currency, and rate of one journal line."""
    if not line.account:
        raise JournalValidationError(_("Cada linea debe tener una cuenta contable."))
    if line.debit < 0 or line.credit < 0:
        raise JournalValidationError(_("Los importes de debe y haber no pueden ser negativos."))
    if line.debit > 0 and line.credit > 0:
        raise JournalValidationError(_("Una linea no puede tener debe y haber positivos al mismo tiempo."))
    if line.debit == 0 and line.credit == 0:
        raise JournalValidationError(_("Cada linea debe tener un importe en debe o en haber."))
    if line.currency:
        _validate_journal_line_currency(line.currency, allow_inactive=allow_inactive_currency)
    if line.exchange_rate is not None and line.exchange_rate <= 0:
        raise JournalValidationError(_("El tipo de cambio de la línea debe ser mayor que cero."))
    if line.reference_exchange_rate is not None and line.reference_exchange_rate <= 0:
        raise JournalValidationError(_("El tipo de cambio de la referencia debe ser mayor que cero."))


def _journal_line_account(
    company: str,
    line: JournalLineInput,
    account_cache: dict[str, Accounts | None],
    *,
    allow_inactive_account: bool = False,
) -> Accounts:
    """Resolve and validate the account referenced by a journal line."""
    account = account_cache.get(line.account)
    if line.account not in account_cache:
        account = _account_record(company, line.account)
        account_cache[line.account] = account
    if account is None:
        raise JournalValidationError(_("La cuenta contable indicada no existe para la compañia."))
    inactive = not account.active or not account.enabled
    if account.group or (inactive and not allow_inactive_account):
        raise JournalValidationError(_("La cuenta contable debe estar activa, habilitada y ser una cuenta hoja."))
    return account


def _validate_journal_line(
    company: str,
    line: JournalLineInput,
    account_cache: dict[str, Accounts | None],
    *,
    allow_inactive_account: bool = False,
    allow_inactive_currency: bool = False,
    rounding_account: Accounts | None = None,
) -> None:
    """Valida una linea individual del comprobante.

    ``allow_inactive_account`` solo lo usa la creación de reversiones: la cuenta
    histórica puede estar desactivada, pero debe existir, pertenecer a la
    compañía y seguir siendo una cuenta hoja. El posteo revalida además que la
    cuenta coincida con la línea GL de origen.
    """
    _validate_journal_line_amounts(line, allow_inactive_currency=allow_inactive_currency)
    _validate_journal_line_dimensions(company, line, allow_inactive=allow_inactive_account)
    account = _journal_line_account(
        company,
        line,
        account_cache,
        allow_inactive_account=allow_inactive_account,
    )
    is_rounding = _is_rounding_line(line, company, rounding_account)
    if is_rounding and (not line.book or not line.currency):
        raise JournalValidationError(_("La línea de redondeo requiere libro y moneda."))
    if account.account_type == "expense" and not line.cost_center and not is_rounding:
        raise JournalValidationError(_("Las cuentas de gasto requieren centro de costo."))


def _validate_journal_line_currency(currency_code: str, *, allow_inactive: bool = False) -> None:
    """Reject unknown or inactive line currencies on new manual journals."""
    currency = database.session.execute(select(Currency).where(Currency.code == currency_code)).scalar_one_or_none()
    if currency is None:
        raise JournalValidationError(_("La moneda de la l\u00ednea no existe."))
    if not bool(currency.active) and not allow_inactive:
        raise JournalValidationError(_("La moneda de la l\u00ednea est\u00e1 inactiva."))


def _validate_journal_line_dimensions(company: str, line: JournalLineInput, *, allow_inactive: bool = False) -> None:
    """Validate the company ownership of dimensions attached to a journal line."""
    if line.cost_center:
        center = database.session.execute(
            select(CostCenter).filter_by(code=line.cost_center, entity=company)
        ).scalar_one_or_none()
        if not center or (not allow_inactive and (not center.active or not center.enabled or center.group)):
            raise JournalValidationError(_("El centro de costo no existe."))
    if line.bank_account_id:
        bank_account = database.session.get(BankAccount, line.bank_account_id)
        if not bank_account or bank_account.company != company:
            raise JournalValidationError(_("La cuenta bancaria no existe o no pertenece a la compañía del comprobante."))
    if line.unit:
        unit = database.session.query(Unit).filter_by(code=line.unit, entity=company).first()
        if not unit:
            raise JournalValidationError(_("La unidad no existe o no pertenece a la compañía del comprobante."))
    if line.project:
        project = database.session.query(Project).filter_by(code=line.project, entity=company).first()
        if not project:
            raise JournalValidationError(_("El proyecto no existe o no pertenece a la compañía del comprobante."))


def _resolve_journal_books(data: JournalDraftInput) -> list[Book]:
    """Return the active books selected for this journal."""
    books = list(database.session.execute(select(Book).where(Book.entity == data.company, Book.status == "activo")).scalars())
    if data.books:
        selected = set(data.books)
        books = [book for book in books if book.id in selected or book.code in selected]
    if not books:
        raise JournalValidationError(_(LA_COMPANIA_NO_TIENE_LIBRO_CONTABLE_ACTIVO))
    return books


def _rounding_account_record(company: str) -> Accounts | None:
    """Return the configured rounding account for a company."""
    account_id = resolve_rounding_account_id(company)
    return database.session.get(Accounts, account_id) if account_id else None


def _is_rounding_line(
    line: JournalLineInput,
    company: str,
    rounding_account: Accounts | None = None,
) -> bool:
    """Identify a serviced rounding line without trusting a user flag."""
    if line.reference1 != JOURNAL_ROUNDING_LINE_MARKER:
        return False
    account = rounding_account or _rounding_account_record(company)
    if account is None:
        return False
    return str(line.account) in {str(account.id), str(account.code)}


def _book_rounding_total(
    data: JournalDraftInput,
    book: Book,
    lines: Sequence[JournalLineInput],
) -> tuple[Decimal, int]:
    """Return the converted imbalance and contributing line count for one book."""
    total = Decimal("0")
    line_count = 0
    for line in lines:
        if line.book and line.book not in {book.id, book.code}:
            continue
        effective_rate = _journal_line_rate_for_book(line, data, book)
        total += _to_company_currency(line.debit - line.credit, effective_rate, str(book.currency or ""))
        if line.debit or line.credit:
            line_count += 1
    return total, line_count


def _validate_rounding_residual(
    book: Book,
    total: Decimal,
    line_count: int,
    rounding_account: Accounts | None,
    *,
    preserve_existing: bool,
) -> None:
    """Reject real imbalances and require the configured rounding account."""
    if preserve_existing:
        raise JournalValidationError(_(EL_COMPROBANTE_CONTABLE_NO_ESTA_BALANCEADO_POR_L))
    try:
        bound = rounding_difference_bound(book.currency, line_count)
    except PostingError as exc:
        raise JournalValidationError(str(exc)) from exc
    if abs(total) > bound:
        raise JournalValidationError(_(EL_COMPROBANTE_CONTABLE_NO_ESTA_BALANCEADO_POR_L))
    if rounding_account is None:
        raise JournalValidationError(_("Configure la cuenta de redondeo antes de contabilizar este documento."))


def _build_journal_rounding_line(
    book: Book,
    total: Decimal,
    rounding_account: Accounts,
    order: int,
) -> JournalLineInput:
    """Build the persisted correction line for one destination book."""
    return JournalLineInput(
        order=order,
        book=book.code,
        account=str(rounding_account.id),
        cost_center=None,
        party_type=None,
        party=None,
        debit=abs(total) if total < 0 else Decimal("0"),
        credit=total if total > 0 else Decimal("0"),
        unit=None,
        project=None,
        currency=str(book.currency or ""),
        exchange_rate=Decimal("1"),
        reference_type=None,
        reference_name=None,
        reference_open_item_id=None,
        reference_exchange_rate=None,
        reference1=JOURNAL_ROUNDING_LINE_MARKER,
        reference2=None,
        remarks=_("Ajuste de redondeo"),
        is_advance=False,
        bank_account_id=None,
    )


def _apply_journal_rounding(
    data: JournalDraftInput,
    books: Sequence[Book],
    *,
    preserve_existing: bool = False,
) -> JournalDraftInput:
    """Append one rounding line per book when the residual is explainable.

    La línea se persiste en el comprobante para que la reversión y la anulación
    conserven la misma evidencia; no se crea una línea GL huérfana.
    """
    rounding_account = _rounding_account_record(data.company)
    lines = list(data.lines)
    if not preserve_existing:
        lines = [line for line in lines if not _is_rounding_line(line, data.company, rounding_account)]
    next_order = max((line.order for line in lines), default=0)
    added = 0
    for book in books:
        total, line_count = _book_rounding_total(data, book, lines)
        if total == 0:
            continue
        _validate_rounding_residual(
            book,
            total,
            line_count,
            rounding_account,
            preserve_existing=preserve_existing,
        )
        assert rounding_account is not None
        next_order += 1
        added += 1
        lines.append(_build_journal_rounding_line(book, total, rounding_account, next_order))
    return replace(data, lines=lines) if added else data


def _validate_journal_lines(
    data: JournalDraftInput,
    *,
    allow_inactive_accounts: bool = False,
) -> None:
    """Validate each line before computing rates or appending corrections."""
    account_cache: dict[str, Accounts | None] = {}
    rounding_account = _rounding_account_record(data.company)
    for line in data.lines:
        _validate_journal_line(
            data.company,
            line,
            account_cache,
            allow_inactive_account=allow_inactive_accounts,
            allow_inactive_currency=allow_inactive_accounts,
            rounding_account=rounding_account,
        )


def _validate_balanced_lines(
    data: JournalDraftInput,
    *,
    books: Sequence[Book] | None = None,
    allow_inactive_accounts: bool = False,
) -> None:
    """Valida cada libro con las mismas tasas efectivas que usará el posting."""
    rounding_account = _rounding_account_record(data.company)
    explicit_books = {
        line.book for line in data.lines if line.book and not _is_rounding_line(line, data.company, rounding_account)
    }
    if explicit_books and any(not line.book for line in data.lines):
        raise JournalValidationError(_("Todas las líneas deben indicar libro cuando alguna línea está asignada a un libro."))
    _validate_journal_lines(data, allow_inactive_accounts=allow_inactive_accounts)

    resolved_books = list(books) if books is not None else _resolve_journal_books(data)
    if not resolved_books:
        raise JournalValidationError(_(LA_COMPANIA_NO_TIENE_LIBRO_CONTABLE_ACTIVO))
    for book in resolved_books:
        total = Decimal("0")
        for line in data.lines:
            if line.book and line.book not in {book.id, book.code}:
                continue
            effective_rate = _journal_line_rate_for_book(line, data, book)
            total += _to_company_currency(line.debit - line.credit, effective_rate, str(book.currency or ""))
        if total != 0:
            raise JournalValidationError(_(EL_COMPROBANTE_CONTABLE_NO_ESTA_BALANCEADO_POR_L))


def _journal_line_rate_for_book(line: JournalLineInput, data: JournalDraftInput, book: Book) -> Decimal:
    """Reproduce la conversión de posting para una línea y un libro destino."""
    line_currency = line.currency or data.transaction_currency or data.base_currency
    if not line_currency or not data.transaction_currency or not data.base_currency or not book.currency:
        raise JournalValidationError(_("El comprobante requiere monedas para validar su balance."))
    try:
        header_rate = _ledger_exchange_rate(
            transaction_currency=data.transaction_currency,
            ledger_currency=book.currency,
            document_base_currency=data.base_currency,
            document_exchange_rate=data.exchange_rate,
            posting_date=data.posting_date,
            is_fiscal_year_closing=data.is_fiscal_year_closing,
        )
        return _journal_line_book_rate(
            line_currency=line_currency,
            book_currency=book.currency,
            header_currency=data.transaction_currency,
            base_currency=data.base_currency,
            line_exchange_rate=line.exchange_rate,
            header_exchange_rate=header_rate,
            document_exchange_rate=data.exchange_rate,
            posting_date=data.posting_date,
        )
    except PostingError as exc:
        raise JournalValidationError(str(exc)) from exc


def _normalize_party_type(value: str | None) -> str | None:
    """Normaliza el tipo de tercero del formulario y del importador."""
    normalized = (value or "").strip().lower()
    return {"cliente": "customer", "customer": "customer", "proveedor": "supplier", "supplier": "supplier"}.get(
        normalized
    ) or (normalized or None)


def _party_id_for_line(company: str, party_value: str | None) -> str | None:
    """Resuelve un tercero por su id o código dentro de la compañía."""
    del company
    if not party_value:
        return None
    party = database.session.get(Party, party_value)
    if party is None:
        party = database.session.execute(select(Party).where(Party.code == party_value)).scalar_one_or_none()
    return str(party.id) if party is not None else str(party_value)


def _reference_document_type(reference_type: str, party_type: str) -> str:
    """Convierte referencias visibles a los tipos documentales del subledger."""
    value = reference_type.strip().lower().replace(" ", "_")
    aliases = {
        "factura": "invoice",
        "invoice": "invoice",
        "debit_note": "debit_note",
        "debitnote": "debit_note",
        "nota_debito": "debit_note",
        "credit_note": "credit_note",
        "creditnote": "credit_note",
        "nota_credito": "credit_note",
        "payment": "payment_entry",
        "pago": "payment_entry",
        "journal_entry": "journal_entry",
        "comprobante_contable": "journal_entry",
        "otro_comprobante_contable": "journal_entry",
    }
    value = aliases.get(value, value)
    if value == "invoice":
        return "sales_invoice" if party_type == "customer" else "purchase_invoice"
    if value == "debit_note":
        return "sales_debit_note" if party_type == "customer" else "purchase_debit_note"
    if value == "credit_note":
        return "sales_credit_note" if party_type == "customer" else "purchase_credit_note"
    return value


def _validate_ar_ap_party(company: str, line: JournalLineInput, account_type: str, party_type: str | None) -> None:
    """Valida el tercero requerido por una cuenta auxiliar AP/AR."""
    expected_party = "customer" if account_type in CUSTOMER_AR_AP_ACCOUNT_TYPES else "supplier"
    if party_type != expected_party or not line.party:
        raise JournalValidationError(_("Las cuentas AP/AR requieren tercero del tipo correspondiente."))
    from cacao_accounting.database import CompanyParty

    party = database.session.get(Party, line.party)
    if party is None:
        party = database.session.execute(select(Party).where(Party.code == line.party)).scalar_one_or_none()
    if party is None or not bool(getattr(party, "is_active", True)):
        raise JournalValidationError(_("El tercero AP/AR no existe o está inactivo."))
    company_party = database.session.execute(
        select(CompanyParty).where(CompanyParty.company == company, CompanyParty.party_id == party.id)
    ).scalar_one_or_none()
    if company_party is None or not bool(getattr(company_party, "is_active", True)):
        raise JournalValidationError(_("El tercero AP/AR no está activo en la compañía."))
    if expected_party == "customer" and not bool(getattr(party, "is_customer", False)):
        raise JournalValidationError(_("El tercero seleccionado no está habilitado como cliente."))
    if expected_party == "supplier" and not bool(getattr(party, "is_supplier", False)):
        raise JournalValidationError(_("El tercero seleccionado no está habilitado como proveedor."))


def _find_ar_ap_reference_targets(
    company: str, line: JournalLineInput, party_type: str | None, document_type: str, reference_name: str
) -> Sequence[Any]:
    """Busca el open item de una referencia AP/AR usando caché y ledger."""
    from cacao_accounting.contabilidad.arap_allocation import list_open_items
    from cacao_accounting.database import ARAPOpenItem

    party_id = _party_id_for_line(company, line.party)
    target: Sequence[Any] = (
        database.session.execute(
            select(ARAPOpenItem)
            .where(
                ARAPOpenItem.company == company,
                ARAPOpenItem.party_type == party_type,
                ARAPOpenItem.party_id == party_id,
                ARAPOpenItem.document_type == document_type,
                ARAPOpenItem.unallocated_amount > 0,
            )
            .where(
                (ARAPOpenItem.id == reference_name)
                | (ARAPOpenItem.document_id == reference_name)
                | (ARAPOpenItem.document_no == reference_name)
            )
        )
        .scalars()
        .all()
    )
    if target:
        return target
    return [
        item
        for item in list_open_items(company=company, party_type=party_type, party_id=party_id)
        if item.document_type == document_type
        and (item.document_id == reference_name or item.document_no == reference_name)
        and item.outstanding > 0
    ]


def _validate_ar_ap_reference(
    company: str, line: JournalLineInput, account_type: str, ar_ap_type: bool, party_type: str | None
) -> None:
    """Valida la referencia y el sentido del movimiento AP/AR."""
    if bool(line.reference_type) != bool(line.reference_name or line.reference_open_item_id):
        raise JournalValidationError(_("La referencia AP/AR requiere tipo y documento."))
    if not line.reference_type or not ar_ap_type:
        return
    reference_name = line.reference_open_item_id or line.reference_name or ""
    document_type = _reference_document_type(line.reference_type, party_type or "")
    target = _find_ar_ap_reference_targets(company, line, party_type, document_type, reference_name)
    if len(target) != 1:
        raise JournalValidationError(_("El documento de referencia AP/AR no tiene un saldo abierto único."))
    target_direction = getattr(target[0], "direction", None)
    net_amount = line.debit - line.credit if account_type in CUSTOMER_AR_AP_ACCOUNT_TYPES else line.credit - line.debit
    source_direction = "debit" if net_amount > 0 else "credit"
    if target_direction and target_direction == source_direction:
        raise JournalValidationError(_("La referencia AP/AR debe tener sentido contrario al movimiento."))


def _validate_ar_ap_lines(company: str, lines: list[JournalLineInput], *, validate_references: bool = True) -> None:
    """Valida terceros y referencias AP/AR antes de guardar el borrador."""
    for line in lines:
        account = _account_record(company, line.account)
        account_type = str(getattr(account, "account_type", None) or "").lower()
        ar_ap_type = account_type in AR_AP_ACCOUNT_TYPES
        party_type = _normalize_party_type(line.party_type)
        if ar_ap_type:
            _validate_ar_ap_party(company, line, account_type, party_type)
        if validate_references:
            _validate_ar_ap_reference(company, line, account_type, ar_ap_type, party_type)


def _validate_line_books(company: str, books: list[str] | None, lines: list[JournalLineInput]) -> None:
    """Valida que los libros específicos pertenezcan a la selección del comprobante."""
    requested = {line.book for line in lines if line.book}
    if not requested:
        return

    company_books = list(
        database.session.execute(select(Book).where(Book.entity == company, Book.status == "activo")).scalars()
    )
    book_ids = {value: book.id for book in company_books for value in (book.id, book.code)}
    invalid = requested - book_ids.keys()
    if invalid:
        raise JournalValidationError(
            _("Libro contable no válido para la compañía: %(ledger_code)s.") % {"ledger_code": sorted(invalid)[0]}
        )
    selected_ids = {book_ids[value] for value in (books or []) if value in book_ids}
    requested_ids = {book_ids[value] for value in requested}
    if selected_ids and not requested_ids.issubset(selected_ids):
        raise JournalValidationError(_("Las líneas por libro deben pertenecer a los libros seleccionados."))


def _authorized_journal_books(
    company: str,
    requested_books: list[str] | None,
    user_id: str,
    action: str,
) -> list[str]:
    """Validate access and preserve the explicitly requested active books."""
    from cacao_accounting.database import User

    if database.session.get(User, user_id) is None:
        raise JournalValidationError(_("El usuario indicado no existe o no puede autorizar libros contables."))
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=user_id)
    permission_name = {
        "autorizar": "autorizar",
        "anular": "anular",
        "consultar": "consultar",
        "editar": "editar",
        "validar": "validar",
    }.get(action, "crear")
    if not getattr(permissions, permission_name, False) or not permissions.tiene_acceso_compania(company):
        raise JournalValidationError(_("El usuario no tiene acceso a la compañía seleccionada."))
    active_books = list(
        database.session.execute(
            select(Book).where(Book.entity == company, Book.status == "activo").order_by(Book.is_primary.desc(), Book.code)
        ).scalars()
    )
    if not active_books:
        raise JournalValidationError(_(LA_COMPANIA_NO_TIENE_LIBRO_CONTABLE_ACTIVO))
    if not requested_books:
        return [book.code for book in active_books]

    requested = set(requested_books)
    books_by_identifier = {identifier: book for book in active_books for identifier in (book.id, book.code)}
    invalid = requested - books_by_identifier.keys()
    if invalid:
        raise JournalValidationError(
            _("Libro contable no válido para la compañía: %(ledger_code)s.") % {"ledger_code": sorted(invalid)[0]}
        )
    return [book.code for book in active_books if book.id in requested or book.code in requested]


def _validate_journal_book_access(company: str, books: list[str] | None, user_id: str, action: str) -> None:
    """Valida el permiso de compañía antes de una transición GL."""
    _authorized_journal_books(company, books, user_id, action)


def _line_model(
    company: str,
    posting_date: date,
    transaction_currency: str | None,
    line: JournalLineInput,
) -> ComprobanteContableDetalle:
    amount = line.debit if line.debit > 0 else -line.credit
    return ComprobanteContableDetalle(
        entity=company,
        account=_account_code(company, line.account),
        cost_center=line.cost_center,
        unit=line.unit,
        project=line.project,
        book=line.book,
        date=posting_date,
        transaction=JOURNAL_TRANSACTION_TYPE,
        order=line.order,
        value=amount,
        currency_id=line.currency or transaction_currency,
        exchange_rate=(quantize_exchange_rate(line.exchange_rate) if line.exchange_rate else line.exchange_rate),
        value_default=amount,
        memo=line.remarks,
        reference=line.reference_name,
        line_memo=line.remarks,
        internal_reference=line.reference_type,
        internal_reference_id=line.reference_name,
        reference_type=line.reference_type,
        reference_name=line.reference_name,
        reference_open_item_id=line.reference_open_item_id,
        reference_exchange_rate=(
            quantize_exchange_rate(line.reference_exchange_rate)
            if line.reference_exchange_rate
            else line.reference_exchange_rate
        ),
        reference1=line.reference1,
        reference2=line.reference2,
        third_type=_normalize_party_type(line.party_type),
        third_code=_party_id_for_line(company, line.party),
        bank_account_id=line.bank_account_id,
        is_advance=line.is_advance,
        economic_line_id=line.economic_line_id,
        voucher_type=JOURNAL_TRANSACTION_TYPE,
    )


def journal_draft_input_from_document(
    document: ComprobanteContable,
    lines: Sequence[ComprobanteContableDetalle],
) -> JournalDraftInput:
    """Rebuild the normalized draft view from persisted journal lines."""
    input_lines: list[JournalLineInput] = []
    for index, line in enumerate(lines, start=1):
        value = _decimal(getattr(line, "value", None))
        input_lines.append(
            JournalLineInput(
                order=int(getattr(line, "order", None) or index),
                book=getattr(line, "book", None),
                account=str(getattr(line, "account", "") or ""),
                cost_center=getattr(line, "cost_center", None),
                party_type=getattr(line, "third_type", None),
                party=getattr(line, "third_code", None),
                debit=value if value > 0 else Decimal("0"),
                credit=-value if value < 0 else Decimal("0"),
                unit=getattr(line, "unit", None),
                project=getattr(line, "project", None),
                currency=getattr(line, "currency_id", None),
                exchange_rate=_optional_decimal(getattr(line, "exchange_rate", None)),
                reference_type=getattr(line, "reference_type", None) or getattr(line, "internal_reference", None),
                reference_name=getattr(line, "reference_name", None) or getattr(line, "internal_reference_id", None),
                reference_open_item_id=getattr(line, "reference_open_item_id", None),
                reference_exchange_rate=_optional_decimal(getattr(line, "reference_exchange_rate", None)),
                reference1=getattr(line, "reference1", None),
                reference2=getattr(line, "reference2", None),
                remarks=getattr(line, "line_memo", None) or getattr(line, "memo", None),
                is_advance=bool(getattr(line, "is_advance", False)),
                bank_account_id=getattr(line, "bank_account_id", None),
                economic_line_id=getattr(line, "economic_line_id", None),
            )
        )
    return JournalDraftInput(
        company=str(document.entity),
        posting_date=document.date,
        books=_selected_books_for_journal(document),
        naming_series_id=getattr(document, "naming_series_id", None),
        reference=getattr(document, "reference", None),
        memo=getattr(document, "memo", None),
        transaction_currency=getattr(document, "transaction_currency", None),
        base_currency=getattr(document, "base_currency", None),
        exchange_rate=_optional_decimal(getattr(document, "exchange_rate", None)),
        is_closing=bool(getattr(document, "is_closing", False)),
        is_fiscal_year_closing=bool(getattr(document, "is_fiscal_year_closing", False)),
        fiscal_year_id=getattr(document, "fiscal_year_id", None),
        lines=input_lines,
    )


def append_journal_rounding_lines(
    document: ComprobanteContable,
    lines: Sequence[ComprobanteContableDetalle],
) -> list[ComprobanteContableDetalle]:
    """Append persisted rounding lines to programmatic journals before posting."""
    data = journal_draft_input_from_document(document, lines)
    books = _resolve_journal_books(data)
    rounding_account = _rounding_account_record(data.company)
    if any(_is_rounding_line(line, data.company, rounding_account) for line in data.lines):
        return list(lines)
    updated = _apply_journal_rounding(data, books, preserve_existing=bool(document.reversal_of))
    new_inputs = updated.lines[len(data.lines) :]
    if not new_inputs:
        return list(lines)
    new_models = [_line_model(str(document.entity), document.date, document.transaction_currency, line) for line in new_inputs]
    for model in new_models:
        model.transaction = JOURNAL_TRANSACTION_TYPE
        model.transaction_id = document.id
        model.voucher_type = JOURNAL_TRANSACTION_TYPE
    database.session.add_all(new_models)
    database.session.flush()
    return [*lines, *new_models]


def _preserve_reversal_line_identities(journal: ComprobanteContable, data: JournalDraftInput) -> JournalDraftInput:
    """Carry trusted source-line identities through edits to a reversal draft."""
    source_ids_by_order: dict[int, str] = {}
    for source_line in list_journal_lines(journal.id):
        if source_line.order is None or source_line.order in source_ids_by_order or not source_line.economic_line_id:
            raise JournalValidationError(_("No se puede editar una reversión sin identidad única por línea."))
        source_ids_by_order[source_line.order] = str(source_line.economic_line_id)
    if len(source_ids_by_order) != len(data.lines):
        raise JournalValidationError(_("No se puede cambiar la cantidad de líneas de una reversión."))

    updated_lines: list[JournalLineInput] = []
    for line in data.lines:
        source_id = source_ids_by_order.pop(line.order, None)
        if source_id is None:
            raise JournalValidationError(_("No se puede cambiar la identidad de las líneas de una reversión."))
        updated_lines.append(replace(line, economic_line_id=source_id))
    return cast(JournalDraftInput, replace(data, lines=updated_lines))


def _validate_reversal_line_currencies(journal: ComprobanteContable, data: JournalDraftInput) -> None:
    """Impide sustituir la moneda histórica de una línea al editar la reversión."""
    source = get_journal(str(journal.reversal_of))
    if source is None:
        raise JournalValidationError(_(LA_REVERSION_DEBE_CONSERVAR_LA_IDENTIDAD_DE_CADA))
    source_lines = list_journal_lines(source.id)
    currencies_by_line_id = {
        str(line.economic_line_id or line.id): str(line.currency_id or source.transaction_currency or "")
        for line in source_lines
        if line.economic_line_id or line.id
    }
    if len(currencies_by_line_id) != len(data.lines):
        raise JournalValidationError(_(LA_REVERSION_DEBE_CONSERVAR_LA_IDENTIDAD_DE_CADA))
    for line in data.lines:
        source_currency = currencies_by_line_id.get(str(line.economic_line_id or ""))
        if not source_currency or line.currency != source_currency:
            raise JournalValidationError(_("La moneda debe coincidir con el documento origen."))


def _assign_identifier_if_needed(journal: ComprobanteContable, naming_series_id: str | None) -> None:
    setattr(journal, "company", journal.entity)
    try:
        allow_closing = bool(getattr(journal, "is_closing", False))
        assign_document_identifier(
            document=journal,
            entity_type=JOURNAL_ENTITY_TYPE,
            posting_date_raw=journal.date,
            naming_series_id=naming_series_id,
            allow_closing=allow_closing,
            allow_fiscal_year_closing=bool(getattr(journal, "is_fiscal_year_closing", False)),
        )
    except IdentifierConfigurationError:
        return
    journal.serie = journal.document_no


def _normalize_books(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        normalized = _optional_text(value)
        return [normalized] if normalized else None
    if not isinstance(value, list):
        raise JournalValidationError(_("La selección de libros no tiene un formato valido."))

    books: list[str] = []
    for item in value:
        normalized = _optional_text(item)
        if normalized and normalized not in books:
            books.append(normalized)
    return books or None


def _serialize_book_codes(books: list[str] | None) -> str | None:
    if not books:
        return None
    return json.dumps(books)


def _selected_books_for_journal(journal: ComprobanteContable) -> list[str] | None:
    if journal.book_codes:
        try:
            return _normalize_books(json.loads(journal.book_codes))
        except json.JSONDecodeError as exc:
            raise JournalValidationError(_("La selección de libros del comprobante no es valida.")) from exc
    if journal.book:
        return [str(journal.book)]
    return None


def _safe_str(value: Any, default: str = "") -> str:
    """Convierte un valor a string o retorna valor por defecto si es None."""
    return str(value) if value is not None else default


def _safe_attr(obj: Any, *attrs: str, default: Any = "") -> Any:
    """Busca el primer atributo no-None en un objeto."""
    for attr in attrs:
        val = getattr(obj, attr, None)
        if val is not None:
            return val
    return default


def _serialize_journal_line(
    line: ComprobanteContableDetalle,
    account_labels: dict[str, str],
    cost_center_labels: dict[str, str],
    account_types: dict[str, str],
) -> dict[str, Any]:
    values = _journal_line_values(line)
    return {
        "order": line.order or 0,
        "book": line.book or "",
        "account": values["account"],
        "account_label": account_labels.get(values["account"], values["account"]),
        "account_type": account_types.get(values["account"], ""),
        "cost_center": values["cost_center"],
        "cost_center_label": cost_center_labels.get(values["cost_center"], values["cost_center"]),
        "party_type": line.third_type or "",
        "party": line.third_code or "",
        "debit": values["debit"],
        "credit": values["credit"],
        "unit": line.unit or "",
        "project": line.project or "",
        "currency": line.currency_id or "",
        "exchange_rate": _safe_str(line.exchange_rate),
        "reference_type": getattr(line, "reference_type", None) or line.internal_reference or "",
        "reference_name": getattr(line, "reference_name", None) or values["reference_name"],
        "reference_open_item_id": getattr(line, "reference_open_item_id", None) or "",
        "reference_exchange_rate": _safe_str(getattr(line, "reference_exchange_rate", None)),
        "reference1": line.reference1 or "",
        "reference2": line.reference2 or "",
        "remarks": line.memo or line.line_memo or "",
        "is_advance": bool(getattr(line, "is_advance", False)),
        "bank_account": getattr(line, "bank_account_id", "") or "",
    }


def _journal_line_values(line: ComprobanteContableDetalle) -> dict[str, Any]:
    """Normaliza los valores derivados de una línea contable."""
    value = Decimal(str(line.value or 0))
    return {
        "account": line.account or "",
        "cost_center": line.cost_center or "",
        "debit": str(value) if value > 0 else "",
        "credit": str(abs(value)) if value < 0 else "",
        "reference_name": _safe_attr(line, "internal_reference_id", "reference"),
    }


def _account_details_for_company(company: str, account_codes: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Return display labels and account types scoped to the journal company."""
    if not account_codes:
        return {}, {}
    rows = (
        database.session.execute(select(Accounts).filter(Accounts.entity == company).where(Accounts.code.in_(account_codes)))
        .scalars()
        .all()
    )
    labels: dict[str, str] = {}
    types: dict[str, str] = {}
    for row in rows:
        if not row.code:
            continue
        label = f"{row.code} - {row.name}" if row.name else row.code
        labels[row.code] = label
        types[row.code] = row.account_type or ""
    return labels, types


def _cost_center_labels_for_company(company: str, cost_center_codes: set[str]) -> dict[str, str]:
    if not cost_center_codes:
        return {}
    rows = (
        database.session.execute(
            select(CostCenter).filter(CostCenter.entity == company).where(CostCenter.code.in_(cost_center_codes))
        )
        .scalars()
        .all()
    )
    labels: dict[str, str] = {}
    for row in rows:
        if not row.code:
            continue
        label = f"{row.code} - {row.name}" if row.name else row.code
        labels[row.code] = label
    return labels


def _reversed_payload_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    reversed_lines: list[dict[str, Any]] = []
    for order, line in enumerate(lines, start=1):
        if not isinstance(line, dict):
            continue
        debit_value = line.get("debit") or ""
        credit_value = line.get("credit") or ""
        reversed_line = dict(line)
        reversed_line["debit"] = credit_value
        reversed_line["credit"] = debit_value
        reversed_line["order"] = order
        reversed_lines.append(reversed_line)
    return reversed_lines


def _normalize_transaction_currency(
    transaction_currency: str | None, lines: list[JournalLineInput]
) -> tuple[str | None, list[JournalLineInput]]:
    line_currencies = {line.currency for line in lines if line.currency}
    if transaction_currency:
        # ``transaction_currency`` is the header fallback.  Account rows may
        # intentionally use different currencies, as in a real multi-currency
        # journal; explicit line currencies are never overwritten.
        return transaction_currency, [replace(line, currency=line.currency or transaction_currency) for line in lines]
    if not line_currencies:
        return None, lines
    if len(line_currencies) == 1:
        inferred_currency = next(iter(line_currencies))
        return inferred_currency, _apply_currency_to_lines(lines, inferred_currency)
    # Mixed line currencies have no single document currency.  The company
    # currency is used as the header fallback while each line keeps its own
    # account currency and exchange rate.
    return None, lines


def _apply_currency_to_lines(lines: list[JournalLineInput], currency: str) -> list[JournalLineInput]:
    return [replace(line, currency=currency) for line in lines]


def _validate_active_transaction_currency(transaction_currency: str | None) -> None:
    if not transaction_currency:
        return
    currency = database.session.execute(database.select(Currency).filter_by(code=transaction_currency)).scalar_one_or_none()
    if currency is None:
        raise JournalValidationError(_("La moneda del comprobante no existe."))
    if not bool(currency.active):
        raise JournalValidationError(_("La moneda del comprobante está inactiva."))


def _validate_active_company(company: str) -> None:
    company_record = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
    if company_record is None:
        raise JournalValidationError(_("La compañia indicada no existe."))
    if company_record.enabled is False:
        raise JournalValidationError(_("La compañia indicada está inactiva."))


def _account_record(company: str, account_value: str) -> Accounts | None:
    account = database.session.get(Accounts, account_value)
    if account is not None:
        return account if account.entity == company else None
    return database.session.execute(database.select(Accounts).filter_by(entity=company, code=account_value)).scalars().first()


def _account_code(company: str, account_value: str) -> str:
    account = database.session.get(Accounts, account_value)
    if account is not None:
        if account.entity != company:
            raise JournalValidationError(_("La cuenta contable no pertenece a la compañia del comprobante."))
        return str(account.code)
    account = (
        database.session.execute(database.select(Accounts).filter_by(entity=company, code=account_value)).scalars().first()
    )
    if account is None:
        raise JournalValidationError(_("La cuenta contable indicada no existe para la compañia."))
    return str(account.code)


def _required_text(value: Any, message: str) -> str:
    normalized = _optional_text(value)
    if not normalized:
        raise JournalValidationError(message)
    return normalized


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def _parse_date(value: Any) -> date:
    normalized = _required_text(value, "La fecha de contabilizacion es obligatoria.")
    try:
        return date.fromisoformat(normalized)
    except ValueError as exc:
        raise JournalValidationError(_("La fecha de contabilizacion no es valida.")) from exc


def _decimal(value: Any) -> Decimal:
    if value in (None, ""):
        return Decimal("0")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise JournalValidationError(_("Los importes del comprobante no son validos.")) from exc


def _optional_decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    return _decimal(value)


def _optional_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    normalized = str(value).strip().lower()
    return normalized in ("true", "1", "yes", "on")


def _parse_line_order(raw_order: Any, fallback_order: int) -> int:
    """Valida que el orden de línea sea entero sin coerciones con pérdida."""
    error_message = _("El orden de la línea debe ser un número entero.")
    if raw_order is None or raw_order == "":
        return fallback_order
    if isinstance(raw_order, bool):
        raise JournalValidationError(error_message)
    if isinstance(raw_order, int):
        return raw_order
    if isinstance(raw_order, str):
        try:
            return int(raw_order)
        except ValueError as exc:
            raise JournalValidationError(error_message) from exc
    raise JournalValidationError(error_message)
