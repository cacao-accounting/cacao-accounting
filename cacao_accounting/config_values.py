# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Escritura atómica de valores de configuración clave/valor.

`CacaoConfig.key` es único; la escritura usa el upsert nativo de cada motor
para que dos procesos no dupliquen la clave ni dejen valores divergentes
(#1697). No confirma la transacción: el flujo llamador conserva el control.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SAWarning

from cacao_accounting.database import CacaoConfig, database
from cacao_accounting.i18n import _


def _require_config_key_unique() -> None:
    """Exige el índice único real antes de ejecutar un upsert por motor."""
    table_name = CacaoConfig.__tablename__
    inspector = inspect(database.session.connection())
    if not inspector.has_table(table_name):
        raise RuntimeError(
            _("La base de datos tiene un esquema parcial o inconsistente; restaure un respaldo o inicialice una base nueva.")
        )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SAWarning)
        unique_columns = {
            tuple(constraint.get("column_names") or ()) for constraint in inspector.get_unique_constraints(table_name)
        }
        unique_columns.update(
            tuple(index.get("column_names") or ()) for index in inspector.get_indexes(table_name) if index.get("unique")
        )
    if ("key",) not in unique_columns:
        raise RuntimeError(
            _("La base de datos tiene un esquema parcial o inconsistente; restaure un respaldo o inicialice una base nueva.")
        )


def set_config_value(key: str, value: str) -> None:
    """Inserta o actualiza una clave de configuración de forma atómica."""
    _require_config_key_unique()
    table = CacaoConfig.__table__
    dialect = database.session.get_bind().dialect.name
    match dialect:
        case "sqlite":
            statement: Any = sqlite_insert(table).values(id=_new_id(), key=key, value=value)
            statement = statement.on_conflict_do_update(index_elements=[table.c.key], set_={"value": value})
        case "postgresql":
            statement = postgresql_insert(table).values(id=_new_id(), key=key, value=value)
            statement = statement.on_conflict_do_update(index_elements=[table.c.key], set_={"value": value})
        case "mysql" | "mariadb":
            statement = mysql_insert(table).values(id=_new_id(), key=key, value=value)
            statement = statement.on_duplicate_key_update(value=value)
        case _:
            _set_config_value_portable(key, value)
            return
    from cacao_accounting.internal_control_service import config_value_transition

    with config_value_transition(key):
        database.session.execute(statement)


def get_or_create_config_value(key: str, value_factory: Callable[[], str]) -> str:
    """Devuelve el valor persistido y lo crea solo si la clave no existe.

    La inserción es condicional y atómica: dos procesos que inicializan la
    misma clave no la duplican ni generan valores divergentes; el perdedor
    relee y usa el valor ganador (#1697). No confirma la transacción.
    """
    _require_config_key_unique()
    table = CacaoConfig.__table__
    dialect = database.session.get_bind().dialect.name
    candidate = value_factory()
    from cacao_accounting.internal_control_service import config_value_transition

    with config_value_transition(key):
        match dialect:
            case "sqlite":
                database.session.execute(
                    sqlite_insert(table)
                    .values(id=_new_id(), key=key, value=candidate)
                    .on_conflict_do_nothing(index_elements=[table.c.key])
                )
            case "postgresql":
                database.session.execute(
                    postgresql_insert(table)
                    .values(id=_new_id(), key=key, value=candidate)
                    .on_conflict_do_nothing(index_elements=[table.c.key])
                )
            case "mysql" | "mariadb":
                database.session.execute(
                    mysql_insert(table).values(id=_new_id(), key=key, value=candidate).on_duplicate_key_update(key=table.c.key)
                )
            case _:
                _get_or_create_config_value_portable(key, candidate)
    return _stored_config_value(key)


def _stored_config_value(key: str) -> str:
    """Lee el valor persistido de una clave ya escrita en la transacción."""
    value = database.session.execute(database.select(CacaoConfig.value).filter_by(key=key)).scalar_one_or_none()
    if value is None:
        raise RuntimeError(f"La clave de configuración {key} no quedó persistida.")
    return str(value)


def _get_or_create_config_value_portable(key: str, candidate: str) -> None:
    """Fallback sin atomicidad para motores sin inserción condicional."""
    record = database.session.execute(database.select(CacaoConfig).filter_by(key=key)).scalar_one_or_none()
    if record is None:
        database.session.add(CacaoConfig(key=key, value=candidate))


def _new_id() -> str:
    """Genera un ULID para una fila nueva de configuración."""
    from cacao_accounting.database import obtiene_texto_unico

    return obtiene_texto_unico()


def _set_config_value_portable(key: str, value: str) -> None:
    """Fallback select/insert/update para motores sin upsert soportado."""
    record = database.session.execute(database.select(CacaoConfig).filter_by(key=key)).scalar_one_or_none()
    if record is None:
        database.session.add(CacaoConfig(key=key, value=value))
        return
    record.value = value
