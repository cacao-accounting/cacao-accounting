# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Escritura de tipos y valores de dimensiones analíticas."""

from collections.abc import Callable
from typing import Any

from cacao_accounting.audit_trail_service import log_create, log_update
from cacao_accounting.database import DimensionType, DimensionValue, Entity, database
from cacao_accounting.dimension_identity import normalize_dimension_value
from cacao_accounting.dimension_service import dimension_value_exists
from cacao_accounting.i18n import _
from cacao_accounting.master_data_authorization import require_master_action


def create_dimension_type(name: str, *, is_active: bool) -> DimensionType:
    """Crea un tipo de dimensión y deja la transacción al llamador."""
    require_master_action("admin", "configurar")
    name = (name or "").strip()
    if not name:
        raise ValueError(_("El nombre del tipo de dimensión es obligatorio."))
    dimension_type = DimensionType(name=name, is_active=is_active)
    database.session.add(dimension_type)
    database.session.flush()
    log_create(dimension_type)
    return dimension_type


def create_dimension_value(
    dimension_type_id: str,
    value: str,
    company: str | None = None,
    *,
    exists: Callable[[str, str, str | None], bool] = dimension_value_exists,
) -> DimensionValue:
    """Crea un valor dimensional con identidad normalizada y referencias válidas."""
    require_master_action("admin", "configurar")
    dimension_type_id = (dimension_type_id or "").strip()
    value = (value or "").strip()
    company = (company or "").strip() or None
    if not dimension_type_id or not value:
        raise ValueError(_("Seleccione un tipo de dimensión y proporcione un valor."))
    try:
        normalized = normalize_dimension_value(value)
    except ValueError as exc:
        raise ValueError(_("Seleccione un tipo de dimensión y proporcione un valor.")) from exc
    dimension_type = database.session.get(DimensionType, dimension_type_id)
    if not dimension_type or not dimension_type.is_active:
        raise ValueError(_("El tipo de dimensión seleccionado no es válido."))
    if company:
        entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
        if not entity or not bool(getattr(entity, "enabled", False)):
            raise ValueError(_("La compañía seleccionada no es válida."))
    if exists(dimension_type_id, normalized, company):
        raise ValueError(_("Ya existe un valor de dimensión con ese nombre en este ámbito."))
    dimension_value = DimensionValue(
        dimension_type_id=dimension_type_id, value=value, normalized_value=normalized, company=company, is_active=True
    )
    database.session.add(dimension_value)
    database.session.flush()
    log_create(dimension_value)
    return dimension_value


def toggle_dimension(target: DimensionType | DimensionValue) -> None:
    """Cambia el estado de la dimensión identificada y registra el actor."""
    require_master_action("admin", "configurar")
    before: dict[str, Any] = {column.name: getattr(target, column.name) for column in target.__table__.columns}
    target.is_active = not target.is_active
    after = {column.name: getattr(target, column.name) for column in target.__table__.columns}
    log_update(target, before=before, after=after)
