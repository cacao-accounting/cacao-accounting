# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Contabilidad."""

from collections.abc import Callable, Sequence

from typing import Any

from datetime import date
import sqlite3


from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError

from cacao_accounting.exceptions import flash_error

from cacao_accounting.audit_trail_service import log_task_event

from flask import Blueprint, flash, redirect, render_template, request

from flask.helpers import url_for

from flask_login import current_user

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
    obtener_lista_entidades_por_id_razonsocial,
)

from cacao_accounting.contabilidad.currency_guard import CurrencyGuard


from cacao_accounting.runtime_mode import force_single_entity


from cacao_accounting.database import (
    Accounts,
    Project,
    RecurringJournalTemplate,
    database,
)

from cacao_accounting.database.helpers import (
    check_hierarchy_cycle,
    get_descendant_ids,
)

from cacao_accounting.decorators import exige_acceso_compania
from cacao_accounting.default_scope import lock_default_scope


from cacao_accounting.i18n import _, _l
from cacao_accounting.database.utc import utcnow

EL_PERIODO_YA_SE_ENCUENTRA_CERRADO = "El periodo ya se encuentra cerrado."

contabilidad = Blueprint("contabilidad", __name__, template_folder="templates")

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

CONTABILIDAD_MONEDA_NO_EXISTE_MESSAGE = "La moneda indicada no existe."

CONTABILIDAD_UNIDADES = "contabilidad.unidades"

CONTABILIDAD_FISCAL_YEAR_CREAR_TEMPLATE = "contabilidad/fiscal_year_crear.html"

CONTABILIDAD_TASA_CAMBIO = "contabilidad.tasa_cambio"

CONTABILIDAD_PERIODO_NO_EXISTE_MESSAGE = _l("Periodo no encontrado.")

CONTABILIDAD_CIERRE_MENSUAL_NO_EXISTE_MESSAGE = _l("Cierre mensual no encontrado.")

ENTIDAD_NO_EXISTE_MSG = "La entidad indicada no existe."

CONTABILIDAD_CUENTAS_ENDPOINT = "contabilidad.cuentas"

REQUIRED_MONTHLY_CLOSE_CHECKS = frozenset(
    {"apply_recurring_journals", "exchange_revaluation", "project_capitalization", "ledger_integrity", "subledger_integrity"}
)

COMPLETED_MONTHLY_CLOSE_STATUSES = frozenset({"passed", "skipped"})


class PeriodCloseError(ValueError):
    """Error de negocio al cerrar o reabrir un periodo contable."""


_TPL_UNIDAD_CREAR = "contabilidad/unidad_crear.html"

_TPL_BOOK_CREAR = "contabilidad/book_crear.html"

_TPL_CUENTA_CREAR = "contabilidad/cuenta_crear.html"

_TPL_CENTRO_COSTO_CREAR = "contabilidad/centro-costo_crear.html"

_TPL_PROYECTO_CREAR = "contabilidad/proyecto_crear.html"

_TPL_PERIODO_CREAR = "contabilidad/periodo_crear.html"

_TPL_TC_CREAR = "contabilidad/tc_crear.html"


def _enforce_accounting_resource_access(model: Any, identifier: str, action: str) -> None:
    """Exige acceso a la compañía del recurso contable si existe."""
    resource = database.session.get(model, identifier)
    if resource:
        exige_acceso_compania("accounting", resource.company, action)


@contabilidad.before_request
def enforce_close_and_recurring_company_access():
    """Enforce company isolation for close runs and recurring templates."""
    if not request.view_args:
        return None
    identifier = request.view_args.get("identifier")
    if not identifier:
        return None
    if request.path.startswith("/accounting/period-close/"):
        from cacao_accounting.database import PeriodCloseRun

        # El guard solo aísla la compañía del recurso; la acción concreta
        # (autorizar, editar, crear, anular) la exige el decorador de cada ruta
        # (#1797).
        _enforce_accounting_resource_access(PeriodCloseRun, identifier, "consultar")
    elif request.path.startswith("/accounting/journal/recurring/"):
        _enforce_accounting_resource_access(RecurringJournalTemplate, identifier, "consultar")
    elif request.path.startswith("/accounting/exchange-revaluation/"):
        from cacao_accounting.database import ExchangeRevaluation

        action = "anular" if request.path.endswith("/void") else "consultar"
        _enforce_accounting_resource_access(ExchangeRevaluation, identifier, action)
    return None


def _company_label(company_code: str) -> str:
    """Devuelve etiqueta de entidad para Smart Select."""
    from cacao_accounting.database import Entity

    company = database.session.execute(database.select(Entity).filter_by(code=company_code)).scalar_one_or_none()
    if company is None:
        return company_code
    return f"{company.code} - {company.company_name}"


def _validate_active_entity_submission(company_code: str) -> None:
    """Valida que la entidad exista y esté activa para formularios operativos."""
    from cacao_accounting.database import Entity

    company = database.session.execute(database.select(Entity).filter_by(code=company_code)).scalar_one_or_none()
    if company is None:
        raise ValueError(_(ENTIDAD_NO_EXISTE_MSG))
    if not bool(company.enabled):
        raise ValueError(_("La entidad indicada está inactiva."))


def _accounting_period_status_label(enabled: bool, is_closed: bool) -> str:
    """Genera etiqueta de estado derivada de habilitado/cerrado."""
    if enabled and not is_closed:
        return "habilitado_abierto"
    if enabled and is_closed:
        return "habilitado_cerrado"
    if not is_closed:
        return "deshabilitado_abierto"
    return "deshabilitado_cerrado"


def _validate_accounting_period_range(entity: str, start: date, end: date, exclude_id: str | None = None) -> None:
    """Rechaza un rango invertido o superpuesto con otro período de la compañía.

    Los períodos son inclusivos en ambos extremos, así que dos rangos se
    superponen cuando ``start <= otro.end`` y ``end >= otro.start``. La consulta
    se limita a la compañía del período; dos compañías pueden usar las mismas
    fechas sin conflicto.
    """
    from cacao_accounting.database import AccountingPeriod

    if start > end:
        raise ValueError(_("La fecha final no puede ser anterior a la fecha de inicio."))

    query = database.select(AccountingPeriod.id).where(
        AccountingPeriod.entity == entity,
        AccountingPeriod.start <= end,
        AccountingPeriod.end >= start,
    )
    if exclude_id:
        query = query.where(AccountingPeriod.id != exclude_id)
    if database.session.execute(query.limit(1)).first() is not None:
        raise ValueError(_("El rango del período se superpone con otro período de la misma compañía."))


def _validate_entity_can_be_deactivated(company_code: str) -> None:
    """Valida reglas administrativas antes de desactivar una entidad."""
    from cacao_accounting.database import Entity

    company = database.session.execute(database.select(Entity).filter_by(code=company_code)).scalar_one_or_none()
    if company is None:
        raise ValueError(_(ENTIDAD_NO_EXISTE_MSG))
    active_count = (
        database.session.execute(database.select(database.func.count(Entity.id)).filter(Entity.enabled.is_(True))).scalar()
        or 0
    )
    if force_single_entity() and active_count <= 1:
        raise ValueError(_("No se puede desactivar la única entidad activa en modo escritorio."))


def _account_select(statement, *, for_update: bool):
    """Aplica lectura actual bajo lock, conservando el snapshot refresh."""
    statement = statement.execution_options(populate_existing=True)
    return statement.with_for_update() if for_update else statement


def _account_descendant_codes(entity: str, account_code: str, *, for_update: bool = False) -> set[str]:
    from cacao_accounting.database import Accounts

    descendants: set[str] = set()
    pending = [account_code]
    while pending:
        current = pending.pop()
        sentencia = _account_select(
            database.select(Accounts.code).filter(Accounts.entity == entity, Accounts.parent == current),
            for_update=for_update,
        )
        children = database.session.execute(sentencia).scalars()
        for child_code in children:
            if child_code not in descendants:
                descendants.add(child_code)
                pending.append(child_code)
    return descendants


def _resolve_account_parent(entity: str, parent_ref: str, *, for_update: bool = False) -> tuple[str, str]:
    from cacao_accounting.database import Accounts

    normalized_ref = str(parent_ref).strip()
    id_value: str | int | None = normalized_ref
    try:
        id_python_type = getattr(Accounts.__table__.c.id.type, "python_type", str)
    except NotImplementedError:
        id_python_type = str
    if id_python_type is int:
        id_value = int(normalized_ref) if normalized_ref.isdigit() else None
    parent = None
    if id_value is not None:
        parent = database.session.execute(
            _account_select(
                database.select(Accounts).filter(Accounts.entity == entity, Accounts.id == id_value),
                for_update=for_update,
            )
        ).scalar_one_or_none()
    if parent is None:
        parent = database.session.execute(
            _account_select(
                database.select(Accounts).filter(Accounts.entity == entity, Accounts.code == normalized_ref),
                for_update=for_update,
            )
        ).scalar_one_or_none()
    if parent is None:
        raise ValueError(_("La cuenta padre indicada no existe para la entidad seleccionada."))
    return parent.code, f"{parent.code} - {parent.name}"


def _validate_account_parent(
    entity: str, parent_ref: str | None, *, current_code: str | None = None, for_update: bool = False
) -> str | None:
    from cacao_accounting.database import Accounts

    if not parent_ref:
        return None
    parent_code, _parent_label = _resolve_account_parent(entity, parent_ref, for_update=for_update)
    if current_code and parent_code == current_code:
        raise ValueError(_("Una cuenta no puede ser padre de si misma."))
    parent = database.session.execute(
        _account_select(
            database.select(Accounts).filter(Accounts.entity == entity, Accounts.code == parent_code),
            for_update=for_update,
        )
    ).scalar_one_or_none()
    if parent is None:
        raise ValueError(_("La cuenta padre indicada no existe para la entidad seleccionada."))
    if not bool(parent.active) or not bool(parent.enabled):
        raise ValueError(_("La cuenta padre debe estar activa."))
    if not bool(parent.group):
        raise ValueError(_("La cuenta padre debe ser una cuenta de grupo."))
    if current_code and parent_code in _account_descendant_codes(entity, current_code, for_update=for_update):
        raise ValueError(_("La cuenta padre seleccionada genera un ciclo jerarquico."))
    return parent_code


def _lock_account_row(entity: str, account_id: str):
    """Recarga la cuenta bajo `FOR UPDATE` tras adquirir el lock de jerarquía."""
    from cacao_accounting.database import Accounts

    return database.session.execute(
        _account_select(
            database.select(Accounts).filter(Accounts.entity == entity, Accounts.id == account_id),
            for_update=True,
        )
    ).scalar_one_or_none()


def _build_cost_center_edit_form(registro):
    from cacao_accounting.contabilidad.forms import FormularioCentroCosto
    from cacao_accounting.database import CostCenter

    formulario = FormularioCentroCosto(obj=registro)
    formulario.id.data = registro.code
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.padre.choices = [("", SIN_PADRE)]
    formulario.entidad.data = registro.entity

    padre_row = None
    if request.method == "POST" and request.form.get("padre"):
        formulario.padre.choices.append((request.form["padre"], request.form["padre"]))
    if registro.parent:
        padre_row = database.session.execute(
            database.select(CostCenter).filter(CostCenter.entity == registro.entity, CostCenter.code == registro.parent)
        ).scalar_one_or_none()
        if padre_row:
            formulario.padre.choices.append((str(padre_row.id), f"{padre_row.code} - {padre_row.name}"))

    if request.method != "POST":
        formulario.nombre.data = registro.name
        formulario.activo.data = bool(registro.active)
        formulario.predeterminado.data = bool(registro.default)
        formulario.grupo.data = bool(registro.group)
        formulario.padre.data = str(padre_row.id) if padre_row else registro.parent

    entity_initial_label = _company_label(registro.entity) if registro.entity else ""
    parent_initial_label = f"{padre_row.code} - {padre_row.name}" if padre_row else ""
    return formulario, entity_initial_label, parent_initial_label


def _build_account_edit_form(registro, entity):
    from cacao_accounting.contabilidad.forms import FormularioCuenta
    from cacao_accounting.database import Accounts

    formulario = FormularioCuenta(obj=registro)
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.entidad.data = registro.entity
    formulario.padre.choices = [("", SIN_PADRE)]
    padre_row = None
    if request.method == "POST" and request.form.get("padre"):
        formulario.padre.choices.append((request.form["padre"], request.form["padre"]))
    if registro.parent:
        padre_row = database.session.execute(
            database.select(Accounts).filter(Accounts.code == registro.parent, Accounts.entity == entity)
        ).scalar_one_or_none()
        if padre_row:
            formulario.padre.choices.append((str(padre_row.id), f"{padre_row.code} - {padre_row.name}"))
        if request.method != "POST":
            formulario.padre.data = str(padre_row.id) if padre_row else registro.parent
    if request.method != "POST":
        # #2640: el nombre de estos campos no coincide con el atributo del
        # modelo, así que obj= no los precarga y guardar borraba el valor
        # vigente (clasificación) o lo restablecía a los valores por defecto.
        formulario.clasificacion.data = registro.classification or ""
        formulario.activo.data = bool(registro.active)
        formulario.grupo.data = bool(registro.group)
    entity_initial_label = _company_label(registro.entity) if registro.entity else ""
    parent_initial_label = f"{padre_row.code} - {padre_row.name}" if registro.parent and padre_row else ""
    return formulario, entity_initial_label, parent_initial_label


def _cost_center_descendant_codes(entity: str, center_code: str) -> set[str]:
    from cacao_accounting.database import CostCenter

    descendants: set[str] = set()
    pending = [center_code]
    while pending:
        current = pending.pop()
        children = database.session.execute(
            database.select(CostCenter.code)
            .filter(CostCenter.entity == entity, CostCenter.parent == current)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
        for child_code in children:
            if child_code not in descendants:
                descendants.add(child_code)
                pending.append(child_code)
    return descendants


def _lock_cost_center_companies(company_codes: Sequence[str]) -> None:
    """Serialize cost center hierarchy changes in deterministic company order."""
    from cacao_accounting.database import Entity

    for company_code in sorted({code for code in company_codes if code}):
        database.session.execute(
            database.select(Entity.code)
            .where(Entity.code == company_code)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()


def _lock_cost_center(entity: str, center_code: str) -> Any | None:
    """Refresh and lock one cost center before changing its hierarchy role."""
    from cacao_accounting.database import CostCenter

    _lock_cost_center_companies((entity,))
    return database.session.execute(
        database.select(CostCenter)
        .where(CostCenter.entity == entity, CostCenter.code == center_code)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _cost_center_has_children(entity: str, center_code: str) -> bool:
    """Check for a current direct child while holding its row lock."""
    from cacao_accounting.database import CostCenter

    child = database.session.execute(
        database.select(CostCenter.id)
        .where(CostCenter.entity == entity, CostCenter.parent == center_code)
        .with_for_update()
        .execution_options(populate_existing=True)
        .limit(1)
    ).first()
    return child is not None


def _choose_default_cost_center(centers: list[Any], preferred_id: str | None) -> Any | None:
    """Selecciona el centro predeterminado entre los candidatos postables."""
    active_postable = [cc for cc in centers if bool(cc.active) and bool(cc.enabled) and not bool(cc.group)]
    defaults = [cc for cc in centers if bool(cc.default)]
    chosen = None
    if preferred_id:
        chosen = next((cc for cc in active_postable if cc.id == preferred_id), None)
    if chosen is None and len(defaults) == 1 and defaults[0] in active_postable:
        chosen = defaults[0]
    if chosen is None:
        chosen = next((cc for cc in active_postable if cc.code == "MAIN"), None)
    if chosen is None and active_postable:
        chosen = active_postable[0]
    return chosen


def _ensure_main_cost_center(entity: str, centers: list[Any]) -> Any:
    """Reactiva o crea el centro MAIN histórico y lo deja como único predeterminado."""
    from cacao_accounting.database import CostCenter

    existing_main = next((cc for cc in centers if cc.code == "MAIN"), None)
    if existing_main is not None:
        if _cost_center_has_children(entity, "MAIN"):
            raise ValueError(_("El centro de costo MAIN hist?rico no es utilizable como predeterminado y tiene hijos."))
        existing_main.active = True
        existing_main.enabled = True
        existing_main.group = False
        existing_main.default = True
        existing_main.status = "activo"
        chosen = existing_main
    else:
        chosen = CostCenter(
            entity=entity,
            code="MAIN",
            name="Principal",
            active=True,
            enabled=True,
            default=True,
            group=False,
            status="activo",
        )
        database.session.add(chosen)
        database.session.flush()
    for cc in centers:
        if cc.id != chosen.id and bool(cc.default):
            cc.default = False
    return chosen


def _ensure_single_default_cost_center(entity: str, *, preferred_id: str | None = None) -> Any:
    """Garantiza exactamente un centro de costo predeterminado por compa??a."""
    from cacao_accounting.database import CostCenter
    from cacao_accounting.default_scope import lock_default_scope

    _lock_cost_center_companies((entity,))
    lock_default_scope("cost_center_default", entity)
    centers = (
        database.session.execute(
            database.select(CostCenter)
            .where(CostCenter.entity == entity)
            .with_for_update()
            .execution_options(populate_existing=True)
            .order_by(CostCenter.code)
        )
        .scalars()
        .all()
    )

    chosen = _choose_default_cost_center(centers, preferred_id)
    if chosen is None:
        return _ensure_main_cost_center(entity, centers)

    for cc in centers:
        desired = cc.id == chosen.id
        if bool(cc.default) != desired:
            cc.default = desired
    if not bool(chosen.active) or not bool(chosen.enabled) or bool(chosen.group):
        raise ValueError(_("El centro de costo predeterminado debe estar activo y no ser de grupo."))
    return chosen


def _set_company_default_cost_center(entity: str, target: Any) -> None:
    """Marca target como ?nico predeterminado de la compa??a."""
    if not bool(target.active) or not bool(target.enabled) or bool(target.group):
        raise ValueError(_("El centro de costo predeterminado debe estar activo y no ser de grupo."))
    _ensure_single_default_cost_center(entity, preferred_id=target.id)


def _resolve_cost_center_parent(entity: str, parent_ref: str) -> tuple[str, str]:
    from cacao_accounting.database import CostCenter

    normalized_ref = str(parent_ref).strip()
    id_value: str | int | None = normalized_ref
    try:
        id_python_type = getattr(CostCenter.__table__.c.id.type, "python_type", str)
    except NotImplementedError:
        id_python_type = str
    if id_python_type is int:
        id_value = int(normalized_ref) if normalized_ref.isdigit() else None
    parent = None
    if id_value is not None:
        parent = database.session.execute(
            database.select(CostCenter).filter(CostCenter.entity == entity, CostCenter.id == id_value)
        ).scalar_one_or_none()
    if parent is None:
        parent = database.session.execute(
            database.select(CostCenter).filter(CostCenter.entity == entity, CostCenter.code == normalized_ref)
        ).scalar_one_or_none()
    if parent is None:
        raise ValueError(_("El centro de costos padre indicado no existe para la entidad seleccionada."))
    return parent.code, f"{parent.code} - {parent.name}"


def _validate_cost_center_parent(
    entity: str,
    parent_ref: str | None,
    *,
    current_code: str | None = None,
) -> str | None:
    _lock_cost_center_companies((entity,))
    if not parent_ref:
        return None
    parent_code, _parent_label = _resolve_cost_center_parent(entity, parent_ref)
    if current_code and parent_code == current_code:
        raise ValueError(_("Un centro de costos no puede ser padre de si mismo."))
    parent = _lock_cost_center(entity, parent_code)
    if parent is None:
        raise ValueError(_("El centro de costos padre indicado no existe para la entidad seleccionada."))
    if not bool(parent.active) or not bool(parent.enabled):
        raise ValueError(_("El centro de costos padre debe estar activo."))
    if not bool(parent.group):
        raise ValueError(_("El centro de costos padre debe ser un grupo."))
    if current_code and parent_code in _cost_center_descendant_codes(entity, current_code):
        raise ValueError(_("El centro de costos padre seleccionado genera un ciclo jerarquico."))
    return parent_code


def _validate_project_creation_form(formulario: Any) -> tuple[str | None, str | None, bool]:
    """Valida los campos del formulario de creacion de proyecto.

    Retorna (parent_id, capitalization_account_id, error_flag).
    """
    _validate_active_entity_submission(request.form.get("entidad", ""))
    entity = request.form.get("entidad", "")
    parent_id = request.form.get("parent_id") or None
    check_hierarchy_cycle(Project, None, parent_id, entity=entity)

    capitalizable = bool(formulario.capitalizable.data)
    capitalization_account_id = request.form.get("capitalization_account_id") or None
    if capitalizable and not capitalization_account_id:
        raise ValueError(_("La cuenta de activo es obligatoria si el proyecto es capitalizable."))
    if not capitalizable:
        capitalization_account_id = None

    return parent_id, capitalization_account_id, capitalizable


def _populate_project_edit_form(formulario: Any, proyecto: Any) -> None:
    """Puebla los campos del formulario con los datos actuales del proyecto."""
    formulario.nombre.data = proyecto.name
    formulario.entidad.data = proyecto.entity
    formulario.inicio.data = proyecto.start
    formulario.fin.data = proyecto.end
    formulario.presupuesto.data = proyecto.budget
    formulario.habilitado.data = bool(proyecto.enabled)
    formulario.status.data = proyecto.status or "open"
    formulario.parent_id.data = proyecto.parent_id or ""
    formulario.capitalizable.data = bool(proyecto.capitalizable)
    formulario.capitalization_account_id.data = proyecto.capitalization_account_id or ""


def hierarchy_parent_choices(
    node_class: Any, entity: str | None = None, exclude_ids: set[str] | None = None
) -> list[tuple[str, str]]:
    """Return parent options limited to companies the current accounting user can access."""
    if not entity:
        return []

    from cacao_accounting.company_context import authorized_company_codes

    companies = authorized_company_codes("accounting")
    if entity not in companies:
        return []
    query = database.select(node_class).where(node_class.entity.in_(companies))
    query = query.where(node_class.entity == entity)
    if exclude_ids:
        query = query.where(node_class.id.notin_(exclude_ids))
    nodes = database.session.execute(query.order_by(node_class.code)).scalars().all()
    return [(node.id, f"{node.code} - {node.name}") for node in nodes]


def commit_hierarchy_change(update: Callable[[], None]) -> bool:
    """Commit a hierarchy change, rolling back a concurrent constraint conflict."""
    from sqlalchemy.exc import IntegrityError

    try:
        update()
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        return False
    return True


def _validate_project_edit_form(formulario: Any, proyecto: Any) -> tuple[str | None, str | None]:
    """Valida los campos del formulario de edicion de proyecto.

    Retorna (parent_id, capitalization_account_id).
    """
    entity = request.form.get("entidad", proyecto.entity)
    _validate_active_entity_submission(entity)
    if entity != proyecto.entity:
        raise ValueError(_("La compañía de un proyecto no puede cambiarse después de crearlo."))
    if formulario.inicio.data and formulario.fin.data and formulario.fin.data < formulario.inicio.data:
        raise ValueError(_("La fecha fin no puede ser anterior a la fecha inicio."))
    parent_id = request.form.get("parent_id") or None
    check_hierarchy_cycle(Project, proyecto.id, parent_id, entity=entity, current_entity=proyecto.entity)

    capitalizable = bool(formulario.capitalizable.data)
    capitalization_account_id = request.form.get("capitalization_account_id") or None
    if capitalizable and not capitalization_account_id:
        raise ValueError(_("La cuenta de activo es obligatoria si el proyecto es capitalizable."))
    if not capitalizable:
        capitalization_account_id = None

    return parent_id, capitalization_account_id


def _setup_project_edit_form(formulario: Any, proyecto: Any) -> None:
    """Configura las choices del formulario de edicion."""
    exclude_ids = {proyecto.id, *get_descendant_ids(Project, proyecto.id)}
    formulario.id.data = proyecto.code
    formulario.entidad.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.parent_id.choices = [("", "— Ninguno —")] + hierarchy_parent_choices(
        Project, formulario.entidad.data, exclude_ids
    )
    formulario.capitalization_account_id.choices = [("", "— Seleccionar Cuenta —")] + [
        (a.id, f"{a.code} - {a.name}")
        for a in database.session.execute(database.select(Accounts).order_by(Accounts.code)).scalars().all()
    ]


def _render_project_edit_form(formulario: Any, titulo: str, proyecto: Any, entity_initial_label: str) -> str:
    """Renderiza el formulario de edición de proyecto con el contexto estándar."""
    return render_template(
        _TPL_PROYECTO_CREAR,
        titulo=titulo,
        form=formulario,
        edit=True,
        budget_currency_code=proyecto.budget_currency_code or "",
        entity_initial_label=entity_initial_label,
        parent_exclude_id=proyecto.id,
    )


def _resolve_project_budget_currency(entity: str | None, budget_amount: Any) -> str | None:
    """Resuelve la moneda funcional del presupuesto cuando aplica."""
    if budget_amount is None:
        return None
    return CurrencyGuard().validate_company_functional_currency(entity).code


def _update_project_from_form(
    proyecto: Any,
    formulario: Any,
    budget_amount: Any,
    budget_currency: str | None,
) -> None:
    """Actualiza un proyecto editado con los valores enviados por formulario."""
    proyecto.name = request.form.get("nombre", proyecto.name)
    # La compañía propietaria es inmutable; para operar en otra se crea un
    # registro nuevo y se preservan las referencias históricas.
    proyecto.start = formulario.inicio.data
    proyecto.end = formulario.fin.data
    proyecto.budget = Decimal(str(budget_amount or 0))
    proyecto.budget_currency_code = budget_currency
    proyecto.enabled = bool(formulario.habilitado.data)
    proyecto.status = formulario.status.data or "open"
    proyecto.parent_id = request.form.get("parent_id") or None
    proyecto.capitalizable = bool(formulario.capitalizable.data)
    proyecto.capitalization_account_id = request.form.get("capitalization_account_id") or None
    if not proyecto.capitalizable:
        proyecto.capitalization_account_id = None


def _get_templates_and_applied_ids(close_run: Any, period: Any) -> tuple[Sequence[Any], list[str], list[str], dict[str, str]]:
    """Obtiene plantillas, aplicaciones completadas, pendientes y sus comprobantes.

    Una aplicación ``pending`` no cuenta como completada: debe volver a enviarse
    en el reintento para que se recupere su comprobante y llegue a GL. El mapa
    de comprobantes permite enlazar la aplicación pendiente desde el asistente.
    """
    from cacao_accounting.database import RecurringJournalApplication, RecurringJournalTemplate

    if not period:
        return (), [], [], {}

    templates = (
        database.session.execute(
            database.select(RecurringJournalTemplate)
            .filter_by(company=close_run.company, status="approved")
            .where(RecurringJournalTemplate.start_date <= period.end)
            .where(RecurringJournalTemplate.end_date >= period.end)
            .where(RecurringJournalTemplate.is_completed.is_(False))
            .order_by(RecurringJournalTemplate.code)
        )
        .scalars()
        .all()
    )
    applied_apps = (
        database.session.query(RecurringJournalApplication)
        .filter_by(
            company=close_run.company,
            fiscal_year=str(period.fiscal_year_id),
            accounting_period_id=period.id,
        )
        .filter(RecurringJournalApplication.status.in_(["pending", "applied"]))
        .all()
    )
    applied_ids = [app.template_id for app in applied_apps if app.status == "applied"]
    pending_ids = [app.template_id for app in applied_apps if app.status == "pending"]
    pending_journals = {app.template_id: app.journal_id for app in applied_apps if app.status == "pending" and app.journal_id}
    return templates, applied_ids, pending_ids, pending_journals


def _get_period_close_checks(close_run: Any) -> list[Any]:
    """Obtiene los checks de cierre mensual."""
    from cacao_accounting.database import PeriodCloseCheck

    return list(
        database.session.execute(
            database.select(PeriodCloseCheck)
            .filter_by(close_run_id=close_run.id)
            .order_by(PeriodCloseCheck.created.desc(), PeriodCloseCheck.id.desc())
        )
        .scalars()
        .all()
    )


def _monthly_close_check_errors(checks: Sequence[Any]) -> tuple[set[str], set[str]]:
    """Return missing and unsuccessful mandatory close steps using latest results."""
    latest: dict[str, Any] = {}
    for check in checks:
        latest.setdefault(str(check.check_type), check)
    missing = set(REQUIRED_MONTHLY_CLOSE_CHECKS) - set(latest)
    unsuccessful = {
        check_type
        for check_type, check in latest.items()
        if check_type in REQUIRED_MONTHLY_CLOSE_CHECKS and check.check_status not in COMPLETED_MONTHLY_CLOSE_STATUSES
    }
    return missing, unsuccessful


def _monthly_ledger_entries(company: str, period_start: date, period_end: date) -> list[Any]:
    """Obtiene las entradas GL activas del periodo para las verificaciones de cierre."""
    from cacao_accounting.database import GLEntry

    return list(
        database.session.execute(
            database.select(GLEntry)
            .where(
                GLEntry.company == company,
                GLEntry.posting_date >= period_start,
                GLEntry.posting_date <= period_end,
                GLEntry.is_cancelled.is_(False),
                GLEntry.is_reversal.is_(False),
            )
            .order_by(GLEntry.posting_date, GLEntry.created, GLEntry.id)
        )
        .scalars()
        .all()
    )


def _monthly_ledger_balances(entries: Sequence[Any]) -> dict[tuple[str, str], tuple[Decimal, Decimal]]:
    """Agrupa débitos y créditos por libro y moneda funcional del libro."""
    balances: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}
    for entry in entries:
        ledger = str(entry.ledger_id or "__default__")
        currency = str(entry.company_currency or "__unspecified__")
        key = (ledger, currency)
        debit, credit = balances.get(key, (Decimal("0"), Decimal("0")))
        balances[key] = (debit + Decimal(str(entry.debit or 0)), credit + Decimal(str(entry.credit or 0)))
    return balances


def _monthly_transaction_currency_integrity(entries: Sequence[Any]) -> tuple[bool, str]:
    """Valida las monedas transaccionales por libro con las reglas del motor de posteo."""
    from cacao_accounting.contabilidad.posting_service import (
        PostingError,
        _assert_currency_balances,
        _build_currency_groups,
    )

    entries_by_ledger: dict[str, list[Any]] = {}
    for entry in entries:
        entries_by_ledger.setdefault(str(entry.ledger_id or "__default__"), []).append(entry)

    for ledger, ledger_entries in entries_by_ledger.items():
        try:
            _assert_currency_balances(_build_currency_groups(ledger_entries))
        except PostingError as exc:
            return False, _("Descuadre GL por moneda de transacción ({ledger}): {error}").format(ledger=ledger, error=exc)
    return True, _("Monedas de transacción balanceadas en {count} libro(s).").format(count=len(entries_by_ledger))


def _monthly_ledger_integrity(company: str, period_start: date, period_end: date) -> tuple[bool, str]:
    """Verifica que cada libro y moneda funcional queden cuadrados en el periodo."""
    from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_amounts_differ

    def differs(debit: Decimal, credit: Decimal, currency: str) -> bool:
        try:
            return currency_amounts_differ(debit, credit, currency)
        except CurrencyPrecisionError:
            return True

    entries = _monthly_ledger_entries(company, period_start, period_end)
    balances = _monthly_ledger_balances(entries)
    differences = {key: debit - credit for key, (debit, credit) in balances.items() if differs(debit, credit, key[1])}
    if differences:
        detail = ", ".join(
            f"{ledger}/{currency}: {difference:.2f}" for (ledger, currency), difference in sorted(differences.items())
        )
        return False, _("Descuadre GL por libro y moneda ({detail}).").format(detail=detail)
    currency_passed, currency_message = _monthly_transaction_currency_integrity(entries)
    if not currency_passed:
        return False, currency_message
    ledgers = {key[0] for key in balances}
    return True, _(
        "GL cuadrado en {ledger_count} libro(s) y {currency_count} combinación(es) de moneda. {currency_message}"
    ).format(ledger_count=len(ledgers), currency_count=len(balances), currency_message=currency_message)


def _monthly_ledger_source_entries(company: str, period_start: date, period_end: date) -> list[dict[str, str]]:
    """Obtiene vouchers de los libros descuadrados para facilitar su corrección."""
    from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_amounts_differ

    def differs(debit: Decimal, credit: Decimal, currency: str) -> bool:
        try:
            return currency_amounts_differ(debit, credit, currency)
        except CurrencyPrecisionError:
            return True

    entries = _monthly_ledger_entries(company, period_start, period_end)
    balances = _monthly_ledger_balances(entries)
    unbalanced = {key for key, (debit, credit) in balances.items() if differs(debit, credit, key[1])}
    sources: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        key = (str(entry.ledger_id or "__default__"), str(entry.company_currency or "__unspecified__"))
        voucher_key = (str(entry.voucher_type), str(entry.voucher_id))
        if key not in unbalanced or voucher_key in seen:
            continue
        seen.add(voucher_key)
        sources.append(
            {
                "voucher_type": str(entry.voucher_type),
                "voucher_id": str(entry.voucher_id),
                "label": str(entry.document_no or entry.voucher_id),
            }
        )
        if len(sources) >= 20:
            break
    return sources


def _monthly_subledger_integrity(company: str, period_name: str, period_end: date) -> tuple[bool, str]:
    """Reconcilia AR/AP e inventario contra el mayor al cierre del periodo."""
    from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_amounts_differ

    def differs(value: Decimal, currency: str) -> bool:
        try:
            return currency_amounts_differ(value, Decimal("0"), currency)
        except CurrencyPrecisionError:
            return True

    try:
        from cacao_accounting.database import Book
        from cacao_accounting.reportes.services import ReconciliationFilters, get_reconciliation_matrix

        ledgers = list(
            database.session.execute(
                database.select(Book).where(Book.entity == company, Book.status == "activo").order_by(Book.code)
            )
            .scalars()
            .all()
        )
        if not ledgers:
            return False, _("No existe un libro contable activo para ejecutar la conciliación de submayores.")
        differences: list[tuple[str, str, Any]] = []
        for ledger in ledgers:
            report = get_reconciliation_matrix(
                ReconciliationFilters(
                    company=company,
                    ledger=str(ledger.id),
                    accounting_period=period_name,
                    as_of_date=period_end,
                )
            )
            differences.extend(
                (str(ledger.code), str(row.values.get("area", "subledger")), row.values.get("difference"))
                for row in report.rows
                if differs(
                    Decimal(str(row.values.get("difference") or 0)),
                    getattr(ledger, "currency", None),
                )
            )
    except Exception as exc:  # pragma: no cover - datos de configuración incompletos se reportan como fallo
        return False, _("No fue posible ejecutar la conciliación de submayores: {error}").format(error=exc)
    if differences:
        detail = ", ".join(f"{ledger}/{area}: {difference}" for ledger, area, difference in differences)
        return False, _("Diferencias submayor vs GL ({detail}).").format(detail=detail)
    return True, _("Submayores AR/AP e inventario conciliados contra {count} libro(s).").format(count=len(ledgers))


def _record_monthly_integrity_checks(close_run: Any, period: Any) -> None:
    """Ejecuta y persiste los checks de integridad del cierre actual."""
    from cacao_accounting.database import PeriodCloseCheck

    checks = (
        ("ledger_integrity", lambda: _monthly_ledger_integrity(close_run.company, period.start, period.end)),
        ("subledger_integrity", lambda: _monthly_subledger_integrity(close_run.company, period.name, period.end)),
    )
    for check_type, evaluator in checks:
        passed, message = evaluator()
        database.session.add(
            PeriodCloseCheck(
                close_run_id=close_run.id,
                check_type=check_type,
                check_status="passed" if passed else "failed",
                message=message,
            )
        )


def _reserve_monthly_close_sqlite_writer() -> None:
    """Reserve SQLite's writer before a monthly-close read-then-write flow."""
    session = database.session
    if session.get_bind().dialect.name != "sqlite":
        return

    connection = session.connection()
    raw_connection = connection.connection.driver_connection
    if raw_connection is None or raw_connection.in_transaction:
        return

    original_timeout = int(connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one())
    connection.exec_driver_sql("PRAGMA busy_timeout=5000")
    busy_error: OperationalError | None = None
    try:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    except OperationalError as exc:
        error_code = getattr(exc.orig, "sqlite_errorcode", None)
        if error_code is None or error_code & 0xFF not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise
        busy_error = exc
    finally:
        connection.exec_driver_sql(f"PRAGMA busy_timeout={original_timeout}")
    if busy_error is not None:
        session.rollback()
        raise PeriodCloseError(_("Otro cierre mensual está en curso para este período. Intente nuevamente.")) from busy_error


def _lock_monthly_close_period(company: str, period_id: str) -> Any:
    """Lock and refresh the period before locking any associated close run."""
    from cacao_accounting.database import AccountingPeriod

    _reserve_monthly_close_sqlite_writer()
    period = database.session.execute(
        select(AccountingPeriod)
        .where(AccountingPeriod.id == period_id, AccountingPeriod.entity == company)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if period is None:
        raise PeriodCloseError(_("El período no existe o ya no pertenece a esta compañía."))
    if period.enabled is False:
        raise PeriodCloseError(_("El período está deshabilitado y no admite cierre mensual."))
    return period


def lock_monthly_close_state(close_run_id: str) -> tuple[Any, Any] | None:
    """Serializa y revalida una corrida, su período y sus pasos de cierre."""
    from cacao_accounting.database import PeriodCloseRun

    session = database.session
    initial_close_run = session.get(PeriodCloseRun, close_run_id)
    if initial_close_run is None:
        return None

    try:
        lock_default_scope("monthly_close", initial_close_run.company, initial_close_run.period_id)
        period = _lock_monthly_close_period(initial_close_run.company, initial_close_run.period_id)
        close_run = session.execute(
            select(PeriodCloseRun)
            .where(PeriodCloseRun.id == close_run_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
    except OperationalError as exc:
        session.rollback()
        raise PeriodCloseError(_("Otro cierre mensual está en curso para este período. Intente nuevamente.")) from exc

    if close_run is None or period.entity != close_run.company or period.id != close_run.period_id:
        raise PeriodCloseError(_("El periodo del cierre no existe o no pertenece a la compañía."))
    return close_run, period


def create_monthly_close_run(company: str, period_id: str) -> tuple[Any, bool]:
    """Create at most one monthly close run for an accounting period."""
    from cacao_accounting.database import PeriodCloseRun

    session = database.session
    period = _lock_monthly_close_period(company, period_id)
    if period.is_closed:
        raise PeriodCloseError(_(EL_PERIODO_YA_SE_ENCUENTRA_CERRADO))

    existing = (
        session.execute(
            select(PeriodCloseRun)
            .where(PeriodCloseRun.company == company, PeriodCloseRun.period_id == period_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .first()
    )
    if existing:
        return existing, False

    close_run = PeriodCloseRun(company=company, period_id=period_id, run_status="open")
    session.add(close_run)
    try:
        session.flush()
    except IntegrityError as exc:
        if not _is_monthly_close_unique_violation(exc):
            raise
        session.rollback()
        period = _lock_monthly_close_period(company, period_id)
        if period.is_closed:
            raise PeriodCloseError(_(EL_PERIODO_YA_SE_ENCUENTRA_CERRADO)) from exc
        existing = session.execute(
            select(PeriodCloseRun)
            .where(PeriodCloseRun.company == company, PeriodCloseRun.period_id == period_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if existing is None:
            raise
        return existing, False
    return close_run, True


def _is_monthly_close_unique_violation(error: IntegrityError) -> bool:
    """Return whether an integrity error is the monthly-close key collision."""
    original = error.orig
    diagnostic = getattr(original, "diag", None)
    if getattr(diagnostic, "constraint_name", None) == "uq_period_close_run_company_period":
        return True

    message = str(original).lower()
    if "uq_period_close_run_company_period" in message:
        return True

    error_code = getattr(original, "sqlite_errorcode", None)
    return bool(
        error_code is not None
        and error_code & 0xFF == sqlite3.SQLITE_CONSTRAINT
        and "period_close_run.company, period_close_run.period_id" in message
    )


def finalize_monthly_close(close_run_id: str, user_id: str, *, commit: bool = True) -> Any:
    """Valida y finaliza un cierre mensual de forma atómica."""
    if not user_id:
        raise PeriodCloseError(_("El cierre mensual requiere un usuario responsable."))
    locked_state = lock_monthly_close_state(close_run_id)
    if locked_state is None:
        raise PeriodCloseError(_("Cierre mensual no encontrado."))
    close_run, period = locked_state
    if period.is_closed or close_run.run_status == "closed":
        raise PeriodCloseError(_(EL_PERIODO_YA_SE_ENCUENTRA_CERRADO))

    try:
        _record_monthly_integrity_checks(close_run, period)
        database.session.flush()
        checks = _get_period_close_checks(close_run)
        missing, unsuccessful = _monthly_close_check_errors(checks)
        if missing or unsuccessful:
            detail = ", ".join(sorted(missing | unsuccessful))
            if commit:
                database.session.commit()
            raise PeriodCloseError(
                _("No se puede cerrar el periodo: faltan verificaciones obligatorias aprobadas ({detail}).").format(
                    detail=detail
                )
            )

        from cacao_accounting.control_review_service import period_review_payload, require_review

        pending = require_review(
            "monthly_close",
            close_run.id,
            close_run.company,
            user_id,
            period_review_payload(period),
            (close_run.created_by, close_run.modified_by),
        )
        if pending is not None:
            if commit:
                database.session.commit()
            return pending
        close_run.run_status = "closed"
        close_run.closed_by = str(user_id)
        close_run.closed_at = utcnow()
        period.is_closed = True
        log_task_event(close_run, "closed", f"Cierre mensual completado para el periodo {period.name}.")
        if commit:
            database.session.commit()
    except PeriodCloseError:
        raise
    except Exception:
        database.session.rollback()
        raise
    return close_run


def reopen_accounting_period(period_id: str, user_id: str, reason: str, *, commit: bool = True) -> Any:
    """Reabre un periodo cerrado después de validar su historial posterior."""
    from cacao_accounting.database import AccountingPeriod, GLEntry, PeriodCloseRun

    normalized_reason = (reason or "").strip()
    if not user_id:
        raise PeriodCloseError(_("La reapertura requiere un usuario responsable."))
    if not normalized_reason:
        raise PeriodCloseError(_("Debe indicar el motivo de reapertura del período."))

    period = database.session.get(AccountingPeriod, period_id, with_for_update=True)
    if period is None:
        raise PeriodCloseError(_("Periodo no encontrado."))
    if not period.is_closed:
        raise PeriodCloseError(_("El periodo ya se encuentra abierto."))
    later_closed_period = (
        database.session.execute(
            database.select(AccountingPeriod)
            .where(
                AccountingPeriod.entity == period.entity,
                AccountingPeriod.start > period.start,
                AccountingPeriod.is_closed.is_(True),
            )
            .order_by(AccountingPeriod.start, AccountingPeriod.id)
        )
        .scalars()
        .first()
    )
    if later_closed_period is not None:
        raise PeriodCloseError(
            _("No se puede reabrir el periodo: el periodo posterior {name} ya está cerrado.").format(
                name=later_closed_period.name
            )
        )
    close_run = (
        database.session.execute(
            database.select(PeriodCloseRun)
            .where(
                PeriodCloseRun.company == period.entity,
                PeriodCloseRun.period_id == period.id,
                PeriodCloseRun.run_status == "closed",
                PeriodCloseRun.closed_at.is_not(None),
            )
            .order_by(PeriodCloseRun.closed_at.desc(), PeriodCloseRun.id.desc())
            .with_for_update()
        )
        .scalars()
        .first()
    )
    if close_run is None:
        raise PeriodCloseError(_("El periodo no tiene un cierre mensual controlado que pueda reabrirse."))

    later_entries = list(
        database.session.execute(
            database.select(GLEntry)
            .where(
                GLEntry.company == period.entity,
                GLEntry.posting_date >= period.start,
                GLEntry.posting_date <= period.end,
                GLEntry.created > close_run.closed_at,
            )
            .order_by(GLEntry.created, GLEntry.id)
            .limit(10)
        )
        .scalars()
        .all()
    )
    if later_entries:
        vouchers = ", ".join(str(entry.document_no or entry.voucher_id) for entry in later_entries)
        raise PeriodCloseError(
            _("No se puede reabrir el periodo: existen movimientos GL posteriores al cierre ({vouchers}).").format(
                vouchers=vouchers
            )
        )

    try:
        from cacao_accounting.control_review_service import period_review_payload, require_review

        pending = require_review(
            "period_reopen", period.id, period.entity, user_id, period_review_payload(period, normalized_reason)
        )
        if pending is not None:
            if commit:
                database.session.commit()
            return pending
        period.is_closed = False
        period.status = _accounting_period_status_label(bool(period.enabled), False)
        close_run.run_status = "open"
        log_task_event(
            period,
            "reopened",
            f"Motivo: {normalized_reason}. Cierre mensual de referencia: {close_run.id}.",
        )
        if commit:
            database.session.commit()
    except Exception:
        database.session.rollback()
        raise
    return period


def _discover_applicable_templates(company: str, period_id: str, period_end: date) -> list[str]:
    """Descubre plantillas vigentes que aún no fueron aplicadas al período."""
    from cacao_accounting.database import RecurringJournalApplication

    applied_template_ids = select(RecurringJournalApplication.template_id).where(
        RecurringJournalApplication.company == company,
        RecurringJournalApplication.accounting_period_id == period_id,
        RecurringJournalApplication.status == "applied",
    )
    templates = (
        database.session.execute(
            database.select(RecurringJournalTemplate)
            .filter_by(company=company, status="approved")
            .where(RecurringJournalTemplate.start_date <= period_end)
            .where(RecurringJournalTemplate.end_date >= period_end)
            .where(RecurringJournalTemplate.is_completed.is_(False))
            .where(RecurringJournalTemplate.id.not_in(applied_template_ids))
            .order_by(RecurringJournalTemplate.code, RecurringJournalTemplate.id)
        )
        .scalars()
        .all()
    )
    return [template.id for template in templates]


def _apply_recurring_templates(
    template_ids: list[str],
    fiscal_year: str,
    period_name: str,
    application_date: date,
    user_id: str,
    company: str | None = None,
    application_dates: dict[str, date] | None = None,
) -> tuple[int, list[str]]:
    from cacao_accounting.contabilidad.recurring_journal_service import (
        RecurringJournalError,
        apply_recurring_template,
    )

    success_count = 0
    errors = []
    for tid in template_ids:
        try:
            apply_recurring_template(
                template_id=tid,
                fiscal_year=fiscal_year,
                period_name=period_name,
                application_date=(application_dates or {}).get(tid, application_date),
                user_id=user_id,
                company=company,
                submit=True,
            )
            success_count += 1
        except RecurringJournalError as exc:
            errors.append(str(exc))
    return success_count, errors


def _record_check_result(
    close_run_id: str,
    success_count: int,
    errors: list[str],
) -> None:
    from cacao_accounting.database import PeriodCloseCheck

    if success_count and not errors:
        check_status = "passed"
    elif errors:
        check_status = "failed"
    else:
        check_status = "skipped"
    message = f"Plantillas aplicadas: {success_count}."
    if errors:
        message = f"{message} Errores: {' | '.join(errors)}"
    database.session.add(
        PeriodCloseCheck(
            close_run_id=close_run_id,
            check_type="apply_recurring_journals",
            check_status=check_status,
            message=message,
        )
    )


def _resolve_period_from_date(company: str, year: str, month: str) -> tuple[str, str]:
    """Resuelve periodo contable a partir de año y mes."""
    from cacao_accounting.database import AccountingPeriod

    try:
        period_date = date(int(year), int(month), 1)
    except ValueError:
        return "", ""
    periods = (
        database.session.execute(
            database.select(AccountingPeriod)
            .filter_by(entity=company, enabled=True, is_closed=False)
            .where(AccountingPeriod.start <= date(period_date.year, period_date.month, 28))
            .where(AccountingPeriod.end >= period_date)
            .order_by(AccountingPeriod.start, AccountingPeriod.id)
        )
        .scalars()
        .all()
    )
    if len(periods) != 1:
        return "", ""
    period = periods[0]
    return period.fiscal_year_id or "", period.id


def _validate_exchange_revaluation_period(company: str, fiscal_year_id: str, period_id: str):
    from cacao_accounting.database import AccountingPeriod

    period = database.session.get(AccountingPeriod, period_id)
    if not period or period.entity != company:
        flash(_("Periodo contable inválido para la compañía y período seleccionados."), "danger")
        return None
    if fiscal_year_id and period.fiscal_year_id != fiscal_year_id:
        flash(_("Periodo contable inválido para la compañía y año fiscal seleccionados."), "danger")
        return None
    return period


def _handle_exchange_revaluation_post() -> "Any":
    """Procesa el formulario POST de revalorizacion cambiaria. Retorna redirect o None."""
    from cacao_accounting.contabilidad.exchange_revaluation_service import (
        ExchangeRevaluationError,
        ExchangeRevaluationService,
    )

    company = request.form.get("company") or ""
    fiscal_year_id = request.form.get("fiscal_year_id") or ""
    period_id = request.form.get("period_id") or ""
    year = request.form.get("year")
    month = request.form.get("month")

    if not company:
        flash(_("La compañía es requerida."), "danger")
        return None
    exige_acceso_compania("accounting", company, "autorizar")

    if not fiscal_year_id and year and month:
        resolved_fiscal_year_id, resolved_period_id = _resolve_period_from_date(company, year, month)
        if resolved_period_id:
            period_id = resolved_period_id
            fiscal_year_id = resolved_fiscal_year_id or fiscal_year_id

    if not period_id:
        flash(_("El periodo contable es requerido."), "danger")
        return None

    period = _validate_exchange_revaluation_period(company, fiscal_year_id, period_id)
    if not period:
        return None

    try:
        run = ExchangeRevaluationService().run(company=company, period_id=period_id, user_id=str(current_user.id))
    except ExchangeRevaluationError as exc:
        database.session.rollback()
        flash_error(exc)
        return None

    flash(_("La revalorizacion fue ejecutada correctamente."), "success")
    if run.status == "completed_no_changes":
        flash(_("No se generaron diferencias cambiarias."), "info")
    return redirect(url_for(CONTABILIDAD_REVALORIZACION_VER, identifier=run.id))


def _build_journal_selected_books(journal, entity: str) -> list[str]:
    from cacao_accounting.contabilidad.journal_service import serialize_journal_for_form
    from cacao_accounting.database import Book

    selected_book_codes = serialize_journal_for_form(journal).get("books") or []
    if not selected_book_codes:
        return []
    selected_book_rows = (
        database.session.execute(database.select(Book).filter(Book.entity == entity).where(Book.code.in_(selected_book_codes)))
        .scalars()
        .all()
    )
    selected_books = [
        f"{book.code} - {book.name}" + (f" ({book.currency})" if getattr(book, "currency", None) else "")
        for book in selected_book_rows
    ]
    if not selected_books:
        fallback_book_rows = (
            database.session.execute(database.select(Book).filter(Book.entity == entity).where(Book.status == "activo"))
            .scalars()
            .all()
        )
        selected_books = [
            f"{book.code} - {book.name}" + (f" ({book.currency})" if getattr(book, "currency", None) else "")
            for book in fallback_book_rows
        ]
    if not selected_books and journal.book:
        selected_books = [str(journal.book)]
    return selected_books


def _build_journal_lineas(lineas_raw, account_labels: dict, cost_center_labels: dict) -> list[dict]:
    lineas = []
    for line in lineas_raw:
        account_code = line.account or ""
        cost_center_code = line.cost_center or ""
        lineas.append(
            {
                "order": line.order,
                "account": account_code,
                "account_label": account_labels.get(account_code, account_code),
                "cost_center": cost_center_code,
                "cost_center_label": cost_center_labels.get(cost_center_code, cost_center_code),
                "third_type": line.third_type,
                "third_code": line.third_code,
                "value": line.value,
                "unit": line.unit,
                "project": line.project,
                "internal_reference": line.internal_reference,
                "internal_reference_id": line.internal_reference_id,
                "reference": line.reference,
                "reference1": line.reference1,
                "reference2": line.reference2,
                "is_advance": line.is_advance,
                "memo": line.memo,
                "line_memo": line.line_memo,
            }
        )
    return lineas


def _get_journal_currency_label(journal, entity) -> str:
    from cacao_accounting.database import Entity

    entity_obj = database.session.execute(database.select(Entity).filter_by(code=entity)).scalars().first() if entity else None
    company_currency_code = getattr(entity_obj, "currency", None)
    if journal.transaction_currency:
        return str(journal.transaction_currency)
    if company_currency_code:
        return str(company_currency_code)
    return _("Moneda local")


def validate_monthly_reset_prefix(prefix_template: str | None, reset_policy: str | None) -> None:
    """Exige tokens de mes y año para una política de reinicio mensual."""
    if str(reset_policy or "never") != "monthly":
        return
    prefix = str(prefix_template or "")
    month_tokens = ("*MM*", "*MMM*")
    year_tokens = ("*YYYY*", "*YY*")
    if not any(token in prefix for token in month_tokens) or not any(token in prefix for token in year_tokens):
        raise ValueError(
            _(
                "La política de reinicio mensual requiere que el prefijo incluya un token de mes "
                "(*MM* o *MMM*) y uno de año (*YYYY* o *YY*)."
            )
        )


def _update_series_sequence(serie, form):
    from cacao_accounting.database import Sequence, SeriesSequenceMap
    from cacao_accounting.logs import log

    sequence_id = database.session.execute(
        database.select(SeriesSequenceMap.sequence_id).filter_by(naming_series_id=serie.id)
    ).scalar_one_or_none()
    if not sequence_id:
        return
    sequence = database.session.get(Sequence, sequence_id)
    if sequence is not None:
        sequence.current_value = form.current_value.data or 0
        sequence.increment = form.increment.data or 1
        sequence.padding = form.padding.data or 5
        sequence.reset_policy = form.reset_policy.data or "never"
    else:
        log.warning(f"Sequence record not found for sequence_id={sequence_id} on series={serie.id}")


def _update_counter_from_form(counter: Any, form: Any) -> None:
    """Apply form field values to an ExternalCounter instance.

    ``last_used`` is intentionally not applied here: manual changes to the
    last used number require a reason and are recorded by the dedicated
    adjust operation (``adjust_external_counter``), so the general edit form
    keeps it outside the editable surface (#1733).
    """
    counter.company = form.company.data
    counter.name = form.name.data
    counter.counter_type = form.counter_type.data or None
    counter.prefix = form.prefix.data or None
    counter.padding = form.padding.data or 5
    counter.is_active = bool(form.is_active.data)
    counter.description = form.description.data or None


def _sync_counter_naming_series_map(counter: Any, new_naming_series_id: str | None) -> None:
    """Synchronize every SeriesExternalCounterMap row for a counter.

    El modelo es N:M y una cuenta bancaria puede generar una fila por condición;
    actualizar solo la primera perdería mapeos o fallaría con MultipleResultsFound.
    """
    from cacao_accounting.database import SeriesExternalCounterMap

    if counter.naming_series_id == new_naming_series_id:
        return

    counter.naming_series_id = new_naming_series_id
    existing_maps = list(
        database.session.execute(database.select(SeriesExternalCounterMap).filter_by(external_counter_id=counter.id)).scalars()
    )

    if new_naming_series_id:
        if existing_maps:
            for mapping in existing_maps:
                mapping.naming_series_id = new_naming_series_id
        else:
            database.session.add(
                SeriesExternalCounterMap(
                    naming_series_id=new_naming_series_id,
                    external_counter_id=counter.id,
                    priority=0,
                    condition_json=None,
                )
            )
    else:
        for mapping in existing_maps:
            database.session.delete(mapping)
