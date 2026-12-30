# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Reportes operativos de subledgers, aging, Kardex y reconciliaciones."""

from __future__ import annotations

import codecs
import csv
from datetime import date, datetime
from decimal import Decimal
from decimal import DecimalException
from io import BytesIO
from typing import Any, Iterator
from urllib.parse import urlencode

from flask import Blueprint, abort, g, render_template, request, send_file, url_for
from flask_login import current_user
from werkzeug.routing import BuildError

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database import Accounts, AccountingPeriod, Book, Entity, SavedReportView, database
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.decorators import resolve_required_company
from cacao_accounting.reportes.services import (
    FinancialReportFilters,
    OperationalReportFilters,
    PaginatedReport,
    _movement_group_expression,
)
from cacao_accounting.version import APPNAME


from cacao_accounting.i18n import _

FECHA_DE_CREACION = "Fecha de creación"

# Etiquetas base en español para los totales y resúmenes de reportes: las
# plantillas las marcan con _() en vez de traducir claves técnicas en inglés.
REPORT_SUMMARY_LABELS_ES: dict[str, str] = {
    "assets": "Activos",
    "liabilities": "Pasivos",
    "equity": "Patrimonio",
    "period_profit": "Utilidad del período",
    "income": "Ingresos",
    "cost": "Costos",
    "expense": "Gastos",
    "gross_profit": "Utilidad bruta",
    "net_profit": "Utilidad neta",
    "opening_balance": "Saldo inicial",
    "debit": "Débito",
    "credit": "Crédito",
    "ending_balance": "Saldo final",
    "difference": "Diferencia",
    "functional_ending_balance": "Saldo en moneda funcional",
    "operating": "Operación",
    "operating_adjustments": "Ajustes de operación",
    "investing": "Inversión",
    "financing": "Financiación",
    "net_change_cash": "Cambio neto de efectivo",
    "cash_opening": "Efectivo inicial",
    "cash_closing": "Efectivo final",
    "company": "Compañía",
    "ledger": "Libro",
    "period": "Período",
    "status": "Estado",
    "records": "Registros",
    "party_type": "Tipo de tercero",
    "as_of_date": "Fecha clave",
    "transaction_currency": "Moneda de transacción",
    "original_amount": "Importe original",
    "paid_amount": "Importe pagado",
    "outstanding_amount": "Saldo pendiente",
    "receipts_amount": "Cobros",
    "payments_amount": "Pagos",
    "subledger_amount": "Importe del submayor",
    "gl_control_amount": "Importe de control del mayor",
}

reportes = Blueprint("reportes", __name__, template_folder="templates")

REPORT_TABLE_HTML = "reportes/report_table.html"

REPORT_PDF_TEMPLATE = "reportes/report_pdf.html"

_SUPPORTED_EXPORT_FORMATS = {"csv", "xlsx", "pdf"}


def _pdf_support_available() -> bool:
    """Indica si la exportación PDF está disponible en este despliegue.

    El renderizado PDF depende de WeasyPrint y sus dependencias nativas
    (pango/cairo), que no están garantizadas en el modo desktop. Se reutiliza
    el mismo criterio que la interfaz de impresión: en desktop la opción PDF se
    oculta y el reporte ofrece CSV/XLSX como alternativa.
    """
    from cacao_accounting.runtime_mode import is_desktop_mode

    if is_desktop_mode():
        return False
    from cacao_accounting.printing.pdf import pdf_available

    return pdf_available()


def _write_report_pdf(
    report_code: str,
    title: str,
    columns: list[str],
    rows: list[list[object]],
    *,
    company: str,
    ledger: str,
    period: str,
    total_rows: list[list[object]] | None = None,
) -> bytes:
    """Renderiza la matriz de un reporte como PDF mediante Jinja2 + WeasyPrint."""
    del report_code
    from cacao_accounting.printing.pdf import render_pdf
    from cacao_accounting.printing.exceptions import TemplateValidationError

    try:
        from flask_babel import get_locale as _babel_get_locale

        _locale = _babel_get_locale()
        lang = str(_locale) if _locale else "es"
    except (ImportError, RuntimeError, KeyError):
        lang = "es"

    html_string = render_template(
        REPORT_PDF_TEMPLATE,
        title=title,
        columns=columns,
        rows=rows,
        total_rows=total_rows or [],
        company=company,
        ledger=ledger,
        period=period,
        generated_on=date.today().isoformat(),
        lang=lang,
    )
    try:
        return render_pdf(html_string)
    except TemplateValidationError as error:
        abort(503, description=str(error))


_COLUMN_LABELS = {
    "posting_date": "Fecha de contabilización",
    "accounting_period": "Período",
    "document_no": "Comprobante",
    "voucher_type": "Tipo",
    "account_code": "Cuenta",
    "account_name": "Nombre de la cuenta",
    "account_type": "Tipo de cuenta",
    "classification": "Sección",
    "debit": "Debe",
    "credit": "Haber",
    "running_balance": "Saldo final",
    "currency": "Moneda",
    "functional_currency": "Moneda funcional",
    "ledger": "Libro",
    "company": "Compañía",
    "opening_balance": "Saldo inicial",
    "ending_balance": "Saldo final",
    "functional_ending_balance": "Saldo en moneda funcional",
    "cost_center": "Centro de costo",
    "unit": "Unidad",
    "project": "Proyecto",
    "party_type": "Tipo de tercero",
    "party_id": "Tercero",
    "party_reference_id": "Referencia del tercero",
    "customer_id": "Cliente",
    "customer_name": "Nombre del cliente",
    "qty": "Cantidad",
    "gross_margin_percentage": "Margen bruto (%)",
    "created_by": "Creado por",
    "created": FECHA_DE_CREACION,
    "created_at": FECHA_DE_CREACION,
    "approved_by": "Aprobado por",
    "approved_at": "Fecha de aprobación",
    "modified_by": "Modificado por",
    "modified_at": "Fecha de modificación",
    "movement_count": "Movimientos",
    "first_movement": "Primer movimiento",
    "last_movement": "Último movimiento",
    "line_comment": "Referencia",
    "reference_type": "Tipo de referencia",
    "is_reversal": "Es reversa",
    "reversal_of": "Reversa de",
    "status": "Estado",
    "voucher_status": "Estado",
    "is_cancelled": "Anulado",
    "cancellation_date": "Fecha de anulación",
    "cancellation_requested_at": "Solicitud de anulación",
    "cancellation_executed_at": "Ejecución de anulación",
    "cancellation_actor": "Responsable de anulación",
    "cancellation_reason": "Motivo de anulación",
    "section": "Sección",
    "amount": "Importe",
    "bank_account": "Cuenta bancaria",
    "party_name": "Tercero",
    "certificate_no": "Certificado",
    "payment_no": "Pago",
    "supplier_name": "Proveedor",
    "supplier_id": "Proveedor",
    "document_type": "Tipo de documento",
    "document_id": "Documento",
    "voucher_id": "Comprobante",
    "transaction_currency": "Moneda de la transacción",
    "due_date": "Fecha de vencimiento",
    "days_to_due": "Días hasta el vencimiento",
    "recon_date": "Fecha de conciliación",
    "recon_type": "Tipo de conciliación",
    "source_type": "Tipo de origen",
    "source_reference": "Referencia de origen",
    "source_id": "Referencia de origen",
    "target_type": "Tipo de destino",
    "target_reference": "Referencia de destino",
    "target_id": "Referencia de destino",
    "reconciliation_id": "Conciliación",
    "account_ids": "Cuentas",
    "basis": "Base de cálculo",
    "area": "Área",
    "income": "Ingresos",
    "cogs": "Costo de ventas",
    "gross_margin": "Margen Bruto",
    "supplier_tax_id": "Identificación fiscal del proveedor",
    "concept": "Concepto de retención",
    "base_amount": "Base imponible",
    "rate": "Tasa",
    "withheld_amount": "Importe retenido",
    "payment_type": "Tipo de pago",
    "incoming_amount": "Importe entrante",
    "outgoing_amount": "Importe saliente",
    "receipts_amount": "Cobros",
    "payments_amount": "Pagos",
    "subledger_amount": "Importe del submayor",
    "gl_control_amount": "Importe de control del mayor",
    "account_no": "Número de cuenta",
    "item_name": "Nombre del artículo",
    "item_code": "Artículo",
    "warehouse": "Bodega",
    "batch_no": "Lote",
    "serial_no": "Serie",
    "expiry_date": "Fecha de vencimiento",
    "manufacturing_date": "Fecha de fabricación",
    "is_active": "Activo",
    "balance_qty": "Cantidad de saldo",
    "incoming_qty": "Cantidad entrante",
    "outgoing_qty": "Cantidad saliente",
    "valuation_rate": "Tasa de valorización del saldo",
    "movement_valuation_rate": "Costo unitario del movimiento",
    "value_change": "Variación de valor",
    "original_amount": "Importe original",
    "paid_amount": "Importe pagado",
    "outstanding_amount": "Saldo pendiente",
    "days": "Días",
    "bucket": "Tramo",
    "0_30": "0-30 días",
    "31_60": "31-60 días",
    "61_90": "61-90 días",
    "over_90": "Más de 90 días",
    "total": "Total general",
    "remarks": "Observaciones",
}
_MONEY_COLUMNS = {
    "debit",
    "credit",
    "difference",
    "opening_balance",
    "ending_balance",
    "functional_ending_balance",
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
    "unclassified_amount",
    "incoming_amount",
    "outgoing_amount",
    "receipts_amount",
    "payments_amount",
    "original_amount",
    "base_amount",
    "withheld_amount",
    "paid_amount",
    "outstanding_amount",
    "total",
    "0_30",
    "31_60",
    "61_90",
    "over_90",
    "value_change",
    "movement_valuation_rate",
    "stock_value",
    "remaining_stock_value",
    "cogs",
    "gross_margin",
    "bank_reconciled_amount",
    "purchase_pending_amount",
}
_QUANTITY_COLUMNS = {
    "qty",
    "incoming_qty",
    "outgoing_qty",
    "balance_qty",
    "actual_qty",
    "shortage_qty",
    "min_stock_qty",
    "remaining_qty",
    "days",
    "days_to_due",
    "days_overdue",
    "inactive_days",
    "movement_count",
}
_RIGHT_ALIGN_COLUMNS = _MONEY_COLUMNS | _QUANTITY_COLUMNS | {"level"}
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
    "show_users",
    "page_size",
    "sort_by",
    "sort_dir",
    "group_by",
)


def _to_decimal_or_zero(value: object) -> Decimal:
    try:
        return value if isinstance(value, Decimal) else Decimal(str(value))
    except DecimalException:
        return Decimal("0")


def _format_number(value: object) -> str:
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except DecimalException:
        return _EMPTY_CELL_VALUE
    formatted = f"{abs(amount):,.2f}"
    return f"({formatted})" if amount < 0 else formatted


def _column_label(column: str, ledger_currency: str | None) -> str:
    author_labels = {
        "created_by": _("Creado por"),
        "created_at": _("Fecha de creación"),
        "approved_by": _("Aprobado por"),
        "approved_at": _("Fecha de aprobación"),
        "modified_by": _("Modificado por"),
        "modified_at": _("Fecha de modificación"),
    }
    if column in author_labels:
        return author_labels[column]
    label = _(_COLUMN_LABELS.get(column, column.replace("_", " ").title()))
    if column in _MONEY_COLUMNS and ledger_currency:
        return f"{label} ({ledger_currency})"
    return label


def _status_labels() -> dict[str, str]:
    """Etiquetas traducibles de estados de documento y de diagnóstico."""
    return {
        "reconciled": _("Conciliado"),
        "partial": _("Parcial"),
        "cancelled": _("Cancelado"),
        "pending": _("Pendiente"),
        "submitted": _("Contabilizado"),
        "draft": _("Borrador"),
        "difference": _("Diferencia"),
        "available": _("Disponible"),
        "delivered": _("Entregado"),
        "posting": _("En registro"),
        "orphan_payment_link": _("Vínculo de pago huérfano"),
        "payment_without_bank_gl": _("Pago sin asiento de banco"),
        "posting_without_bank_transaction": _("Pago sin partida bancaria"),
        "orphan_reconciliation_item": _("Partida de conciliación huérfana"),
        "reconciliation_item_missing_context": _("Partida de conciliación sin contexto cambiario"),
    }


def _payment_type_labels() -> dict[str, str]:
    """Etiquetas traducibles del tipo de pago y de partida bancaria."""
    return {
        "pay": _("Pago"),
        "receive": _("Cobro"),
        "internal_transfer": _("Transferencia interna"),
        "credit_note": _("Nota de crédito"),
        "debit_note": _("Nota de débito"),
        "statement": _("Movimiento bancario"),
    }


def _bucket_labels() -> dict[str, str]:
    """Etiquetas traducibles de los buckets de vencimiento."""
    return {
        "0_7": _("0-7 días"),
        "8_30": _("8-30 días"),
        "31_90": _("31-90 días"),
        "0_30": _("0-30 días"),
        "31_60": _("31-60 días"),
        "61_90": _("61-90 días"),
        "over_90": _("Más de 90 días"),
        "overdue": _("Vencido"),
    }


def _localizable_token(column: str, raw: str) -> str:
    """Resuelve la etiqueta traducible de un código técnico, o el crudo si es desconocido."""
    label_maps = {
        "status": _status_labels,
        "payment_type": _payment_type_labels,
        "bucket": _bucket_labels,
    }
    labels = label_maps[column]()
    return labels.get(raw.lower(), raw)


def _party_type_labels() -> dict[str, str]:
    """Etiquetas traducibles del tipo de tercero."""
    return {"customer": _("Cliente"), "supplier": _("Proveedor")}


def _voucher_status_label(raw: str) -> str:
    """Etiqueta traducible del estado de un comprobante."""
    status_value = raw.lower()
    if status_value == "cancelled":
        return _("Cancelado")
    if status_value == "reversal":
        return _("Reversión")
    return _("Contabilizado")


def _document_type_labels() -> dict[str, str]:
    """Etiquetas traducibles de los tipos documentales que aparecen en reportes."""
    return {
        "sales_invoice": _("Factura de venta"),
        "purchase_invoice": _("Factura de compra"),
        "sales_credit_note": _("Nota de crédito de venta"),
        "purchase_credit_note": _("Nota de crédito de compra"),
        "sales_debit_note": _("Nota de débito de venta"),
        "purchase_debit_note": _("Nota de débito de compra"),
        "sales_return": _("Devolución de venta"),
        "purchase_return": _("Devolución de compra"),
        "sales_order": _("Orden de venta"),
        "purchase_order": _("Orden de compra"),
        "journal_entry": _("Asiento contable"),
        "payment_entry": _("Pago"),
        "stock_entry": _("Movimiento de inventario"),
        "purchase_receipt": _("Recepción de compra"),
        "delivery_note": _("Remisión de venta"),
        "bank_transaction": _("Transacción bancaria"),
        "bank": _("Conciliación bancaria"),
        "bank_diagnostic": _("Diagnóstico bancario"),
        "purchase_reconciliation": _("Conciliación de compras"),
        "purchase_receipt_item": _("Línea de recepción de compra"),
        "gl_entry": _("Asiento contable"),
    }


def _section_labels() -> dict[str, str]:
    """Etiquetas traducibles de las secciones de estados financieros."""
    return {
        "assets": _("ACTIVOS"),
        "liabilities": _("PASIVOS"),
        "equity": _("PATRIMONIO"),
        "income": _("INGRESOS"),
        "cost": _("COSTOS"),
        "expense": _("GASTOS"),
        "gross_profit": _("UTILIDAD BRUTA"),
        "net_profit": _("UTILIDAD NETA"),
        "unclassified": _("SIN CLASIFICACIÓN"),
        "operating": _("Operación"),
        "operating_adjustments": _("AJUSTES AL RESULTADO"),
        "total_operating": _("TOTAL ACTIVIDADES DE OPERACIÓN"),
        "investing": _("ACTIVIDADES DE INVERSIÓN"),
        "total_investing": _("TOTAL ACTIVIDADES DE INVERSIÓN"),
        "financing": _("ACTIVIDADES DE FINANCIAMIENTO"),
        "total_financing": _("TOTAL ACTIVIDADES DE FINANCIAMIENTO"),
        "net_change_cash": _("VARIACIÓN NETA DE EFECTIVO"),
        "cash_opening": _("EFECTIVO AL INICIO DEL PERÍODO"),
        "cash_closing": _("EFECTIVO AL FINAL DEL PERÍODO"),
    }


def _format_cell(column: str, value: object, ledger_currency: str | None) -> str:
    from cacao_accounting import format_amount_for_currency, format_quantity

    if value is None or value == "":
        return _EMPTY_CELL_VALUE
    if isinstance(value, dict):
        return " / ".join(f"{curr} {format_amount_for_currency(val, curr)}" for curr, val in value.items())
    if column in _MONEY_COLUMNS:
        return format_amount_for_currency(value, ledger_currency)
    if column in _QUANTITY_COLUMNS:
        return format_quantity(value)
    if column == "valuation_rate" and isinstance(value, (int, float, Decimal)):
        return format_amount_for_currency(value, ledger_currency)
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    if column in {"is_active", "is_cancelled", "is_reversal"}:
        return _("Sí") if bool(value) else _("No")
    if column in {"document_type", "voucher_type", "source_type", "target_type", "recon_type"}:
        return _document_type_labels().get(str(value).lower(), str(value))
    if column == "party_type":
        return _party_type_labels().get(str(value).lower(), str(value))
    if column == "voucher_status":
        return _voucher_status_label(str(value))
    if column == "section":
        return _section_labels().get(str(value), str(value))
    if column in {"status", "payment_type", "bucket"}:
        return _localizable_token(column, str(value))
    return str(value)


def _build_context_summary(report, report_filters: FinancialReportFilters) -> dict[str, str]:
    ledger_label = report_filters.ledger or "—"
    if report_filters.ledger and report.ledger_currency:
        ledger_label = f"{report_filters.ledger} ({report.ledger_currency})"
    if report_filters.status == "cancelled":
        status_label = _("Cancelado")
    elif report_filters.include_cancellations:
        status_label = _("Todos")
    else:
        status_label = _("Contabilizado")
    period_label = _period_display_label(report_filters)
    return {
        "company": report_filters.company,
        "ledger": ledger_label,
        "period": period_label,
        "status": status_label,
        "records": str(report.total_rows),
    }


def _period_display_label(report_filters: FinancialReportFilters) -> str:
    """Etiqueta de presentación del período o rango seleccionado."""
    if getattr(report_filters, "period_from", None) or getattr(report_filters, "period_to", None):
        from cacao_accounting.reportes.periods import resolve_period_range

        period_range = resolve_period_range(
            report_filters.company, getattr(report_filters, "period_from", None), getattr(report_filters, "period_to", None)
        )
        if period_range is not None:
            return period_range.label
    return report_filters.accounting_period or "—"


def _is_report_balanced(raw_totals: dict[str, Decimal]) -> bool:
    difference = raw_totals.get("difference")
    if difference is None:
        return False
    try:
        return Decimal(str(difference)) == Decimal("0")
    except DecimalException:
        return False


def _unclassified_accounts_count(raw_totals: dict[str, object]) -> int:
    """Devuelve cuántas cuentas sin clasificación advierte el reporte."""
    value = raw_totals.get("unclassified_accounts", 0)
    try:
        return max(int(value), 0)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0


def _build_unclassified_warning(count: int) -> str | None:
    """Construye el mensaje de advertencia por cuentas excluidas del reporte."""
    if count <= 0:
        return None
    message = _(
        "%(count)s cuenta(s) con clasificación vacía o desconocida fueron excluidas de este reporte."
        " Revise la sección SIN CLASIFICACIÓN y corrija el catálogo contable."
    )
    try:
        return message % {"count": count}
    except (KeyError, TypeError, ValueError):  # pragma: no cover - mensaje sin marcadores
        return message


def _load_report_view_options(report_code: str, company: str, user_id: str | None) -> list[Any]:
    """Carga las vistas guardadas visibles para el usuario y la compañía."""
    if not company or not user_id:
        return []
    from cacao_accounting.reportes.saved_views_service import SavedReportViewError, list_saved_views

    try:
        return list(list_saved_views(report_code, company, user_id))
    except SavedReportViewError:
        return []


def _handle_saved_view_action(report_code: str, filters: FinancialReportFilters) -> tuple[FinancialReportFilters, str]:
    """Resuelve y aplica una vista guardada solicitada por la URL."""
    from cacao_accounting.reportes.saved_views_service import (
        SavedReportViewError,
        get_saved_view,
        restore_filters,
        view_display,
    )

    view_key = (request.args.get("saved_view") or "default").strip() or "default"
    g.saved_report_view = None
    g.view_show_users = False
    g.view_advanced = False
    if view_key == "default":
        return filters, "default"
    user_id = getattr(current_user, "id", None)
    try:
        view = get_saved_view(view_key, report_code, filters.company, user_id)
        g.saved_report_view = view
        display = view_display(view)
        g.view_show_users = bool(display.get("show_users"))
        g.view_advanced = bool(display.get("advanced"))
        return restore_filters(filters, view), str(view.id)
    except SavedReportViewError as exc:
        abort(404, description=str(exc))


def _resolve_view_context(report_code: str, filters: FinancialReportFilters) -> tuple[FinancialReportFilters, str, list[Any]]:
    resolved_filters, selected_view = _handle_saved_view_action(report_code, filters)
    return (
        resolved_filters,
        selected_view,
        _load_report_view_options(report_code, resolved_filters.company, getattr(current_user, "id", None)),
    )


def _preferred_columns_from_view(report_code: str, view_key: str) -> list[str]:
    """Devuelve las columnas persistidas por la vista seleccionada."""
    view = getattr(g, "saved_report_view", None)
    if view is None or str(view.id) != str(view_key) or view.report_code != report_code:
        return []
    from cacao_accounting.reportes.saved_views_service import SavedReportViewError, view_display

    try:
        columns = view_display(view).get("visible_columns", [])
    except SavedReportViewError:
        return []
    return [str(column) for column in columns] if isinstance(columns, list) else []


def _preferred_group_by_from_view(report_code: str, view_key: str) -> str:
    """Devuelve la agrupación persistida por la vista seleccionada."""
    view = getattr(g, "saved_report_view", None)
    if view is None or str(view.id) != str(view_key) or view.report_code != report_code:
        return ""
    from cacao_accounting.reportes.saved_views_service import SavedReportViewError, view_display

    try:
        return str(view_display(view).get("group_by") or "")
    except SavedReportViewError:
        return ""


def _resolve_company(company_code: str | None, modulo: str = "accounting") -> str:
    """Resuelve la compañía de un reporte validando su existencia.

    No cae a una compañía predeterminada: si el usuario no indica una compañía
    y no tiene una única compañía autorizada, la petición falla.
    """
    requested_company = resolve_required_company(company_code, modulo)
    company_exists = database.session.execute(
        database.select(Entity.code).where(Entity.code == requested_company)
    ).scalar_one_or_none()
    if company_exists is None:
        abort(400, description=_("La compañía seleccionada no existe."))
    _exige_acceso_reporte_compania(requested_company, modulo)
    return requested_company


def _exige_acceso_reporte_compania(company_code: str, modulo: str = "accounting") -> None:
    """Valida el permiso de reporte y el acceso a la compañía solicitada."""
    user_id = getattr(current_user, "id", None)
    if not getattr(current_user, "is_authenticated", False) or not user_id:
        # Las rutas de reportes exigen sesión; si alguna futura se expone sin
        # ``@login_required``, falla cerrada en lugar de conceder acceso.
        abort(403)
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre(modulo), usuario=user_id)
    if not permisos.reportes or not permisos.tiene_acceso_compania(company_code):
        abort(403)


def _default_ledger_for_company(company_code: str) -> str | None:
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.tiene_acceso_compania(company_code):
        return None
    return (
        database.session.execute(
            database.select(Book.code)
            .where(Book.entity == company_code)
            .order_by(Book.default.desc(), Book.is_primary.desc(), Book.code.asc())
        )
        .scalars()
        .first()
    )


def _validate_requested_ledger(company_code: str, ledger: str) -> None:
    """Rechaza un libro explícito que no sea fuente válida del reporte.

    Un libro inexistente, inactivo o de otra compañía resolvía un reporte
    vacío con HTTP 200, indistinguible de un período sin movimientos. El
    contrato del reporte exige fallar de forma controlada para no presentar
    un resultado ambiguo.
    """
    exists = database.session.execute(
        database.select(Book.id)
        .where(
            Book.entity == company_code,
            Book.status == "activo",
        )
        .where((Book.id == ledger) | (Book.code == ledger))
    ).first()
    if exists is None:
        abort(400, description=_("El libro seleccionado no existe, está inactivo o no pertenece a la compañía."))


def _validate_requested_export() -> None:
    """Rechaza un formato de exportación fuera del contrato del reporte."""
    requested_export = request.args.get("export")
    if requested_export and requested_export not in _SUPPORTED_EXPORT_FORMATS:
        abort(400, description=_("El formato de exportación solicitado no es válido."))


def _default_period_for_company(company_code: str, target_date: date | None = None) -> str | None:
    effective_date = target_date or date.today()
    period_name = (
        database.session.execute(
            database.select(AccountingPeriod.name)
            .where(
                AccountingPeriod.entity == company_code,
                AccountingPeriod.enabled.is_(True),
                AccountingPeriod.start <= effective_date,
                AccountingPeriod.end >= effective_date,
            )
            .order_by(AccountingPeriod.start.desc())
        )
        .scalars()
        .first()
    )
    if period_name:
        return period_name
    return (
        database.session.execute(
            database.select(AccountingPeriod.name)
            .where(AccountingPeriod.entity == company_code, AccountingPeriod.enabled.is_(True))
            .order_by(AccountingPeriod.start.desc())
        )
        .scalars()
        .first()
    )


def _build_drill_down_url(
    values: dict[str, object],
    company: str,
    ledger: str | None,
    period: str | None = None,
    period_from: str | None = None,
    period_to: str | None = None,
) -> str | None:
    account_code = values.get("account_code")
    if account_code in (None, "", _EMPTY_CELL_VALUE):
        return None
    kwargs: dict[str, Any] = {}
    if ledger:
        kwargs["ledger"] = ledger
    if period:
        kwargs["accounting_period"] = period
    if period_from:
        kwargs["accounting_period_from"] = period_from
    if period_to:
        kwargs["accounting_period_to"] = period_to
    return url_for("reportes.account_movement", company=company, account_code=str(account_code), **kwargs)


def _build_voucher_url(values: dict[str, object]) -> str | None:
    """Resolve a document detail route without bypassing its own ACL checks."""
    voucher_type = str(values.get("voucher_type") or "").lower()
    voucher_id = str(
        values.get("__voucher_id") or values.get("voucher_id") or values.get("document_id") or values.get("document_no") or ""
    ).strip()
    endpoints = {
        "journal_entry": ("contabilidad.ver_comprobante", "identifier"),
        "payment_entry": ("bancos.bancos_pago", "payment_id"),
        "sales_invoice": ("ventas.ventas_factura_venta", "invoice_id"),
        "sales_order": ("ventas.ventas_orden_venta", "order_id"),
        "delivery_note": ("ventas.ventas_entrega", "note_id"),
        "sales_quotation": ("ventas.ventas_cotizacion", "quotation_id"),
        "purchase_invoice": ("compras.compras_factura_compra", "invoice_id"),
        "purchase_order": ("compras.compras_orden_compra", "order_id"),
        "purchase_receipt": ("compras.compras_recepcion", "receipt_id"),
        "stock_entry": ("inventario.inventario_entrada", "entry_id"),
    }
    endpoint = endpoints.get(voucher_type)
    if endpoint and voucher_id:
        endpoint_name, identifier_name = endpoint
        try:
            return url_for(endpoint_name, **{identifier_name: voucher_id})  # type: ignore[arg-type]
        except (BuildError, RuntimeError):
            # Unit/report builders also run inside an application context
            # without an active request. Keep the persisted identifier and
            # use the same detail paths that Flask generates in a request.
            fallback_paths = {
                "journal_entry": "/accounting/journal/{id}",
                "payment_entry": "/payment/{id}",
                "sales_invoice": "/sales/sales-invoice/{id}",
                "sales_order": "/sales/sales-order/{id}",
                "delivery_note": "/sales/delivery-note/{id}",
                "sales_quotation": "/sales/sales-quotation/{id}",
                "purchase_invoice": "/buying/purchase-invoice/{id}",
                "purchase_order": "/buying/purchase-order/{id}",
                "purchase_receipt": "/buying/purchase-receipt/{id}",
                "stock_entry": "/inventory/stock-entry/{id}",
            }
            return fallback_paths[voucher_type].format(id=voucher_id)
    return None


def _build_hierarchical_financial_rows(
    report_code: str, source_rows: list[dict[str, object]], company: str
) -> list[dict[str, object]]:
    if report_code not in {"trial-balance", "income-statement", "balance-sheet", "cash-flow"}:
        return source_rows
    sections_order, section_nodes, section_non_account_rows = _collect_section_nodes(source_rows)
    _enrich_section_nodes(section_nodes, company)
    return _flatten_hierarchical_rows(sections_order, section_nodes, section_non_account_rows)


def _ensure_parent_nodes_exist(
    nodes: dict[str, dict[str, object]],
    account_code: str,
    row_section: object,
) -> None:
    """Garantiza que todos los nodos padre existan en la coleccion."""
    code_parts = account_code.split(".")
    for index in range(1, len(code_parts)):
        parent_code = ".".join(code_parts[:index])
        parent_node = nodes.setdefault(
            parent_code,
            {
                "section": row_section,
                "account_code": parent_code,
                "account_name": None,
            },
        )
        if row_section and not parent_node.get("section"):
            parent_node["section"] = row_section


def _collect_section_nodes(
    source_rows: list[dict[str, object]],
) -> tuple[list[str], dict[str, dict[str, dict[str, object]]], dict[str, list[dict[str, object]]]]:
    sections_order: list[str] = []
    section_nodes: dict[str, dict[str, dict[str, object]]] = {}
    section_non_account_rows: dict[str, list[dict[str, object]]] = {}
    for row in source_rows:
        section = str(row.get("section") or "__all__")
        if section not in sections_order:
            sections_order.append(section)
        account_code = str(row.get("account_code") or "").strip()
        if not account_code:
            section_non_account_rows.setdefault(section, []).append(dict(row))
            continue
        nodes = section_nodes.setdefault(section, {})
        existing_node = nodes.get(account_code, {})
        node = {**existing_node, **dict(row)}
        node["account_code"] = account_code
        nodes[account_code] = node
        _ensure_parent_nodes_exist(nodes, account_code, row.get("section"))
    return sections_order, section_nodes, section_non_account_rows


def _build_children_map(codes: set[str]) -> dict[str, list[str]]:
    """Construye mapa de relaciones padre-hijo para códigos de cuenta."""
    children_map: dict[str, list[str]] = {}
    for code in codes:
        parent = ".".join(code.split(".")[:-1])
        if parent:
            children_map.setdefault(parent, []).append(code)
    return children_map


def _compute_numeric_fields(nodes: dict[str, dict[str, object]]) -> set[str]:
    """Calcula los campos numéricos presentes en los nodos."""
    return {
        field
        for row in nodes.values()
        for field, value in row.items()
        if field in _MONEY_COLUMNS and isinstance(value, (int, float, Decimal, str))
    }


def _get_account_names(account_codes: list[str], company: str) -> dict[str, str]:
    """Obtiene nombres de cuentas desde la base de datos."""
    return {
        account.code: account.name
        for account in database.session.execute(
            database.select(Accounts).where(Accounts.entity == company, Accounts.code.in_(account_codes))
        ).scalars()
    }


def _enrich_node_metadata(
    node: dict[str, object],
    node_code: str,
    account_name: str | None,
    children_map: dict[str, list[str]],
) -> None:
    """Enriquece un nodo individual con metadatos calculados."""
    node["account_name"] = node.get("account_name") or account_name or node_code
    node["level"] = node_code.count(".") + 1
    node["is_group"] = bool(children_map.get(node_code))


def _enrich_section_nodes(section_nodes: dict[str, dict[str, dict[str, object]]], company: str) -> None:
    for section, nodes in section_nodes.items():
        if not nodes:
            continue
        account_codes = list(nodes)
        account_names = _get_account_names(account_codes, company)
        numeric_fields = _compute_numeric_fields(nodes)
        children_map = _build_children_map(set(nodes.keys()))
        _propagate_child_amounts_to_parents(nodes, numeric_fields)
        for node_code, node in nodes.items():
            _enrich_node_metadata(node, node_code, account_names.get(node_code), children_map)


def _propagate_child_amounts_to_parents(nodes: dict[str, dict[str, object]], numeric_fields: set[str]) -> None:
    for code in sorted(nodes.keys(), key=lambda value: value.count("."), reverse=True):
        parent = ".".join(code.split(".")[:-1])
        if not parent or parent not in nodes:
            continue
        for field in numeric_fields:
            parent_amount = _to_decimal_or_zero(nodes[parent].get(field))
            child_amount = _to_decimal_or_zero(nodes[code].get(field))
            nodes[parent][field] = parent_amount + child_amount


def _find_root_codes(nodes: dict[str, dict[str, object]]) -> list[str]:
    """Encuentra los códigos raíz que no tienen padre en el mismo conjunto."""
    return sorted(
        [code for code in nodes if ".".join(code.split(".")[:-1]) not in nodes],
        key=str,
    )


def _flatten_section(
    section: str,
    nodes: dict[str, dict[str, object]],
    non_account_rows: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Flattenea una seccion individual."""
    del section
    result: list[dict[str, object]] = []
    if not nodes:
        return list(non_account_rows)
    ordered_children_map = _build_children_map(set(nodes.keys()))
    root_codes = _find_root_codes(nodes)
    result.extend(_flatten_nodes_by_root(nodes, ordered_children_map, root_codes))
    # Los resúmenes de sección (por ejemplo, utilidad del período) se muestran
    # después del detalle para no interrumpir la jerarquía de cuentas.
    result.extend(non_account_rows)
    return result


def _flatten_hierarchical_rows(
    sections_order: list[str],
    section_nodes: dict[str, dict[str, dict[str, object]]],
    section_non_account_rows: dict[str, list[dict[str, object]]],
) -> list[dict[str, object]]:
    flattened_rows: list[dict[str, object]] = []
    for section in sections_order:
        nodes = section_nodes.get(section, {})
        non_account = section_non_account_rows.get(section, [])
        flattened_rows.extend(_flatten_section(section, nodes, non_account))
    return flattened_rows


def _flatten_nodes_by_root(
    nodes: dict[str, dict[str, object]],
    ordered_children_map: dict[str, list[str]],
    root_codes: list[str],
) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []

    def append_node(code: str) -> None:
        result.append(dict(nodes[code]))
        for child_code in sorted(ordered_children_map.get(code, []), key=str):
            append_node(child_code)

    for root_code in root_codes:
        append_node(root_code)
    return result


def _resolve_row_level(row: dict[str, object], account_code: str) -> int:
    level_value = row.get("level")
    if isinstance(level_value, int):
        return level_value
    try:
        if level_value is not None:
            return int(str(level_value))
    except (TypeError, ValueError):
        pass
    return account_code.count(".") + 1 if account_code else 0


def _date_arg(name: str) -> date | None:
    value = request.args.get(name)
    return date.fromisoformat(value) if value else None


def _period_params() -> tuple[str | None, str | None]:
    """Devuelve los identificadores de período (inicio y fin) desde la petición.

    Acepta tanto ``accounting_period_from``/``accounting_period_to`` como la
    variante corta ``period_from``/``period_to`` para compatibilidad.
    """
    period_from = request.args.get("accounting_period_from") or request.args.get("period_from")
    period_to = request.args.get("accounting_period_to") or request.args.get("period_to")
    return period_from, period_to


def _period_picker_payload(company: str, period_from: str | None = None, period_to: str | None = None) -> dict[str, object]:
    """Construye el contexto del selector de rango de períodos en los templates.

    Devuelve la lista de períodos disponibles, el rango activo (``period_from``
    y ``period_to`` como ids) y la cadena legible correspondiente a cada
    identificador (``period_from_label``/``period_to_label``) para que el
    frontend pueda mostrar el nombre del período (e.g. ``01-2026``) en lugar
    del ULID. Cuando no hay criterio explícito se pre-selecciona el período
    contable actual para que el selector y el backend coincidan.
    """
    from cacao_accounting.reportes.periods import current_period_for_company, list_periods_for_company

    active_from, active_to = _period_params()
    period_from = period_from or active_from
    period_to = period_to or active_to
    periods = list(list_periods_for_company(company))
    labels_by_id = {str(period.id): period.name for period in periods}
    serialized_periods = [
        {"id": str(period.id), "name": period.name, "is_closed": bool(period.is_closed)} for period in periods
    ]
    if not period_from and not period_to:
        current = current_period_for_company(company)
        if current is not None:
            period_from = period_to = str(current.id)
    period_to = period_to or period_from or ""
    pf = period_from or ""
    pt = period_to or ""
    return {
        "periods": serialized_periods,
        "period_from": pf,
        "period_to": pt,
        "period_from_label": labels_by_id.get(pf, pf),
        "period_to_label": labels_by_id.get(pt, pt),
    }


def _resolve_as_of_date(company: str) -> date | None:
    """Resuelve la fecha de corte desde un rango de períodos contables.

    El corte de los reportes "as of" es el último día del período final del
    rango seleccionado: el backend lo deriva de ``AccountingPeriod`` y nunca
    confía en fechas calculadas por el navegador. Un ``as_of_date`` manual solo
    se acepta si coincide con el extremo resuelto; de lo contrario se rechaza.
    Sin criterio de período se usa el período contable vigente de la compañía.
    """
    manual = _date_arg("as_of_date")
    period_from, period_to = _period_params()
    if not (period_from or period_to):
        legacy_name = request.args.get("accounting_period")
        if legacy_name:
            period_from = period_to = _resolve_period_id_by_name(company, legacy_name) or legacy_name
    from cacao_accounting.reportes.periods import (
        reject_manual_date_overrides,
        resolve_period_range,
    )

    period_range = resolve_period_range(company, period_from, period_to)
    if period_range is not None:
        reject_manual_date_overrides(request.args, period_range)
        return manual if manual is not None else period_range.period_end
    return None


def _resolve_period_id_by_name(company: str, period_name: str) -> str | None:
    """Resuelve el id de un ``AccountingPeriod`` por nombre dentro de la compañía.

    Devuelve ``None`` si no existe un período con ese nombre para evitar que un
    id inválido llegue a ``resolve_period_range`` y aborte la petición.
    """
    from cacao_accounting.database import AccountingPeriod, database
    from sqlalchemy import select

    return database.session.execute(
        select(AccountingPeriod.id).where(AccountingPeriod.entity == company, AccountingPeriod.name == period_name)
    ).scalar_one_or_none()


def _resolve_date_bounds(company: str) -> tuple[date | None, date | None]:
    """Resuelve ``(date_from, date_to)`` desde un rango de períodos contables.

    El período contable es la dimensión: la ventana se deriva siempre de
    ``AccountingPeriod``. Un ``date_from``/``date_to`` manual solo se acepta si
    coincide exactamente con los límites del período resuelto; de lo contrario la
    petición se rechaza. Sin criterio de período se usa el período vigente de la
    compañía.
    """
    period_from, period_to = _period_params()
    if not (period_from or period_to):
        legacy_name = request.args.get("accounting_period")
        if legacy_name:
            period_from = period_to = _resolve_period_id_by_name(company, legacy_name)
    from cacao_accounting.reportes.periods import (
        reject_manual_date_overrides,
        resolve_period_range,
    )

    period_range = resolve_period_range(company, period_from, period_to)
    if period_range is not None:
        reject_manual_date_overrides(request.args, period_range)
        return period_range.period_start, period_range.period_end
    return None, None


def _int_arg(name: str, default: int) -> int:
    value = request.args.get(name, default=str(default))
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _bool_arg(name: str) -> bool:
    return request.args.get(name, "").lower() in {"1", "true", "yes", "on"}


def _validate_requested_period(company_code: str, period_value: str) -> None:
    """Rechaza un período explícito inexistente o de otra compañía (#1248).

    Sin esta guarda el selector conservaba el valor solicitado, ``_period_bounds``
    devolvía límites nulos y el reporte terminaba mostrando todo el historial,
    indistinguible de una consulta sin filtro temporal.
    """
    exists_for_company = database.session.execute(
        database.select(AccountingPeriod.id)
        .where(AccountingPeriod.entity == company_code)
        .where((AccountingPeriod.id == period_value) | (AccountingPeriod.name == period_value))
    ).first()
    if exists_for_company is not None:
        return
    exists_elsewhere = database.session.execute(
        database.select(AccountingPeriod.id).where(
            (AccountingPeriod.id == period_value) | (AccountingPeriod.name == period_value)
        )
    ).first()
    if exists_elsewhere is not None:
        abort(400, description=_("El periodo contable no pertenece a la compañía seleccionada."))
    abort(400, description=_("No existe el periodo contable seleccionado."))


def _financial_period_filters(company_code: str) -> tuple[str | None, str | None, str | None]:
    """Resolve the selected accounting period and its report date bounds."""
    period_from, period_to = _period_params()
    requested_period = request.args.get("accounting_period")
    if requested_period is not None:
        _validate_requested_period(company_code, requested_period)
    accounting_period = requested_period or _default_period_for_company(company_code)
    if requested_period is None and not (period_from or period_to):
        from cacao_accounting.reportes.periods import resolve_period_range

        default_range = resolve_period_range(company_code, None, None)
        if default_range is not None:
            period_from, period_to = default_range.from_id, default_range.to_id
            accounting_period = default_range.to_name
    if period_from or period_to:
        from cacao_accounting.reportes.periods import reject_manual_date_overrides, resolve_period_range

        period_range = resolve_period_range(company_code, period_from, period_to)
        if period_range is not None:
            reject_manual_date_overrides(request.args, period_range)
            if requested_period is None:
                accounting_period = None if not period_range.single_period else period_range.to_name
    return accounting_period, period_from, period_to or period_from


def _financial_filters() -> FinancialReportFilters:
    company_code = _resolve_company(request.args.get("company"))
    show_cancellations = _bool_arg("show_cancellations")
    requested_status = request.args.get("status") or "submitted"
    status = None if show_cancellations else requested_status
    requested_ledger = request.args.get("ledger") or None
    if requested_ledger:
        _validate_requested_ledger(company_code, requested_ledger)
    ledger = requested_ledger or _default_ledger_for_company(company_code)
    _validate_requested_export()
    accounting_period, period_from, period_to = _financial_period_filters(company_code)
    return FinancialReportFilters(
        company=company_code,
        ledger=ledger,
        accounting_period=accounting_period,
        period_from=period_from,
        period_to=period_to,
        voucher_number=request.args.get("voucher_number") or None,
        account_code=request.args.get("account_code") or None,
        account_from=request.args.get("account_from") or None,
        account_to=request.args.get("account_to") or None,
        cost_center_code=request.args.get("cost_center_code") or None,
        unit_code=request.args.get("unit_code") or None,
        project_code=request.args.get("project_code") or None,
        party_type=request.args.get("party_type") or None,
        party_id=request.args.get("party_id") or None,
        voucher_type=request.args.get("voucher_type") or None,
        status=status,
        include_cancellations=show_cancellations or (status == "cancelled"),
        include_running_balance=_bool_arg("include_running_balance"),
        page=max(_int_arg("page", 1), 1),
        page_size=max(_int_arg("page_size", 100), 1),
        sort_by=request.args.get("sort_by", "posting_date"),
        sort_dir=request.args.get("sort_dir", "asc"),
        export_all=False,
        include_descendants=_bool_arg("include_descendants"),
    )


def _should_run_financial_report() -> bool:
    """Evita cargar datos al abrir la vista sin aplicar filtros explícitos."""
    if request.args.get("apply_filters") in {"1", "true", "yes", "on"}:
        return True
    return "export" in request.args


def _empty_financial_report() -> PaginatedReport:
    return PaginatedReport(rows=[], totals={}, columns=[], total_rows=0, page=1, page_size=100, ledger_currency=None)


def _report_to_matrix(report) -> tuple[list[str], Iterator[list[object]]]:
    """Proyecta una fila a la vez para evitar una segunda matriz en memoria."""
    rows = getattr(report, "rows", [])
    columns = getattr(report, "columns", None) or (list(rows[0].values.keys()) if rows else [])
    data_rows = ([_spreadsheet_value(row.values.get(column)) for column in columns] for row in rows)
    return columns, data_rows


def _spreadsheet_value(value: object) -> object:
    """Export user-controlled text literally rather than as a spreadsheet formula."""
    if isinstance(value, str):
        candidate = value.lstrip("\x00\t\n\r\v\f \u00a0\ufeff")
        if candidate.startswith(("=", "+", "-", "@")):
            return "'" + value
    return value


def _pdf_total_rows(report) -> list[list[object]]:
    """Construye las filas de totales para la exportación PDF de un reporte."""
    totals_raw = getattr(report, "totals", {}) or {}
    ledger_currency = getattr(report, "ledger_currency", None)
    return [
        [_column_label(name, ledger_currency), _format_cell(name, value, ledger_currency)]
        for name, value in totals_raw.items()
        if value is not None
    ]


def _write_operational_report_xlsx(report, report_code: str, title: str, filter_payload: dict[str, object]) -> bytes:
    columns, rows = _report_to_matrix(report)
    ledger_currency = getattr(report, "ledger_currency", None)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = report_code[:31]
    sheet.append([title])
    sheet.append([_("Fecha de generación"), date.today().isoformat()])
    sheet.append([_("Usuario"), _spreadsheet_value(str(getattr(current_user, "user", "")))])
    sheet.append([])
    if columns:
        sheet.append([_column_label(column, ledger_currency) for column in columns])
        sheet.freeze_panes = "A5"
    for row in rows:
        sheet.append(
            [_spreadsheet_value(_format_cell(column, row[index], ledger_currency)) for index, column in enumerate(columns)]
        )
    if report.totals:
        sheet.append([])
    for total_name, total_value in report.totals.items():
        sheet.append(
            [
                _("TOTAL"),
                _column_label(total_name, ledger_currency),
                _spreadsheet_value(_format_cell(total_name, total_value, ledger_currency)),
            ]
        )
    for column_cells in sheet.columns:
        values = [str(cell.value or "") for cell in column_cells]
        max_length = max((len(value) for value in values), default=10)
        sheet.column_dimensions[get_column_letter(column_cells[0].column)].width = min(max(max_length + 2, 12), 60)
    for column in range(1, sheet.max_column + 1):
        sheet.cell(row=4, column=column).alignment = Alignment(horizontal="center")

    filters_sheet = workbook.create_sheet(_("Filtros"))
    filters_sheet.append([_("Filtro"), _("Valor")])
    for key, value in filter_payload.items():
        if value in (None, "", False):
            continue
        filters_sheet.append([_(key.replace("_", " ").title()), _spreadsheet_value(str(value))])
    filters_sheet.freeze_panes = "A2"
    content = BytesIO()
    workbook.save(content)
    return content.getvalue()


def _export_operational_report(report, report_code: str, title: str, filter_payload: dict[str, object]):
    export_format = request.args.get("export")
    if export_format not in _SUPPORTED_EXPORT_FORMATS:
        return None

    columns, rows = _report_to_matrix(report)
    # Los reportes aging (AgingReport) no declaran moneda de libro; el render HTML
    # ya tolera la ausencia con getattr, y la exportación debe ser consistente.
    ledger_currency = getattr(report, "ledger_currency", None)
    if export_format == "csv":
        buffer = BytesIO()
        writer = csv.writer(codecs.getwriter("utf-8")(buffer))
        writer.writerow([_column_label(column, ledger_currency) for column in columns])
        writer.writerows(
            [_spreadsheet_value(_format_cell(column, row[index], ledger_currency)) for index, column in enumerate(columns)]
            for row in rows
        )
        buffer.seek(0)
        return send_file(
            buffer,
            mimetype="text/csv",
            as_attachment=True,
            download_name=f"{report_code}.csv",
        )

    if export_format == "xlsx":
        xlsx_content = _write_operational_report_xlsx(report, report_code, title, filter_payload)
        return send_file(
            BytesIO(xlsx_content),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=f"{report_code}.xlsx",
        )

    if export_format == "pdf":
        if not _pdf_support_available():
            abort(400, description=_("La exportación PDF no está disponible en este despliegue; use Excel o CSV."))
        pdf_content = _write_report_pdf(
            report_code,
            title,
            [_column_label(column, ledger_currency) for column in columns],
            [[_format_cell(column, row[index], ledger_currency) for index, column in enumerate(columns)] for row in rows],
            company=str(filter_payload.get("company") or ""),
            ledger=str(filter_payload.get("ledger") or "") or "—",
            period=str(filter_payload.get("period") or "—"),
            total_rows=_pdf_total_rows(report),
        )
        return send_file(
            BytesIO(pdf_content),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"{report_code}.pdf",
        )

    return None


def _write_financial_report_xlsx(report, report_code: str, title: str, report_filters: FinancialReportFilters) -> bytes:
    columns, rows = _report_to_matrix(report)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = report_code[:31]
    sheet.append([title])
    sheet.append([_("Fecha de generación"), date.today().isoformat()])
    sheet.append([_("Usuario"), _spreadsheet_value(str(getattr(current_user, "user", "")))])
    sheet.append([])
    if columns:
        localized_headers = [_column_label(column, report.ledger_currency) for column in columns]
        sheet.append(localized_headers)
        sheet.freeze_panes = "A5"
    for row in rows:
        sheet.append(
            [
                _spreadsheet_value(_format_cell(column, row[index], report.ledger_currency))
                for index, column in enumerate(columns)
            ]
        )
    if report.totals:
        sheet.append([])
    for total_name, total_value in report.totals.items():
        sheet.append(
            [
                _("TOTAL"),
                _column_label(total_name, report.ledger_currency),
                _spreadsheet_value(_format_cell(total_name, total_value, report.ledger_currency)),
            ]
        )
    for column_cells in sheet.columns:
        values = [str(cell.value or "") for cell in column_cells]
        max_length = max((len(value) for value in values), default=10)
        sheet.column_dimensions[get_column_letter(column_cells[0].column)].width = min(max(max_length + 2, 12), 60)
    for column in range(1, sheet.max_column + 1):
        sheet.cell(row=4, column=column).alignment = Alignment(horizontal="center")

    filters_sheet = workbook.create_sheet(_("Filtros"))
    filters_sheet.append([_("Filtro"), _("Valor")])
    for key in _FINANCIAL_FILTER_FIELDS:
        value = getattr(report_filters, key, None)
        if value in (None, "", False):
            continue
        filters_sheet.append([_(key.replace("_", " ").title()), _spreadsheet_value(str(value))])
    filters_sheet.freeze_panes = "A2"
    content = BytesIO()
    workbook.save(content)
    return content.getvalue()


def _export_financial_report(report, report_code: str, title: str, report_filters: FinancialReportFilters):
    export_format = request.args.get("export")
    if export_format not in _SUPPORTED_EXPORT_FORMATS:
        return None

    columns, rows = _report_to_matrix(report)
    if export_format == "csv":
        buffer = BytesIO()
        writer = csv.writer(codecs.getwriter("utf-8")(buffer))
        writer.writerow(columns)
        writer.writerows(rows)
        buffer.seek(0)
        return send_file(
            buffer,
            mimetype="text/csv",
            as_attachment=True,
            download_name=f"{report_code}.csv",
        )

    if export_format == "xlsx":
        xlsx_content = _write_financial_report_xlsx(report, report_code, title, report_filters)
        return send_file(
            BytesIO(xlsx_content),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=f"{report_code}.xlsx",
        )

    if export_format == "pdf":
        if not _pdf_support_available():
            abort(400, description=_("La exportación PDF no está disponible en este despliegue; use Excel o CSV."))
        pdf_content = _write_report_pdf(
            report_code,
            title,
            [_column_label(column, report.ledger_currency) for column in columns],
            [
                [_format_cell(column, row[index], report.ledger_currency) for index, column in enumerate(columns)]
                for row in rows
            ],
            company=report_filters.company,
            ledger=report_filters.ledger or "—",
            period=_period_display_label(report_filters),
            total_rows=_pdf_total_rows(report),
        )
        return send_file(
            BytesIO(pdf_content),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"{report_code}.pdf",
        )

    return None


def _show_users_enabled() -> bool:
    """Indica si la vista aplicada o la URL piden columnas de autoría."""
    return _bool_arg("show_users") or bool(getattr(g, "view_show_users", False))


def _compute_display_columns(report, report_code: str, saved_view: str) -> list[str]:
    selected_columns = request.args.getlist("visible_columns")
    if not selected_columns:
        selected_columns = _preferred_columns_from_view(report_code, saved_view)
    columns = report.columns or []
    if selected_columns:
        columns = [column for column in columns if column in selected_columns]
    if report_code == "trial-balance":
        columns = [column for column in columns if column != "level"]
    required_authors = {"created_by", "created_at", "approved_by", "approved_at"} if _show_users_enabled() else set()
    display_columns = [
        column
        for column in columns
        if any((row.values.get(column) not in (None, "", "—") for row in report.rows))
        or column in _ALWAYS_VISIBLE_COLUMNS
        or column in required_authors
    ]
    return display_columns if display_columns else columns


def _compute_all_columns(report, report_code: str) -> list[str]:
    extra_columns = ["reference_type", "is_reversal", "reversal_of"]
    all_columns = list(dict.fromkeys([*(report.columns or []), *extra_columns]))
    if report_code == "trial-balance":
        all_columns = [column for column in all_columns if column != "level"]
    return all_columns


def _build_row_metadata(
    source_rows: list[dict[str, object]],
    report_filters: FinancialReportFilters,
) -> list[dict[str, object]]:
    child_counts: dict[str, int] = {}
    for row in source_rows:
        account_code = str(row.get("account_code") or "")
        if not account_code:
            continue
        parent_code = ".".join(account_code.split(".")[:-1])
        if parent_code:
            child_counts[parent_code] = child_counts.get(parent_code, 0) + 1
    row_metadata = []
    for row in source_rows:
        account_code = str(row.get("account_code") or "")
        parent_code = ".".join(account_code.split(".")[:-1]) if account_code else ""
        row_metadata.append(
            {
                "code": account_code,
                "parent": parent_code,
                "section": row.get("section"),
                "has_children": bool(child_counts.get(account_code)),
                "level": _resolve_row_level(row, account_code),
                "drilldown_url": _build_drill_down_url(
                    row,
                    report_filters.company,
                    report_filters.ledger,
                    report_filters.accounting_period,
                    report_filters.period_from,
                    report_filters.period_to,
                ),
                "voucher_url": _build_voucher_url(row),
                "is_group": bool(row.get("is_group")),
            }
        )
    return row_metadata


def _build_display_rows(
    source_rows: list[dict[str, object]],
    row_metadata: list[dict[str, object]],
    display_columns: list[str],
    ledger_currency: str | None,
) -> list[dict[str, object]]:
    display_rows: list[dict[str, object]] = []
    for index, row in enumerate(source_rows):
        formatted_row: dict[str, object] = {
            column: _format_cell(column, row.get(column), ledger_currency) for column in display_columns
        }
        formatted_row["__meta"] = row_metadata[index]
        display_rows.append(formatted_row)
    return display_rows


def _apply_grouping(
    display_rows: list[dict[str, object]],
    source_rows: list[dict[str, object]],
    report,
    report_code: str,
    saved_view: str,
) -> list[dict[str, object]]:
    group_by = request.args.get("group_by") or _preferred_group_by_from_view(report_code, saved_view)
    if report_code == "account-movement" and source_rows and "__group_position" in source_rows[0]:
        return _group_paginated_rows(display_rows, source_rows, group_by, report.ledger_currency)
    if not (report_code == "account-movement" and group_by and group_by in (report.columns or [])):
        return display_rows
    return _group_rows_by_field(display_rows, source_rows, group_by, report.ledger_currency)


def _group_paginated_rows(
    display_rows: list[dict[str, object]], source_rows: list[dict[str, object]], group_by: str, ledger_currency: str | None
) -> list[dict[str, object]]:
    """Presenta continuación y subtotal completo sin materializar otras páginas."""
    grouped: list[dict[str, object]] = []
    column = {"unit_code": "unit", "project_code": "project"}.get(group_by, group_by)
    group_index = -1
    for index, (display, source) in enumerate(zip(display_rows, source_rows)):
        position = int(_to_decimal_or_zero(source.get("__group_position")))
        count = int(_to_decimal_or_zero(source.get("__group_count")))
        if index == 0 or position == 1:
            group_index += 1
            raw_value = source.get("__party_group_label") if group_by == "party_id" else source.get(column)
            group_value = _format_cell(column, raw_value, ledger_currency)
            title = f"{_(group_by.replace('_', ' ').title())}: {group_value}"
            if position > 1:
                title = f"{title} ({_('Continuación')})"
            grouped.append({"__row_type": "group", "__group_title": title})
        row = dict(display)
        row["__tree_group"] = group_index
        grouped.append(row)
        if position == count:
            grouped.append(
                _build_group_subtotal_row(
                    _to_decimal_or_zero(source.get("__group_debit")),
                    _to_decimal_or_zero(source.get("__group_credit")),
                    ledger_currency,
                )
            )
    return grouped


def _group_rows_by_field(
    display_rows: list[dict[str, object]],
    source_rows: list[dict[str, object]],
    group_by: str,
    ledger_currency: str | None,
) -> list[dict[str, object]]:
    """Agrupa el detalle en un bloque único por valor de agrupación.

    El detalle se ordena por su criterio primario (normalmente la fecha) y el
    agrupador es independiente. Agrupar solo las filas consecutivas fragmenta
    el subtotal cuando dos valores se intercalan (A, B, A); por eso cada valor
    se consolida en un único bloque. Los bloques conservan el orden de primera
    aparición y las filas mantienen su orden relativo dentro del grupo.
    """
    grouped_rows: list[dict[str, object]] = []
    group_positions: dict[str, int] = {}
    ordered_rows: list[tuple[int, int, str, dict[str, object]]] = []
    for index, row in enumerate(display_rows):
        group_value = _format_cell(group_by, source_rows[index].get(group_by), ledger_currency)
        group_index = group_positions.setdefault(group_value, len(group_positions))
        ordered_rows.append((group_index, index, group_value, row))
    ordered_rows.sort(key=lambda item: (item[0], item[1]))
    current_group: int | None = None
    group_debit = Decimal("0")
    group_credit = Decimal("0")
    for group_index, _position, group_value, row in ordered_rows:
        if group_index != current_group:
            if current_group is not None:
                grouped_rows.append(_build_group_subtotal_row(group_debit, group_credit, ledger_currency))
            group_title = _(group_by.replace("_", " ").title())
            grouped_rows.append({"__row_type": "group", "__group_title": f"{group_title}: {group_value}"})
            current_group = group_index
            group_debit = Decimal("0")
            group_credit = Decimal("0")
        group_debit = _add_to_decimal_or_zero(group_debit, row.get("debit"))
        group_credit = _add_to_decimal_or_zero(group_credit, row.get("credit"))
        grouped_row = dict(row)
        grouped_row["__tree_group"] = group_index
        grouped_rows.append(grouped_row)
    if current_group is not None:
        grouped_rows.append(_build_group_subtotal_row(group_debit, group_credit, ledger_currency))
    return grouped_rows


def _build_group_subtotal_row(debit: Decimal, credit: Decimal, ledger_currency: str | None) -> dict[str, object]:
    return {
        "__row_type": "group_subtotal",
        "__group_title": _("Subtotal"),
        "debit": _format_cell("debit", debit, ledger_currency),
        "credit": _format_cell("credit", credit, ledger_currency),
    }


def _add_to_decimal_or_zero(current: Decimal, value: object) -> Decimal:
    try:
        return current + Decimal(str(value or "0").replace(",", "").replace("(", "-").replace(")", ""))
    except DecimalException:
        return current


def _render_financial_report(
    report_code: str,
    report_title: str,
    report,
    report_filters: FinancialReportFilters,
    saved_view: str,
    saved_views: list[SavedReportView],
):
    from cacao_accounting.document_authorship import report_authorship

    report = report_authorship(report, report_filters.company, _show_users_enabled())
    export_response = _export_financial_report(report, report_code, report_title, report_filters)
    if export_response is not None:
        return export_response
    display_columns = _compute_display_columns(report, report_code, saved_view)
    all_columns = _compute_all_columns(report, report_code)
    allow_column_selection = report_code in {"account-movement", "account-summary"}
    group_by = request.args.get("group_by") or _preferred_group_by_from_view(report_code, saved_view)
    display_headers = {column: _column_label(column, report.ledger_currency) for column in display_columns}
    all_column_headers = {column: _column_label(column, report.ledger_currency) for column in all_columns}
    source_rows = [dict(row.values) for row in report.rows]
    source_rows = _build_hierarchical_financial_rows(report_code, source_rows, report_filters.company)
    row_metadata = _build_row_metadata(source_rows, report_filters)
    display_rows = _build_display_rows(source_rows, row_metadata, display_columns, report.ledger_currency)
    grouped_rows = _apply_grouping(display_rows, source_rows, report, report_code, saved_view)
    group_page = bool(
        report_code == "account-movement"
        and report.total_rows
        and group_by
        and _movement_group_expression(group_by) is not None
    )
    total_pages = max((report.total_rows + report.page_size - 1) // report.page_size, 1) if group_page else 1
    page_links: dict[str, str] = {}
    if group_page:
        for name, number in (("previous", report.page - 1), ("next", report.page + 1)):
            query = request.args.to_dict(flat=False)
            query["page"] = [str(number)]
            page_links[name] = f"{request.path}?{urlencode(query, doseq=True)}"
    display_totals = {key: _format_cell(key, value, report.ledger_currency) for key, value in report.totals.items()}
    unclassified_count = _unclassified_accounts_count(report.totals)
    period_picker = _period_picker_payload(
        report_filters.company, getattr(report_filters, "period_from", None), getattr(report_filters, "period_to", None)
    )
    saved_view_links: dict[str, str] = {}
    for view in saved_views:
        query = request.args.to_dict(flat=False)
        query["saved_view"] = [str(view.id)]
        saved_view_links[str(view.id)] = f"{request.path}?{urlencode(query, doseq=True)}"
    default_query = request.args.to_dict(flat=False)
    default_query.pop("saved_view", None)
    default_view_url = f"{request.path}?{urlencode(default_query, doseq=True)}" if default_query else request.path
    return render_template(
        "reportes/financial_report.html",
        titulo=f"{report_title} - {APPNAME}",
        report_code=report_code,
        report_title=report_title,
        rows=report.rows,
        columns=display_columns,
        display_headers=display_headers,
        all_column_headers=all_column_headers,
        display_rows=grouped_rows,
        totals=display_totals,
        summary_labels=REPORT_SUMMARY_LABELS_ES,
        total_rows=report.total_rows,
        page=report.page,
        page_size=report.page_size,
        total_pages=total_pages,
        group_page=group_page,
        page_links=page_links,
        ledger_currency=report.ledger_currency,
        context_summary=_build_context_summary(report, report_filters),
        report_filters=report_filters,
        right_align_columns=_RIGHT_ALIGN_COLUMNS,
        is_balanced=_is_report_balanced(report.totals),
        unclassified_accounts=unclassified_count,
        unclassified_warning=_build_unclassified_warning(unclassified_count),
        saved_view=saved_view,
        saved_views=saved_views,
        saved_view_links=saved_view_links,
        default_view_url=default_view_url,
        selected_columns=display_columns,
        all_columns=all_columns,
        allow_column_selection=allow_column_selection,
        group_by=group_by,
        periods=period_picker["periods"],
        period_from=period_picker["period_from"],
        period_to=period_picker["period_to"],
        period_from_label=period_picker["period_from_label"],
        period_to_label=period_picker["period_to_label"],
        pdf_supported=_pdf_support_available(),
    )


def _operational_page_window(report: Any) -> tuple[list[Any], list[Any], int, int, int, list[Any]]:
    """Resolve columns and the visible page for an operational report."""
    rows = list(getattr(report, "rows", []))
    columns = getattr(report, "columns", None) or (
        [key for key in rows[0].values.keys() if not key.startswith("__")] if rows else []
    )
    requested_page = max(request.args.get("page", 1, type=int) or 1, 1)
    requested_page_size = min(max(request.args.get("page_size", 100, type=int) or 100, 1), 500)
    report_total_rows = getattr(report, "total_rows", 0) or 0
    report_page_size = getattr(report, "page_size", 0) or 0
    is_service_paginated = report_total_rows > len(rows) and report_page_size > 0
    page = getattr(report, "page", requested_page) if is_service_paginated else requested_page
    page_size = report_page_size if is_service_paginated else requested_page_size
    total_rows = report_total_rows or len(rows)
    page_rows = rows if is_service_paginated else rows[(page - 1) * page_size : page * page_size]
    return rows, columns, page, page_size, total_rows, page_rows


def _render_operational_framework(
    report_code: str,
    report_title: str,
    report,
    *,
    module_home_endpoint: str,
    module_home_label: str,
    filter_mode: str,
    filter_state: dict[str, object],
    context_summary: dict[str, str],
):
    from cacao_accounting.document_authorship import report_authorship

    report = report_authorship(report, str(filter_state.get("company") or ""), _show_users_enabled())
    export_response = _export_operational_report(report, report_code, report_title, filter_state)
    if export_response is not None:
        return export_response
    totals_raw = getattr(report, "totals", {})
    ledger_currency = getattr(report, "ledger_currency", None)
    company = str(filter_state.get("company") or resolve_required_company(request.args.get("company"), "accounting"))
    display_currency = (
        ledger_currency
        or database.session.execute(database.select(Entity.currency).filter_by(code=company)).scalar_one_or_none()
    )
    _, columns, page, page_size, total_rows, page_rows = _operational_page_window(report)
    bank_amount_columns = {"receipts_amount", "payments_amount", "ending_balance"}
    header_currency = None if report_code == "bank-balance-summary" else ledger_currency
    display_headers = {column: _column_label(column, header_currency) for column in columns}
    display_rows = [
        {
            column: (
                row.values.get(column)
                if column in (_MONEY_COLUMNS | _QUANTITY_COLUMNS) and isinstance(row.values.get(column), (int, float, Decimal))
                else _format_cell(column, row.values.get(column), ledger_currency)
            )
            for column in columns
        }
        for row in page_rows
    ]
    drill_down_urls = [
        {column: _build_voucher_url(row.values) for column in ("document_no", "voucher_id")} for row in page_rows
    ]
    totals = {
        key: (
            value
            if key in (_MONEY_COLUMNS | _QUANTITY_COLUMNS) and isinstance(value, (int, float, Decimal))
            else _format_cell(key, value, ledger_currency)
        )
        for key, value in totals_raw.items()
    }
    bank_currencies = {str(row.values.get("currency")) for row in getattr(report, "rows", []) if row.values.get("currency")}
    bank_total_currency = next(iter(bank_currencies)) if len(bank_currencies) == 1 else None
    total_currency_by_key = {
        key: bank_total_currency if report_code == "bank-balance-summary" and key in bank_amount_columns else display_currency
        for key in totals
    }
    query = request.args.to_dict()

    def _page_url(target_page: int) -> str:
        query["page"] = str(target_page)
        query["page_size"] = str(page_size)
        endpoint = request.endpoint or "reportes.account_summary"
        return str(url_for(endpoint, **query))  # type: ignore[arg-type]

    total_pages = max((total_rows + page_size - 1) // page_size, 1)
    period_picker = _period_picker_payload(
        company,
        str(filter_state.get("accounting_period_from") or ""),
        str(filter_state.get("accounting_period_to") or ""),
    )
    return render_template(
        "reportes/operational_report.html",
        titulo=f"{report_title} - {APPNAME}",
        report_title=report_title,
        report_code=report_code,
        columns=columns,
        display_headers=display_headers,
        display_rows=display_rows,
        drill_down_urls=drill_down_urls,
        totals=totals,
        total_currency_by_key=total_currency_by_key,
        summary_labels=REPORT_SUMMARY_LABELS_ES,
        page=page,
        total_pages=total_pages,
        total_rows=total_rows,
        previous_page_url=_page_url(page - 1) if page > 1 else None,
        next_page_url=_page_url(page + 1) if page < total_pages else None,
        filter_mode=filter_mode,
        filter_state=filter_state,
        context_summary=context_summary,
        right_align_columns=_RIGHT_ALIGN_COLUMNS,
        money_columns=_MONEY_COLUMNS,
        quantity_columns=_QUANTITY_COLUMNS,
        display_currency=display_currency,
        module_home_url=url_for(module_home_endpoint),
        module_home_label=module_home_label,
        periods=period_picker["periods"],
        period_from=period_picker["period_from"],
        period_to=period_picker["period_to"],
        period_from_label=period_picker["period_from_label"],
        period_to_label=period_picker["period_to_label"],
        pdf_supported=_pdf_support_available(),
    )


def _operational_filters(modulo: str = "accounting") -> OperationalReportFilters:
    period_from, period_to = _period_params()
    company = _resolve_company(request.args.get("company"), modulo)
    date_from, date_to = _resolve_date_bounds(company)
    return OperationalReportFilters(
        company=company,
        date_from=date_from,
        date_to=date_to,
        party_id=request.args.get("party_id") or None,
        item_code=request.args.get("item_code") or None,
        warehouse=request.args.get("warehouse") or None,
        period_from=period_from,
        period_to=period_to or period_from,
    )


def _render_operational_report(report_name: str, report, modulo: str = "accounting"):
    company = resolve_required_company(request.args.get("company"), modulo)
    period_picker = _period_picker_payload(company)
    rows = getattr(report, "rows", [])
    totals = getattr(report, "totals", {}) or {}
    column_keys = set(totals)
    for row in rows:
        column_keys.update(getattr(row, "values", {}) or {})
    column_labels = {key: _column_label(key, None) for key in column_keys}
    return render_template(
        REPORT_TABLE_HTML,
        titulo=report_name + " - " + APPNAME,
        report_title=report_name,
        rows=rows,
        totals=totals,
        column_labels=column_labels,
        total_rows=getattr(report, "total_rows", len(getattr(report, "rows", []))),
        periods=period_picker["periods"],
        period_from=period_picker["period_from"],
        period_to=period_picker["period_to"],
        period_from_label=period_picker["period_from_label"],
        period_to_label=period_picker["period_to_label"],
        company=company,
    )


def _operational_context_summary(report, **values: object) -> dict[str, str]:
    # #2646: varios reportes no pueblan total_rows; la cabecera debe reflejar
    # las filas listadas en vez de mostrar "Records: 0" con la tabla llena.
    total_rows = getattr(report, "total_rows", 0) or len(getattr(report, "rows", []))
    summary = {"company": str(values.get("company") or "—"), "records": str(total_rows)}
    for key, value in values.items():
        if key == "company":
            continue
        summary[key] = "—" if value in (None, "") else str(value)
    return summary
