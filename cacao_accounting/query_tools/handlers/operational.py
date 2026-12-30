# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Read-only operational drill-down queries for treasury and audit users."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func

from cacao_accounting.database import (
    AuditTrail,
    BankAccount,
    DocumentRelation,
    ExchangeRevaluation,
    PaymentEntry,
    PaymentReference,
    database,
)
from cacao_accounting.document_flow.payment import compute_payment_unallocated_amount
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.decorators import query_tool
from cacao_accounting.query_tools.handlers.dates import parse_iso_date
from cacao_accounting.query_tools.pagination import PaginatedResult, paginate
from cacao_accounting.query_tools.relation_currency import relation_amount_currencies, relation_currency_map
from cacao_accounting.query_tools.document_acl import allowed_doctypes, can_read_relation_amount
from cacao_accounting.query_tools.permissions import validate_permission
from cacao_accounting.query_tools.report_currency import currency_completeness


from cacao_accounting.i18n import _, _l

_PERM_BANKING_REPORTS_READ = "banking.reports.read"


def _parse_date(value: str | None) -> date | None:
    return parse_iso_date(value)


def _decimal(value: Any) -> str:
    return str(Decimal(str(value or 0)))


def _with_provenance(
    result: dict[str, Any], company_id: str, *, currency_resolved: bool | None = None, **filters: Any
) -> dict[str, Any]:
    items = result.get("items", [])
    completeness = {
        "page": result["page"],
        "page_size": result["page_size"],
        "truncated": bool(result["has_next_page"]),
        "returned_items": len(items),
        "total_items": result["total_items"],
    }
    if currency_resolved is not None:
        completeness["currency_resolved"] = currency_resolved
        completeness["complete"] = not result["has_next_page"] and currency_resolved
    result["provenance"] = {
        "company_id": company_id,
        "filters": {key: value for key, value in filters.items() if value is not None},
        "completeness": completeness,
    }
    return result


_PAYMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "company_id": {"type": "string"},
        "date_from": {"type": "string", "format": "date"},
        "date_to": {"type": "string", "format": "date"},
        "party_id": {"type": "string"},
        "payment_type": {"type": "string", "enum": ["receive", "pay", "internal_transfer"]},
        "page": {"type": "integer", "minimum": 1, "default": 1},
        "page_size": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
    },
    "required": ["company_id"],
}


def _payment_items(rows: list[PaymentEntry] | Sequence[PaymentEntry]) -> list[dict[str, Any]]:
    """Project payment amounts with the currency of each monetary leg."""
    rows = list(rows)
    account_ids = {
        account_id for row in rows for account_id in (row.bank_account_id, row.target_bank_account_id) if account_id
    }
    bank_accounts = (
        {
            str(account_id): (str(company), str(currency) if currency else None)
            for account_id, company, currency in database.session.execute(
                database.select(BankAccount.id, BankAccount.company, BankAccount.currency).where(
                    BankAccount.id.in_(account_ids)
                )
            ).all()
        }
        if account_ids
        else {}
    )

    def account_currency(row: PaymentEntry, account_id: str | None) -> str | None:
        account = bank_accounts.get(str(account_id)) if account_id else None
        if account and account[0] == row.company:
            return account[1]
        return None

    items: list[dict[str, Any]] = []
    for row in rows:
        is_internal_transfer = row.payment_type == "internal_transfer"
        source_currency = account_currency(row, row.bank_account_id) if is_internal_transfer else row.currency
        target_currency = account_currency(row, row.target_bank_account_id) if is_internal_transfer else row.currency
        items.append(
            {
                "id": row.id,
                "document_no": row.document_no,
                "posting_date": row.posting_date.isoformat() if row.posting_date else None,
                "company_id": row.company,
                "payment_type": row.payment_type,
                "party_type": row.party_type,
                "party_id": row.party_id,
                "party_name": row.party_name,
                "bank_account_id": row.bank_account_id,
                "currency": source_currency or row.currency,
                "paid_amount_currency": source_currency or row.currency,
                "received_amount_currency": target_currency,
                "base_currency": row.base_currency,
                "paid_amount": _decimal(row.paid_amount),
                "received_amount": _decimal(row.received_amount),
                "base_paid_amount": _decimal(row.base_paid_amount),
                "base_received_amount": _decimal(row.base_received_amount),
                "status": row.status,
                "docstatus": row.docstatus,
                "created_by": row.created_by,
            }
        )
    return items


def _payment_currency_resolved(items: list[dict[str, Any]]) -> bool:
    """Check currencies for transaction, functional, and unapplied payment amounts."""
    return currency_completeness(
        items,
        (
            ("paid_amount", "paid_amount_currency"),
            ("received_amount", "received_amount_currency"),
            ("base_paid_amount", "base_currency"),
            ("base_received_amount", "base_currency"),
            ("unallocated_amount", "currency"),
        ),
    )["currency_resolved"]


@query_tool(
    "payments.search",
    _l("Busca pagos y cobros de una compañía por fecha, tercero y tipo."),
    required_module="cash",
    required_permission=_PERM_BANKING_REPORTS_READ,
    parameters_schema=_PAYMENT_SCHEMA,
)
def search_payments(
    *,
    context: QueryContext,
    company_id: str,
    date_from: str | None = None,
    date_to: str | None = None,
    party_id: str | None = None,
    payment_type: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    validate_permission(context, _PERM_BANKING_REPORTS_READ, "cash", company_id)
    current_page, size = paginate(page, page_size)
    query = database.select(PaymentEntry).where(PaymentEntry.company == company_id)
    start, end = _parse_date(date_from), _parse_date(date_to)
    if start:
        query = query.where(PaymentEntry.posting_date >= start)
    if end:
        query = query.where(PaymentEntry.posting_date <= end)
    if party_id:
        query = query.where(PaymentEntry.party_id == party_id)
    if payment_type:
        query = query.where(PaymentEntry.payment_type == payment_type)
    total = database.session.execute(database.select(func.count()).select_from(query.subquery())).scalar() or 0
    rows = (
        database.session.execute(
            query.order_by(PaymentEntry.posting_date.desc(), PaymentEntry.created.desc())
            .offset((current_page - 1) * size)
            .limit(size)
        )
        .scalars()
        .all()
    )
    items = _payment_items(rows)
    return _with_provenance(
        PaginatedResult(page=current_page, page_size=size, total_items=total, items=items).to_dict(),
        company_id,
        currency_resolved=_payment_currency_resolved(items),
        date_from=date_from,
        date_to=date_to,
        party_id=party_id,
        payment_type=payment_type,
    )


@query_tool(
    "payments.get_unapplied",
    _l("Obtiene pagos y cobros con importe todavía no aplicado."),
    required_module="cash",
    required_permission=_PERM_BANKING_REPORTS_READ,
    parameters_schema=_PAYMENT_SCHEMA,
)
def get_unapplied_payments(
    *,
    context: QueryContext,
    company_id: str,
    date_from: str | None = None,
    date_to: str | None = None,
    party_id: str | None = None,
    payment_type: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    validate_permission(context, _PERM_BANKING_REPORTS_READ, "cash", company_id)
    current_page, size = paginate(page, page_size)
    query = database.select(PaymentEntry).where(
        PaymentEntry.company == company_id,
        PaymentEntry.docstatus == 1,
    )
    start, end = _parse_date(date_from), _parse_date(date_to)
    if start:
        query = query.where(PaymentEntry.posting_date >= start)
    if end:
        query = query.where(PaymentEntry.posting_date <= end)
    if party_id:
        query = query.where(PaymentEntry.party_id == party_id)
    if payment_type:
        query = query.where(PaymentEntry.payment_type == payment_type)
    rows = database.session.execute(query.order_by(PaymentEntry.posting_date.desc())).scalars().all()
    items_by_id = {str(item["id"]): item for item in _payment_items(rows)}
    items = []
    for row in rows:
        unallocated = compute_payment_unallocated_amount(row)
        if unallocated <= 0:
            continue
        item = dict(items_by_id[str(row.id)])
        item["unallocated_amount"] = _decimal(unallocated)
        items.append(item)
    total = len(items)
    start_index = (current_page - 1) * size
    return _with_provenance(
        PaginatedResult(
            page=current_page,
            page_size=size,
            total_items=total,
            items=items[start_index : start_index + size],
        ).to_dict(),
        company_id,
        currency_resolved=_payment_currency_resolved(items[start_index : start_index + size]),
        date_from=date_from,
        date_to=date_to,
        party_id=party_id,
        payment_type=payment_type,
    )


@query_tool(
    "payments.get_applications",
    _l("Obtiene las aplicaciones de un pago o de un documento."),
    required_module="cash",
    required_permission=_PERM_BANKING_REPORTS_READ,
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "payment_id": {"type": "string"},
            "document_id": {"type": "string"},
            "page": {"type": "integer", "minimum": 1, "default": 1},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
        },
        "required": ["company_id"],
    },
)
def get_payment_applications(
    *,
    context: QueryContext,
    company_id: str,
    payment_id: str | None = None,
    document_id: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    validate_permission(context, _PERM_BANKING_REPORTS_READ, "cash", company_id)
    if not payment_id and not document_id:
        raise ValueError(_("payment_id o document_id es obligatorio"))
    current_page, size = paginate(page, page_size)
    query = database.select(PaymentReference).where(PaymentReference.company == company_id)
    if payment_id:
        query = query.where(PaymentReference.payment_id == payment_id)
    if document_id:
        query = query.where(PaymentReference.reference_id == document_id)
    total = database.session.execute(database.select(func.count()).select_from(query.subquery())).scalar() or 0
    rows = (
        database.session.execute(
            query.order_by(PaymentReference.allocation_date.desc()).offset((current_page - 1) * size).limit(size)
        )
        .scalars()
        .all()
    )
    payment_currencies = (
        {
            str(payment_id): base_currency
            for payment_id, base_currency in database.session.execute(
                database.select(PaymentEntry.id, PaymentEntry.base_currency).where(
                    PaymentEntry.id.in_([row.payment_id for row in rows]),
                    PaymentEntry.company == company_id,
                )
            ).all()
        }
        if rows
        else {}
    )
    items = [
        {
            "id": row.id,
            "payment_id": row.payment_id,
            "reference_type": row.reference_type,
            "reference_id": row.reference_id,
            "reference_document_no": row.reference_document_no,
            "party_type": row.party_type,
            "party_id": row.party_id,
            "company_id": row.company,
            "currency": row.currency,
            "payment_currency": row.payment_currency,
            "base_currency": payment_currencies.get(str(row.payment_id)),
            "allocated_amount": _decimal(row.allocated_amount),
            "base_allocated_amount": _decimal(row.base_allocated_amount),
            "difference_amount": _decimal(row.difference_amount),
            "gain_loss_amount": _decimal(row.gain_loss_amount),
            "allocation_date": row.allocation_date.isoformat() if row.allocation_date else None,
        }
        for row in rows
    ]
    currency_resolved = currency_completeness(
        items,
        (
            ("allocated_amount", "currency"),
            ("base_allocated_amount", "base_currency"),
            ("difference_amount", "currency"),
            ("gain_loss_amount", "currency"),
        ),
    )["currency_resolved"]
    return _with_provenance(
        PaginatedResult(page=current_page, page_size=size, total_items=total, items=items).to_dict(),
        company_id,
        currency_resolved=currency_resolved,
        payment_id=payment_id,
        document_id=document_id,
    )


@query_tool(
    "documents.search_relations",
    _l("Busca relaciones documentales por compañía, documento o tipo de relación."),
    required_permission="documents.reports.read",
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "document_id": {"type": "string"},
            "relation_type": {"type": "string"},
            "page": {"type": "integer", "minimum": 1, "default": 1},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
        },
        "required": ["company_id"],
    },
)
def search_document_relations(
    *,
    context: QueryContext,
    company_id: str,
    document_id: str | None = None,
    relation_type: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    validate_permission(context, "documents.reports.read", None, company_id)
    readable_types = allowed_doctypes(context, company_id)
    current_page, size = paginate(page, page_size)
    query = database.select(DocumentRelation).where(
        DocumentRelation.company == company_id,
        DocumentRelation.source_type.in_(readable_types),
        DocumentRelation.target_type.in_(readable_types),
    )
    if document_id:
        query = query.where((DocumentRelation.source_id == document_id) | (DocumentRelation.target_id == document_id))
    if relation_type:
        query = query.where(DocumentRelation.relation_type == relation_type)
    total = database.session.execute(database.select(func.count()).select_from(query.subquery())).scalar() or 0
    rows = (
        database.session.execute(query.order_by(DocumentRelation.created.desc()).offset((current_page - 1) * size).limit(size))
        .scalars()
        .all()
    )
    amount_access = {
        doctype: can_read_relation_amount(context, company_id, doctype)
        for doctype in {doc for row in rows for doc in (row.source_type, row.target_type)}
    }
    relation_currencies = relation_currency_map(rows, company_id)
    items = [
        {
            "id": row.id,
            "company_id": row.company,
            "source_type": row.source_type,
            "source_id": row.source_id,
            "source_item_id": row.source_item_id,
            "target_type": row.target_type,
            "target_id": row.target_id,
            "target_item_id": row.target_item_id,
            "relation_type": row.relation_type,
            "qty": _decimal(row.qty),
            "amount": (
                _decimal(row.amount)
                if row.amount is not None and amount_access[row.source_type] and amount_access[row.target_type]
                else None
            ),
            **relation_amount_currencies(
                row,
                relation_currencies,
                can_read_amount=amount_access[row.source_type] and amount_access[row.target_type],
            ),
        }
        for row in rows
    ]
    return _with_provenance(
        PaginatedResult(page=current_page, page_size=size, total_items=total, items=items).to_dict(),
        company_id,
        document_id=document_id,
        relation_type=relation_type,
    )


@query_tool(
    "audit.search_events",
    _l("Busca eventos de auditoría por compañía, documento, acción y fecha."),
    required_permission="audit.reports.read",
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "document_id": {"type": "string"},
            "action": {"type": "string"},
            "date_from": {"type": "string", "format": "date"},
            "date_to": {"type": "string", "format": "date"},
            "page": {"type": "integer", "minimum": 1, "default": 1},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
        },
        "required": ["company_id"],
    },
)
def search_audit_events(
    *,
    context: QueryContext,
    company_id: str,
    document_id: str | None = None,
    action: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    validate_permission(context, "audit.reports.read", None, company_id)
    current_page, size = paginate(page, page_size)
    query = database.select(AuditTrail).where(AuditTrail.company == company_id)
    if document_id:
        query = query.where(AuditTrail.document_id == document_id)
    if action:
        query = query.where(AuditTrail.action == action)
    start, end = _parse_date(date_from), _parse_date(date_to)
    if start:
        query = query.where(func.date(AuditTrail.timestamp) >= start)
    if end:
        query = query.where(func.date(AuditTrail.timestamp) <= end)
    total = database.session.execute(database.select(func.count()).select_from(query.subquery())).scalar() or 0
    rows = (
        database.session.execute(query.order_by(AuditTrail.timestamp.desc()).offset((current_page - 1) * size).limit(size))
        .scalars()
        .all()
    )
    items = [
        {
            "id": row.id,
            "company_id": row.company,
            "document_type": row.document_type,
            "document_id": row.document_id,
            "document_no": row.document_no,
            "action": row.action,
            "actor_user_id": row.actor_user_id,
            "actor_name": row.actor_name,
            "timestamp": row.timestamp.isoformat() if row.timestamp else None,
            "comment": row.comment,
            "source_module": row.source_module,
        }
        for row in rows
    ]
    return _with_provenance(
        PaginatedResult(page=current_page, page_size=size, total_items=total, items=items).to_dict(),
        company_id,
        document_id=document_id,
        action=action,
        date_from=date_from,
        date_to=date_to,
    )


@query_tool(
    "accounting.get_revaluations",
    _l("Consulta ejecuciones de revalorización cambiaria y sus ganancias o pérdidas."),
    required_module="accounting",
    required_permission="accounting.reports.read",
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "year": {"type": "integer"},
            "currency": {"type": "string"},
            "page": {"type": "integer", "minimum": 1, "default": 1},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
        },
        "required": ["company_id"],
    },
)
def get_revaluations(
    *,
    context: QueryContext,
    company_id: str,
    year: int | None = None,
    currency: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    validate_permission(context, "accounting.reports.read", "accounting", company_id)
    current_page, size = paginate(page, page_size)
    query = database.select(ExchangeRevaluation).where(ExchangeRevaluation.company == company_id)
    if year is not None:
        query = query.where(ExchangeRevaluation.year == year)
    if currency:
        query = query.where(ExchangeRevaluation.currency == currency)
    total = database.session.execute(database.select(func.count()).select_from(query.subquery())).scalar() or 0
    rows = (
        database.session.execute(
            query.order_by(ExchangeRevaluation.run_date.desc()).offset((current_page - 1) * size).limit(size)
        )
        .scalars()
        .all()
    )
    items = [
        {
            "id": row.id,
            "company_id": row.company,
            "year": row.year,
            "month": row.month,
            "run_date": row.run_date.isoformat() if row.run_date else None,
            "currency": row.currency,
            "generated_journal": row.generated_journal,
            "journal_entry_id": row.journal_entry_id,
            "processed_documents_count": row.processed_documents_count,
            "affected_documents_count": row.affected_documents_count,
            "total_gain": _decimal(row.total_gain),
            "total_loss": _decimal(row.total_loss),
        }
        for row in rows
    ]
    currency_resolved = currency_completeness(
        items,
        (("total_gain", "currency"), ("total_loss", "currency")),
    )["currency_resolved"]
    return _with_provenance(
        PaginatedResult(page=current_page, page_size=size, total_items=total, items=items).to_dict(),
        company_id,
        currency_resolved=currency_resolved,
        year=year,
        currency=currency,
    )
