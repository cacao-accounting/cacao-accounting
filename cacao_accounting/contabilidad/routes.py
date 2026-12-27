# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Contabilidad."""

from typing import Any, cast

from decimal import Decimal, InvalidOperation
from datetime import date

from cacao_accounting.exceptions import flash_error
from cacao_accounting.cache import invalidate_cache
from cacao_accounting.default_scope import lock_default_scope

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request

from flask.helpers import url_for

from flask_login import current_user, login_required

from sqlalchemy import false, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from cacao_accounting.contabilidad.services import (
    _company_label,
    _validate_active_entity_submission,
    _accounting_period_status_label,
    _validate_accounting_period_range,
    _validate_entity_can_be_deactivated,
    _resolve_account_parent,
    _validate_account_parent,
    _build_cost_center_edit_form,
    _build_account_edit_form,
    _resolve_cost_center_parent,
    _validate_cost_center_parent,
    _lock_cost_center,
    _lock_cost_center_companies,
    _cost_center_has_children,
    _validate_project_creation_form,
    _populate_project_edit_form,
    _validate_project_edit_form,
    _setup_project_edit_form,
    _render_project_edit_form,
    _resolve_project_budget_currency,
    _update_project_from_form,
    hierarchy_parent_choices,
    commit_hierarchy_change,
    _get_templates_and_applied_ids,
    _get_period_close_checks,
    _monthly_ledger_source_entries,
    _discover_applicable_templates,
    _apply_recurring_templates,
    _record_check_result,
    PeriodCloseError,
    COMPLETED_MONTHLY_CLOSE_STATUSES,
    create_monthly_close_run,
    lock_monthly_close_state,
    finalize_monthly_close,
    reopen_accounting_period,
    _handle_exchange_revaluation_post,
    _build_journal_selected_books,
    _build_journal_lineas,
    _get_journal_currency_label,
    _update_series_sequence,
    validate_monthly_reset_prefix,
    _update_counter_from_form,
    _sync_counter_naming_series_map,
    enforce_close_and_recurring_company_access,
)

try:  # pragma: no cover - fallback defensivo para contextos sin Flask-Babel inicializado.
    from flask_babel import gettext as _babel_gettext
except ImportError:  # pragma: no cover

    def _(value: str) -> str:
        return value

else:

    def _(value: str) -> str:
        try:
            return _babel_gettext(value)
        except (KeyError, RuntimeError):
            return value


from cacao_accounting.contabilidad.presupuesto import presupuestos

from cacao_accounting.contabilidad.auxiliares import (
    build_tree_data,
    obtener_arbol_cuentas,
    obtener_arbol_ccostos,
    obtener_arbol_proyectos,
    obtener_arbol_unidades,
    obtener_catalogo,
    obtener_catalogo_base,
    obtener_catalogo_centros_costo_base,
    obtener_centros_costos,
    obtener_entidad,
    obtener_entidades,
    obtener_lista_entidades_por_id_razonsocial,
    obtener_lista_monedas,
    obtener_lista_monedas_activas,
)

from cacao_accounting.contabilidad.currency_guard import CurrencyGuard, CurrencyGuardError
from cacao_accounting.contabilidad.unique_code import (
    commit_unique_code,
    ensure_unique_code,
    find_code_conflict,
    resolve_unique_code_model,
)

from cacao_accounting.setup.service import (
    available_catalog_files,
    create_company,
)


from cacao_accounting.audit_trail_service import format_document_timeline

from cacao_accounting.database import (
    STATUS,
    Accounts,
    ComprobanteContable,
    ExchangeRevaluation,
    Project,
    RecurringJournalTemplate,
    database,
)

from cacao_accounting.database.helpers import (
    check_hierarchy_cycle,
    get_descendant_ids,
    obtener_id_modulo_por_nombre,
    update_hierarchy_attributes,
)

from cacao_accounting.company_context import authorized_company_codes
from cacao_accounting.decorators import exige_acceso_compania, modulo_activo, verifica_acceso, verifica_permiso

from cacao_accounting.list_filters import apply_list_filters

from cacao_accounting.version import APPNAME


from cacao_accounting.i18n import _, _l

CONFLICTO_AL_GUARDAR = (
    "No se pudo guardar porque los datos entran en conflicto " + "con otro registro. Revise el código y las referencias."
)
CONTABILIDAD_EDITAR_ENTIDAD = "Contabilidad | Editar Entidad"
EDITAR_UNIDAD_DE_NEGOCIO = "Editar Unidad de Negocio"
YA_EXISTE_UNA_TASA_DE_CAMBIO_PARA_ESE_PAR_DE_MON = "Ya existe una tasa de cambio para ese par de monedas y fecha."

PENDING_APPROVAL = "Pending Approval"
CONTABILIDAD_NAMING_SERIES_NUEVA_HTML = "contabilidad/naming_series_nueva.html"
CONTABILIDAD_ENTIDAD_EDITAR_HTML = "contabilidad/entidad_editar.html"
CONTABILIDAD_CASH_FLOW_CONFIG = "contabilidad.cash_flow_config"


def _accounting_company_scope(
    query,
    company_column,
    action: str = "consultar",
):
    """Limit an accounting master-data query to assigned active companies.

    #1828/#2198: en Cloud la clasificación o el rol administrativo no concede
    compañías implícitas; el alcance global del administrador es exclusivo de
    Desktop.
    """
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.runtime_mode import is_desktop_mode

    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if permissions.administrador and is_desktop_mode():
        return query
    permission_name = {"consultar": "consultar", "crear": "crear", "editar": "editar"}.get(action, "consultar")
    companies = permissions.obtener_companias_autorizadas() if getattr(permissions, permission_name, False) else []
    if not companies:
        return query.where(false())
    return query.where(company_column.in_(companies))


def _accounting_config_scope(query, company_column, action: str = "consultar"):
    """Restringe series y contadores a compañías autorizadas.

    Los registros globales (``company IS NULL``) son configuración del sistema
    y permanecen visibles; los de una compañía se limitan a las concesiones
    explícitas del usuario en Cloud (y al bypass documentado de Desktop).
    """
    from sqlalchemy import or_

    companies = _accounting_scoped_companies(action)
    return query.where(or_(company_column.is_(None), company_column.in_(companies)))


def _accounting_scoped_companies(action: str = "consultar") -> list[str]:
    """Compañías sobre las que el usuario puede operar en contabilidad."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database import Entity
    from cacao_accounting.runtime_mode import is_desktop_mode

    if not getattr(current_user, "is_authenticated", False):
        return []
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if permissions.administrador and is_desktop_mode():
        return list(database.session.execute(database.select(Entity.code)).scalars())
    permission_name = {"consultar": "consultar", "crear": "crear", "editar": "editar"}.get(action, "consultar")
    if not getattr(permissions, permission_name, False):
        return []
    return list(permissions.obtener_companias_autorizadas())


def _enforce_accounting_config_company(company: str | None, action: str = "consultar") -> None:
    """Exige acceso explícito a la compañía dueña de una configuración.

    Una serie global (``company`` vacío) es configuración del sistema y no
    pertenece a ninguna compañía; su lectura se conserva para no romper la
    selección de series en los formularios.
    """
    if company:
        exige_acceso_compania("accounting", company, action)


def _enforce_series_write_scope(company: str | None, action: str = "editar") -> None:
    """Valida la escritura de una serie, incluida la configuración global.

    Las series globales afectan la numeración de todas las compañías, por lo
    que solo el administrador del sistema puede crearlas o modificarlas. Una
    serie de compañía exige la concesión explícita sobre esa compañía.
    """
    if company:
        exige_acceso_compania("accounting", company, action)
        return
    from cacao_accounting.admin.services import is_system_admin_user

    if not is_system_admin_user():
        abort(403)


def _enforce_counter_series_scope(naming_series_id: str | None, company: str | None) -> None:
    """Evita vincular un contador externo con la serie de otra compañía."""
    if not naming_series_id:
        return
    from cacao_accounting.database import NamingSeries

    serie = database.session.get(NamingSeries, naming_series_id)
    if serie is None:
        return abort(404)
    if serie.company and serie.company != company:
        abort(403)


def _require_entity_administration_in_cloud() -> None:
    """Reserva la administración global de entidades al administrador en Cloud.

    Crear una compañía o cambiar la compañía predeterminada afecta a todos los
    inquilinos y no es una operación de una compañía concreta. Desktop conserva
    el comportamiento de una sola compañía y su bypass de administrador.
    """
    from cacao_accounting.runtime_mode import is_desktop_mode

    if is_desktop_mode():
        return
    from cacao_accounting.admin.services import is_system_admin_user

    if not is_system_admin_user():
        abort(403)


def _accounting_entity_choices(action: str = "consultar") -> list[tuple[str, str]]:
    """Build company choices using the accounting book ACL."""
    from cacao_accounting.database import Entity

    entities = database.session.execute(_accounting_company_scope(database.select(Entity), Entity.code, action)).scalars()
    return [("", "")] + [(entity.code, entity.name) for entity in entities]


def _fiscal_year_range_conflicts(
    entity: str,
    start_date: date,
    end_date: date,
    *,
    exclude_fiscal_year_id: str | None = None,
) -> bool:
    """Return whether an inclusive fiscal-year range overlaps another year."""
    from cacao_accounting.database import Entity, FiscalYear
    from cacao_accounting.default_scope import lock_default_scope

    # Serializa por compañía también en SQLite, donde FOR UPDATE no aplica.
    lock_default_scope("fiscal_year_range", entity)
    database.session.execute(database.select(Entity.code).where(Entity.code == entity).with_for_update()).scalar_one()
    query = database.select(FiscalYear.id).where(
        FiscalYear.entity == entity,
        FiscalYear.year_start_date <= end_date,
        FiscalYear.year_end_date >= start_date,
    )
    if exclude_fiscal_year_id is not None:
        query = query.where(FiscalYear.id != exclude_fiscal_year_id)
    if database.session.get_bind().dialect.name != "sqlite":
        query = query.with_for_update()
    return database.session.execute(query.limit(1)).scalar_one_or_none() is not None


def _resolve_catalog_company(requested: str | None) -> tuple[str, Any]:
    """Resuelve la compañía del catálogo contable y exige acceso explícito.

    Una compañía solicitada sin autorización se rechaza con 403 en lugar de caer
    silenciosamente en otra compañía (#1546), de modo que el catálogo no revela
    datos ni la existencia de compañías ajenas. Sin parámetro se usa la compañía
    predeterminada si el usuario tiene acceso a ella; en caso contrario, la
    primera compañía autorizada.

    Args:
        requested: Código de compañía recibido en la petición, o ``None``.

    Returns:
        El código de compañía resuelto y la entidad usada por la barra de
        herramientas del árbol.
    """
    if requested:
        exige_acceso_compania("accounting", requested)
        return requested, obtener_entidad(ent=requested)

    companias = authorized_company_codes("accounting")
    if not companias:
        abort(403)
    entidad_predeterminada = obtener_entidad()
    codigo_predeterminado = entidad_predeterminada[0].code if entidad_predeterminada else None
    if codigo_predeterminado in companias:
        return codigo_predeterminado, entidad_predeterminada
    return companias[0], obtener_entidad(ent=companias[0])


def _get_cost_center_by_id(cost_center_id: str):
    """Devuelve un centro de costos identificado por su ULID.

    El código de centro de costos no es único entre compañías, así que la URL
    de detalle, edición y borrado usa el ``id`` (ULID) del registro. Así una
    compañía no puede resolver el centro de otra por coincidencia de código y
    el enlace identifica una sola fila. El registro de una compañía no
    autorizada se rechaza con 403 para no entregar sus datos (#1546).

    Args:
        cost_center_id: ULID del centro de costos solicitado.

    Returns:
        El centro de costos visible para el usuario, o ``None`` si no existe.
    """
    from cacao_accounting.database import CostCenter

    companias = authorized_company_codes("accounting")
    if not companias:
        abort(403)
    registro = database.session.get(CostCenter, cost_center_id)
    if registro is None:
        return None
    if registro.entity not in companias:
        abort(403)
    return registro


def _get_account_by_id(account_id: str):
    """Devuelve una cuenta contable identificada por su ULID.

    La URL de detalle y edición usa el ``id`` de la cuenta para identificar una
    sola fila sin depender del par compañía/código. El registro de una compañía
    no autorizada se rechaza con 403 (#1546).

    Args:
        account_id: ULID de la cuenta contable solicitada.

    Returns:
        La cuenta visible para el usuario, o ``None`` si no existe.
    """
    from cacao_accounting.database import Accounts

    companias = authorized_company_codes("accounting")
    if not companias:
        abort(403)
    registro = database.session.get(Accounts, account_id)
    if registro is None:
        return None
    if registro.entity not in companias:
        abort(403)
    return registro


def _get_unit_by_id(unit_id: str):
    """Devuelve una unidad de negocio identificada por su ULID.

    El código de unidad es único por compañía, no entre compañías, así que la
    URL de detalle, edición y borrado usa el ``id`` del registro. Un registro
    de una compañía no autorizada se rechaza con 403 (#1546).

    Args:
        unit_id: ULID de la unidad de negocio solicitada.

    Returns:
        La unidad visible para el usuario, o ``None`` si no existe.
    """
    from cacao_accounting.database import Unit

    companias = authorized_company_codes("accounting")
    if not companias:
        abort(403)
    registro = database.session.get(Unit, unit_id)
    if registro is None:
        return None
    if registro.entity not in companias:
        abort(403)
    return registro


def _get_project_by_id(project_id: str):
    """Devuelve un proyecto identificado por su ULID.

    El código de proyecto es único por compañía, no entre compañías, así que la
    URL de detalle, edición y borrado usa el ``id`` del registro. Un registro
    de una compañía no autorizada se rechaza con 403 (#1546).

    Args:
        project_id: ULID del proyecto solicitado.

    Returns:
        El proyecto visible para el usuario, o ``None`` si no existe.
    """
    from cacao_accounting.database import Project

    companias = authorized_company_codes("accounting")
    if not companias:
        abort(403)
    registro = database.session.get(Project, project_id)
    if registro is None:
        return None
    if registro.entity not in companias:
        abort(403)
    return registro


def _commit_conflict_message(model_key: str, entity: str | None, code: str | None) -> str:
    """Explica por que la base rechazo el alta de un catalogo por codigo.

    Se usa despues de un commit revertido por conflicto de integridad: el servicio
    decide si el motivo fue el codigo (duplicado en la propia compania o tomado
    por otra) y, cuando no lo es, conserva el aviso generico de conflicto.

    Args:
        model_key: Identificador del catalogo que se intento guardar.
        entity: Codigo de la compania propietaria del registro.
        code: Codigo que se intento registrar.

    Returns:
        El mensaje traducido listo para mostrar.
    """
    return find_code_conflict(model_key, entity, code) or _(CONFLICTO_AL_GUARDAR)


def _journal_list_scope(
    query: Any,
    period_from: str | None,
    period_to: str | None,
    selected_company: str | None,
    companies: list[str],
) -> tuple[Any, str | None, Any]:
    """Aplica el filtro de compañía y período al listado de comprobantes."""
    from cacao_accounting.reportes.periods import resolve_period_range

    period_range = None
    if period_from or period_to:
        company = selected_company or (companies[0] if len(companies) == 1 else None)
        if company is None:
            abort(400, description=_("Seleccione una compañía para aplicar el filtro por período."))
        period_range = resolve_period_range(company, period_from, period_to)
        if period_range is not None:
            query = query.where(ComprobanteContable.entity == company)
            query = query.where(ComprobanteContable.date >= period_range.period_start)
            query = query.where(ComprobanteContable.date <= period_range.period_end)
    else:
        company = selected_company or (companies[0] if len(companies) else None)
    return query, company, period_range


def _journal_list_period_values(
    company: str | None,
    period_from: str | None,
    period_to: str | None,
    period_range: Any,
) -> tuple[list[dict[str, Any]], str | None, str | None]:
    """Prepara períodos y valores activos para los filtros del listado."""
    from cacao_accounting.reportes.periods import list_periods_for_company, resolve_period_range

    periods = [
        {"id": str(item.id), "name": item.name, "is_closed": bool(item.is_closed)}
        for item in list_periods_for_company(cast(str, company))
    ]
    active_from, active_to = period_from, period_to
    if period_range is not None:
        active_from, active_to = period_range.from_id, period_range.to_id
    elif not (active_from or active_to):
        current = resolve_period_range(cast(str, company), None, None)
        active_from = active_to = current.from_id if current is not None else ""
    return periods, active_from, active_to


contabilidad = Blueprint("contabilidad", __name__, template_folder="templates")

# El guard debe colgar del blueprint que la aplicación registra. El blueprint
# homónimo de ``services`` no se registra, por lo que adjuntarlo allí deja las
# rutas de cierre, recurrentes y revalorización sin aislamiento por compañía.
contabilidad.before_request(enforce_close_and_recurring_company_access)

contabilidad.register_blueprint(presupuestos, url_prefix="/presupuestos")

LISTA_ENTIDADES = redirect("/accounting/entity/list")

CONTABILIDAD_LIBROS = "contabilidad.libros"

SIN_PADRE = "Sin padre"

CONTABILIDAD_CCOSTOS = "contabilidad.ccostos"

CONTABILIDAD_PROYECTOS = "contabilidad.proyectos"

CONTABILIDAD_FISCAL_YEAR_LIST = "contabilidad.fiscal_year_list"

CONTABILIDAD_PERIODO_CONTABLE = "contabilidad.periodo_contable"

CONTABILIDAD_VER_PLANTILLA_RECURRENTE = "contabilidad.ver_plantilla_recurrente"

CONTABILIDAD_ASISTENTE_CIERRE_MENSUAL = "contabilidad.asistente_cierre_mensual"

CONTABILIDAD_VER_CIERRE_MENSUAL = "contabilidad.ver_cierre_mensual"

CONTABILIDAD_VER_COMPROBANTE = "contabilidad.ver_comprobante"

CONTABILIDAD_EDITAR_COMPROBANTE = "contabilidad.editar_comprobante"

CONTABILIDAD_NAMING_SERIES_LIST = "contabilidad.naming_series_list"

CONTABILIDAD_EXTERNAL_COUNTER_LIST = "contabilidad.external_counter_list"

CONTABILIDAD_FISCAL_YEAR_CLOSING_LIST = "contabilidad.fiscal_year_closing_list"

CONTABILIDAD_REVALORIZACION_LIST = "contabilidad.revalorizaciones_cambiarias"

CONTABILIDAD_REVALORIZACION_VER = "contabilidad.ver_revalorizacion_cambiaria"

CONTABILIDAD_MONEDAS = "contabilidad.monedas"

CONTABILIDAD_MONEDA_CREAR_TEMPLATE = "contabilidad/moneda_crear.html"

CONTABILIDAD_MONEDA_NO_EXISTE_MESSAGE = _l("La moneda indicada no existe.")

CONTABILIDAD_UNIDADES = "contabilidad.unidades"

CONTABILIDAD_FISCAL_YEAR_CREAR_TEMPLATE = "contabilidad/fiscal_year_crear.html"

CONTABILIDAD_TASA_CAMBIO = "contabilidad.tasa_cambio"

CONTABILIDAD_PERIODO_NO_EXISTE_MESSAGE = _l("Periodo no encontrado.")

CONTABILIDAD_CIERRE_MENSUAL_NO_EXISTE_MESSAGE = _l("Cierre mensual no encontrado.")

ENTIDAD_NO_EXISTE_MSG = _l("La entidad indicada no existe.")

CONTABILIDAD_CUENTAS_ENDPOINT = "contabilidad.cuentas"
CONTABILIDAD_ENTIDAD_ENDPOINT = "contabilidad.entidad"
ENTRADAS_GL_LABEL = _l("entradas GL")
MOVIMIENTOS_INVENTARIO_LABEL = _l("movimientos de inventario")

_TPL_UNIDAD_CREAR = "contabilidad/unidad_crear.html"

_TPL_BOOK_CREAR = "contabilidad/book_crear.html"

_TPL_CUENTA_CREAR = "contabilidad/cuenta_crear.html"

_TPL_CENTRO_COSTO_CREAR = "contabilidad/centro-costo_crear.html"

_TPL_PROYECTO_CREAR = "contabilidad/proyecto_crear.html"

_TPL_PERIODO_CREAR = "contabilidad/periodo_crear.html"

_TPL_TC_CREAR = "contabilidad/tc_crear.html"


def _reject_sensitive_delete(tipo: str, identificador: str) -> None:
    """Rechaza el borrado físico de un maestro protegido por control interno.

    ``tipo`` debe provenir del catálogo de traducciones; el identificador es un
    dato del registro y no necesita traducción.
    """
    flash(
        _(
            "No se puede eliminar %(type)s %(identifier)s: es un maestro protegido. "
            "Desactive el registro para conservar la trazabilidad."
        )
        % {"type": tipo, "identifier": identificador},
        "danger",
    )


def _reject_delete_with_dependencies(label: str, checks: list[tuple[str, Any]]) -> bool:
    """Bloquea eliminaciones cuando existe cualquier registro dependiente.

    ``label`` y los nombres de ``checks`` deben llegar ya traducidos con
    gettext; los identificadores de los registros se interpolan como datos y
    nunca forman parte del msgid.
    """
    dependencies = [name for name, query in checks if database.session.execute(query.limit(1)).first()]
    if not dependencies:
        return False
    message = _(
        "No se puede eliminar %(label)s: existen dependencias (%(dependencies)s). "
        "Desactive el registro para conservar la trazabilidad."
    ) % {
        "label": str(label),
        "dependencies": ", ".join(str(name) for name in dependencies),
    }
    flash(str(message), "danger")
    return True


@contabilidad.route("/currency/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def monedas():
    """Listado de monedas registradas en el sistema."""
    from cacao_accounting.database import Currency

    query = database.select(Currency)
    search = request.args.get("search")
    if search:
        query = query.filter(or_(Currency.code.ilike(f"%{search}%"), Currency.name.ilike(f"%{search}%")))

    CONSULTA = database.paginate(
        query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )

    TITULO = _("Contabilidad | Monedas") + " - " + APPNAME
    return render_template(
        "contabilidad/moneda_lista.html",
        consulta=CONSULTA,
        titulo=TITULO,
    )


@contabilidad.route("/currency/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def nueva_moneda():
    """Formulario para crear una nueva moneda."""
    from cacao_accounting.contabilidad.forms import FormularioMoneda
    from cacao_accounting.database import Currency

    formulario = FormularioMoneda()
    TITULO = _("Contabilidad | Nueva Moneda") + " - " + APPNAME

    if formulario.validate_on_submit():
        DATA = Currency(
            code=formulario.code.data,
            name=formulario.name.data,
            decimals=formulario.decimals.data,
        )
        try:
            CurrencyGuard().apply_currency_create(
                DATA,
                active=bool(formulario.active.data),
                default=bool(formulario.default.data),
            )
        except CurrencyGuardError as error:
            flash_error(error)
        else:
            database.session.add(DATA)
            try:
                database.session.commit()
            except IntegrityError:
                database.session.rollback()
                duplicate = database.session.execute(
                    database.select(Currency.id).where(Currency.code == DATA.code)
                ).scalar_one_or_none()
                if duplicate is None:
                    raise
                flash(_("El código de moneda ya existe."), "danger")
            else:
                return redirect(url_for(CONTABILIDAD_MONEDAS))

    return render_template(
        CONTABILIDAD_MONEDA_CREAR_TEMPLATE,
        titulo=TITULO,
        form=formulario,
    )


@contabilidad.route("/currency/<code>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def moneda(code):
    """Vista de una moneda."""
    from cacao_accounting.database import Currency

    registro = database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none()
    if registro is None:
        flash(_(CONTABILIDAD_MONEDA_NO_EXISTE_MESSAGE), "warning")
        return redirect(url_for(CONTABILIDAD_MONEDAS))

    return render_template(
        "contabilidad/moneda.html",
        registro=registro,
        titulo=_("Contabilidad | Moneda") + f" {registro.code} - " + APPNAME,
    )


@contabilidad.route("/currency/<code>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def editar_moneda(code):
    """Edita una moneda."""
    from cacao_accounting.contabilidad.forms import FormularioMoneda
    from cacao_accounting.database import Currency

    registro = database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none()
    if registro is None:
        flash(_(CONTABILIDAD_MONEDA_NO_EXISTE_MESSAGE), "warning")
        return redirect(url_for(CONTABILIDAD_MONEDAS))

    formulario = FormularioMoneda(obj=registro)
    formulario.code.data = registro.code
    if request.method != "POST":
        formulario.name.data = registro.name
        formulario.decimals.data = registro.decimals
        formulario.active.data = bool(registro.active)
        formulario.default.data = bool(registro.default)
    if formulario.validate_on_submit():
        registro.name = formulario.name.data
        registro.decimals = formulario.decimals.data
        try:
            CurrencyGuard().apply_currency_edit(
                registro,
                active=bool(formulario.active.data),
                default=bool(formulario.default.data),
            )
        except CurrencyGuardError as error:
            flash_error(error)
            return render_template(
                CONTABILIDAD_MONEDA_CREAR_TEMPLATE,
                titulo=_("Contabilidad | Editar Moneda") + f" {registro.code} - " + APPNAME,
                form=formulario,
                edit=True,
            )
        database.session.commit()
        return redirect(url_for("contabilidad.moneda", code=registro.code))

    return render_template(
        CONTABILIDAD_MONEDA_CREAR_TEMPLATE,
        titulo=_("Contabilidad | Editar Moneda") + f" {registro.code} - " + APPNAME,
        form=formulario,
        edit=True,
    )


@contabilidad.route("/currency/<code>/toggle-active", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def currency_toggle_active(code):
    """Habilita o deshabilita una moneda."""
    from cacao_accounting.database import Currency

    registro = database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none()
    if registro is None:
        flash(_(CONTABILIDAD_MONEDA_NO_EXISTE_MESSAGE), "warning")
        return redirect(url_for(CONTABILIDAD_MONEDAS))

    if registro.active:
        try:
            CurrencyGuard().assert_can_deactivate(registro)
        except CurrencyGuardError as error:
            flash_error(error, "warning")
            return redirect(url_for("contabilidad.moneda", code=code))
        registro.active = False
    else:
        registro.active = True

    database.session.commit()
    return redirect(url_for(CONTABILIDAD_MONEDAS))


@contabilidad.route("/")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def conta():
    """Pantalla principal del modulo contabilidad."""
    from cacao_accounting.company_context import get_active_company

    TITULO = _("Módulo Contabilidad") + " - " + APPNAME
    return render_template(
        "contabilidad.html",
        titulo=TITULO,
        company=get_active_company(),
    )


@contabilidad.route("/entity/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def entidades():
    """Listado de entidades."""
    from cacao_accounting.database import Entity

    query = _accounting_company_scope(database.select(Entity), Entity.code)
    search = request.args.get("search")
    if search:
        query = query.filter(
            or_(
                Entity.code.ilike(f"%{search}%"),
                Entity.name.ilike(f"%{search}%"),
                Entity.company_name.ilike(f"%{search}%"),
            )
        )

    CONSULTA = database.paginate(
        query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    TITULO = _("Contabilidad | Entidades") + " - " + APPNAME
    return render_template(
        "contabilidad/entidad_lista.html",
        titulo=TITULO,
        consulta=CONSULTA,
        statusweb=STATUS,
    )


@contabilidad.route("/entity/<entidad_id>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def entidad(entidad_id):
    """Entidad individual."""
    from cacao_accounting.database import Entity

    registro = database.session.execute(database.select(Entity).filter_by(code=entidad_id)).scalar_one_or_none()
    if registro is None:
        flash(_(ENTIDAD_NO_EXISTE_MSG), "warning")
        return redirect(url_for("contabilidad.entidades"))
    exige_acceso_compania("accounting", registro.code, "consultar")

    return render_template(
        "contabilidad/entidad.html",
        registro=registro,
        titulo=_("Contabilidad | Entidad") + f" {registro.code} - " + APPNAME,
    )


@contabilidad.route("/entity/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def nueva_entidad():
    """Formulario para crear una nueva entidad."""
    from cacao_accounting.contabilidad.forms import FormularioEntidad
    from cacao_accounting.database import Entity
    from cacao_accounting.runtime_mode import force_single_entity

    _require_entity_administration_in_cloud()
    if force_single_entity():
        existing = database.session.execute(database.select(database.func.count(Entity.id))).scalar() or 0
        if existing >= 1:
            flash(_("En modo escritorio solo se permite una compañía por base de datos."), "warning")
            return redirect(url_for("contabilidad.entidades"))

    formulario = FormularioEntidad()
    formulario.moneda.choices = obtener_lista_monedas()
    formulario.catalogo_origen.choices = [("", "Seleccione un catálogo existente")] + available_catalog_files()

    TITULO = _("Contabilidad | Nueva Entidad") + " - " + APPNAME
    if formulario.validate_on_submit():
        try:
            ENTIDAD = create_company(
                {
                    "id": formulario.id.data,
                    "razon_social": formulario.razon_social.data,
                    "nombre_comercial": formulario.nombre_comercial.data,
                    "id_fiscal": formulario.id_fiscal.data,
                    "moneda": formulario.moneda.data,
                    "pais": formulario.pais.data,
                    "tipo_entidad": formulario.tipo_entidad.data,
                    "inicio_anio_fiscal": formulario.inicio_anio_fiscal.data,
                    "fin_anio_fiscal": formulario.fin_anio_fiscal.data,
                },
                catalogo_tipo=formulario.catalogo.data,
                country=formulario.pais.data,
                idioma=formulario.idioma.data,
                catalogo_archivo=formulario.catalogo_origen.data if formulario.catalogo.data == "preexistente" else None,
                status="activo",
                default=False,
            )
        except ValueError as exc:
            database.session.rollback()
            flash_error(exc)
            return render_template(
                "contabilidad/entidad_crear.html",
                form=formulario,
                titulo=TITULO,
            )

        from cacao_accounting.compras.purchase_reconciliation_service import seed_matching_config_for_company
        from cacao_accounting.database import Roles, RolesUser, User, UserCompanyAccess

        seed_matching_config_for_company(ENTIDAD.code)

        admin_role = database.session.execute(database.select(Roles.id).filter_by(name="admin")).scalar_one_or_none()
        role_user_ids = set()
        if admin_role:
            role_user_ids = set(
                database.session.execute(
                    database.select(RolesUser.user_id).where(RolesUser.role_id == admin_role, RolesUser.active.is_(True))
                ).scalars()
            )
        admin_users = [
            user
            for user in database.session.execute(database.select(User).where(User.active.is_(True))).scalars()
            if user.classification == "admin" or user.id in role_user_ids
        ]
        existing = {
            (row.user_id, row.company_code)
            for row in database.session.execute(
                database.select(UserCompanyAccess.user_id, UserCompanyAccess.company_code).where(
                    UserCompanyAccess.company_code == ENTIDAD.code
                )
            ).all()
        }
        for user in admin_users:
            key = (user.id, ENTIDAD.code)
            if key not in existing:
                database.session.add(UserCompanyAccess(user_id=user.id, company_code=ENTIDAD.code))
                existing.add(key)

        database.session.commit()
        invalidate_cache("companies")
        invalidate_cache("smart-select-master-data")

        return LISTA_ENTIDADES
    elif request.method == "POST":
        flash(_("Complete los campos correctamente."), "danger")

    return render_template(
        "contabilidad/entidad_crear.html",
        form=formulario,
        titulo=TITULO,
    )


def _entity_identity_error(entity: object, tax_id: str, company_name: str) -> str | None:
    """Valida identidad mínima y unicidad de la entidad antes de persistir."""
    from cacao_accounting.database import Entity

    if not tax_id or not company_name:
        return _("La identificación fiscal y la razón social son obligatorias.")
    conflict = database.session.execute(
        database.select(Entity.code)
        .where(
            database.or_(Entity.tax_id == tax_id, Entity.company_name == company_name),
            Entity.code != getattr(entity, "code"),
        )
        .limit(1)
    ).scalar_one_or_none()
    if conflict is not None:
        return _("Ya existe otra entidad con esa identificación fiscal o razón social.")
    return None


@contabilidad.route("/entity/edit/<id_entidad>", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def editar_entidad(id_entidad):
    """Formulario para editar una entidad."""
    from cacao_accounting.contabilidad.forms import FormularioEntidad
    from cacao_accounting.database import Entity

    ENTIDAD = database.session.execute(database.select(Entity).filter_by(code=id_entidad)).scalar_one_or_none()
    if ENTIDAD is None:
        abort(404)
    exige_acceso_compania("accounting", ENTIDAD.code, "editar")
    formulario = FormularioEntidad()
    formulario.moneda.choices = obtener_lista_monedas()

    if request.method == "POST":
        tax_id = (request.form.get("id_fiscal") or "").strip()
        company_name = (request.form.get("razon_social") or "").strip()
        identity_error = _entity_identity_error(ENTIDAD, tax_id, company_name)
        if identity_error:
            flash(identity_error, "danger")
            return render_template(
                CONTABILIDAD_ENTIDAD_EDITAR_HTML,
                entidad=ENTIDAD,
                form=formulario,
                titulo=_(CONTABILIDAD_EDITAR_ENTIDAD) + f" {ENTIDAD.code} - " + APPNAME,
            )
        habilitado = bool(request.form.get("habilitado"))
        if ENTIDAD.enabled and not habilitado:
            try:
                _validate_entity_can_be_deactivated(ENTIDAD.code)
            except ValueError as error:
                flash_error(error, "warning")
                return redirect(url_for(CONTABILIDAD_ENTIDAD_ENDPOINT, entidad_id=ENTIDAD.code))
        ENTIDAD.tax_id = tax_id
        ENTIDAD.name = request.form.get("nombre_comercial", None)
        ENTIDAD.company_name = company_name
        ENTIDAD.phone1 = request.form.get("telefono1", None)
        ENTIDAD.phone2 = request.form.get("telefono2", None)
        ENTIDAD.e_mail = request.form.get("correo_electronico", None)
        ENTIDAD.fax = request.form.get("fax", None)
        ENTIDAD.web = request.form.get("web", None)
        ENTIDAD.enabled = habilitado
        database.session.add(ENTIDAD)
        try:
            database.session.commit()
        except IntegrityError:
            database.session.rollback()
            flash(_("Ya existe otra entidad con esa identificación fiscal o razón social."), "danger")
            return render_template(
                CONTABILIDAD_ENTIDAD_EDITAR_HTML,
                entidad=ENTIDAD,
                form=formulario,
                titulo=_(CONTABILIDAD_EDITAR_ENTIDAD) + f" {ENTIDAD.code} - " + APPNAME,
            )
        invalidate_cache("companies")
        invalidate_cache("smart-select-master-data")
        return redirect(url_for(CONTABILIDAD_ENTIDAD_ENDPOINT, entidad_id=ENTIDAD.code))
    else:
        DATA = {
            "nombre_comercial": ENTIDAD.name,
            "razon_social": ENTIDAD.company_name,
            "id_fiscal": ENTIDAD.tax_id,
            "correo_electronico": ENTIDAD.e_mail,
            "telefono1": ENTIDAD.phone1,
            "telefono2": ENTIDAD.phone2,
            "fax": ENTIDAD.fax,
            "web": ENTIDAD.web,
            "habilitado": bool(ENTIDAD.enabled),
        }

        formulario = FormularioEntidad(data=DATA)
        formulario.moneda.choices = obtener_lista_monedas()
        return render_template(
            CONTABILIDAD_ENTIDAD_EDITAR_HTML,
            entidad=ENTIDAD,
            form=formulario,
            titulo=_(CONTABILIDAD_EDITAR_ENTIDAD) + f" {ENTIDAD.code} - " + APPNAME,
        )


@contabilidad.route("/entity/delete/<id_entidad>", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "eliminar")
@verifica_acceso("accounting")
def eliminar_entidad(id_entidad):
    """Elimina una entidad de sistema."""
    from cacao_accounting.database import (
        Accounts,
        AccountingPeriod,
        BankAccount,
        Book,
        Budget,
        ComprobanteContable,
        CostCenter,
        Entity,
        FiscalYear,
        GLEntry,
        Project,
        Unit,
    )
    from cacao_accounting.runtime_mode import force_single_entity

    ENTIDAD = database.session.execute(database.select(Entity).filter_by(id=id_entidad)).first()
    if ENTIDAD is None:
        return LISTA_ENTIDADES
    company = ENTIDAD[0].code
    exige_acceso_compania("accounting", company, "eliminar")
    if force_single_entity():
        total = database.session.execute(database.select(database.func.count(Entity.id))).scalar() or 0
        if total <= 1 or bool(ENTIDAD[0].enabled):
            flash(
                _("En modo escritorio no se puede eliminar la única entidad activa."),
                "warning",
            )
            return redirect(url_for(CONTABILIDAD_ENTIDAD_ENDPOINT, entidad_id=company))
    if _reject_delete_with_dependencies(
        _("la entidad %(code)s") % {"code": company},
        [
            (_("años fiscales"), database.select(FiscalYear.id).filter_by(entity=company)),
            (_("períodos contables"), database.select(AccountingPeriod.id).filter_by(entity=company)),
            (_("libros"), database.select(Book.id).filter_by(entity=company)),
            (_("cuentas"), database.select(Accounts.id).filter_by(entity=company)),
            (_("centros de costo"), database.select(CostCenter.id).filter_by(entity=company)),
            (_("unidades"), database.select(Unit.id).filter_by(entity=company)),
            (_("proyectos"), database.select(Project.id).filter_by(entity=company)),
            (_("presupuestos"), database.select(Budget.id).filter_by(company=company)),
            (_("comprobantes"), database.select(ComprobanteContable.id).filter_by(entity=company)),
            (_(ENTRADAS_GL_LABEL), database.select(GLEntry.id).filter_by(company=company)),
            (_("cuentas bancarias"), database.select(BankAccount.id).filter_by(company=company)),
        ],
    ):
        return redirect(url_for(CONTABILIDAD_ENTIDAD_ENDPOINT, entidad_id=company))
    database.session.delete(ENTIDAD[0])
    try:
        database.session.commit()
    except ValueError:
        database.session.rollback()
        flash(
            _("La eliminación de entidades no está disponible en modo Cloud; utilice Inactivar."),
            "danger",
        )
        return redirect(url_for(CONTABILIDAD_ENTIDAD_ENDPOINT, entidad_id=company))
    invalidate_cache("companies")
    invalidate_cache("smart-select-master-data")

    return LISTA_ENTIDADES


@contabilidad.route("/entity/set_inactive/<id_entidad>")
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def inactivar_entidad(id_entidad):
    """Estable una entidad como inactiva."""
    from cacao_accounting.database import Entity

    ENTIDAD = database.session.execute(database.select(Entity).filter_by(id=id_entidad)).first()
    if ENTIDAD is None:
        return LISTA_ENTIDADES
    exige_acceso_compania("accounting", ENTIDAD[0].code, "editar")
    try:
        _validate_entity_can_be_deactivated(ENTIDAD[0].code)
    except ValueError as error:
        flash_error(error, "warning")
        return redirect(url_for(CONTABILIDAD_ENTIDAD_ENDPOINT, entidad_id=ENTIDAD[0].code))
    ENTIDAD[0].enabled = False
    ENTIDAD[0].status = "inactivo"
    database.session.commit()
    invalidate_cache("companies")
    invalidate_cache("smart-select-master-data")

    return LISTA_ENTIDADES


@contabilidad.route("/entity/set_active/<id_entidad>")
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def activar_entidad(id_entidad):
    """Estable una entidad como inactiva."""
    from cacao_accounting.database import Entity

    ENTIDAD = database.session.execute(database.select(Entity).filter_by(id=id_entidad)).first()
    if ENTIDAD is None:
        return LISTA_ENTIDADES
    exige_acceso_compania("accounting", ENTIDAD[0].code, "editar")
    ENTIDAD[0].enabled = True
    if ENTIDAD[0].status != "predeterminado":
        ENTIDAD[0].status = "activo"
    database.session.commit()
    invalidate_cache("companies")
    invalidate_cache("smart-select-master-data")

    return LISTA_ENTIDADES


@contabilidad.route("/entity/set_default/<id_entidad>")
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def predeterminar_entidad(id_entidad):
    """Establece una entidad como predeterminada."""
    from cacao_accounting.database import Entity

    _require_entity_administration_in_cloud()
    # Serializa la transición entre escritores concurrentes en PostgreSQL;
    # SQLite la ignora y conserva el modo desktop de un solo usuario.
    entidades = database.session.execute(database.select(Entity).with_for_update()).scalars().all()
    objetivo = next((entidad for entidad in entidades if entidad.id == id_entidad), None)
    if objetivo is None:
        abort(404)
    for entidad in entidades:
        entidad.default = entidad.id == id_entidad
        if entidad.id == id_entidad:
            entidad.status = "default"
        elif entidad.status == "default":
            entidad.status = "activo"
    database.session.commit()
    invalidate_cache("companies")
    invalidate_cache("smart-select-master-data")

    return LISTA_ENTIDADES


@contabilidad.route("/unit/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def unidades():
    """Listado de unidades de negocios."""
    entidad_actual_code, entidad_actual = _resolve_catalog_company(request.args.get("entidad"))
    arbol = obtener_arbol_unidades(entidad_=entidad_actual_code)
    tree_roots, tree_all = build_tree_data(
        arbol,
        parent_field="parent_id",
        id_field="id",
        get_url_func=lambda n: url_for("contabilidad.unidad", id_unidad=n.id),
    )

    TITULO = _("Contabilidad | Unidades de Negocio") + " - " + APPNAME
    return render_template(
        "contabilidad/unidad_lista.html",
        titulo=TITULO,
        tree_roots=tree_roots,
        tree_all=tree_all,
        entidades=obtener_entidades(),
        entidad=entidad_actual,
        entidad_actual_code=entidad_actual_code,
        statusweb=STATUS,
    )


@contabilidad.route("/hierarchy/<node_type>/parents")
@login_required
@modulo_activo("accounting")
def hierarchy_parent_options(node_type: str):
    """Load parent choices only for a company the user can operate in."""
    from cacao_accounting.database import Unit

    models: dict[str, Any] = {"unit": Unit, "project": Project}
    model = models.get(node_type)
    if model is None:
        abort(404)

    entity = request.args.get("entity")
    action = request.args.get("action")
    if not entity or action not in {"crear", "editar"}:
        abort(400)
    exige_acceso_compania("accounting", entity, action)

    exclude_ids: set[str] = set()
    exclude_id = request.args.get("exclude_id")
    if exclude_id:
        excluded_node_id = database.session.execute(
            database.select(model.id).where(model.id == exclude_id, model.entity == entity)
        ).scalar_one_or_none()
        if excluded_node_id is not None:
            exclude_ids = {excluded_node_id, *get_descendant_ids(model, excluded_node_id)}

    choices = hierarchy_parent_choices(model, entity, exclude_ids)
    return jsonify([{"value": value, "label": label} for value, label in choices])


@contabilidad.route("/unit/<id_unidad>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def unidad(id_unidad):
    """Unidad de negocios."""
    registro = _get_unit_by_id(id_unidad)
    if registro is None:
        abort(404)
    return render_template(
        "contabilidad/unidad.html",
        registro=registro,
        titulo=_("Contabilidad | Unidad") + f" {registro.code} - " + APPNAME,
    )


@contabilidad.route("/unit/delete/<id_unidad>", methods=["POST"])
@modulo_activo("accounting")
@login_required
@verifica_permiso("accounting", "eliminar")
def eliminar_unidad(id_unidad):
    """Elimina una unidad de negocios de la base de datos."""
    unidad = _get_unit_by_id(id_unidad)
    if unidad is None:
        abort(404)
    if unidad:
        if len(unidad.children) > 0:
            flash(_("No se puede eliminar la unidad porque tiene unidades hijas asignadas (RN-006)."), "danger")
            return redirect(url_for(CONTABILIDAD_UNIDADES))
        from cacao_accounting.database import BudgetLine, ComprobanteContableDetalle, GLEntry, StockEntry

        if _reject_delete_with_dependencies(
            _("la unidad %(code)s") % {"code": unidad.code},
            [
                (_("presupuestos"), database.select(BudgetLine.id).filter_by(business_unit_id=unidad.id)),
                (_(ENTRADAS_GL_LABEL), database.select(GLEntry.id).filter_by(unit_code=unidad.code)),
                (_("comprobantes"), database.select(ComprobanteContableDetalle.id).filter_by(unit=unidad.code)),
                (_(MOVIMIENTOS_INVENTARIO_LABEL), database.select(StockEntry.id).filter_by(unit_code=unidad.code)),
            ],
        ):
            return redirect(url_for(CONTABILIDAD_UNIDADES))
        database.session.delete(unidad)
        database.session.commit()
        invalidate_cache("smart-select-master-data")
    return redirect(url_for(CONTABILIDAD_UNIDADES))


@contabilidad.route("/unit/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def nueva_unidad():
    """Formulario para crear una nueva unidad de negocios."""
    from cacao_accounting.contabilidad.forms import FormularioUnidad
    from cacao_accounting.database import Unit

    formulario = FormularioUnidad()
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.parent_id.choices = [("", "— Ninguna —")] + hierarchy_parent_choices(Unit, formulario.entidad.data)
    TITULO = _("Contabilidad | Nueva Unidad de Negocio") + " - " + APPNAME
    if formulario.validate_on_submit():
        try:
            _validate_active_entity_submission(formulario.entidad.data or "")
            ensure_unique_code("unit", formulario.entidad.data, formulario.id.data)
            parent_id = formulario.parent_id.data or None
            check_hierarchy_cycle(Unit, None, parent_id, entity=formulario.entidad.data or "")
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_UNIDAD_CREAR,
                titulo=TITULO,
                form=formulario,
            )
        DATA = Unit(
            code=formulario.id.data,
            name=formulario.nombre.data,
            entity=formulario.entidad.data,
            status="activo",
            enabled=bool(formulario.habilitado.data),
            parent_id=parent_id,
        )
        database.session.add(DATA)
        if not commit_hierarchy_change(lambda: update_hierarchy_attributes(DATA)):
            flash(
                _commit_conflict_message("unit", formulario.entidad.data, formulario.id.data),
                "danger",
            )
            return render_template(_TPL_UNIDAD_CREAR, titulo=TITULO, form=formulario)
        invalidate_cache("smart-select-master-data")

        return redirect(url_for(CONTABILIDAD_UNIDADES))
    return render_template(
        _TPL_UNIDAD_CREAR,
        titulo=TITULO,
        form=formulario,
    )


@contabilidad.route("/unit/<id_unidad>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def editar_unidad(id_unidad):
    """Editar una unidad de negocios."""
    from cacao_accounting.contabilidad.forms import FormularioUnidad
    from cacao_accounting.database import Unit

    registro = _get_unit_by_id(id_unidad)
    if registro is None:
        abort(404)

    exclude_ids = {registro.id, *get_descendant_ids(Unit, registro.id)}
    formulario = FormularioUnidad(obj=registro)
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.parent_id.choices = [("", "— Ninguna —")] + hierarchy_parent_choices(Unit, formulario.entidad.data, exclude_ids)
    formulario.id.data = registro.code
    if request.method != "POST":
        formulario.nombre.data = registro.name
        formulario.entidad.data = registro.entity
        formulario.habilitado.data = bool(registro.enabled)
        formulario.parent_id.data = registro.parent_id or ""
    entity_initial_label = _company_label(registro.entity) if registro.entity else ""

    if formulario.validate_on_submit():
        try:
            exige_acceso_compania("accounting", formulario.entidad.data or "")
            _validate_active_entity_submission(formulario.entidad.data)
            if formulario.entidad.data != registro.entity:
                raise ValueError(_("La compañía de una unidad de negocio no puede cambiarse después de crearla."))
            parent_id = formulario.parent_id.data or None
            check_hierarchy_cycle(
                Unit,
                registro.id,
                parent_id,
                entity=formulario.entidad.data or "",
                current_entity=registro.entity,
            )
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_UNIDAD_CREAR,
                titulo=_(EDITAR_UNIDAD_DE_NEGOCIO) + " - " + APPNAME,
                form=formulario,
                edit=True,
                entity_initial_label=entity_initial_label,
                parent_exclude_id=registro.id,
            )
        registro.name = formulario.nombre.data
        registro.entity = formulario.entidad.data
        registro.enabled = bool(formulario.habilitado.data)
        registro.parent_id = parent_id
        if not commit_hierarchy_change(lambda: update_hierarchy_attributes(registro)):
            flash(
                _(CONFLICTO_AL_GUARDAR),
                "danger",
            )
            return render_template(
                _TPL_UNIDAD_CREAR,
                titulo=_(EDITAR_UNIDAD_DE_NEGOCIO) + " - " + APPNAME,
                form=formulario,
                edit=True,
                entity_initial_label=entity_initial_label,
                parent_exclude_id=registro.id,
            )
        invalidate_cache("smart-select-master-data")
        return redirect(url_for("contabilidad.unidad", id_unidad=registro.id))

    return render_template(
        _TPL_UNIDAD_CREAR,
        titulo=_(EDITAR_UNIDAD_DE_NEGOCIO) + " - " + APPNAME,
        form=formulario,
        edit=True,
        entity_initial_label=entity_initial_label,
        parent_exclude_id=registro.id,
    )


@contabilidad.route("/book/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def libros():
    """Listado de libros de contabilidad."""
    from cacao_accounting.database import Book, database

    companias = authorized_company_codes("accounting")
    query = database.select(Book).where(Book.entity.in_(companias))
    search = request.args.get("search")
    if search:
        query = query.filter(or_(Book.code.ilike(f"%{search}%"), Book.name.ilike(f"%{search}%")))

    CONSULTA = database.paginate(
        query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )

    TITULO = _("Contabilidad | Libros de Contabilidad") + " - " + APPNAME
    return render_template(
        "contabilidad/book_lista.html",
        titulo=TITULO,
        consulta=CONSULTA,
        statusweb=STATUS,
    )


@contabilidad.route("/book/<id_unidad>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def libro(id_unidad):
    """Libro de Contabilidad."""
    from cacao_accounting.database import Book

    REGISTRO = database.session.execute(database.select(Book).filter_by(code=id_unidad)).scalar_one_or_none()
    if REGISTRO is None:
        abort(404)
    exige_acceso_compania("accounting", REGISTRO.entity, "consultar")
    return render_template(
        "contabilidad/book.html",
        registro=REGISTRO,
        titulo=_("Contabilidad | Libro") + f" {REGISTRO.code} - " + APPNAME,
    )


@contabilidad.route("/book/delete/<id_unidad>", methods=["POST"])
@modulo_activo("accounting")
@login_required
@verifica_permiso("accounting", "eliminar")
def eliminar_libro(id_unidad):
    """Elimina un libro de contabilidad de la base de datos."""
    from cacao_accounting.database import Book

    libro = database.session.execute(database.select(Book).filter_by(code=id_unidad)).scalar_one_or_none()
    if libro:
        exige_acceso_compania("accounting", libro.entity, "eliminar")
        from cacao_accounting.database import (
            Budget,
            ComprobanteContable,
            GLEntry,
            RecurringJournalApplication,
            RecurringJournalTemplate,
        )

        if _reject_delete_with_dependencies(
            _("el libro %(code)s") % {"code": id_unidad},
            [
                (_("presupuestos"), database.select(Budget.id).filter_by(ledger_id=libro.id)),
                (_("comprobantes"), database.select(ComprobanteContable.id).filter_by(book=libro.code)),
                (_(ENTRADAS_GL_LABEL), database.select(GLEntry.id).filter_by(ledger_id=libro.id)),
                (
                    _("plantillas recurrentes"),
                    database.select(RecurringJournalTemplate.id).where(
                        or_(
                            RecurringJournalTemplate.ledger_id == libro.id,
                            RecurringJournalTemplate.ledger_id == libro.code,
                        )
                    ),
                ),
                (
                    _("aplicaciones recurrentes"),
                    database.select(RecurringJournalApplication.id).where(
                        or_(
                            RecurringJournalApplication.ledger_id == libro.id,
                            RecurringJournalApplication.ledger_id == libro.code,
                        )
                    ),
                ),
            ],
        ):
            return redirect(url_for(CONTABILIDAD_LIBROS))
        _reject_sensitive_delete(_("Libro"), id_unidad)
    return redirect(url_for(CONTABILIDAD_LIBROS))


@contabilidad.route("/book/edit/<id_libro>", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def editar_libro(id_libro):
    """Editar un libro de contabilidad."""
    from cacao_accounting.contabilidad.forms import FormularioLibro
    from cacao_accounting.database import Book

    libro = database.session.execute(database.select(Book).filter_by(code=id_libro)).scalar_one_or_none()
    if libro is None:
        return redirect(url_for(CONTABILIDAD_LIBROS))
    exige_acceso_compania("accounting", libro.entity, "editar")

    formulario = FormularioLibro(obj=libro)
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.moneda.choices = obtener_lista_monedas_activas()
    formulario.id.data = libro.code
    if request.method != "POST":
        formulario.nombre.data = libro.name
        formulario.entidad.data = libro.entity
        formulario.moneda.data = libro.currency
        formulario.estado.data = libro.status or "activo"
    entity_initial_label = _company_label(libro.entity) if libro.entity else ""
    TITULO = _("Contabilidad | Editar Libro de Contabilidad") + " - " + APPNAME

    if formulario.validate_on_submit():
        exige_acceso_compania("accounting", formulario.entidad.data, "editar")
        try:
            _validate_active_entity_submission(formulario.entidad.data)
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_BOOK_CREAR,
                titulo=TITULO,
                form=formulario,
                edit=True,
                entity_initial_label=entity_initial_label,
                exclude_id=libro.id,
            )
        try:
            if formulario.estado.data == "activo":
                CurrencyGuard().validate_active_currency(
                    formulario.moneda.data,
                    _("No se puede activar un libro con una moneda inactiva."),
                )
            else:
                CurrencyGuard().get_currency(formulario.moneda.data)
        except CurrencyGuardError as error:
            flash_error(error)
            return render_template(
                _TPL_BOOK_CREAR,
                titulo=TITULO,
                form=formulario,
                edit=True,
                entity_initial_label=entity_initial_label,
                exclude_id=libro.id,
            )
        from cacao_accounting.database import (
            Budget,
            ComprobanteContable,
            ExchangeRevaluationItem,
            GLEntry,
            LedgerMappingRule,
            PeriodCloseRun,
            RecurringJournalApplication,
            RecurringJournalTemplate,
        )

        history_queries = (
            database.select(GLEntry.id).filter_by(ledger_id=libro.id),
            database.select(ExchangeRevaluationItem.id).filter_by(ledger_id=libro.id),
            database.select(Budget.id).filter_by(ledger_id=libro.id),
            database.select(RecurringJournalTemplate.id).where(
                or_(
                    RecurringJournalTemplate.ledger_id == libro.id,
                    RecurringJournalTemplate.ledger_id == libro.code,
                )
            ),
            database.select(RecurringJournalApplication.id).where(
                or_(
                    RecurringJournalApplication.ledger_id == libro.id,
                    RecurringJournalApplication.ledger_id == libro.code,
                )
            ),
            database.select(ComprobanteContable.id).filter_by(book=libro.code),
            database.select(LedgerMappingRule.id).where(
                or_(
                    LedgerMappingRule.source_book == libro.code,
                    LedgerMappingRule.target_book == libro.code,
                ),
                LedgerMappingRule.is_active.is_(True),
            ),
            database.select(PeriodCloseRun.id).filter_by(company=libro.entity),
        )
        if any(database.session.execute(query.limit(1)).scalar_one_or_none() for query in history_queries):
            flash(
                _(
                    "No se puede cambiar compañía o moneda de un libro con historial contable; "
                    "cree un libro nuevo para ese contexto."
                ),
                "danger",
            )
            return render_template(
                _TPL_BOOK_CREAR,
                titulo=TITULO,
                form=formulario,
                edit=True,
                entity_initial_label=entity_initial_label,
                exclude_id=libro.id,
            )
        libro.name = formulario.nombre.data
        libro.entity = formulario.entidad.data
        libro.currency = formulario.moneda.data
        libro.status = formulario.estado.data
        database.session.commit()
        return redirect(url_for(CONTABILIDAD_LIBROS))

    return render_template(
        _TPL_BOOK_CREAR,
        titulo=TITULO,
        form=formulario,
        edit=True,
        entity_initial_label=entity_initial_label,
        exclude_id=libro.id,
    )


@contabilidad.route("/book/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def nuevo_libro():
    """Formulario para crear un nuevo libro de contabilidad."""
    from cacao_accounting.contabilidad.forms import FormularioLibro
    from cacao_accounting.database import Book

    formulario = FormularioLibro()
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.moneda.choices = obtener_lista_monedas_activas()
    TITULO = _("Crear Nuevo Libro de Contabilidad") + " - " + APPNAME
    if formulario.validate_on_submit():
        exige_acceso_compania("accounting", formulario.entidad.data, "crear")
        try:
            _validate_active_entity_submission(formulario.entidad.data)
            ensure_unique_code("book", formulario.entidad.data, formulario.id.data)
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_BOOK_CREAR,
                titulo=TITULO,
                form=formulario,
            )
        try:
            if formulario.estado.data == "activo":
                CurrencyGuard().validate_active_currency(
                    formulario.moneda.data,
                    _("No se puede crear un libro activo con una moneda inactiva."),
                )
            else:
                CurrencyGuard().get_currency(formulario.moneda.data)
        except CurrencyGuardError as error:
            flash_error(error)
            return render_template(
                _TPL_BOOK_CREAR,
                titulo=TITULO,
                form=formulario,
            )
        DATA = Book(
            code=formulario.id.data,
            name=formulario.nombre.data,
            entity=formulario.entidad.data,
            currency=formulario.moneda.data,
            status=formulario.estado.data,
        )
        database.session.add(DATA)
        try:
            commit_unique_code("book", formulario.entidad.data, formulario.id.data)
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_BOOK_CREAR,
                titulo=TITULO,
                form=formulario,
            )

        return redirect(url_for(CONTABILIDAD_LIBROS))
    return render_template(
        _TPL_BOOK_CREAR,
        titulo=TITULO,
        form=formulario,
    )


@contabilidad.route("/journal/books")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def journal_books():
    """Lista libros activos disponibles para un comprobante contable."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database import Book
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    company = request.args.get("company", type=str)
    if not company:
        return jsonify({"results": []})

    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.tiene_acceso_compania(company):
        return jsonify({"results": []})

    books = (
        database.session.execute(
            database.select(Book)
            .where(Book.entity == company, Book.status == "activo")
            .order_by(Book.is_primary.desc(), Book.code)
        )
        .scalars()
        .all()
    )
    return jsonify(
        {
            "results": [
                {
                    "value": book.code,
                    "display_name": f"{book.code} - {book.name}",
                    "currency": book.currency,
                    "is_primary": bool(book.is_primary),
                }
                for book in books
            ]
        }
    )


@contabilidad.route("/unique-code", methods=["GET"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def unique_code_status():
    """Indica si un codigo unico ya existe y por que motivo se rechaza.

    La consulta alimenta la validacion previa al POST de los formularios que
    comparten el componente Alpine ``uniqueCodeCheck``. No sustituye la
    validacion del servidor: solo evita enviar un formulario que ya se sabe
    invalido y muestra el motivo sin exponer detalles de la base de datos.

    El aviso nunca identifica la compañía que tomó el código: el solicitante
    puede no tener acceso a esa entidad (#2619).
    """
    model_key = (request.args.get("model") or "").strip()
    entity = (request.args.get("entity") or "").strip()
    code = (request.args.get("code") or "").strip()
    exclude_id = (request.args.get("exclude_id") or "").strip() or None

    if not model_key or not entity or not code:
        return jsonify({"error": _("Faltan datos para validar el código.")}), 400

    try:
        resolve_unique_code_model(model_key)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    exige_acceso_compania("accounting", entity)
    message = find_code_conflict(model_key, entity, code, exclude_id=exclude_id) or ""
    return jsonify(
        {
            "exists": bool(message),
            "message": message,
        }
    )


@contabilidad.route("/accounts", methods=["GET"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def cuentas():
    """Catalogo de cuentas contables."""
    TITULO = _("Catalogo de Cuentas Contables") + " - " + APPNAME

    entidad_actual_code, entidad_actual = _resolve_catalog_company(request.args.get("entidad"))
    arbol = obtener_arbol_cuentas(entidad_=entidad_actual_code)
    tree_roots, tree_all = build_tree_data(
        arbol,
        parent_field="parent",
        id_field="code",
        get_url_func=lambda n: url_for("contabilidad.cuenta", id_cta=n.id),
    )
    return render_template(
        "contabilidad/cuenta_lista.html",
        base_cuentas=obtener_catalogo_base(entidad_=entidad_actual_code),
        cuentas=obtener_catalogo(entidad_=entidad_actual_code),
        tree_roots=tree_roots,
        tree_all=tree_all,
        entidades=obtener_entidades(),
        entidad=entidad_actual,
        entidad_actual_code=entidad_actual_code,
        titulo=TITULO,
    )


@contabilidad.route("/account/<id_cta>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def cuenta(id_cta):
    """Cuenta Contable."""
    registro = _get_account_by_id(id_cta)
    if registro is None:
        abort(404)

    return render_template(
        "contabilidad/cuenta.html",
        registro=registro,
        statusweb=STATUS,
        titulo=_("Contabilidad | Cuenta") + f" {registro.code} - " + APPNAME,
    )


def _configure_account_currency_choices(formulario: Any, current_code: str | None = None) -> None:
    """Expose active currencies while preserving the account's current value."""
    from cacao_accounting.database import Currency

    choices = [("", _("Moneda de la Compañía")), *obtener_lista_monedas_activas()]
    active_codes = {code for code, _label in choices}
    if current_code and current_code not in active_codes:
        currency = database.session.execute(database.select(Currency).filter_by(code=current_code)).scalar_one_or_none()
        if currency is not None:
            choices.append((currency.code, currency.name))
    formulario.currency.choices = choices


def _validate_account_currency_change(account: Any, currency_code: str | None) -> None:
    """Keep a used GL account's currency stable for existing references and history."""
    if account.currency == currency_code:
        return

    from cacao_accounting.database import BankAccount, GLEntry

    has_bank_account = database.session.execute(
        database.select(BankAccount.id).where(BankAccount.gl_account_id == account.id).limit(1)
    ).scalar_one_or_none()
    has_ledger_entry = database.session.execute(
        database.select(GLEntry.id).where(GLEntry.account_id == account.id).limit(1)
    ).scalar_one_or_none()
    if has_bank_account or has_ledger_entry:
        raise ValueError(
            _("No se puede cambiar la moneda de una cuenta con cuentas bancarias o movimientos contables asociados.")
        )


def _validate_account_type_change(account: Any, account_type: str | None) -> None:
    """Prevent changing the reporting role of an account with posted history."""
    if account.account_type == account_type:
        return

    from cacao_accounting.database import GLEntry

    has_ledger_entry = database.session.execute(
        database.select(GLEntry.id)
        .where(
            GLEntry.company == account.entity,
            or_(GLEntry.account_id == account.id, GLEntry.account_code == account.code),
        )
        .limit(1)
    ).scalar_one_or_none()
    if has_ledger_entry:
        raise ValueError(_("No se puede cambiar el tipo de una cuenta con movimientos contables asociados."))


@contabilidad.route("/account/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def nueva_cuenta():
    """Formulario para crear una nueva cuenta contable."""
    from cacao_accounting.contabilidad.forms import FormularioCuenta
    from cacao_accounting.database import Accounts

    formulario = FormularioCuenta()
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.padre.choices = [("", SIN_PADRE)]
    _configure_account_currency_choices(formulario)
    entity_initial_label = _company_label(formulario.entidad.data) if formulario.entidad.data else ""
    parent_initial_label = ""
    if request.method == "POST" and request.form.get("padre"):
        formulario.padre.choices.append((request.form["padre"], request.form["padre"]))
        entity_initial_label = _company_label(formulario.entidad.data) if formulario.entidad.data else ""
        try:
            _parent_code, parent_initial_label = _resolve_account_parent(formulario.entidad.data, request.form["padre"])
        except ValueError:
            parent_initial_label = request.form["padre"]
    TITULO = _("Contabilidad | Nueva Cuenta Contable") + " - " + APPNAME

    if formulario.validate_on_submit():
        try:
            _validate_active_entity_submission(formulario.entidad.data)
            ensure_unique_code("account", formulario.entidad.data, formulario.code.data)
            currency_code = formulario.currency.data or None
            if currency_code:
                CurrencyGuard().validate_active_currency(currency_code)
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_CUENTA_CREAR,
                titulo=TITULO,
                form=formulario,
                entity_initial_label=entity_initial_label,
                parent_initial_label=parent_initial_label,
            )
        from cacao_accounting.default_scope import lock_default_scope

        lock_default_scope("account_hierarchy", formulario.entidad.data)
        try:
            parent_code = _validate_account_parent(formulario.entidad.data, formulario.padre.data or None, for_update=True)
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_CUENTA_CREAR,
                titulo=TITULO,
                form=formulario,
                entity_initial_label=entity_initial_label,
                parent_initial_label=parent_initial_label,
            )
        DATA = Accounts(
            entity=formulario.entidad.data,
            code=formulario.code.data,
            name=formulario.name.data,
            group=bool(formulario.grupo.data),
            parent=parent_code,
            currency=currency_code,
            classification=formulario.clasificacion.data or None,
            type_=None,
            account_type=formulario.account_type.data or None,
            active=bool(formulario.activo.data),
            enabled=bool(formulario.activo.data),
        )
        database.session.add(DATA)
        try:
            commit_unique_code("account", formulario.entidad.data, formulario.code.data)
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_CUENTA_CREAR,
                titulo=TITULO,
                form=formulario,
                entity_initial_label=entity_initial_label,
                parent_initial_label=parent_initial_label,
            )
        invalidate_cache("smart-select-master-data")
        return redirect(url_for(CONTABILIDAD_CUENTAS_ENDPOINT))

    return render_template(
        _TPL_CUENTA_CREAR,
        titulo=TITULO,
        form=formulario,
        entity_initial_label=entity_initial_label,
        parent_initial_label=parent_initial_label,
    )


@contabilidad.route("/account/<id_cta>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def editar_cuenta(id_cta):
    """Formulario para editar una cuenta contable existente."""
    registro = _get_account_by_id(id_cta)
    if registro is None:
        abort(404)

    entity = registro.entity
    formulario, entity_initial_label, parent_initial_label = _build_account_edit_form(registro, entity)
    _configure_account_currency_choices(formulario, registro.currency)
    TITULO = _("Contabilidad | Editar Cuenta Contable") + " - " + APPNAME

    if not formulario.validate_on_submit():
        return render_template(
            _TPL_CUENTA_CREAR,
            titulo=TITULO,
            form=formulario,
            edit=True,
            entity_initial_label=entity_initial_label,
            parent_initial_label=parent_initial_label,
            exclude_id=registro.id,
        )

    try:
        _validate_active_entity_submission(formulario.entidad.data)
    except ValueError as error:
        flash_error(error)
        return render_template(
            _TPL_CUENTA_CREAR,
            titulo=TITULO,
            form=formulario,
            edit=True,
            entity_initial_label=entity_initial_label,
            parent_initial_label=parent_initial_label,
            exclude_id=registro.id,
        )
    from cacao_accounting.default_scope import lock_default_scope

    lock_default_scope("account_hierarchy", registro.entity)
    from cacao_accounting.contabilidad.services import _lock_account_row

    registro = _lock_account_row(registro.entity, registro.id)
    if registro is None:
        abort(404)
    currency_code = formulario.currency.data or None
    try:
        if currency_code and currency_code != registro.currency:
            CurrencyGuard().validate_active_currency(currency_code)
        _validate_account_currency_change(registro, currency_code)
        _validate_account_type_change(registro, formulario.account_type.data or None)
    except ValueError as error:
        flash_error(error)
        return render_template(
            _TPL_CUENTA_CREAR,
            titulo=TITULO,
            form=formulario,
            edit=True,
            entity_initial_label=entity_initial_label,
            parent_initial_label=parent_initial_label,
            exclude_id=registro.id,
        )
    try:
        parent_code = _validate_account_parent(
            formulario.entidad.data,
            formulario.padre.data or None,
            current_code=registro.code,
            for_update=True,
        )
    except ValueError as error:
        flash_error(error)
        return render_template(
            _TPL_CUENTA_CREAR,
            titulo=TITULO,
            form=formulario,
            edit=True,
            entity_initial_label=entity_initial_label,
            parent_initial_label=parent_initial_label,
            exclude_id=registro.id,
        )
    from cacao_accounting.contabilidad.services import _account_descendant_codes

    if (
        registro.group
        and not bool(formulario.grupo.data)
        and _account_descendant_codes(registro.entity, registro.code, for_update=True)
    ):
        flash_error(_("No se puede quitar la condición de grupo porque la cuenta tiene cuentas hijas."))
        return render_template(
            _TPL_CUENTA_CREAR,
            titulo=TITULO,
            form=formulario,
            edit=True,
            entity_initial_label=entity_initial_label,
            parent_initial_label=parent_initial_label,
            exclude_id=registro.id,
        )
    registro.name = formulario.name.data
    registro.group = bool(formulario.grupo.data)
    registro.parent = parent_code
    registro.currency = currency_code
    registro.classification = formulario.clasificacion.data or None
    registro.account_type = formulario.account_type.data or None
    registro.active = bool(formulario.activo.data)
    registro.enabled = bool(formulario.activo.data)
    database.session.commit()
    invalidate_cache("smart-select-master-data")
    return redirect(url_for("contabilidad.cuenta", id_cta=registro.id))


@contabilidad.route("/costs_center", methods=["GET"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def ccostos():
    """Catalogo de centros de costos."""
    TITULO = _("Catalogo de Centros de Costos") + " - " + APPNAME

    entidad_actual_code, entidad_actual = _resolve_catalog_company(request.args.get("entidad"))
    arbol = obtener_arbol_ccostos(entidad_=entidad_actual_code)
    tree_roots, tree_all = build_tree_data(
        arbol,
        parent_field="parent",
        id_field="code",
        get_url_func=lambda n: url_for("contabilidad.centro_costo", id_cc=n.id),
    )
    return render_template(
        "contabilidad/centro-costo_lista.html",
        base_centro_costos=obtener_catalogo_centros_costo_base(entidad_=entidad_actual_code),
        ccostos=obtener_centros_costos(entidad_=entidad_actual_code),
        tree_roots=tree_roots,
        tree_all=tree_all,
        entidades=obtener_entidades(),
        entidad=entidad_actual,
        entidad_actual_code=entidad_actual_code,
        titulo=TITULO,
    )


@contabilidad.route("/costs_center/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def nuevo_centro_costo():
    """Formulario para crear un nuevo centro de costos."""
    from cacao_accounting.contabilidad.forms import FormularioCentroCosto
    from cacao_accounting.database import CostCenter

    formulario = FormularioCentroCosto()
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.padre.choices = [("", SIN_PADRE)]
    entity_initial_label = _company_label(formulario.entidad.data) if formulario.entidad.data else ""
    parent_initial_label = ""
    if request.method == "POST" and request.form.get("padre"):
        formulario.padre.choices.append((request.form["padre"], request.form["padre"]))
        entity_initial_label = _company_label(formulario.entidad.data) if formulario.entidad.data else ""
        try:
            _parent_code, parent_initial_label = _resolve_cost_center_parent(formulario.entidad.data, request.form["padre"])
        except ValueError:
            parent_initial_label = request.form["padre"]
    TITULO = _("Contabilidad | Nuevo Centro de Costos") + " - " + APPNAME

    if formulario.validate_on_submit():
        entity = request.form.get("entidad", formulario.entidad.data)
        try:
            _validate_active_entity_submission(entity)
            ensure_unique_code("cost_center", entity, request.form.get("id"))
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_CENTRO_COSTO_CREAR,
                titulo=TITULO,
                form=formulario,
                entity_initial_label=entity_initial_label,
                parent_initial_label=parent_initial_label,
            )
        try:
            parent_code = _validate_cost_center_parent(entity, request.form.get("padre") or None)
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_CENTRO_COSTO_CREAR,
                titulo=TITULO,
                form=formulario,
                entity_initial_label=entity_initial_label,
                parent_initial_label=parent_initial_label,
            )
        from cacao_accounting.contabilidad.services import _ensure_single_default_cost_center, _lock_cost_center_companies

        _lock_cost_center_companies((entity,))
        DATA = CostCenter(
            entity=entity,
            code=request.form.get("id", None),
            name=request.form.get("nombre", None),
            active=bool(formulario.activo.data),
            enabled=bool(formulario.activo.data),
            default=False,
            group=bool(formulario.grupo.data),
            parent=parent_code,
            status="activo",
        )
        database.session.add(DATA)
        database.session.flush()
        if bool(formulario.predeterminado.data):
            _ensure_single_default_cost_center(entity, preferred_id=DATA.id)
        else:
            _ensure_single_default_cost_center(entity)
        try:
            commit_unique_code("cost_center", entity, request.form.get("id"))
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_CENTRO_COSTO_CREAR,
                titulo=TITULO,
                form=formulario,
                entity_initial_label=entity_initial_label,
                parent_initial_label=parent_initial_label,
            )
        invalidate_cache("smart-select-master-data")
        return redirect(url_for(CONTABILIDAD_CCOSTOS))

    return render_template(
        _TPL_CENTRO_COSTO_CREAR,
        titulo=TITULO,
        form=formulario,
        entity_initial_label=entity_initial_label,
        parent_initial_label=parent_initial_label,
    )


def _render_cost_center_edit(
    formulario: Any,
    titulo: str,
    entity_initial_label: str,
    parent_initial_label: str,
    exclude_id: str | None = None,
):
    """Renderiza el formulario de edición conservando los valores enviados."""
    return render_template(
        _TPL_CENTRO_COSTO_CREAR,
        titulo=titulo,
        form=formulario,
        edit=True,
        entity_initial_label=entity_initial_label,
        parent_initial_label=parent_initial_label,
        exclude_id=exclude_id,
    )


def _cost_center_has_other_active(entity: str, exclude_id: Any) -> bool:
    """Indica si la compañía conserva otro centro activo, habilitado y no grupo."""
    from cacao_accounting.database import CostCenter

    return (
        database.session.execute(
            database.select(CostCenter.id)
            .where(
                CostCenter.entity == entity,
                CostCenter.id != exclude_id,
                CostCenter.active.is_(True),
                CostCenter.enabled.is_(True),
                CostCenter.group.is_(False),
            )
            .limit(1)
        ).first()
        is not None
    )


def _cost_center_hierarchy_edit_error(registro: Any, formulario: Any, entity: str) -> ValueError | None:
    """Valida el cambio de jerarquía al editar un centro de costos."""
    hierarchy_change = entity != registro.entity or (registro.group and not bool(formulario.grupo.data))
    if not hierarchy_change or not _cost_center_has_children(registro.entity, registro.code):
        return None
    if entity != registro.entity:
        return ValueError(_("No se puede cambiar la compañía de un centro de costos porque tiene centros hijos."))
    return ValueError(_("No se puede quitar la condición de grupo porque el centro de costos tiene centros hijos."))


def _cost_center_edit_error(registro: Any, formulario: Any, entity: str) -> tuple[str | None, ValueError | None]:
    """Valida referencias, jerarquía y predeterminado antes de mutar el centro."""
    try:
        _validate_active_entity_submission(entity)
        parent_code = _validate_cost_center_parent(
            entity,
            request.form.get("padre") or None,
            current_code=registro.code,
        )
    except ValueError as error:
        return None, error

    hierarchy_error = _cost_center_hierarchy_edit_error(registro, formulario, entity)
    if hierarchy_error is not None:
        return None, hierarchy_error

    previous_entity = registro.entity
    wants_default = bool(formulario.predeterminado.data)
    will_be_active_postable = bool(formulario.activo.data) and not bool(formulario.grupo.data)
    if wants_default and not will_be_active_postable:
        return None, ValueError(_("El centro de costo predeterminado debe estar activo y no ser de grupo."))
    if bool(registro.default) and previous_entity == entity and not wants_default:
        return None, ValueError(_("La compa??a debe conservar un centro de costo predeterminado."))
    if bool(registro.default) and previous_entity == entity and wants_default and not will_be_active_postable:
        return None, ValueError(_("No se puede desactivar o convertir en grupo el ?nico centro de costo predeterminado."))
    if (
        bool(registro.default)
        and previous_entity != entity
        and not _cost_center_has_other_active(previous_entity, registro.id)
    ):
        # Mover el ?nico predeterminado deja compa??a origen sin default.
        return None, ValueError(_("No se puede mover el ?nico centro de costo predeterminado de la compa??a."))
    return parent_code, None


def _apply_cost_center_edit(registro: Any, formulario: Any, entity: str, parent_code: str | None) -> None:
    """Aplica al registro los campos ya validados del formulario."""
    registro.name = request.form.get("nombre", registro.name)
    registro.entity = entity
    registro.active = bool(formulario.activo.data)
    registro.enabled = bool(formulario.activo.data)
    registro.group = bool(formulario.grupo.data)
    registro.parent = parent_code


def _sync_default_cost_center_after_edit(
    registro: Any,
    previous_entity: str,
    entity: str,
    wants_default: bool,
    will_be_active_postable: bool,
) -> None:
    """Normaliza el centro predeterminado tras cambiar compañía o estado."""
    from cacao_accounting.contabilidad.services import _ensure_single_default_cost_center

    if previous_entity == entity:
        if wants_default:
            registro.default = False
            database.session.flush()
            _ensure_single_default_cost_center(entity, preferred_id=registro.id)
        else:
            # No era default y no quiere serlo; normalizar empresa por datos hist?ricos.
            database.session.flush()
            _ensure_single_default_cost_center(entity)
        return

    was_default = bool(registro.default)
    registro.default = False
    database.session.flush()
    if was_default:
        _ensure_single_default_cost_center(previous_entity)
    if wants_default and will_be_active_postable:
        _ensure_single_default_cost_center(entity, preferred_id=registro.id)
        return
    # No asignar como predeterminado por normalizaci?n al mover entre compa??as.
    from cacao_accounting.database import CostCenter

    existing_target_default = database.session.execute(
        database.select(CostCenter.id)
        .where(
            CostCenter.entity == entity,
            CostCenter.default.is_(True),
            CostCenter.id != registro.id,
        )
        .limit(1)
    ).first()
    if existing_target_default is None:
        _ensure_single_default_cost_center(entity)
    else:
        _ensure_single_default_cost_center(entity, preferred_id=str(existing_target_default[0]))


@contabilidad.route("/costs_center/<id_cc>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def editar_centro_costo(id_cc):
    """Editar un centro de costos existente."""
    registro = _get_cost_center_by_id(id_cc)
    if registro is None:
        abort(404)
    requested_entity = request.form.get("entidad") if request.method == "POST" else None
    if requested_entity:
        exige_acceso_compania("accounting", requested_entity)
    _lock_cost_center_companies((registro.entity, requested_entity or registro.entity))
    registro = _lock_cost_center(registro.entity, registro.code)
    if registro is None:
        abort(404)

    formulario, entity_initial_label, parent_initial_label = _build_cost_center_edit_form(registro)
    titulo = _("Contabilidad | Editar Centro de Costos") + " - " + APPNAME

    if not formulario.validate_on_submit():
        return _render_cost_center_edit(formulario, titulo, entity_initial_label, parent_initial_label, registro.id)

    entity = request.form.get("entidad", registro.entity)
    parent_code, error = _cost_center_edit_error(registro, formulario, entity)
    if error is not None:
        flash_error(error)
        return _render_cost_center_edit(formulario, titulo, entity_initial_label, parent_initial_label, registro.id)

    previous_entity = registro.entity
    wants_default = bool(formulario.predeterminado.data)
    will_be_active_postable = bool(formulario.activo.data) and not bool(formulario.grupo.data)
    _apply_cost_center_edit(registro, formulario, entity, parent_code)
    _sync_default_cost_center_after_edit(registro, previous_entity, entity, wants_default, will_be_active_postable)

    database.session.commit()
    invalidate_cache("smart-select-master-data")
    return redirect(url_for("contabilidad.centro_costo", id_cc=registro.id))


@contabilidad.route("/costs_center/<id_cc>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def centro_costo(id_cc: str):
    """Detalle de un centro de costos."""
    registro = _get_cost_center_by_id(id_cc)
    if registro is None:
        abort(404)

    return render_template(
        "contabilidad/centro-costo.html",
        registro=registro,
        statusweb=STATUS,
        titulo=_("Contabilidad | Centro de Costos") + f" {registro.code} - " + APPNAME,
    )


@contabilidad.route("/costs_center/<id_cc>/delete", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "eliminar")
@verifica_acceso("accounting")
def eliminar_centro_costo(id_cc):
    """Elimina un centro de costos sin hijos vivos.

    El criterio de integridad es la existencia de hijos: un centro marcado
    como grupo pero sin hijos puede eliminarse, igual que cualquier hoja sin
    dependencias. Así lo confirma el contrato de #1778 y su regresión de
    jerarquía; la marca ``group`` no bloquea por sí sola.
    """
    registro = _get_cost_center_by_id(id_cc)
    if registro is None:
        abort(404)
    if registro:
        registro = _lock_cost_center(registro.entity, registro.code)
        if registro is None:
            abort(404)
        if bool(registro.default):
            from cacao_accounting.database import CostCenter

            replacement = database.session.execute(
                database.select(CostCenter.id)
                .where(
                    CostCenter.entity == registro.entity,
                    CostCenter.id != registro.id,
                    CostCenter.active.is_(True),
                    CostCenter.enabled.is_(True),
                    CostCenter.group.is_(False),
                )
                .limit(1)
            ).first()
            if replacement is None:
                flash_error(ValueError(_("No se puede eliminar el ?nico centro de costo predeterminado de la compa??a.")))
                return redirect(url_for(CONTABILIDAD_CCOSTOS))
        if _cost_center_has_children(registro.entity, registro.code):
            flash_error(ValueError(_("No se puede eliminar el centro de costos porque tiene centros hijos.")))
            return redirect(url_for(CONTABILIDAD_CCOSTOS))
        from cacao_accounting.database import BudgetLine, ComprobanteContableDetalle, GLEntry, StockEntry

        if _reject_delete_with_dependencies(
            _("el centro de costo %(code)s") % {"code": registro.code},
            [
                (_("presupuestos"), database.select(BudgetLine.id).filter_by(cost_center_id=registro.id)),
                (_(ENTRADAS_GL_LABEL), database.select(GLEntry.id).filter_by(cost_center_code=registro.code)),
                (_("comprobantes"), database.select(ComprobanteContableDetalle.id).filter_by(cost_center=registro.code)),
                (_(MOVIMIENTOS_INVENTARIO_LABEL), database.select(StockEntry.id).filter_by(cost_center_code=registro.code)),
            ],
        ):
            return redirect(url_for(CONTABILIDAD_CCOSTOS))
        entity = registro.entity
        was_default = bool(registro.default)
        database.session.delete(registro)
        database.session.flush()
        if was_default:
            from cacao_accounting.contabilidad.services import _ensure_single_default_cost_center

            _ensure_single_default_cost_center(entity)
        database.session.commit()
        invalidate_cache("smart-select-master-data")
    return redirect(url_for(CONTABILIDAD_CCOSTOS))


@contabilidad.route("/project/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def proyectos():
    """Listado de proyectos."""
    entidad_actual_code, entidad_actual = _resolve_catalog_company(request.args.get("entidad"))
    arbol = obtener_arbol_proyectos(entidad_=entidad_actual_code)
    tree_roots, tree_all = build_tree_data(
        arbol,
        parent_field="parent_id",
        id_field="id",
        get_url_func=lambda n: url_for("contabilidad.proyecto", project_id=n.id),
        get_badges_func=lambda n: [{"class": "bg-success", "label": _("Capitalizable")}] if n.capitalizable else [],
    )

    return render_template(
        "contabilidad/proyecto_lista.html",
        tree_roots=tree_roots,
        tree_all=tree_all,
        entidades=obtener_entidades(),
        entidad=entidad_actual,
        entidad_actual_code=entidad_actual_code,
        titulo=_("Listado de Proyectos") + " - " + APPNAME,
        statusweb=STATUS,
    )


@contabilidad.route("/project/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def nuevo_proyecto():
    """Formulario para crear un nuevo proyecto."""
    from cacao_accounting.contabilidad.forms import FormularioProyecto

    formulario = FormularioProyecto()
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.parent_id.choices = [("", "— Ninguno —")] + hierarchy_parent_choices(Project, formulario.entidad.data)
    formulario.capitalization_account_id.choices = [("", "— Seleccionar Cuenta —")] + [
        (a.id, f"{a.code} - {a.name}")
        for a in database.session.execute(database.select(Accounts).order_by(Accounts.code)).scalars().all()
    ]
    TITULO = _("Contabilidad | Nuevo Proyecto") + " - " + APPNAME

    if formulario.validate_on_submit():
        try:
            parent_id, capitalization_account_id, capitalizable = _validate_project_creation_form(formulario)
            ensure_unique_code("project", formulario.entidad.data, request.form.get("id"))
        except ValueError as error:
            flash_error(error)
            return render_template(
                _TPL_PROYECTO_CREAR,
                titulo=TITULO,
                form=formulario,
                budget_currency_code="",
            )
        budget_amount = formulario.presupuesto.data
        budget_currency = None
        if budget_amount is not None:
            try:
                budget_currency = CurrencyGuard().validate_company_functional_currency(request.form.get("entidad")).code
            except CurrencyGuardError as error:
                flash_error(error)
                return render_template(
                    _TPL_PROYECTO_CREAR,
                    titulo=TITULO,
                    form=formulario,
                    budget_currency_code="",
                )
        DATA = Project(
            code=request.form.get("id", None),
            name=request.form.get("nombre", None),
            entity=request.form.get("entidad", None),
            start=formulario.inicio.data,
            end=formulario.fin.data,
            budget=Decimal(str(budget_amount or 0)),
            budget_currency_code=budget_currency,
            enabled=bool(formulario.habilitado.data),
            status=formulario.status.data or "open",
            parent_id=parent_id,
            capitalizable=capitalizable,
            capitalization_account_id=capitalization_account_id,
        )
        database.session.add(DATA)
        if not commit_hierarchy_change(lambda: update_hierarchy_attributes(DATA)):
            flash(
                _commit_conflict_message("project", formulario.entidad.data, request.form.get("id")),
                "danger",
            )
            return render_template(
                _TPL_PROYECTO_CREAR,
                titulo=TITULO,
                form=formulario,
                budget_currency_code="",
            )
        invalidate_cache("smart-select-master-data")
        return redirect(url_for(CONTABILIDAD_PROYECTOS))

    return render_template(
        _TPL_PROYECTO_CREAR,
        titulo=TITULO,
        form=formulario,
        budget_currency_code="",
    )


@contabilidad.route("/project/<project_id>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def proyecto(project_id):
    """Vista de un proyecto."""
    registro = _get_project_by_id(project_id)
    if registro is None:
        abort(404)

    return render_template(
        "contabilidad/proyecto.html",
        registro=registro,
        statusweb=STATUS,
        titulo=_("Contabilidad | Proyecto") + f" {registro.code} - " + APPNAME,
    )


@contabilidad.route("/project/<project_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def editar_proyecto(project_id):
    """Editar un proyecto existente."""
    from cacao_accounting.contabilidad.forms import FormularioProyecto

    proyecto = _get_project_by_id(project_id)
    if proyecto is None:
        abort(404)

    formulario = FormularioProyecto(obj=proyecto)
    _setup_project_edit_form(formulario, proyecto)

    if request.method != "POST":
        _populate_project_edit_form(formulario, proyecto)

    entity_initial_label = _company_label(proyecto.entity) if proyecto.entity else ""
    TITULO = _("Contabilidad | Editar Proyecto") + " - " + APPNAME

    if formulario.validate_on_submit():
        try:
            _validate_project_edit_form(formulario, proyecto)
        except ValueError as error:
            flash_error(error)
            return _render_project_edit_form(formulario, TITULO, proyecto, entity_initial_label)
        budget_amount = formulario.presupuesto.data
        try:
            budget_currency = _resolve_project_budget_currency(request.form.get("entidad", proyecto.entity), budget_amount)
        except CurrencyGuardError as error:
            flash_error(error)
            return _render_project_edit_form(formulario, TITULO, proyecto, entity_initial_label)
        _update_project_from_form(proyecto, formulario, budget_amount, budget_currency)
        if not commit_hierarchy_change(lambda: update_hierarchy_attributes(proyecto)):
            flash(
                _(CONFLICTO_AL_GUARDAR),
                "danger",
            )
            return _render_project_edit_form(formulario, TITULO, proyecto, entity_initial_label)
        invalidate_cache("smart-select-master-data")
        return redirect(url_for(CONTABILIDAD_PROYECTOS))

    return _render_project_edit_form(formulario, TITULO, proyecto, entity_initial_label)


@contabilidad.route("/project/<project_id>/delete", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "eliminar")
@verifica_acceso("accounting")
def eliminar_proyecto(project_id):
    """Elimina un proyecto."""
    proyecto = _get_project_by_id(project_id)
    if proyecto is None:
        abort(404)
    if proyecto:
        if len(proyecto.children) > 0:
            flash(_("No se puede eliminar el proyecto porque tiene proyectos hijos asignados (RN-006)."), "danger")
            return redirect(url_for(CONTABILIDAD_PROYECTOS))
        from cacao_accounting.database import BudgetLine, ComprobanteContableDetalle, GLEntry, StockEntry

        if _reject_delete_with_dependencies(
            _("el proyecto %(code)s") % {"code": proyecto.code},
            [
                (_("presupuestos"), database.select(BudgetLine.id).filter_by(project_id=proyecto.id)),
                (_(ENTRADAS_GL_LABEL), database.select(GLEntry.id).filter_by(project_code=proyecto.code)),
                (_("comprobantes"), database.select(ComprobanteContableDetalle.id).filter_by(project=proyecto.code)),
                (_(MOVIMIENTOS_INVENTARIO_LABEL), database.select(StockEntry.id).filter_by(project_code=proyecto.code)),
            ],
        ):
            return redirect(url_for(CONTABILIDAD_PROYECTOS))
        database.session.delete(proyecto)
        database.session.commit()
        invalidate_cache("smart-select-master-data")
    return redirect(url_for(CONTABILIDAD_PROYECTOS))


@contabilidad.route("/fiscal_year/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def fiscal_year_list():
    """Listado de años fiscales."""
    from cacao_accounting.database import FiscalYear

    query = _accounting_company_scope(database.select(FiscalYear), FiscalYear.entity)
    search = request.args.get("search")
    if search:
        query = query.filter(or_(FiscalYear.name.ilike(f"%{search}%"), FiscalYear.entity.ilike(f"%{search}%")))

    CONSULTA = database.paginate(
        query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )

    return render_template(
        "contabilidad/fiscal_year_lista.html",
        titulo=_("Contabilidad | Años Fiscales") + " - " + APPNAME,
        consulta=CONSULTA,
        statusweb=STATUS,
    )


@contabilidad.route("/fiscal_year/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def fiscal_year_new():
    """Crear un nuevo año fiscal."""
    from cacao_accounting.contabilidad.forms import FormularioFiscalYear
    from cacao_accounting.database import FiscalYear

    formulario = FormularioFiscalYear()
    formulario.entidad.choices = _accounting_entity_choices("crear")
    TITULO = _("Contabilidad | Nuevo Año Fiscal") + " - " + APPNAME

    if formulario.validate_on_submit():
        DATA = FiscalYear(
            entity=request.form.get("entidad", None),
            name=request.form.get("id", None),
            year_start_date=formulario.inicio.data,
            year_end_date=formulario.fin.data,
            is_closed=bool(formulario.cerrado.data),
        )
        exige_acceso_compania("accounting", DATA.entity, "crear")
        if _fiscal_year_range_conflicts(DATA.entity, DATA.year_start_date, DATA.year_end_date):
            flash(_("El rango del año fiscal se superpone con otro año fiscal de la compañía."), "danger")
            return render_template(
                CONTABILIDAD_FISCAL_YEAR_CREAR_TEMPLATE,
                titulo=TITULO,
                form=formulario,
            )
        database.session.add(DATA)
        database.session.commit()
        return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_LIST))

    return render_template(
        CONTABILIDAD_FISCAL_YEAR_CREAR_TEMPLATE,
        titulo=TITULO,
        form=formulario,
    )


@contabilidad.route("/fiscal_year/<fy_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def fiscal_year_edit(fy_id):
    """Editar un año fiscal."""
    from cacao_accounting.contabilidad.forms import FormularioFiscalYear
    from cacao_accounting.database import FiscalYear

    fiscal_year = database.session.execute(database.select(FiscalYear).filter_by(id=fy_id)).scalar_one_or_none()
    if fiscal_year is None:
        return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_LIST))
    exige_acceso_compania("accounting", fiscal_year.entity, "consultar")

    formulario = FormularioFiscalYear(obj=fiscal_year)
    formulario.id.data = fiscal_year.name
    formulario.entidad.choices = _accounting_entity_choices("editar")
    if request.method != "POST":
        formulario.entidad.data = fiscal_year.entity
        formulario.inicio.data = fiscal_year.year_start_date
        formulario.fin.data = fiscal_year.year_end_date
        formulario.cerrado.data = bool(fiscal_year.is_closed)
    entity_initial_label = _company_label(fiscal_year.entity) if fiscal_year.entity else ""
    TITULO = _("Contabilidad | Editar Año Fiscal") + " - " + APPNAME

    if formulario.validate_on_submit():
        try:
            requested_entity = request.form.get("entidad", fiscal_year.entity)
            _validate_active_entity_submission(requested_entity)
            if requested_entity != fiscal_year.entity:
                raise ValueError(_("La compañía del año fiscal no puede cambiarse."))
            exige_acceso_compania("accounting", fiscal_year.entity, "editar")
        except ValueError as error:
            flash_error(error)
            return render_template(
                CONTABILIDAD_FISCAL_YEAR_CREAR_TEMPLATE,
                titulo=TITULO,
                form=formulario,
                edit=True,
                entity_initial_label=entity_initial_label,
            )
        if fiscal_year.financial_closed and not bool(formulario.cerrado.data):
            flash(_("No se puede abrir un año con cierre contable realizado."), "danger")
            return redirect(url_for("contabilidad.fiscal_year_edit", fy_id=fy_id))

        if fiscal_year.financial_closed and (
            formulario.inicio.data != fiscal_year.year_start_date or formulario.fin.data != fiscal_year.year_end_date
        ):
            flash(_("No se pueden modificar las fechas de un año con cierre contable realizado."), "danger")
            return redirect(url_for("contabilidad.fiscal_year_edit", fy_id=fy_id))

        if _fiscal_year_range_conflicts(
            fiscal_year.entity,
            formulario.inicio.data,
            formulario.fin.data,
            exclude_fiscal_year_id=fiscal_year.id,
        ):
            flash(_("El rango del año fiscal se superpone con otro año fiscal de la compañía."), "danger")
        else:
            fiscal_year.name = request.form.get("id", fiscal_year.name)
            fiscal_year.year_start_date = formulario.inicio.data
            fiscal_year.year_end_date = formulario.fin.data
            fiscal_year.is_closed = bool(formulario.cerrado.data)
            database.session.commit()
            return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_LIST))

    return render_template(
        CONTABILIDAD_FISCAL_YEAR_CREAR_TEMPLATE,
        titulo=TITULO,
        form=formulario,
        edit=True,
        entity_initial_label=entity_initial_label,
    )


@contabilidad.route("/fiscal_year/<fy_id>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def fiscal_year_detail(fy_id):
    """Vista de un año fiscal."""
    from cacao_accounting.database import FiscalYear

    registro = database.session.execute(database.select(FiscalYear).filter_by(id=fy_id)).scalar_one_or_none()
    if registro is None:
        flash(_("El año fiscal indicado no existe."), "warning")
        return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_LIST))
    exige_acceso_compania("accounting", registro.entity, "consultar")

    return render_template(
        "contabilidad/fiscal_year.html",
        registro=registro,
        titulo=_("Contabilidad | Año Fiscal") + f" {registro.name} - " + APPNAME,
    )


@contabilidad.route("/fiscal_year/<fy_id>/delete", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "eliminar")
@verifica_acceso("accounting", "anular")
def fiscal_year_delete(fy_id):
    """Elimina un año fiscal."""
    from cacao_accounting.database import AccountingPeriod, Budget, CashForecast, ComprobanteContable, FiscalYear, GLEntry

    fiscal_year = database.session.execute(database.select(FiscalYear).filter_by(id=fy_id)).scalar_one_or_none()
    if fiscal_year:
        exige_acceso_compania("accounting", fiscal_year.entity, "eliminar")
        if fiscal_year.financial_closed or _reject_delete_with_dependencies(
            _("el año fiscal %(code)s") % {"code": fiscal_year.name},
            [
                (
                    _("períodos contables"),
                    database.select(AccountingPeriod.id).filter_by(fiscal_year_id=fiscal_year.id),
                ),
                (_("presupuestos"), database.select(Budget.id).filter_by(fiscal_year_id=fiscal_year.id)),
                (_("pronósticos de caja"), database.select(CashForecast.id).filter_by(fiscal_year_id=fiscal_year.id)),
                (_("comprobantes"), database.select(ComprobanteContable.id).filter_by(fiscal_year_id=fiscal_year.id)),
                (_(ENTRADAS_GL_LABEL), database.select(GLEntry.id).filter_by(fiscal_year_id=fiscal_year.id)),
            ],
        ):
            (
                flash(_("No se puede eliminar un año fiscal cerrado financieramente."), "danger")
                if fiscal_year.financial_closed
                else None
            )
            return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_LIST))
        _reject_sensitive_delete(_("Año fiscal"), fiscal_year.name)
    return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_LIST))


@contabilidad.route("/accounting_period/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "crear")
def accounting_period_new():
    """Crear un nuevo período contable."""
    from cacao_accounting.contabilidad.forms import FormularioAccountingPeriod
    from cacao_accounting.database import AccountingPeriod, FiscalYear

    formulario = FormularioAccountingPeriod()
    formulario.entidad.choices = _accounting_entity_choices("crear")
    formulario.fiscal_year.choices = [("", "Seleccione un año fiscal")]
    fiscal_years = (
        database.session.execute(_accounting_company_scope(database.select(FiscalYear), FiscalYear.entity, "crear"))
        .scalars()
        .all()
    )
    formulario.fiscal_year.choices += [(fy.id, fy.name) for fy in fiscal_years]
    no_fiscal_years = len(fiscal_years) == 0
    TITULO = _("Contabilidad | Nuevo Período Contable") + " - " + APPNAME

    if formulario.validate_on_submit():
        try:
            requested_entity = request.form.get("entidad", "")
            _validate_active_entity_submission(requested_entity)
            selected_fiscal_year = database.session.get(FiscalYear, request.form.get("fiscal_year"))
            if not selected_fiscal_year or selected_fiscal_year.entity != requested_entity:
                raise ValueError(_("El año fiscal debe pertenecer a la compañía del período."))
            exige_acceso_compania("accounting", requested_entity, "crear")
            lock_default_scope("accounting_period", requested_entity)
            _validate_accounting_period_range(requested_entity, formulario.inicio.data, formulario.fin.data)
        except ValueError as error:
            database.session.rollback()
            flash_error(error)
            return render_template(
                _TPL_PERIODO_CREAR,
                titulo=TITULO,
                form=formulario,
                no_fiscal_years=no_fiscal_years,
            )
        DATA = AccountingPeriod(
            entity=request.form.get("entidad", None),
            fiscal_year_id=request.form.get("fiscal_year", None),
            name=request.form.get("nombre", None),
            status=_accounting_period_status_label(bool(formulario.habilitado.data), False),
            enabled=bool(formulario.habilitado.data),
            is_closed=False,
            start=formulario.inicio.data,
            end=formulario.fin.data,
        )
        database.session.add(DATA)
        database.session.commit()
        return redirect(url_for(CONTABILIDAD_PERIODO_CONTABLE))

    return render_template(
        _TPL_PERIODO_CREAR,
        titulo=TITULO,
        form=formulario,
        no_fiscal_years=no_fiscal_years,
    )


@contabilidad.route("/accounting_period/<period_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting", "editar")
def accounting_period_edit(period_id):
    """Editar un período contable."""
    from cacao_accounting.contabilidad.forms import FormularioAccountingPeriod
    from cacao_accounting.database import AccountingPeriod, FiscalYear

    period = database.session.execute(database.select(AccountingPeriod).filter_by(id=period_id)).scalar_one_or_none()
    if period is None:
        return redirect(url_for(CONTABILIDAD_PERIODO_CONTABLE))
    exige_acceso_compania("accounting", period.entity, "consultar")

    formulario = FormularioAccountingPeriod(obj=period)
    formulario.id.data = period.name
    fiscal_years = (
        database.session.execute(_accounting_company_scope(database.select(FiscalYear), FiscalYear.entity, "editar"))
        .scalars()
        .all()
    )
    formulario.fiscal_year.choices = [(fy.id, fy.name) for fy in fiscal_years]
    formulario.entidad.choices = _accounting_entity_choices("editar")
    if request.method != "POST":
        formulario.entidad.data = period.entity
        formulario.fiscal_year.data = str(period.fiscal_year_id) if period.fiscal_year_id is not None else ""
        formulario.nombre.data = period.name
        formulario.habilitado.data = bool(period.enabled)
        formulario.inicio.data = period.start
        formulario.fin.data = period.end
    entity_initial_label = _company_label(period.entity) if period.entity else ""
    TITULO = _("Contabilidad | Editar Período Contable") + " - " + APPNAME

    if request.method == "POST" and bool(period.is_closed):
        flash(_("El período está cerrado. Reabralo antes de modificar su definición."), "danger")
        return render_template(
            _TPL_PERIODO_CREAR,
            titulo=TITULO,
            form=formulario,
            edit=True,
            entity_initial_label=entity_initial_label,
            period_id=period.id,
            period_is_closed=True,
        )

    if formulario.validate_on_submit():
        try:
            requested_entity = request.form.get("entidad", period.entity)
            _validate_active_entity_submission(requested_entity)
            if requested_entity != period.entity:
                raise ValueError(_("La compañía del período no puede cambiarse."))
            exige_acceso_compania("accounting", period.entity, "editar")
            fiscal_year_id = request.form.get("fiscal_year", period.fiscal_year_id)
            selected_fiscal_year = database.session.get(FiscalYear, fiscal_year_id)
            if not selected_fiscal_year or selected_fiscal_year.entity != period.entity:
                raise ValueError(_("El año fiscal debe pertenecer a la compañía del período."))
            lock_default_scope("accounting_period", period.entity)
            _validate_accounting_period_range(period.entity, formulario.inicio.data, formulario.fin.data, exclude_id=period.id)
        except ValueError as error:
            database.session.rollback()
            flash_error(error)
            return render_template(
                _TPL_PERIODO_CREAR,
                titulo=TITULO,
                form=formulario,
                edit=True,
                entity_initial_label=entity_initial_label,
                period_id=period.id,
                period_is_closed=bool(period.is_closed),
            )
        period.fiscal_year_id = fiscal_year_id
        period.name = request.form.get("nombre", period.name)
        nuevo_habilitado = bool(formulario.habilitado.data)
        if period.enabled != nuevo_habilitado or not period.status:
            # #2643: editar sin cambios no debe reescribir el estado con otra
            # terminología; solo un cambio real de habilitación lo recalcula.
            period.status = _accounting_period_status_label(nuevo_habilitado, bool(period.is_closed))
        period.enabled = nuevo_habilitado
        period.start = formulario.inicio.data
        period.end = formulario.fin.data
        database.session.commit()
        return redirect(url_for(CONTABILIDAD_PERIODO_CONTABLE))

    return render_template(
        _TPL_PERIODO_CREAR,
        titulo=TITULO,
        form=formulario,
        edit=True,
        entity_initial_label=entity_initial_label,
        period_id=period.id,
        period_is_closed=bool(period.is_closed),
    )


@contabilidad.route("/accounting_period/<period_id>/reopen", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def accounting_period_reopen(period_id: str):
    """Reabre un periodo mediante el servicio controlado de cierre mensual."""
    from cacao_accounting.database import AccountingPeriod

    period = database.session.get(AccountingPeriod, period_id)
    if period is None:
        flash(_(CONTABILIDAD_PERIODO_NO_EXISTE_MESSAGE), "danger")
        return redirect(url_for(CONTABILIDAD_PERIODO_CONTABLE))
    exige_acceso_compania("accounting", period.entity, "editar")

    try:
        result = reopen_accounting_period(
            period_id=period.id,
            user_id=str(current_user.id),
            reason=request.form.get("reason", ""),
        )
    except (PeriodCloseError, ValueError) as exc:
        database.session.rollback()
        flash_error(exc)
    else:
        from cacao_accounting.database import ApprovalRequest

        if isinstance(result, ApprovalRequest):
            flash(_("Operación pendiente de revisión independiente."), "info")
        else:
            flash(_("El período fue reabierto y la operación quedó registrada en auditoría."), "success")
    return redirect(url_for("contabilidad.accounting_period_edit", period_id=period.id))


@contabilidad.route("/accounting_period/<period_id>/delete", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "eliminar")
@verifica_acceso("accounting", "anular")
def accounting_period_delete(period_id):
    """Elimina un período contable."""
    from cacao_accounting.database import AccountingPeriod, BudgetLine, ComprobanteContable, GLEntry, PeriodCloseRun

    period = database.session.execute(database.select(AccountingPeriod).filter_by(id=period_id)).scalar_one_or_none()
    if period:
        exige_acceso_compania("accounting", period.entity, "eliminar")
        if _reject_delete_with_dependencies(
            _("el período %(code)s") % {"code": period.name},
            [
                (_("presupuesto"), database.select(BudgetLine.id).filter_by(period_id=period.id)),
                (_("cierre mensual"), database.select(PeriodCloseRun.id).filter_by(period_id=period.id)),
                (_(ENTRADAS_GL_LABEL), database.select(GLEntry.id).filter_by(accounting_period_id=period.id)),
                (
                    _("entradas GL por fecha"),
                    database.select(GLEntry.id).filter(
                        GLEntry.company == period.entity,
                        GLEntry.posting_date >= period.start,
                        GLEntry.posting_date <= period.end,
                    ),
                ),
                (
                    _("comprobantes"),
                    database.select(ComprobanteContable.id).filter(
                        ComprobanteContable.entity == period.entity,
                        ComprobanteContable.date >= period.start,
                        ComprobanteContable.date <= period.end,
                    ),
                ),
            ],
        ):
            return redirect(url_for(CONTABILIDAD_PERIODO_CONTABLE))
        _reject_sensitive_delete(_("Período contable"), period.name)
    return redirect(url_for(CONTABILIDAD_PERIODO_CONTABLE))


@contabilidad.route("/accounting_period/<period_id>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def accounting_period_detail(period_id):
    """Vista de un período contable."""
    from cacao_accounting.database import AccountingPeriod

    registro = database.session.execute(database.select(AccountingPeriod).filter_by(id=period_id)).scalar_one_or_none()
    if registro is None:
        flash(_("El período contable indicado no existe."), "warning")
        return redirect(url_for(CONTABILIDAD_PERIODO_CONTABLE))
    exige_acceso_compania("accounting", registro.entity, "consultar")

    return render_template(
        "contabilidad/periodo.html",
        registro=registro,
        titulo=_("Contabilidad | Período") + f" {registro.name} - " + APPNAME,
    )


@contabilidad.route("/exchange")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def tasa_cambio():
    """Listado de tasas de cambio."""
    from cacao_accounting.database import ExchangeRate

    query = database.select(ExchangeRate)
    search = request.args.get("search")
    if search:
        query = query.filter(or_(ExchangeRate.origin.ilike(f"%{search}%"), ExchangeRate.destination.ilike(f"%{search}%")))

    CONSULTA = database.paginate(
        query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    TITULO = _("Contabilidad | Tasas de Cambio") + " - " + APPNAME

    return render_template(
        "contabilidad/tc_lista.html",
        titulo=TITULO,
        consulta=CONSULTA,
    )


@contabilidad.route("/exchange/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "crear")
@verifica_acceso("accounting")
def nueva_tasa_cambio():
    """Formulario para crear una nueva tasa de cambio."""
    from cacao_accounting.contabilidad.exchange_rate_import_service import ExchangeRateImportService
    from cacao_accounting.contabilidad.forms import FormularioTasaCambio
    from cacao_accounting.database import ExchangeRate

    formulario = FormularioTasaCambio()
    monedas_choices = obtener_lista_monedas_activas()
    formulario.origin.choices = monedas_choices
    formulario.destination.choices = monedas_choices
    TITULO = _("Contabilidad | Nueva Tasa de Cambio") + " - " + APPNAME

    if formulario.validate_on_submit():
        try:
            CurrencyGuard().validate_active_currency(
                formulario.origin.data,
                _("La moneda origen debe existir y estar activa."),
            )
            CurrencyGuard().validate_active_currency(
                formulario.destination.data,
                _("La moneda destino debe existir y estar activa."),
            )
        except CurrencyGuardError as error:
            flash_error(error)
            return render_template(
                _TPL_TC_CREAR,
                titulo=TITULO,
                form=formulario,
                monedas=monedas_choices,
            )
        if formulario.origin.data == formulario.destination.data:
            flash(_("La moneda origen y destino deben ser diferentes."), "danger")
            return render_template(
                _TPL_TC_CREAR,
                titulo=TITULO,
                form=formulario,
                monedas=monedas_choices,
            )
        rate, rate_error = ExchangeRateImportService.validate_positive_rate(formulario.rate.data)
        if rate_error:
            flash(rate_error, "danger")
            return render_template(
                _TPL_TC_CREAR,
                titulo=TITULO,
                form=formulario,
                monedas=monedas_choices,
            )
        assert rate is not None
        if _exchange_rate_conflicts(formulario.origin.data, formulario.destination.data, formulario.date.data):
            flash(_(YA_EXISTE_UNA_TASA_DE_CAMBIO_PARA_ESE_PAR_DE_MON), "danger")
        else:
            DATA = ExchangeRate(
                origin=formulario.origin.data,
                destination=formulario.destination.data,
                rate=rate,
                date=formulario.date.data,
            )
            database.session.add(DATA)
            try:
                database.session.commit()
            except IntegrityError as error:
                _handle_exchange_rate_integrity_error(
                    error,
                    formulario.origin.data,
                    formulario.destination.data,
                    formulario.date.data,
                )
            else:
                return redirect(url_for(CONTABILIDAD_TASA_CAMBIO))

    return render_template(
        _TPL_TC_CREAR,
        titulo=TITULO,
        form=formulario,
        monedas=monedas_choices,
    )


@contabilidad.route("/exchange/<rate_id>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def tipo_cambio(rate_id):
    """Vista de una tasa de cambio."""
    from cacao_accounting.database import ExchangeRate

    registro = database.session.execute(database.select(ExchangeRate).filter_by(id=rate_id)).scalar_one_or_none()
    if registro is None:
        flash(_("La tasa de cambio indicada no existe."), "warning")
        return redirect(url_for(CONTABILIDAD_TASA_CAMBIO))

    return render_template(
        "contabilidad/tc.html",
        registro=registro,
        titulo=_("Contabilidad | Tasa") + f" {registro.origin}-{registro.destination} - " + APPNAME,
    )


def _exchange_rate_conflicts(origin: str, destination: str, rate_date: object, exclude_id: str | None = None) -> bool:
    """Indica si otro registro ya ocupa el mismo par de monedas y fecha."""
    from cacao_accounting.database import ExchangeRate

    query = database.select(ExchangeRate.id).where(
        ExchangeRate.origin == origin,
        ExchangeRate.destination == destination,
        ExchangeRate.date == rate_date,
    )
    if exclude_id is not None:
        query = query.where(ExchangeRate.id != exclude_id)
    return database.session.execute(query.limit(1)).scalar_one_or_none() is not None


def _exchange_rate_is_used_in_accounting(rate: Any) -> bool:
    """Detecta snapshots GL o de revaluación que dependen de una tasa histórica."""
    from cacao_accounting.database import ExchangeRate, ExchangeRevaluation, ExchangeRevaluationItem, GLEntry

    rate_value = Decimal(str(rate.rate))
    tolerance = Decimal("0.000000001")
    inverse_rate = (Decimal("1") / rate_value).quantize(tolerance)
    for origin, destination, expected_rate in (
        (rate.origin, rate.destination, rate_value),
        (rate.destination, rate.origin, inverse_rate),
    ):
        next_rate_date = database.session.execute(
            database.select(database.func.min(ExchangeRate.date)).where(
                ExchangeRate.origin == origin,
                ExchangeRate.destination == destination,
                ExchangeRate.date > rate.date,
            )
        ).scalar_one()
        usage_dates = [GLEntry.posting_date >= rate.date]
        effective_revaluation_date = database.func.coalesce(ExchangeRevaluation.run_date, ExchangeRevaluation.posting_date)
        revaluation_dates = [effective_revaluation_date >= rate.date]
        if next_rate_date is not None:
            usage_dates.append(GLEntry.posting_date < next_rate_date)
            revaluation_dates.append(effective_revaluation_date < next_rate_date)

        gl_usage = database.session.execute(
            database.select(GLEntry.id)
            .where(
                GLEntry.account_currency == origin,
                GLEntry.company_currency == destination,
                GLEntry.exchange_rate.between(expected_rate - tolerance, expected_rate + tolerance),
                *usage_dates,
            )
            .limit(1)
        ).scalar_one_or_none()
        if gl_usage is not None:
            return True

        revaluation_usage = database.session.execute(
            database.select(ExchangeRevaluationItem.id)
            .join(ExchangeRevaluation, ExchangeRevaluation.id == ExchangeRevaluationItem.revaluation_id)
            .where(
                ExchangeRevaluationItem.original_currency_id == origin,
                ExchangeRevaluationItem.ledger_currency_id == destination,
                ExchangeRevaluationItem.closing_rate.between(expected_rate - tolerance, expected_rate + tolerance),
                *revaluation_dates,
            )
            .limit(1)
        ).scalar_one_or_none()
        if revaluation_usage is not None:
            return True
    return False


def _handle_exchange_rate_integrity_error(
    error: IntegrityError,
    origin: str,
    destination: str,
    rate_date: object,
    exclude_id: str | None = None,
) -> None:
    """Distinguish a concurrent duplicate rate from another persistence failure."""
    database.session.rollback()
    if _exchange_rate_conflicts(origin, destination, rate_date, exclude_id):
        flash(_(YA_EXISTE_UNA_TASA_DE_CAMBIO_PARA_ESE_PAR_DE_MON), "danger")
    else:
        flash_error(error)


@contabilidad.route("/exchange/<rate_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def editar_tasa_cambio(rate_id):
    """Editar una tasa de cambio."""
    from cacao_accounting.contabilidad.exchange_rate_import_service import ExchangeRateImportService
    from cacao_accounting.contabilidad.forms import FormularioTasaCambio
    from cacao_accounting.database import ExchangeRate

    rate_query = database.select(ExchangeRate).filter_by(id=rate_id)
    if request.method == "POST":
        # Serialize the usage check and edit with postings that lock the same
        # historical row while resolving its rate.
        rate_query = rate_query.with_for_update()
    registro = database.session.execute(rate_query).scalar_one_or_none()
    if registro is None:
        flash(_("La tasa de cambio indicada no existe."), "warning")
        return redirect(url_for(CONTABILIDAD_TASA_CAMBIO))
    registro_id = registro.id

    formulario = FormularioTasaCambio(obj=registro)
    monedas_choices = obtener_lista_monedas_activas()
    formulario.origin.choices = monedas_choices
    formulario.destination.choices = monedas_choices
    if formulario.validate_on_submit():
        rate, rate_error = ExchangeRateImportService.validate_positive_rate(formulario.rate.data)
        if formulario.origin.data == formulario.destination.data:
            flash(_("La moneda origen y destino deben ser diferentes."), "danger")
        elif rate_error:
            flash(rate_error, "danger")
        else:
            assert rate is not None
            if _exchange_rate_is_used_in_accounting(registro):
                flash(
                    _(
                        "No se puede editar una tasa que ya fue utilizada en contabilidad; "
                        "registre una nueva tasa correctiva."
                    ),
                    "danger",
                )
            elif _exchange_rate_conflicts(
                formulario.origin.data,
                formulario.destination.data,
                formulario.date.data,
                registro_id,
            ):
                flash(_(YA_EXISTE_UNA_TASA_DE_CAMBIO_PARA_ESE_PAR_DE_MON), "danger")
            else:
                registro.origin = formulario.origin.data
                registro.destination = formulario.destination.data
                registro.rate = rate
                registro.date = formulario.date.data
                try:
                    database.session.commit()
                except IntegrityError as error:
                    _handle_exchange_rate_integrity_error(
                        error,
                        formulario.origin.data,
                        formulario.destination.data,
                        formulario.date.data,
                        registro_id,
                    )
                else:
                    return redirect(url_for("contabilidad.tipo_cambio", rate_id=registro_id))

    return render_template(
        _TPL_TC_CREAR,
        titulo=_("Editar Tasa de Cambio") + " - " + APPNAME,
        form=formulario,
        monedas=monedas_choices,
        edit=True,
    )


@contabilidad.route("/exchange/import", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "importar")
@verifica_acceso("accounting")
def importar_tasas_cambio():
    """Importación masiva de tasas de cambio desde hoja de cálculo."""
    from cacao_accounting.contabilidad.exchange_rate_import_service import ExchangeRateImportError, ExchangeRateImportService

    TITULO = _("Contabilidad | Importar Tasas de Cambio") + " - " + APPNAME

    if request.method == "POST":
        archivo = request.files.get("file")
        if not archivo or archivo.filename == "":
            flash(_("Debe seleccionar un archivo."), "danger")
            return render_template("contabilidad/tc_importar.html", titulo=TITULO)

        svc = ExchangeRateImportService()
        try:
            resultado = svc.import_rates(archivo.filename, archivo.read())
            flash(
                _("Importación completada: %(inserted)s insertadas, %(skipped)s duplicadas omitidas.")
                % {"inserted": resultado["inserted"], "skipped": resultado["skipped"]},
                "success",
            )
            if resultado["errors"]:
                for err in resultado["errors"][:10]:
                    flash(err, "warning")
                if len(resultado["errors"]) > 10:
                    flash(
                        _("%(count)s errores adicionales omitidos.") % {"count": len(resultado["errors"]) - 10},
                        "warning",
                    )
            return redirect(url_for(CONTABILIDAD_TASA_CAMBIO))
        except ExchangeRateImportError as error:
            flash(str(error), "danger")

    return render_template("contabilidad/tc_importar.html", titulo=TITULO)


@contabilidad.route("/accounting_period")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def periodo_contable():
    """Lista de periodos contables."""
    from cacao_accounting.database import AccountingPeriod

    query = _accounting_company_scope(database.select(AccountingPeriod), AccountingPeriod.entity)
    search = request.args.get("search")
    if search:
        query = query.filter(or_(AccountingPeriod.name.ilike(f"%{search}%"), AccountingPeriod.entity.ilike(f"%{search}%")))

    CONSULTA = database.paginate(
        query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )

    TITULO = _("Contabilidad | Períodos Contables") + " - " + APPNAME

    return render_template(
        "contabilidad/periodo_lista.html",
        titulo=TITULO,
        consulta=CONSULTA,
        statusweb=STATUS,
    )


@contabilidad.route("/journal/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def listar_comprobantes():
    """Lista comprobantes contables manuales."""
    from cacao_accounting.contabilidad.journal_service import journal_display_document_name
    from cacao_accounting.database import Entity

    period_from = request.args.get("accounting_period_from") or request.args.get("period_from")
    period_to = request.args.get("accounting_period_to") or request.args.get("period_to")
    selected_company = request.args.get("company")
    companies = list(
        database.session.execute(_accounting_company_scope(database.select(Entity.code), Entity.code, "consultar")).scalars()
    )
    if selected_company and selected_company not in companies:
        # #1828/#2198: el filtro explícito tampoco revela comprobantes ajenos.
        abort(403)

    query = (
        database.select(ComprobanteContable)
        .where(ComprobanteContable.is_fiscal_year_closing.is_(False))
        .where(ComprobanteContable.entity.in_(companies))
        .order_by(ComprobanteContable.date.desc(), ComprobanteContable.created.desc())
    )

    query, company, period_range = _journal_list_scope(query, period_from, period_to, selected_company, companies)

    query = apply_list_filters(
        query,
        ComprobanteContable,
        (
            ComprobanteContable.document_no,
            ComprobanteContable.entity,
            ComprobanteContable.reference,
            ComprobanteContable.memo,
        ),
    )

    consulta = database.paginate(
        query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    for registro in consulta.items:
        setattr(registro, "display_document_name", journal_display_document_name(registro))

    periods, active_from, active_to = _journal_list_period_values(company, period_from, period_to, period_range)
    return render_template(
        "contabilidad/journal_lista.html",
        consulta=consulta,
        titulo=_("Comprobantes Contables") + " - " + APPNAME,
        periods=periods,
        period_from=active_from,
        period_to=active_to or active_from,
        company_choices=_accounting_entity_choices(),
        selected_company=company or "",
    )


@contabilidad.route("/journal/recurring")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def comprobantes_recurrentes():
    """Lista de plantillas de comprobantes recurrentes."""
    from cacao_accounting.contabilidad.recurring_journal_service import accessible_recurring_template_ids

    accessible_ids = accessible_recurring_template_ids(str(current_user.id))
    query = apply_list_filters(
        database.select(RecurringJournalTemplate)
        .where(RecurringJournalTemplate.id.in_(accessible_ids) if accessible_ids else false())
        .order_by(RecurringJournalTemplate.code),
        RecurringJournalTemplate,
        (
            RecurringJournalTemplate.code,
            RecurringJournalTemplate.name,
            RecurringJournalTemplate.company,
            RecurringJournalTemplate.description,
        ),
        include_status=False,
    )
    consulta = database.paginate(
        query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )

    return render_template(
        "contabilidad/recurring_journal_lista.html",
        consulta=consulta,
        titulo=_("Comprobantes Recurrentes") + " - " + APPNAME,
    )


def _recurring_template_form_state(formulario, form_data) -> dict[str, object]:
    """Reconstruye el estado enviado para re-renderizar una plantilla inválida."""
    import json

    try:
        lineas = json.loads(form_data.get("items_json") or "[]")
    except (TypeError, ValueError):
        lineas = []
    if not isinstance(lineas, list):
        lineas = []
    company = formulario.company.data or ""
    naming_series_id = form_data.get("naming_series_id") or ""
    currency = formulario.currency.data or ""
    return {
        "code": formulario.code.data or "",
        "name": formulario.name.data or "",
        "company": company,
        "company_label": _recurring_company_label(company),
        "naming_series_id": naming_series_id,
        "naming_series_label": _recurring_naming_series_label(naming_series_id),
        "ledger_id": form_data.get("ledger_id") or formulario.ledger_id.data or "",
        "start_date": formulario.start_date.data.isoformat() if formulario.start_date.data else "",
        "end_date": formulario.end_date.data.isoformat() if formulario.end_date.data else "",
        "frequency": formulario.frequency.data or "monthly",
        "currency": currency,
        "currency_label": _recurring_currency_label(currency),
        "description": formulario.description.data or "",
        "books": form_data.getlist("books"),
        "lines": lineas,
    }


def _recurring_company_label(company: str) -> str:
    """Etiqueta visible de la compañía enviada, con el mismo formato del selector."""
    from cacao_accounting.database import Entity

    entidad = database.session.execute(database.select(Entity).filter_by(code=company)).scalars().first() if company else None
    return f"{entidad.code} - {entidad.company_name}" if entidad else company


def _recurring_naming_series_label(naming_series_id: str) -> str:
    """Etiqueta visible de la secuencia enviada."""
    from cacao_accounting.database import NamingSeries

    serie = database.session.get(NamingSeries, naming_series_id) if naming_series_id else None
    return f"{serie.name} ({serie.entity_type})" if serie else naming_series_id


def _recurring_currency_label(currency: str) -> str:
    """Etiqueta visible de la moneda enviada."""
    from cacao_accounting.database import Currency

    moneda = (
        database.session.execute(database.select(Currency).filter_by(code=currency)).scalars().first() if currency else None
    )
    return f"{moneda.code} - {moneda.name}" if moneda else currency


@contabilidad.route("/journal/recurring/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "crear")
@verifica_acceso("accounting")
def nuevo_comprobante_recurrente():
    """Nueva plantilla de comprobante recurrente."""
    from cacao_accounting.contabilidad.forms import FormularioRecurringJournalTemplate
    from cacao_accounting.contabilidad.recurring_journal_service import (
        RecurringJournalError,
        create_recurring_template,
    )
    import json

    formulario = FormularioRecurringJournalTemplate()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.currency.choices = [("", "— Moneda local —")] + obtener_lista_monedas()
    formulario.ledger_id.choices = [("", "— Seleccione libro —")]
    initial_journal: dict[str, object] | None = None

    if request.method == "POST":
        if formulario.validate_on_submit():
            try:
                items_json = request.form.get("items_json")
                if not items_json:
                    raise RecurringJournalError(_("Debe incluir al menos dos líneas contables."))

                items = json.loads(items_json)
                selected_books = request.form.getlist("books")
                ledger_id = selected_books[0] if selected_books else formulario.ledger_id.data
                create_recurring_template(
                    data={
                        "code": formulario.code.data,
                        "name": formulario.name.data,
                        "company": formulario.company.data,
                        "ledger_id": ledger_id or None,
                        "books": selected_books,
                        "naming_series_id": request.form.get("naming_series_id") or None,
                        "description": formulario.description.data,
                        "start_date": formulario.start_date.data,
                        "end_date": formulario.end_date.data,
                        "frequency": formulario.frequency.data,
                        "currency": formulario.currency.data or None,
                    },
                    items=items,
                    user_id=str(current_user.id),
                )
                flash(_("Plantilla de comprobante recurrente creada."), "success")
                return redirect(url_for("contabilidad.comprobantes_recurrentes"))
            except (RecurringJournalError, json.JSONDecodeError) as exc:
                flash_error(exc)
        else:
            flash(_("Revise los datos del formulario de la plantilla recurrente."), "danger")
        # #2639: un rechazo no puede perder lo capturado ni dejar el formulario
        # mudo: el estado enviado se reinyecta en el componente Alpine.
        initial_journal = _recurring_template_form_state(formulario, request.form)

    return render_template(
        "contabilidad/recurring_journal_nuevo.html",
        form=formulario,
        initial_journal=initial_journal,
        titulo=_("Nueva Plantilla Recurrente") + " - " + APPNAME,
    )


@contabilidad.route("/journal/recurring/<identifier>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def ver_plantilla_recurrente(identifier: str):
    """Ver detalle de plantilla recurrente."""
    from cacao_accounting.contabilidad.recurring_journal_service import (
        RecurringJournalError,
        validate_recurring_template_access,
    )
    from cacao_accounting.database import RecurringJournalTemplate, RecurringJournalItem, RecurringJournalApplication

    plantilla = database.session.get(RecurringJournalTemplate, identifier)
    if not plantilla:
        flash(_("Plantilla no encontrada."), "warning")
        return redirect(url_for("contabilidad.comprobantes_recurrentes"))
    try:
        validate_recurring_template_access(plantilla, str(current_user.id), "consultar")
    except RecurringJournalError:
        abort(403)

    lineas = database.session.query(RecurringJournalItem).filter_by(template_id=plantilla.id).all()
    aplicaciones = (
        database.session.query(RecurringJournalApplication)
        .filter_by(template_id=plantilla.id)
        .order_by(RecurringJournalApplication.application_date.desc())
        .all()
    )

    audit_timeline = format_document_timeline("recurring_journal_template", plantilla.id)
    return render_template(
        "contabilidad/recurring_journal_ver.html",
        plantilla=plantilla,
        lineas=lineas,
        aplicaciones=aplicaciones,
        titulo=_("Detalle de Plantilla Recurrente") + " - " + APPNAME,
        audit_timeline=audit_timeline,
    )


@contabilidad.route("/journal/recurring/<identifier>/approve", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "autorizar")
@verifica_acceso("accounting")
def aprobar_plantilla_recurrente(identifier: str):
    """Aprueba una plantilla recurrente."""
    from cacao_accounting.contabilidad.recurring_journal_service import RecurringJournalError, approve_recurring_template

    try:
        approve_recurring_template(identifier, user_id=str(current_user.id))
        flash(_("Plantilla recurrente aprobada."), "success")
    except RecurringJournalError as exc:
        flash_error(exc)

    return redirect(url_for(CONTABILIDAD_VER_PLANTILLA_RECURRENTE, identifier=identifier))


@contabilidad.route("/journal/recurring/<identifier>/cancel", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "anular")
@verifica_acceso("accounting")
def cancelar_plantilla_recurrente(identifier: str):
    """Cancela una plantilla recurrente."""
    from cacao_accounting.contabilidad.recurring_journal_service import RecurringJournalError, cancel_recurring_template

    motivo = request.form.get("reason")
    if not motivo:
        flash(_("Debe indicar un motivo de cancelación."), "danger")
        return redirect(url_for(CONTABILIDAD_VER_PLANTILLA_RECURRENTE, identifier=identifier))

    try:
        cancel_recurring_template(identifier, reason=motivo, user_id=str(current_user.id))
        flash(_("Plantilla recurrente cancelada."), "warning")
    except RecurringJournalError as exc:
        flash_error(exc)

    return redirect(url_for(CONTABILIDAD_VER_PLANTILLA_RECURRENTE, identifier=identifier))


@contabilidad.route("/period-close/monthly")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def asistente_cierre_mensual():
    """Lista de ejecuciones de cierre mensual."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database import AccountingPeriod, PeriodCloseRun

    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    companies = permisos.obtener_companias_autorizadas() if permisos.consultar else []

    runs = (
        database.session.execute(
            database.select(PeriodCloseRun)
            .where(PeriodCloseRun.company.in_(companies) if companies else false())
            .order_by(PeriodCloseRun.created.desc(), PeriodCloseRun.id.desc())
        )
        .scalars()
        .all()
    )
    periods = (
        database.session.execute(
            database.select(AccountingPeriod)
            .where(AccountingPeriod.is_closed.is_(False))
            .where(AccountingPeriod.enabled.is_not(False))
            .where(AccountingPeriod.entity.in_(companies) if companies else false())
        )
        .scalars()
        .all()
    )
    period_by_id = {period.id: period for period in periods}

    return render_template(
        "contabilidad/monthly_close_assistant.html",
        titulo=_("Asistente de Cierre Mensual") + " - " + APPNAME,
        runs=runs,
        periods=periods,
        period_by_id=period_by_id,
    )


@contabilidad.route("/period-close/monthly/new", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def nuevo_cierre_mensual():
    """Crea un registro de cierre mensual para un periodo."""
    from cacao_accounting.database import AccountingPeriod

    period_id = request.form.get("period_id")
    period = database.session.get(AccountingPeriod, period_id)
    if not period:
        flash(CONTABILIDAD_PERIODO_NO_EXISTE_MESSAGE, "danger")
        return redirect(url_for(CONTABILIDAD_ASISTENTE_CIERRE_MENSUAL))
    exige_acceso_compania("accounting", period.entity, "autorizar")

    try:
        close_run, created = create_monthly_close_run(period.entity, period.id)
    except PeriodCloseError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(CONTABILIDAD_ASISTENTE_CIERRE_MENSUAL))

    if not created:
        flash(_("Ya existe un cierre mensual para ese periodo."), "warning")
        return redirect(url_for(CONTABILIDAD_VER_CIERRE_MENSUAL, identifier=close_run.id))

    database.session.commit()
    flash(_("Cierre mensual creado."), "success")
    return redirect(url_for(CONTABILIDAD_VER_CIERRE_MENSUAL, identifier=close_run.id))


def _locked_close_step_state(identifier: str) -> Any:
    """Obtiene una corrida abierta bajo lock o devuelve la respuesta de rechazo."""
    try:
        locked_state = lock_monthly_close_state(identifier)
    except PeriodCloseError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(CONTABILIDAD_ASISTENTE_CIERRE_MENSUAL))
    if locked_state is None:
        flash(CONTABILIDAD_CIERRE_MENSUAL_NO_EXISTE_MESSAGE, "danger")
        return redirect(url_for(CONTABILIDAD_ASISTENTE_CIERRE_MENSUAL))
    close_run, period = locked_state
    if close_run.run_status == "closed" or period.is_closed:
        flash(_("La corrida de cierre está cerrada. Reabra el período antes de ejecutar pasos adicionales."), "warning")
        return redirect(url_for(CONTABILIDAD_VER_CIERRE_MENSUAL, identifier=close_run.id))
    return locked_state


@contabilidad.route("/period-close/monthly/<identifier>/project-capitalization", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def ejecutar_capitalizacion_cierre(identifier: str):
    """Ejecuta la capitalización automática de proyectos desde el asistente de cierre mensual."""
    from cacao_accounting.contabilidad.project_capitalization_service import ProjectCapitalizationService
    from cacao_accounting.database import PeriodCloseCheck

    locked_state = _locked_close_step_state(identifier)
    if not isinstance(locked_state, tuple):
        return locked_state
    close_run, period = locked_state

    try:
        success_count, errors = ProjectCapitalizationService().run_capitalization(
            company=close_run.company, period_id=str(period.id), user_id=str(current_user.id)
        )
    except Exception as exc:
        database.session.rollback()
        locked_state = _locked_close_step_state(identifier)
        if not isinstance(locked_state, tuple):
            return locked_state
        close_run, period = locked_state
        database.session.add(
            PeriodCloseCheck(
                close_run_id=close_run.id, check_type="project_capitalization", check_status="failed", message=str(exc)
            )
        )
        database.session.commit()
        flash_error(exc)
        return redirect(url_for(CONTABILIDAD_VER_CIERRE_MENSUAL, identifier=close_run.id))

    locked_state = _locked_close_step_state(identifier)
    if not isinstance(locked_state, tuple):
        return locked_state
    close_run, period = locked_state
    close_run.run_status = "in_progress"
    check_status = "passed" if not errors else "failed"
    message = f"Proyectos capitalizados: {success_count}."
    if errors:
        message += f" Errores: {' | '.join(errors)}"

    database.session.add(
        PeriodCloseCheck(
            close_run_id=close_run.id, check_type="project_capitalization", check_status=check_status, message=message
        )
    )
    database.session.commit()
    flash(
        _("La capitalización automática de proyectos finalizó con %(count)s registros procesados.") % {"count": success_count},
        "success",
    )
    if errors:
        for err in errors:
            flash(err, "danger")

    return redirect(url_for(CONTABILIDAD_VER_CIERRE_MENSUAL, identifier=close_run.id))


@contabilidad.route("/period-close/monthly/<identifier>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def ver_cierre_mensual(identifier: str):
    """Vista paso a paso de una ejecución de cierre mensual."""
    from cacao_accounting.database import AccountingPeriod, PeriodCloseRun

    close_run = database.session.get(PeriodCloseRun, identifier)
    if not close_run:
        flash(CONTABILIDAD_CIERRE_MENSUAL_NO_EXISTE_MESSAGE, "warning")
        return redirect(url_for(CONTABILIDAD_ASISTENTE_CIERRE_MENSUAL))

    period = database.session.get(AccountingPeriod, close_run.period_id)
    templates, applied_ids, pending_ids, pending_journals = _get_templates_and_applied_ids(close_run, period)
    checks = _get_period_close_checks(close_run)
    for check in checks:
        check.source_links = []
        if check.check_status in COMPLETED_MONTHLY_CLOSE_STATUSES:
            continue
        if check.check_type == "ledger_integrity" and period:
            for source in _monthly_ledger_source_entries(close_run.company, period.start, period.end):
                endpoint = {
                    "salesinvoice": ("ventas.ventas_factura_venta", "invoice_id"),
                    "purchaseinvoice": ("compras.compras_factura_compra", "invoice_id"),
                    "paymententry": ("bancos.bancos_pago", "payment_id"),
                    "comprobantecontable": ("contabilidad.ver_comprobante", "identifier"),
                }.get(source["voucher_type"].lower().replace("_", "").replace(" ", ""))
                if endpoint:
                    ep_name: str = endpoint[0]
                    ep_param: str = endpoint[1]
                    check.source_links.append(
                        {
                            "label": source["label"],
                            "url": url_for(ep_name, **{ep_param: source["voucher_id"]}),  # type: ignore[arg-type]
                        }
                    )
                else:
                    check.source_links.append({"label": source["label"], "url": None})
        elif check.check_type == "subledger_integrity" and period:
            check.source_links.append(
                {
                    "label": "Matriz de conciliación detallada",
                    "url": url_for(
                        "reportes.reconciliation_matrix",
                        company=close_run.company,
                        accounting_period=period.name,
                        as_of_date=period.end.isoformat(),
                    ),
                }
            )

    return render_template(
        "contabilidad/monthly_close_assistant.html",
        titulo=_("Asistente de Cierre Mensual") + " - " + APPNAME,
        close_run=close_run,
        selected_period=period,
        templates=templates,
        applied_ids=applied_ids,
        pending_ids=pending_ids,
        pending_journals=pending_journals,
        checks=checks,
    )


def _recurring_application_dates(template_ids: list[str], period: Any) -> tuple[dict[str, date], list[str]]:
    """Resuelve y valida la fecha de aplicación individual de cada plantilla."""
    dates: dict[str, date] = {}
    errors: list[str] = []
    for template_id in template_ids:
        raw = (request.form.get(f"application_date_{template_id}") or "").strip()
        if not raw:
            dates[template_id] = period.end
            continue
        try:
            application_date = date.fromisoformat(raw)
        except ValueError:
            errors.append(_("La fecha de aplicación de la plantilla no es válida."))
            continue
        if not period.start <= application_date <= period.end:
            errors.append(_("La fecha de aplicación de la plantilla debe estar dentro del período seleccionado."))
            continue
        dates[template_id] = application_date
    return dates, errors


@contabilidad.route("/period-close/monthly/<identifier>/apply-recurring", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def aplicar_recurrentes_cierre(identifier: str):
    """Aplica plantillas recurrentes desde un registro de cierre mensual."""
    locked_state = _locked_close_step_state(identifier)
    if not isinstance(locked_state, tuple):
        return locked_state
    close_run, period = locked_state

    template_ids = request.form.getlist("template_ids")
    if not template_ids:
        template_ids = _discover_applicable_templates(close_run.company, period.id, period.end)

    application_dates, date_errors = _recurring_application_dates(template_ids, period)
    template_ids = [tid for tid in template_ids if tid in application_dates]
    success_count, errors = _apply_recurring_templates(
        template_ids,
        fiscal_year=str(period.fiscal_year_id),
        period_name=period.name,
        application_date=period.end,
        user_id=str(current_user.id),
        company=close_run.company,
        application_dates=application_dates,
    )
    errors = date_errors + errors

    locked_state = _locked_close_step_state(identifier)
    if not isinstance(locked_state, tuple):
        return locked_state
    close_run, period = locked_state
    _record_check_result(close_run.id, success_count, errors)
    close_run.run_status = "in_progress" if success_count else "open"
    database.session.commit()

    if success_count > 0:
        flash(_("Se aplicaron %(count)s plantillas correctamente.") % {"count": success_count}, "success")
    if errors:
        for err in errors:
            flash(err, "danger")

    return redirect(url_for(CONTABILIDAD_VER_CIERRE_MENSUAL, identifier=close_run.id))


@contabilidad.route("/period-close/monthly/<identifier>/exchange-revaluation", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "crear")
@verifica_acceso("accounting")
def ejecutar_revalorizacion_cierre(identifier: str) -> "Any":
    """Ejecuta revalorizacion cambiaria desde el asistente de cierre mensual."""
    from cacao_accounting.contabilidad.exchange_revaluation_service import (
        ExchangeRevaluationError,
        ExchangeRevaluationService,
    )
    from cacao_accounting.database import PeriodCloseCheck

    locked_state = _locked_close_step_state(identifier)
    if not isinstance(locked_state, tuple):
        return locked_state
    close_run, period = locked_state

    try:
        run = ExchangeRevaluationService().run(
            company=close_run.company,
            period_id=str(period.id),
            user_id=str(current_user.id),
        )
    except ExchangeRevaluationError as exc:
        database.session.rollback()
        locked_state = _locked_close_step_state(identifier)
        if not isinstance(locked_state, tuple):
            return locked_state
        close_run, period = locked_state
        database.session.add(
            PeriodCloseCheck(
                close_run_id=close_run.id,
                check_type="exchange_revaluation",
                check_status="failed",
                message=str(exc),
            )
        )
        database.session.commit()
        flash_error(exc)
    else:
        locked_state = _locked_close_step_state(identifier)
        if not isinstance(locked_state, tuple):
            return locked_state
        close_run, period = locked_state
        close_run.run_status = "in_progress"
        database.session.add(
            PeriodCloseCheck(
                close_run_id=close_run.id,
                check_type="exchange_revaluation",
                check_status="passed",
                message=f"Revalorizacion {run.document_no or run.id}: {run.status}.",
            )
        )
        database.session.commit()
        flash(_("La revalorizacion fue ejecutada correctamente."), "success")
        if run.status == "completed_no_changes":
            flash(_("No se generaron diferencias cambiarias."), "info")

    return redirect(url_for(CONTABILIDAD_VER_CIERRE_MENSUAL, identifier=close_run.id))


@contabilidad.route("/period-close/monthly/<identifier>/close", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "cerrar")
@verifica_acceso("accounting")
def finalizar_cierre_mensual(identifier: str) -> "Any":
    """Finaliza el cierre mensual después de ejecutar todos sus controles."""
    from cacao_accounting.database import PeriodCloseRun

    close_run = database.session.get(PeriodCloseRun, identifier)
    if not close_run:
        flash(CONTABILIDAD_CIERRE_MENSUAL_NO_EXISTE_MESSAGE, "danger")
        return redirect(url_for(CONTABILIDAD_ASISTENTE_CIERRE_MENSUAL))

    try:
        result = finalize_monthly_close(close_run_id=close_run.id, user_id=str(current_user.id))
    except (PeriodCloseError, ValueError) as exc:
        flash_error(exc)
        return redirect(url_for(CONTABILIDAD_VER_CIERRE_MENSUAL, identifier=close_run.id))

    from cacao_accounting.database import ApprovalRequest

    if isinstance(result, ApprovalRequest):
        flash(_("Operación pendiente de revisión independiente."), "info")
    else:
        flash(_("El cierre mensual ha finalizado y el periodo ha sido cerrado."), "success")
    return redirect(url_for(CONTABILIDAD_VER_CIERRE_MENSUAL, identifier=close_run.id))


@contabilidad.route("/exchange-revaluation")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def revalorizaciones_cambiarias():
    """Listado de revalorizaciones cambiarias."""
    query = _accounting_company_scope(database.select(ExchangeRevaluation), ExchangeRevaluation.company)
    query = query.order_by(
        ExchangeRevaluation.run_date.desc(), ExchangeRevaluation.created.desc(), ExchangeRevaluation.id.desc()
    )
    query = apply_list_filters(
        query,
        ExchangeRevaluation,
        (
            ExchangeRevaluation.document_no,
            ExchangeRevaluation.company,
            ExchangeRevaluation.currency,
            ExchangeRevaluation.voucher_type,
            ExchangeRevaluation.voucher_id,
        ),
    )
    return render_template(
        "contabilidad/exchange_revaluation_lista.html",
        titulo=_("Revalorizacion cambiaria") + " - " + APPNAME,
        consulta=database.paginate(
            query,
            page=request.args.get("page", default=1, type=int),
            max_per_page=10,
            count=True,
        ),
    )


@contabilidad.route("/exchange-revaluation/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "crear")
@verifica_acceso("accounting")
def nueva_revalorizacion_cambiaria():
    """Formulario minimo para ejecutar una revalorizacion cambiaria."""
    if request.method == "POST":
        result = _handle_exchange_revaluation_post()
        if result:
            return result

    return render_template(
        "contabilidad/exchange_revaluation_nueva.html",
        titulo=_("Nueva revalorizacion cambiaria") + " - " + APPNAME,
    )


@contabilidad.route("/exchange-revaluation/<identifier>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def ver_revalorizacion_cambiaria(identifier: str):
    """Detalle solo lectura de una revalorizacion cambiaria."""
    from cacao_accounting.contabilidad.exchange_revaluation_service import ExchangeRevaluationService
    from cacao_accounting.database import AccountingPeriod, Accounts, Book, ExchangeRevaluation

    run = database.session.get(ExchangeRevaluation, identifier)
    if not run:
        flash(_("Revalorizacion no encontrada."), "warning")
        return redirect(url_for(CONTABILIDAD_REVALORIZACION_LIST))

    period = None
    if run.run_date:
        period = (
            database.session.execute(
                database.select(AccountingPeriod)
                .filter_by(entity=run.company)
                .where(AccountingPeriod.start <= run.run_date)
                .where(AccountingPeriod.end >= run.run_date)
            )
            .scalars()
            .first()
        )

    service = ExchangeRevaluationService()
    lines = service.list_lines(run.id)
    account_ids = {line.account_id for line in lines if line.account_id}
    ledger_ids = {line.ledger_id for line in lines if line.ledger_id}
    accounts = (
        {
            account.id: account
            for account in database.session.execute(database.select(Accounts).where(Accounts.id.in_(account_ids)))
            .scalars()
            .all()
        }
        if account_ids
        else {}
    )
    ledgers = (
        {
            ledger.id: ledger
            for ledger in database.session.execute(database.select(Book).where(Book.id.in_(ledger_ids))).scalars().all()
        }
        if ledger_ids
        else {}
    )
    audit_timeline = format_document_timeline("exchange_revaluation", run.id)
    return render_template(
        "contabilidad/exchange_revaluation.html",
        titulo=_("Revalorizacion cambiaria") + " - " + APPNAME,
        run=run,
        lines=lines,
        accounts=accounts,
        ledgers=ledgers,
        selected_period=period,
        audit_timeline=audit_timeline,
    )


@contabilidad.route("/exchange-revaluation/<identifier>/void", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "anular")
@verifica_acceso("accounting")
def anular_revalorizacion_cambiaria(identifier: str):
    """Anula una revalorizacion cambiaria contabilizada."""
    from cacao_accounting.contabilidad.exchange_revaluation_service import (
        ExchangeRevaluationError,
        ExchangeRevaluationService,
    )

    try:
        run = ExchangeRevaluationService().void(
            run_id=identifier,
            user_id=str(current_user.id),
            reason=request.form.get("reason") or None,
        )
    except ExchangeRevaluationError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(CONTABILIDAD_REVALORIZACION_VER, identifier=identifier))

    flash(_("Revalorizacion anulada correctamente."), "success")
    return redirect(url_for(CONTABILIDAD_REVALORIZACION_VER, identifier=run.id))


@contabilidad.route("/journal/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "crear")
@verifica_acceso("accounting")
def nuevo_comprobante():
    """Nuevo comprobante contable."""
    from cacao_accounting.contabilidad.journal_service import (
        JournalValidationError,
        create_journal_draft,
        parse_journal_form,
    )

    initial_journal: dict[str, object] = {}
    if request.method == "POST":
        payload: dict[str, object] | None = None
        try:
            payload = parse_journal_form(request.form)
            journal = create_journal_draft(
                payload,
                user_id=str(current_user.id),
                allow_closing=current_user.classification == "admin",
            )
        except JournalValidationError as exc:
            flash_error(exc)
            if payload:
                # Conserva lo digitado para corregir el error sin recapturar.
                initial_journal.update(payload)
        else:
            flash(_("Comprobante contable guardado como borrador."), "success")
            return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=journal.id))

    from cacao_accounting.company_context import get_active_company

    TITULO = _("Nuevo Comprobante Contable") + " - " + APPNAME
    is_closing = request.args.get("isclosing", "").lower() in {"1", "true", "yes", "on"}
    selected_company = get_active_company(
        str(initial_journal.get("company") or "") or (request.form.get("company") if request.method == "POST" else None)
    )
    initial_journal.pop("company", None)
    initial_journal.pop("company_label", None)
    if selected_company:
        initial_journal.update(company=selected_company, company_label=_company_label(selected_company))
    if is_closing:
        initial_journal["is_closing"] = True
    return render_template(
        "contabilidad/journal_nuevo.html",
        titulo=TITULO,
        initial_journal=initial_journal or None,
        submit_url=url_for("contabilidad.nuevo_comprobante"),
        cancel_url=url_for("contabilidad.conta"),
        currencies=obtener_lista_monedas_activas(),
    )


@contabilidad.route("/journal/<identifier>/submit", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def contabilizar_comprobante(identifier: str):
    """Contabiliza un comprobante contable manual."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, submit_journal
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
    from cacao_accounting.approval_engine import ApprovalEngine

    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.autorizar:
        abort(403)

    journal = database.session.get(ComprobanteContable, identifier)
    if not journal:
        abort(404)
    exige_acceso_compania("accounting", journal.entity, "autorizar")

    try:
        if ApprovalEngine.is_enabled(journal.entity):
            journal.status = PENDING_APPROVAL
            approval_request = ApprovalEngine.request_approval(journal, actor=current_user)
            if approval_request is None:
                journal.status = "draft"
                flash(
                    _("No existe una regla de aprobación que cubra este monto. El documento permanece en borrador."),
                    "warning",
                )
                database.session.commit()
                return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))

            if ApprovalEngine.can_approve(journal, current_user):
                ApprovalEngine.approve(
                    journal,
                    current_user,
                    "Aprobado por el remitente",
                    request=approval_request,
                )
                database.session.commit()
                flash(_("Comprobante contable aprobado."), "success")
            else:
                journal.status = PENDING_APPROVAL
                database.session.commit()
                flash(_("Comprobante contable enviado para aprobación (Pendiente de Aprobación)."), "info")
            return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))

        submit_journal(identifier, user_id=str(current_user.id))
    except JournalValidationError as exc:
        flash_error(exc)
    else:
        flash(_("Comprobante contable contabilizado."), "success")
    return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))


@contabilidad.route("/journal/<identifier>/reject", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def rechazar_comprobante(identifier: str):
    """Rechaza un comprobante contable manual en borrador sin afectar ledger."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, reject_journal_draft
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.validar:
        abort(403)

    journal = database.session.get(ComprobanteContable, identifier)
    if not journal:
        abort(404)
    exige_acceso_compania("accounting", journal.entity, "autorizar")

    try:
        reject_journal_draft(identifier, user_id=str(current_user.id))
    except JournalValidationError as exc:
        flash_error(exc)
    else:
        flash(_("Comprobante contable rechazado."), "warning")
    return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))


@contabilidad.route("/journal/<identifier>/cancel", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def anular_comprobante(identifier: str):
    """Anula un comprobante contabilizado aplicando reversa en el ledger."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, cancel_submitted_journal
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
    from cacao_accounting.approval_engine import ApprovalEngine

    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if not permisos.anular:
        abort(403)

    journal = database.session.get(ComprobanteContable, identifier)
    if not journal:
        abort(404)
    exige_acceso_compania("accounting", journal.entity, "anular")
    if journal.is_fiscal_year_closing and current_user.classification != "admin":
        abort(403, description=_("Solo el administrador del sistema puede anular un cierre fiscal."))
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash(_("Debe indicar el motivo de la anulación."), "danger")
        return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))

    try:
        if ApprovalEngine.is_enabled(journal.entity):
            ApprovalEngine.request_cancellation_or_fail(
                journal,
                reason=reason,
                cancellation_date=request.form.get("cancellation_date") or journal.date,
            )
            database.session.commit()
            flash(_("Solicitud de cancelación enviada para aprobación (Pendiente de Cancelación)."), "info")
            return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))

        cancel_submitted_journal(
            identifier,
            user_id=str(current_user.id),
            reason=reason,
            cancellation_date=request.form.get("cancellation_date") or journal.date,
        )
    except (JournalValidationError, ValueError, SQLAlchemyError) as exc:
        flash_error(exc)
    else:
        flash(_("Comprobante contable anulado con reversa contable."), "warning")
    return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))


def _journal_reversal_periods(entity: str) -> list[dict[str, str | bool]]:
    """Devuelve los rangos de períodos para orientar la fecha de reversión."""
    from cacao_accounting.database import AccountingPeriod

    periods = database.session.execute(
        database.select(AccountingPeriod)
        .where(AccountingPeriod.entity == entity)
        .order_by(AccountingPeriod.start, AccountingPeriod.end)
    ).scalars()
    return [
        {
            "id": str(period.id),
            "start": period.start.isoformat(),
            "end": period.end.isoformat(),
            "enabled": bool(period.enabled),
            "closed": bool(period.is_closed),
        }
        for period in periods
    ]


@contabilidad.route("/journal/<identifier>")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def ver_comprobante(identifier: str):
    """Ver comprobante contable."""
    from cacao_accounting.contabilidad.journal_repository import get_journal, list_journal_lines
    from cacao_accounting.database import Accounts, CostCenter, User

    journal = get_journal(identifier)
    if journal is None:
        flash(_("El comprobante contable indicado no existe."), "warning")
        return redirect(url_for("contabilidad.conta"))
    exige_acceso_compania("accounting", journal.entity, "consultar")
    creator = database.session.get(User, journal.user_id) if journal.user_id else None
    creator_nickname = creator.user if creator is not None else (journal.user_id or "")
    lineas_raw = list_journal_lines(identifier)

    selected_books = _build_journal_selected_books(journal, journal.entity)
    currency_label = _get_journal_currency_label(journal, journal.entity)

    account_codes = {line.account for line in lineas_raw if line.account}
    cost_center_codes = {line.cost_center for line in lineas_raw if line.cost_center}
    account_rows = (
        database.session.execute(
            database.select(Accounts).filter(Accounts.entity == journal.entity).where(Accounts.code.in_(account_codes))
        )
        .scalars()
        .all()
        if account_codes
        else []
    )
    cost_center_rows = (
        database.session.execute(
            database.select(CostCenter)
            .filter(CostCenter.entity == journal.entity)
            .where(CostCenter.code.in_(cost_center_codes))
        )
        .scalars()
        .all()
        if cost_center_codes
        else []
    )
    account_labels = {row.code: f"{row.code} - {row.name}" if row.name else row.code for row in account_rows}
    cost_center_labels = {row.code: f"{row.code} - {row.name}" if row.name else row.code for row in cost_center_rows}

    from cacao_accounting.contabilidad.journal_service import journal_display_document_name
    from cacao_accounting.contabilidad.exchange_revaluation_service import EXCHANGE_REVALUATION_ENTITY_TYPE

    lineas = _build_journal_lineas(lineas_raw, account_labels, cost_center_labels)
    audit_timeline = format_document_timeline("journal_entry", journal.id)
    display_name = journal_display_document_name(journal)
    is_exchange_revaluation = str(getattr(journal, "voucher_type", "") or "") == EXCHANGE_REVALUATION_ENTITY_TYPE
    return render_template(
        "contabilidad/journal.html",
        registro=journal,
        lineas=lineas,
        selected_books=selected_books,
        currency_label=currency_label,
        creator_nickname=creator_nickname,
        audit_timeline=audit_timeline,
        display_name=display_name,
        reversal_periods=_journal_reversal_periods(journal.entity),
        is_exchange_revaluation=is_exchange_revaluation,
        titulo=_("Comprobante Contable") + " - " + APPNAME,
    )


@contabilidad.route("/journal/<identifier>/duplicate", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def duplicar_comprobante(identifier: str):
    """Duplica un comprobante y crea un nuevo borrador editable."""
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, duplicate_journal_as_draft

    journal = database.session.get(ComprobanteContable, identifier)
    if not journal:
        abort(404)
    exige_acceso_compania("accounting", journal.entity, "crear")

    try:
        duplicated = duplicate_journal_as_draft(identifier, user_id=str(current_user.id))
    except JournalValidationError as exc:
        flash_error(exc)
        return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))

    flash(_("Comprobante duplicado como nuevo borrador."), "success")
    return redirect(url_for(CONTABILIDAD_EDITAR_COMPROBANTE, identifier=duplicated.id))


@contabilidad.route("/journal/<identifier>/revert", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def revertir_comprobante(identifier: str):
    """Crea borrador de reversión invirtiendo débitos y créditos del comprobante origen."""
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, duplicate_journal_as_reversal_draft

    journal = database.session.get(ComprobanteContable, identifier)
    if not journal:
        abort(404)
    exige_acceso_compania("accounting", journal.entity, "crear")

    reversal_date = request.form.get("reversal_date")
    reason = (request.form.get("reason") or "").strip()
    if not reversal_date:
        flash(_("Debe seleccionar la fecha de reversión."), "danger")
        return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))
    if not reason:
        flash(_("Debe indicar el motivo de la reversión."), "danger")
        return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))

    try:
        reversed_draft = duplicate_journal_as_reversal_draft(
            identifier,
            user_id=str(current_user.id),
            reversal_date_raw=reversal_date,
            reason=reason,
        )
    except JournalValidationError as exc:
        flash_error(exc)
        return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))

    flash(_("Reversión creada como nuevo borrador editable."), "success")
    return redirect(url_for(CONTABILIDAD_EDITAR_COMPROBANTE, identifier=reversed_draft.id))


@contabilidad.route("/journal/edit/<identifier>", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def editar_comprobante(identifier: str):
    """Editar comprobante contable."""
    from cacao_accounting.contabilidad.journal_repository import get_journal
    from cacao_accounting.contabilidad.journal_service import (
        JournalValidationError,
        parse_journal_form,
        serialize_journal_for_form,
        update_journal_draft,
    )

    journal = get_journal(identifier)
    if journal is None:
        flash(_("El comprobante contable indicado no existe."), "warning")
        return redirect(url_for("contabilidad.listar_comprobantes"))
    exige_acceso_compania("accounting", journal.entity, "editar")
    if journal.voucher_type == "Capitalización Automática de Proyecto":
        flash(_("No se puede editar un comprobante de capitalización automática."), "warning")
        return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))
    if journal.status != "draft":
        flash(_("Solo se puede editar un comprobante en borrador."), "warning")
        return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier))
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(journal)
    except ValueError:
        abort(409)

    if request.method == "POST":
        try:
            journal = update_journal_draft(identifier, parse_journal_form(request.form), user_id=str(current_user.id))
        except JournalValidationError as exc:
            flash_error(exc)
        else:
            flash(_("Comprobante contable actualizado."), "success")
            return redirect(url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=journal.id))

    TITULO = _("Editar Comprobante Contable") + " - " + APPNAME
    return render_template(
        "contabilidad/journal_nuevo.html",
        titulo=TITULO,
        initial_journal=serialize_journal_for_form(journal),
        submit_url=url_for(CONTABILIDAD_EDITAR_COMPROBANTE, identifier=identifier),
        cancel_url=url_for(CONTABILIDAD_VER_COMPROBANTE, identifier=identifier),
        currencies=obtener_lista_monedas(),
    )


@contabilidad.route("/naming-series/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def naming_series_list():
    """Lista de series de numeracion (NamingSeries)."""
    from cacao_accounting.database import NamingSeries, Sequence, SeriesExternalCounterMap, SeriesSequenceMap

    company_filter = request.args.get("company", type=str)

    query = _accounting_config_scope(database.select(NamingSeries), NamingSeries.company)
    if company_filter:
        # #1828/#2198: una compañía fuera de las concesiones no revela sus series.
        exige_acceso_compania("accounting", company_filter)
        query = query.where(NamingSeries.company == company_filter)

    consulta = database.paginate(
        query.order_by(NamingSeries.entity_type, NamingSeries.name),
        page=request.args.get("page", default=1, type=int),
        max_per_page=20,
        count=True,
    )

    from cacao_accounting.database import Entity

    entidades = database.session.execute(_accounting_company_scope(database.select(Entity), Entity.code)).scalars().all()
    sequence_rows = database.session.execute(
        database.select(SeriesSequenceMap.naming_series_id, Sequence)
        .join(Sequence, SeriesSequenceMap.sequence_id == Sequence.id)
        .order_by(SeriesSequenceMap.priority.asc())
    ).all()
    series_sequences = dict(sequence_rows)
    external_counter_counts = dict(
        database.session.execute(
            database.select(
                SeriesExternalCounterMap.naming_series_id, database.func.count(SeriesExternalCounterMap.id)
            ).group_by(SeriesExternalCounterMap.naming_series_id)
        ).all()
    )

    return render_template(
        "contabilidad/naming_series_lista.html",
        consulta=consulta,
        entidades=entidades,
        external_counter_counts=external_counter_counts,
        series_sequences=series_sequences,
        company_filter=company_filter,
        titulo=_("Series de Numeracion") + " - " + APPNAME,
    )


@contabilidad.route("/naming-series/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "crear")
@verifica_acceso("accounting")
def naming_series_new():
    """Nueva serie de numeracion."""
    from cacao_accounting.contabilidad.forms import FormularioNamingSeries
    from cacao_accounting.database import NamingSeries, Sequence, SeriesSequenceMap
    from cacao_accounting.document_identifiers import enforce_single_default_series

    form = FormularioNamingSeries()
    form.company.choices = [("", "— Global (sin compania) —")] + _accounting_entity_choices("crear")

    if form.validate_on_submit():
        try:
            validate_monthly_reset_prefix(form.prefix_template.data, form.reset_policy.data)
        except ValueError as exc:
            flash(_(str(exc)), "danger")
            return render_template(
                CONTABILIDAD_NAMING_SERIES_NUEVA_HTML,
                form=form,
                titulo=_("Nueva Serie de Numeracion") + " - " + APPNAME,
            )
        company = form.company.data or None
        _enforce_series_write_scope(company, "crear")
        is_default = bool(form.is_default.data)

        if is_default:
            enforce_single_default_series(
                entity_type=form.entity_type.data,
                company=company,
                exclude_id=None,
            )

        secuencia = Sequence(
            name=f"{form.nombre.data} sequence",
            current_value=form.current_value.data or 0,
            increment=form.increment.data or 1,
            padding=form.padding.data or 5,
            reset_policy=form.reset_policy.data or "never",
        )
        database.session.add(secuencia)
        database.session.flush()

        nueva = NamingSeries(
            name=form.nombre.data,
            entity_type=form.entity_type.data,
            company=company,
            prefix_template=form.prefix_template.data,
            is_active=bool(form.is_active.data),
            is_default=is_default,
        )
        database.session.add(nueva)
        database.session.flush()
        database.session.add(
            SeriesSequenceMap(
                naming_series_id=nueva.id,
                sequence_id=secuencia.id,
                priority=0,
                condition=None,
            )
        )
        database.session.commit()
        return redirect(url_for(CONTABILIDAD_NAMING_SERIES_LIST))

    return render_template(
        CONTABILIDAD_NAMING_SERIES_NUEVA_HTML,
        form=form,
        titulo=_("Nueva Serie de Numeracion") + " - " + APPNAME,
    )


@contabilidad.route("/naming-series/<series_id>/toggle-default", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def naming_series_toggle_default(series_id: str):
    """Alterna el estado predeterminado de una serie de numeracion."""
    from cacao_accounting.database import NamingSeries
    from cacao_accounting.document_identifiers import enforce_single_default_series

    serie = database.session.get(NamingSeries, series_id)
    if not serie:
        return redirect(url_for(CONTABILIDAD_NAMING_SERIES_LIST))
    _enforce_series_write_scope(serie.company, "editar")

    if not serie.is_default:
        enforce_single_default_series(
            entity_type=serie.entity_type,
            company=serie.company,
            exclude_id=serie.id,
        )
        serie.is_default = True
    else:
        serie.is_default = False

    database.session.commit()
    return redirect(url_for(CONTABILIDAD_NAMING_SERIES_LIST))


@contabilidad.route("/naming-series/<series_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def naming_series_edit(series_id: str):
    """Editar una serie de numeracion."""
    from cacao_accounting.contabilidad.forms import FormularioNamingSeries
    from cacao_accounting.database import NamingSeries, Sequence, SeriesSequenceMap
    from cacao_accounting.document_identifiers import enforce_single_default_series
    from cacao_accounting.default_scope import lock_default_scopes

    serie = database.session.get(NamingSeries, series_id)
    if serie is None:
        return redirect(url_for(CONTABILIDAD_NAMING_SERIES_LIST))
    _enforce_series_write_scope(serie.company, "editar")

    form = FormularioNamingSeries(obj=serie)
    form.company.choices = [("", "— Global (sin compania) —")] + _accounting_entity_choices("editar")
    form.company.data = serie.company or ""
    form.current_value.data = (
        database.session.execute(
            database.select(Sequence.current_value)
            .join(SeriesSequenceMap, SeriesSequenceMap.sequence_id == Sequence.id)
            .filter(SeriesSequenceMap.naming_series_id == series_id)
        ).scalar_one_or_none()
        or 0
    )

    if not form.validate_on_submit():
        return render_template(
            CONTABILIDAD_NAMING_SERIES_NUEVA_HTML,
            form=form,
            titulo=_("Editar Serie de Numeracion") + " - " + APPNAME,
            edit=True,
        )

    company = form.company.data or None
    _enforce_series_write_scope(company, "editar")
    try:
        validate_monthly_reset_prefix(form.prefix_template.data, form.reset_policy.data)
    except ValueError as exc:
        flash(_(str(exc)), "danger")
        return render_template(
            CONTABILIDAD_NAMING_SERIES_NUEVA_HTML,
            form=form,
            titulo=_("Editar Serie de Numeracion") + " - " + APPNAME,
            edit=True,
        )
    if form.is_default.data:
        lock_default_scopes(
            "naming_series",
            [(serie.entity_type, serie.company), (form.entity_type.data, company)],
        )
        enforce_single_default_series(
            entity_type=form.entity_type.data,
            company=company,
            exclude_id=serie.id,
        )
    serie.name = form.nombre.data
    serie.entity_type = form.entity_type.data
    serie.company = company
    serie.prefix_template = form.prefix_template.data
    serie.is_active = bool(form.is_active.data)
    serie.is_default = bool(form.is_default.data)

    _update_series_sequence(serie, form)

    database.session.commit()
    return redirect(url_for(CONTABILIDAD_NAMING_SERIES_LIST))


@contabilidad.route("/naming-series/<series_id>/delete", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "eliminar")
@verifica_acceso("accounting")
def naming_series_delete(series_id: str):
    """Eliminar una serie de numeracion si no ha sido utilizada."""
    from cacao_accounting.database import GeneratedIdentifierLog, NamingSeries, SeriesSequenceMap

    serie = database.session.get(NamingSeries, series_id)
    if serie is None:
        return redirect(url_for(CONTABILIDAD_NAMING_SERIES_LIST))
    _enforce_series_write_scope(serie.company, "eliminar")

    has_history = (
        database.session.execute(
            database.select(GeneratedIdentifierLog)
            .join(SeriesSequenceMap, GeneratedIdentifierLog.sequence_id == SeriesSequenceMap.sequence_id)
            .filter(SeriesSequenceMap.naming_series_id == series_id)
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )
    if not has_history:
        database.session.delete(serie)
        database.session.commit()

    return redirect(url_for(CONTABILIDAD_NAMING_SERIES_LIST))


@contabilidad.route("/naming-series/<series_id>/toggle-active", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def naming_series_toggle_active(series_id: str):
    """Activa o desactiva una serie de numeracion."""
    from cacao_accounting.database import GeneratedIdentifierLog, NamingSeries, SeriesSequenceMap

    serie = database.session.get(NamingSeries, series_id)
    if not serie:
        return redirect(url_for(CONTABILIDAD_NAMING_SERIES_LIST))
    _enforce_series_write_scope(serie.company, "editar")

    if serie.is_active:
        # Comprobar si la serie ya genero identificadores (no se puede eliminar, solo desactivar)
        series_has_generated_identifiers = (
            database.session.execute(
                database.select(GeneratedIdentifierLog)
                .join(SeriesSequenceMap, GeneratedIdentifierLog.sequence_id == SeriesSequenceMap.sequence_id)
                .filter(SeriesSequenceMap.naming_series_id == series_id)
                .limit(1)
            ).scalar_one_or_none()
            is not None
        )
        # Serie utilizada — solo marcarla inactiva, nunca eliminar aunque no haya generado documentos
        _ = series_has_generated_identifiers
        serie.is_active = False
        if serie.is_default:
            serie.is_default = False
    else:
        serie.is_active = True

    database.session.commit()
    return redirect(url_for(CONTABILIDAD_NAMING_SERIES_LIST))


@contabilidad.route("/external-counter/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def external_counter_list():
    """Lista de contadores externos."""
    from cacao_accounting.database import ExternalCounter

    company_filter = request.args.get("company", type=str)

    query = _accounting_company_scope(database.select(ExternalCounter), ExternalCounter.company)
    if company_filter:
        exige_acceso_compania("accounting", company_filter)
        query = query.where(ExternalCounter.company == company_filter)

    consulta = database.paginate(
        query.order_by(ExternalCounter.company, ExternalCounter.name),
        page=request.args.get("page", default=1, type=int),
        max_per_page=20,
        count=True,
    )

    from cacao_accounting.database import Entity

    entidades = database.session.execute(_accounting_company_scope(database.select(Entity), Entity.code)).scalars().all()

    return render_template(
        "contabilidad/external_counter_lista.html",
        consulta=consulta,
        entidades=entidades,
        company_filter=company_filter,
        titulo=_("Contadores Externos") + " - " + APPNAME,
    )


@contabilidad.route("/external-counter/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "crear")
@verifica_acceso("accounting")
def external_counter_new():
    """Nuevo contador externo."""
    from cacao_accounting.contabilidad.forms import FormularioExternalCounter
    from cacao_accounting.database import ExternalCounter, NamingSeries, SeriesExternalCounterMap

    form = FormularioExternalCounter()
    form.company.choices = _accounting_entity_choices("crear")

    series_list = (
        database.session.execute(
            _accounting_config_scope(database.select(NamingSeries), NamingSeries.company, "crear")
            .where(NamingSeries.is_active.is_(True))
            .order_by(NamingSeries.name)
        )
        .scalars()
        .all()
    )
    form.naming_series_id.choices = [("", "— Sin asociar —")] + [(s.id, f"{s.name} ({s.entity_type})") for s in series_list]

    if form.validate_on_submit():
        exige_acceso_compania("accounting", form.company.data, "crear")
        naming_series_id = form.naming_series_id.data or None
        _enforce_counter_series_scope(naming_series_id, form.company.data)
        nuevo = ExternalCounter(
            company=form.company.data,
            name=form.name.data,
            counter_type=form.counter_type.data,
            prefix=form.prefix.data or None,
            last_used=form.last_used.data or 0,
            padding=form.padding.data or 5,
            is_active=bool(form.is_active.data),
            description=form.description.data or None,
            naming_series_id=naming_series_id,
        )
        database.session.add(nuevo)
        database.session.flush()
        if naming_series_id:
            database.session.add(
                SeriesExternalCounterMap(
                    naming_series_id=naming_series_id,
                    external_counter_id=nuevo.id,
                    priority=0,
                    condition_json=None,
                )
            )
        database.session.commit()
        return redirect(url_for(CONTABILIDAD_EXTERNAL_COUNTER_LIST))

    return render_template(
        "contabilidad/external_counter_nuevo.html",
        form=form,
        titulo=_("Nuevo Contador Externo") + " - " + APPNAME,
    )


@contabilidad.route("/external-counter/<counter_id>/adjust", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def external_counter_adjust(counter_id: str):
    """Ajusta el ultimo numero usado de un contador externo con auditoria obligatoria."""
    from flask_login import current_user

    from cacao_accounting.contabilidad.forms import FormularioAjusteContadorExterno
    from cacao_accounting.database import ExternalCounter
    from cacao_accounting.document_identifiers import IdentifierConfigurationError, adjust_external_counter

    counter = database.session.get(ExternalCounter, counter_id)
    if not counter:
        return redirect(url_for(CONTABILIDAD_EXTERNAL_COUNTER_LIST))
    _enforce_accounting_config_company(counter.company, "editar")

    form = FormularioAjusteContadorExterno()

    if form.validate_on_submit():
        try:
            adjust_external_counter(
                external_counter_id=counter_id,
                new_last_used=form.new_last_used.data,
                reason=form.reason.data,
                changed_by=current_user.id if current_user.is_authenticated else None,
            )
            database.session.commit()
            flash(_("Contador externo ajustado correctamente."), "success")
        except IdentifierConfigurationError as exc:
            from cacao_accounting.logs import log

            log.warning(f"Error al ajustar contador externo {counter_id}: {exc}")
            flash_error(exc)
        return redirect(url_for(CONTABILIDAD_EXTERNAL_COUNTER_LIST))

    return render_template(
        "contabilidad/external_counter_ajuste.html",
        form=form,
        counter=counter,
        titulo=_("Ajustar Contador Externo") + " - " + APPNAME,
    )


@contabilidad.route("/external-counter/<counter_id>/audit-log")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def external_counter_audit_log(counter_id: str):
    """Bitacora de auditoria de un contador externo."""
    from cacao_accounting.database import ExternalCounter, ExternalCounterAuditLog

    counter = database.session.get(ExternalCounter, counter_id)
    if not counter:
        return redirect(url_for(CONTABILIDAD_EXTERNAL_COUNTER_LIST))
    _enforce_accounting_config_company(counter.company, "consultar")

    registros = (
        database.session.execute(
            database.select(ExternalCounterAuditLog)
            .filter_by(external_counter_id=counter_id)
            .order_by(ExternalCounterAuditLog.changed_at.desc())
        )
        .scalars()
        .all()
    )

    return render_template(
        "contabilidad/external_counter_auditoria.html",
        counter=counter,
        registros=registros,
        titulo=_("Auditoria de Contador Externo") + " - " + APPNAME,
    )


@contabilidad.route("/external-counter/<counter_id>/toggle-active", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def external_counter_toggle_active(counter_id: str):
    """Activa o desactiva un contador externo."""
    from cacao_accounting.database import ExternalCounter

    counter = database.session.get(ExternalCounter, counter_id)
    if counter:
        _enforce_accounting_config_company(counter.company, "editar")
        counter.is_active = not counter.is_active
        database.session.commit()
    return redirect(url_for(CONTABILIDAD_EXTERNAL_COUNTER_LIST))


@contabilidad.route("/external-counter/<counter_id>/edit", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "editar")
@verifica_acceso("accounting")
def external_counter_edit(counter_id: str):
    """Edita los datos de un contador externo."""
    from cacao_accounting.contabilidad.forms import FormularioExternalCounter
    from cacao_accounting.database import ExternalCounter, NamingSeries

    counter = database.session.get(ExternalCounter, counter_id)
    if not counter:
        return redirect(url_for(CONTABILIDAD_EXTERNAL_COUNTER_LIST))
    _enforce_accounting_config_company(counter.company, "editar")

    form = FormularioExternalCounter(obj=counter)
    form.company.choices = _accounting_entity_choices("editar")

    series_list = (
        database.session.execute(
            _accounting_config_scope(database.select(NamingSeries), NamingSeries.company, "editar")
            .where(NamingSeries.is_active.is_(True))
            .order_by(NamingSeries.name)
        )
        .scalars()
        .all()
    )
    form.naming_series_id.choices = [("", "— Sin asociar —")] + [(s.id, f"{s.name} ({s.entity_type})") for s in series_list]

    if form.validate_on_submit():
        exige_acceso_compania("accounting", form.company.data, "editar")
        _enforce_counter_series_scope(form.naming_series_id.data or None, form.company.data)
        _update_counter_from_form(counter, form)
        _sync_counter_naming_series_map(counter, form.naming_series_id.data or None)
        database.session.commit()
        return redirect(url_for(CONTABILIDAD_EXTERNAL_COUNTER_LIST))

    return render_template(
        "contabilidad/external_counter_nuevo.html",
        form=form,
        counter=counter,
        titulo=_("Editar Contador Externo") + " - " + APPNAME,
        modo_edicion=True,
    )


@contabilidad.route("/fiscal_year_closing/list")
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def fiscal_year_closing_list():
    """Listado de comprobantes de cierre de año fiscal."""
    from cacao_accounting.database import ComprobanteContable, Entity

    company_filter = request.args.get("company", type=str)
    # #1315: las filas son los comprobantes de cierre, no los años fiscales.
    query = _accounting_company_scope(database.select(ComprobanteContable), ComprobanteContable.entity)
    query = query.filter(ComprobanteContable.is_fiscal_year_closing.is_(True))
    if company_filter:
        exige_acceso_compania("accounting", company_filter)
        query = query.filter_by(entity=company_filter)

    consulta = database.paginate(
        query.order_by(ComprobanteContable.date.desc()),
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )

    entidades = database.session.execute(_accounting_company_scope(database.select(Entity), Entity.code)).scalars().all()

    return render_template(
        "contabilidad/fiscal_year_closing_lista.html",
        titulo=_("Cierres de Año Fiscal") + " - " + APPNAME,
        consulta=consulta,
        entidades=entidades,
        company_filter=company_filter,
        statusweb=STATUS,
    )


@contabilidad.route("/fiscal_year_closing/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def fiscal_year_closing_new():
    """Formulario para ejecutar un nuevo cierre de año fiscal."""
    if current_user.classification != "admin":
        flash(_("Solo el administrador del sistema puede ejecutar el cierre de año fiscal."), "danger")
        return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_CLOSING_LIST))

    from cacao_accounting.database import Entity, FiscalYear
    from cacao_accounting.contabilidad.fiscal_year_closing import (
        FiscalYearClosingError,
        create_fiscal_year_closing_voucher,
    )

    entidades = database.session.execute(database.select(Entity)).scalars().all()

    if request.method == "POST":
        company = request.form.get("company")
        fiscal_year_id = request.form.get("fiscal_year_id")
        exige_acceso_compania("accounting", company, "autorizar")
        try:
            journal = create_fiscal_year_closing_voucher(company, fiscal_year_id, user_id=str(current_user.id))
            if journal.status == "submitted":
                flash(_("Cierre de año fiscal ejecutado correctamente."), "success")
            else:
                from cacao_accounting.database import ApprovalRequest

                has_pending_request = database.session.execute(
                    database.select(ApprovalRequest.id).where(
                        ApprovalRequest.document_type == "journal_entry",
                        ApprovalRequest.document_id == journal.id,
                        ApprovalRequest.status == PENDING_APPROVAL,
                    )
                ).first()
                if has_pending_request:
                    flash(_("Comprobante contable enviado para aprobación (Pendiente de Aprobación)."), "info")
                else:
                    flash(
                        _("No existe una regla de aprobación que cubra este monto. El documento permanece en borrador."),
                        "warning",
                    )
            return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_CLOSING_LIST))
        except FiscalYearClosingError as exc:
            flash_error(exc)

    # Obtener años fiscales cerrados administrativamente pero no financieramente
    fiscal_years = (
        database.session.execute(database.select(FiscalYear).filter_by(is_closed=True, financial_closed=False)).scalars().all()
    )

    return render_template(
        "contabilidad/fiscal_year_closing_nuevo.html",
        titulo=_("Nuevo Cierre de Año Fiscal") + " - " + APPNAME,
        entidades=entidades,
        fiscal_years=fiscal_years,
    )


@contabilidad.route("/fiscal_year_closing/reverse/<fy_id>", methods=["POST"])
@login_required
@modulo_activo("accounting")
@verifica_acceso("accounting")
def fiscal_year_closing_reverse(fy_id):
    """Revierte un cierre de año fiscal."""
    if current_user.classification != "admin":
        flash(_("Solo el administrador del sistema puede revertir el cierre de año fiscal."), "danger")
        return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_CLOSING_LIST))

    from cacao_accounting.contabilidad.fiscal_year_closing import (
        FiscalYearClosingError,
        reverse_fiscal_year_closing,
    )
    from cacao_accounting.database import FiscalYear

    try:
        fiscal_year = database.session.get(FiscalYear, fy_id)
        if not fiscal_year:
            raise FiscalYearClosingError(_("Año fiscal no encontrado."))
        exige_acceso_compania("accounting", fiscal_year.entity, "autorizar")
        reverse_fiscal_year_closing(fy_id, user_id=str(current_user.id))
        flash(_("Cierre de año fiscal revertido correctamente."), "success")
    except FiscalYearClosingError as exc:
        flash_error(exc)

    return redirect(url_for(CONTABILIDAD_FISCAL_YEAR_CLOSING_LIST))


@contabilidad.route("/cash-flow-config", methods=["GET", "POST"], defaults={"company": None})
@contabilidad.route("/cash-flow-config/<company>", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "configurar")
@verifica_acceso("accounting")
def cash_flow_config(company):
    """Vista dedicada de clasificación NIC 7 de cuentas para el EFE.

    Cada cuenta activa no agrupadora puede mapearse explícitamente a
    Operación, Inversión, Financiamiento o Efectivo. La sugerencia mostrada
    es solo visual: el mapeo únicamente se crea al guardar el formulario.
    """
    from cacao_accounting.reportes.cash_flow import (
        SECTION_LABELS,
        VALID_SECTIONS,
        get_cash_flow_config_overview,
        save_cash_flow_mappings,
    )
    from cacao_accounting.database import Entity

    companies = database.session.execute(database.select(Entity).order_by(Entity.code)).scalars().all()
    selected_company = company or request.form.get("company") or (companies[0].code if companies else None)
    if not selected_company:
        return render_template(
            "contabilidad_cash_flow_config.html",
            titulo=_("Contabilidad | Clasificación EFE") + " - " + APPNAME,
            companies=[],
            selected_company=None,
            overview=None,
            section_labels=SECTION_LABELS,
            valid_sections=list(VALID_SECTIONS),
        )

    action = "editar" if request.method == "POST" else "consultar"
    exige_acceso_compania("accounting", selected_company, action)

    if request.method == "POST":
        account_ids = request.form.getlist("account_ids")
        if not account_ids:
            flash(_("No se recibieron cuentas para actualizar la clasificación."), "danger")
            return redirect(url_for(CONTABILIDAD_CASH_FLOW_CONFIG, company=selected_company))
        expected_ids = {str(row["id"]) for row in get_cash_flow_config_overview(selected_company)["rows"]}
        if set(account_ids) != expected_ids:
            flash(_("La clasificación debe enviarse completa para evitar borrados accidentales."), "danger")
            return redirect(url_for(CONTABILIDAD_CASH_FLOW_CONFIG, company=selected_company))
        if any(request.form.get(f"section_{account_id}") is None for account_id in account_ids):
            # Un formulario que enumera las cuentas pero omite su sección no es
            # una edición explícita: tratarlo como borrado permitiría destruir
            # el mapeo NIC-7 con un payload incompleto (#1789).
            flash(_("Cada cuenta debe incluir su sección de flujo de efectivo."), "danger")
            return redirect(url_for(CONTABILIDAD_CASH_FLOW_CONFIG, company=selected_company))
        overrides = {account_id: request.form.get(f"section_{account_id}") for account_id in account_ids}
        try:
            save_cash_flow_mappings(selected_company, overrides)
            database.session.commit()
            flash(_("Clasificación del flujo de efectivo guardada correctamente."), "success")
        except ValueError as exc:
            database.session.rollback()
            flash(str(exc), "danger")
        return redirect(url_for(CONTABILIDAD_CASH_FLOW_CONFIG, company=selected_company))

    return render_template(
        "contabilidad_cash_flow_config.html",
        titulo=_("Contabilidad | Clasificación EFE") + " - " + APPNAME,
        companies=companies,
        selected_company=selected_company,
        overview=get_cash_flow_config_overview(selected_company),
        section_labels=SECTION_LABELS,
        valid_sections=list(VALID_SECTIONS),
    )


def _open_item_settlement_source_module(raw_value: str | None) -> str:
    """Validate a requested entry point without treating it as permission."""
    from cacao_accounting.contabilidad.arap_settlement_service import SETTLEMENT_SOURCE_MODULES
    from cacao_accounting.modulos import validar_modulo_activo

    source_module = str(raw_value or "accounting").strip().lower()
    if source_module not in SETTLEMENT_SOURCE_MODULES:
        abort(403)
    if not validar_modulo_activo(source_module):
        abort(404)
    return source_module


def _check_open_item_settlement_access(source_module: str, company: str, action: str) -> None:
    """Apply the entry module's actual company-scoped permission."""
    from cacao_accounting.decorators import exige_acceso_compania

    exige_acceso_compania(source_module, company, action)


def _open_item_settlement_party_type(source_module: str, requested: str | None) -> str | None:
    """Lock Ventas to customers and Compras to suppliers on the server."""
    fixed_type = {"sales": "customer", "purchases": "supplier"}.get(source_module)
    if fixed_type:
        if requested and requested != fixed_type:
            abort(403)
        return fixed_type
    return requested if requested in {"customer", "supplier"} else None


def _open_item_settlement_party(company: str, party_type: str, party_id: str):
    """Require an active company-party membership and the requested party role."""
    from cacao_accounting.database import CompanyParty, Party

    role_column = Party.is_customer if party_type == "customer" else Party.is_supplier
    party = database.session.execute(
        database.select(Party)
        .join(CompanyParty, CompanyParty.party_id == Party.id)
        .where(
            CompanyParty.company == company,
            CompanyParty.party_id == party_id,
            CompanyParty.is_active.is_(True),
            Party.is_active.is_(True),
            role_column.is_(True),
        )
    ).scalar_one_or_none()
    if party is None:
        abort(404)
    return party


def _open_item_settlement_candidates_payload(
    *, company: str, party_type: str, party_id: str, currency: str, at_date: date
) -> dict[str, list[dict[str, object]]]:
    """Format converted candidates into the two accounting-nature lists."""
    from cacao_accounting.contabilidad.arap_allocation import list_settlement_candidates
    from cacao_accounting.database import Accounts
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES, normalize_doctype

    candidates = list_settlement_candidates(
        company=company,
        party_type=party_type,
        party_id=party_id,
        application_currency=currency,
        at_date=at_date,
    )
    account_ids = {str(row.item.account_id) for row in candidates if row.item.account_id}
    accounts = {
        str(account.id): account
        for account in database.session.execute(database.select(Accounts).where(Accounts.id.in_(account_ids))).scalars()
    }
    problem_labels = {
        "missing_open_item": _("No existe una partida abierta identificable."),
        "inconsistent_open_item": _("La partida abierta no coincide con su ledger."),
        "missing_rate": _("Falta una tasa para convertir a la moneda de aplicación."),
        "incomplete_books": _("La apertura no tiene evidencia en todos los libros activos."),
    }
    result: dict[str, list[dict[str, object]]] = {"debit": [], "credit": []}
    for candidate in candidates:
        item = candidate.item
        spec = DOCUMENT_TYPES[normalize_doctype(item.document_type)]
        account = accounts.get(str(item.account_id or ""))
        result[candidate.direction].append(
            {
                "id": str(item.open_item_id or f"{item.document_type}:{item.document_id}:{item.economic_line_id or ''}"),
                "open_item_id": item.open_item_id,
                "document_type": item.document_type,
                "document_type_label": str(spec.label or item.document_type),
                "document_id": item.document_id,
                "document_no": item.document_no or item.document_id,
                "posting_date": item.posting_date.isoformat(),
                "account_code": account.code if account else "",
                "original_currency": item.currency,
                "original_amount": str(candidate.original_amount or 0),
                "outstanding_original": str(item.outstanding),
                "initial_application_amount": str(candidate.original_in_application_currency or ""),
                "outstanding_application_amount": str(candidate.outstanding_in_application_currency or ""),
                "exchange_rate": str(candidate.exchange_rate or ""),
                "application_currency": candidate.application_currency,
                "direction": candidate.direction,
                "problem": problem_labels.get(candidate.problem or "", ""),
                "eligible": candidate.problem is None and item.open_item_id is not None,
            }
        )
    return result


@contabilidad.route("/open-item-settlement", methods=["GET"])
@login_required
def open_item_settlement():
    """Render the shared open-item settlement form for an authorized module."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.company_context import authorized_company_codes
    from cacao_accounting.database import AccountingPeriod, Currency, Entity, Party, CompanyParty
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    source_module = _open_item_settlement_source_module(request.args.get("source_module"))
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre(source_module), usuario=current_user.id)
    if not permissions.consultar:
        abort(403)
    company_codes = authorized_company_codes(source_module)
    companies = list(
        database.session.execute(database.select(Entity).where(Entity.code.in_(company_codes)).order_by(Entity.code)).scalars()
    )
    requested_company = request.args.get("company")
    selected_company = requested_company
    if requested_company not in company_codes:
        selected_company = companies[0].code if companies else None
    selected_party_type = _open_item_settlement_party_type(source_module, request.args.get("party_type")) or "customer"
    if selected_company:
        _check_open_item_settlement_access(source_module, selected_company, "consultar")
    parties = []
    if selected_company and selected_party_type:
        role_column = Party.is_customer if selected_party_type == "customer" else Party.is_supplier
        parties = list(
            database.session.execute(
                database.select(Party)
                .join(CompanyParty, CompanyParty.party_id == Party.id)
                .where(
                    CompanyParty.company == selected_company,
                    CompanyParty.is_active.is_(True),
                    Party.is_active.is_(True),
                    role_column.is_(True),
                )
                .order_by(Party.name, Party.code)
            ).scalars()
        )
    currencies = list(
        database.session.execute(database.select(Currency).where(Currency.active.is_(True)).order_by(Currency.code)).scalars()
    )
    periods = []
    if selected_company:
        periods = list(
            database.session.execute(
                database.select(AccountingPeriod)
                .where(
                    AccountingPeriod.entity == selected_company,
                    AccountingPeriod.enabled.is_(True),
                    AccountingPeriod.is_closed.is_(False),
                )
                .order_by(AccountingPeriod.start)
            ).scalars()
        )
    return render_template(
        "contabilidad/open_item_settlement.html",
        titulo=_("Conciliación de partidas abiertas") + " - " + APPNAME,
        source_module=source_module,
        companies=companies,
        selected_company=selected_company,
        selected_party_type=selected_party_type,
        parties=parties,
        currencies=currencies,
        periods=periods,
        today=date.today(),
        settlement=None,
        settlement_items=[],
        settlement_status=None,
        approval_status=None,
        candidates_url=url_for("contabilidad.open_item_settlement_candidates"),
        submit_url=url_for("contabilidad.submit_open_item_settlement"),
        detail_url=url_for(_OPEN_ITEM_SETTLEMENT_DETAIL_ENDPOINT, identifier="__identifier__"),
    )


@contabilidad.route("/open-item-settlement/list", methods=["GET"])
@login_required
def open_item_settlement_list():
    """Lista de conciliaciones de partidas abiertas con filtros y CTA nueva."""
    from sqlalchemy import case, func

    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.company_context import authorized_company_codes
    from cacao_accounting.contabilidad.arap_settlement_service import (
        SETTLEMENT_ITEM_REFERENCE,
        SETTLEMENT_REQUEST_REFERENCE,
        _reconciliation_status,
    )
    from cacao_accounting.database import Entity, Party, Reconciliation, ReconciliationItem
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
    from cacao_accounting.list_filters import apply_list_filters

    source_module = _open_item_settlement_source_module(request.args.get("source_module"))
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre(source_module), usuario=current_user.id)
    if not permissions.consultar:
        abort(403)
    company_codes = authorized_company_codes(source_module)
    companies = list(
        database.session.execute(database.select(Entity).where(Entity.code.in_(company_codes)).order_by(Entity.code)).scalars()
    )
    selected_company = request.args.get("company") or ""
    if selected_company and selected_company not in company_codes:
        abort(403)
    if selected_company:
        _check_open_item_settlement_access(source_module, selected_company, "consultar")

    derived = (
        database.select(
            ReconciliationItem.reconciliation_id.label("rid"),
            func.sum(case((ReconciliationItem.status == "cancelled", 1), else_=0)).label("n_cancel"),
            func.sum(case((ReconciliationItem.status == "reconciled", 1), else_=0)).label("n_reconciled"),
        )
        .where(ReconciliationItem.reference_type.in_((SETTLEMENT_REQUEST_REFERENCE, SETTLEMENT_ITEM_REFERENCE)))
        .group_by(ReconciliationItem.reconciliation_id)
        .subquery()
    )
    derived_status = case(
        (derived.c.n_cancel > 0, "cancelled"),
        (derived.c.n_reconciled > 0, "reconciled"),
        else_="draft",
    )
    query = (
        database.select(Reconciliation)
        .join(derived, derived.c.rid == Reconciliation.id)
        .join(
            ReconciliationItem,
            (ReconciliationItem.reconciliation_id == Reconciliation.id)
            & (ReconciliationItem.reference_type == SETTLEMENT_REQUEST_REFERENCE),
        )
        .where(
            Reconciliation.recon_type.in_(("AR", "AP")),
            Reconciliation.company.in_(company_codes),
            ~database.select(ReconciliationItem.id)
            .where(
                ReconciliationItem.reconciliation_id == Reconciliation.id,
                ReconciliationItem.reference_type == "payment_unapplication_request",
            )
            .correlate(Reconciliation)
            .exists(),
        )
    )
    if source_module in {"sales", "purchases"}:
        query = query.where(Reconciliation.recon_type == ("AR" if source_module == "sales" else "AP"))
    if selected_company:
        query = query.where(Reconciliation.company == selected_company)
    party_id = request.args.get("party_id") or ""
    if party_id:
        query = query.where(Reconciliation.party_id == party_id)
    estado_filtro = request.args.get("estado") or ""
    if estado_filtro in {"draft", "reconciled", "cancelled"}:
        query = query.where(derived_status == estado_filtro)
    query = apply_list_filters(
        query.order_by(Reconciliation.recon_date.desc(), Reconciliation.id.desc()),
        Reconciliation,
        (Reconciliation.document_no, Reconciliation.id),
        include_status=False,
    )
    consulta = database.paginate(
        query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    page_ids = [str(row.id) for row in consulta.items] if consulta.items else []
    markers = {}
    if page_ids:
        for item in database.session.execute(
            database.select(ReconciliationItem).where(
                ReconciliationItem.reconciliation_id.in_(page_ids),
                ReconciliationItem.reference_type == SETTLEMENT_REQUEST_REFERENCE,
            )
        ).scalars():
            markers[str(item.reconciliation_id)] = item
    parties = {}
    party_ids = {str(row.party_id) for row in consulta.items or [] if row.party_id}
    if party_ids:
        party_rows = {
            str(party.id): party
            for party in database.session.execute(database.select(Party).where(Party.id.in_(party_ids))).scalars()
        }
        parties = party_rows
    party_choices = sorted(
        ((str(party.id), f"{party.code} · {party.name}") for party in parties.values()),
        key=lambda row: row[1],
    )
    selected_party_id = party_id
    return render_template(
        "contabilidad/open_item_settlement_list.html",
        titulo=_("Conciliaciones de partidas abiertas") + " - " + APPNAME,
        source_module=source_module,
        companies=companies,
        selected_company=selected_company,
        consulta=consulta,
        markers=markers,
        parties=parties,
        party_choices=party_choices,
        selected_party_id=selected_party_id,
        estado_filtro=estado_filtro,
        settlement_status=_reconciliation_status,
        page_heading=_("Conciliaciones de partidas abiertas"),
        new_url=url_for("contabilidad.open_item_settlement", source_module=source_module),
        detail_url=url_for(_OPEN_ITEM_SETTLEMENT_DETAIL_ENDPOINT, identifier="__identifier__"),
    )


@contabilidad.route("/payment-unapplication", methods=["GET", "POST"])
@login_required
def payment_unapplication():
    """Show and reverse invoice allocations under AR/AP company permissions."""
    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.company_context import authorized_company_codes
    from cacao_accounting.contabilidad.arap_settlement_service import post_open_item_settlement
    from cacao_accounting.contabilidad.payment_unapplication_service import prepare_payment_unapplication
    from cacao_accounting.contabilidad.settlement_pair_unapplication import list_settlement_payment_pairs
    from cacao_accounting.database import DocumentRelation, Entity, Party, PaymentEntry, PaymentReference
    from cacao_accounting.document_identifiers import parse_posting_date

    source = _open_item_settlement_source_module(request.values.get("source_module"))
    if source not in {"sales", "purchases"}:
        abort(403)
    party_type = "customer" if source == "sales" else "supplier"
    authorized = authorized_company_codes(source)
    company = str(request.values.get("company") or (authorized[0] if authorized else ""))
    _check_open_item_settlement_access(source, company, "anular" if request.method == "POST" else "consultar")
    if request.method == "POST":
        try:
            reconciliation = prepare_payment_unapplication(
                str(request.form.get("reference_id") or ""),
                company=company,
                party_type=party_type,
                effective_date=parse_posting_date(request.form.get("effective_date")),
                actor_id=str(current_user.id),
                reason=str(request.form.get("reason") or ""),
                source_module=source,
                kind=str(request.form.get("kind") or "reference"),
            )
            handled = ApprovalEngine.handle_submission(reconciliation, current_user, label=_("Desaplicación"))
            if not handled:
                post_open_item_settlement(str(reconciliation.id), actor_id=str(current_user.id))
                database.session.commit()
                flash(_("Pago desaplicado de la factura."), "success")
        except (ValueError, SQLAlchemyError) as exc:
            database.session.rollback()
            flash_error(exc)
        return redirect(url_for("contabilidad.payment_unapplication", source_module=source, company=company))

    query = (
        database.select(PaymentReference)
        .join(PaymentEntry, PaymentEntry.id == PaymentReference.payment_id)
        .join(DocumentRelation, DocumentRelation.target_item_id == PaymentReference.id)
        .where(
            PaymentEntry.company == company,
            PaymentEntry.party_type == party_type,
            PaymentEntry.docstatus == 1,
            DocumentRelation.status == "active",
            DocumentRelation.target_type == "payment_entry",
            DocumentRelation.target_id == PaymentEntry.id,
            DocumentRelation.source_type == ("sales_invoice" if source == "sales" else "purchase_invoice"),
            DocumentRelation.source_id == PaymentReference.reference_id,
            or_(PaymentReference.company.is_(None), PaymentReference.company == company),
            or_(DocumentRelation.company.is_(None), DocumentRelation.company == company),
        )
        .order_by(PaymentReference.allocation_date.desc(), PaymentReference.id.desc())
    )
    page = database.paginate(query, page=request.args.get("page", default=1, type=int), per_page=20, max_per_page=20)
    payments = {
        str(row.id): row
        for row in database.session.execute(
            database.select(PaymentEntry).where(PaymentEntry.id.in_([ref.payment_id for ref in page.items]))
        ).scalars()
    }
    parties = {
        str(row.id): row
        for row in database.session.execute(
            database.select(Party).where(Party.id.in_([row.party_id for row in payments.values()]))
        ).scalars()
    }
    companies = database.session.execute(
        database.select(Entity).where(Entity.code.in_(authorized)).order_by(Entity.code)
    ).scalars()
    pair_page, pair_rows = list_settlement_payment_pairs(
        company, party_type, request.args.get("pair_page", default=1, type=int)
    )
    return render_template(
        "contabilidad/payment_unapplication.html",
        source_module=source,
        company=company,
        companies=companies,
        page=page,
        payments=payments,
        parties=parties,
        pair_page=pair_page,
        pair_rows=pair_rows,
    )


@contabilidad.route("/open-item-settlement/candidates", methods=["POST"])
@login_required
def open_item_settlement_candidates():
    """Return authorized candidate rows without changing balances."""
    from cacao_accounting.database import Currency
    from cacao_accounting.document_identifiers import IdentifierConfigurationError, parse_posting_date

    payload = request.get_json(silent=True) or request.form
    source_module = _open_item_settlement_source_module(payload.get("source_module"))
    company = str(payload.get("company") or "")
    _check_open_item_settlement_access(source_module, company, "consultar")
    party_type = _open_item_settlement_party_type(source_module, str(payload.get("party_type") or ""))
    if not party_type:
        abort(400, description=_("Seleccione el tipo de tercero."))
    party = _open_item_settlement_party(company, party_type, str(payload.get("party_id") or ""))
    currency = str(payload.get("application_currency") or "")
    if not database.session.execute(
        database.select(Currency.id).where(Currency.code == currency, Currency.active.is_(True))
    ).scalar_one_or_none():
        abort(400, description=_("Seleccione una moneda de aplicación válida."))
    try:
        at_date = parse_posting_date(payload.get("posting_date"))
    except (TypeError, ValueError, IdentifierConfigurationError) as exc:
        abort(400, description=str(exc))
    rows = _open_item_settlement_candidates_payload(
        company=company,
        party_type=party_type,
        party_id=str(party.id),
        currency=currency,
        at_date=at_date,
    )
    return jsonify(rows=rows)


@contabilidad.route("/open-item-settlement/submit", methods=["POST"])
@login_required
def submit_open_item_settlement():
    """Create or replay one request, then post or enter the approval workflow."""
    from cacao_accounting.contabilidad.arap_settlement_service import (
        OpenItemSettlementError,
        prepare_open_item_settlement,
    )
    from cacao_accounting.document_identifiers import IdentifierConfigurationError

    payload = request.get_json(silent=True) or request.form
    source_module, company, party_type, currency, party, approval_enabled = _open_item_settlement_submit_context(payload)
    try:
        at_date, period_id, selections = _open_item_settlement_submit_selection(payload, company)
        reconciliation, _created = prepare_open_item_settlement(
            company=company,
            party_type=party_type,
            party_id=str(party.id),
            application_currency=currency,
            at_date=at_date,
            period_id=period_id,
            selections=selections,
            application_key=str(payload.get("application_key") or ""),
            source_module=source_module,
            actor_id=str(current_user.id),
        )
        return _open_item_settlement_submit_result(reconciliation, source_module, approval_enabled)
    except (OpenItemSettlementError, InvalidOperation, IdentifierConfigurationError, ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        return jsonify(error=str(exc)), 409


def _open_item_settlement_submit_context(payload):
    """Validate module, party, currency, and company-scoped permissions."""
    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.database import Currency

    source_module = _open_item_settlement_source_module(payload.get("source_module"))
    company = str(payload.get("company") or "")
    party_type = _open_item_settlement_party_type(source_module, str(payload.get("party_type") or ""))
    if not party_type:
        abort(400, description=_("Seleccione el tipo de tercero."))
    approval_enabled = ApprovalEngine.is_enabled(company)
    _check_open_item_settlement_access(source_module, company, "crear" if approval_enabled else "autorizar")
    currency = str(payload.get("application_currency") or "")
    currency_id = database.session.execute(
        database.select(Currency.id).where(Currency.code == currency, Currency.active.is_(True))
    ).scalar_one_or_none()
    if not currency_id:
        abort(400, description=_("Seleccione una moneda de aplicación válida."))
    party = _open_item_settlement_party(company, party_type, str(payload.get("party_id") or ""))
    return source_module, company, party_type, currency, party, approval_enabled


def _open_item_settlement_submit_selection(payload, company):
    """Parse the settlement date and selected open-item amounts.

    El período contable se infiere de la fecha de contabilización.
    """
    import json

    from cacao_accounting.contabilidad.arap_allocation import SettlementSelection
    from cacao_accounting.contabilidad.arap_settlement_service import OpenItemSettlementError
    from cacao_accounting.document_identifiers import parse_posting_date, resolve_accounting_period

    at_date = parse_posting_date(payload.get("posting_date"))
    resolved_period = resolve_accounting_period(company, at_date)
    raw_selections = payload.get("selections") or []
    try:
        if isinstance(raw_selections, str):
            raw_selections = json.loads(raw_selections)
        selections = tuple(
            SettlementSelection(str(row["open_item_id"]), Decimal(str(row["amount"])))
            for row in raw_selections
            if isinstance(row, dict)
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise OpenItemSettlementError(_("La selección de partidas no es válida.")) from exc
    if len(selections) != len(raw_selections):
        raise OpenItemSettlementError(_("La selección de partidas no es válida."))
    return at_date, str(resolved_period.id), selections


def _open_item_settlement_submit_result(reconciliation, source_module: str, approval_enabled: bool):
    """Apply approval or direct posting and return the shared detail location."""
    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.contabilidad.arap_settlement_service import (
        OpenItemSettlementError,
        _reconciliation_status,
        post_open_item_settlement,
    )
    from cacao_accounting.database import ApprovalRequest

    status = _reconciliation_status(str(reconciliation.id))
    if status == "cancelled":
        raise OpenItemSettlementError(_("La conciliación de esta clave ya fue revertida."))
    if status != "reconciled" and approval_enabled:
        handled = ApprovalEngine.handle_submission(reconciliation, current_user, label=_("Conciliación"))
        if handled:
            database.session.flush()
            approval = database.session.execute(
                database.select(ApprovalRequest)
                .where(
                    ApprovalRequest.document_type == "arap_settlement",
                    ApprovalRequest.document_id == reconciliation.id,
                )
                .order_by(ApprovalRequest.created_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            status = _reconciliation_status(str(reconciliation.id))
            result_status = "pending_approval" if approval and approval.status == "Pending Approval" else status
            return _open_item_settlement_response(reconciliation, source_module, result_status)
    if status != "reconciled":
        post_open_item_settlement(str(reconciliation.id), actor_id=str(current_user.id))
        status = _reconciliation_status(str(reconciliation.id))
    database.session.commit()
    return _open_item_settlement_response(reconciliation, source_module, status)


_OPEN_ITEM_SETTLEMENT_DETAIL_ENDPOINT = "contabilidad.open_item_settlement_detail"


def _open_item_settlement_response(reconciliation, source_module: str, status: str):
    """Return the settlement identifier, state, and authorized detail URL."""
    return jsonify(
        reconciliation_id=reconciliation.id,
        status=status,
        detail_url=url_for(
            _OPEN_ITEM_SETTLEMENT_DETAIL_ENDPOINT,
            identifier=reconciliation.id,
            source_module=source_module,
        ),
    )


def _open_item_source_no(document_type: str, document_id: str) -> str:
    """Identificador legible (document_no) de un documento participante."""
    from cacao_accounting.database import PaymentEntry, PurchaseInvoice, SalesInvoice
    from cacao_accounting.document_flow.registry import normalize_doctype

    model = {"payment_entry": PaymentEntry, "sales_invoice": SalesInvoice, "purchase_invoice": PurchaseInvoice}.get(
        normalize_doctype(document_type)
    )
    if model is None or not document_id:
        return ""
    return str(
        database.session.execute(database.select(model.document_no).where(model.id == document_id)).scalar_one_or_none() or ""
    )


def _open_item_settlement_detail_row(item: Any, source_currencies: dict[str, str]) -> dict[str, Any]:
    """Formatea una fila persistida de conciliación para el detalle."""
    from cacao_accounting.contabilidad.arap_settlement_service import SETTLEMENT_PAIR_REFERENCE
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES, normalize_doctype

    if item.reference_type == SETTLEMENT_PAIR_REFERENCE:
        return {
            "kind": "pair",
            "debit_id": item.source_id,
            "credit_id": item.target_id,
            "amount": str(item.amount),
            "currency": item.currency,
        }
    spec = DOCUMENT_TYPES.get(normalize_doctype(str(item.source_type or "")))
    link = ""
    if spec is not None and spec.detail_endpoint:
        try:
            link = url_for(spec.detail_endpoint, **{spec.detail_arg: str(item.source_id)})
        except Exception:  # noqa: BLE001 - el enlace es cosmético
            link = ""
    return {
        "kind": "selection",
        "document_type": str(spec.label) if spec and spec.label else str(item.source_type),
        "document_id": item.source_id,
        "document_no": _open_item_source_no(str(item.source_type or ""), str(item.source_id or "")),
        "link": link,
        "amount": str(item.amount),
        "allocated_amount": str(item.allocated_amount),
        "original_currency": source_currencies.get(str(item.reference_id), ""),
        "currency": item.currency,
        "status": item.status,
    }


@contabilidad.route("/open-item-settlement/<identifier>", methods=["GET"])
@login_required
def open_item_settlement_detail(identifier: str):
    """Show persisted pair evidence and the authorized reversal action."""
    from cacao_accounting.approval_engine import ApprovalRequest
    from cacao_accounting.contabilidad.arap_settlement_service import (
        SETTLEMENT_ITEM_REFERENCE,
        SETTLEMENT_PAIR_REFERENCE,
        SETTLEMENT_REQUEST_REFERENCE,
        _reconciliation_status,
    )
    from cacao_accounting.database import ARAPOpenItem, Reconciliation, ReconciliationItem

    source_module = _open_item_settlement_source_module(request.args.get("source_module"))
    reconciliation = database.session.get(Reconciliation, identifier)
    if reconciliation is None or reconciliation.recon_type not in {"AR", "AP"}:
        abort(404)
    _check_open_item_settlement_access(source_module, str(reconciliation.company), "consultar")
    _open_item_settlement_party_type(source_module, "customer" if reconciliation.recon_type == "AR" else "supplier")
    items = list(
        database.session.execute(
            database.select(ReconciliationItem)
            .where(
                ReconciliationItem.reconciliation_id == identifier,
                ReconciliationItem.reference_type.in_((SETTLEMENT_ITEM_REFERENCE, SETTLEMENT_PAIR_REFERENCE)),
            )
            .order_by(ReconciliationItem.reference_type, ReconciliationItem.id)
        ).scalars()
    )
    selected_item_ids = [str(item.reference_id) for item in items if item.reference_type == SETTLEMENT_ITEM_REFERENCE]
    source_currencies = {
        str(item.id): str(item.currency)
        for item in database.session.execute(
            database.select(ARAPOpenItem).where(ARAPOpenItem.id.in_(selected_item_ids))
        ).scalars()
    }
    rows = [_open_item_settlement_detail_row(item, source_currencies) for item in items]
    marker = database.session.execute(
        database.select(ReconciliationItem).where(
            ReconciliationItem.reconciliation_id == identifier,
            ReconciliationItem.reference_type == SETTLEMENT_REQUEST_REFERENCE,
        )
    ).scalar_one_or_none()
    if marker is None:
        abort(403)
    approval = database.session.execute(
        database.select(ApprovalRequest)
        .where(ApprovalRequest.document_type == "arap_settlement", ApprovalRequest.document_id == identifier)
        .order_by(ApprovalRequest.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    status = _reconciliation_status(identifier)
    return render_template(
        "contabilidad/open_item_settlement.html",
        titulo=_("Conciliación de partidas abiertas") + " - " + APPNAME,
        source_module=source_module,
        companies=[],
        selected_company=reconciliation.company,
        selected_party_type="customer" if reconciliation.recon_type == "AR" else "supplier",
        parties=[],
        currencies=[],
        periods=[],
        settlement=reconciliation,
        settlement_items=rows,
        settlement_status=status,
        settlement_status_label={
            "draft": _("Borrador"),
            "reconciled": _("Conciliada"),
            "cancelled": _("Revertida"),
        }.get(status, _("Borrador")),
        approval_status=approval.status if approval else None,
        candidates_url="",
        submit_url="",
        detail_url="",
        marker=marker,
    )


@contabilidad.route("/open-item-settlement/<identifier>/cancel", methods=["POST"])
@login_required
def cancel_open_item_settlement_route(identifier: str):
    """Request approval or append a reversal for one posted settlement."""
    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.contabilidad.arap_settlement_service import OpenItemSettlementError, cancel_open_item_settlement
    from cacao_accounting.database import Reconciliation, ReconciliationItem
    from cacao_accounting.document_identifiers import IdentifierConfigurationError, parse_posting_date

    reconciliation = database.session.get(Reconciliation, identifier)
    if reconciliation is None or reconciliation.recon_type not in {"AR", "AP"}:
        abort(404)
    source_module = _open_item_settlement_source_module(request.form.get("source_module"))
    marker = database.session.execute(
        database.select(ReconciliationItem).where(
            ReconciliationItem.reconciliation_id == identifier,
            ReconciliationItem.reference_type == "arap_settlement_request",
        )
    ).scalar_one_or_none()
    if marker is None:
        abort(403)
    _check_open_item_settlement_access(source_module, str(reconciliation.company), "anular")
    _open_item_settlement_party_type(source_module, "customer" if reconciliation.recon_type == "AR" else "supplier")
    reason = (request.form.get("reason") or "").strip()
    try:
        cancellation_date = parse_posting_date(request.form.get("cancellation_date") or reconciliation.recon_date.isoformat())
        if ApprovalEngine.is_enabled(str(reconciliation.company)):
            ApprovalEngine.request_cancellation_or_fail(
                reconciliation,
                reason=reason,
                cancellation_date=cancellation_date,
                actor=current_user,
            )
            database.session.commit()
            flash(_("Solicitud de reversión enviada para aprobación."), "info")
        else:
            cancel_open_item_settlement(
                identifier,
                actor_id=str(current_user.id),
                reason=reason,
                cancellation_date=cancellation_date,
            )
            database.session.commit()
            flash(_("Conciliación revertida con contrapartidas append-only."), "warning")
    except (OpenItemSettlementError, InvalidOperation, IdentifierConfigurationError, ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(_OPEN_ITEM_SETTLEMENT_DETAIL_ENDPOINT, identifier=identifier, source_module=source_module))
