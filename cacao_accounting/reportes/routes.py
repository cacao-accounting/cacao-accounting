# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Reportes operativos de subledgers, aging, Kardex y reconciliaciones."""

from __future__ import annotations


from dataclasses import replace

from datetime import date


from typing import Any, cast

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from flask_login import current_user, login_required


from cacao_accounting.decorators import exige_acceso_compania, modulo_activo, verifica_acceso

from cacao_accounting.reportes.services import (
    AgingFilters,
    BankingFilters,
    FinancialReportFilters,
    KardexFilters,
    PaginatedReport,
    ReconciliationFilters,
    SubledgerFilters,
    get_account_movement_detail,
    get_account_summary_report,
    get_aging_report,
    get_ar_ap_subledger,
    get_batch_report,
    get_bank_balance_summary,
    get_bank_movement_detail,
    get_balance_sheet_report,
    get_gross_margin,
    get_income_statement_report,
    _movement_group_expression,
    get_inventory_existence,
    get_inventory_valuation,
    get_monthly_withholding_report,
    get_kardex,
    get_purchases_by_item,
    get_purchases_by_supplier,
    get_reconciliation_report,
    get_reconciliation_matrix,
    get_sales_by_customer,
    get_sales_by_item,
    get_serial_report,
    get_stock_balance,
    get_trial_balance_report,
)

from cacao_accounting.reportes.cash_flow import (
    get_cash_flow_configuration_status,
    get_cash_flow_statement,
)

from cacao_accounting.version import APPNAME

from cacao_accounting.reportes.helpers import (
    _SUPPORTED_EXPORT_FORMATS,
    _resolve_view_context,
    _resolve_company,
    _default_ledger_for_company,
    _default_period_for_company,
    _period_params,
    _resolve_period_id_by_name,
    _resolve_as_of_date,
    _resolve_date_bounds,
    _financial_filters,
    _should_run_financial_report,
    _empty_financial_report,
    _render_financial_report,
    _render_operational_framework,
    _operational_filters,
    _operational_context_summary,
    _preferred_group_by_from_view,
)

from cacao_accounting.i18n import _

reportes = Blueprint("reportes", __name__, template_folder="templates")

FINANCIAL_REPORT_CODES = frozenset(
    {"account-summary", "account-movement", "trial-balance", "income-statement", "balance-sheet", "cash-flow"}
)


@reportes.route("/reports/internal-control")
@login_required
@modulo_activo("accounting")
def internal_control():
    """Show company-scoped Cloud evidence and export the same filtered result."""
    from dataclasses import asdict
    from flask_login import current_user
    from cacao_accounting.reportes.internal_control import InternalControlFilters, REPORT_HEADERS, get_internal_control_report
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
    from cacao_accounting.reportes.helpers import _export_operational_report
    from cacao_accounting.runtime_mode import is_cloud_mode

    if not is_cloud_mode():
        abort(404)
    try:
        filters = InternalControlFilters(
            company=_resolve_company(request.args.get("company")),
            date_from=date.fromisoformat(request.args["date_from"]) if request.args.get("date_from") else None,
            date_to=date.fromisoformat(request.args["date_to"]) if request.args.get("date_to") else None,
            period=request.args.get("period") or None,
            action=request.args.get("action") or None,
            actor_id=request.args.get("actor_id") or None,
            document_type=request.args.get("document_type") or None,
            document_id=request.args.get("document_id") or None,
            include_global=request.args.get("include_global") == "1",
            page=request.args.get("page", 1, type=int) or 1,
            page_size=request.args.get("page_size", 100, type=int) or 100,
            export_all=request.args.get("export") in {"csv", "xlsx"},
        )
        report = get_internal_control_report(filters, user_id=str(current_user.id))
    except PermissionError as exc:
        abort(403, description=str(exc))
    except ValueError as exc:
        abort(400, description=str(exc))
    if request.args.get("export") not in {None, "csv", "xlsx"}:
        abort(400)
    title = _("Control Interno")
    exported = _export_operational_report(report, "internal-control", title, asdict(filters))
    if exported is not None:
        return exported
    return render_template(
        "reportes/internal_control.html",
        titulo=title,
        report=report,
        filters=filters,
        report_title=title,
        report_headers=REPORT_HEADERS,
        can_include_global=Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id).administrador,
    )


PURCHASES_HOME_ENDPOINT = "compras.compras_"


_MONEY_COLUMNS = {
    "debit",
    "credit",
    "difference",
    "opening_balance",
    "ending_balance",
    "running_balance",
    "amount",
    "assets",
    "liabilities",
    "equity",
    "period_profit",
    "income",
    "cost",
    "expense",
    "gross_profit",
    "net_profit",
    "incoming_amount",
    "outgoing_amount",
    "receipts_amount",
    "payments_amount",
    "original_amount",
    "paid_amount",
    "outstanding_amount",
    "value_change",
    "movement_valuation_rate",
    "stock_value",
    "remaining_stock_value",
}

_RIGHT_ALIGN_COLUMNS = _MONEY_COLUMNS | {"level", "incoming_qty", "outgoing_qty", "balance_qty", "actual_qty", "days"}

_ALWAYS_VISIBLE_COLUMNS = {
    "debit",
    "credit",
    "difference",
    "account_code",
    "account_name",
    "section",
    "amount",
    "opening_balance",
    "ending_balance",
}

_EMPTY_CELL_VALUE = "—"

_FINANCIAL_FILTER_FIELDS = (
    "company",
    "ledger",
    "accounting_period",
    "voucher_number",
    "account_code",
    "account_from",
    "account_to",
    "cost_center_code",
    "unit_code",
    "project_code",
    "party_type",
    "party_id",
    "voucher_type",
    "status",
    "show_cancellations",
    "include_running_balance",
    "page_size",
    "sort_by",
    "sort_dir",
    "group_by",
)


@reportes.route("/reports/account-summary")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def account_summary():
    """Resumen de movimientos por cuenta (Sábana analítica)."""
    filters, selected_view, saved_views = _resolve_view_context("account-summary", _financial_filters())
    report = get_account_summary_report(filters) if _should_run_financial_report() else _empty_financial_report()
    return _render_financial_report(
        "account-summary",
        _("Resumen de Movimiento por Cuenta"),
        report,
        filters,
        selected_view,
        saved_views,
    )


@reportes.route("/reports/account-movement")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def account_movement():
    """Report account movement detail."""
    filters, selected_view, saved_views = _resolve_view_context("account-movement", _financial_filters())
    group_by = request.args.get("group_by") or _preferred_group_by_from_view("account-movement", selected_view)
    if group_by and _movement_group_expression(group_by) is None:
        abort(400, description=_("La dimensión de agrupación solicitada no está disponible."))
    report = (
        get_account_movement_detail(filters, group_by=group_by)
        if _should_run_financial_report()
        else _empty_financial_report()
    )
    if request.args.get("export") in {"csv", "xlsx", "pdf"}:
        export_report = get_account_movement_detail(cast(FinancialReportFilters, replace(filters, export_all=True, page=1)))
        return _render_financial_report(
            "account-movement",
            _("Detalle de Movimiento Contable"),
            export_report,
            filters,
            selected_view,
            saved_views,
        )
    return _render_financial_report(
        "account-movement",
        _("Detalle de Movimiento Contable"),
        report,
        filters,
        selected_view,
        saved_views,
    )


@reportes.route("/reports/trial-balance")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def trial_balance():
    """Report trial balance."""
    filters, selected_view, saved_views = _resolve_view_context("trial-balance", _financial_filters())
    report = get_trial_balance_report(filters) if _should_run_financial_report() else _empty_financial_report()
    return _render_financial_report(
        "trial-balance",
        _("Balanza de Comprobación"),
        report,
        filters,
        selected_view,
        saved_views,
    )


@reportes.route("/reports/income-statement")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def income_statement():
    """Report income statement."""
    filters, selected_view, saved_views = _resolve_view_context("income-statement", _financial_filters())
    report = get_income_statement_report(filters) if _should_run_financial_report() else _empty_financial_report()
    return _render_financial_report(
        "income-statement",
        _("Estado de Resultado"),
        report,
        filters,
        selected_view,
        saved_views,
    )


@reportes.route("/reports/balance-sheet")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def balance_sheet():
    """Report balance sheet."""
    filters, selected_view, saved_views = _resolve_view_context("balance-sheet", _financial_filters())
    report = get_balance_sheet_report(filters) if _should_run_financial_report() else _empty_financial_report()
    return _render_financial_report(
        "balance-sheet",
        _("Balance General"),
        report,
        filters,
        selected_view,
        saved_views,
    )


@reportes.route("/reports/cash-flow")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def cash_flow():
    """Estado de Flujo de Efectivo (NIC 7, método indirecto)."""
    filters, selected_view, saved_views = _resolve_view_context("cash-flow", _financial_filters())
    status = get_cash_flow_configuration_status(
        filters.company, filters.ledger, filters.accounting_period, filters.period_from, filters.period_to
    )
    if not status.complete:
        return render_template(
            "reportes/cash_flow_blocked.html",
            titulo=f"{_('Estado de Flujo de Efectivo')} - {APPNAME}",
            report_title=_("Estado de Flujo de Efectivo"),
            pending_accounts=status.pending_accounts,
            context_summary={
                "company": filters.company or "—",
                "ledger": filters.ledger or "—",
                "period": filters.accounting_period or "—",
                "records": str(len(status.pending_accounts)),
            },
        )
    report = get_cash_flow_statement(filters) if _should_run_financial_report() else _empty_financial_report()
    return _render_financial_report(
        "cash-flow",
        _("Estado de Flujo de Efectivo"),
        report,
        filters,
        selected_view,
        saved_views,
    )


def _save_report_view_redirect(report_code: str) -> str:
    """Devuelve una URL segura de retorno al reporte financiero."""
    return_url = request.form.get("return_url") or ""
    if return_url.startswith("/reports/"):
        return return_url
    return url_for(f"reportes.{report_code.replace('-', '_')}")


@reportes.route("/reports/views/save", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def save_report_view():
    """Guarda los filtros y preferencias actuales como una vista del usuario."""
    from cacao_accounting.reportes.saved_views_service import SavedReportViewError, create_saved_view

    report_code = (request.form.get("report_code") or "").strip()
    if report_code not in FINANCIAL_REPORT_CODES:
        abort(400, description=_("El reporte solicitado no admite vistas guardadas."))
    filters = _financial_filters()
    company = (request.form.get("company") or "").strip()
    if company and company != filters.company:
        abort(400, description=_("La vista debe pertenecer a la compañía del reporte."))
    display = {
        "visible_columns": request.args.getlist("visible_columns"),
        "group_by": request.args.get("group_by") or "",
        "page_size": request.args.get("page_size") or filters.page_size,
        "sort_by": request.args.get("sort_by") or filters.sort_by,
        "sort_dir": request.args.get("sort_dir") or filters.sort_dir,
        "show_users": request.args.get("show_users") in {"1", "true", "yes", "on"},
        "advanced": request.args.get("advanced") in {"1", "true", "yes", "on"},
    }
    try:
        create_saved_view(
            report_code,
            filters.company,
            str(current_user.id),
            request.form.get("name") or "",
            filters,
            display,
        )
        flash(_("Vista guardada correctamente."), "success")
    except SavedReportViewError as exc:
        flash(str(exc), "danger")
    return redirect(_save_report_view_redirect(report_code))


@reportes.route("/reports/views/<view_id>/delete", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def delete_report_view(view_id: str):
    """Elimina una vista propia del usuario autenticado."""
    from cacao_accounting.reportes.saved_views_service import SavedReportViewError, delete_saved_view

    report_code = (request.form.get("report_code") or "").strip()
    if report_code not in FINANCIAL_REPORT_CODES:
        abort(400, description=_("El reporte solicitado no admite vistas guardadas."))
    filters = _financial_filters()
    try:
        delete_saved_view(view_id, report_code, filters.company, str(current_user.id))
        flash(_("Vista eliminada correctamente."), "success")
    except SavedReportViewError as exc:
        flash(str(exc), "danger")
    return redirect(_save_report_view_redirect(report_code))


def _parse_fiscal_month(month_value: str) -> tuple[int, int]:
    """Interpreta el filtro ``AAAA-MM`` del reporte mensual de retenciones.

    Un valor no interpretable o fuera del calendario se rechaza con HTTP 400.
    Antes la ruta sustituía el período solicitado por el mes actual, de modo
    que un filtro inválido devolvía 200 con datos de otro período.
    """
    try:
        year_text, month_text = month_value.split("-", 1)
        year, month = int(year_text), int(month_text)
    except (TypeError, ValueError):
        abort(400, description=_("El período fiscal solicitado no es válido; use el formato AAAA-MM."))
    if month < 1 or month > 12:
        abort(400, description=_("El mes fiscal debe estar entre 1 y 12."))
    try:
        date(year, month, 1)
        date(year + (month == 12), 1 if month == 12 else month + 1, 1)
    except ValueError:
        abort(400, description=_("El período fiscal solicitado no es válido; use el formato AAAA-MM."))
    return year, month


@reportes.route("/reports/withholdings/monthly")
@login_required
@modulo_activo("purchases")
def monthly_withholdings():
    """Render the fiscal monthly detail of applied supplier withholdings."""
    company = _resolve_company(request.args.get("company"), "purchases")
    exige_acceso_compania("purchases", company, "consultar")
    month_value = request.args.get("month") or date.today().strftime("%Y-%m")
    year, month = _parse_fiscal_month(month_value)
    report = get_monthly_withholding_report(company, year, month)
    return _render_operational_framework(
        "withholdings-monthly",
        _("Reporte fiscal mensual de retenciones aplicadas"),
        report,
        module_home_endpoint=PURCHASES_HOME_ENDPOINT,
        module_home_label=_("Compras"),
        filter_mode="withholding_monthly",
        filter_state={"company": company, "month": month_value},
        context_summary={
            "company": company,
            "period": month_value,
            "records": str(report.total_rows),
            "status": _("Certificados emitidos; anulados excluidos"),
        },
    )


_PARTY_TYPE_ALIASES = {
    "customer": "customer",
    "cliente": "customer",
    "client": "customer",
    "supplier": "supplier",
    "proveedor": "supplier",
    "vendor": "supplier",
}


def _resolve_party_type(value: str | None) -> str | None:
    """Normaliza el tipo de tercero del filtro; None si no es cliente/proveedor.

    El campo del reporte es texto libre: se aceptan los términos en español e
    inglés y el vacío conserva el valor histórico por defecto (cliente). Un
    valor desconocido se descarta con aviso en lugar de llegar al subledger,
    que solo soporta customer/supplier (#2645).
    """
    normalized = _PARTY_TYPE_ALIASES.get((value or "customer").strip().lower())
    if normalized is None:
        flash(_("El tipo de tercero debe ser cliente o proveedor."), "danger")
    return normalized


@reportes.route("/reports/subledger")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def subledger():
    """Report AR/AP subledger by document."""
    company = _resolve_company(request.args.get("company"), "accounting")
    exige_acceso_compania("accounting", company, "consultar")
    party_type = _resolve_party_type(request.args.get("party_type"))
    if party_type is None:
        return redirect(url_for("reportes.subledger", company=company))
    as_of_date = _resolve_as_of_date(company)
    try:
        report = get_ar_ap_subledger(
            SubledgerFilters(
                company=company,
                party_type=party_type,
                party_id=request.args.get("party_id") or None,
                as_of_date=as_of_date,
            )
        )
    except ValueError as exc:
        abort(400, description=str(exc))
    return _render_operational_framework(
        "subledger",
        _("Subledger AR/AP"),
        report,
        module_home_endpoint="contabilidad.conta",
        module_home_label=_("Contabilidad"),
        filter_mode="subledger",
        filter_state={
            "company": company,
            "party_type": party_type,
            "party_id": request.args.get("party_id") or "",
            "as_of_date": as_of_date.isoformat() if as_of_date else "",
        },
        context_summary=_operational_context_summary(
            report, company=company, as_of_date=as_of_date.isoformat() if as_of_date else None
        ),
    )


@reportes.route("/reports/aging")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def aging():
    """Report AR/AP aging."""
    company = _resolve_company(request.args.get("company"), "accounting")
    exige_acceso_compania("accounting", company, "consultar")
    party_type = _resolve_party_type(request.args.get("party_type"))
    if party_type is None:
        return redirect(url_for("reportes.aging", company=company))
    as_of_date = _resolve_as_of_date(company) or date.today()
    try:
        report = get_aging_report(
            AgingFilters(
                company=company,
                party_type=party_type,
                party_id=request.args.get("party_id") or None,
                as_of_date=as_of_date,
            )
        )
    except ValueError as exc:
        abort(400, description=str(exc))
    return _render_operational_framework(
        "aging",
        _("Aging AR/AP"),
        report,
        module_home_endpoint="contabilidad.conta",
        module_home_label=_("Contabilidad"),
        filter_mode="aging",
        filter_state={
            "company": company,
            "party_type": party_type,
            "party_id": request.args.get("party_id") or "",
            "as_of_date": as_of_date.isoformat() if as_of_date else "",
        },
        context_summary=_operational_context_summary(
            report, company=company, as_of_date=as_of_date.isoformat() if as_of_date else None
        ),
    )


@reportes.route("/reports/kardex")
@login_required
@modulo_activo("inventory")
def kardex():
    """Report inventory kardex."""
    company = _resolve_company(request.args.get("company"), "inventory")
    date_from, date_to = _resolve_date_bounds(company)
    filters = KardexFilters(
        company=company,
        item_code=request.args.get("item_code") or None,
        warehouse=request.args.get("warehouse") or None,
        date_from=date_from,
        date_to=date_to,
        period_from=request.args.get("accounting_period_from") or request.args.get("period_from"),
        period_to=request.args.get("accounting_period_to") or request.args.get("period_to"),
        page=max(request.args.get("page", 1, type=int) or 1, 1),
        page_size=min(max(request.args.get("page_size", 100, type=int) or 100, 1), 500),
    )
    report = get_kardex(filters, paged=request.args.get("export") not in _SUPPORTED_EXPORT_FORMATS)
    return _render_operational_framework(
        "kardex",
        _("Kardex"),
        report,
        module_home_endpoint="inventario.inventario_",
        module_home_label=_("Inventario"),
        filter_mode="kardex",
        filter_state={
            "company": company,
            "item_code": filters.item_code or "",
            "warehouse": filters.warehouse or "",
            "date_from": filters.date_from.isoformat() if filters.date_from else "",
            "date_to": filters.date_to.isoformat() if filters.date_to else "",
        },
        context_summary=_operational_context_summary(
            report,
            company=company,
            date_from=filters.date_from.isoformat() if filters.date_from else None,
            date_to=filters.date_to.isoformat() if filters.date_to else None,
        ),
    )


@reportes.route("/reports/inventory-existence")
@login_required
@modulo_activo("inventory")
def inventory_existence():
    """Genera reporte de existencias a una fecha clave."""
    company = _resolve_company(request.args.get("company"), "inventory")
    as_of_date = _resolve_as_of_date(company)
    filters = KardexFilters(
        company=company,
        item_code=request.args.get("item_code") or None,
        warehouse=request.args.get("warehouse") or None,
        date_to=as_of_date,
        page=max(request.args.get("page", 1, type=int) or 1, 1),
        page_size=min(max(request.args.get("page_size", 100, type=int) or 100, 1), 500),
    )
    report = get_inventory_existence(filters, paged=request.args.get("export") not in _SUPPORTED_EXPORT_FORMATS)
    return _render_operational_framework(
        "inventory-existence",
        _("Existencia de Inventario"),
        report,
        module_home_endpoint="inventario.inventario_",
        module_home_label=_("Inventario"),
        filter_mode="inventory_existence",
        filter_state={
            "company": company,
            "item_code": filters.item_code or "",
            "warehouse": filters.warehouse or "",
            "as_of_date": as_of_date.isoformat() if as_of_date else "",
        },
        context_summary=_operational_context_summary(
            report,
            company=company,
            as_of_date=as_of_date.isoformat() if as_of_date else None,
        ),
    )


@reportes.route("/reports/reconciliations")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def reconciliations():
    """Report reconciliations."""
    company = _resolve_company(request.args.get("company"), "accounting")
    exige_acceso_compania("accounting", company, "consultar")
    as_of_date = _resolve_as_of_date(company)
    report = get_reconciliation_report(
        company=company,
        as_of_date=as_of_date,
        include_purchase_pending=True,
    )
    return _render_operational_framework(
        "reconciliations",
        _("Reconciliaciones"),
        report,
        module_home_endpoint="contabilidad.conta",
        module_home_label=_("Contabilidad"),
        filter_mode="reconciliations",
        filter_state={
            "company": company,
            "as_of_date": as_of_date.isoformat() if as_of_date else "",
        },
        context_summary=_operational_context_summary(
            report, company=company, as_of_date=as_of_date.isoformat() if as_of_date else None
        ),
    )


def _reconciliation_matrix_period(
    company: str, period_from: str | None, period_to: str | None, raw_period: str | None
) -> str | None:
    """Resuelve el período dimensional seleccionado para la matriz."""
    if not (period_from or period_to or raw_period):
        return _default_period_for_company(company)

    from cacao_accounting.reportes.periods import resolve_period_range

    period_id_from, period_id_to = period_from, period_to
    if not (period_id_from or period_id_to):
        if raw_period:
            period_value = _resolve_period_id_by_name(company, raw_period) or raw_period
            period_range = resolve_period_range(company, period_value, period_value, default_to_current=False)
        else:
            period_range = resolve_period_range(company, None, None)
        if period_range is not None:
            period_id_from = period_id_to = period_range.from_id
    else:
        period_range = resolve_period_range(company, period_id_from, period_id_to)
        if period_range is not None:
            period_id_from, period_id_to = period_range.from_id, period_range.to_id
    return period_id_to or period_id_from


def _load_reconciliation_matrix_report(
    company: str, period: str | None, period_from: str | None, period_to: str | None
) -> PaginatedReport:
    """Carga la matriz y convierte errores de moneda en una respuesta HTTP 400."""
    try:
        return get_reconciliation_matrix(
            ReconciliationFilters(
                company=company,
                ledger=request.args.get("ledger") or _default_ledger_for_company(company),
                accounting_period=period,
                as_of_date=_resolve_as_of_date(company),
                currency=request.args.get("currency") or None,
                period_from=period_from,
                period_to=period_to or period_from,
            )
        )
    except ValueError as exc:
        # Currency/ledger comparisons without a historical conversion are an
        # invalid accounting request, not a server error hidden from auditors.
        abort(400, description=str(exc))


@reportes.route("/reports/reconciliation-matrix")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def reconciliation_matrix():
    """Reconcilia AR, AP, inventario, bancos e impuestos contra GL."""
    company = _resolve_company(request.args.get("company"), "accounting")
    period_from, period_to = _period_params()
    period = _reconciliation_matrix_period(company, period_from, period_to, request.args.get("accounting_period"))
    report = _load_reconciliation_matrix_report(company, period, period_from, period_to)
    return _render_operational_framework(
        "reconciliation-matrix",
        _("Matriz de Reconciliación Subledger ↔ GL"),
        report,
        module_home_endpoint="reportes.trial_balance",
        module_home_label=_("Balanza de Comprobación"),
        filter_mode="reconciliation_matrix",
        filter_state={
            "company": company,
            "ledger": request.args.get("ledger") or "",
            "accounting_period": period or "",
            "as_of_date": request.args.get("as_of_date") or "",
            "currency": request.args.get("currency") or "",
        },
        context_summary=_operational_context_summary(
            report, company=company, ledger=report.ledger_currency or "—", period=period
        ),
    )


@reportes.route("/reports/bank-movement")
@login_required
@modulo_activo(("cash", "banking"))
def bank_movement():
    """Genera reporte de detalle de movimiento bancario."""
    company = _resolve_company(request.args.get("company"), "cash")
    date_from, date_to = _resolve_date_bounds(company)
    filters = BankingFilters(
        company=company,
        bank_account_id=request.args.get("bank_account_id") or None,
        date_from=date_from,
        date_to=date_to,
        period_from=request.args.get("accounting_period_from") or request.args.get("period_from"),
        period_to=request.args.get("accounting_period_to") or request.args.get("period_to"),
    )
    report = get_bank_movement_detail(filters)
    return _render_operational_framework(
        "bank-movement",
        _("Detalle de Movimiento Bancario"),
        report,
        module_home_endpoint="bancos.bancos_",
        module_home_label=_("Bancos"),
        filter_mode="bank_movement",
        filter_state={
            "company": company,
            "bank_account_id": filters.bank_account_id or "",
            "date_from": filters.date_from.isoformat() if filters.date_from else "",
            "date_to": filters.date_to.isoformat() if filters.date_to else "",
        },
        context_summary=_operational_context_summary(
            report,
            company=company,
            date_from=filters.date_from.isoformat() if filters.date_from else None,
            date_to=filters.date_to.isoformat() if filters.date_to else None,
        ),
    )


@reportes.route("/reports/bank-balance-summary")
@login_required
@modulo_activo(("cash", "banking"))
def bank_balance_summary():
    """Genera reporte de resumen de saldos bancarios."""
    company = _resolve_company(request.args.get("company"), "cash")
    as_of_date = _resolve_as_of_date(company)
    filters = BankingFilters(
        company=company,
        bank_account_id=request.args.get("bank_account_id") or None,
        as_of_date=as_of_date,
    )
    report = get_bank_balance_summary(filters)
    return _render_operational_framework(
        "bank-balance-summary",
        _("Resumen de Saldos Bancarios"),
        report,
        module_home_endpoint="bancos.bancos_",
        module_home_label=_("Bancos"),
        filter_mode="bank_balance_summary",
        filter_state={
            "company": company,
            "bank_account_id": filters.bank_account_id or "",
            "as_of_date": filters.as_of_date.isoformat() if filters.as_of_date else "",
        },
        context_summary=_operational_context_summary(
            report,
            company=company,
            as_of_date=filters.as_of_date.isoformat() if filters.as_of_date else None,
        ),
    )


@reportes.route("/reports/accounts-payable")
@login_required
@modulo_activo("purchases")
def accounts_payable():
    """Genera reporte de cuentas por pagar por proveedor a fecha clave."""
    company = _resolve_company(request.args.get("company"), "purchases")
    as_of_date = _resolve_as_of_date(company)
    party_id = request.args.get("party_id") or None
    report = get_ar_ap_subledger(
        SubledgerFilters(
            company=company,
            party_type="supplier",
            party_id=party_id,
            as_of_date=as_of_date,
            include_returns=True,
        )
    )
    return _render_operational_framework(
        "accounts-payable",
        _("Cuentas por Pagar"),
        report,
        module_home_endpoint=PURCHASES_HOME_ENDPOINT,
        module_home_label=_("Compras"),
        filter_mode="accounts_payable",
        filter_state={
            "company": company,
            "party_id": party_id or "",
            "as_of_date": as_of_date.isoformat() if as_of_date else "",
        },
        context_summary=_operational_context_summary(
            report,
            company=company,
            party_type=_("Proveedor"),
            as_of_date=as_of_date.isoformat() if as_of_date else None,
        ),
    )


@reportes.route("/reports/ap-aging")
@login_required
@modulo_activo("purchases")
def ap_aging():
    """Genera aging de cuentas por pagar."""
    company = _resolve_company(request.args.get("company"), "purchases")
    as_of_date = _resolve_as_of_date(company) or date.today()
    party_id = request.args.get("party_id") or None
    report = get_aging_report(
        AgingFilters(
            company=company,
            party_type="supplier",
            party_id=party_id,
            as_of_date=as_of_date,
            include_returns=True,
        )
    )
    return _render_operational_framework(
        "ap-aging",
        _("Aging de Cuentas por Pagar"),
        report,
        module_home_endpoint=PURCHASES_HOME_ENDPOINT,
        module_home_label=_("Compras"),
        filter_mode="ap_aging",
        filter_state={"company": company, "party_id": party_id or "", "as_of_date": as_of_date.isoformat()},
        context_summary=_operational_context_summary(
            report, company=company, party_type=_("Proveedor"), as_of_date=as_of_date.isoformat()
        ),
    )


@reportes.route("/reports/accounts-receivable")
@login_required
@modulo_activo("sales")
def accounts_receivable():
    """Genera reporte de cuentas por cobrar por cliente a fecha clave."""
    company = _resolve_company(request.args.get("company"), "sales")
    as_of_date = _resolve_as_of_date(company)
    party_id = request.args.get("party_id") or None
    report = get_ar_ap_subledger(
        SubledgerFilters(company=company, party_type="customer", party_id=party_id, as_of_date=as_of_date, open_only=True)
    )
    return _render_operational_framework(
        "accounts-receivable",
        _("Cuentas por Cobrar"),
        report,
        module_home_endpoint="ventas.ventas_",
        module_home_label=_("Ventas"),
        filter_mode="accounts_receivable",
        filter_state={
            "company": company,
            "party_id": party_id or "",
            "as_of_date": as_of_date.isoformat() if as_of_date else "",
        },
        context_summary=_operational_context_summary(
            report,
            company=company,
            party_type=_("Cliente"),
            as_of_date=as_of_date.isoformat() if as_of_date else None,
        ),
    )


@reportes.route("/reports/ar-aging")
@login_required
@modulo_activo("sales")
def ar_aging():
    """Genera aging de cuentas por cobrar."""
    company = _resolve_company(request.args.get("company"), "sales")
    as_of_date = _resolve_as_of_date(company) or date.today()
    party_id = request.args.get("party_id") or None
    report = get_aging_report(AgingFilters(company=company, party_type="customer", party_id=party_id, as_of_date=as_of_date))
    return _render_operational_framework(
        "ar-aging",
        _("Aging de Cuentas por Cobrar"),
        report,
        module_home_endpoint="ventas.ventas_",
        module_home_label=_("Ventas"),
        filter_mode="ar_aging",
        filter_state={"company": company, "party_id": party_id or "", "as_of_date": as_of_date.isoformat()},
        context_summary=_operational_context_summary(
            report, company=company, party_type=_("Cliente"), as_of_date=as_of_date.isoformat()
        ),
    )


def _render_migrated_operational_report(
    report_code: str,
    report_title: str,
    report: PaginatedReport,
    filters: Any,
    *,
    module_home_endpoint: str,
    module_home_label: str,
    filter_mode: str,
):
    """Renderiza un reporte operativo migrado con el framework estándar."""
    date_from = filters.date_from.isoformat() if getattr(filters, "date_from", None) else None
    date_to = filters.date_to.isoformat() if getattr(filters, "date_to", None) else None
    return _render_operational_framework(
        report_code,
        report_title,
        report,
        module_home_endpoint=module_home_endpoint,
        module_home_label=module_home_label,
        filter_mode=filter_mode,
        filter_state={
            "company": filters.company,
            "party_id": getattr(filters, "party_id", None) or "",
            "item_code": getattr(filters, "item_code", None) or "",
            "warehouse": getattr(filters, "warehouse", None) or "",
            "date_from": date_from or "",
            "date_to": date_to or "",
        },
        context_summary=_operational_context_summary(report, company=filters.company, date_from=date_from, date_to=date_to),
    )


@reportes.route("/reports/purchases-by-supplier")
@login_required
@modulo_activo("purchases")
def purchases_by_supplier():
    """Genera reporte de compras agrupadas por proveedor."""
    filters = _operational_filters("purchases")
    return _render_migrated_operational_report(
        "purchases-by-supplier",
        _("Compras por Proveedor"),
        get_purchases_by_supplier(filters),
        filters,
        module_home_endpoint=PURCHASES_HOME_ENDPOINT,
        module_home_label=_("Compras"),
        filter_mode="purchases_by_supplier",
    )


@reportes.route("/reports/purchases-by-item")
@login_required
@modulo_activo("purchases")
def purchases_by_item():
    """Genera reporte de compras agrupadas por articulo."""
    filters = _operational_filters("purchases")
    return _render_migrated_operational_report(
        "purchases-by-item",
        _("Compras por Item"),
        get_purchases_by_item(filters),
        filters,
        module_home_endpoint=PURCHASES_HOME_ENDPOINT,
        module_home_label=_("Compras"),
        filter_mode="purchases_by_item",
    )


@reportes.route("/reports/sales-by-customer")
@login_required
@modulo_activo("sales")
def sales_by_customer():
    """Genera reporte de ventas agrupadas por cliente."""
    filters = _operational_filters("sales")
    return _render_migrated_operational_report(
        "sales-by-customer",
        _("Ventas por Cliente"),
        get_sales_by_customer(filters),
        filters,
        module_home_endpoint="ventas.ventas_",
        module_home_label=_("Ventas"),
        filter_mode="sales_by_customer",
    )


@reportes.route("/reports/sales-by-item")
@login_required
@modulo_activo("sales")
def sales_by_item():
    """Genera reporte de ventas agrupadas por articulo."""
    filters = _operational_filters("sales")
    return _render_migrated_operational_report(
        "sales-by-item",
        _("Ventas por Item"),
        get_sales_by_item(filters),
        filters,
        module_home_endpoint="ventas.ventas_",
        module_home_label=_("Ventas"),
        filter_mode="sales_by_item",
    )


@reportes.route("/reports/gross-margin")
@login_required
@modulo_activo("sales")
def gross_margin():
    """Genera reporte de margen bruto por ventas."""
    filters = _operational_filters("sales")
    return _render_migrated_operational_report(
        "gross-margin",
        _("Margen Bruto"),
        get_gross_margin(filters),
        filters,
        module_home_endpoint="ventas.ventas_",
        module_home_label=_("Ventas"),
        filter_mode="gross_margin",
    )


@reportes.route("/reports/stock-balance")
@login_required
@modulo_activo("inventory")
def stock_balance():
    """Genera reporte de balance de stock por articulo y bodega."""
    filters = _operational_filters("inventory")
    return _render_migrated_operational_report(
        "stock-balance",
        _("Stock Balance"),
        get_stock_balance(filters),
        filters,
        module_home_endpoint="inventario.inventario_",
        module_home_label=_("Inventario"),
        filter_mode="stock_balance",
    )


@reportes.route("/reports/inventory-valuation")
@login_required
@modulo_activo("inventory")
def inventory_valuation():
    """Genera reporte de valoracion del inventario."""
    filters = _operational_filters("inventory")
    return _render_migrated_operational_report(
        "inventory-valuation",
        _("Valoracion de Inventario"),
        get_inventory_valuation(filters),
        filters,
        module_home_endpoint="inventario.inventario_",
        module_home_label=_("Inventario"),
        filter_mode="inventory_valuation",
    )


@reportes.route("/reports/batches")
@login_required
@modulo_activo("inventory")
def batches():
    """Genera reporte de lotes de inventario."""
    filters = _operational_filters("inventory")
    return _render_migrated_operational_report(
        "batches",
        _("Lotes"),
        get_batch_report(filters),
        filters,
        module_home_endpoint="inventario.inventario_",
        module_home_label=_("Inventario"),
        filter_mode="batches",
    )


@reportes.route("/reports/serials")
@login_required
@modulo_activo("inventory")
def serials():
    """Genera reporte de numeros de serie de inventario."""
    filters = _operational_filters("inventory")
    return _render_migrated_operational_report(
        "serials",
        _("Seriales"),
        get_serial_report(filters),
        filters,
        module_home_endpoint="inventario.inventario_",
        module_home_label=_("Inventario"),
        filter_mode="serials",
    )
