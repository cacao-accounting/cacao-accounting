# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Operaciones de maestros contables independientes de Flask y de HTTP.

Los servicios de este módulo reciben datos explícitos (normalmente el mapeo del
formulario o valores ya tipados), autorizan usando la identidad confiable del
actor actual, validan las reglas de negocio que comparten la web y los
consumidores internos, escriben en la sesión SQLAlchemy y registran auditoría.
El llamador conserva la propiedad de la transacción: estos servicios no hacen
``commit`` ni ``rollback``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import or_

from cacao_accounting.audit_trail_service import log_create, log_create_snapshot, log_update
from cacao_accounting.contabilidad.currency_guard import CurrencyGuard, CurrencyGuardError
from cacao_accounting.contabilidad.services import (
    _account_descendant_codes,
    _ensure_single_default_cost_center,
    _lock_account_row,
    _lock_cost_center,
    _lock_cost_center_companies,
    _validate_account_parent,
    _validate_accounting_period_range,
    _validate_active_entity_submission,
    _validate_cost_center_parent,
    _validate_entity_can_be_deactivated,
)
from cacao_accounting.contabilidad.unique_code import ensure_unique_code
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Book,
    CostCenter,
    Currency,
    Entity,
    ExchangeRate,
    ExternalCounter,
    FiscalYear,
    NamingSeries,
    Project,
    Sequence,
    SeriesExternalCounterMap,
    SeriesSequenceMap,
    Unit,
    User,
    database,
)
from cacao_accounting.database.helpers import check_hierarchy_cycle, update_hierarchy_attributes
from cacao_accounting.fiscal_calendar import validate_fiscal_year_range
from cacao_accounting.i18n import _
from cacao_accounting.master_data_authorization import require_master_action, require_master_company_action
from cacao_accounting.runtime_mode import force_single_entity, is_desktop_mode

_ENTITY_TYPE_CHOICES = frozenset(
    {
        "journal_entry",
        "exchange_revaluation",
        "sales_invoice",
        "purchase_invoice",
        "import_landed_cost",
        "payment_entry",
        "stock_entry",
        "purchase_order",
        "purchase_receipt",
        "purchase_request",
        "purchase_quotation",
        "supplier_quotation",
        "sales_order",
        "sales_request",
        "sales_quotation",
        "delivery_note",
        "bank_payment",
        "bank_receipt",
        "bank_transfer",
        "bank_debit_note",
        "bank_credit_note",
    }
)
_RESET_POLICY_CHOICES = frozenset({"never", "yearly", "monthly"})
_STATUS_LABELS = frozenset({"activo", "inactivo"})
_COST_CENTER_POSTABLE_FIELDS = ("active", "enabled")


class EntityDeactivationError(ValueError):
    """La entidad no puede desactivarse sin dejar la instalación sin compañía."""


def _snapshot(record: Any) -> dict[str, Any]:
    """Copia los valores actuales de las columnas del registro para auditoría."""
    return {str(column.name): getattr(record, column.name) for column in record.__table__.columns}


def _present(values: Mapping[str, Any], *keys: str) -> bool:
    """Indica si alguna de las claves está presente en el mapeo recibido."""
    return any(key in values for key in keys)


def _raw(values: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    """Devuelve el primer valor presente para las claves indicadas."""
    for key in keys:
        if key in values:
            return values.get(key)
    return default


def _clean_text(value: Any) -> str:
    """Normaliza un valor escalar a cadena sin espacios en los extremos."""
    return "" if value is None else str(value).strip()


def _required_text(
    values: Mapping[str, Any],
    *keys: str,
    current: str | None = None,
    partial: bool = False,
) -> str:
    """Obtiene un texto obligatorio, conservando el actual en edición parcial."""
    if partial and not _present(values, *keys):
        return current or ""
    value = _raw(values, *keys)
    if value is None or not str(value).strip():
        raise ValueError(_("Este campo es obligatorio."))
    return str(value)


def _optional_text(
    values: Mapping[str, Any],
    *keys: str,
    current: str | None = None,
    partial: bool = False,
    none_if_absent: bool = True,
) -> str | None:
    """Obtiene un texto opcional respetando campos omitidos en edición parcial."""
    if partial and not _present(values, *keys):
        return current
    value = _raw(values, *keys)
    if value is None:
        return None
    del none_if_absent
    return str(value)


def _coerce_bool(value: Any) -> bool:
    """Interpreta booleanos de Python y valores de formulario HTML."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in {"", "0", "false", "no", "n", "off"}


def _flag(
    values: Mapping[str, Any],
    *keys: str,
    current: bool = False,
    partial: bool = False,
) -> bool:
    """Devuelve una bandera del formulario, preservando la actual si se omite."""
    if partial and not _present(values, *keys):
        return bool(current)
    return _coerce_bool(_raw(values, *keys))


def _date_value(value: Any, field: str) -> date:
    """Convierte una fecha ISO o un objeto date en fecha de negocio."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None or not str(value).strip():
        raise ValueError(_("El campo %(field)s debe ser una fecha válida.") % {"field": field})
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError(_("El campo %(field)s debe ser una fecha válida.") % {"field": field}) from exc


def _optional_date(value: Any, field: str) -> date | None:
    """Convierte una fecha opcional vacía o inválida al contrato de dominio."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _date_value(value, field)


def _int_value(value: Any, field: str, *, default: int | None = None) -> int:
    """Convierte un entero de formulario y rechaza valores no numéricos."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if default is not None:
            return default
        raise ValueError(_("El campo %(field)s debe ser un número válido.") % {"field": field})
    if isinstance(value, bool):
        raise ValueError(_("El campo %(field)s debe ser un número válido.") % {"field": field})
    try:
        if isinstance(value, int):
            return value
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        return int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(_("El campo %(field)s debe ser un número válido.") % {"field": field}) from exc


def _decimal_value(value: Any, field: str) -> Decimal:
    """Convierte un monto/porcentaje del formulario a Decimal finito."""
    if isinstance(value, bool):
        raise ValueError(_("El campo %(field)s debe ser un número válido.") % {"field": field})
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(_("El campo %(field)s debe ser un número válido.") % {"field": field}) from exc
    if not result.is_finite():
        raise ValueError(_("El campo %(field)s debe ser un número finito.") % {"field": field})
    return result


def _log_currency_create(currency: Currency) -> None:
    """Registra la creación de la moneda global conservando el actor por nombre.

    ``AuditTrail.actor_user_id`` referencia a ``user`` con borrado restringido.
    Las monedas son catálogo global sin compañía; para no atar la evidencia a una
    cuenta de usuario que pueda retirarse, se conserva el nombre del actor y su
    identificador en el comentario del evento.
    """
    from cacao_accounting.internal_control_service import audit_actor, current_audit_actor

    actor_id, actor_name = current_audit_actor()
    name = actor_name or "system"
    if not actor_id:
        log_create(currency)
        return
    with audit_actor(None, name):
        log_create(currency, comment=f"actor_user_id={actor_id}")


def _parse_currency_decimals(value: Any) -> int:
    """Valida la precisión decimal con los mensajes del formulario de monedas."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError(_("La precisión decimal es obligatoria."))
    if isinstance(value, bool):
        raise ValueError(_("La precisión decimal debe ser un entero entre 0 y 8."))
    try:
        if isinstance(value, int):
            decimals = value
        elif isinstance(value, float) and value.is_integer():
            decimals = int(value)
        else:
            decimals = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(_("La precisión decimal debe ser un entero entre 0 y 8.")) from exc
    if not 0 <= decimals <= 8:
        raise ValueError(_("La precisión decimal debe ser un entero entre 0 y 8."))
    return decimals


def _validate_max_length(value: str, field: str, maximum: int) -> None:
    """Aplica el límite de longitud con el mensaje genérico traducido."""
    if len(value) > maximum:
        raise ValueError(
            _("El campo %(field)s debe ser texto de hasta %(maximum)s caracteres.") % {"field": field, "maximum": maximum}
        )


def _current_actor_id() -> str | None:
    """Devuelve el identificador del actor confiable resuelto por el core."""
    from cacao_accounting.internal_control_service import current_audit_actor

    actor_id, _actor_name = current_audit_actor()
    return actor_id


def _require_system_admin_actor() -> None:
    """Exige administración del sistema usando el actor confiable, sin HTTP."""
    from cacao_accounting.database import Roles, RolesUser

    actor_id = _current_actor_id()
    user = database.session.get(User, actor_id) if actor_id else None
    if user is None or not bool(user.active):
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
    if getattr(user, "classification", None) == "admin":
        return
    admin_role = database.session.execute(database.select(Roles.id).filter_by(name="admin")).scalar_one_or_none()
    assignment = (
        database.session.execute(
            database.select(RolesUser.id).filter_by(user_id=actor_id, role_id=admin_role, active=True)
        ).scalar_one_or_none()
        if admin_role
        else None
    )
    if assignment is None:
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))


def _require_entity_administration_scope() -> None:
    """Reserva la administración global de compañías al administrador en Cloud."""
    if not is_desktop_mode():
        _require_system_admin_actor()


def _require_series_scope(company: str | None, action: str) -> None:
    """Valida escritura de series/contadores según compañía o ámbito global."""
    require_master_action("accounting", action)
    if company:
        require_master_company_action("accounting", action, [company])
    else:
        _require_system_admin_actor()


def _validate_active_entity(entity: str) -> None:
    """Valida que la compañía exista y esté activa con las reglas compartidas."""
    _validate_active_entity_submission(entity)


def _entity_identity_error(entity: Entity, tax_id: str, company_name: str) -> str | None:
    """Valida identidad mínima y unicidad de la entidad antes de persistir."""
    if not tax_id or not company_name:
        return _("La identificación fiscal y la razón social son obligatorias.")
    conflict = database.session.execute(
        database.select(Entity.code)
        .where(
            or_(Entity.tax_id == tax_id, Entity.company_name == company_name),
            Entity.code != entity.code,
        )
        .limit(1)
    ).scalar_one_or_none()
    if conflict is not None:
        return _("Ya existe otra entidad con esa identificación fiscal o razón social.")
    return None


def _grant_entity_admin_access(company_code: str) -> list[str]:
    """Concede acceso a los administradores activos sobre una compañía nueva."""
    from cacao_accounting.database import Roles, RolesUser, UserCompanyAccess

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
                UserCompanyAccess.company_code == company_code
            )
        ).all()
    }
    granted: list[str] = []
    for user in admin_users:
        key = (user.id, company_code)
        if key not in existing:
            database.session.add(UserCompanyAccess(user_id=user.id, company_code=company_code))
            existing.add(key)
            granted.append(str(user.id))
    return granted


def nueva_entidad(
    values: Mapping[str, Any],
    *,
    catalogo_tipo: str | None = None,
    country: str | None = None,
    idioma: str | None = None,
    catalogo_archivo: str | None = None,
    status: str = "activo",
    default: bool = False,
) -> Entity:
    """Crea una compañía con su configuración, accesos y auditoría en la transacción actual."""
    from cacao_accounting.compras.purchase_reconciliation_service import seed_matching_config_for_company
    from cacao_accounting.setup.service import create_company

    require_master_action("accounting", "crear")
    _require_entity_administration_scope()
    if force_single_entity():
        count = database.session.execute(database.select(database.func.count(Entity.id))).scalar() or 0
        if count >= 1:
            raise ValueError(_("En modo escritorio solo se permite una compañía por base de datos."))

    company_data = {
        "id": _raw(values, "id", "code"),
        "razon_social": _raw(values, "razon_social"),
        "nombre_comercial": _optional_text(values, "nombre_comercial"),
        "id_fiscal": _raw(values, "id_fiscal"),
        "moneda": _raw(values, "moneda", "currency"),
        "pais": _raw(values, "pais", "country"),
        "tipo_entidad": _raw(values, "tipo_entidad"),
        "inicio_anio_fiscal": _optional_date(values.get("inicio_anio_fiscal"), "inicio_anio_fiscal"),
        "fin_anio_fiscal": _optional_date(values.get("fin_anio_fiscal"), "fin_anio_fiscal"),
        "correo_electronico": _raw(values, "correo_electronico", "e_mail"),
        "web": _raw(values, "web"),
        "telefono1": _raw(values, "telefono1"),
        "telefono2": _raw(values, "telefono2"),
        "fax": _raw(values, "fax"),
    }
    catalogo_tipo = catalogo_tipo if catalogo_tipo is not None else _raw(values, "catalogo")
    country = country if country is not None else company_data["pais"]
    idioma = idioma if idioma is not None else _raw(values, "idioma")
    if catalogo_archivo is None:
        catalogo_archivo = _raw(values, "catalogo_origen")
    if catalogo_tipo == "preexistente" and catalogo_archivo == "":
        catalogo_archivo = None

    required_values = [
        company_data["id"],
        company_data["razon_social"],
        company_data["id_fiscal"],
        company_data["moneda"],
        company_data["pais"],
        company_data["tipo_entidad"],
        idioma,
        catalogo_tipo,
    ]
    if any(value is None or (isinstance(value, str) and not value.strip()) for value in required_values):
        raise ValueError(_("Los datos de la entidad son incompletos."))

    entity = create_company(
        company_data,
        catalogo_tipo=catalogo_tipo,
        country=country,
        idioma=idioma,
        catalogo_archivo=catalogo_archivo,
        status=status,
        default=default,
    )
    database.session.flush()
    seed_matching_config_for_company(entity.code)
    granted = _grant_entity_admin_access(entity.code)
    snapshot = _snapshot(entity)
    snapshot["granted_user_ids"] = granted
    log_create_snapshot(entity, snapshot)
    return entity


def editar_entidad(code: str, values: Mapping[str, Any], *, partial: bool = False) -> Entity:
    """Edita una entidad existente, validando identidad y preservando lo omitido."""
    require_master_action("accounting", "editar")
    entity = database.session.execute(database.select(Entity).filter_by(code=code)).scalar_one_or_none()
    if entity is None:
        raise LookupError(_("La entidad indicada no existe."))
    require_master_company_action("accounting", "editar", [entity.code])

    before = _snapshot(entity)
    tax_id = entity.tax_id if partial and not _present(values, "id_fiscal") else _clean_text(_raw(values, "id_fiscal"))
    company_name = (
        entity.company_name if partial and not _present(values, "razon_social") else _clean_text(_raw(values, "razon_social"))
    )
    if not partial or _present(values, "id_fiscal", "razon_social"):
        identity_error = _entity_identity_error(entity, tax_id, company_name)
        if identity_error:
            raise ValueError(identity_error)

    enabled = _flag(values, "habilitado", "enabled", current=bool(entity.enabled), partial=partial)
    if bool(entity.enabled) and not enabled:
        try:
            _validate_entity_can_be_deactivated(entity.code)
        except ValueError as exc:
            raise EntityDeactivationError(str(exc)) from exc

    entity.tax_id = tax_id
    entity.company_name = company_name
    entity.name = _optional_text(values, "nombre_comercial", "name", current=entity.name, partial=partial)
    entity.phone1 = _optional_text(values, "telefono1", "phone1", current=entity.phone1, partial=partial)
    entity.phone2 = _optional_text(values, "telefono2", "phone2", current=entity.phone2, partial=partial)
    entity.e_mail = _optional_text(values, "correo_electronico", "e_mail", current=entity.e_mail, partial=partial)
    entity.fax = _optional_text(values, "fax", current=entity.fax, partial=partial)
    entity.web = _optional_text(values, "web", current=entity.web, partial=partial)
    entity.enabled = enabled
    log_update(entity, before=before, after=_snapshot(entity))
    return entity


def inactivar_entidad(entity_id: str) -> Entity:
    """Inactiva una entidad respetando la regla de al menos una entidad activa."""
    require_master_action("accounting", "editar")
    entity = database.session.get(Entity, entity_id)
    if entity is None:
        raise LookupError(_("La entidad indicada no existe."))
    require_master_company_action("accounting", "editar", [entity.code])
    try:
        _validate_entity_can_be_deactivated(entity.code)
    except ValueError as exc:
        raise EntityDeactivationError(str(exc)) from exc
    before = _snapshot(entity)
    entity.enabled = False
    entity.status = "inactivo"
    log_update(entity, before=before, after=_snapshot(entity))
    return entity


def _require_company_action_any_state(company: str, action: str) -> None:
    """Exige permiso y concesión expresa aunque la compañía esté deshabilitada."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database import UserCompanyAccess
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    actor_id = _current_actor_id()
    if not actor_id:
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=actor_id)
    if not getattr(permissions, action, False):
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
    if permissions.administrador and is_desktop_mode():
        return
    grant = database.session.execute(
        database.select(UserCompanyAccess.id)
        .join(Entity, Entity.code == UserCompanyAccess.company_code)
        .where(UserCompanyAccess.user_id == actor_id, UserCompanyAccess.company_code == company)
    ).scalar_one_or_none()
    if grant is None:
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))


def activar_entidad(entity_id: str) -> Entity:
    """Activa una entidad existente preservando el estado predeterminado."""
    require_master_action("accounting", "editar")
    entity = database.session.get(Entity, entity_id)
    if entity is None:
        raise LookupError(_("La entidad indicada no existe."))
    _require_company_action_any_state(entity.code, "editar")
    before = _snapshot(entity)
    entity.enabled = True
    if entity.status != "predeterminado":
        entity.status = "activo"
    log_update(entity, before=before, after=_snapshot(entity))
    return entity


def predeterminar_entidad(entity_id: str) -> Entity:
    """Marca una entidad como predeterminada y normaliza el resto en la transacción."""
    require_master_action("accounting", "editar")
    _require_entity_administration_scope()
    entities = database.session.execute(database.select(Entity).with_for_update()).scalars().all()
    target = next((entity for entity in entities if entity.id == entity_id), None)
    if target is None:
        raise LookupError(_("La entidad indicada no existe."))
    snapshots = {entity.id: _snapshot(entity) for entity in entities}
    for entity in entities:
        entity.default = entity.id == entity_id
        if entity.id == entity_id:
            entity.status = "default"
        elif entity.status == "default":
            entity.status = "activo"
        after = _snapshot(entity)
        if after != snapshots[entity.id]:
            log_update(entity, before=snapshots[entity.id], after=after)
    return target


def nueva_moneda(values: Mapping[str, Any]) -> Currency:
    """Crea una moneda aplicando unicidad y las reglas de predeterminada activa."""
    require_master_action("accounting", "crear")
    code = _required_text(values, "code", "codigo")
    _validate_max_length(code, "Código", 10)
    name = _required_text(values, "name", "nombre")
    decimals = _parse_currency_decimals(_raw(values, "decimals"))
    active = _flag(values, "active", "activa")
    default = _flag(values, "default", "predeterminada")
    existing = database.session.execute(database.select(Currency.id).filter_by(code=code)).scalar_one_or_none()
    if existing is not None:
        raise ValueError(_("El código de moneda ya existe."))
    currency = Currency(code=code, name=name, decimals=decimals)
    try:
        CurrencyGuard().apply_currency_create(currency, active=active, default=default)
    except CurrencyGuardError as exc:
        raise ValueError(str(exc)) from exc
    database.session.add(currency)
    database.session.flush()
    _log_currency_create(currency)
    return currency


def _validate_currency_edit(currency: Currency, *, name: str, decimals: int, active: bool, default: bool) -> None:
    """Valida reglas de edición antes de mutar la moneda o sus pares."""
    if default and not active:
        raise ValueError(_("La moneda predeterminada del sistema debe permanecer activa."))
    if not active:
        CurrencyGuard().assert_can_deactivate(currency)
    _parse_currency_decimals(decimals)


def editar_moneda(code: str, values: Mapping[str, Any], *, partial: bool = False) -> Currency:
    """Edita una moneda y normaliza la predeterminada sin confirmar la transacción."""
    require_master_action("accounting", "editar")
    currency = database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none()
    if currency is None:
        raise LookupError(_("La moneda indicada no existe."))
    before = _snapshot(currency)
    name = _required_text(values, "name", "nombre", current=currency.name, partial=partial)
    decimals = (
        currency.decimals
        if partial and not _present(values, "decimals")
        else _parse_currency_decimals(_raw(values, "decimals"))
    )
    active = _flag(values, "active", "activa", current=bool(currency.active), partial=partial)
    default = _flag(values, "default", "predeterminada", current=bool(currency.default), partial=partial)
    saved = (currency.name, currency.decimals, currency.active, currency.default)
    currency.name = name
    currency.decimals = decimals
    try:
        _validate_currency_edit(currency, name=name, decimals=decimals, active=active, default=default)
        CurrencyGuard().apply_currency_edit(currency, active=active, default=default)
    except (CurrencyGuardError, ValueError) as exc:
        currency.name, currency.decimals, currency.active, currency.default = saved
        raise ValueError(str(exc)) from exc
    log_update(currency, before=before, after=_snapshot(currency))
    return currency


def currency_toggle_active(code: str) -> Currency:
    """Habilita o deshabilita una moneda protegiendo la predeterminada y su uso."""
    require_master_action("accounting", "editar")
    currency = database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none()
    if currency is None:
        raise LookupError(_("La moneda indicada no existe."))
    before = _snapshot(currency)
    if bool(currency.active):
        try:
            CurrencyGuard().assert_can_deactivate(currency)
        except CurrencyGuardError as exc:
            raise ValueError(str(exc)) from exc
        currency.active = False
    else:
        currency.active = True
    log_update(currency, before=before, after=_snapshot(currency))
    return currency


def _unit_field_values(values: Mapping[str, Any], unit: Unit | None, partial: bool) -> tuple[str, str, str, bool, str | None]:
    """Construye y valida los campos de una unidad de negocio."""
    editable = partial and unit is not None
    code = unit.code if unit is not None else _required_text(values, "id", "code")
    name = _required_text(values, "nombre", "name", current=unit.name if unit else None, partial=editable)
    entity = _required_text(values, "entidad", "entity", current=unit.entity if unit else None, partial=editable)
    enabled = _flag(values, "habilitado", "enabled", current=bool(unit.enabled) if unit else False, partial=editable)
    if partial and unit is not None and not _present(values, "parent_id", "padre"):
        parent_id = unit.parent_id
    else:
        parent_id = _raw(values, "parent_id", "padre") or None
    return code, name, entity, enabled, parent_id


def nueva_unidad(values: Mapping[str, Any]) -> Unit:
    """Crea una unidad de negocio validando compañía, código y jerarquía."""
    require_master_action("accounting", "crear")
    code, name, entity, enabled, parent_id = _unit_field_values(values, None, False)
    require_master_company_action("accounting", "crear", [entity])
    _validate_active_entity(entity)
    ensure_unique_code("unit", entity, code)
    check_hierarchy_cycle(Unit, None, parent_id, entity=entity)
    unit = Unit(code=code, name=name, entity=entity, status="activo", enabled=enabled, parent_id=parent_id)
    database.session.add(unit)
    database.session.flush()
    update_hierarchy_attributes(unit)
    log_create_snapshot(unit, _snapshot(unit))
    return unit


def editar_unidad(unit_id: str, values: Mapping[str, Any], *, partial: bool = False) -> Unit:
    """Edita una unidad sin permitir cambiar su compañía y revalida la jerarquía."""
    require_master_action("accounting", "editar")
    unit = database.session.get(Unit, unit_id)
    if unit is None:
        raise LookupError(_("La unidad no existe."))
    require_master_company_action("accounting", "editar", [unit.entity])
    _code, name, entity, enabled, parent_id = _unit_field_values(values, unit, partial)
    if entity != unit.entity:
        require_master_company_action("accounting", "editar", [entity])
    _validate_active_entity(entity)
    if entity != unit.entity:
        raise ValueError(_("La compañía de una unidad de negocio no puede cambiarse después de crearla."))
    check_hierarchy_cycle(Unit, unit.id, parent_id, entity=entity, current_entity=unit.entity)
    before = _snapshot(unit)
    unit.name = name
    unit.entity = entity
    unit.enabled = enabled
    unit.parent_id = parent_id
    update_hierarchy_attributes(unit)
    log_update(unit, before=before, after=_snapshot(unit))
    return unit


def _validate_book_currency(currency_code: str | None, status: str, *, creating: bool) -> None:
    """Valida la moneda del libro según su estado activo o inactivo."""
    try:
        if status == "activo":
            message = (
                _("No se puede crear un libro activo con una moneda inactiva.")
                if creating
                else _("No se puede activar un libro con una moneda inactiva.")
            )
            CurrencyGuard().validate_active_currency(currency_code, message)
        else:
            CurrencyGuard().get_currency(currency_code)
    except CurrencyGuardError as exc:
        raise ValueError(str(exc)) from exc


def nuevo_libro(values: Mapping[str, Any]) -> Book:
    """Crea un libro contable con código único y moneda válida para su estado."""
    require_master_action("accounting", "crear")
    code = _required_text(values, "id", "code")
    name = _required_text(values, "nombre", "name")
    entity = _required_text(values, "entidad", "entity")
    currency_code = _required_text(values, "moneda", "currency")
    status = _clean_text(_raw(values, "estado", "status", default="activo")) or "activo"
    if status not in _STATUS_LABELS:
        raise ValueError(_("Seleccione una opción válida de la lista."))
    require_master_company_action("accounting", "crear", [entity])
    _validate_active_entity(entity)
    ensure_unique_code("book", entity, code)
    _validate_book_currency(currency_code, status, creating=True)
    book = Book(code=code, name=name, entity=entity, currency=currency_code, status=status)
    database.session.add(book)
    database.session.flush()
    log_create(book)
    return book


def _book_history_queries(book: Book) -> tuple[Any, ...]:
    """Construye las consultas de evidencia que impiden cambiar contexto del libro."""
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

    return (
        database.select(GLEntry.id).filter_by(ledger_id=book.id),
        database.select(ExchangeRevaluationItem.id).filter_by(ledger_id=book.id),
        database.select(Budget.id).filter_by(ledger_id=book.id),
        database.select(RecurringJournalTemplate.id).where(
            or_(
                RecurringJournalTemplate.ledger_id == book.id,
                RecurringJournalTemplate.ledger_id == book.code,
            )
        ),
        database.select(RecurringJournalApplication.id).where(
            or_(
                RecurringJournalApplication.ledger_id == book.id,
                RecurringJournalApplication.ledger_id == book.code,
            )
        ),
        database.select(ComprobanteContable.id).filter_by(book=book.code),
        database.select(LedgerMappingRule.id).where(
            or_(LedgerMappingRule.source_book == book.code, LedgerMappingRule.target_book == book.code),
            LedgerMappingRule.is_active.is_(True),
        ),
        database.select(PeriodCloseRun.id).filter_by(company=book.entity),
    )


def editar_libro(code: str, values: Mapping[str, Any], *, partial: bool = False) -> Book:
    """Edita un libro y bloquea cambios de contexto si ya tiene historial contable."""
    require_master_action("accounting", "editar")
    book = database.session.execute(database.select(Book).filter_by(code=code)).scalar_one_or_none()
    if book is None:
        raise LookupError(_("El libro contable no existe o no está activo."))
    require_master_company_action("accounting", "editar", [book.entity])
    name = _required_text(values, "nombre", "name", current=book.name, partial=partial)
    entity = _required_text(values, "entidad", "entity", current=book.entity, partial=partial)
    currency_code = _required_text(values, "moneda", "currency", current=book.currency, partial=partial)
    status = _required_text(values, "estado", "status", current=book.status, partial=partial)
    if status not in _STATUS_LABELS:
        raise ValueError(_("Seleccione una opción válida de la lista."))
    if entity != book.entity:
        require_master_company_action("accounting", "editar", [entity])
    _validate_active_entity(entity)
    _validate_book_currency(currency_code, status, creating=False)
    if any(database.session.execute(query.limit(1)).scalar_one_or_none() for query in _book_history_queries(book)):
        raise ValueError(
            _(
                "No se puede cambiar compañía o moneda de un libro con historial contable; "
                "cree un libro nuevo para ese contexto."
            )
        )
    before = _snapshot(book)
    book.name = name
    book.entity = entity
    book.currency = currency_code
    book.status = status
    log_update(book, before=before, after=_snapshot(book))
    return book


def _validate_account_classification(classification: str | None) -> None:
    """Valida la clasificación de una cuenta contra el dominio de reportes."""
    if not classification:
        return
    from cacao_accounting.reportes.services import account_classification_is_known

    if not account_classification_is_known(classification):
        raise ValueError(_("Clasificación no permitida para cuentas contables."))


def _validate_account_type(account_type: str | None) -> None:
    """Valida el tipo de cuenta contra las opciones del formulario contable."""
    if not account_type:
        return
    from cacao_accounting.contabilidad.forms import ACCOUNT_TYPE_CHOICES

    allowed = {value for value, _label in ACCOUNT_TYPE_CHOICES if value}
    if account_type not in allowed:
        raise ValueError(_("Tipo de cuenta no permitido para cuentas contables."))


def _account_params(values: Mapping[str, Any], account: Accounts | None, partial: bool) -> dict[str, Any]:
    """Construye los campos candidatos de una cuenta contable."""
    editable = partial and account is not None
    code = _required_text(values, "code", "codigo", current=account.code if account else None, partial=editable)
    name = _required_text(values, "name", "nombre", current=account.name if account else None, partial=editable)
    entity = _required_text(values, "entidad", "entity", current=account.entity if account else None, partial=editable)
    group = _flag(values, "grupo", "group", current=bool(account.group) if account else False, partial=editable)
    parent_ref = (
        account.parent if editable and not _present(values, "padre", "parent") else (_raw(values, "padre", "parent") or None)
    )
    classification = (
        account.classification
        if editable and not _present(values, "clasificacion", "classification")
        else (_clean_text(_raw(values, "clasificacion", "classification")) or None)
    )
    account_type = (
        account.account_type
        if editable and not _present(values, "account_type", "tipo_cuenta")
        else (_clean_text(_raw(values, "account_type", "tipo_cuenta")) or None)
    )
    currency = (
        account.currency
        if editable and not _present(values, "currency", "moneda")
        else (_clean_text(_raw(values, "currency", "moneda")) or None)
    )
    active = _flag(values, "activo", "active", current=bool(account.active) if account else False, partial=editable)
    return {
        "code": code,
        "name": name,
        "entity": entity,
        "group": group,
        "parent_ref": parent_ref,
        "classification": classification,
        "account_type": account_type,
        "currency": currency,
        "active": active,
    }


def nueva_cuenta(values: Mapping[str, Any]) -> Accounts:
    """Crea una cuenta contable con jerarquía, moneda y clasificación validadas."""
    require_master_action("accounting", "crear")
    params = _account_params(values, None, False)
    entity = params["entity"]
    require_master_company_action("accounting", "crear", [entity])
    _validate_active_entity(entity)
    ensure_unique_code("account", entity, params["code"])
    _validate_account_classification(params["classification"])
    _validate_account_type(params["account_type"])
    if params["currency"]:
        try:
            CurrencyGuard().validate_active_currency(params["currency"])
        except CurrencyGuardError as exc:
            raise ValueError(str(exc)) from exc
    from cacao_accounting.default_scope import lock_default_scope

    lock_default_scope("account_hierarchy", entity)
    parent_code = _validate_account_parent(entity, params["parent_ref"], for_update=True)
    account = Accounts(
        entity=entity,
        code=params["code"],
        name=params["name"],
        group=params["group"],
        parent=parent_code,
        currency=params["currency"],
        classification=params["classification"],
        type_=None,
        account_type=params["account_type"],
        active=params["active"],
        enabled=params["active"],
    )
    database.session.add(account)
    database.session.flush()
    log_create(account)
    return account


def _validate_account_currency_change(account: Accounts, currency_code: str | None) -> None:
    """Impide cambiar la moneda de una cuenta con banco o movimientos históricos."""
    if account.currency == currency_code:
        return
    from cacao_accounting.database import BankAccount, GLEntry

    has_bank = database.session.execute(
        database.select(BankAccount.id).where(BankAccount.gl_account_id == account.id).limit(1)
    ).scalar_one_or_none()
    has_gl = database.session.execute(
        database.select(GLEntry.id).where(GLEntry.account_id == account.id).limit(1)
    ).scalar_one_or_none()
    if has_bank or has_gl:
        raise ValueError(
            _("No se puede cambiar la moneda de una cuenta con cuentas bancarias o movimientos contables asociados.")
        )


def _validate_account_type_change(account: Accounts, account_type: str | None) -> None:
    """Impide reclasificar una cuenta con movimientos contables publicados."""
    if account.account_type == account_type:
        return
    from cacao_accounting.database import GLEntry

    has_gl = database.session.execute(
        database.select(GLEntry.id)
        .where(
            GLEntry.company == account.entity,
            or_(GLEntry.account_id == account.id, GLEntry.account_code == account.code),
        )
        .limit(1)
    ).scalar_one_or_none()
    if has_gl:
        raise ValueError(_("No se puede cambiar el tipo de una cuenta con movimientos contables asociados."))


def editar_cuenta(account_id: str, values: Mapping[str, Any], *, partial: bool = False) -> Accounts:
    """Edita una cuenta bajo los bloqueos de jerarquía y las reglas de historial."""
    require_master_action("accounting", "editar")
    account = database.session.get(Accounts, account_id)
    if account is None:
        raise LookupError(_("La cuenta contable no existe o no está activa."))
    require_master_company_action("accounting", "editar", [account.entity])
    params = _account_params(values, account, partial)
    if params["entity"] != account.entity:
        require_master_company_action("accounting", "editar", [params["entity"]])
    _validate_active_entity(params["entity"])
    if params["entity"] != account.entity:
        raise ValueError(_("La compañía de una cuenta contable no puede cambiarse después de crearla."))
    _validate_account_classification(params["classification"])
    _validate_account_type(params["account_type"])
    from cacao_accounting.default_scope import lock_default_scope

    lock_default_scope("account_hierarchy", account.entity)
    locked = _lock_account_row(account.entity, account.id)
    if locked is None:
        raise LookupError(_("La cuenta contable no existe o no está activa."))
    account = locked
    if params["currency"] and params["currency"] != account.currency:
        try:
            CurrencyGuard().validate_active_currency(params["currency"])
        except CurrencyGuardError as exc:
            raise ValueError(str(exc)) from exc
    _validate_account_currency_change(account, params["currency"])
    _validate_account_type_change(account, params["account_type"])
    parent_code = _validate_account_parent(
        params["entity"],
        params["parent_ref"],
        current_code=account.code,
        for_update=True,
    )
    if account.group and not params["group"] and _account_descendant_codes(account.entity, account.code, for_update=True):
        raise ValueError(_("No se puede quitar la condición de grupo porque la cuenta tiene cuentas hijas."))
    before = _snapshot(account)
    account.name = params["name"]
    account.group = params["group"]
    account.parent = parent_code
    account.currency = params["currency"]
    account.classification = params["classification"]
    account.account_type = params["account_type"]
    account.active = params["active"]
    account.enabled = params["active"]
    log_update(account, before=before, after=_snapshot(account))
    return account


def _cost_center_has_other_active(entity: str, exclude_id: Any) -> bool:
    """Indica si la compañía conserva otro centro activo, habilitado y no grupo."""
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


def _cost_center_has_children(entity: str, center_code: str) -> bool:
    """Comprueba la existencia de hijos directos bajo el bloqueo compartido."""
    from cacao_accounting.contabilidad.services import _cost_center_has_children as has_children

    return has_children(entity, center_code)


def _validate_cost_center_hierarchy_edit(record: CostCenter, entity: str, group: bool) -> None:
    """Valida que un cambio de compañía o grupo no deje hijos inconsistentes."""
    hierarchy_change = entity != record.entity or (bool(record.group) and not group)
    if not hierarchy_change or not _cost_center_has_children(record.entity, record.code):
        return
    if entity != record.entity:
        raise ValueError(_("No se puede cambiar la compañía de un centro de costos porque tiene centros hijos."))
    raise ValueError(_("No se puede quitar la condición de grupo porque el centro de costos tiene centros hijos."))


def _validate_cost_center_default_edit(
    record: CostCenter,
    *,
    entity: str,
    wants_default: bool,
    postable: bool,
) -> None:
    """Valida la coherencia del centro predeterminado antes de mutar el registro."""
    if wants_default and not postable:
        raise ValueError(_("El centro de costo predeterminado debe estar activo y no ser de grupo."))
    if bool(record.default) and record.entity == entity and not wants_default:
        raise ValueError(_("La compañía debe conservar un centro de costo predeterminado."))
    if bool(record.default) and record.entity == entity and wants_default and not postable:
        raise ValueError(_("No se puede desactivar o convertir en grupo el único centro de costo predeterminado."))
    if bool(record.default) and record.entity != entity and not _cost_center_has_other_active(record.entity, record.id):
        raise ValueError(_("No se puede mover el único centro de costo predeterminado de la compañía."))


def nuevo_centro_costo(values: Mapping[str, Any]) -> CostCenter:
    """Crea un centro de costo manteniendo la invariante de predeterminado único."""
    require_master_action("accounting", "crear")
    code = _required_text(values, "id", "code")
    name = _required_text(values, "nombre", "name")
    entity = _required_text(values, "entidad", "entity")
    active = _flag(values, "activo", "active")
    group = _flag(values, "grupo", "group")
    wants_default = _flag(values, "predeterminado", "default")
    parent_ref = _raw(values, "padre", "parent") or None
    require_master_company_action("accounting", "crear", [entity])
    _validate_active_entity(entity)
    ensure_unique_code("cost_center", entity, code)
    parent_code = _validate_cost_center_parent(entity, parent_ref)
    _lock_cost_center_companies((entity,))
    center = CostCenter(
        entity=entity,
        code=code,
        name=name,
        active=active,
        enabled=active,
        default=False,
        group=group,
        parent=parent_code,
        status="activo",
    )
    database.session.add(center)
    database.session.flush()
    if wants_default:
        _ensure_single_default_cost_center(entity, preferred_id=center.id)
    else:
        _ensure_single_default_cost_center(entity)
    log_create_snapshot(center, _snapshot(center))
    return center


def _cost_center_params(values: Mapping[str, Any], record: CostCenter, partial: bool) -> dict[str, Any]:
    """Construye los campos candidatos de la edición de un centro de costo."""
    editable = partial
    name = _required_text(values, "nombre", "name", current=record.name, partial=editable)
    if editable and not _present(values, "entidad", "entity"):
        entity = record.entity
    else:
        entity = _required_text(values, "entidad", "entity", current=record.entity, partial=editable)
    active = _flag(values, "activo", "active", current=bool(record.active), partial=editable)
    wants_default = _flag(values, "predeterminado", "default", current=bool(record.default), partial=editable)
    group = _flag(values, "grupo", "group", current=bool(record.group), partial=editable)
    if editable and not _present(values, "padre", "parent"):
        parent_ref = record.parent
    else:
        parent_ref = _raw(values, "padre", "parent") or None
    return {
        "name": name,
        "entity": entity,
        "active": active,
        "wants_default": wants_default,
        "group": group,
        "parent_ref": parent_ref,
    }


def _sync_default_cost_center_after_edit(
    record: CostCenter,
    previous_entity: str,
    entity: str,
    wants_default: bool,
    postable: bool,
) -> None:
    """Normaliza el centro predeterminado tras cambiar compañía o estado."""
    if previous_entity == entity:
        if wants_default:
            record.default = False
            database.session.flush()
            _ensure_single_default_cost_center(entity, preferred_id=record.id)
        else:
            database.session.flush()
            _ensure_single_default_cost_center(entity)
        return
    was_default = bool(record.default)
    record.default = False
    database.session.flush()
    if was_default:
        _ensure_single_default_cost_center(previous_entity)
    if wants_default and postable:
        _ensure_single_default_cost_center(entity, preferred_id=record.id)
        return
    existing_target_default = database.session.execute(
        database.select(CostCenter.id)
        .where(
            CostCenter.entity == entity,
            CostCenter.default.is_(True),
            CostCenter.id != record.id,
        )
        .limit(1)
    ).first()
    if existing_target_default is None:
        _ensure_single_default_cost_center(entity)
    else:
        _ensure_single_default_cost_center(entity, preferred_id=str(existing_target_default[0]))


def editar_centro_costo(
    cost_center_id: str,
    values: Mapping[str, Any],
    *,
    partial: bool = False,
) -> CostCenter:
    """Edita un centro de costo con bloqueos por compañía y sincronización de default."""
    require_master_action("accounting", "editar")
    record = database.session.get(CostCenter, cost_center_id)
    if record is None:
        raise LookupError(_("El centro de costo no existe."))
    require_master_company_action("accounting", "editar", [record.entity])
    params = _cost_center_params(values, record, partial)
    entity = params["entity"]
    if entity != record.entity:
        require_master_company_action("accounting", "editar", [entity])
    _lock_cost_center_companies((record.entity, entity))
    locked = _lock_cost_center(record.entity, record.code)
    if locked is None:
        raise LookupError(_("El centro de costo no existe."))
    record = locked
    _validate_active_entity(entity)
    parent_code = _validate_cost_center_parent(
        entity,
        params["parent_ref"],
        current_code=record.code,
    )
    _validate_cost_center_hierarchy_edit(record, entity, params["group"])
    postable = params["active"] and not params["group"]
    _validate_cost_center_default_edit(
        record,
        entity=entity,
        wants_default=params["wants_default"],
        postable=postable,
    )
    previous_entity = record.entity
    before = _snapshot(record)
    record.name = params["name"]
    record.entity = entity
    record.active = params["active"]
    record.enabled = params["active"]
    record.group = params["group"]
    record.parent = parent_code
    _sync_default_cost_center_after_edit(record, previous_entity, entity, params["wants_default"], postable)
    log_update(record, before=before, after=_snapshot(record))
    return record


def _project_budget_value(values: Mapping[str, Any], project: Project | None, editable: bool) -> Decimal | None:
    """Obtiene y valida el presupuesto opcional de un proyecto."""
    if editable and project is not None and not _present(values, "presupuesto", "budget"):
        return project.budget
    raw_budget = _raw(values, "presupuesto", "budget")
    if raw_budget is None or str(raw_budget).strip() == "":
        return None
    budget_amount = _decimal_value(raw_budget, "presupuesto")
    if budget_amount < 0:
        raise ValueError(_("El campo %(field)s no puede ser negativo.") % {"field": "Presupuesto"})
    return budget_amount


def _project_capitalization_values(
    values: Mapping[str, Any], project: Project | None, editable: bool
) -> tuple[bool, str | None]:
    """Valida la marca de capitalización y su cuenta de activo asociada."""
    capitalizable = _flag(values, "capitalizable", current=bool(project.capitalizable) if project else False, partial=editable)
    if editable and project is not None and not _present(values, "capitalization_account_id"):
        capitalization_account_id = project.capitalization_account_id
    else:
        capitalization_account_id = _raw(values, "capitalization_account_id") or None
    if not capitalizable:
        capitalization_account_id = None
    return capitalizable, capitalization_account_id


def _project_values(values: Mapping[str, Any], project: Project | None, partial: bool) -> dict[str, Any]:
    """Construye y valida los campos candidatos de un proyecto."""
    editable = partial and project is not None
    code = _required_text(values, "id", "code", current=project.code if project else None, partial=editable)
    name = _required_text(values, "nombre", "name", current=project.name if project else None, partial=editable)
    entity = _required_text(values, "entidad", "entity", current=project.entity if project else None, partial=editable)
    if editable and project is not None and not _present(values, "parent_id", "padre"):
        parent_id = project.parent_id
    else:
        parent_id = _raw(values, "parent_id", "padre") or None
    if editable and project is not None and not _present(values, "inicio", "start"):
        start = project.start
    else:
        start = _optional_date(_raw(values, "inicio", "start"), "inicio")
    if editable and project is not None and not _present(values, "fin", "end"):
        end = project.end
    else:
        end = _optional_date(_raw(values, "fin", "end"), "fin")
    budget_amount = _project_budget_value(values, project, editable)
    enabled = _flag(values, "habilitado", "enabled", current=bool(project.enabled) if project else False, partial=editable)
    status = project.status if editable and not _present(values, "status") else (_raw(values, "status") or "open")
    if status not in {"open", "closed", "paused"}:
        raise ValueError(_("Seleccione una opción válida de la lista."))
    capitalizable, capitalization_account_id = _project_capitalization_values(values, project, editable)
    return {
        "code": code,
        "name": name,
        "entity": entity,
        "parent_id": parent_id,
        "start": start,
        "end": end,
        "budget_amount": budget_amount,
        "enabled": enabled,
        "status": status,
        "capitalizable": capitalizable,
        "capitalization_account_id": capitalization_account_id,
    }


def _validate_project_capitalization(capitalizable: bool, capitalization_account_id: str | None) -> None:
    """Exige cuenta de activo cuando el proyecto es capitalizable."""
    if capitalizable and not capitalization_account_id:
        raise ValueError(_("La cuenta de activo es obligatoria si el proyecto es capitalizable."))


def nuevo_proyecto(values: Mapping[str, Any]) -> Project:
    """Crea un proyecto validando compañía, fechas, presupuesto y jerarquía."""
    require_master_action("accounting", "crear")
    params = _project_values(values, None, False)
    entity = params["entity"]
    require_master_company_action("accounting", "crear", [entity])
    _validate_active_entity(entity)
    _validate_project_capitalization(params["capitalizable"], params["capitalization_account_id"])
    check_hierarchy_cycle(Project, None, params["parent_id"], entity=entity)
    ensure_unique_code("project", entity, params["code"])
    budget_currency = None
    if params["budget_amount"] is not None:
        try:
            budget_currency = CurrencyGuard().validate_company_functional_currency(entity).code
        except CurrencyGuardError as exc:
            raise ValueError(str(exc)) from exc
    project = Project(
        code=params["code"],
        name=params["name"],
        entity=entity,
        start=params["start"],
        end=params["end"],
        budget=Decimal(str(params["budget_amount"] or 0)),
        budget_currency_code=budget_currency,
        enabled=params["enabled"],
        status=params["status"],
        parent_id=params["parent_id"],
        capitalizable=params["capitalizable"],
        capitalization_account_id=params["capitalization_account_id"],
    )
    database.session.add(project)
    database.session.flush()
    update_hierarchy_attributes(project)
    log_create_snapshot(project, _snapshot(project))
    return project


def editar_proyecto(project_id: str, values: Mapping[str, Any], *, partial: bool = False) -> Project:
    """Edita un proyecto validando fechas, jerarquía y contexto de presupuesto."""
    require_master_action("accounting", "editar")
    project = database.session.get(Project, project_id)
    if project is None:
        raise LookupError(_("El proyecto no existe."))
    require_master_company_action("accounting", "editar", [project.entity])
    params = _project_values(values, project, partial)
    entity = params["entity"]
    if entity != project.entity:
        require_master_company_action("accounting", "editar", [entity])
    _validate_active_entity(entity)
    if entity != project.entity:
        raise ValueError(_("La compañía de un proyecto no puede cambiarse después de crearlo."))
    if params["start"] and params["end"] and params["end"] < params["start"]:
        raise ValueError(_("La fecha fin no puede ser anterior a la fecha inicio."))
    check_hierarchy_cycle(Project, project.id, params["parent_id"], entity=entity, current_entity=project.entity)
    _validate_project_capitalization(params["capitalizable"], params["capitalization_account_id"])
    budget_currency = None
    if params["budget_amount"] is not None:
        try:
            budget_currency = CurrencyGuard().validate_company_functional_currency(entity).code
        except CurrencyGuardError as exc:
            raise ValueError(str(exc)) from exc
    before = _snapshot(project)
    project.name = params["name"]
    project.start = params["start"]
    project.end = params["end"]
    project.budget = Decimal(str(params["budget_amount"] or 0))
    project.budget_currency_code = budget_currency
    project.enabled = params["enabled"]
    project.status = params["status"]
    project.parent_id = params["parent_id"]
    project.capitalizable = params["capitalizable"]
    project.capitalization_account_id = params["capitalization_account_id"]
    update_hierarchy_attributes(project)
    log_update(project, before=before, after=_snapshot(project))
    return project


def _fiscal_year_range_conflicts(
    entity: str,
    start_date: date,
    end_date: date,
    *,
    exclude_fiscal_year_id: str | None = None,
) -> bool:
    """Indica si otro año fiscal de la compañía se superpone con el rango."""
    from cacao_accounting.default_scope import lock_default_scope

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


def fiscal_year_new(values: Mapping[str, Any]) -> FiscalYear:
    """Crea un año fiscal validando rango y superposición en la compañía."""
    require_master_action("accounting", "crear")
    name = _required_text(values, "id", "name")
    entity = _required_text(values, "entidad", "entity")
    start = _date_value(_raw(values, "inicio", "start"), "inicio")
    end = _date_value(_raw(values, "fin", "end"), "fin")
    closed = _flag(values, "cerrado", "is_closed")
    require_master_company_action("accounting", "crear", [entity])
    _validate_active_entity(entity)
    validate_fiscal_year_range(start, end)
    if _fiscal_year_range_conflicts(entity, start, end):
        raise ValueError(_("El rango del año fiscal se superpone con otro año fiscal de la compañía."))
    fiscal_year = FiscalYear(
        entity=entity,
        name=name,
        year_start_date=start,
        year_end_date=end,
        is_closed=closed,
    )
    database.session.add(fiscal_year)
    database.session.flush()
    log_create(fiscal_year)
    return fiscal_year


def fiscal_year_edit(
    fiscal_year_id: str,
    values: Mapping[str, Any],
    *,
    partial: bool = False,
) -> FiscalYear:
    """Edita un año fiscal respetando cierres financieros y rangos no superpuestos."""
    require_master_action("accounting", "editar")
    fiscal_year = database.session.get(FiscalYear, fiscal_year_id)
    if fiscal_year is None:
        raise LookupError(_("El año fiscal indicado no existe."))
    require_master_company_action("accounting", "editar", [fiscal_year.entity])
    name = _required_text(values, "id", "name", current=fiscal_year.name, partial=partial)
    entity = _required_text(values, "entidad", "entity", current=fiscal_year.entity, partial=partial)
    start = (
        fiscal_year.year_start_date
        if partial and not _present(values, "inicio", "start")
        else _date_value(_raw(values, "inicio", "start"), "inicio")
    )
    end = (
        fiscal_year.year_end_date
        if partial and not _present(values, "fin", "end")
        else _date_value(_raw(values, "fin", "end"), "fin")
    )
    closed = _flag(values, "cerrado", "is_closed", current=bool(fiscal_year.is_closed), partial=partial)
    if entity != fiscal_year.entity:
        require_master_company_action("accounting", "editar", [entity])
    _validate_active_entity(entity)
    if entity != fiscal_year.entity:
        raise ValueError(_("La compañía del año fiscal no puede cambiarse."))
    validate_fiscal_year_range(start, end)
    if fiscal_year.financial_closed and not closed:
        raise ValueError(_("No se puede abrir un año con cierre contable realizado."))
    if fiscal_year.financial_closed and (start != fiscal_year.year_start_date or end != fiscal_year.year_end_date):
        raise ValueError(_("No se pueden modificar las fechas de un año con cierre contable realizado."))
    if _fiscal_year_range_conflicts(entity, start, end, exclude_fiscal_year_id=fiscal_year.id):
        raise ValueError(_("El rango del año fiscal se superpone con otro año fiscal de la compañía."))
    before = _snapshot(fiscal_year)
    fiscal_year.name = name
    fiscal_year.year_start_date = start
    fiscal_year.year_end_date = end
    fiscal_year.is_closed = closed
    log_update(fiscal_year, before=before, after=_snapshot(fiscal_year))
    return fiscal_year


def _validate_period_fiscal_year(entity: str, fiscal_year_id: str | None) -> FiscalYear:
    """Valida que el año fiscal exista y pertenezca a la compañía del período."""
    fiscal_year = database.session.get(FiscalYear, fiscal_year_id) if fiscal_year_id else None
    if fiscal_year is None or fiscal_year.entity != entity:
        raise ValueError(_("El año fiscal debe pertenecer a la compañía del período."))
    return fiscal_year


def accounting_period_new(values: Mapping[str, Any]) -> AccountingPeriod:
    """Crea un período contable dentro de un año fiscal compatible y sin solaparse."""
    require_master_action("accounting", "crear")
    entity = _required_text(values, "entidad", "entity")
    fiscal_year_id = _required_text(values, "fiscal_year", "fiscal_year_id")
    name = _required_text(values, "nombre", "name")
    start = _date_value(_raw(values, "inicio", "start"), "inicio")
    end = _date_value(_raw(values, "fin", "end"), "fin")
    enabled = _flag(values, "habilitado", "enabled")
    require_master_company_action("accounting", "crear", [entity])
    _validate_active_entity(entity)
    _validate_period_fiscal_year(entity, fiscal_year_id)
    from cacao_accounting.contabilidad.services import _accounting_period_status_label
    from cacao_accounting.default_scope import lock_default_scope

    lock_default_scope("accounting_period", entity)
    _validate_accounting_period_range(entity, start, end)
    period = AccountingPeriod(
        entity=entity,
        fiscal_year_id=fiscal_year_id,
        name=name,
        status=_accounting_period_status_label(enabled, False),
        enabled=enabled,
        is_closed=False,
        start=start,
        end=end,
    )
    database.session.add(period)
    database.session.flush()
    log_create(period)
    return period


def accounting_period_edit(
    period_id: str,
    values: Mapping[str, Any],
    *,
    partial: bool = False,
) -> AccountingPeriod:
    """Edita un período abierto conservando su estado derivado si no hay cambio real."""
    require_master_action("accounting", "editar")
    period = database.session.get(AccountingPeriod, period_id)
    if period is None:
        raise LookupError(_("El período contable indicado no existe."))
    require_master_company_action("accounting", "editar", [period.entity])
    if period.is_closed:
        raise ValueError(_("El período está cerrado. Reabralo antes de modificar su definición."))
    name = _required_text(values, "nombre", "name", current=period.name, partial=partial)
    entity = _required_text(values, "entidad", "entity", current=period.entity, partial=partial)
    fiscal_year_id = (
        str(period.fiscal_year_id or "")
        if partial and not _present(values, "fiscal_year", "fiscal_year_id")
        else _required_text(values, "fiscal_year", "fiscal_year_id", current=str(period.fiscal_year_id or ""), partial=False)
    )
    start = (
        period.start
        if partial and not _present(values, "inicio", "start")
        else _date_value(_raw(values, "inicio", "start"), "inicio")
    )
    end = period.end if partial and not _present(values, "fin", "end") else _date_value(_raw(values, "fin", "end"), "fin")
    enabled = _flag(values, "habilitado", "enabled", current=bool(period.enabled), partial=partial)
    if entity != period.entity:
        require_master_company_action("accounting", "editar", [entity])
    _validate_active_entity(entity)
    if entity != period.entity:
        raise ValueError(_("La compañía del período no puede cambiarse."))
    _validate_period_fiscal_year(period.entity, fiscal_year_id or None)
    from cacao_accounting.contabilidad.services import _accounting_period_status_label
    from cacao_accounting.default_scope import lock_default_scope

    lock_default_scope("accounting_period", period.entity)
    _validate_accounting_period_range(period.entity, start, end, exclude_id=period.id)
    before = _snapshot(period)
    period.fiscal_year_id = fiscal_year_id or None
    period.name = name
    if bool(period.enabled) != enabled or not period.status:
        period.status = _accounting_period_status_label(enabled, bool(period.is_closed))
    period.enabled = enabled
    period.start = start
    period.end = end
    log_update(period, before=before, after=_snapshot(period))
    return period


def _exchange_rate_conflicts(origin: str, destination: str, rate_date: object, exclude_id: str | None = None) -> bool:
    """Indica si otro registro ocupa el mismo par de monedas y fecha."""
    query = database.select(ExchangeRate.id).where(
        ExchangeRate.origin == origin,
        ExchangeRate.destination == destination,
        ExchangeRate.date == rate_date,
    )
    if exclude_id is not None:
        query = query.where(ExchangeRate.id != exclude_id)
    return database.session.execute(query.limit(1)).scalar_one_or_none() is not None


def _exchange_rate_is_used_in_accounting(rate: ExchangeRate) -> bool:
    """Detecta snapshots GL o de revaloración que dependen de una tasa histórica."""
    from cacao_accounting.database import ExchangeRevaluation, ExchangeRevaluationItem, GLEntry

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


def _validate_exchange_rate_fields(values: Mapping[str, Any], rate: ExchangeRate | None, partial: bool) -> dict[str, Any]:
    """Construye y valida los campos candidatos de una tasa de cambio."""
    editable = partial and rate is not None
    origin = rate.origin if editable and not _present(values, "origin") else _required_text(values, "origin", "origen")
    destination = (
        rate.destination
        if editable and not _present(values, "destination")
        else _required_text(values, "destination", "destino")
    )
    date_value = (
        rate.date
        if editable and not _present(values, "date", "fecha")
        else _date_value(_raw(values, "date", "fecha"), "fecha")
    )
    rate_raw = rate.rate if editable and not _present(values, "rate", "tasa") else _raw(values, "rate", "tasa")
    return {"origin": origin, "destination": destination, "date": date_value, "rate_raw": rate_raw}


def _parse_exchange_rate(rate_raw: Any) -> Decimal:
    """Valida la tasa positiva usando el servicio de importación compartido."""
    from cacao_accounting.contabilidad.exchange_rate_import_service import ExchangeRateImportService

    parsed = rate_raw if isinstance(rate_raw, Decimal) else _decimal_value(rate_raw, "rate")
    rate, error = ExchangeRateImportService.validate_positive_rate(parsed)
    if error:
        raise ValueError(error)
    assert rate is not None
    return rate


def nueva_tasa_cambio(values: Mapping[str, Any]) -> ExchangeRate:
    """Crea una tasa de cambio validando monedas activas, positividad y duplicados."""
    require_master_action("accounting", "crear")
    params = _validate_exchange_rate_fields(values, None, False)
    try:
        CurrencyGuard().validate_active_currency(params["origin"], _("La moneda origen debe existir y estar activa."))
        CurrencyGuard().validate_active_currency(params["destination"], _("La moneda destino debe existir y estar activa."))
    except CurrencyGuardError as exc:
        raise ValueError(str(exc)) from exc
    if params["origin"] == params["destination"]:
        raise ValueError(_("La moneda origen y destino deben ser diferentes."))
    rate = _parse_exchange_rate(params["rate_raw"])
    if _exchange_rate_conflicts(params["origin"], params["destination"], params["date"]):
        raise ValueError(_("Ya existe una tasa de cambio para ese par de monedas y fecha."))
    exchange_rate = ExchangeRate(
        origin=params["origin"],
        destination=params["destination"],
        rate=rate,
        date=params["date"],
    )
    database.session.add(exchange_rate)
    database.session.flush()
    log_create(exchange_rate)
    return exchange_rate


def editar_tasa_cambio(
    rate_id: str,
    values: Mapping[str, Any],
    *,
    partial: bool = False,
) -> ExchangeRate:
    """Edita una tasa bajo bloqueo, protegiendo tasas usadas y colisiones."""
    require_master_action("accounting", "editar")
    exchange_rate = database.session.execute(
        database.select(ExchangeRate).filter_by(id=rate_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if exchange_rate is None:
        raise LookupError(_("La tasa de cambio indicada no existe."))
    params = _validate_exchange_rate_fields(values, exchange_rate, partial)
    try:
        CurrencyGuard().validate_active_currency(params["origin"])
        CurrencyGuard().validate_active_currency(params["destination"])
    except CurrencyGuardError as exc:
        raise ValueError(str(exc)) from exc
    if params["origin"] == params["destination"]:
        raise ValueError(_("La moneda origen y destino deben ser diferentes."))
    rate = _parse_exchange_rate(params["rate_raw"])
    if _exchange_rate_is_used_in_accounting(exchange_rate):
        raise ValueError(
            _("No se puede editar una tasa que ya fue utilizada en contabilidad; " "registre una nueva tasa correctiva.")
        )
    if _exchange_rate_conflicts(params["origin"], params["destination"], params["date"], exclude_id=rate_id):
        raise ValueError(_("Ya existe una tasa de cambio para ese par de monedas y fecha."))
    before = _snapshot(exchange_rate)
    exchange_rate.origin = params["origin"]
    exchange_rate.destination = params["destination"]
    exchange_rate.rate = rate
    exchange_rate.date = params["date"]
    log_update(exchange_rate, before=before, after=_snapshot(exchange_rate))
    return exchange_rate


def _parse_series_int(
    values: Mapping[str, Any],
    field: str,
    default: int,
    editable: bool,
    *,
    minimum: int,
    below_message: str,
    maximum: int | None = None,
) -> int | None:
    """Valida un entero de secuencia respetando la edición parcial."""
    if editable and not _present(values, field):
        return None
    value = _int_value(_raw(values, field), field, default=default)
    if value < minimum:
        raise ValueError(below_message)
    if maximum is not None and value > maximum:
        raise ValueError(_("El campo %(field)s debe ser un número válido.") % {"field": field})
    return value


def _series_sequence_values(values: Mapping[str, Any], editable: bool) -> dict[str, Any]:
    """Obtiene y valida los parámetros de secuencia de una serie."""
    current_value = _parse_series_int(
        values,
        "current_value",
        0,
        editable,
        minimum=0,
        below_message=_("El campo %(field)s no puede ser negativo.") % {"field": "current_value"},
    )
    increment = _parse_series_int(
        values,
        "increment",
        1,
        editable,
        minimum=1,
        below_message=_("El campo %(field)s debe ser mayor que cero.") % {"field": "increment"},
    )
    padding = _parse_series_int(
        values,
        "padding",
        5,
        editable,
        minimum=1,
        maximum=20,
        below_message=_("El campo %(field)s debe ser un número válido.") % {"field": "padding"},
    )
    if editable and not _present(values, "reset_policy"):
        reset_policy = None
    else:
        reset_policy = _clean_text(_raw(values, "reset_policy")) or "never"
        if reset_policy not in _RESET_POLICY_CHOICES:
            raise ValueError(_("Seleccione una opción válida de la lista."))
    return {
        "current_value": current_value,
        "increment": increment,
        "padding": padding,
        "reset_policy": reset_policy,
    }


def _naming_series_values(values: Mapping[str, Any], series: NamingSeries | None, partial: bool) -> dict[str, Any]:
    """Construye y valida los campos candidatos de una serie de numeración."""
    editable = partial and series is not None
    name = _required_text(values, "nombre", "name", current=series.name if series else None, partial=editable)
    entity_type = _required_text(
        values, "entity_type", "tipo_documento", current=series.entity_type if series else None, partial=editable
    )
    if entity_type not in _ENTITY_TYPE_CHOICES:
        raise ValueError(_("Seleccione una opción válida de la lista."))
    if editable and series is not None and not _present(values, "company", "compania"):
        company = series.company
    else:
        company = _clean_text(_raw(values, "company", "compania")) or None
    prefix = _required_text(
        values, "prefix_template", "prefijo", current=series.prefix_template if series else None, partial=editable
    )
    sequence_values = _series_sequence_values(values, editable)
    is_active = _flag(values, "is_active", current=bool(series.is_active) if series else False, partial=editable)
    is_default = _flag(values, "is_default", current=bool(series.is_default) if series else False, partial=editable)
    return {
        "name": name,
        "entity_type": entity_type,
        "company": company,
        "prefix_template": prefix,
        **sequence_values,
        "is_active": is_active,
        "is_default": is_default,
    }


def _naming_series_snapshot(series: NamingSeries) -> dict[str, Any]:
    """Captura la serie y los parámetros de su secuencia asociada."""
    snapshot = _snapshot(series)
    sequence = database.session.execute(
        database.select(Sequence)
        .join(SeriesSequenceMap, SeriesSequenceMap.sequence_id == Sequence.id)
        .where(SeriesSequenceMap.naming_series_id == series.id)
    ).scalar_one_or_none()
    snapshot["sequence"] = _snapshot(sequence) if sequence is not None else None
    return snapshot


def naming_series_new(values: Mapping[str, Any]) -> NamingSeries:
    """Crea una serie con su secuencia inicial y única predeterminada por ámbito."""
    from cacao_accounting.contabilidad.services import validate_monthly_reset_prefix
    from cacao_accounting.document_identifiers import enforce_single_default_series

    require_master_action("accounting", "crear")
    params = _naming_series_values(values, None, False)
    if params["company"]:
        require_master_company_action("accounting", "crear", [params["company"]])
    else:
        _require_system_admin_actor()
    validate_monthly_reset_prefix(params["prefix_template"], params["reset_policy"])
    if params["is_default"]:
        enforce_single_default_series(
            entity_type=params["entity_type"],
            company=params["company"],
            exclude_id=None,
        )
    sequence = Sequence(
        name=f"{params['name']} sequence",
        current_value=params["current_value"] or 0,
        increment=params["increment"] or 1,
        padding=params["padding"] or 5,
        reset_policy=params["reset_policy"] or "never",
    )
    database.session.add(sequence)
    database.session.flush()
    series = NamingSeries(
        name=params["name"],
        entity_type=params["entity_type"],
        company=params["company"],
        prefix_template=params["prefix_template"],
        is_active=params["is_active"],
        is_default=params["is_default"],
    )
    database.session.add(series)
    database.session.flush()
    database.session.add(
        SeriesSequenceMap(
            naming_series_id=series.id,
            sequence_id=sequence.id,
            priority=0,
            condition=None,
        )
    )
    database.session.flush()
    log_create_snapshot(series, _naming_series_snapshot(series))
    return series


def _update_series_sequence(series: NamingSeries, params: Mapping[str, Any]) -> None:
    """Actualiza la secuencia vinculada si la edición recibió nuevos parámetros."""
    from cacao_accounting.logs import log

    sequence_id = database.session.execute(
        database.select(SeriesSequenceMap.sequence_id).filter_by(naming_series_id=series.id)
    ).scalar_one_or_none()
    if not sequence_id:
        return
    sequence = database.session.get(Sequence, sequence_id)
    if sequence is None:
        log.warning(f"Sequence record not found for sequence_id={sequence_id} on series={series.id}")
        return
    if params["current_value"] is not None:
        sequence.current_value = params["current_value"]
    if params["increment"] is not None:
        sequence.increment = params["increment"]
    if params["padding"] is not None:
        sequence.padding = params["padding"]
    if params["reset_policy"] is not None:
        sequence.reset_policy = params["reset_policy"]


def naming_series_edit(series_id: str, values: Mapping[str, Any], *, partial: bool = False) -> NamingSeries:
    """Edita una serie, revalidando prefijo mensual y unicidad de predeterminada."""
    from cacao_accounting.contabilidad.services import validate_monthly_reset_prefix
    from cacao_accounting.default_scope import lock_default_scopes
    from cacao_accounting.document_identifiers import enforce_single_default_series

    require_master_action("accounting", "editar")
    series = database.session.get(NamingSeries, series_id)
    if series is None:
        raise LookupError(_("La serie seleccionada no existe o está inactiva."))
    _require_series_scope(series.company, "editar")
    params = _naming_series_values(values, series, partial)
    if params["company"]:
        require_master_company_action("accounting", "editar", [params["company"]])
    else:
        _require_system_admin_actor()
    effective_reset_policy = params["reset_policy"]
    if effective_reset_policy is None:
        effective_reset_policy = database.session.execute(
            database.select(Sequence.reset_policy)
            .join(SeriesSequenceMap, SeriesSequenceMap.sequence_id == Sequence.id)
            .where(SeriesSequenceMap.naming_series_id == series.id)
        ).scalar_one_or_none()
    validate_monthly_reset_prefix(params["prefix_template"], effective_reset_policy)
    if params["is_default"]:
        lock_default_scopes(
            "naming_series",
            [(series.entity_type, series.company), (params["entity_type"], params["company"])],
        )
        enforce_single_default_series(
            entity_type=params["entity_type"],
            company=params["company"],
            exclude_id=series.id,
        )
    before = _naming_series_snapshot(series)
    series.name = params["name"]
    series.entity_type = params["entity_type"]
    series.company = params["company"]
    series.prefix_template = params["prefix_template"]
    series.is_active = params["is_active"]
    series.is_default = params["is_default"]
    _update_series_sequence(series, params)
    database.session.flush()
    log_update(series, before=before, after=_naming_series_snapshot(series))
    return series


def naming_series_toggle_default(series_id: str) -> NamingSeries:
    """Alterna la serie predeterminada normalizando las demás del mismo ámbito."""
    from cacao_accounting.document_identifiers import enforce_single_default_series

    require_master_action("accounting", "editar")
    series = database.session.get(NamingSeries, series_id)
    if series is None:
        raise LookupError(_("La serie seleccionada no existe o está inactiva."))
    _require_series_scope(series.company, "editar")
    before = _snapshot(series)
    if not bool(series.is_default):
        enforce_single_default_series(
            entity_type=series.entity_type,
            company=series.company,
            exclude_id=series.id,
        )
        series.is_default = True
    else:
        series.is_default = False
    log_update(series, before=before, after=_snapshot(series))
    return series


def naming_series_toggle_active(series_id: str) -> NamingSeries:
    """Activa o desactiva una serie; al desactivarla pierde su condición predeterminada."""
    require_master_action("accounting", "editar")
    series = database.session.get(NamingSeries, series_id)
    if series is None:
        raise LookupError(_("La serie seleccionada no existe o está inactiva."))
    _require_series_scope(series.company, "editar")
    before = _snapshot(series)
    if bool(series.is_active):
        series.is_active = False
        if bool(series.is_default):
            series.is_default = False
    else:
        series.is_active = True
    log_update(series, before=before, after=_snapshot(series))
    return series


def naming_series_delete(series_id: str) -> bool:
    """Elimina una serie únicamente si no tiene identificadores generados."""
    from cacao_accounting.database import GeneratedIdentifierLog

    require_master_action("accounting", "eliminar")
    series = database.session.get(NamingSeries, series_id)
    if series is None:
        raise LookupError(_("La serie seleccionada no existe o está inactiva."))
    _require_series_scope(series.company, "eliminar")
    has_history = (
        database.session.execute(
            database.select(GeneratedIdentifierLog.id)
            .join(SeriesSequenceMap, GeneratedIdentifierLog.sequence_id == SeriesSequenceMap.sequence_id)
            .filter(SeriesSequenceMap.naming_series_id == series_id)
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )
    if has_history:
        return False
    database.session.delete(series)
    return True


def _validate_counter_series(naming_series_id: str | None, company: str) -> None:
    """Valida que la serie asociada exista, esté activa y sea de la compañía."""
    if not naming_series_id:
        return
    series = database.session.get(NamingSeries, naming_series_id)
    if series is None:
        raise LookupError(_("La serie seleccionada no existe o está inactiva."))
    if not bool(series.is_active):
        raise ValueError(_("La serie seleccionada no existe o está inactiva."))
    if series.company and series.company != company:
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))


def _counter_optional_field(values: Mapping[str, Any], field: str, current: Any, editable: bool) -> Any:
    """Preserva un campo opcional omitido o toma el valor enviado."""
    if editable and not _present(values, field):
        return current
    return _raw(values, field)


def _counter_padding(values: Mapping[str, Any], counter: ExternalCounter | None, editable: bool) -> int:
    """Valida el padding del contador preservando el actual en edición parcial."""
    if editable and counter is not None and not _present(values, "padding"):
        return counter.padding
    padding = _int_value(_raw(values, "padding"), "padding", default=5) or 5
    if not 1 <= padding <= 20:
        raise ValueError(_("El campo %(field)s debe ser un número válido.") % {"field": "padding"})
    return padding


def _counter_values(values: Mapping[str, Any], counter: ExternalCounter | None, partial: bool) -> dict[str, Any]:
    """Construye y valida los campos candidatos de un contador externo."""
    editable = partial and counter is not None
    company = _required_text(values, "company", "compania", current=counter.company if counter else None, partial=editable)
    name = _required_text(values, "name", "nombre", current=counter.name if counter else None, partial=editable)
    counter_type = _counter_optional_field(values, "counter_type", counter.counter_type if counter else None, editable)
    prefix = _counter_optional_field(values, "prefix", counter.prefix if counter else None, editable)
    description = _counter_optional_field(values, "description", counter.description if counter else None, editable)
    naming_series_id = _counter_optional_field(
        values, "naming_series_id", counter.naming_series_id if counter else None, editable
    )
    return {
        "company": company,
        "name": name,
        "counter_type": _clean_text(counter_type) or None,
        "prefix": _clean_text(prefix) or None,
        "padding": _counter_padding(values, counter, editable),
        "is_active": _flag(values, "is_active", current=bool(counter.is_active) if counter else False, partial=editable),
        "description": description or None,
        "naming_series_id": _clean_text(naming_series_id) or None,
    }


def _sync_counter_naming_series_map(counter: ExternalCounter, new_naming_series_id: str | None) -> None:
    """Sincroniza todos los mapeos del contador hacia la nueva serie o los elimina."""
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
        return
    for mapping in existing_maps:
        database.session.delete(mapping)


def external_counter_new(values: Mapping[str, Any]) -> ExternalCounter:
    """Crea un contador externo y su vínculo opcional con una serie activa."""
    require_master_action("accounting", "crear")
    params = _counter_values(values, None, False)
    require_master_company_action("accounting", "crear", [params["company"]])
    last_used = _int_value(_raw(values, "last_used"), "last_used", default=0)
    if last_used < 0:
        raise ValueError(_("El campo %(field)s no puede ser negativo.") % {"field": "last_used"})
    _validate_counter_series(params["naming_series_id"], params["company"])
    counter = ExternalCounter(
        company=params["company"],
        name=params["name"],
        counter_type=params["counter_type"],
        prefix=params["prefix"],
        last_used=last_used,
        padding=params["padding"],
        is_active=params["is_active"],
        description=params["description"],
        naming_series_id=params["naming_series_id"],
    )
    database.session.add(counter)
    database.session.flush()
    if params["naming_series_id"]:
        database.session.add(
            SeriesExternalCounterMap(
                naming_series_id=params["naming_series_id"],
                external_counter_id=counter.id,
                priority=0,
                condition_json=None,
            )
        )
    log_create(counter)
    return counter


def external_counter_edit(
    counter_id: str,
    values: Mapping[str, Any],
    *,
    partial: bool = False,
) -> ExternalCounter:
    """Edita los datos del contador; ``last_used`` queda fuera y usa el ajuste auditado."""
    require_master_action("accounting", "editar")
    counter = database.session.get(ExternalCounter, counter_id)
    if counter is None:
        raise LookupError(_("El contador externo indicado no existe."))
    require_master_company_action("accounting", "editar", [counter.company])
    params = _counter_values(values, counter, partial)
    if params["company"] != counter.company:
        require_master_company_action("accounting", "editar", [params["company"]])
    _validate_counter_series(params["naming_series_id"], params["company"])
    before = _snapshot(counter)
    counter.company = params["company"]
    counter.name = params["name"]
    counter.counter_type = params["counter_type"]
    counter.prefix = params["prefix"]
    counter.padding = params["padding"]
    counter.is_active = params["is_active"]
    counter.description = params["description"]
    _sync_counter_naming_series_map(counter, params["naming_series_id"])
    log_update(counter, before=before, after=_snapshot(counter))
    return counter


def external_counter_toggle_active(counter_id: str) -> ExternalCounter:
    """Alterna el estado activo del contador bajo autorización de su compañía."""
    require_master_action("accounting", "editar")
    counter = database.session.get(ExternalCounter, counter_id)
    if counter is None:
        raise LookupError(_("El contador externo indicado no existe."))
    require_master_company_action("accounting", "editar", [counter.company])
    before = _snapshot(counter)
    counter.is_active = not bool(counter.is_active)
    log_update(counter, before=before, after=_snapshot(counter))
    return counter


def _list_values(values: Mapping[str, Any], key: str) -> list[str]:
    """Obtiene una lista de valores compatible con MultiDict y diccionarios."""
    getter = getattr(values, "getlist", None)
    if callable(getter):
        return [str(item) for item in getter(key)]
    raw = values.get(key)
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        return [str(item) for item in raw]
    return [str(raw)]


def guardar_clasificacion_flujo_efectivo(company: str, values: Mapping[str, Any]) -> dict[str, str]:
    """Valida y guarda el mapeo NIC 7 completo de cuentas de una compañía."""
    from cacao_accounting.reportes.cash_flow import get_cash_flow_config_overview, save_cash_flow_mappings

    require_master_action("accounting", "configurar")
    require_master_company_action("accounting", "editar", [company])
    account_ids = _list_values(values, "account_ids")
    if not account_ids:
        raise ValueError(_("No se recibieron cuentas para actualizar la clasificación."))
    overview = get_cash_flow_config_overview(company)
    expected_ids = {str(row["id"]) for row in overview["rows"]}
    if set(account_ids) != expected_ids:
        raise ValueError(_("La clasificación debe enviarse completa para evitar borrados accidentales."))
    if any(values.get(f"section_{account_id}") is None for account_id in account_ids):
        raise ValueError(_("Cada cuenta debe incluir su sección de flujo de efectivo."))
    overrides = {account_id: values.get(f"section_{account_id}") for account_id in account_ids}
    save_cash_flow_mappings(company, overrides)
    return overrides
