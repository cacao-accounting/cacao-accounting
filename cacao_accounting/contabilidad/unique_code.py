# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Validacion compartida de codigos unicos por compania.

Los catalogos contables identifican sus registros con un codigo unico dentro
de la compania. Este modulo centraliza la consulta y el mensaje de rechazo
para que la validacion previa del navegador, las rutas de alta y cualquier
otro consumidor apliquen exactamente la misma regla.
"""

from __future__ import annotations

from typing import Any

from cacao_accounting.database import Accounts, Book, CostCenter, Project, Unit, database
from cacao_accounting.i18n import _l

UNIQUE_CODE_MODELS: dict[str, Any] = {
    "account": Accounts,
    "cost_center": CostCenter,
    "unit": Unit,
    "book": Book,
    "project": Project,
}

# Traducción diferida: el módulo se importa una sola vez, antes de conocer el
# idioma de cada petición; un gettext eager fijaría el mensaje al locale de arranque.
DUPLICATE_CODE_MESSAGE = _l("El código %(code)s ya existe para esta compañía.")
INVALID_MODEL_MESSAGE = _l("El tipo de registro no es válido para validar el código.")


def duplicate_code_message(code: str) -> str:
    """Devuelve el mensaje traducido que informa un codigo ya registrado.

    Args:
        code: Codigo que se intento registrar.

    Returns:
        Mensaje listo para mostrar a la persona usuaria.
    """
    return DUPLICATE_CODE_MESSAGE % {"code": code}


def resolve_unique_code_model(model_key: str) -> Any:
    """Resuelve el modelo contable asociado a una clave de validacion.

    Args:
        model_key: Identificador del catalogo (``account``, ``cost_center``,
            ``unit``, ``book`` o ``project``).

    Returns:
        La clase del modelo que expone las columnas ``entity`` y ``code``.

    Raises:
        ValueError: Si la clave no corresponde a un catalogo soportado.
    """
    try:
        return UNIQUE_CODE_MODELS[model_key]
    except KeyError as error:
        raise ValueError(INVALID_MODEL_MESSAGE) from error


def is_code_taken(
    model_key: str,
    entity: str | None,
    code: str | None,
    exclude_id: str | None = None,
) -> bool:
    """Indica si el codigo ya esta registrado en la compania indicada.

    Args:
        model_key: Identificador del catalogo a consultar.
        entity: Codigo de la compania propietaria del registro.
        code: Codigo que se desea registrar.
        exclude_id: Identificador que debe ignorarse, por ejemplo el registro
            que se esta editando.

    Returns:
        ``True`` cuando ya existe una fila con ese par compania/codigo.
    """
    model = resolve_unique_code_model(model_key)
    normalized_code = (code or "").strip()
    if not entity or not normalized_code:
        return False

    query = database.select(model.id).where(model.entity == entity, model.code == normalized_code)
    if exclude_id:
        query = query.where(model.id != exclude_id)
    return database.session.execute(query.limit(1)).scalar_one_or_none() is not None


def ensure_unique_code(
    model_key: str,
    entity: str | None,
    code: str | None,
    exclude_id: str | None = None,
) -> None:
    """Rechaza un codigo duplicado antes de intentar persistir el registro.

    Args:
        model_key: Identificador del catalogo a validar.
        entity: Codigo de la compania propietaria del registro.
        code: Codigo que se desea registrar.
        exclude_id: Identificador que debe ignorarse durante una edicion.

    Raises:
        ValueError: Si el codigo ya existe para la compania.
    """
    if is_code_taken(model_key, entity, code, exclude_id=exclude_id):
        raise ValueError(duplicate_code_message((code or "").strip()))


def commit_unique_code(
    model_key: str,
    entity: str | None,
    code: str | None,
    exclude_id: str | None = None,
) -> None:
    """Confirma un alta y traduce una carrera de codigo unico a ``ValueError``.

    La consulta previa y la restriccion unica de la base cubren el caso normal.
    Si otra transaccion registra el mismo codigo entre la consulta y el commit,
    este helper revierte y devuelve el mismo mensaje de validacion en lugar de
    exponer la excepcion cruda de integridad.

    Args:
        model_key: Identificador del catalogo que se esta guardando.
        entity: Codigo de la compania propietaria del registro.
        code: Codigo que se intento registrar.
        exclude_id: Identificador que debe ignorarse durante una edicion.

    Raises:
        ValueError: Si el fallo de integridad corresponde a un codigo duplicado.
    """
    from sqlalchemy.exc import IntegrityError

    try:
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        if is_code_taken(model_key, entity, code, exclude_id=exclude_id):
            raise ValueError(duplicate_code_message((code or "").strip())) from None
        raise
