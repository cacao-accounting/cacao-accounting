# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Decoradores y definición de herramientas de consulta."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Callable
from cacao_accounting.i18n import LazyText, _, _l

_DEFAULT_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": _l("Resultado de consulta de solo lectura; el contenido puede incluir paginación y procedencia."),
    "properties": {
        "items": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "summary": {"type": "object", "additionalProperties": True},
        "page": {"type": "object", "additionalProperties": True},
        "provenance": {"type": "object", "additionalProperties": True},
    },
    "additionalProperties": True,
}


@dataclass(frozen=True)
class QueryTool:
    """Descriptor inmutable de una herramienta de consulta."""

    name: str
    description: LazyText
    required_permission: str | None = None
    required_module: str | None = None
    read_only: bool = True
    handler: Callable[..., Any] | None = None
    parameters_schema: dict[str, Any] = field(default_factory=dict)
    response_schema: dict[str, Any] = field(default_factory=dict)
    max_date_range_months: int | None = None
    needs_company: bool = True


def _validate_read_only(tool: QueryTool) -> None:
    if not tool.read_only:
        raise ValueError(
            _("Tool '%(name)s' must declare read_only=True. Write operations are not allowed in query_tools.")
            % {"name": tool.name}
        )


def query_tool(
    name: str,
    description: LazyText,
    *,
    required_permission: str | None = None,
    required_module: str | None = None,
    parameters_schema: dict[str, Any] | None = None,
    response_schema: dict[str, Any] | None = None,
    max_date_range_months: int | None = None,
    needs_company: bool = True,
) -> Callable[[Callable[..., Any]], QueryTool]:
    """Decorador que registra una función como herramienta de consulta en el registro global."""
    from cacao_accounting.query_tools.registry import registry

    def wrapper(handler: Callable[..., Any]) -> QueryTool:
        from cacao_accounting.query_tools.report_cache import REPORTS, cached_report

        if name in REPORTS and required_permission and required_module:
            handler = cached_report(handler, name, required_permission, required_module)
        tool = QueryTool(
            name=name,
            description=description,
            required_permission=required_permission,
            required_module=required_module,
            read_only=True,
            handler=handler,
            parameters_schema=deepcopy(parameters_schema) if parameters_schema is not None else {},
            response_schema=(deepcopy(response_schema) if response_schema is not None else deepcopy(_DEFAULT_RESPONSE_SCHEMA)),
            max_date_range_months=max_date_range_months,
            needs_company=needs_company,
        )
        _validate_read_only(tool)
        registry.register(tool)
        return tool

    return wrapper
