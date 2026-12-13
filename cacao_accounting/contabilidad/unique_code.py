# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Validacion compartida de codigos unicos por compania.

Los catalogos contables identifican sus registros con un codigo unico dentro
de la compania. Este modulo centraliza la consulta y el mensaje de rechazo
para que la validacion previa del navegador, las rutas de alta y cualquier
otro consumidor apliquen exactamente la misma regla.

Dos reglas conviven en el esquema y el servicio debe explicarlas por separado:

- ``(entity, code)`` es unico en todos los catalogos. Es la regla de negocio.
- ``code`` es ademas unico entre companias en ``unit``, ``book`` y ``project``,
  porque el ledger y el kardex guardan la dimension analitica como codigo:
  ``gl_entry``/``stock_entry``/``petty_cash_*`` referencian ``unit.code`` y
  ``project.code``, y ``comprobante_contable``/``ledger_mapping_rule``/
  ``import_batch`` referencian ``book.code``. Una clave ajena solo puede apuntar
  a una fila, asi que retirar ese indice unico rompe el asiento contable (#2619).
  Mientras esas referencias sean por codigo, el servicio rechaza la colision
  antes de persistir y avisa sin nombrar a la compania propietaria: entregarla
  expondria datos de una entidad que la persona usuaria no tiene autorizada.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import UniqueConstraint, or_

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
CROSS_COMPANY_CODE_MESSAGE = _l("El código %(code)s está en uso en otra compañía.")
INVALID_MODEL_MESSAGE = _l("El tipo de registro no es válido para validar el código.")


def duplicate_code_message(code: str) -> str:
    """Devuelve el mensaje traducido que informa un codigo ya registrado.

    Args:
        code: Codigo que se intento registrar.

    Returns:
        Mensaje listo para mostrar a la persona usuaria.
    """
    return DUPLICATE_CODE_MESSAGE % {"code": code}


def cross_company_code_message(code: str) -> str:
    """Devuelve el aviso para un codigo usado por otra compania.

    El texto informa que el codigo pertenece a otra compania, pero no dice
    cual: revelar el propietario expondria datos de una entidad que la persona
    usuaria puede no tener autorizada.

    Args:
        code: Codigo que se intento registrar.

    Returns:
        Mensaje listo para mostrar a la persona usuaria.
    """
    return CROSS_COMPANY_CODE_MESSAGE % {"code": code}


def _declares_code_unique_globally(model: Any) -> bool:
    """Indica si el esquema reserva el codigo fuera del ambito de la compania.

    Se lee el propio modelo (indice unico o restriccion unica sobre ``code``) en
    lugar de una lista fija, para que el servicio describa el esquema real. El
    catalogo de cuentas y el de centros de costo no declaran unicidad global:
    varias companias operan sobre el mismo catalogo y repetir codigos es valido.

    Args:
        model: Clase del catalogo a inspeccionar.

    Returns:
        ``True`` si el codigo es unico entre companias en ese catalogo.
    """
    table = model.__table__
    if any(index.unique and [column.name for column in index.columns] == ["code"] for index in table.indexes):
        return True
    return any(
        isinstance(constraint, UniqueConstraint) and [column.name for column in constraint.columns] == ["code"]
        for constraint in table.constraints
    )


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


def is_code_used_by_other_company(
    model_key: str,
    entity: str | None,
    code: str | None,
    exclude_id: str | None = None,
) -> bool:
    """Indica si el codigo ya pertenece a una compania distinta de la indicada.

    Es una consulta cruda: no decide si la colision es valida. El catalogo de
    cuentas y el de centros de costo permiten que N companias reutilicen el
    mismo codigo, asi que esa distincion la aplica ``find_code_conflict``.

    Args:
        model_key: Identificador del catalogo a consultar.
        entity: Codigo de la compania que intenta registrar el codigo.
        code: Codigo que se desea registrar.
        exclude_id: Identificador que debe ignorarse durante una edicion.

    Returns:
        ``True`` cuando otra compania ya tiene registrado ese codigo.
    """
    model = resolve_unique_code_model(model_key)
    normalized_code = (code or "").strip()
    if not entity or not normalized_code:
        return False

    # ``NULL <> entity`` no es verdadero en SQL, pero una fila sin compania sigue
    # reservando el codigo en el indice unico global; se cuenta como ocupado para
    # no dejar pasar un alta que moriria en IntegrityError.
    query = database.select(model.id).where(
        model.code == normalized_code,
        or_(model.entity != entity, model.entity.is_(None)),
    )
    if exclude_id:
        query = query.where(model.id != exclude_id)
    return database.session.execute(query.limit(1)).scalar_one_or_none() is not None


def find_code_conflict(
    model_key: str,
    entity: str | None,
    code: str | None,
    exclude_id: str | None = None,
) -> str | None:
    """Devuelve el motivo preciso por el que un codigo no puede registrarse.

    Distingue los dos conflictos posibles para que la persona usuaria sepa que
    hacer: el codigo se repite dentro de su propia compania o esta tomado por
    otra. Solo el segundo aplica en los catalogos cuyo esquema reserva el
    codigo entre companias; en cuentas y centros de costo repetir el codigo es
    valido y nunca se reporta.

    Args:
        model_key: Identificador del catalogo a validar.
        entity: Codigo de la compania propietaria del registro.
        code: Codigo que se desea registrar.
        exclude_id: Identificador que debe ignorarse durante una edicion.

    Returns:
        El mensaje traducido del conflicto, o ``None`` si el codigo es usable.
    """
    normalized_code = (code or "").strip()
    if not entity or not normalized_code:
        return None

    if is_code_taken(model_key, entity, normalized_code, exclude_id=exclude_id):
        return duplicate_code_message(normalized_code)

    if _declares_code_unique_globally(resolve_unique_code_model(model_key)) and is_code_used_by_other_company(
        model_key, entity, normalized_code, exclude_id=exclude_id
    ):
        return cross_company_code_message(normalized_code)
    return None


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
        ValueError: Si el codigo ya existe para la compania o lo usa otra
            compania en un catalogo donde el esquema lo reserva entre
            companias.
    """
    conflict = find_code_conflict(model_key, entity, code, exclude_id=exclude_id)
    if conflict:
        raise ValueError(conflict)


def commit_unique_code(
    model_key: str,
    entity: str | None,
    code: str | None,
    exclude_id: str | None = None,
) -> None:
    """Confirma un alta y traduce una carrera de codigo unico a ``ValueError``.

    La consulta previa y las restricciones unicas de la base cubren el caso
    normal. Si otra transaccion registra el mismo codigo entre la consulta y el
    commit, este helper revierte y devuelve el mensaje de validacion correspondiente
    en lugar de exponer la excepcion cruda de integridad.

    Args:
        model_key: Identificador del catalogo que se esta guardando.
        entity: Codigo de la compania propietaria del registro.
        code: Codigo que se intento registrar.
        exclude_id: Identificador que debe ignorarse durante una edicion.

    Raises:
        ValueError: Si el fallo de integridad corresponde a un codigo duplicado
            en la compania o tomado por otra compania.
    """
    from sqlalchemy.exc import IntegrityError

    try:
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        conflict = find_code_conflict(model_key, entity, code, exclude_id=exclude_id)
        if conflict:
            raise ValueError(conflict) from None
        raise
