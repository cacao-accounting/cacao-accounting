# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Moreno Reyes
"""Unicidad y resolución de valores dimensionales por compañía (#1340)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import aliased

from cacao_accounting.database import DimensionValue, database
from cacao_accounting.dimension_identity import normalize_dimension_value


def dimension_value_exists(dimension_type_id: str, normalized_value: str, company: str | None) -> bool:
    """Indica si la clave ya existe en el ámbito, incluso si está inactiva."""
    statement = select(DimensionValue.id).where(
        DimensionValue.dimension_type_id == dimension_type_id,
        DimensionValue.normalized_value == normalized_value,
    )
    if company is None:
        statement = statement.where(DimensionValue.company.is_(None))
    else:
        statement = statement.where(DimensionValue.company == company)
    return database.session.execute(statement.limit(1)).scalar_one_or_none() is not None


def dimension_values_statement(
    *,
    company_id: str,
    dimension_type_id: str,
    query: str | None = None,
) -> Any:
    """Resuelve opciones activas con precedencia local sobre la global.

    La exclusión del global se calcula en SQL antes de contar o paginar. Un
    local inactivo no oculta el global activo porque no es una opción vigente.
    """
    local = aliased(DimensionValue)
    local_exists = exists(
        select(local.id).where(
            local.dimension_type_id == DimensionValue.dimension_type_id,
            local.normalized_value == DimensionValue.normalized_value,
            local.company == company_id,
            local.is_active.is_(True),
        )
    ).correlate(DimensionValue)
    statement = select(DimensionValue).where(
        DimensionValue.dimension_type_id == dimension_type_id,
        DimensionValue.is_active.is_(True),
        or_(
            DimensionValue.company == company_id,
            and_(DimensionValue.company.is_(None), ~local_exists),
        ),
    )
    if query and query.strip():
        normalized_query = normalize_dimension_value(query)
        statement = statement.where(DimensionValue.normalized_value.contains(normalized_query, autoescape=True))
    return statement.order_by(DimensionValue.value, DimensionValue.normalized_value, DimensionValue.id)
