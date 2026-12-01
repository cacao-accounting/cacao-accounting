# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Controlador de rutas para el Pronóstico de Flujo de Caja."""

from datetime import date
from urllib.parse import unquote, urlsplit
from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError
from cacao_accounting.bancos.routes import bancos
from cacao_accounting.database import (
    database,
    CashForecast,
    CashForecastEntry,
    FiscalYear,
)
from cacao_accounting.decorators import exige_acceso_compania, modulo_activo
from cacao_accounting.runtime_mode import is_desktop_mode
from cacao_accounting.contabilidad.auxiliares import (
    obtener_lista_entidades_por_id_razonsocial,
    obtener_lista_monedas,
)
from cacao_accounting.bancos.cash_forecast_service import (
    CashForecastComparisonError,
    CashForecastConversionError,
    _resolve_company_currency,
    get_cash_forecast_matrix,
    get_forecast_comparison,
    out_of_range_forecast_entries,
    validate_forecast_entry_date,
)
from cacao_accounting.numbers import coerce_decimal

from cacao_accounting.i18n import _, _l

CASH_FORECAST_DETAIL_ENDPOINT = "bancos.cash_forecast_detail"
BANCOS_PREFIX = "bancos.bancos_"
PRONOSTICO_NO_MODIFICABLE_MSG = _l("No se pueden modificar pronósticos aprobados o cerrados.")
CASH_FORECAST_ENTRY_TYPES = {"Income", "Expense"}


def _normalize_cash_forecast_entry_type(value: str | None) -> str:
    """Normalize and validate the type of a manual cash forecast entry."""
    normalized = str(value or "").strip().capitalize()
    if normalized not in CASH_FORECAST_ENTRY_TYPES:
        raise ValueError(_("El tipo debe ser Income o Expense."))
    return normalized


def _safe_next_url(value: str | None) -> str | None:
    """Return an internal redirect path and reject external redirect targets."""
    if not value:
        return None
    decoded = unquote(value)
    if "\\" in decoded:
        return None
    parsed = urlsplit(decoded)
    if parsed.scheme or parsed.netloc or not decoded.startswith("/") or decoded.startswith("//"):
        return None
    return decoded


def _check_desktop_mode():
    """Check if desktop mode is active and redirect with a warning if so."""
    if is_desktop_mode():
        flash(_("Proyección de flujo de caja no disponible en modo DESKTOP"), "danger")
        return True
    return False


def _require_forecast_access(forecast: CashForecast, action: str = "consultar") -> None:
    """Require access to the company owning a cash forecast."""
    exige_acceso_compania("cash", forecast.company, action)


@bancos.route("/cash-forecast/list")
@modulo_activo("cash")
@login_required
def cash_forecast_list():
    """Listado de pronósticos de flujo de caja."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    company = request.args.get("company")
    companies = obtener_lista_entidades_por_id_razonsocial()
    if company in (None, "") and companies:
        for code, _name in companies:
            if code:
                company = code
                break
    exige_acceso_compania("cash", company, "consultar")

    forecasts = database.session.query(CashForecast).filter_by(company=company).order_by(CashForecast.created.desc()).all()

    return render_template(
        "bancos/cash_forecast_lista.html",
        forecasts=forecasts,
        companies=companies,
        selected_company=company,
        titulo=_("Pronósticos de Flujo de Caja"),
    )


@bancos.route("/cash-forecast/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def cash_forecast_new():
    """Crea un nuevo pronóstico de flujo de caja (Draft)."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    companies = obtener_lista_entidades_por_id_razonsocial()
    company = request.args.get("company") or request.form.get("company")
    if company in (None, "") and companies:
        for code, _name in companies:
            if code:
                company = code
                break
    exige_acceso_compania("cash", company, "crear")

    fiscal_years = database.session.query(FiscalYear).filter_by(entity=company).all()

    if request.method == "POST":
        result = _handle_cash_forecast_new_post(company)
        if result is not None:
            return result

    return render_template(
        "bancos/cash_forecast_nuevo.html",
        companies=companies,
        selected_company=company,
        fiscal_years=fiscal_years,
        submitted=request.form if request.method == "POST" else None,
        titulo=_("Nuevo Pronóstico de Flujo de Caja"),
    )


def _handle_cash_forecast_new_post(company: str):
    """Procesa el POST del formulario de nuevo pronostico. Retorna redirect o None."""
    exige_acceso_compania("cash", company, "crear")
    version = request.form.get("version", "").strip()
    description = request.form.get("description", "").strip()
    fiscal_year_id = request.form.get("fiscal_year_id")
    periodicity = request.form.get("periodicity")

    if not version or not fiscal_year_id or not periodicity:
        flash(_("Todos los campos obligatorios deben ser completados."), "danger")
        return None

    from cacao_accounting.bancos.cash_forecast_service import CASH_FORECAST_PERIODICITIES

    if periodicity not in CASH_FORECAST_PERIODICITIES:
        flash(_("La periodicidad debe ser semanal o mensual."), "danger")
        return None

    fiscal_year = database.session.get(FiscalYear, fiscal_year_id)
    if not fiscal_year or fiscal_year.entity != company:
        flash(_("El año fiscal seleccionado no pertenece a la compañía indicada."), "danger")
        return None

    existing = (
        database.session.query(CashForecast).filter_by(company=company, fiscal_year_id=fiscal_year_id, version=version).first()
    )
    if existing:
        flash(_("La versión '%(version)s' ya existe para este año fiscal.") % {"version": version}, "danger")
        return None

    forecast = CashForecast(
        version=version,
        description=description,
        fiscal_year_id=fiscal_year_id,
        company=company,
        periodicity=periodicity,
        status="Draft",
        created_by=getattr(current_user, "id", None),
    )
    database.session.add(forecast)
    database.session.commit()
    flash(_("Pronóstico de flujo de caja creado correctamente."), "success")
    return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))


@bancos.route("/cash-forecast/<forecast_id>", methods=["GET"])
@modulo_activo("cash")
@login_required
def cash_forecast_detail(forecast_id):
    """Muestra la matriz YTD y permite gestionar las proyecciones manuales."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    forecast = database.session.get(CashForecast, forecast_id)
    if not forecast:
        abort(404)
    _require_forecast_access(forecast)

    fiscal_year = database.session.get(FiscalYear, forecast.fiscal_year_id)
    currencies = obtener_lista_monedas()

    # Obtener matriz de flujo
    try:
        matrix = get_cash_forecast_matrix(forecast.company, forecast.id)
    except CashForecastConversionError as exc:
        flash(str(exc), "danger")
        matrix = []

    # Obtener entradas manuales de este forecast
    entries = (
        database.session.query(CashForecastEntry)
        .filter_by(forecast_id=forecast.id)
        .order_by(CashForecastEntry.estimated_date.asc())
        .all()
    )

    return render_template(
        "bancos/cash_forecast_detalle.html",
        forecast=forecast,
        fiscal_year=fiscal_year,
        currencies=currencies,
        matrix=matrix,
        entries=entries,
        out_of_range_entries=out_of_range_forecast_entries(forecast),
        titulo=_("Pronóstico de Flujo de Caja:") + " " + forecast.version,
    )


@bancos.route("/cash-forecast/<forecast_id>/approve", methods=["POST"])
@modulo_activo("cash")
@login_required
def cash_forecast_approve(forecast_id):
    """Aprueba el pronóstico y lo hace inmutable."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    forecast = database.session.get(CashForecast, forecast_id)
    if not forecast:
        abort(404)
    _require_forecast_access(forecast, "autorizar")
    if forecast.status != "Draft":
        flash(_("Sólo los pronósticos en estado Borrador pueden ser aprobados."), "danger")
        return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))

    forecast.status = "Approved"
    forecast.approved_by = getattr(current_user, "id", None)
    forecast.approved_at = database.func.now()
    database.session.commit()
    flash(_("Pronóstico de flujo de caja aprobado con éxito."), "success")
    return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))


@bancos.route("/cash-forecast/<forecast_id>/close", methods=["POST"])
@modulo_activo("cash")
@login_required
def cash_forecast_close(forecast_id):
    """Cierra el pronóstico."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    forecast = database.session.get(CashForecast, forecast_id)
    if not forecast:
        abort(404)
    _require_forecast_access(forecast, "autorizar")
    if forecast.status != "Approved":
        flash(_("Sólo los pronósticos en estado Aprobado pueden ser cerrados."), "danger")
        return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))

    forecast.status = "Closed"
    database.session.commit()
    flash(_("Pronóstico de flujo de caja cerrado con éxito."), "success")
    return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))


@bancos.route("/cash-forecast/<forecast_id>/archive", methods=["POST"])
@modulo_activo("cash")
@login_required
def cash_forecast_archive(forecast_id):
    """Archiva el pronóstico."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    forecast = database.session.get(CashForecast, forecast_id)
    if not forecast:
        abort(404)
    _require_forecast_access(forecast, "autorizar")
    if forecast.status not in ("Approved", "Closed"):
        flash(_("Sólo los pronósticos Aprobados o Cerrados pueden ser archivados."), "danger")
        return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))

    forecast.status = "Archived"
    database.session.commit()
    flash(_("Pronóstico de flujo de caja archivado con éxito."), "success")
    return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))


@bancos.route("/cash-forecast/<forecast_id>/delete", methods=["POST"])
@modulo_activo("cash")
@login_required
def cash_forecast_delete(forecast_id):
    """Elimina el pronóstico de flujo de caja si está en Borrador."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    forecast = database.session.get(CashForecast, forecast_id)
    if not forecast:
        abort(404)
    _require_forecast_access(forecast, "anular")
    if forecast.status != "Draft":
        flash(_("Sólo los pronósticos en estado Borrador pueden ser eliminados."), "danger")
        return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))

    company = forecast.company
    database.session.delete(forecast)
    database.session.commit()
    flash(_("Pronóstico de flujo de caja eliminado con éxito."), "success")
    return redirect(url_for("bancos.cash_forecast_list", company=company))


@bancos.route("/cash-forecast/<forecast_id>/entry/add", methods=["POST"])
@modulo_activo("cash")
@login_required
def cash_forecast_entry_add(forecast_id):
    """Añade un movimiento proyectado manual al pronóstico."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    forecast = database.session.get(CashForecast, forecast_id)
    if not forecast:
        abort(404)
    _require_forecast_access(forecast, "editar")
    if forecast.status != "Draft":
        flash(str(PRONOSTICO_NO_MODIFICABLE_MSG), "danger")
        return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))

    try:
        type_ = _normalize_cash_forecast_entry_type(request.form.get("type"))
        concept = request.form.get("concept", "").strip()
        currency = request.form.get("currency")
        amount = coerce_decimal(request.form.get("amount", "0"), "monto", positive=True)
        estimated_date = date.fromisoformat(request.form.get("estimated_date", ""))
        notes = request.form.get("notes", "").strip()

        if not concept or not currency or not estimated_date:
            flash(_("Todos los campos obligatorios deben tener valores válidos."), "danger")
        else:
            validate_forecast_entry_date(forecast, estimated_date)
            entry = CashForecastEntry(
                forecast_id=forecast.id,
                type=type_,
                concept=concept,
                currency=currency,
                amount=amount,
                estimated_date=estimated_date,
                notes=notes,
                created_by=getattr(current_user, "id", None),
            )
            database.session.add(entry)
            database.session.commit()
            flash(_("Proyección manual agregada correctamente."), "success")
    except (ValueError, ArithmeticError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash(_("Error al agregar proyección: %(error)s") % {"error": exc}, "danger")

    next_url = _safe_next_url(request.args.get("next"))
    if next_url:
        return redirect(next_url)
    return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))


@bancos.route("/cash-forecast/<forecast_id>/entry/<entry_id>/delete", methods=["POST"])
@modulo_activo("cash")
@login_required
def cash_forecast_entry_delete(forecast_id, entry_id):
    """Elimina un movimiento proyectado manual del pronóstico."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    forecast = database.session.get(CashForecast, forecast_id)
    if not forecast:
        abort(404)
    _require_forecast_access(forecast, "editar")
    if forecast.status != "Draft":
        flash(str(PRONOSTICO_NO_MODIFICABLE_MSG), "danger")
        return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))

    entry = database.session.get(CashForecastEntry, entry_id)
    if entry and entry.forecast_id == forecast.id:
        database.session.delete(entry)
        database.session.commit()
        flash(_("Proyección manual eliminada correctamente."), "success")

    next_url = _safe_next_url(request.args.get("next"))
    if next_url:
        return redirect(next_url)
    return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))


@bancos.route("/cash-forecast/<forecast_id>/entry/import", methods=["POST"])
@modulo_activo("cash")
@login_required
def cash_forecast_entry_import(forecast_id):
    """Redirige al asistente de importación compartido."""
    forecast = database.session.get(CashForecast, forecast_id)
    if not forecast:
        abort(404)
    _require_forecast_access(forecast, "editar")
    flash(
        _("La importación de proyecciones manuales ahora se realiza a través del asistente de importación compartido."),
        "info",
    )
    return redirect(url_for("imports.new"))


def _cash_forecast_company_selection() -> tuple[str | None, list[tuple[str, str]]]:
    """Resuelve la compañía seleccionada y conserva el catálogo para la vista."""
    companies = obtener_lista_entidades_por_id_razonsocial()
    company = request.args.get("company")
    if company in (None, "") and companies:
        company = next((code for code, _name in companies if code), None)
    return company, companies


def _cash_forecast_comparison(
    company: str | None, base_id: str | None, compare_id: str | None
) -> tuple[CashForecast | None, CashForecast | None, list]:
    """Carga los pronósticos elegidos y calcula su comparación cuando procede."""
    base_forecast = database.session.get(CashForecast, base_id) if base_id else None
    compare_forecast = database.session.get(CashForecast, compare_id) if compare_id else None
    if (base_forecast and base_forecast.company != company) or (compare_forecast and compare_forecast.company != company):
        abort(404)
    comparison = []
    if base_forecast and compare_forecast:
        try:
            comparison = get_forecast_comparison(company, base_id, compare_id)
        except (CashForecastComparisonError, CashForecastConversionError) as exc:
            flash(str(exc), "danger")
    return base_forecast, compare_forecast, comparison


@bancos.route("/cash-forecast/compare", methods=["GET"])
@modulo_activo("cash")
@login_required
def cash_forecast_compare():
    """Formulario y resultado de comparación de pronósticos."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    company, companies = _cash_forecast_company_selection()
    exige_acceso_compania("cash", company, "consultar")

    # Obtener todos los forecast de esta compañía
    forecasts = database.session.query(CashForecast).filter_by(company=company).order_by(CashForecast.version.asc()).all()

    base_id = request.args.get("base_id")
    compare_id = request.args.get("compare_id")

    base_forecast, compare_forecast, comparison = _cash_forecast_comparison(company, base_id, compare_id)
    compare_forecasts = forecasts
    if base_forecast:
        compare_forecasts = [
            forecast
            for forecast in forecasts
            if forecast.fiscal_year_id == base_forecast.fiscal_year_id and forecast.periodicity == base_forecast.periodicity
        ]

    return render_template(
        "bancos/cash_forecast_comparar.html",
        companies=companies,
        selected_company=company,
        forecasts=forecasts,
        compare_forecasts=compare_forecasts,
        base_id=base_id,
        compare_id=compare_id,
        base_forecast=base_forecast,
        compare_forecast=compare_forecast,
        comparison=comparison,
        currency=_resolve_company_currency(str(company or "")),
        titulo=_("Comparación de Escenarios de Flujo de Caja"),
    )


@bancos.route("/cash-forecast/manual-entries", methods=["GET"])
@modulo_activo("cash")
@login_required
def cash_forecast_manual_entries():
    """Vista dedicada para gestionar el Forecast de Entradas manuales."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    company = request.args.get("company")
    companies = obtener_lista_entidades_por_id_razonsocial()
    if company in (None, "") and companies:
        for code, _name in companies:
            if code:
                company = code
                break
    exige_acceso_compania("cash", company, "consultar")

    # Obtener todos los forecast de esta compañía
    forecasts = database.session.query(CashForecast).filter_by(company=company).order_by(CashForecast.version.asc()).all()

    selected_forecast_id = request.args.get("forecast_id")
    # Default to first forecast if not specified
    if not selected_forecast_id and forecasts:
        selected_forecast_id = forecasts[0].id

    selected_forecast = None
    entries = []
    if selected_forecast_id:
        selected_forecast = database.session.get(CashForecast, selected_forecast_id)
        if selected_forecast:
            _require_forecast_access(selected_forecast)
            entries = (
                database.session.query(CashForecastEntry)
                .filter_by(forecast_id=selected_forecast.id)
                .order_by(CashForecastEntry.estimated_date.asc())
                .all()
            )

    currencies = obtener_lista_monedas()

    return render_template(
        "bancos/cash_forecast_entradas.html",
        companies=companies,
        selected_company=company,
        forecasts=forecasts,
        selected_forecast=selected_forecast,
        entries=entries,
        currencies=currencies,
        titulo=_("Forecast de Entradas manuales"),
    )


@bancos.route("/cash-forecast/<forecast_id>/entry/<entry_id>/edit", methods=["POST"])
@modulo_activo("cash")
@login_required
def cash_forecast_entry_edit(forecast_id, entry_id):
    """Edita un movimiento proyectado manual del pronóstico."""
    if _check_desktop_mode():
        return redirect(url_for(BANCOS_PREFIX))

    forecast = database.session.get(CashForecast, forecast_id)
    if not forecast:
        abort(404)
    _require_forecast_access(forecast, "editar")
    if forecast.status != "Draft":
        flash(str(PRONOSTICO_NO_MODIFICABLE_MSG), "danger")
        return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))

    entry = database.session.get(CashForecastEntry, entry_id)
    if not entry or entry.forecast_id != forecast.id:
        abort(404)

    try:
        type_ = _normalize_cash_forecast_entry_type(request.form.get("type"))
        concept = request.form.get("concept", "").strip()
        currency = request.form.get("currency")
        amount = coerce_decimal(request.form.get("amount", "0"), "monto", positive=True)
        estimated_date = date.fromisoformat(request.form.get("estimated_date", ""))
        notes = request.form.get("notes", "").strip()

        if not concept or not currency or not estimated_date:
            flash(_("Todos los campos obligatorios deben tener valores válidos."), "danger")
        else:
            validate_forecast_entry_date(forecast, estimated_date)
            entry.type = type_
            entry.concept = concept
            entry.currency = currency
            entry.amount = amount
            entry.estimated_date = estimated_date
            entry.notes = notes
            database.session.commit()
            flash(_("Proyección manual actualizada correctamente."), "success")
    except (ValueError, ArithmeticError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash(_("Error al actualizar la proyección: %(error)s") % {"error": exc}, "danger")

    next_url = _safe_next_url(request.args.get("next"))
    if next_url:
        return redirect(next_url)
    return redirect(url_for(CASH_FORECAST_DETAIL_ENDPOINT, forecast_id=forecast.id))
