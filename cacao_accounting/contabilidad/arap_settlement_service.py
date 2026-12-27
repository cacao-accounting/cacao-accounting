# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Persist and reverse cross-module AR/AP open-item settlements."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import date
from decimal import Decimal
from typing import Any, Iterable

from sqlalchemy import func, or_, select

from cacao_accounting.contabilidad.arap_allocation import (
    AllocationError,
    SettlementPlan,
    SettlementSelection,
    lock_open_item_settlement_plan,
)
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    AccountingPeriod,
    Accounts,
    Book,
    ComprobanteContable,
    ComprobanteContableDetalle,
    ExchangeRevaluation,
    ExchangeRevaluationItem,
    Entity,
    FiscalYear,
    GLEntry,
    Reconciliation,
    ReconciliationItem,
    User,
    database,
)
from cacao_accounting.document_flow.service import (
    create_document_relation,
    lock_document_flow_document,
    revert_relations_for_target,
)
from cacao_accounting.document_flow.registry import normalize_doctype
from cacao_accounting.document_identifiers import (
    IdentifierConfigurationError,
    assign_document_identifier,
    resolve_accounting_period,
)
from cacao_accounting.audit_trail_service import log_create, log_submit, log_cancel
from cacao_accounting.i18n import _

SETTLEMENT_TYPE = "arap_settlement"
SETTLEMENT_REFERENCE = "open_item_settlement"
SETTLEMENT_REQUEST_REFERENCE = "arap_settlement_request"
SETTLEMENT_ITEM_REFERENCE = "arap_open_item"
SETTLEMENT_PAIR_REFERENCE = "arap_settlement_pair"
SETTLEMENT_JOURNAL_TYPE = "advance_settlement"
SETTLEMENT_SOURCE_MODULES = frozenset({"sales", "purchases", "cash", "accounting"})


class OpenItemSettlementError(ValueError):
    """A settlement request conflicts with ledger, period, or approval state."""


def _decimal(value: Any) -> Decimal:
    """Convert persisted monetary values to Decimal without float arithmetic."""
    return value if isinstance(value, Decimal) else Decimal(str(value or "0"))


def _token(value: str) -> str:
    """Return a stable 26-character token for a key or request fingerprint."""
    digest = hashlib.sha256(value.encode("utf-8")).digest()
    return base64.b32encode(digest).decode("ascii").rstrip("=")[:26]


def _canonical_amount(value: Any) -> str:
    """Serialize a positive decimal consistently across HTTP retries."""
    amount = _decimal(value)
    if not amount.is_finite() or amount <= 0:
        raise OpenItemSettlementError(_("Los importes de conciliación deben ser positivos y finitos."))
    return format(amount.normalize(), "f")


def _request_fingerprint(
    *,
    company: str,
    party_type: str,
    party_id: str,
    application_currency: str,
    at_date: date,
    period_id: str,
    selections: Iterable[SettlementSelection],
    source_module: str,
) -> str:
    """Bind an idempotency key to all caller-controlled settlement values."""
    selected = sorted((str(row.open_item_id), _canonical_amount(row.amount)) for row in selections)
    payload = {
        "company": company,
        "party_type": party_type,
        "party_id": party_id,
        "application_currency": application_currency,
        "at_date": at_date.isoformat(),
        "period_id": period_id,
        "source_module": source_module,
        "selections": selected,
    }
    return _token(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def _request_marker(reconciliation_id: str) -> ReconciliationItem | None:
    """Load the non-financial idempotency marker for one reconciliation."""
    return database.session.execute(
        select(ReconciliationItem).where(
            ReconciliationItem.reconciliation_id == reconciliation_id,
            ReconciliationItem.reference_type == SETTLEMENT_REQUEST_REFERENCE,
        )
    ).scalar_one_or_none()


def _selection_rows(reconciliation_id: str) -> list[ReconciliationItem]:
    """Load the persisted selections in deterministic open-item order."""
    return list(
        database.session.execute(
            select(ReconciliationItem)
            .where(
                ReconciliationItem.reconciliation_id == reconciliation_id,
                ReconciliationItem.reference_type == SETTLEMENT_ITEM_REFERENCE,
            )
            .order_by(ReconciliationItem.reference_id, ReconciliationItem.id)
        )
        .scalars()
        .all()
    )


def _reconciliation_status(reconciliation_id: str) -> str:
    """Resolve an operation's state from the existing reconciliation items."""
    rows = database.session.execute(
        select(ReconciliationItem.status).where(ReconciliationItem.reconciliation_id == reconciliation_id)
    ).scalars()
    states = set(rows)
    if "cancelled" in states:
        return "cancelled"
    if "reconciled" in states:
        return "reconciled"
    return "draft"


def prepare_open_item_settlement(
    *,
    company: str,
    party_type: str,
    party_id: str,
    application_currency: str,
    at_date: date,
    period_id: str,
    selections: Iterable[SettlementSelection],
    application_key: str,
    source_module: str,
    actor_id: str,
) -> tuple[Reconciliation, bool]:
    """Persist a locked draft or return the exact prior idempotent request.

    The caller owns the transaction and must either post the returned draft,
    send it through ApprovalEngine, or roll the transaction back.
    """
    selected = tuple(selections)
    if source_module not in SETTLEMENT_SOURCE_MODULES or not application_key.strip():
        raise OpenItemSettlementError(_("La solicitud de conciliación no tiene un módulo ni una clave válidos."))
    request_hash = _request_fingerprint(
        company=company,
        party_type=party_type,
        party_id=party_id,
        application_currency=application_currency,
        at_date=at_date,
        period_id=period_id,
        selections=selected,
        source_module=source_module,
    )
    reconciliation_id = _token(f"{company}\0{application_key.strip()}")
    lock_document_flow_document(SETTLEMENT_TYPE, reconciliation_id)
    existing = database.session.get(Reconciliation, reconciliation_id)
    if existing is not None:
        marker = _request_marker(reconciliation_id)
        if marker is None or str(marker.reference_id) != request_hash:
            raise OpenItemSettlementError(_("La clave de idempotencia ya se usó con otra solicitud."))
        return existing, False

    plan = lock_open_item_settlement_plan(
        company=company,
        party_type=party_type,
        party_id=party_id,
        application_currency=application_currency,
        at_date=at_date,
        period_id=period_id,
        selections=selected,
    )
    recon = Reconciliation(
        id=reconciliation_id,
        company=company,
        party_id=party_id,
        recon_date=at_date,
        recon_type="AR" if party_type == "customer" else "AP",
        created_by=actor_id,
        modified_by=actor_id,
    )
    database.session.add(recon)
    marker = ReconciliationItem(
        reconciliation_id=reconciliation_id,
        reference_type=SETTLEMENT_REQUEST_REFERENCE,
        reference_id=request_hash,
        amount=plan.total,
        allocated_amount=plan.total,
        reconciliation_date=at_date,
        status="draft",
        source_type="source_module",
        source_id=source_module,
        company=company,
        currency=application_currency,
        direction="debit_credit",
    )
    database.session.add(marker)
    for planned in plan.items:
        candidate = planned.candidate
        database.session.add(
            ReconciliationItem(
                reconciliation_id=reconciliation_id,
                reference_type=SETTLEMENT_ITEM_REFERENCE,
                reference_id=str(candidate.item.open_item_id),
                amount=planned.original_amount,
                allocated_amount=planned.application_amount,
                reconciliation_date=at_date,
                status="draft",
                source_type=candidate.item.document_type,
                source_id=candidate.item.document_id,
                company=company,
                currency=application_currency,
                direction=candidate.direction,
                exchange_rate=candidate.exchange_rate,
            )
        )
    database.session.flush()
    from cacao_accounting.document_identifiers import IdentifierConfigurationError, assign_document_identifier

    try:
        assign_document_identifier(
            document=recon,
            entity_type="arap_settlement",
            posting_date_raw=at_date,
            naming_series_id=None,
        )
    except IdentifierConfigurationError:
        # Sin serie activa el identificador humano queda NULL y la interfaz
        # muestra el ULID interno; no bloquea la conciliación.
        recon.document_no = None
    log_create(recon, comment="Open-item settlement draft")
    return recon, True


def _stored_plan(reconciliation: Reconciliation) -> tuple[SettlementPlan, dict[str, ReconciliationItem]]:
    """Rebuild a persisted draft and reject changed balances or exchange rates."""
    marker = _request_marker(str(reconciliation.id))
    rows = _selection_rows(str(reconciliation.id))
    if marker is None or not rows:
        raise OpenItemSettlementError(_("La conciliación no conserva una solicitud válida."))
    party_type = ""
    if reconciliation.recon_type == "AR":
        party_type = "customer"
    elif reconciliation.recon_type == "AP":
        party_type = "supplier"
    currencies = {str(row.currency or "") for row in rows}
    if not party_type or len(currencies) != 1 or not next(iter(currencies), ""):
        raise OpenItemSettlementError(_("La conciliación tiene un contexto de tercero o moneda inconsistente."))
    currency = next(iter(currencies))
    period = resolve_accounting_period(str(reconciliation.company), reconciliation.recon_date)
    selections = tuple(SettlementSelection(str(row.reference_id), _decimal(row.allocated_amount)) for row in rows)
    plan = lock_open_item_settlement_plan(
        company=str(reconciliation.company),
        party_type=party_type,
        party_id=str(reconciliation.party_id),
        application_currency=currency,
        at_date=reconciliation.recon_date,
        period_id=str(period.id),
        selections=selections,
    )
    saved_by_id = {str(row.reference_id): row for row in rows}
    for planned in plan.items:
        row = saved_by_id[str(planned.candidate.item.open_item_id)]
        if (
            _decimal(row.amount) != planned.original_amount
            or _decimal(row.exchange_rate) != _decimal(planned.candidate.exchange_rate)
            or row.source_type != planned.candidate.item.document_type
            or row.source_id != planned.candidate.item.document_id
            or row.direction != planned.candidate.direction
        ):
            raise OpenItemSettlementError(_("Cambió el saldo o la tasa; vuelva a cargar y confirmar la conciliación."))
    return plan, saved_by_id


def _lock_items(plan: SettlementPlan) -> dict[str, ARAPOpenItem]:
    """Lock the selected derived balances after the source documents."""
    from cacao_accounting.contabilidad.arap_ledger_service import _lock_open_item_caches

    projections = [database.session.get(ARAPOpenItem, str(row.candidate.item.open_item_id)) for row in plan.items]
    locked = _lock_open_item_caches(*projections)
    if len(locked) != len(plan.items):
        raise AllocationError(_("La selección contiene partidas duplicadas o no elegibles."))
    return locked


def _revaluation_component_consumed_by_allocations(item: Any, book: Book, at_date: date) -> Decimal:
    """Sum the revaluation component already discharged by prior allocations.

    Prior applications were booked at carrying value, which includes part of the
    revaluation component. Subtracting them from the original base consumes that
    component; adding it back (with its sign) prevents double counting the
    revaluation when valuing the remaining open balance (OPA-45):

        consumo = Σ (book_amount − document_amount × tasa de apertura)

    Una reversión de apertura se registró a la tasa de apertura y aporta cero;
    la reversión de una aplicación cancela exactamente el consumo de aquella.
    """
    line_id = item.economic_line_id or item.document_id
    identity = (
        ARAPLedgerEntry.company == item.company,
        ARAPLedgerEntry.document_type == item.document_type,
        ARAPLedgerEntry.document_id == item.document_id,
        func.coalesce(ARAPLedgerEntry.economic_line_id, ARAPLedgerEntry.document_id) == line_id,
        ARAPLedgerEntry.posting_date <= at_date,
        ARAPLedgerBookEntry.ledger_id == book.id,
    )
    rows = database.session.execute(
        select(ARAPLedgerBookEntry.document_amount, ARAPLedgerBookEntry.book_amount)
        .join(ARAPLedgerEntry, ARAPLedgerEntry.id == ARAPLedgerBookEntry.ledger_entry_id)
        .where(
            *identity,
            or_(ARAPLedgerEntry.event_type == "allocation", ARAPLedgerEntry.is_reversal.is_(True)),
        )
        .order_by(ARAPLedgerEntry.posting_date, ARAPLedgerEntry.id)
    ).all()
    if not rows:
        return Decimal("0")
    opening = database.session.execute(
        select(ARAPLedgerBookEntry.document_amount, ARAPLedgerBookEntry.book_amount)
        .join(ARAPLedgerEntry, ARAPLedgerEntry.id == ARAPLedgerBookEntry.ledger_entry_id)
        .where(*identity, ARAPLedgerEntry.event_type == "opening")
        .order_by(ARAPLedgerEntry.posting_date, ARAPLedgerEntry.id)
        .limit(1)
    ).first()
    if opening is None or not _decimal(opening.document_amount):
        return Decimal("0")
    birth_rate = _decimal(opening.book_amount) / _decimal(opening.document_amount)
    return sum(
        (_decimal(book_amount) - _decimal(document_amount) * birth_rate for document_amount, book_amount in rows),
        Decimal("0"),
    )


def _account_open_nominal(item: Any, book: Book, at_date: date) -> Decimal:
    """Open nominal of one document within a control account and book, at a date.

    Las revaluaciones se registran por documento y cuenta; el prorrateo entre
    líneas económicas usa el saldo abierto del documento en esa cuenta. Se
    consulta el ledger con la cuenta de cada valoración por libro porque las
    partidas reconstruidas del ledger no conservan la cuenta.
    """
    account_open = database.session.execute(
        select(func.coalesce(func.sum(ARAPLedgerEntry.document_amount), 0))
        .join(ARAPLedgerBookEntry, ARAPLedgerBookEntry.ledger_entry_id == ARAPLedgerEntry.id)
        .where(
            ARAPLedgerEntry.company == item.company,
            ARAPLedgerEntry.document_type == item.document_type,
            ARAPLedgerEntry.document_id == item.document_id,
            ARAPLedgerEntry.posting_date <= at_date,
            ARAPLedgerBookEntry.ledger_id == book.id,
            ARAPLedgerBookEntry.account_id == item.account_id,
        )
    ).scalar_one()
    return abs(_decimal(account_open))


def _historical_book_value(
    planned: Any,
    book: Book,
) -> Decimal:
    """Calculate the selected carrying value from AR/AP and dated revaluation evidence."""
    from cacao_accounting.currency_precision import quantize_currency_amount

    item = planned.candidate.item
    line_id = item.economic_line_id or item.document_id
    at_date = planned.candidate.at_date
    _validate_historical_revaluation_reversals(item, book, at_date)
    base_value = database.session.execute(
        select(func.coalesce(func.sum(ARAPLedgerBookEntry.book_amount), 0))
        .join(ARAPLedgerEntry, ARAPLedgerEntry.id == ARAPLedgerBookEntry.ledger_entry_id)
        .where(
            ARAPLedgerEntry.company == item.company,
            ARAPLedgerEntry.document_type == item.document_type,
            ARAPLedgerEntry.document_id == item.document_id,
            func.coalesce(ARAPLedgerEntry.economic_line_id, ARAPLedgerEntry.document_id) == line_id,
            ARAPLedgerEntry.posting_date <= at_date,
            ARAPLedgerBookEntry.ledger_id == book.id,
        )
    ).scalar_one()
    account_open = _account_open_nominal(item, book, at_date)
    revaluation = _historical_revaluation_value(item, book, account_open, at_date)
    share = _decimal(item.outstanding) / account_open if account_open else Decimal("0")
    consumed = _revaluation_component_consumed_by_allocations(item, book, at_date)
    remaining_carrying = _decimal(base_value) + revaluation * share - consumed
    fraction = planned.original_amount / _decimal(item.outstanding)
    return quantize_currency_amount(abs(remaining_carrying * fraction), str(book.currency or ""))


def _validate_historical_revaluation_reversals(item: Any, book: Book, at_date: date) -> None:
    """Reject historical reversals that occurred while dependent applications remained."""
    from sqlalchemy.orm import aliased

    from cacao_accounting.contabilidad.exchange_revaluation_service import ExchangeRevaluationService

    reversal = aliased(GLEntry)
    rows = database.session.execute(
        select(ExchangeRevaluation, reversal.posting_date)
        .join(ExchangeRevaluationItem, ExchangeRevaluationItem.revaluation_id == ExchangeRevaluation.id)
        .join(GLEntry, GLEntry.id == ExchangeRevaluationItem.journal_line_id)
        .join(reversal, reversal.reversal_of == GLEntry.id)
        .where(
            ExchangeRevaluation.company == item.company,
            ExchangeRevaluation.status == "voided",
            ExchangeRevaluationItem.source_document_type == item.document_type,
            ExchangeRevaluationItem.source_document_id == item.document_id,
            ExchangeRevaluationItem.account_id == item.account_id,
            ExchangeRevaluationItem.ledger_id == book.id,
            reversal.is_reversal.is_(True),
            reversal.posting_date <= at_date,
        )
        .order_by(ExchangeRevaluation.id)
        .with_for_update(of=ExchangeRevaluation)
    ).all()
    service = ExchangeRevaluationService()
    for run, reversal_date in rows:
        service._validate_revaluation_applications(run, reversal_date)


def _historical_revaluation_value(item: Any, book: Book, account_open: Decimal, at_date: date) -> Decimal:
    """Sum posted, date-eligible revaluations and scale them to the remaining open balance."""
    from sqlalchemy.orm import aliased

    reversal = aliased(GLEntry)
    reversed_by_cutoff = (
        select(reversal.id)
        .where(reversal.reversal_of == GLEntry.id, reversal.posting_date <= at_date, reversal.is_reversal.is_(True))
        .exists()
    )
    has_reversal = select(reversal.id).where(reversal.reversal_of == GLEntry.id, reversal.is_reversal.is_(True)).exists()
    rows = database.session.execute(
        select(ExchangeRevaluationItem, GLEntry)
        .join(ExchangeRevaluation, ExchangeRevaluation.id == ExchangeRevaluationItem.revaluation_id)
        .join(GLEntry, GLEntry.id == ExchangeRevaluationItem.journal_line_id)
        .where(
            ExchangeRevaluation.company == item.company,
            ExchangeRevaluation.status.in_(("posted", "voided")),
            func.coalesce(ExchangeRevaluation.run_date, ExchangeRevaluation.posting_date) <= at_date,
            ExchangeRevaluationItem.source_document_type == item.document_type,
            ExchangeRevaluationItem.source_document_id == item.document_id,
            ExchangeRevaluationItem.account_id == item.account_id,
            ExchangeRevaluationItem.ledger_id == book.id,
            ~reversed_by_cutoff,
            or_(GLEntry.is_cancelled.is_(False), has_reversal),
        )
        .order_by(ExchangeRevaluationItem.id)
        .with_for_update(of=ExchangeRevaluation)
    ).all()
    value = Decimal("0")
    for revaluation_item, entry in rows:
        historical_open = _decimal(revaluation_item.open_amount_original)
        proportion = min(account_open / historical_open, Decimal("1")) if historical_open > 0 else Decimal("1")
        normal_balance = _decimal(entry.debit) - _decimal(entry.credit)
        if item.ledger_type == "AP":
            normal_balance = -normal_balance
        value += normal_balance * proportion
    return value


def _settlement_book_legs(
    plan: SettlementPlan,
    books: list[Book],
) -> tuple[dict[str, list[Any]], dict[tuple[str, str], Decimal]]:
    """Prepare per-book account netting and each item’s signed subledger value."""
    from cacao_accounting.accounting_engine.settlement.engine import OpenItemBookLeg, SettlementEngine

    by_book: dict[str, list[Any]] = {}
    item_values: dict[tuple[str, str], Decimal] = {}
    engine = SettlementEngine()
    for book in books:
        legs = []
        for planned in plan.items:
            value = _historical_book_value(planned, book)
            open_item = planned.candidate.item
            key = (str(open_item.open_item_id), str(book.id))
            item_values[key] = value
            legs.append(OpenItemBookLeg(str(open_item.account_id), planned.candidate.direction, value))
        posting = engine.plan_open_item_book_posting(legs, str(book.currency or ""))
        by_book[str(book.id)] = [posting, legs]
    return by_book, item_values


SettlementJournalLine = tuple[Book, Accounts, Decimal, str | None, str | None]


def _settlement_journal_lines(
    reconciliation: Reconciliation, by_book: dict[str, list[Any]], books: list[Book]
) -> list[SettlementJournalLine]:
    """Resolve control and realized exchange accounts for each book."""
    from cacao_accounting.contabilidad.arap_ledger_service import _realized_exchange_account_id

    lines: list[SettlementJournalLine] = []
    for book in books:
        posting = by_book[str(book.id)][0]
        for account_id, amount in posting.account_changes:
            account = database.session.get(Accounts, account_id)
            if account is None or account.entity != reconciliation.company:
                raise OpenItemSettlementError(_("La cuenta de control de la partida no pertenece a la compañía."))
            party_type = "customer" if reconciliation.recon_type == "AR" else "supplier"
            lines.append((book, account, amount, party_type, reconciliation.party_id))
        if posting.exchange_change:
            account_id = _realized_exchange_account_id(str(reconciliation.company), is_gain=posting.exchange_change < 0)
            account = database.session.get(Accounts, account_id)
            if account is None or account.entity != reconciliation.company:
                raise OpenItemSettlementError(_("La cuenta de diferencia cambiaria no pertenece a la compañía."))
            lines.append((book, account, posting.exchange_change, None, None))
    return lines


def _create_settlement_journal(
    reconciliation: Reconciliation, books: list[Book], actor_id: str, company_currency: str
) -> ComprobanteContable:
    """Persist a draft journal header with the company's functional currency."""
    journal = ComprobanteContable(
        entity=reconciliation.company,
        book=books[0].code if books else None,
        user_id=actor_id,
        date=reconciliation.recon_date,
        reference=f"settlement:{reconciliation.id}",
        memo=_("Conciliación de partidas abiertas"),
        status="draft",
        voucher_type=SETTLEMENT_JOURNAL_TYPE,
        book_codes=json.dumps([book.code for book in books]),
        transaction_currency=company_currency,
        base_currency=company_currency,
        exchange_rate=Decimal("1"),
    )
    database.session.add(journal)
    database.session.flush()
    try:
        assign_document_identifier(
            document=journal,
            entity_type="journal_entry",
            posting_date_raw=reconciliation.recon_date,
            naming_series_id=None,
            allow_closing=True,
        )
    except IdentifierConfigurationError:
        journal.document_no = f"{reconciliation.company}-SET-{journal.id[-8:]}"
    return journal


def _append_settlement_journal_lines(
    reconciliation: Reconciliation, journal: ComprobanteContable, lines: list[SettlementJournalLine]
) -> None:
    """Append resolved per-book GL lines to the generated journal."""
    for book, account, amount, party_type, party_id in lines:
        database.session.add(
            ComprobanteContableDetalle(
                entity=reconciliation.company,
                account=account.code,
                book=book.code,
                date=reconciliation.recon_date,
                transaction="journal_entry",
                transaction_id=journal.id,
                value=amount,
                value_default=amount,
                currency_id=book.currency,
                memo=_("Conciliación de partidas abiertas"),
                voucher_type="journal_entry",
                third_type=party_type,
                third_code=party_id,
                reference_type=SETTLEMENT_REFERENCE,
                reference_name=str(reconciliation.id),
            )
        )
    database.session.flush()


def _post_settlement_journal(
    reconciliation: Reconciliation, journal: ComprobanteContable, books: list[Book], actor_id: str
) -> dict[tuple[str, str], GLEntry]:
    """Post the child journal under the settlement's actor and approval context."""
    from cacao_accounting.approval_engine import approved_child_execution, approved_execution
    from cacao_accounting.contabilidad.posting_service import post_document_to_gl
    from cacao_accounting.internal_control_service import audit_actor

    actor = database.session.get(User, actor_id)
    actor_name = str((actor.name or actor.user) if actor else actor_id)
    with audit_actor(actor_id, actor_name):
        log_create(journal, comment=f"Refs: #{reconciliation.id}")
        with approved_execution(reconciliation, actor_id):
            with approved_child_execution(reconciliation, journal, "journal_entry"):
                entries = post_document_to_gl(journal, ledger_code=[book.code for book in books])
    journal.status = "submitted"
    database.session.add(journal)
    log_submit(journal)
    return {(str(entry.ledger_id), str(entry.account_id)): entry for entry in entries if entry.account_id is not None}


def _make_settlement_journal(
    reconciliation: Reconciliation,
    by_book: dict[str, list[Any]],
    books: list[Book],
    *,
    actor_id: str,
) -> tuple[ComprobanteContable | None, dict[tuple[str, str], GLEntry]]:
    """Create a generated GL journal only when book-level control values differ."""
    lines = _settlement_journal_lines(reconciliation, by_book, books)
    if not lines:
        return None, {}
    company_currency = database.session.execute(
        select(Entity.currency).where(Entity.code == reconciliation.company)
    ).scalar_one_or_none()
    if not company_currency:
        raise OpenItemSettlementError(_("La compañía requiere una moneda funcional configurada."))
    journal = _create_settlement_journal(reconciliation, books, actor_id, str(company_currency))
    _append_settlement_journal_lines(reconciliation, journal, lines)
    gl_by_account = _post_settlement_journal(reconciliation, journal, books, actor_id)
    return journal, gl_by_account


def _item_delta(ledger_type: str, direction: str, amount: Decimal) -> Decimal:
    """Return the natural AR/AP ledger sign that reduces the selected balance."""
    sign = Decimal("-1") if direction == "debit" else Decimal("1")
    if ledger_type == "AP":
        sign = -sign
    return sign * amount


def _post_item_movements(
    reconciliation: Reconciliation,
    plan: SettlementPlan,
    item_values: dict[tuple[str, str], Decimal],
    gl_by_account: dict[tuple[str, str], GLEntry],
    books: list[Book],
    period: AccountingPeriod,
) -> list[ARAPLedgerEntry]:
    """Append AR/AP allocation rows and their historical book valuation rows."""
    from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry

    movements: list[ARAPLedgerEntry] = []
    for planned in plan.items:
        item = planned.candidate.item
        movement = ARAPLedgerEntry(
            company=item.company,
            ledger_type=item.ledger_type,
            party_type=item.party_type,
            party_id=item.party_id,
            document_type=item.document_type,
            document_id=item.document_id,
            document_no=item.document_no,
            posting_date=reconciliation.recon_date,
            document_date=item.posting_date,
            event_type="allocation",
            currency=item.currency,
            document_amount=_item_delta(item.ledger_type, planned.candidate.direction, planned.original_amount),
            economic_line_id=item.economic_line_id,
            reference_type=SETTLEMENT_REFERENCE,
            reference_id=str(reconciliation.id),
            voucher_type=SETTLEMENT_TYPE,
            voucher_id=str(reconciliation.id),
            accounting_period_id=period.id,
            fiscal_year_id=period.fiscal_year_id,
            memo=_("Aplicación de conciliación de partidas abiertas"),
        )
        database.session.add(movement)
        database.session.flush()
        for book in books:
            value = item_values[(str(item.open_item_id), str(book.id))]
            delta = _item_delta(item.ledger_type, planned.candidate.direction, value)
            gl_entry = gl_by_account.get((str(book.id), str(item.account_id)))
            _add_book_entry(
                movement,
                book=book,
                amount=delta,
                gl_entry=gl_entry,
                account_id=item.account_id,
            )
        movements.append(movement)
    return movements


def _persist_pair_evidence(reconciliation: Reconciliation, plan: SettlementPlan, journal: ComprobanteContable | None) -> None:
    """Write N:N pair items and links to both operational source documents."""
    candidates = {str(row.candidate.item.open_item_id): row.candidate for row in plan.items}
    database.session.flush()
    for pair in plan.pairs:
        debit = candidates[pair.debit_id]
        credit = candidates[pair.credit_id]
        pair_item = ReconciliationItem(
            reconciliation_id=reconciliation.id,
            reference_type=SETTLEMENT_PAIR_REFERENCE,
            reference_id=pair.debit_id,
            amount=pair.amount,
            allocated_amount=pair.amount,
            reconciliation_date=reconciliation.recon_date,
            status="reconciled",
            source_type="arap_open_item",
            source_id=pair.debit_id,
            target_type="arap_open_item",
            target_id=pair.credit_id,
            company=reconciliation.company,
            currency=debit.application_currency,
            direction="debit_credit",
        )
        database.session.add(pair_item)
        database.session.flush()
        for side, candidate in (("debit", debit), ("credit", credit)):
            metadata = {
                "reconciliation_id": reconciliation.id,
                "pair_item_id": pair_item.id,
                "open_item_id": candidate.item.open_item_id,
                "side": side,
                "application_amount": str(pair.amount),
                "application_currency": candidate.application_currency,
                "original_currency": candidate.item.currency,
                "exchange_rate": str(candidate.exchange_rate),
                "journal_id": journal.id if journal else None,
            }
            create_document_relation(
                source_type=candidate.item.document_type,
                source_id=candidate.item.document_id,
                source_item_id=None,
                target_type=SETTLEMENT_TYPE,
                target_id=str(reconciliation.id),
                target_item_id=str(pair_item.id),
                qty=Decimal("1"),
                rate=candidate.exchange_rate,
                amount=pair.amount,
                relation_type=SETTLEMENT_REFERENCE,
                metadata_json=json.dumps(metadata, sort_keys=True, separators=(",", ":")),
            )


def _refresh_source_balances(plan: SettlementPlan) -> None:
    """Refresh legacy document caches from the newly appended AR/AP movements."""
    from cacao_accounting.document_flow.payment import compute_payment_unallocated_amount, refresh_outstanding_amount_cache
    from cacao_accounting.document_flow.repository import get_document

    seen: set[tuple[str, str]] = set()
    for planned in plan.items:
        item = planned.candidate.item
        identity = (normalize_doctype(item.document_type), str(item.document_id))
        if identity in seen:
            continue
        seen.add(identity)
        document = get_document(*identity)
        if document is None:
            continue
        if identity[0] == "payment_entry":
            document.unallocated_amount = compute_payment_unallocated_amount(document)
            database.session.add(document)
        else:
            refresh_outstanding_amount_cache(document)


def post_open_item_settlement(reconciliation_id: str, *, actor_id: str) -> Reconciliation:
    """Atomically post a prepared settlement to AR/AP and all active books."""
    from cacao_accounting.contabilidad.arap_ledger_service import _reserve_sqlite_open_item_writer

    _reserve_sqlite_open_item_writer()
    lock_document_flow_document(SETTLEMENT_TYPE, reconciliation_id)
    reconciliation = database.session.execute(
        select(Reconciliation)
        .where(Reconciliation.id == reconciliation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if reconciliation is None:
        raise OpenItemSettlementError(_("No existe la conciliación solicitada."))
    if _reconciliation_status(reconciliation_id) == "reconciled":
        return reconciliation
    if _reconciliation_status(reconciliation_id) != "draft":
        raise OpenItemSettlementError(_("La conciliación no está disponible para contabilizarse."))
    marker = _request_marker(reconciliation_id)
    if marker is None:
        raise OpenItemSettlementError(_("La conciliación no conserva su contexto de autorización."))
    from cacao_accounting.contabilidad.payment_unapplication_service import (
        UNAPPLICATION_REQUEST,
        post_payment_unapplication_request,
    )

    unapplication = database.session.execute(
        select(ReconciliationItem.id).where(
            ReconciliationItem.reconciliation_id == reconciliation_id,
            ReconciliationItem.reference_type == UNAPPLICATION_REQUEST,
        )
    ).scalar_one_or_none()
    if unapplication is not None:
        post_payment_unapplication_request(reconciliation, actor_id)
        return reconciliation
    plan, _saved = _stored_plan(reconciliation)
    locked = _lock_items(plan)
    books = list(
        database.session.execute(
            select(Book).where(Book.entity == reconciliation.company, Book.status == "activo").order_by(Book.id)
        ).scalars()
    )
    if not books:
        raise OpenItemSettlementError(_("La compañía no tiene libros contables activos."))
    period = resolve_accounting_period(str(reconciliation.company), reconciliation.recon_date)
    if period.is_closed or not period.enabled:
        raise OpenItemSettlementError(_("El período contable de la fecha elegida está cerrado o deshabilitado."))
    by_book, item_values = _settlement_book_legs(plan, books)
    journal, gl_by_account = _make_settlement_journal(reconciliation, by_book, books, actor_id=actor_id)
    movements = _post_item_movements(reconciliation, plan, item_values, gl_by_account, books, period)
    for planned in plan.items:
        item_id = str(planned.candidate.item.open_item_id)
        cache = locked[item_id]
        amount = planned.original_amount
        available = _decimal(cache.unallocated_amount)
        if amount > available:
            raise AllocationError(_("La aplicación excede el saldo pendiente del documento."))
        cache.unallocated_amount = available - amount
        cache.status = "open" if cache.unallocated_amount else "closed"
        cache.version = int(cache.version or 1) + 1
        database.session.add(cache)
    _persist_pair_evidence(reconciliation, plan, journal)
    for row in _selection_rows(reconciliation_id):
        row.status = "reconciled"
    marker.target_type = "journal_entry" if journal else None
    marker.target_id = str(journal.id) if journal else None
    database.session.add(marker)
    database.session.add_all(movements)
    _refresh_source_balances(plan)
    database.session.flush()
    log_submit(reconciliation)
    return reconciliation


def _reverse_arap_settlement_rows(
    reconciliation: Reconciliation,
    movements: list[ARAPLedgerEntry],
    cancellation_date: date,
    period: AccountingPeriod,
) -> None:
    """Append counter-movements and reverse each per-book AR/AP valuation."""
    from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry

    for original in movements:
        book_rows = database.session.execute(
            select(ARAPLedgerBookEntry)
            .where(ARAPLedgerBookEntry.ledger_entry_id == original.id)
            .order_by(ARAPLedgerBookEntry.ledger_id)
            .with_for_update()
        ).scalars()
        reversal = ARAPLedgerEntry(
            company=original.company,
            ledger_type=original.ledger_type,
            party_type=original.party_type,
            party_id=original.party_id,
            document_type=original.document_type,
            document_id=original.document_id,
            document_no=original.document_no,
            posting_date=cancellation_date,
            document_date=original.document_date,
            event_type="cancellation" if period.id == original.accounting_period_id else "reversal",
            currency=original.currency,
            document_amount=-_decimal(original.document_amount),
            economic_line_id=original.economic_line_id,
            reference_type=original.reference_type,
            reference_id=original.reference_id,
            voucher_type=SETTLEMENT_TYPE,
            voucher_id=str(reconciliation.id),
            accounting_period_id=period.id,
            fiscal_year_id=period.fiscal_year_id,
            is_reversal=True,
            reversal_of=original.id,
            memo=_("Reversión de conciliación de partidas abiertas"),
        )
        database.session.add(reversal)
        database.session.flush()
        for book_row in book_rows:
            book = database.session.get(Book, book_row.ledger_id)
            if book:
                _add_book_entry(
                    reversal,
                    book=book,
                    amount=-_decimal(book_row.book_amount),
                    gl_entry=None,
                    is_reversal=True,
                    reversal_of=book_row,
                    account_id=book_row.account_id,
                    account_code=book_row.account_code,
                )


def _lock_reversal_period(reconciliation: Reconciliation, cancellation_date: date) -> AccountingPeriod:
    """Validate the temporal and period rules of a reversal and lock its period.

    Una reversión nunca puede preceder a la conciliación original: la fecha
    efectiva debe ser posterior o igual, en un período abierto y habilitado.
    Una anulación del mismo período conserva la fecha original del registro.
    """
    from cacao_accounting.document_identifiers import validate_accounting_period

    if cancellation_date < reconciliation.recon_date:
        raise OpenItemSettlementError(_("La fecha de reversión no puede ser anterior a la fecha de la conciliación."))
    source_period = resolve_accounting_period(str(reconciliation.company), reconciliation.recon_date)
    period = resolve_accounting_period(str(reconciliation.company), cancellation_date)
    if source_period.id == period.id and cancellation_date != reconciliation.recon_date:
        raise OpenItemSettlementError(_("Una anulación del mismo período debe usar la fecha original."))
    if period.fiscal_year_id:
        database.session.execute(
            select(FiscalYear)
            .where(FiscalYear.id == period.fiscal_year_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
    locked_period = database.session.execute(
        select(AccountingPeriod)
        .where(AccountingPeriod.id == period.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    validate_accounting_period(str(reconciliation.company), cancellation_date)
    if locked_period.entity != reconciliation.company or locked_period.is_closed or not locked_period.enabled:
        raise OpenItemSettlementError(_("El período de reversión está cerrado o deshabilitado."))
    return locked_period


def _reversible_selection_rows(reconciliation_id: str) -> list[ReconciliationItem]:
    """Reject unapplications and incomplete evidence before any reversal."""
    from cacao_accounting.contabilidad.payment_unapplication_service import UNAPPLICATION_REQUEST

    if database.session.execute(
        select(ReconciliationItem.id).where(
            ReconciliationItem.reconciliation_id == reconciliation_id,
            ReconciliationItem.reference_type == UNAPPLICATION_REQUEST,
        )
    ).first():
        raise OpenItemSettlementError(
            _(
                "No se puede revertir una desaplicación contabilizada. "
                "Para volver a aplicar los saldos, concilie las partidas abiertas."
            )
        )
    rows = _selection_rows(reconciliation_id)
    if not rows:
        raise OpenItemSettlementError(_("La conciliación no conserva partidas cuya reversión pueda procesarse."))
    return rows


def cancel_open_item_settlement(
    reconciliation_id: str,
    *,
    actor_id: str,
    reason: str,
    cancellation_date: date,
) -> Reconciliation:
    """Reverse a posted settlement in the same period or in a later period."""
    from cacao_accounting.contabilidad.arap_ledger_service import (
        _lock_open_item_caches,
        _lock_source_document_headers,
        _reserve_sqlite_open_item_writer,
    )
    from cacao_accounting.contabilidad.journal_service import cancel_submitted_journal

    if not reason.strip():
        raise OpenItemSettlementError(_("Debe indicar el motivo de la reversión."))
    _reserve_sqlite_open_item_writer()
    lock_document_flow_document(SETTLEMENT_TYPE, reconciliation_id)
    reconciliation = database.session.execute(
        select(Reconciliation)
        .where(Reconciliation.id == reconciliation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if reconciliation is None:
        raise OpenItemSettlementError(_("No existe la conciliación solicitada."))
    if _reconciliation_status(reconciliation_id) == "cancelled":
        return reconciliation
    if _reconciliation_status(reconciliation_id) != "reconciled":
        raise OpenItemSettlementError(_("Solo se puede revertir una conciliación contabilizada."))
    selection_rows = _reversible_selection_rows(reconciliation_id)
    period = _lock_reversal_period(reconciliation, cancellation_date)
    open_item_ids = [str(row.reference_id) for row in selection_rows]
    selected_sources = sorted({(str(row.source_type), str(row.source_id)) for row in selection_rows})
    for document_type, document_id in selected_sources:
        lock_document_flow_document(document_type, document_id)
    source_caches = list(
        database.session.execute(
            select(ARAPOpenItem)
            .where(ARAPOpenItem.id.in_(open_item_ids))
            .order_by(ARAPOpenItem.id)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    _lock_source_document_headers(source_caches, None)
    locked = _lock_open_item_caches(*source_caches)
    if len(locked) != len(open_item_ids):
        raise OpenItemSettlementError(_("No se pudieron bloquear todas las partidas de la conciliación."))
    movements = list(
        database.session.execute(
            select(ARAPLedgerEntry)
            .where(
                ARAPLedgerEntry.voucher_type == SETTLEMENT_TYPE,
                ARAPLedgerEntry.voucher_id == reconciliation_id,
                ARAPLedgerEntry.event_type == "allocation",
                ARAPLedgerEntry.is_reversal.is_(False),
            )
            .order_by(ARAPLedgerEntry.id)
            .with_for_update()
        ).scalars()
    )
    if len(movements) != len(selection_rows):
        raise OpenItemSettlementError(_("La evidencia AR/AP de la conciliación está incompleta."))
    _reverse_arap_settlement_rows(reconciliation, movements, cancellation_date, period)
    marker = _request_marker(reconciliation_id)
    if marker and marker.target_id:
        with _settlement_child_execution(reconciliation, marker.target_id, actor_id):
            cancel_submitted_journal(
                str(marker.target_id),
                user_id=actor_id,
                reason=reason,
                cancellation_date=cancellation_date,
                commit=False,
            )
    for row in selection_rows:
        cache = locked[str(row.reference_id)]
        restored_amount = _decimal(cache.unallocated_amount) + _decimal(row.amount)
        cache.unallocated_amount = min(_decimal(cache.original_amount), restored_amount)
        cache.status = "open" if cache.unallocated_amount else "closed"
        cache.version = int(cache.version or 1) + 1
        database.session.add(cache)
        row.status = "cancelled"
    pair_rows = database.session.execute(
        select(ReconciliationItem).where(
            ReconciliationItem.reconciliation_id == reconciliation_id,
            ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
        )
    ).scalars()
    for row in pair_rows:
        row.status = "cancelled"
    if marker is not None:
        marker.status = "cancelled"
    revert_relations_for_target(SETTLEMENT_TYPE, reconciliation_id, reason="open_item_settlement_reversed")
    _refresh_source_balances_from_rows(selection_rows)
    database.session.flush()
    log_cancel(reconciliation)
    return reconciliation


def _settlement_child_execution(reconciliation: Reconciliation, journal_id: str, actor_id: str):
    """Authorize the generated journal as a child of the settlement operation."""
    from collections.abc import Iterator
    from contextlib import ExitStack, contextmanager

    from cacao_accounting.approval_engine import approved_child_execution, approved_execution

    @contextmanager
    def _execution_scope() -> Iterator[None]:
        journal = database.session.get(ComprobanteContable, journal_id)
        if journal is None:
            raise OpenItemSettlementError(_("No existe el comprobante automático de la conciliación."))
        with ExitStack() as stack:
            stack.enter_context(approved_execution(reconciliation, actor_id))
            stack.enter_context(approved_child_execution(reconciliation, journal, "journal_entry"))
            yield

    return _execution_scope()


def _refresh_source_balances_from_rows(rows: Iterable[ReconciliationItem]) -> None:
    """Recompute derived source balances after a settlement reversal."""
    from cacao_accounting.document_flow.payment import compute_payment_unallocated_amount, refresh_outstanding_amount_cache
    from cacao_accounting.document_flow.repository import get_document

    seen: set[tuple[str, str]] = set()
    for row in rows:
        identity = (normalize_doctype(str(row.source_type or "")), str(row.source_id or ""))
        if not identity[0] or not identity[1] or identity in seen:
            continue
        seen.add(identity)
        document = get_document(*identity)
        if document is None:
            continue
        if identity[0] == "payment_entry":
            document.unallocated_amount = compute_payment_unallocated_amount(document)
            database.session.add(document)
        else:
            refresh_outstanding_amount_cache(document)
