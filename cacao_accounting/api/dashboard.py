# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""API para el dashboard ejecutivo de la aplicación."""

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import case, extract, func, literal, or_, select
from sqlalchemy.orm import selectinload

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database import (
    Accounts,
    AccountingPeriod,
    BankAccount,
    BankTransaction,
    Book,
    CompanyParty,
    Entity,
    GLEntry,
    Item,
    Party,
    PaymentEntry,
    PurchaseInvoice,
    PurchaseOrder,
    SalesInvoice,
    StockBin,
    StockLedgerEntry,
    Warehouse,
    database,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.document_flow.service import compute_outstanding_amount
from cacao_accounting.document_flow.status import calculate_document_status
from cacao_accounting.i18n import _
from cacao_accounting.modulos import (
    MODULE_ACCOUNTING,
    MODULE_BANKS,
    MODULE_INVENTORY,
    MODULE_PURCHASES,
    MODULE_SALES,
)
from cacao_accounting.ledger_queries import (
    exclude_cancelled_gl_entries,
    exclude_cancelled_stock_entries,
    primary_ledger_id,
)
from cacao_accounting.reportes.services import COST_ACCOUNT_TYPES, normalize_account_classification

dashboard_api = Blueprint("dashboard_api", __name__)

INCOME_CLASSIFICATIONS = {"income", "ingreso", "ingresos"}
EXPENSE_CLASSIFICATIONS = {"cost", "costo", "costos", "expense", "gasto", "gastos"}


@dashboard_api.route("/api/dashboard/data")
@login_required
def get_dashboard_data():
    """Devuelve los datos necesarios para renderizar el dashboard modular."""
    company_code = request.args.get("company")
    period_id = request.args.get("period")

    if not company_code:
        return jsonify({"error": _("Se requiere el parámetro 'company'")}), 400

    company = database.session.execute(database.select(Entity).where(Entity.code == company_code)).scalar_one_or_none()
    if company is None:
        return jsonify({"error": _("Compañía no encontrada")}), 404

    if not user_can_access_company(current_user, company):
        return jsonify({"error": _("No tiene acceso a la compañía seleccionada")}), 403

    period = _resolve_period(period_id, company)
    if period_id and period is None:
        return jsonify({"error": _("Periodo contable no encontrado para la compañía")}), 404

    start_date = period.start if period else None
    end_date = period.end if period else None
    sections = _dashboard_sections(company, start_date, end_date)

    return jsonify(
        {
            "company": {
                "id": company.id,
                "code": company.code,
                "name": company.name or company.company_name,
                "currency": company.currency,
            },
            "period": _period_payload(period),
            "sections": sections,
        }
    )


def user_can_access_company(user: Any, company: Entity | None) -> bool:
    """Validate authenticated access to a company through its explicit grant."""
    if company is None or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "active", False) is not True:
        return False
    if getattr(company, "enabled", None) is False:
        return False
    company_code = str(company.code)
    for module_name in (MODULE_ACCOUNTING, MODULE_BANKS, MODULE_PURCHASES, MODULE_INVENTORY, MODULE_SALES):
        module_id = obtener_id_modulo_por_nombre(module_name)
        permissions = Permisos(modulo=module_id, usuario=user.id)
        if permissions.consultar and permissions.tiene_acceso_compania(company_code):
            return True
    return False


def _resolve_period(period_id: str | None, company: Entity) -> AccountingPeriod | None:
    """Devuelve el periodo solicitado si pertenece a la compañía."""
    if not period_id:
        return None
    return database.session.query(AccountingPeriod).filter_by(id=period_id, entity=company.code).one_or_none()


def _period_payload(period: AccountingPeriod | None) -> dict[str, Any] | None:
    """Serializa el periodo activo del dashboard."""
    if period is None:
        return None
    return {
        "id": period.id,
        "name": period.name,
        "start": period.start.isoformat(),
        "end": period.end.isoformat(),
    }


def _dashboard_sections(
    company: Entity,
    start_date: date | None,
    end_date: date | None,
) -> dict[str, dict[str, Any]]:
    """Construye las secciones uniformes del dashboard."""
    company_code = str(company.code)
    currency = str(company.currency or "USD")
    return {
        "accounting": _section_or_hidden(
            MODULE_ACCOUNTING,
            company_code,
            _("Contabilidad"),
            _("Resumen financiero del periodo seleccionado."),
            lambda: get_accounting_data(
                company_code,
                currency,
                start_date,
                end_date,
                include_pending_vouchers=_has_module_access(MODULE_BANKS, company_code),
            ),
        ),
        "banks": _section_or_hidden(
            MODULE_BANKS,
            company_code,
            _("Bancos"),
            _("Saldos, conciliaciones y pagos en proceso."),
            lambda: get_banks_data(company_code, currency, start_date, end_date),
        ),
        "purchases": _section_or_hidden(
            MODULE_PURCHASES,
            company_code,
            _("Compras"),
            _("Facturas, órdenes abiertas y cuentas por pagar."),
            lambda: get_purchases_data(company_code, currency, start_date, end_date),
        ),
        "inventory": _section_or_hidden(
            MODULE_INVENTORY,
            company_code,
            _("Inventario"),
            _("Existencias, bodegas y movimientos recientes."),
            lambda: get_inventory_data(company_code, currency, start_date, end_date),
        ),
        "sales": _section_or_hidden(
            MODULE_SALES,
            company_code,
            _("Ventas"),
            _("Facturación, cobranza y comportamiento comercial."),
            lambda: get_sales_data(company_code, currency, start_date, end_date),
        ),
    }


def _section_or_hidden(
    module_name: str,
    company: str,
    title: str,
    subtitle: str,
    loader: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Devuelve una sección visible o una sección oculta uniforme."""
    if not _has_module_access(module_name, company):
        return _hidden_section(title, subtitle)
    section = loader()
    section["visible"] = True
    section["title"] = title
    section["subtitle"] = subtitle
    section["badge"] = ""
    return section


def _has_module_access(module_name: str, company: str | None = None) -> bool:
    """Indica si el usuario actual puede consultar un módulo."""
    module_id = obtener_id_modulo_por_nombre(module_name)
    permissions = Permisos(modulo=module_id, usuario=current_user.id)
    if not permissions.consultar:
        return False
    # #1828: incluso el administrador se limita a sus compañías asignadas en
    # Cloud; en Desktop ``tiene_acceso_compania`` conserva su acceso único.
    return permissions.tiene_acceso_compania(company)


def _hidden_section(title: str, subtitle: str) -> dict[str, Any]:
    """Representa una sección sin permisos sin exponer datos."""
    return {
        "visible": False,
        "title": title,
        "subtitle": subtitle,
        "badge": _("Oculto por permisos"),
        "kpis": {},
        "charts": {},
        "tables": {},
        "actions": [],
        "empty_state": _("No tiene permisos para ver esta sección."),
    }


def get_accounting_data(
    company: str,
    currency: str,
    start_date: date | None,
    end_date: date | None,
    *,
    include_pending_vouchers: bool = True,
) -> dict[str, Any]:
    """Obtiene métricas contables desde el GL."""
    balances = _income_expense_balances(company, start_date, end_date)
    income = balances["income"]
    expenses = balances["expenses"]
    profit = income - expenses
    journal_entries = (
        _gl_query(company, start_date, end_date).with_entities(GLEntry.voucher_type, GLEntry.voucher_id).distinct().count()
    )
    kpis: dict[str, Any] = {
        "income": _money_kpi(_("Ingresos"), income, currency),
        "expenses": _money_kpi(_("Gastos"), expenses, currency),
        "profit": _money_kpi(_("Utilidad"), profit, currency),
    }
    if include_pending_vouchers:
        kpis["pending_vouchers"] = _count_kpi(_("Pendientes"), _count_model(PaymentEntry, company, docstatus=0))

    return {
        "kpis": kpis,
        "charts": {"monthly_result": _accounting_monthly_result(company, start_date, end_date)},
        "tables": {
            "summary": [
                {"label": _("Ingresos"), "amount": _numeric(income), "currency": currency},
                {"label": _("Gastos"), "amount": _numeric(expenses), "currency": currency},
                {"label": _("Utilidad"), "amount": _numeric(profit), "currency": currency},
                {"label": _("Asientos del periodo"), "amount": journal_entries, "currency": ""},
            ]
        },
        "actions": [
            {"label": _("Nuevo comprobante"), "url": "/accounting/journal/new"},
            {"label": _("Estado de resultados"), "url": "/reports/income-statement"},
            {"label": _("Balance general"), "url": "/reports/balance-sheet"},
            {"label": _("Flujo de efectivo"), "url": "/reports/cash-flow"},
        ],
        "empty_state": _("No hay movimientos contables en el periodo seleccionado."),
    }


def _purchase_order_lines_fully_served(order: PurchaseOrder) -> bool:
    """Indica si cada línea ya fue recibida y facturada en su UOM base.

    Los campos ``received_qty`` y ``billed_qty`` son el estado operativo por
    línea que usan los reportes de compras. Una orden sin líneas no se
    considera servida.
    """
    items = list(order.items or [])
    if not items:
        return False
    for item in items:
        ordered = Decimal(str(item.qty_in_base_uom or item.qty or 0))
        if ordered <= 0:
            return False
        received = Decimal(str(item.received_qty or 0))
        billed = Decimal(str(item.billed_qty or 0))
        if received < ordered or billed < ordered:
            return False
    return True


def _open_purchase_orders(company: str) -> int:
    """Cuenta órdenes aprobadas cuyo flujo documental sigue abierto."""
    orders = (
        database.session.execute(
            select(PurchaseOrder).options(selectinload(PurchaseOrder.items)).filter_by(company=company, docstatus=1)
        )
        .scalars()
        .all()
    )

    def _is_open(order: PurchaseOrder) -> bool:
        if str(getattr(order, "status", "") or "").lower() in {"closed", "cancelled"}:
            return False
        if calculate_document_status("purchase_order", order).code == "completed":
            return False
        return not _purchase_order_lines_fully_served(order)

    return sum(1 for order in orders if _is_open(order))


def get_banks_data(
    company: str,
    currency: str,
    start_date: date | None,
    end_date: date | None,
) -> dict[str, Any]:
    """Obtiene saldos bancarios, conciliaciones y pagos pendientes."""
    accounts = database.session.query(BankAccount).filter_by(company=company, is_active=True, account_kind="bank").all()
    base_balances, bank_balances, base_currency = _bank_balances(company, accounts, currency)
    cash_accounts = (
        database.session.query(Accounts)
        .filter_by(entity=company, account_type="cash", group=False, active=True, enabled=True)
        .order_by(Accounts.code.asc())
        .all()
    )
    cash_balances, cash_base_balances = _cash_account_balances(company, cash_accounts)
    combined_base_balances: dict[str | None, Decimal] = dict(base_balances)
    combined_base_balances.update(cash_base_balances)
    account_ids = [account.id for account in accounts]
    unreconciled = _bank_transactions_query(account_ids, start_date, end_date).filter_by(is_reconciled=False).count()
    pending_payments = _document_query(PaymentEntry, company, start_date, end_date).filter_by(docstatus=0).count()
    cash_gl_ids = [account.id for account in cash_accounts]
    total_balance = sum(
        (
            balance
            for account_id, balance in combined_base_balances.items()
            if account_id in _gl_account_ids_for_dashboard(accounts, cash_gl_ids)
        ),
        Decimal("0"),
    )
    account_rows = [
        {
            "name": account.account_name,
            "account_no": account.account_no,
            "balance": _bank_account_balance(account, bank_balances),
            "currency": account.currency or currency,
        }
        for account in accounts
    ]
    account_rows.extend(
        {
            "name": account.name,
            "account_no": account.code,
            "balance": _cash_account_balance(account, cash_balances),
            "currency": account.currency or base_currency,
        }
        for account in cash_accounts
    )

    return {
        "kpis": {
            "balance": _money_kpi(_("Saldo bancario"), total_balance, base_currency),
            "accounts": _count_kpi(_("Cuentas activas"), len(account_rows)),
            "unreconciled": _count_kpi(_("Sin conciliar"), unreconciled),
            "pending_payments": _count_kpi(_("Pagos pendientes"), pending_payments),
        },
        "charts": {},
        "tables": {
            "account_balances": account_rows,
            "recent_movements": _recent_bank_movements(account_ids, start_date, end_date, currency),
        },
        "actions": [
            {"label": _("Nuevo pago"), "url": "/cash_management/payment/new"},
            {"label": _("Conciliar bancos"), "url": "/cash_management/bank-reconciliation"},
            {"label": _("Resumen bancario"), "url": "/reports/bank-balance-summary"},
        ],
        "empty_state": _("No hay cuentas bancarias activas para esta compañía."),
    }


def get_purchases_data(
    company: str,
    currency: str,
    start_date: date | None,
    end_date: date | None,
) -> dict[str, Any]:
    """Obtiene métricas de compras y cuentas por pagar."""
    invoices = _document_query(PurchaseInvoice, company, start_date, end_date).filter_by(docstatus=1)
    total = _sum_signed_documents(invoices, PurchaseInvoice)
    outstanding = _sum_document_field(
        PurchaseInvoice,
        company,
        "base_outstanding_amount",
        "outstanding_amount",
        include_returns=True,
    )
    open_orders = _open_purchase_orders(company)
    suppliers = _active_parties(company, "supplier")

    return {
        "kpis": {
            "total": _money_kpi(_("Compras"), total, currency),
            "outstanding": _money_kpi(_("Por pagar"), outstanding, currency),
            "open_orders": _count_kpi(_("Órdenes abiertas"), open_orders),
            "suppliers": _count_kpi(_("Proveedores activos"), suppliers),
        },
        "charts": {},
        "tables": {
            "recent_invoices": _recent_purchase_invoices(company, start_date, end_date, currency),
            "payables": _payable_invoices(company, currency),
        },
        "actions": [
            {"label": _("Nueva factura"), "url": "/buying/purchase-invoice/new"},
            {"label": _("Nueva orden"), "url": "/buying/purchase-order/new"},
            {"label": _("Cuentas por pagar"), "url": "/reports/accounts-payable"},
        ],
        "empty_state": _("No hay compras en el periodo seleccionado."),
    }


def get_inventory_data(
    company: str,
    currency: str,
    start_date: date | None,
    end_date: date | None,
) -> dict[str, Any]:
    """Obtiene métricas de inventario basadas en StockBin y StockLedgerEntry."""
    bins = database.session.query(StockBin).filter_by(company=company)
    inventory_value = Decimal(str(bins.with_entities(func.sum(StockBin.stock_value)).scalar() or 0))
    active_warehouses = database.session.query(Warehouse).filter_by(company=company, is_active=True).count()
    stocked_items = (
        bins.filter(StockBin.actual_qty != 0).with_entities(database.func.count(StockBin.item_code.distinct())).scalar() or 0
    )
    movements = _stock_movements_query(company, start_date, end_date).count()

    return {
        "kpis": {
            "value": _money_kpi(_("Valor inventario"), inventory_value, currency),
            "warehouses": _count_kpi(_("Bodegas activas"), active_warehouses),
            "stocked_items": _count_kpi(_("Ítems con existencia"), stocked_items),
            "movements": _count_kpi(_("Movimientos"), movements),
        },
        "charts": {},
        "tables": {
            "lowest_stock_items": _lowest_stock_items(company),
            "recent_movements": _recent_stock_movements(company, start_date, end_date),
        },
        "actions": [
            {"label": _("Movimiento"), "url": "/inventory/stock-entry/new"},
            {"label": _("Conciliación"), "url": "/inventory/stock-entry/reconciliation/new"},
            {"label": _("Valuación"), "url": "/reports/inventory-valuation"},
        ],
        "empty_state": _("No hay existencias o movimientos de inventario."),
    }


def get_sales_data(
    company: str,
    currency: str,
    start_date: date | None,
    end_date: date | None,
) -> dict[str, Any]:
    """Obtiene métricas de ventas, cobranza y clientes."""
    invoices = _document_query(SalesInvoice, company, start_date, end_date).filter_by(docstatus=1)
    sales_total = _sum_signed_documents(invoices, SalesInvoice)
    receivables = _sum_document_field(SalesInvoice, company, "base_outstanding_amount", "outstanding_amount")
    invoice_count = invoices.count()
    customers = _active_parties(company, "customer")

    return {
        "kpis": {
            "sales": _money_kpi(_("Ventas"), sales_total, currency),
            "receivables": _money_kpi(_("Por cobrar"), receivables, currency),
            "invoices": _count_kpi(_("Facturas emitidas"), invoice_count),
            "customers": _count_kpi(_("Clientes activos"), customers),
        },
        "charts": {"trend": _sales_trend(company, start_date, end_date)},
        "tables": {
            "top_customers": _top_customers(company, start_date, end_date, currency),
            "recent_invoices": _recent_sales_invoices(company, start_date, end_date, currency),
        },
        "actions": [
            {"label": _("Nueva factura"), "url": "/sales/sales-invoice/new"},
            {"label": _("Nueva orden"), "url": "/sales/sales-order/new"},
            {"label": _("Cuentas por cobrar"), "url": "/reports/accounts-receivable"},
        ],
        "empty_state": _("No hay ventas en el periodo seleccionado."),
    }


def _gl_query(company: str, start_date: date | None, end_date: date | None):
    """Crea query base de GL filtrada por compañía y fechas."""
    query = exclude_cancelled_gl_entries(database.session.query(GLEntry).filter_by(company=company))
    ledger_id = primary_ledger_id(company)
    if ledger_id:
        query = query.filter(GLEntry.ledger_id == ledger_id)
    if start_date and end_date:
        query = query.filter(GLEntry.posting_date >= start_date, GLEntry.posting_date <= end_date)
    return query


def _document_query(model: Any, company: str, start_date: date | None, end_date: date | None):
    """Crea query base de documento filtrada por compañía y fechas."""
    query = database.session.query(model).filter_by(company=company)
    if start_date and end_date:
        query = query.filter(model.posting_date >= start_date, model.posting_date <= end_date)
    return query


def _stock_movements_query(company: str, start_date: date | None, end_date: date | None):
    """Crea query base de movimientos de inventario."""
    query = exclude_cancelled_stock_entries(database.session.query(StockLedgerEntry).filter_by(company=company))
    if start_date and end_date:
        query = query.filter(StockLedgerEntry.posting_date >= start_date, StockLedgerEntry.posting_date <= end_date)
    return query


def _income_expense_balances(
    company: str,
    start_date: date | None,
    end_date: date | None,
) -> dict[str, Decimal]:
    """Calcula ingresos y gastos por clasificación de cuenta."""
    query = (
        database.session.query(
            Accounts.classification,
            Accounts.account_type,
            func.sum(GLEntry.debit - GLEntry.credit).label("balance"),
        )
        .join(GLEntry, Accounts.id == GLEntry.account_id)
        .filter(GLEntry.company == company, Accounts.entity == company)
        .filter(
            or_(
                func.lower(Accounts.classification).in_(INCOME_CLASSIFICATIONS | EXPENSE_CLASSIFICATIONS),
                func.lower(Accounts.account_type).in_(COST_ACCOUNT_TYPES),
            )
        )
    )
    query = exclude_cancelled_gl_entries(query)
    ledger_id = primary_ledger_id(company)
    if ledger_id:
        query = query.filter(GLEntry.ledger_id == ledger_id)
    if start_date and end_date:
        query = query.filter(GLEntry.posting_date >= start_date, GLEntry.posting_date <= end_date)
    results = query.group_by(Accounts.classification, Accounts.account_type).all()
    income = Decimal("0")
    expenses = Decimal("0")
    for result in results:
        balance = Decimal(result.balance or 0)
        classification = normalize_account_classification(result.classification, result.account_type)
        if classification in {"income", "ingreso"}:
            income += -balance
        elif classification in {"cost", "costo", "expense", "gasto"}:
            expenses += balance
    return {"income": income, "expenses": expenses}


def _accounting_monthly_result(
    company: str,
    start_date: date | None,
    end_date: date | None,
) -> list[dict[str, str | int]]:
    """Devuelve ingresos y gastos agrupados por año y mes."""
    query = (
        database.session.query(
            extract("year", GLEntry.posting_date).label("year"),
            extract("month", GLEntry.posting_date).label("month"),
            Accounts.classification,
            Accounts.account_type,
            func.sum(GLEntry.debit - GLEntry.credit).label("balance"),
        )
        .join(Accounts, Accounts.id == GLEntry.account_id)
        .filter(GLEntry.company == company, Accounts.entity == company)
        .filter(
            or_(
                func.lower(Accounts.classification).in_(INCOME_CLASSIFICATIONS | EXPENSE_CLASSIFICATIONS),
                func.lower(Accounts.account_type).in_(COST_ACCOUNT_TYPES),
            )
        )
    )
    query = exclude_cancelled_gl_entries(query)
    ledger_id = primary_ledger_id(company)
    if ledger_id:
        query = query.filter(GLEntry.ledger_id == ledger_id)
    if start_date and end_date:
        query = query.filter(GLEntry.posting_date >= start_date, GLEntry.posting_date <= end_date)
    rows = query.group_by("year", "month", Accounts.classification, Accounts.account_type).order_by("year", "month").all()
    periods: dict[tuple[int, int], dict[str, str | int]] = {}
    for row in rows:
        if row.year is None or row.month is None:
            continue
        try:
            year = int(float(row.year))
            month = int(float(row.month))
        except (ValueError, TypeError):
            continue
        payload = periods.setdefault((year, month), {"year": year, "month": month, "income": "0", "expenses": "0"})
        balance = Decimal(str(row.balance or 0))
        classification = normalize_account_classification(row.classification, row.account_type)
        if classification in {"income", "ingreso"}:
            payload["income"] = _numeric(Decimal(str(payload["income"])) - balance)
        elif classification in {"cost", "costo", "expense", "gasto"}:
            payload["expenses"] = _numeric(Decimal(str(payload["expenses"])) + balance)
    return list(periods.values())


def _bank_balances(
    company: str, accounts: list[BankAccount], default_currency: str
) -> tuple[dict[str | None, Decimal], dict[str, Decimal], str]:
    """Obtiene el saldo de GL y el saldo atribuido a cada cuenta bancaria.

    Las partidas con ``GLEntry.bank_account_id`` se atribuyen por identidad,
    por lo que dos cuentas que comparten cuenta GL y moneda no duplican el
    saldo. Las partidas legacy sin esa referencia se suman a la identidad
    cuando la pareja (cuenta GL, moneda) pertenece a una única cuenta bancaria;
    si es compartida, el importe queda sin atribuir y solo suma en el total.
    """
    ledger_id = primary_ledger_id(company)
    base_currency = default_currency
    if ledger_id:
        book = database.session.get(Book, ledger_id)
        if book is not None and book.currency:
            base_currency = book.currency
    gl_account_ids = [account.gl_account_id for account in accounts if account.gl_account_id]
    if not gl_account_ids:
        return {}, {}, base_currency
    bank_account_ids = [account.id for account in accounts if account.gl_account_id]
    pair_usage = _bank_account_pair_usage(company, default_currency)

    base_query = (
        database.session.query(GLEntry.account_id, func.sum(GLEntry.debit - GLEntry.credit))
        .filter(GLEntry.account_id.in_(gl_account_ids), GLEntry.company == company)
        .group_by(GLEntry.account_id)
    )
    base_query = _scope_bank_balance_query(base_query, ledger_id)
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
    amount = func.sum(  # pylint: disable=assignment-from-no-return
        func.coalesce(GLEntry.debit_in_account_currency, GLEntry.debit)
        - func.coalesce(GLEntry.credit_in_account_currency, GLEntry.credit)
    )
    direct_query = (
        database.session.query(
            GLEntry.bank_account_id,
            entry_currency.label("balance_currency"),
            amount,
        )
        .filter(
            GLEntry.bank_account_id.in_(bank_account_ids),
            GLEntry.account_id.in_(gl_account_ids),
            GLEntry.company == company,
        )
        .group_by(GLEntry.bank_account_id, entry_currency)
    )
    direct_query = _scope_bank_balance_query(direct_query, ledger_id)
    legacy_query = (
        database.session.query(
            GLEntry.account_id,
            entry_currency.label("balance_currency"),
            amount,
        )
        .filter(
            GLEntry.bank_account_id.is_(None),
            GLEntry.account_id.in_(gl_account_ids),
            GLEntry.company == company,
        )
        .group_by(GLEntry.account_id, entry_currency)
    )
    legacy_query = _scope_bank_balance_query(legacy_query, ledger_id)

    direct = {(row[0], row[1]): Decimal(str(row[2] or 0)) for row in direct_query.all()}
    legacy = {(row[0], row[1]): Decimal(str(row[2] or 0)) for row in legacy_query.all()}
    bank_balances = {
        account.id: _resolve_bank_balance(account, direct, legacy, pair_usage, default_currency) for account in accounts
    }
    return (
        {row[0]: Decimal(str(row[1] or 0)) for row in base_query.all()},
        bank_balances,
        base_currency,
    )


def _bank_account_pair_usage(company: str, default_currency: str) -> dict[tuple[str, str], int]:
    """Count every company bank account when deciding whether legacy GL is ambiguous."""
    pair_usage: dict[tuple[str, str], int] = {}
    company_accounts = database.session.query(BankAccount.gl_account_id, BankAccount.currency).filter_by(company=company).all()
    for gl_account_id, account_currency in company_accounts:
        if gl_account_id:
            pair = (gl_account_id, account_currency or default_currency)
            pair_usage[pair] = pair_usage.get(pair, 0) + 1
    return pair_usage


def _resolve_bank_balance(
    account: BankAccount,
    direct: dict[tuple[str | None, str | None], Decimal],
    legacy: dict[tuple[str | None, str | None], Decimal],
    pair_usage: dict[tuple[str, str], int],
    default_currency: str,
) -> Decimal:
    """Resuelve el saldo de una cuenta sin atribuir partidas ambiguas."""
    if not account.gl_account_id:
        return Decimal("0")
    currency = account.currency or default_currency
    direct_value = direct.get((account.id, currency))
    if pair_usage.get((account.gl_account_id, currency), 0) != 1:
        return direct_value if direct_value is not None else Decimal("0")
    # A legacy row with no currency remains in the GL total, but cannot be
    # assigned safely to a currency-specific bank row.
    legacy_value = legacy.get((account.gl_account_id, currency))
    if direct_value is None and legacy_value is None:
        return Decimal("0")
    return (direct_value or Decimal("0")) + (legacy_value or Decimal("0"))


def _bank_account_balance(account: BankAccount, balances: dict[str, Decimal]) -> Decimal:
    """Devuelve el saldo atribuido a la cuenta, nunca el de otra pierna."""
    return balances.get(account.id, Decimal("0"))


def _gl_account_ids_for_dashboard(
    bank_accounts: list[BankAccount],
    cash_account_ids: list[str],
) -> set[str]:
    """Devuelve las cuentas GL incluidas en el saldo operativo del dashboard."""
    bank_gl_ids = [account.gl_account_id for account in bank_accounts if account.gl_account_id]
    return set(bank_gl_ids).union(cash_account_ids)


def _cash_account_balances(
    company: str,
    accounts: list[Accounts],
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """Calcula saldos en moneda de cuenta y moneda base por cuenta de efectivo."""
    account_ids = [account.id for account in accounts]
    if not account_ids:
        return {}, {}
    ledger_id = primary_ledger_id(company)
    # El agregado se inlinea porque func.sum es dinámico para SQLAlchemy y
    # Pylint lo interpreta como una función sin retorno (E1111).
    query = (
        database.session.query(
            GLEntry.account_id,
            func.sum(
                func.coalesce(GLEntry.debit_in_account_currency, GLEntry.debit)
                - func.coalesce(GLEntry.credit_in_account_currency, GLEntry.credit)
            ),
        )
        .filter(GLEntry.account_id.in_(account_ids), GLEntry.company == company)
        .group_by(GLEntry.account_id)
    )
    query = _scope_bank_balance_query(query, ledger_id)
    account_balances = {row[0]: Decimal(str(row[1] or 0)) for row in query.all()}

    base_query = (
        database.session.query(GLEntry.account_id, func.sum(GLEntry.debit - GLEntry.credit))
        .filter(GLEntry.account_id.in_(account_ids), GLEntry.company == company)
        .group_by(GLEntry.account_id)
    )
    base_query = _scope_bank_balance_query(base_query, ledger_id)
    base_balances = {row[0]: Decimal(str(row[1] or 0)) for row in base_query.all()}
    return account_balances, base_balances


def _cash_account_balance(account: Accounts, balances: dict[str, Decimal]) -> Decimal:
    """Devuelve el saldo contable de una cuenta de efectivo."""
    return balances.get(account.id, Decimal("0"))


def _scope_bank_balance_query(query, ledger_id: str | None):
    """Aplica cancelación y libro primario a una consulta de saldos bancarios."""
    query = exclude_cancelled_gl_entries(query)
    if ledger_id:
        query = query.filter(GLEntry.ledger_id == ledger_id)
    return query


def _bank_transactions_query(
    account_ids: list[str],
    start_date: date | None,
    end_date: date | None,
):
    """Crea query de transacciones bancarias filtrada por cuentas y fechas."""
    query = database.session.query(BankTransaction)
    if not account_ids:
        return query.filter(BankTransaction.id == "__none__")
    query = query.filter(BankTransaction.bank_account_id.in_(account_ids))
    if start_date and end_date:
        query = query.filter(BankTransaction.posting_date >= start_date, BankTransaction.posting_date <= end_date)
    return query


def _recent_bank_movements(
    account_ids: list[str],
    start_date: date | None,
    end_date: date | None,
    currency: str,
) -> list[dict[str, Any]]:
    """Devuelve movimientos bancarios recientes."""
    rows = (
        _bank_transactions_query(account_ids, start_date, end_date)
        .join(BankAccount, BankAccount.id == BankTransaction.bank_account_id)
        .with_entities(BankTransaction, BankAccount.currency)
        .order_by(BankTransaction.posting_date.desc())
        .limit(5)
    )
    return [
        {
            "date": row.posting_date.isoformat() if row.posting_date else "",
            "description": row.description or row.reference_number or _("Movimiento bancario"),
            "amount": _numeric(Decimal(str(row.deposit or 0)) - Decimal(str(row.withdrawal or 0))),
            "currency": account_currency or currency,
            "status": _("Conciliado") if row.is_reconciled else _("Pendiente"),
        }
        for row, account_currency in rows
    ]


def _recent_purchase_invoices(
    company: str,
    start_date: date | None,
    end_date: date | None,
    currency: str,
) -> list[dict[str, Any]]:
    """Devuelve facturas de compra recientes."""
    rows = (
        _document_query(PurchaseInvoice, company, start_date, end_date)
        .filter_by(docstatus=1)
        .order_by(PurchaseInvoice.posting_date.desc())
        .limit(5)
    )
    return [_purchase_invoice_payload(row, currency) for row in rows]


def _payable_invoices(company: str, currency: str) -> list[dict[str, Any]]:
    """Devuelve facturas por pagar."""
    rows = (
        database.session.query(PurchaseInvoice)
        .filter_by(company=company, docstatus=1)
        .filter(PurchaseInvoice.is_return.is_(False))
        .filter(func.coalesce(PurchaseInvoice.base_outstanding_amount, PurchaseInvoice.outstanding_amount, 0) > 0)
        .order_by(PurchaseInvoice.posting_date.desc())
        .limit(5)
    )
    return [_purchase_invoice_payload(row, currency) for row in rows]


def _purchase_invoice_payload(invoice: PurchaseInvoice, currency: str) -> dict[str, Any]:
    """Serializa una factura de compra para tablas del dashboard."""
    sign = -1 if invoice.is_return else 1
    return {
        "date": invoice.posting_date.isoformat() if invoice.posting_date else "",
        "document_no": invoice.document_no or invoice.id,
        "party": invoice.supplier_name or _("Proveedor"),
        "total": _signed_numeric(invoice.base_grand_total or invoice.grand_total, sign),
        "outstanding": _signed_numeric(invoice.base_outstanding_amount or invoice.outstanding_amount, sign),
        "currency": currency,
    }


def _lowest_stock_items(company: str) -> list[dict[str, Any]]:
    """Devuelve ítems con menor existencia actual por bodega."""
    rows = (
        database.session.query(StockBin, Item.name.label("item_name"), Warehouse.name.label("warehouse_name"))
        .join(Item, Item.code == StockBin.item_code)
        .join(Warehouse, Warehouse.code == StockBin.warehouse)
        .filter(StockBin.company == company, Warehouse.company == company)
        .order_by(StockBin.actual_qty.asc())
        .limit(5)
    )
    return [
        {
            "item_code": stock_bin.item_code,
            "item_name": item_name,
            "warehouse": warehouse_name,
            "current_qty": _numeric(stock_bin.actual_qty),
            "stock_value": _numeric(stock_bin.stock_value),
        }
        for stock_bin, item_name, warehouse_name in rows
    ]


def _recent_stock_movements(
    company: str,
    start_date: date | None,
    end_date: date | None,
) -> list[dict[str, Any]]:
    """Devuelve movimientos recientes de inventario."""
    rows = _stock_movements_query(company, start_date, end_date).order_by(StockLedgerEntry.posting_date.desc()).limit(5)
    return [
        {
            "date": row.posting_date.isoformat() if row.posting_date else "",
            "item_code": row.item_code,
            "warehouse": row.warehouse,
            "qty_change": _numeric(row.qty_change),
            "voucher_type": row.voucher_type,
        }
        for row in rows
    ]


def _sales_trend(
    company: str,
    start_date: date | None,
    end_date: date | None,
) -> list[dict[str, Any]]:
    """Devuelve tendencia mensual de ventas agrupada por año y mes."""
    query = (
        _document_query(SalesInvoice, company, start_date, end_date)
        .filter_by(docstatus=1)
        .with_entities(
            extract("year", SalesInvoice.posting_date).label("year"),
            extract("month", SalesInvoice.posting_date).label("month"),
            func.sum(_signed_document_expression(SalesInvoice)).label("total"),
        )
        .group_by("year", "month")
        .order_by("year", "month")
    )
    results = []
    for row in query:
        if row.year is None or row.month is None:
            continue
        try:
            year = int(float(row.year))
            month = int(float(row.month))
        except (ValueError, TypeError):
            continue
        results.append({"year": year, "month": month, "total": _numeric(row.total)})
    return results


def _top_customers(
    company: str,
    start_date: date | None,
    end_date: date | None,
    currency: str,
) -> list[dict[str, Any]]:
    """Devuelve mejores clientes por ventas."""
    # #1619: un ID de tercero y un nombre legacy viven en dominios distintos.
    # El prefijo evita que una factura sin customer_id cuyo nombre coincide con
    # el ID de otra factura moderna se fusione en la misma fila.
    customer_identity = case(
        (SalesInvoice.customer_id.is_not(None), literal("id:") + SalesInvoice.customer_id),
        else_=literal("name:") + func.coalesce(SalesInvoice.customer_name, ""),
    )
    query = (
        _document_query(SalesInvoice, company, start_date, end_date)
        .filter_by(docstatus=1)
        .with_entities(
            func.max(SalesInvoice.customer_id).label("customer_id"),
            func.max(SalesInvoice.customer_name).label("customer_name"),
            func.sum(_signed_document_expression(SalesInvoice)).label("total"),
        )
        .group_by(customer_identity)
        .order_by(
            func.sum(_signed_document_expression(SalesInvoice)).desc(),
            customer_identity.asc(),
        )
        .limit(5)
    )
    return [
        {
            "customer_id": row.customer_id,
            "name": row.customer_name or _("Cliente"),
            "total": _numeric(row.total),
            "currency": currency,
        }
        for row in query
    ]


def _recent_sales_invoices(
    company: str,
    start_date: date | None,
    end_date: date | None,
    currency: str,
) -> list[dict[str, Any]]:
    """Devuelve facturas de venta recientes."""
    rows = (
        _document_query(SalesInvoice, company, start_date, end_date)
        .filter_by(docstatus=1)
        .order_by(SalesInvoice.posting_date.desc())
        .limit(5)
    )
    return [
        {
            "date": row.posting_date.isoformat() if row.posting_date else "",
            "document_no": row.document_no or row.id,
            "party": row.customer_name or _("Cliente"),
            "total": _signed_numeric(row.base_grand_total or row.grand_total, -1 if row.is_return else 1),
            "outstanding": _signed_numeric(row.base_outstanding_amount or row.outstanding_amount, -1 if row.is_return else 1),
            "currency": currency,
        }
        for row in rows
    ]


def _active_parties(company: str, role: str) -> int:
    """Cuenta terceros activos en una compañía."""
    party_filter = Party.is_customer.is_(True) if role == "customer" else Party.is_supplier.is_(True)
    return (
        database.session.query(CompanyParty)
        .join(Party, Party.id == CompanyParty.party_id)
        .filter(CompanyParty.company == company)
        .filter(CompanyParty.is_active.is_(True))
        .filter(party_filter, Party.is_active.is_(True))
        .count()
    )


def _sum_document_field(
    model: Any,
    company: str,
    base_field: str,
    fallback_field: str,
    *,
    include_returns: bool = True,
) -> Decimal:
    """Sum outstanding documents in the document base currency.

    When a document has its transaction total, compute the balance from posted
    allocations; legacy rows without that total retain their stored base value.
    """
    query = database.session.query(model).filter_by(company=company, docstatus=1)
    if not include_returns and hasattr(model, "is_return"):
        query = query.filter(model.is_return.is_(False))
    rows = query.all()
    total = Decimal("0")
    for row in rows:
        original = Decimal(str(getattr(row, "grand_total", None) or getattr(row, "total", None) or 0))
        if original:
            outstanding = compute_outstanding_amount(row)
            base_total = getattr(row, "base_grand_total", None) or getattr(row, "base_total", None)
            factor = Decimal(str(base_total)) / original if base_total is not None else Decimal(str(row.exchange_rate or 1))
            amount = outstanding * factor
        else:
            amount = Decimal(str(getattr(row, base_field, None) or getattr(row, fallback_field, None) or 0))
        total += -amount if row.is_return else amount
    return total


def _signed_document_expression(model: Any, base_field: str | None = None, fallback_field: str | None = None) -> Any:
    """Return a base-currency document amount with returns as negative values."""
    if base_field is None:
        base_field, fallback_field = "base_grand_total", "grand_total"
    amount = func.coalesce(  # pylint: disable=assignment-from-no-return
        getattr(model, base_field), getattr(model, fallback_field or "grand_total")
    )
    return case((model.is_return.is_(True), -amount), else_=amount)


def _sum_signed_documents(query: Any, model: Any) -> str:
    """Sum posted document totals without treating credit notes as sales."""
    return _numeric(query.with_entities(func.sum(_signed_document_expression(model))).scalar())


def _count_model(model: Any, company: str, docstatus: int) -> int:
    """Cuenta documentos por compañía y estado."""
    return database.session.query(model).filter_by(company=company, docstatus=docstatus).count()


def _money_kpi(label: str, value: Any, currency: str) -> dict[str, Any]:
    """Crea un KPI monetario."""
    return {"label": label, "value": _numeric(value), "format": "money", "currency": currency}


def _count_kpi(label: str, value: int) -> dict[str, Any]:
    """Crea un KPI numérico."""
    return {"label": label, "value": value, "format": "count"}


def _numeric(value: Any) -> str:
    """Serializa valores financieros como texto decimal exacto."""
    return str(Decimal(str(value or 0)))


def _signed_numeric(value: Any, sign: int) -> str:
    """Serializa un importe con su signo económico sin usar ``float``."""
    return str(Decimal(str(value or 0)) * sign)
