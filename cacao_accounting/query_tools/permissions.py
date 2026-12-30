# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Validación de permisos, acceso a compañías y módulos para herramientas de consulta."""

from __future__ import annotations

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database import database, Entity, Modules
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.errors import ErrorCode, QueryToolError
from cacao_accounting.i18n import _


def validate_company_access(context: QueryContext, company_id: str) -> None:
    """Verifica que el contexto tenga acceso a la compañía indicada y que esta exista."""
    # Empty company scopes are deliberately fail-closed.  A missing scope must
    # never be interpreted as access to every tenant.
    if not context.allow_all_companies and company_id not in context.company_ids:
        raise QueryToolError(
            code=ErrorCode.COMPANY_ACCESS_DENIED,
            message=_("No tiene acceso a la compañía solicitada."),
            request_id=context.request_id,
        )

    entity = database.session.execute(database.select(Entity.enabled).where(Entity.code == company_id)).one_or_none()

    if not entity:
        raise QueryToolError(
            code=ErrorCode.COMPANY_ACCESS_DENIED,
            message=_("La compañía solicitada no existe."),
            request_id=context.request_id,
        )

    # #1338: una concesión o allowlist que conserva una compañía deshabilitada
    # no debe seguir habilitando consultas sobre ella.
    if entity.enabled is not True:
        raise QueryToolError(
            code=ErrorCode.COMPANY_ACCESS_DENIED,
            message=_("La compañía solicitada no está habilitada."),
            request_id=context.request_id,
        )


def validate_module_active(module_name: str) -> str:
    """Verifica que el módulo indicado exista y se encuentre habilitado."""
    module = database.session.execute(
        database.select(Modules.id, Modules.enabled).where(Modules.module == module_name)
    ).one_or_none()
    if module is None:
        raise QueryToolError(
            code=ErrorCode.MODULE_DISABLED,
            message=_("El módulo '%(module_name)s' no está disponible.") % {"module_name": module_name},
        )
    if not module.enabled:
        raise QueryToolError(
            code=ErrorCode.MODULE_DISABLED,
            message=_("El módulo '%(module_name)s' se encuentra deshabilitado.") % {"module_name": module_name},
        )
    return str(module.id)


def validate_permission(
    context: QueryContext,
    required_permission: str | None,
    required_module: str | None = None,
    company_id: str | None = None,
) -> None:
    """Valida permisos, módulo activo y acceso a compañía de forma combinada."""
    if required_permission and required_permission not in context.permissions:
        raise QueryToolError(
            code=ErrorCode.PERMISSION_DENIED,
            message=_("No tiene permisos para consultar este recurso."),
            request_id=context.request_id,
        )

    if required_module:
        module_id = validate_module_active(required_module)
        if not context.is_service_principal:
            permisos = Permisos(modulo=module_id, usuario=context.user_id)
            if not permisos.autorizado:
                raise QueryToolError(
                    code=ErrorCode.PERMISSION_DENIED,
                    message=_("No tiene permisos para consultar este recurso."),
                    request_id=context.request_id,
                )

    if company_id:
        validate_company_access(context, company_id)
