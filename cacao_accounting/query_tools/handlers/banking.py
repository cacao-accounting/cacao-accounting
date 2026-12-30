# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Handlers de consultas bancarias: cuentas y transacciones."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from typing import Any

from sqlalchemy import bindparam, case, func

from cacao_accounting.database import BankAccount, BankTransaction, Bank, GLEntry, database
from cacao_accounting.ledger_queries import exclude_cancelled_gl_entries, primary_ledger_id
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.decorators import query_tool
from cacao_accounting.query_tools.pagination import (
    PaginatedResult,
    paginate,
)
from cacao_accounting.query_tools.permissions import validate_permission
from cacao_accounting.query_tools.report_currency import currency_completeness
from cacao_accounting.i18n import _l

_PERM_BANKING_REPORTS_READ = "banking.reports.read"


def _get_gl_balances(company_id: str, bank_account_ids: list[str]) -> dict[str, Any]:
    """Calcula saldos en la moneda propia de cada cuenta bancaria.

    ``GLEntry.debit``/``credit`` están en moneda base de la compañía. Cuando la
    cuenta bancaria usa otra moneda, el saldo debe tomar el importe en moneda de
    cuenta para no etiquetar un valor base como si fuera de la cuenta (#1560).
    """
    if not bank_account_ids:
        return {}

    account_currencies: dict[str, str | None] = dict(
        database.session.execute(
            database.select(BankAccount.id, BankAccount.currency).where(
                BankAccount.id.in_(bank_account_ids), BankAccount.company == company_id
            )
        ).all()
    )
    entry_currency = case(
        (
            GLEntry.debit_in_account_currency.is_not(None) & (GLEntry.debit > 0),
            GLEntry.account_currency,
        ),
        (
            GLEntry.credit_in_account_currency.is_not(None) & (GLEntry.credit > 0),
            GLEntry.account_currency,
        ),
        else_=GLEntry.company_currency,
    )
    account_amount = func.coalesce(GLEntry.debit_in_account_currency, GLEntry.debit) - func.coalesce(
        GLEntry.credit_in_account_currency, GLEntry.credit
    )
    balance_query = exclude_cancelled_gl_entries(
        database.select(
            GLEntry.bank_account_id,
            entry_currency.label("currency"),
            func.coalesce(func.sum(account_amount), 0).label("balance"),
        )
    ).where(
        GLEntry.company == company_id,
        GLEntry.bank_account_id.in_(bank_account_ids),
    )
    ledger_id = primary_ledger_id(company_id)
    if ledger_id:
        balance_query = balance_query.where(GLEntry.ledger_id == ledger_id)

    balance_rows = database.session.execute(balance_query.group_by(GLEntry.bank_account_id, entry_currency)).all()
    balances: dict[str, Any] = {}
    for row in balance_rows:
        if row.currency == account_currencies.get(row.bank_account_id):
            balances[row.bank_account_id] = row.balance
    return balances


@query_tool(
    name="banking.get_accounts",
    description=_l("Lista las cuentas bancarias de una compañía."),
    required_module="cash",
    required_permission=_PERM_BANKING_REPORTS_READ,
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "page": {"type": "integer", "default": 1},
            "page_size": {"type": "integer", "default": 100, "maximum": 500},
        },
        "required": ["company_id"],
    },
)
def get_banking_accounts(
    *,
    context: QueryContext,
    company_id: str,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Lista las cuentas bancarias de una compañía."""
    validate_permission(
        context,
        required_permission=_PERM_BANKING_REPORTS_READ,
        required_module="cash",
        company_id=company_id,
    )

    _page, _page_size = paginate(page, page_size)

    query = (
        database.select(BankAccount, Bank.name.label("bank_name"))
        .join(Bank, BankAccount.bank_id == Bank.id)
        .where(BankAccount.company == company_id)
    )

    total = database.session.execute(database.select(func.count()).select_from(query.subquery())).scalar() or 0

    rows = database.session.execute(
        query.order_by(Bank.name, BankAccount.account_no).offset((_page - 1) * _page_size).limit(_page_size)
    ).all()

    balances_by_account = _get_gl_balances(company_id, [row.BankAccount.id for row in rows])

    items = [
        {
            "id": r.BankAccount.id,
            "bank_name": r.bank_name,
            "account_number": r.BankAccount.account_no,
            "account_type": r.BankAccount.account_name,
            "currency": r.BankAccount.currency,
            "balance": str(balances_by_account.get(r.BankAccount.id, 0)),
            "status": r.BankAccount.status,
        }
        for r in rows
    ]

    result = PaginatedResult(
        page=_page,
        page_size=_page_size,
        total_items=total,
        items=items,
    )
    response = result.to_dict()
    response["provenance"] = {
        "company_id": company_id,
        "completeness": currency_completeness(
            items,
            (("balance", "currency"),),
            truncated=response["has_next_page"],
        ),
    }
    return response


@lru_cache(maxsize=8)
def _transaction_statements(bank_account_id: bool, date_from: bool, date_to: bool) -> tuple[Any, Any]:
    """Reutiliza las ocho combinaciones de filtros sin almacenar movimientos bancarios."""
    query = (
        database.select(
            BankTransaction.id,
            BankTransaction.posting_date,
            BankTransaction.description,
            BankTransaction.deposit,
            BankTransaction.withdrawal,
            BankTransaction.reference_number,
            BankTransaction.is_reconciled,
            BankAccount.currency,
        )
        .join(BankAccount, BankTransaction.bank_account_id == BankAccount.id)
        .where(BankAccount.company == bindparam("company_id"))
    )

    if bank_account_id:
        query = query.where(BankTransaction.bank_account_id == bindparam("account"))
    if date_from:
        query = query.where(BankTransaction.posting_date >= bindparam("start_date"))
    if date_to:
        query = query.where(BankTransaction.posting_date <= bindparam("end_date"))

    count = query.with_only_columns(func.count(), maintain_column_froms=True)
    page = (
        query.order_by(BankTransaction.posting_date.desc(), BankTransaction.id)
        .offset(bindparam("skip"))
        .limit(bindparam("size"))
    )
    return count, page


@query_tool(
    name="banking.get_transactions",
    description=_l("Consulta movimientos bancarios."),
    required_module="cash",
    required_permission=_PERM_BANKING_REPORTS_READ,
    max_date_range_months=12,
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "bank_account_id": {"type": "string"},
            "date_from": {"type": "string", "format": "date"},
            "date_to": {"type": "string", "format": "date"},
            "page": {"type": "integer", "default": 1},
            "page_size": {"type": "integer", "default": 100, "maximum": 500},
        },
        "required": ["company_id"],
    },
)
def get_banking_transactions(
    *,
    context: QueryContext,
    company_id: str,
    bank_account_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Consulta movimientos bancarios con filtros opcionales por cuenta y fechas."""
    validate_permission(
        context,
        required_permission=_PERM_BANKING_REPORTS_READ,
        required_module="cash",
        company_id=company_id,
    )

    _page, _page_size = paginate(page, page_size)

    count, statement = _transaction_statements(bool(bank_account_id), bool(date_from), bool(date_to))
    params: dict[str, Any] = {"company_id": company_id}
    if bank_account_id:
        params["account"] = bank_account_id
    if date_from:
        params["start_date"] = date.fromisoformat(date_from)
    if date_to:
        params["end_date"] = date.fromisoformat(date_to)
    total = database.session.scalar(count, params) or 0
    rows = database.session.execute(statement, {**params, "skip": (_page - 1) * _page_size, "size": _page_size})

    items = [
        {
            "id": r.id,
            "posting_date": r.posting_date.isoformat() if r.posting_date else None,
            "description": r.description,
            "debit": str(r.deposit) if r.deposit else None,
            "credit": str(r.withdrawal) if r.withdrawal else None,
            "currency": r.currency,
            "exchange_rate": None,
            "reference": r.reference_number,
            "reconciled": r.is_reconciled,
        }
        for r in rows
    ]

    result = PaginatedResult(
        page=_page,
        page_size=_page_size,
        total_items=total,
        items=items,
    )
    response = result.to_dict()
    response["provenance"] = {
        "company_id": company_id,
        "filters": {"bank_account_id": bank_account_id, "date_from": date_from, "date_to": date_to},
        "completeness": currency_completeness(
            items,
            (("debit", "currency"), ("credit", "currency")),
            truncated=response["has_next_page"],
        ),
    }
    return response
