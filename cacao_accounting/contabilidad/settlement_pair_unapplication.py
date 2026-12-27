# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Unapply a payment/invoice pair recorded by an open-item settlement."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json

from sqlalchemy import and_, or_, select

from cacao_accounting.contabilidad.payment_unapplication_errors import PaymentUnapplicationError
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    AuditLog,
    Book,
    ExchangeRevaluation,
    ExchangeRevaluationItem,
    PaymentEntry,
    Party,
    Reconciliation,
    ReconciliationItem,
    database,
)
from cacao_accounting.i18n import _


def list_settlement_payment_pairs(company: str, party_type: str, page_number: int):
    """Page payment/invoice pairs without requiring access to Banking."""
    from sqlalchemy.orm import aliased

    from cacao_accounting.contabilidad.arap_settlement_service import SETTLEMENT_PAIR_REFERENCE

    debit = aliased(ARAPOpenItem)
    credit = aliased(ARAPOpenItem)
    invoice_type = "sales_invoice" if party_type == "customer" else "purchase_invoice"
    query = (
        select(ReconciliationItem)
        .join(Reconciliation, Reconciliation.id == ReconciliationItem.reconciliation_id)
        .join(debit, debit.id == ReconciliationItem.source_id)
        .join(credit, credit.id == ReconciliationItem.target_id)
        .where(
            ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
            ReconciliationItem.status == "reconciled",
            Reconciliation.company == company,
            Reconciliation.recon_type == ("AR" if party_type == "customer" else "AP"),
            debit.company == company,
            credit.company == company,
            debit.party_type == party_type,
            credit.party_type == party_type,
            debit.party_id == Reconciliation.party_id,
            credit.party_id == Reconciliation.party_id,
            or_(
                and_(debit.document_type == "payment_entry", credit.document_type == invoice_type),
                and_(credit.document_type == "payment_entry", debit.document_type == invoice_type),
            ),
        )
        .order_by(Reconciliation.recon_date.desc(), ReconciliationItem.id.desc())
    )
    page = database.paginate(query, page=page_number, per_page=20, max_per_page=20)
    ids = {str(value) for pair in page.items for value in (pair.source_id, pair.target_id)}
    items = {
        str(row.id): row for row in database.session.execute(select(ARAPOpenItem).where(ARAPOpenItem.id.in_(ids))).scalars()
    }
    party_ids = {str(item.party_id) for item in items.values()}
    parties = {str(row.id): row for row in database.session.execute(select(Party).where(Party.id.in_(party_ids))).scalars()}
    rows = []
    for pair in page.items:
        sides = [items[str(pair.source_id)], items[str(pair.target_id)]]
        payment = next(item for item in sides if item.document_type == "payment_entry")
        invoice = next(item for item in sides if item.document_type == invoice_type)
        rows.append({"pair": pair, "payment": payment, "invoice": invoice, "party": parties.get(str(payment.party_id))})
    return page, rows


def load_settlement_payment_pair(pair_id: str, company: str, party_type: str):
    """Resolve one active payment/invoice pair in the authorized scope."""
    from cacao_accounting.contabilidad.arap_settlement_service import SETTLEMENT_PAIR_REFERENCE

    pair = database.session.execute(
        select(ReconciliationItem).where(
            ReconciliationItem.id == pair_id,
            ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
            ReconciliationItem.status == "reconciled",
            ReconciliationItem.company == company,
        )
    ).scalar_one_or_none()
    if pair is None:
        raise PaymentUnapplicationError(_("No existe una aplicación activa identificable para el pago y la factura."))
    original = database.session.get(Reconciliation, pair.reconciliation_id)
    sides = [database.session.get(ARAPOpenItem, pair.source_id), database.session.get(ARAPOpenItem, pair.target_id)]
    if original is None or original.company != company or original.recon_type != ("AR" if party_type == "customer" else "AP"):
        raise PaymentUnapplicationError(_("No existe una aplicación activa identificable para el pago y la factura."))
    if any(
        side is None or side.company != company or side.party_type != party_type or side.party_id != original.party_id
        for side in sides
    ):
        raise PaymentUnapplicationError(_("La evidencia de la aplicación no permite identificar ambos movimientos."))
    payment_sides = [side for side in sides if side.document_type == "payment_entry"]
    invoice_type = "sales_invoice" if party_type == "customer" else "purchase_invoice"
    invoice_sides = [side for side in sides if side.document_type == invoice_type]
    if len(payment_sides) != 1 or len(invoice_sides) != 1:
        raise PaymentUnapplicationError(_("La evidencia de la aplicación no permite identificar ambos movimientos."))
    payment = database.session.get(PaymentEntry, payment_sides[0].document_id)
    if payment is None or payment.docstatus != 1 or payment.company != company or payment.party_id != original.party_id:
        raise PaymentUnapplicationError(_("No existe una aplicación activa identificable para el pago y la factura."))
    return pair, payment, original, invoice_sides[0]


def _validate_pair_distribution(
    items: list[ARAPOpenItem], rows: list[ReconciliationItem], pairs: list[ReconciliationItem]
) -> None:
    """Verify both endpoints and the total assigned to each selected item."""
    items_by_id = {str(item.id): item for item in items}
    totals = {str(row.reference_id): Decimal("0") for row in rows}
    for pair in pairs:
        debit, credit = items_by_id.get(str(pair.source_id)), items_by_id.get(str(pair.target_id))
        if debit is None or credit is None or debit.account_id != credit.account_id or Decimal(pair.amount) <= 0:
            raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
        totals[str(debit.id)] += Decimal(pair.amount)
        totals[str(credit.id)] += Decimal(pair.amount)
    if any(totals[str(row.reference_id)] != Decimal(row.allocated_amount) for row in rows):
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))


def _validate_split_without_fx(original: Reconciliation, pairs: list[ReconciliationItem]) -> None:
    """Allow recomposition only where every persisted amount is exact in every book."""
    from cacao_accounting.contabilidad.arap_settlement_service import _request_marker, _selection_rows

    marker = _request_marker(str(original.id))
    rows = _selection_rows(str(original.id))
    if marker is None or marker.target_id or marker.allocated_amount is None or not rows:
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
    currency = str(marker.currency or "")
    active_books = list(
        database.session.execute(select(Book).where(Book.entity == original.company, Book.status == "activo")).scalars()
    )
    if not active_books or any(book.currency != currency for book in active_books):
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
    if any(
        row.currency != currency
        or row.allocated_amount is None
        or row.exchange_rate is None
        or Decimal(row.amount) != Decimal(row.allocated_amount)
        or Decimal(row.exchange_rate) != 1
        for row in rows
    ):
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
    items = (
        database.session.execute(select(ARAPOpenItem).where(ARAPOpenItem.id.in_([row.reference_id for row in rows])))
        .scalars()
        .all()
    )
    if len(items) != len(rows) or any(item.currency != currency for item in items):
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
    _validate_pair_distribution(items, rows, pairs)
    if database.session.execute(
        select(ExchangeRevaluationItem.id)
        .join(ExchangeRevaluation, ExchangeRevaluation.id == ExchangeRevaluationItem.revaluation_id)
        .where(
            ExchangeRevaluation.company == original.company,
            ExchangeRevaluationItem.source_document_id.in_([item.document_id for item in items]),
        )
        .limit(1)
    ).first():
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
    movements = (
        database.session.execute(
            select(ARAPLedgerEntry).where(
                ARAPLedgerEntry.voucher_type == "arap_settlement",
                ARAPLedgerEntry.voucher_id == original.id,
                ARAPLedgerEntry.event_type == "allocation",
                ARAPLedgerEntry.is_reversal.is_(False),
            )
        )
        .scalars()
        .all()
    )
    valuations = (
        database.session.execute(
            select(ARAPLedgerBookEntry).where(ARAPLedgerBookEntry.ledger_entry_id.in_([row.id for row in movements]))
        )
        .scalars()
        .all()
    )
    if len(movements) != len(rows) or len(valuations) != len(rows) * len(active_books):
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
    expected_keys = {(str(movement.id), str(book.id)) for movement in movements for book in active_books}
    actual_keys = {(str(row.ledger_entry_id), str(row.ledger_id)) for row in valuations}
    if actual_keys != expected_keys:
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
    if any(Decimal(row.book_amount) != Decimal(row.document_amount) for row in valuations):
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
    item_accounts = {(item.document_type, item.document_id, item.economic_line_id): item.account_id for item in items}
    movement_accounts = {
        str(movement.id): item_accounts.get((movement.document_type, movement.document_id, movement.economic_line_id))
        for movement in movements
    }
    if any(
        not movement_accounts.get(str(row.ledger_entry_id)) or row.account_id != movement_accounts[str(row.ledger_entry_id)]
        for row in valuations
    ):
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))
    if sum((Decimal(pair.amount) for pair in pairs), Decimal("0")) != Decimal(marker.allocated_amount):
        raise PaymentUnapplicationError(_("No se puede separar esta conciliación sin evidencia contable por factura."))


def unapply_settlement_payment_pair(
    request: Reconciliation, pair_id: str, *, company: str, party_type: str, effective_date: date, actor_id: str, reason: str
) -> None:
    """Reverse a complete pair and preserve all other pairs using exact evidence."""
    from cacao_accounting.approval_engine import approved_child_execution
    from cacao_accounting.contabilidad.arap_allocation import SettlementSelection
    from cacao_accounting.contabilidad.arap_settlement_service import (
        SETTLEMENT_PAIR_REFERENCE,
        _reconciliation_status,
        cancel_open_item_settlement,
        post_open_item_settlement,
        prepare_open_item_settlement,
    )
    from cacao_accounting.document_flow.service import lock_document_flow_document
    from cacao_accounting.document_identifiers import resolve_accounting_period

    pair, _payment, original, _invoice = load_settlement_payment_pair(pair_id, company, party_type)
    lock_document_flow_document("arap_settlement", str(original.id))
    pairs = list(
        database.session.execute(
            select(ReconciliationItem)
            .where(
                ReconciliationItem.reconciliation_id == original.id,
                ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
                ReconciliationItem.status == "reconciled",
            )
            .order_by(ReconciliationItem.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )
    if _reconciliation_status(str(original.id)) != "reconciled" or not any(str(row.id) == pair_id for row in pairs):
        raise PaymentUnapplicationError(_("No existe una aplicación activa identificable para el pago y la factura."))
    if len(pairs) > 1:
        _validate_split_without_fx(original, pairs)
    survivors = [
        (str(row.id), str(row.source_id), str(row.target_id), Decimal(row.amount), str(row.currency))
        for row in pairs
        if row.id != pair.id
    ]
    with approved_child_execution(request, original, "arap_settlement"):
        cancel_open_item_settlement(str(original.id), actor_id=actor_id, reason=reason, cancellation_date=effective_date)
    period = resolve_accounting_period(company, effective_date)
    replacements = []
    for previous_id, debit_id, credit_id, amount, currency in survivors:
        replacement, _created = prepare_open_item_settlement(
            company=company,
            party_type=party_type,
            party_id=str(original.party_id),
            application_currency=currency,
            at_date=effective_date,
            period_id=str(period.id),
            selections=(SettlementSelection(debit_id, amount), SettlementSelection(credit_id, amount)),
            application_key=f"unapply:{request.id}:{previous_id}",
            source_module="sales" if party_type == "customer" else "purchases",
            actor_id=actor_id,
        )
        with approved_child_execution(request, replacement, "arap_settlement"):
            post_open_item_settlement(str(replacement.id), actor_id=actor_id)
        replacements.append({"original_pair": previous_id, "replacement": str(replacement.id)})
    database.session.add(
        AuditLog(
            entity_type="payment_unapplication",
            entity_id=str(request.id),
            action="recompose",
            before_data=json.dumps({"reconciliation": str(original.id), "removed_pair": pair_id}),
            after_data=json.dumps({"replacements": replacements}),
            user_id=actor_id,
        )
    )
