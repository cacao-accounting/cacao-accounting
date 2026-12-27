# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Validation helpers for reversing one historical payment allocation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json

from sqlalchemy import or_, select

from cacao_accounting.contabilidad.payment_unapplication_errors import PaymentUnapplicationError
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    AccountingPeriod,
    AuditLog,
    Book,
    DocumentRelation,
    FiscalYear,
    GLEntry,
    PaymentEntry,
    PaymentReference,
    Reconciliation,
    ReconciliationItem,
    database,
)
from cacao_accounting.i18n import _

UNAPPLICATION_REQUEST = "payment_unapplication_request"


def prepare_payment_unapplication(
    reference_id: str,
    *,
    company: str,
    party_type: str,
    effective_date: date,
    actor_id: str,
    reason: str,
    source_module: str,
    kind: str = "reference",
) -> Reconciliation:
    """Create an idempotent draft bound to its reference, context, date and reason."""
    from cacao_accounting.audit_trail_service import log_create
    from cacao_accounting.contabilidad.arap_ledger_service import _reserve_sqlite_open_item_writer
    from cacao_accounting.contabilidad.arap_settlement_service import SETTLEMENT_REQUEST_REFERENCE, _request_marker, _token
    from cacao_accounting.document_flow.service import create_document_relation, lock_document_flow_document

    if (
        source_module != {"customer": "sales", "supplier": "purchases"}.get(party_type)
        or not reason.strip()
        or kind not in {"reference", "pair"}
    ):
        raise PaymentUnapplicationError(_("Indique el tercero y el motivo de la desaplicación."))
    _reserve_sqlite_open_item_writer()
    request_id = _token(f"payment-unapplication\0{company}\0{kind}\0{reference_id}")
    fingerprint = _token(
        json.dumps([reference_id, company, party_type, effective_date.isoformat(), reason.strip(), source_module, kind])
    )
    lock_document_flow_document("arap_settlement", request_id)
    existing = database.session.get(Reconciliation, request_id)
    if existing is not None:
        marker = _request_marker(request_id)
        if marker is None or marker.reference_id != fingerprint:
            raise PaymentUnapplicationError(_("La solicitud de desaplicación ya existe con otros datos."))
        return existing
    if kind == "pair":
        from cacao_accounting.contabilidad.settlement_pair_unapplication import load_settlement_payment_pair

        reference, payment, _original, invoice = load_settlement_payment_pair(reference_id, company, party_type)
        invoice_type = invoice.document_type
        amount = reference.amount
        currency = reference.currency or payment.currency
    else:
        reference, payment, relation = _active_reference(reference_id, company, party_type)
        invoice_type = relation.source_type
        amount = reference.allocated_amount
        currency = reference.currency or payment.currency
    reconciliation = Reconciliation(
        id=request_id,
        company=company,
        party_id=payment.party_id,
        recon_date=effective_date,
        recon_type="AR" if party_type == "customer" else "AP",
        created_by=actor_id,
        modified_by=actor_id,
    )
    database.session.add(reconciliation)
    database.session.flush()
    marker = ReconciliationItem(
        reconciliation_id=request_id,
        reference_type=SETTLEMENT_REQUEST_REFERENCE,
        reference_id=fingerprint,
        amount=amount,
        allocated_amount=amount,
        reconciliation_date=effective_date,
        status="draft",
        source_type="source_module",
        source_id=source_module,
        company=company,
        currency=currency,
        direction="debit_credit",
    )
    item = ReconciliationItem(
        reconciliation_id=request_id,
        reference_type=UNAPPLICATION_REQUEST,
        reference_id=reference.id,
        amount=amount,
        allocated_amount=amount,
        reconciliation_date=effective_date,
        status="draft",
        source_type="settlement_pair" if kind == "pair" else "payment_entry",
        source_id=payment.id,
        target_type=invoice_type,
        target_id=_token(reason.strip()),
        company=company,
        currency=currency,
        direction="debit",
    )
    database.session.add_all([marker, item])
    database.session.flush()
    create_document_relation(
        source_type="payment_entry",
        source_id=str(payment.id),
        source_item_id=None,
        target_type="arap_settlement",
        target_id=request_id,
        target_item_id=str(item.id),
        qty=Decimal("1"),
        amount=amount,
        relation_type=UNAPPLICATION_REQUEST,
        metadata_json=json.dumps({"reason": reason.strip(), "kind": kind}, ensure_ascii=False),
    )
    log_create(reconciliation, comment="Payment unapplication draft")
    return reconciliation


def post_payment_unapplication_request(reconciliation: Reconciliation, actor_id: str) -> None:
    """Validate and execute an approved draft, retaining the recorded request."""
    from cacao_accounting.audit_trail_service import log_submit
    from cacao_accounting.contabilidad.arap_settlement_service import _request_marker, _token

    item = database.session.execute(
        select(ReconciliationItem).where(
            ReconciliationItem.reconciliation_id == reconciliation.id,
            ReconciliationItem.reference_type == UNAPPLICATION_REQUEST,
        )
    ).scalar_one_or_none()
    marker = _request_marker(str(reconciliation.id))
    relation = database.session.execute(
        select(DocumentRelation).where(
            DocumentRelation.target_type == "arap_settlement",
            DocumentRelation.target_id == reconciliation.id,
            DocumentRelation.relation_type == UNAPPLICATION_REQUEST,
            DocumentRelation.status == "active",
        )
    ).scalar_one_or_none()
    if item is None or marker is None or relation is None:
        raise PaymentUnapplicationError(_("La solicitud de desaplicación no conserva su evidencia."))
    try:
        metadata = json.loads(relation.metadata_json or "{}")
        if not isinstance(metadata, dict):
            raise ValueError("invalid metadata")
        reason = str(metadata.get("reason") or "")
        kind = str(metadata.get("kind") or "")
    except (TypeError, ValueError) as exc:
        raise PaymentUnapplicationError(_("La solicitud de desaplicación no conserva su evidencia.")) from exc
    if (
        not reason
        or kind not in {"reference", "pair"}
        or _token(reason) != item.target_id
        or reconciliation.recon_type not in {"AR", "AP"}
    ):
        raise PaymentUnapplicationError(_("La solicitud de desaplicación no conserva su evidencia."))
    party_type = "customer" if reconciliation.recon_type == "AR" else "supplier"
    expected_module = "sales" if party_type == "customer" else "purchases"
    expected_fingerprint = _token(
        json.dumps(
            [
                str(item.reference_id),
                str(reconciliation.company),
                party_type,
                reconciliation.recon_date.isoformat(),
                reason,
                expected_module,
                kind,
            ]
        )
    )
    if kind == "pair":
        from cacao_accounting.contabilidad.settlement_pair_unapplication import load_settlement_payment_pair

        _reference, payment, _original, _invoice = load_settlement_payment_pair(
            str(item.reference_id), str(reconciliation.company), party_type
        )
    else:
        _reference, payment, _original_relation = _active_reference(
            str(item.reference_id), str(reconciliation.company), party_type
        )
    if (
        marker.source_id != expected_module
        or marker.reference_id != expected_fingerprint
        or payment.party_id != reconciliation.party_id
        or relation.source_type != "payment_entry"
        or relation.source_id != payment.id
        or relation.target_item_id != item.id
        or item.source_type != ("settlement_pair" if kind == "pair" else "payment_entry")
        or Decimal(item.allocated_amount) != Decimal(_reference.amount if kind == "pair" else _reference.allocated_amount)
    ):
        raise PaymentUnapplicationError(_("La solicitud de desaplicación no conserva su evidencia."))
    if kind == "pair":
        from cacao_accounting.contabilidad.settlement_pair_unapplication import unapply_settlement_payment_pair

        unapply_settlement_payment_pair(
            reconciliation,
            str(item.reference_id),
            company=str(reconciliation.company),
            party_type=party_type,
            effective_date=reconciliation.recon_date,
            actor_id=actor_id,
            reason=reason,
        )
    else:
        unapply_payment_reference(
            str(item.reference_id),
            company=str(reconciliation.company),
            party_type=party_type,
            effective_date=reconciliation.recon_date,
            actor_id=actor_id,
            reason=reason,
        )
    item.status = "reconciled"
    marker.status = "reconciled"
    database.session.flush()
    log_submit(reconciliation)


def _active_reference(
    reference_id: str, company: str, party_type: str
) -> tuple[PaymentReference, PaymentEntry, DocumentRelation]:
    """Resolve one active invoice application in the caller's company and AR/AP scope."""
    rows = database.session.execute(
        select(PaymentReference, PaymentEntry, DocumentRelation)
        .join(PaymentEntry, PaymentEntry.id == PaymentReference.payment_id)
        .join(DocumentRelation, DocumentRelation.target_item_id == PaymentReference.id)
        .where(
            PaymentReference.id == reference_id,
            PaymentEntry.company == company,
            PaymentEntry.party_type == party_type,
            PaymentEntry.docstatus == 1,
            or_(PaymentReference.company.is_(None), PaymentReference.company == company),
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == company),
            DocumentRelation.status == "active",
            DocumentRelation.target_type == "payment_entry",
            DocumentRelation.target_id == PaymentEntry.id,
            DocumentRelation.source_id == PaymentReference.reference_id,
        )
        .with_for_update()
    ).all()
    if len(rows) != 1:
        raise PaymentUnapplicationError(_("No existe una aplicación activa identificable para el pago y la factura."))
    reference, payment, relation = rows[0]
    return reference, payment, relation


def _allocation_movements(
    reference: PaymentReference, payment: PaymentEntry, relation: DocumentRelation
) -> tuple[ARAPLedgerEntry, ARAPLedgerEntry]:
    """Find both original ledger movements; reject ambiguous or reversed evidence."""
    reversed_ids = select(ARAPLedgerEntry.reversal_of).where(
        ARAPLedgerEntry.is_reversal.is_(True), ARAPLedgerEntry.reversal_of.is_not(None)
    )
    candidates = (
        database.session.execute(
            select(ARAPLedgerEntry)
            .where(
                ARAPLedgerEntry.company == payment.company,
                ARAPLedgerEntry.party_type == payment.party_type,
                ARAPLedgerEntry.party_id == payment.party_id,
                ARAPLedgerEntry.event_type == "allocation",
                ARAPLedgerEntry.is_reversal.is_(False),
                ARAPLedgerEntry.is_cancelled.is_(False),
                ~ARAPLedgerEntry.id.in_(reversed_ids),
                ARAPLedgerEntry.voucher_type == "payment_entry",
                ARAPLedgerEntry.voucher_id == payment.id,
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )
    invoice = [
        row
        for row in candidates
        if row.document_type == relation.source_type
        and row.document_id == relation.source_id
        and row.reference_type == "payment_entry"
        and row.reference_id == payment.id
    ]
    payment_rows = [
        row
        for row in candidates
        if row.document_type == "payment_entry" and row.document_id == payment.id and row.reference_id == relation.source_id
    ]
    if len(invoice) != 1 or len(payment_rows) != 1:
        raise PaymentUnapplicationError(_("La evidencia de la aplicación no permite identificar ambos movimientos."))
    if abs(Decimal(invoice[0].document_amount)) != Decimal(reference.allocated_amount):
        raise PaymentUnapplicationError(_("La evidencia de la aplicación no coincide con el importe registrado."))
    expected_payment = Decimal(reference.payment_amount or reference.allocated_amount)
    if (
        abs(Decimal(payment_rows[0].document_amount)) != expected_payment
        or invoice[0].posting_date != payment_rows[0].posting_date
    ):
        raise PaymentUnapplicationError(_("La evidencia de la aplicación no coincide con el importe registrado."))
    return invoice[0], payment_rows[0]


def _book_movements(
    movements: tuple[ARAPLedgerEntry, ARAPLedgerEntry],
) -> dict[str, tuple[ARAPLedgerBookEntry, ARAPLedgerBookEntry]]:
    """Require both historical book valuations and their original control accounts."""
    rows = (
        database.session.execute(
            select(ARAPLedgerBookEntry)
            .where(ARAPLedgerBookEntry.ledger_entry_id.in_([row.id for row in movements]))
            .with_for_update()
        )
        .scalars()
        .all()
    )
    by_key = {(str(row.ledger_entry_id), str(row.ledger_id)): row for row in rows}
    book_ids = {str(row.ledger_id) for row in rows}
    if len(rows) != len(by_key):
        raise PaymentUnapplicationError(_("La aplicación no conserva su valoración por cuenta y libro."))
    result = {}
    for book_id in book_ids:
        first, second = (by_key.get((str(movement.id), book_id)) for movement in movements)
        if first is None or second is None or not first.account_id or not second.account_id:
            raise PaymentUnapplicationError(_("La aplicación no conserva su valoración por cuenta y libro."))
        result[book_id] = (first, second)
    if not result:
        raise PaymentUnapplicationError(_("La aplicación no conserva su valoración por cuenta y libro."))
    return result


def _historical_fx_entries(payment: PaymentEntry, relation: DocumentRelation, books: dict) -> list[GLEntry]:
    """Validate FX evidence against the application without recalculating its amounts."""
    reversed_ids = select(GLEntry.reversal_of).where(GLEntry.is_reversal.is_(True), GLEntry.reversal_of.is_not(None))
    entries = (
        database.session.execute(
            select(GLEntry)
            .where(
                GLEntry.company == payment.company,
                GLEntry.voucher_type == "payment_entry",
                GLEntry.voucher_id == payment.id,
                GLEntry.reference_type == "realized_exchange",
                GLEntry.reference_name == relation.source_id,
                GLEntry.is_reversal.is_(False),
                GLEntry.is_cancelled.is_(False),
                ~GLEntry.id.in_(reversed_ids),
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )
    if any(str(entry.ledger_id) not in books for entry in entries):
        raise PaymentUnapplicationError(_("No se puede atribuir el efecto cambiario a esta aplicación."))
    for book_id, (invoice, payment_row) in books.items():
        if invoice.account_id != payment_row.account_id:
            raise PaymentUnapplicationError(_("No se puede atribuir el efecto entre cuentas a esta aplicación."))
        rows = [entry for entry in entries if str(entry.ledger_id) == book_id]
        signed = Decimal(invoice.book_amount) + Decimal(payment_row.book_amount)
        expected = signed if payment.party_type == "customer" else -signed
        control = sum(
            (Decimal(row.debit or 0) - Decimal(row.credit or 0) for row in rows if row.account_id == invoice.account_id),
            Decimal("0"),
        )
        total = sum((Decimal(row.debit or 0) - Decimal(row.credit or 0) for row in rows), Decimal("0"))
        if control != expected or total != 0:
            raise PaymentUnapplicationError(_("No se puede atribuir el efecto cambiario a esta aplicación."))
    return list(entries)


def _append_reversals(
    reference: PaymentReference,
    movements: tuple[ARAPLedgerEntry, ARAPLedgerEntry],
    books: dict[str, tuple[ARAPLedgerBookEntry, ARAPLedgerBookEntry]],
    fx_entries: list[GLEntry],
    effective_date: date,
    period: AccountingPeriod,
) -> None:
    """Append exact opposites of the allocation and its identifiable FX entries."""
    from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry
    from cacao_accounting.internal_control_service import authorized_posting, ledger_cancellation_scope

    for index, original in enumerate(movements):
        reversal = ARAPLedgerEntry(
            company=original.company,
            ledger_type=original.ledger_type,
            party_type=original.party_type,
            party_id=original.party_id,
            document_type=original.document_type,
            document_id=original.document_id,
            document_no=original.document_no,
            posting_date=effective_date,
            document_date=original.document_date,
            event_type="cancellation" if effective_date == original.posting_date else "reversal",
            currency=original.currency,
            document_amount=-Decimal(original.document_amount),
            economic_line_id=original.economic_line_id,
            reference_type="payment_unapplication",
            reference_id=reference.id,
            voucher_type="payment_unapplication",
            voucher_id=reference.id,
            accounting_period_id=period.id,
            fiscal_year_id=period.fiscal_year_id,
            is_reversal=True,
            reversal_of=original.id,
        )
        database.session.add(reversal)
        database.session.flush()

        for book_id, pair in books.items():
            original_book = pair[index]
            _add_book_entry(
                reversal,
                book=database.session.get(Book, book_id),
                amount=-Decimal(original_book.book_amount),
                gl_entry=None,
                is_reversal=True,
                reversal_of=original_book,
                account_id=original_book.account_id,
                account_code=original_book.account_code,
            )
    with authorized_posting(), ledger_cancellation_scope(("payment_entry", str(reference.payment_id))):
        for original in fx_entries:
            original.is_cancelled = True
            database.session.add(
                GLEntry(
                    company=original.company,
                    ledger_id=original.ledger_id,
                    posting_date=effective_date,
                    account_id=original.account_id,
                    account_code=original.account_code,
                    debit=original.credit,
                    credit=original.debit,
                    debit_in_account_currency=original.credit_in_account_currency,
                    credit_in_account_currency=original.debit_in_account_currency,
                    account_currency=original.account_currency,
                    company_currency=original.company_currency,
                    exchange_rate=original.exchange_rate,
                    party_type=original.party_type,
                    party_id=original.party_id,
                    bank_account_id=original.bank_account_id,
                    cost_center_code=original.cost_center_code,
                    unit_code=original.unit_code,
                    project_code=original.project_code,
                    voucher_type="payment_unapplication",
                    voucher_id=reference.id,
                    reference_type="realized_exchange",
                    reference_name=reference.reference_id,
                    fiscal_year_id=period.fiscal_year_id,
                    accounting_period_id=period.id,
                    is_reversal=True,
                    reversal_of=original.id,
                )
            )
        database.session.flush()


def _unapplication_period(company: str, application_date: date, effective_date: date) -> AccountingPeriod:
    """Lock the open period and enforce cancellation and reversal dates."""
    from cacao_accounting.document_identifiers import resolve_accounting_period, validate_accounting_period

    if effective_date < application_date:
        raise PaymentUnapplicationError(_("La desaplicación no puede preceder a la aplicación."))
    period = resolve_accounting_period(company, effective_date)
    source_period = resolve_accounting_period(company, application_date)
    if source_period.id == period.id and effective_date != application_date:
        raise PaymentUnapplicationError(_("Una anulación del mismo período debe usar la fecha original."))
    if period.fiscal_year_id:
        database.session.execute(
            select(FiscalYear)
            .where(FiscalYear.id == period.fiscal_year_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
    period = database.session.execute(
        select(AccountingPeriod)
        .where(AccountingPeriod.id == period.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    validate_accounting_period(company, effective_date)
    if period.entity != company or not period.enabled or period.is_closed:
        raise PaymentUnapplicationError(_("El período de reversión está cerrado o deshabilitado."))
    return period


def unapply_payment_reference(
    reference_id: str, *, company: str, party_type: str, effective_date: date, actor_id: str, reason: str
) -> PaymentEntry:
    """Append a reversal of one supported payment allocation; caller owns the transaction.

    The caller must authorize the action and handle approval before calling.
    A complete, independently identifiable historical FX effect is required.
    """
    from cacao_accounting.contabilidad.arap_ledger_service import (
        _lock_open_item_caches_for_movements,
        _lock_payment_application_headers,
        _reserve_sqlite_open_item_writer,
    )
    from cacao_accounting.document_flow.payment import compute_payment_unallocated_amount, refresh_outstanding_amount_cache
    from cacao_accounting.document_flow.repository import document_matches_type, get_document
    from cacao_accounting.database.utc import utcnow
    from cacao_accounting.internal_control_service import flow_evidence_transition

    if party_type not in {"customer", "supplier"} or not reason.strip():
        raise PaymentUnapplicationError(_("Indique el tercero y el motivo de la desaplicación."))
    _reserve_sqlite_open_item_writer()
    reference, payment, relation = _active_reference(reference_id, company, party_type)
    invoice = get_document(str(relation.source_type), str(relation.source_id))
    if invoice is None:
        raise PaymentUnapplicationError(_("La factura de la aplicación no existe."))
    locked_payment = _lock_payment_application_headers(payment, invoice)
    invoice_party = getattr(invoice, "customer_id" if party_type == "customer" else "supplier_id", None)
    if (
        locked_payment is None
        or payment.docstatus != 1
        or payment.company != company
        or payment.party_type != party_type
        or not document_matches_type(str(relation.source_type), invoice)
        or invoice.company != company
        or invoice.docstatus != 1
        or invoice_party != payment.party_id
    ):
        raise PaymentUnapplicationError(_("La factura de la aplicación no existe."))
    movements = _allocation_movements(reference, payment, relation)
    application_date = max(row.posting_date for row in movements)
    period = _unapplication_period(company, application_date, effective_date)
    caches = _lock_open_item_caches_for_movements(movements)
    by_key = {(row.document_type, row.document_id, row.economic_line_id): row for row in caches}
    if len(by_key) != 2:
        raise PaymentUnapplicationError(_("No existen las dos partidas abiertas de la aplicación."))
    for movement in movements:
        key = (movement.document_type, movement.document_id, movement.economic_line_id or movement.document_id)
        cache = by_key.get(key)
        if cache is None or Decimal(cache.unallocated_amount) + abs(Decimal(movement.document_amount)) > Decimal(
            cache.original_amount
        ):
            raise PaymentUnapplicationError(_("La desaplicación excedería el saldo original de la partida."))
    books = _book_movements(movements)
    active_books = set(
        database.session.execute(select(Book.id).where(Book.entity == company, Book.status == "activo")).scalars()
    )
    if not active_books or not active_books.issubset(books):
        raise PaymentUnapplicationError(_("La aplicación no conserva su valoración por cuenta y libro."))
    fx_entries = _historical_fx_entries(payment, relation, books)
    _append_reversals(reference, movements, books, fx_entries, effective_date, period)
    for movement in movements:
        cache = by_key[(movement.document_type, movement.document_id, movement.economic_line_id or movement.document_id)]
        cache.unallocated_amount = Decimal(cache.unallocated_amount) + abs(Decimal(movement.document_amount))
        cache.status = "open"
        cache.version = int(cache.version or 1) + 1
    with flow_evidence_transition(relation):
        relation.status = "reverted"
        relation.reversed_at = utcnow()
        relation.reversed_by = actor_id
        relation.reversal_reason = reason.strip()
        database.session.add(
            AuditLog(
                entity_type="document_relation",
                entity_id=str(relation.id),
                action="revert",
                before_data=json.dumps({"status": "active"}),
                after_data=json.dumps({"status": "reverted", "reason": reason}, ensure_ascii=False),
                user_id=actor_id,
            )
        )
        database.session.flush()
    refresh_outstanding_amount_cache(invoice)
    payment.unallocated_amount = compute_payment_unallocated_amount(payment)
    database.session.flush()
    from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl

    reconcile_arap_to_gl(company=company, party_type=party_type, party_id=str(payment.party_id), as_of_date=effective_date)
    return payment
