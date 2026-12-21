# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Rutas para el submódulo de Presupuesto."""

from typing import Any

from cacao_accounting.exceptions import flash_error
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.contabilidad.budget_service import BudgetService, BudgetError
from cacao_accounting.contabilidad.budget_import_service import BudgetImportService
from cacao_accounting.contabilidad.budget_report_service import BudgetReportService
from cacao_accounting.contabilidad.forms import FormularioBudget, FormularioBudgetLine
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Book,
    Budget,
    BudgetLine,
    CostCenter,
    FiscalYear,
    Project,
    Unit,
    database,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.decorators import exige_acceso_compania, modulo_activo, verifica_acceso
from cacao_accounting.version import APPNAME
from sqlalchemy.exc import SQLAlchemyError
from cacao_accounting.contabilidad.auxiliares import (
    obtener_lista_entidades_por_id_razonsocial,
    obtener_lista_monedas,
)

from cacao_accounting.runtime_mode import is_desktop_mode


from cacao_accounting.i18n import _

_ENDPOINT_LISTAR = "contabilidad.presupuestos.listar"
_ENDPOINT_DETALLE = "contabilidad.presupuestos.detalle"
_TEMPLATE_PRESUPUESTO_IMPORTAR = "contabilidad/presupuestos/import.html"

presupuestos = Blueprint("presupuestos", __name__)


def _enforce_budget_company_access(company: str, action: str = "consultar") -> None:
    """Valida RBAC y acceso explícito a la compañía del presupuesto."""
    exige_acceso_compania("accounting", company, action)


@presupuestos.before_request
def check_desktop_mode_for_presupuestos():
    """Verify that we are not running in desktop mode for budget features."""
    if is_desktop_mode():
        flash(_("Gestión de presupuesto no disponible en modo DESKTOP"), "danger")
        return redirect(url_for("contabilidad.conta"))


@presupuestos.before_request
def enforce_budget_company_access():
    """Reject budget routes whose record belongs to an unauthorized company."""
    budget_id = request.view_args.get("budget_id") if request.view_args else None
    line_id = request.view_args.get("line_id") if request.view_args else None
    budget = database.session.get(Budget, budget_id) if budget_id else None
    if line_id and budget is None:
        line = database.session.get(BudgetLine, line_id)
        budget = database.session.get(Budget, line.budget_id) if line else None
    if budget is not None:
        action = "consultar"
        if request.method == "POST":
            path = request.path.rstrip("/")
            if path.endswith("/approve"):
                action = "autorizar"
            elif path.endswith("/close"):
                action = "cerrar"
            elif path.endswith("/import"):
                action = "importar"
            elif path.endswith("/delete"):
                action = "eliminar"
            elif "/edit" in path:
                action = "editar"
            else:
                action = "crear"
        _enforce_budget_company_access(budget.company, action)


@presupuestos.route("/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def listar():
    """Listado de presupuestos."""
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    companies = permisos.obtener_companias_autorizadas() if permisos.consultar else []
    query = database.select(Budget).where(Budget.company.in_(companies))
    search = request.args.get("search")
    if search:
        query = query.filter(Budget.name.ilike(f"%{search}%") | Budget.budget_code.ilike(f"%{search}%"))

    consulta = database.paginate(
        query.order_by(Budget.created.desc()),
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    books = database.session.execute(
        database.select(Book).where(Book.id.in_({item.ledger_id for item in consulta.items}))
    ).scalars()
    fiscal_years = database.session.execute(
        database.select(FiscalYear).where(FiscalYear.id.in_({item.fiscal_year_id for item in consulta.items}))
    ).scalars()
    book_codes = {book.id: book.code for book in books}
    fiscal_year_names = {fiscal_year.id: fiscal_year.name for fiscal_year in fiscal_years}
    return render_template(
        "contabilidad/presupuestos/list.html",
        consulta=consulta,
        book_codes=book_codes,
        fiscal_year_names=fiscal_year_names,
        titulo=_("Administrar Presupuestos") + " - " + APPNAME,
    )


@presupuestos.route("/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def nuevo():
    """Nuevo presupuesto."""
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.crear:
        flash(_("No tiene permisos para crear presupuestos."), "danger")
        return redirect(url_for(_ENDPOINT_LISTAR))

    form = FormularioBudget()
    form.company.choices = obtener_lista_entidades_por_id_razonsocial()
    form.currency_id.choices = obtener_lista_monedas()

    if form.validate_on_submit():
        try:
            _enforce_budget_company_access(form.company.data, "crear")
            budget = BudgetService().create_budget(form.data, str(current_user.id))
            flash(_("Presupuesto creado exitosamente."), "success")
            return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget.id))
        except BudgetError as e:
            flash_error(e)

    return render_template(
        "contabilidad/presupuestos/form.html",
        form=form,
        titulo=_("Nuevo Presupuesto") + " - " + APPNAME,
    )


@presupuestos.route("/<budget_id>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def detalle(budget_id):
    """Detalle de presupuesto y sus líneas."""
    budget = database.session.get(Budget, budget_id)
    if not budget:
        flash(_("Presupuesto no encontrado."), "warning")
        return redirect(url_for(_ENDPOINT_LISTAR))
    ledger = database.session.get(Book, budget.ledger_id)
    fiscal_year = database.session.get(FiscalYear, budget.fiscal_year_id)

    lines = (
        database.session.query(BudgetLine, Accounts, CostCenter, AccountingPeriod, Unit, Project)
        .join(Accounts, BudgetLine.account_id == Accounts.id)
        .join(CostCenter, BudgetLine.cost_center_id == CostCenter.id)
        .join(AccountingPeriod, BudgetLine.period_id == AccountingPeriod.id)
        .outerjoin(Unit, BudgetLine.business_unit_id == Unit.id)
        .outerjoin(Project, BudgetLine.project_id == Project.id)
        .filter(BudgetLine.budget_id == budget_id)
        .order_by(AccountingPeriod.start, Accounts.code)
        .all()
    )

    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)

    totals = BudgetService().get_budget_totals(budget_id)
    periods = (
        database.session.query(AccountingPeriod)
        .filter_by(fiscal_year_id=budget.fiscal_year_id)
        .order_by(AccountingPeriod.start)
        .all()
    )

    return render_template(
        "contabilidad/presupuestos/detail.html",
        budget=budget,
        ledger=ledger,
        fiscal_year=fiscal_year,
        lines=lines,
        totals=totals,
        periods=periods,
        permisos=permisos,
        titulo=_("Presupuesto:") + f" {budget.name} - " + APPNAME,
    )


@presupuestos.route("/<budget_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def editar(budget_id):
    """Editar encabezado de presupuesto."""
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.editar:
        flash(_("No tiene permisos para editar presupuestos."), "danger")
        return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))

    budget = database.session.get(Budget, budget_id)
    if not budget:
        flash(_("Presupuesto no encontrado."), "warning")
        return redirect(url_for(_ENDPOINT_LISTAR))

    form = FormularioBudget(obj=budget)
    form.company.choices = obtener_lista_entidades_por_id_razonsocial()
    form.currency_id.choices = obtener_lista_monedas()

    if form.validate_on_submit():
        try:
            BudgetService().update_budget(budget_id, form.data, str(current_user.id))
            flash(_("Presupuesto actualizado."), "success")
            return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))
        except BudgetError as e:
            flash_error(e)

    return render_template(
        "contabilidad/presupuestos/form.html",
        form=form,
        budget=budget,
        titulo=_("Editar Presupuesto") + " - " + APPNAME,
    )


@presupuestos.route("/<budget_id>/line/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def nueva_linea(budget_id):
    """Agregar línea manual."""
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.crear:
        flash(_("No tiene permisos para agregar líneas."), "danger")
        return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))

    budget = database.session.get(Budget, budget_id)
    if not budget or budget.status != "draft":
        flash(_("No se pueden agregar líneas a este presupuesto."), "warning")
        return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))

    form = FormularioBudgetLine()
    # Cargar choices dinámicamente según la compañía del presupuesto
    form.account_id.choices = [
        (a.id, f"{a.code} - {a.name}")
        for a in database.session.query(Accounts).filter_by(entity=budget.company, group=False).all()
    ]
    form.cost_center_id.choices = [
        (c.id, f"{c.code} - {c.name}") for c in database.session.query(CostCenter).filter_by(entity=budget.company).all()
    ]
    form.period_id.choices = [
        (p.id, p.name) for p in database.session.query(AccountingPeriod).filter_by(fiscal_year_id=budget.fiscal_year_id).all()
    ]
    form.business_unit_id.choices = [("", "— Ninguna —")] + [
        (u.id, u.name) for u in database.session.query(Unit).filter_by(entity=budget.company).all()
    ]
    form.project_id.choices = [("", "— Ninguno —")] + [
        (p.id, p.name) for p in database.session.query(Project).filter_by(entity=budget.company).all()
    ]

    if form.validate_on_submit():
        try:
            data = form.data
            if not data.get("business_unit_id"):
                data["business_unit_id"] = None
            if not data.get("project_id"):
                data["project_id"] = None
            BudgetService().add_budget_line(budget_id, data, str(current_user.id))
            flash(_("Línea agregada."), "success")
            return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))
        except BudgetError as e:
            flash_error(e)

    return render_template(
        "contabilidad/presupuestos/line_form.html",
        form=form,
        budget=budget,
        titulo=_("Agregar Línea de Presupuesto") + " - " + APPNAME,
    )


@presupuestos.route("/line/<line_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def editar_linea(line_id):
    """Editar línea manual."""
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.editar:
        flash(_("No tiene permisos para editar líneas."), "danger")
        return redirect(url_for(_ENDPOINT_LISTAR))

    line = database.session.get(BudgetLine, line_id)
    if not line:
        flash(_("Línea no encontrada."), "warning")
        return redirect(url_for(_ENDPOINT_LISTAR))

    budget = database.session.get(Budget, line.budget_id)
    if budget.status != "draft":
        flash(_("Solo se pueden editar líneas en presupuestos en borrador."), "warning")
        return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget.id))

    form = FormularioBudgetLine(obj=line)
    form.account_id.choices = [
        (a.id, f"{a.code} - {a.name}")
        for a in database.session.query(Accounts).filter_by(entity=budget.company, group=False).all()
    ]
    form.cost_center_id.choices = [
        (c.id, f"{c.code} - {c.name}") for c in database.session.query(CostCenter).filter_by(entity=budget.company).all()
    ]
    form.period_id.choices = [
        (p.id, p.name) for p in database.session.query(AccountingPeriod).filter_by(fiscal_year_id=budget.fiscal_year_id).all()
    ]
    form.business_unit_id.choices = [("", "— Ninguna —")] + [
        (u.id, u.name) for u in database.session.query(Unit).filter_by(entity=budget.company).all()
    ]
    form.project_id.choices = [("", "— Ninguno —")] + [
        (p.id, p.name) for p in database.session.query(Project).filter_by(entity=budget.company).all()
    ]

    if form.validate_on_submit():
        try:
            data = form.data
            if not data.get("business_unit_id"):
                data["business_unit_id"] = None
            if not data.get("project_id"):
                data["project_id"] = None
            BudgetService().update_budget_line(line_id, data, str(current_user.id))
            flash(_("Línea actualizada."), "success")
            return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget.id))
        except BudgetError as e:
            flash_error(e)

    return render_template(
        "contabilidad/presupuestos/line_form.html",
        form=form,
        budget=budget,
        line=line,
        titulo=_("Editar Línea de Presupuesto") + " - " + APPNAME,
    )


@presupuestos.route("/line/<line_id>/delete", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def eliminar_linea(line_id):
    """Eliminar línea."""
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.eliminar:
        flash(_("No tiene permisos para eliminar líneas."), "danger")
        return redirect(url_for(_ENDPOINT_LISTAR))

    line = database.session.get(BudgetLine, line_id)
    if not line:
        return redirect(url_for(_ENDPOINT_LISTAR))

    budget_id = line.budget_id
    try:
        BudgetService().delete_budget_line(line_id, str(current_user.id))
        flash(_("Línea eliminada."), "info")
    except BudgetError as e:
        flash_error(e)

    return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))


@presupuestos.route("/<budget_id>/approve", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def aprobar(budget_id):
    """Aprobar presupuesto."""
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.autorizar:
        flash(_("No tiene permisos para aprobar presupuestos."), "danger")
        return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))

    try:
        BudgetService().approve_budget(budget_id, str(current_user.id))
        flash(_("Presupuesto aprobado."), "success")
    except BudgetError as e:
        flash_error(e)
    return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))


@presupuestos.route("/<budget_id>/close", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def cerrar(budget_id):
    """Cerrar presupuesto."""
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.cerrar:
        flash(_("No tiene permisos para cerrar presupuestos."), "danger")
        return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))

    try:
        BudgetService().close_budget(budget_id, str(current_user.id))
        flash(_("Presupuesto cerrado."), "info")
    except BudgetError as e:
        flash_error(e)
    return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))


@presupuestos.route("/<budget_id>/import", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def importar(budget_id):
    """Importar líneas desde hoja de cálculo."""
    budget = database.session.get(Budget, budget_id)
    if not budget or budget.status != "draft":
        flash(_("No se puede importar a este presupuesto."), "warning")
        return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))

    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.importar:
        flash(_("No tiene permisos para realizar importaciones."), "danger")
        return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))

    if request.method == "POST":
        return _handle_budget_import_post(budget, budget_id)

    return render_template(
        _TEMPLATE_PRESUPUESTO_IMPORTAR,
        budget=budget,
        columns=BudgetImportService().get_template_columns(budget_id),
        titulo=_("Importar Presupuesto") + " - " + APPNAME,
    )


def _handle_budget_import_post(budget: Budget, budget_id: str):
    """Maneja el POST de importacion de presupuesto (paso 1 o 2)."""
    import_id = request.form.get("import_id")
    if import_id:
        try:
            BudgetImportService().insert_lines(import_id, str(current_user.id), budget_id=budget_id)
            flash(_("Importación completada exitosamente."), "success")
            return redirect(url_for(_ENDPOINT_DETALLE, budget_id=budget_id))
        except (BudgetError, SQLAlchemyError) as e:
            flash(_("Error al procesar la importación: %(error)s") % {"error": e}, "danger")
    else:
        file = request.files.get("file")
        if not file:
            flash(_("Por favor suba un archivo válido."), "danger")
        else:
            filename = file.filename
            if not filename:
                flash(_("El archivo no tiene nombre válido."), "danger")
            else:
                try:
                    import_service = BudgetImportService()
                    import_obj = import_service.validate_import(budget_id, filename, file.read(), str(current_user.id))
                    staged_lines = import_service.get_staged_lines(import_obj.id, limit=100)

                    return render_template(
                        _TEMPLATE_PRESUPUESTO_IMPORTAR,
                        budget=budget,
                        staged_lines=staged_lines,
                        import_id=import_obj.id,
                        titulo=_("Previsualizar Importación") + " - " + APPNAME,
                    )
                except (BudgetError, ValueError, KeyError, SQLAlchemyError) as e:
                    flash(_("Error al procesar el archivo: %(error)s") % {"error": e}, "danger")
    return render_template(
        _TEMPLATE_PRESUPUESTO_IMPORTAR,
        budget=budget,
        columns=BudgetImportService().get_template_columns(budget_id),
        titulo=_("Importar Presupuesto") + " - " + APPNAME,
    )


def _budget_report_filters(company_id: str | None) -> dict[str, Any]:
    """Reúne los filtros del reporte desde el formulario o la URL."""
    return {
        "company": company_id,
        "ledger_id": request.form.get("ledger_id") or request.args.get("ledger_id"),
        "fiscal_year_id": request.form.get("fiscal_year_id") or request.args.get("fiscal_year_id"),
        "budget_id": request.form.get("budget_id") or request.args.get("budget_id"),
        "granularity": request.form.get("granularity", "month"),
        "cost_center_id": request.form.get("cost_center_id"),
        "business_unit_id": request.form.get("business_unit_id"),
        "project_id": request.form.get("project_id"),
        "account_from": request.form.get("account_from") or request.args.get("account_from"),
        "account_to": request.form.get("account_to") or request.args.get("account_to"),
        "period_from_id": request.form.get("period_from_id") or request.args.get("period_from_id"),
        "period_to_id": request.form.get("period_to_id") or request.args.get("period_to_id"),
    }


def _generate_budget_report(filters: dict[str, Any]) -> Any:
    """Genera el reporte solo para un presupuesto aprobado y completo."""
    if not all([filters["company"], filters["budget_id"], filters["ledger_id"], filters["fiscal_year_id"]]):
        return None
    budget = database.session.get(Budget, str(filters["budget_id"]))
    if budget is None or budget.status != "approved":
        flash(_("El presupuesto debe estar aprobado para generar el reporte."), "warning")
        return None
    try:
        return BudgetReportService().get_real_vs_budget_report(filters)
    except ValueError as e:
        abort(400, description=str(e))
    except SQLAlchemyError as e:
        flash(_("Error al generar reporte: %(error)s") % {"error": e}, "danger")
        return None


@presupuestos.route("/report/real-vs-budget", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def reporte():
    """Generate Real versus Presupuesto report."""
    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.reportes:
        flash(_("No tiene permisos para ver reportes."), "danger")
        return redirect(url_for(_ENDPOINT_LISTAR))

    companies = obtener_lista_entidades_por_id_razonsocial()
    report_data = None
    filters = {}

    # Opciones para filtros
    company_id = request.form.get("company") or request.args.get("company")
    books = []
    fiscal_years = []
    budgets = []
    cost_centers = []
    units = []
    projects = []

    if company_id:
        _enforce_budget_company_access(company_id, "consultar")
        books = database.session.query(Book).filter_by(entity=company_id).all()
        fiscal_years = database.session.query(FiscalYear).filter_by(entity=company_id).all()
        budgets = database.session.query(Budget).filter_by(company=company_id).all()
        cost_centers = database.session.query(CostCenter).filter_by(entity=company_id).all()
        units = database.session.query(Unit).filter_by(entity=company_id).all()
        projects = database.session.query(Project).filter_by(entity=company_id).all()

    if request.method == "POST" or request.args.get("budget_id"):
        filters = _budget_report_filters(company_id)
        report_data = _generate_budget_report(filters)

    return render_template(
        "contabilidad/presupuestos/real_vs_budget.html",
        companies=companies,
        books=books,
        fiscal_years=fiscal_years,
        budgets=budgets,
        cost_centers=cost_centers,
        units=units,
        projects=projects,
        report_data=report_data,
        filters=filters,
        titulo=_("Real versus Presupuesto") + " - " + APPNAME,
    )
