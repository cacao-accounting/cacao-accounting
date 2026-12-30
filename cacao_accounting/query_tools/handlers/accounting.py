# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Handlers de consultas contables: períodos, cuentas, balanza y libro mayor."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Any

from sqlalchemy import and_, bindparam, case, func, or_

from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Book,
    GLEntry,
    database,
)
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.decorators import query_tool
from cacao_accounting.query_tools.pagination import (
    PaginatedResult,
    paginate,
)
from cacao_accounting.query_tools.permissions import (
    validate_permission,
)
from cacao_accounting.i18n import _, _l
from cacao_accounting.reportes.services import account_classification_filter_values

_PERM_ACCOUNTING_REPORTS_READ = "accounting.reports.read"


@query_tool(
    name="accounting_periods.list",
    description=_l("Lista los períodos contables de una compañía."),
    required_module="accounting",
    required_permission=_PERM_ACCOUNTING_REPORTS_READ,
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "status": {
                "type": "string",
                "enum": ["open", "closed"],
            },
            "page": {"type": "integer", "default": 1},
            "page_size": {"type": "integer", "default": 100, "maximum": 500},
        },
        "required": ["company_id"],
    },
)
def list_accounting_periods(
    *,
    context: QueryContext,
    company_id: str,
    status: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Lista los períodos contables de una compañía, con filtro opcional por estado."""
    validate_permission(
        context,
        required_permission=_PERM_ACCOUNTING_REPORTS_READ,
        required_module="accounting",
        company_id=company_id,
    )

    _page, _page_size = paginate(page, page_size)

    query = database.select(
        AccountingPeriod.id,
        AccountingPeriod.name,
        AccountingPeriod.status,
        AccountingPeriod.is_closed,
        AccountingPeriod.start,
        AccountingPeriod.end,
        AccountingPeriod.fiscal_year_id,
    ).where(AccountingPeriod.entity == company_id)

    if status == "open":
        query = query.where(AccountingPeriod.is_closed == False)  # noqa: E712
    elif status == "closed":
        query = query.where(AccountingPeriod.is_closed == True)  # noqa: E712

    total = database.session.execute(query.with_only_columns(func.count(), maintain_column_froms=True)).scalar() or 0

    rows = database.session.execute(
        query.order_by(AccountingPeriod.start.desc()).offset((_page - 1) * _page_size).limit(_page_size)
    ).all()

    items = [
        {
            "id": p.id,
            "name": p.name,
            "status": p.status,
            "is_closed": p.is_closed,
            "start": p.start.isoformat() if p.start else None,
            "end": p.end.isoformat() if p.end else None,
            "fiscal_year_id": p.fiscal_year_id,
        }
        for p in rows
    ]

    result = PaginatedResult(
        page=_page,
        page_size=_page_size,
        total_items=total,
        items=items,
    )
    return result.to_dict()


@query_tool(
    name="accounts.search",
    description=_l("Busca cuentas contables por código o nombre."),
    required_module="accounting",
    required_permission=_PERM_ACCOUNTING_REPORTS_READ,
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "query": {"type": "string"},
            "classification": {
                "type": "string",
            },
            "page": {"type": "integer", "default": 1},
            "page_size": {"type": "integer", "default": 100, "maximum": 500},
        },
        "required": ["company_id"],
    },
)
def search_accounts(
    *,
    context: QueryContext,
    company_id: str,
    query: str | None = None,
    classification: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Busca cuentas contables por código o nombre, con filtro opcional de clasificación."""
    validate_permission(
        context,
        required_permission=_PERM_ACCOUNTING_REPORTS_READ,
        required_module="accounting",
        company_id=company_id,
    )

    _page, _page_size = paginate(page, page_size)

    q = database.select(
        Accounts.id,
        Accounts.code,
        Accounts.name,
        Accounts.classification,
        Accounts.type_,
        Accounts.account_type,
        Accounts.group,
        Accounts.parent,
        Accounts.currency,
        Accounts.active,
    ).where(Accounts.entity == company_id)

    if query:
        like = f"%{query}%"
        q = q.where(or_(Accounts.code.ilike(like), Accounts.name.ilike(like)))
    if classification:
        values = account_classification_filter_values(classification)
        q = q.where(func.lower(func.trim(Accounts.classification)).in_(values))

    total = database.session.execute(q.with_only_columns(func.count(), maintain_column_froms=True)).scalar() or 0

    rows = database.session.execute(q.order_by(Accounts.code).offset((_page - 1) * _page_size).limit(_page_size)).all()

    items = [
        {
            "id": a.id,
            "code": a.code,
            "name": a.name,
            "classification": a.classification,
            "type": a.type_,
            "account_type": a.account_type,
            "group": a.group,
            "parent": a.parent,
            "currency": a.currency,
            "active": a.active,
        }
        for a in rows
    ]

    result = PaginatedResult(
        page=_page,
        page_size=_page_size,
        total_items=total,
        items=items,
    )
    return result.to_dict()


@query_tool(
    name="accounting.get_trial_balance",
    description=_l("Obtiene la balanza de comprobación para una compañía, libro y rango de fechas."),
    required_module="accounting",
    required_permission=_PERM_ACCOUNTING_REPORTS_READ,
    max_date_range_months=12,
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "ledger_id": {"type": "string"},
            "date_from": {"type": "string", "format": "date"},
            "date_to": {"type": "string", "format": "date"},
            "page": {"type": "integer", "default": 1},
            "page_size": {"type": "integer", "default": 100, "maximum": 500},
        },
        "required": ["company_id", "ledger_id", "date_from", "date_to"],
    },
)
def get_trial_balance(
    *,
    context: QueryContext,
    company_id: str,
    ledger_id: str,
    date_from: str,
    date_to: str,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Obtiene la balanza de comprobación para una compañía, libro y rango de fechas."""
    validate_permission(
        context,
        required_permission=_PERM_ACCOUNTING_REPORTS_READ,
        required_module="accounting",
        company_id=company_id,
    )

    ledger_currency = database.session.execute(
        database.select(Book.currency).where(
            Book.id == ledger_id,
            Book.entity == company_id,
            Book.status == "activo",
        )
    ).scalar_one_or_none()
    if not ledger_currency:
        raise ValueError(_("El libro contable requiere una moneda funcional configurada."))

    _page, _page_size = paginate(page, page_size)
    from cacao_accounting.cancellation_scope import effective_gl_scope

    query = (
        database.select(
            GLEntry.account_id,
            Accounts.code,
            Accounts.name,
            func.coalesce(
                func.sum(case((GLEntry.posting_date < date_from, GLEntry.debit - GLEntry.credit), else_=0)), 0
            ).label("opening_balance"),
            func.coalesce(
                func.sum(
                    case((and_(GLEntry.posting_date >= date_from, GLEntry.posting_date <= date_to), GLEntry.debit), else_=0)
                ),
                0,
            ).label("total_debit"),
            func.coalesce(
                func.sum(
                    case((and_(GLEntry.posting_date >= date_from, GLEntry.posting_date <= date_to), GLEntry.credit), else_=0)
                ),
                0,
            ).label("total_credit"),
        )
        .join(Accounts, GLEntry.account_id == Accounts.id)
        .where(GLEntry.company == company_id)
        .where(GLEntry.ledger_id == ledger_id)
        .where(GLEntry.posting_date <= date_to)
        .where(*effective_gl_scope(date_to))
        .group_by(GLEntry.account_id, Accounts.code, Accounts.name)
        .having(
            or_(
                func.sum(case((GLEntry.posting_date < date_from, GLEntry.debit - GLEntry.credit), else_=0)) != 0,
                func.sum(
                    case((and_(GLEntry.posting_date >= date_from, GLEntry.posting_date <= date_to), GLEntry.debit), else_=0)
                )
                != 0,
                func.sum(
                    case((and_(GLEntry.posting_date >= date_from, GLEntry.posting_date <= date_to), GLEntry.credit), else_=0)
                )
                != 0,
            )
        )
    )

    total = database.session.execute(database.select(func.count()).select_from(query.subquery())).scalar() or 0

    rows = database.session.execute(query.order_by(Accounts.code).offset((_page - 1) * _page_size).limit(_page_size)).all()

    items = []
    for r in rows:
        opening = Decimal(str(r.opening_balance))
        debit = Decimal(str(r.total_debit))
        credit = Decimal(str(r.total_credit))
        ending = opening + debit - credit
        items.append(
            {
                "account_id": r.account_id,
                "account_code": r.code,
                "account_name": r.name,
                "opening_balance": str(opening),
                "total_debit": str(debit),
                "total_credit": str(credit),
                "ending_balance": str(ending),
                "balance": str(abs(ending)),
            }
        )

    result = PaginatedResult(
        page=_page,
        page_size=_page_size,
        total_items=total,
        items=items,
    )
    response = result.to_dict()
    response["currency"] = ledger_currency
    response["provenance"] = {
        "company_id": company_id,
        "ledger_id": ledger_id,
        "currency": ledger_currency,
        "date_from": date_from,
        "date_to": date_to,
        "completeness": {"truncated": response["has_next_page"]},
    }
    return response


@lru_cache(maxsize=2)
def _ledger_statements(filter_account: bool) -> tuple[Any, Any]:
    """Reutiliza el SQL del mayor con y sin cuenta, sin retener datos de la solicitud."""
    from cacao_accounting.cancellation_scope import effective_gl_scope

    cutoff: Any = bindparam("end_date")
    query = database.select(
        GLEntry.id,
        GLEntry.posting_date,
        GLEntry.account_id,
        GLEntry.debit,
        GLEntry.credit,
        GLEntry.debit_in_account_currency,
        GLEntry.credit_in_account_currency,
        GLEntry.exchange_rate,
        GLEntry.account_currency,
        GLEntry.company_currency,
        GLEntry.voucher_type,
        GLEntry.voucher_id,
        GLEntry.document_no,
        GLEntry.remarks,
        GLEntry.cost_center_code,
        GLEntry.unit_code,
        GLEntry.project_code,
        GLEntry.party_type,
        GLEntry.party_id,
    ).where(
        GLEntry.company == bindparam("company_id"),
        GLEntry.ledger_id == bindparam("book_id"),
        GLEntry.posting_date >= bindparam("start_date"),
        GLEntry.posting_date <= cutoff,
        *effective_gl_scope(cutoff),
    )
    if filter_account:
        query = query.where(GLEntry.account_id == bindparam("selected_account"))
    count = query.with_only_columns(func.count(), maintain_column_froms=True)
    page = query.order_by(GLEntry.posting_date, GLEntry.created, GLEntry.id).offset(bindparam("skip")).limit(bindparam("size"))
    return count, page


@query_tool(
    name="accounting.get_general_ledger",
    description=_l("Consulta los movimientos del libro mayor por cuenta."),
    required_module="accounting",
    required_permission=_PERM_ACCOUNTING_REPORTS_READ,
    max_date_range_months=12,
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "ledger_id": {"type": "string"},
            "account_id": {"type": "string"},
            "date_from": {"type": "string", "format": "date"},
            "date_to": {"type": "string", "format": "date"},
            "page": {"type": "integer", "default": 1},
            "page_size": {"type": "integer", "default": 100, "maximum": 500},
        },
        "required": ["company_id", "ledger_id", "date_from", "date_to"],
    },
)
def get_general_ledger(
    *,
    context: QueryContext,
    company_id: str,
    ledger_id: str,
    account_id: str | None = None,
    date_from: str,
    date_to: str,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Consulta los movimientos del libro mayor por cuenta y rango de fechas."""
    validate_permission(
        context,
        required_permission=_PERM_ACCOUNTING_REPORTS_READ,
        required_module="accounting",
        company_id=company_id,
    )

    ledger_currency = database.session.execute(
        database.select(Book.currency).where(
            Book.id == ledger_id,
            Book.entity == company_id,
            Book.status == "activo",
        )
    ).scalar_one_or_none()
    if not ledger_currency:
        raise ValueError(_("El libro contable requiere una moneda funcional configurada."))

    _page, _page_size = paginate(page, page_size)
    count, statement = _ledger_statements(bool(account_id))
    params = {
        "company_id": company_id,
        "book_id": ledger_id,
        "start_date": date.fromisoformat(date_from),
        "end_date": date.fromisoformat(date_to),
    }
    if account_id:
        params["selected_account"] = account_id
    total = database.session.scalar(count, params) or 0
    rows = database.session.execute(statement, {**params, "skip": (_page - 1) * _page_size, "size": _page_size})

    items = [
        {
            "id": e.id,
            "posting_date": e.posting_date.isoformat() if e.posting_date else None,
            "account_id": e.account_id,
            "debit": str(e.debit),
            "credit": str(e.credit),
            "debit_in_account_currency": str(e.debit_in_account_currency) if e.debit_in_account_currency else None,
            "credit_in_account_currency": str(e.credit_in_account_currency) if e.credit_in_account_currency else None,
            "exchange_rate": str(e.exchange_rate) if e.exchange_rate else None,
            "account_currency": e.account_currency,
            "company_currency": e.company_currency,
            "voucher_type": e.voucher_type,
            "voucher_id": e.voucher_id,
            "document_no": e.document_no,
            "remarks": e.remarks,
            "cost_center_code": e.cost_center_code,
            "unit_code": e.unit_code,
            "project_code": e.project_code,
            "party_type": e.party_type,
            "party_id": e.party_id,
        }
        for e in rows
    ]

    result = PaginatedResult(
        page=_page,
        page_size=_page_size,
        total_items=total,
        items=items,
    )
    response = result.to_dict()
    response["currency"] = ledger_currency
    response["provenance"] = {
        "company_id": company_id,
        "ledger_id": ledger_id,
        "currency": ledger_currency,
        "date_from": date_from,
        "date_to": date_to,
        "completeness": {"truncated": response["has_next_page"]},
    }
    return response
