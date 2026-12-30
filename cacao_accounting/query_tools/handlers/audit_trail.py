# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Handlers de consultas de pista de auditoría de documentos."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import func

from cacao_accounting.audit_trail_service import get_document_timeline_page
from cacao_accounting.database import AuditTrail, database
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.errors import ErrorCode, QueryToolError
from cacao_accounting.query_tools.handlers.dates import parse_iso_date
from cacao_accounting.query_tools.decorators import query_tool
from cacao_accounting.query_tools.pagination import (
    PaginatedResult,
    paginate,
)
from cacao_accounting.query_tools.permissions import validate_permission
from cacao_accounting.i18n import _l


# Los parámetros públicos del handler reflejan el contrato del QueryTool.
# pylint: disable=too-many-arguments
@query_tool(
    name="audit.get_document_timeline",
    description=_l("Obtiene la auditoría de un documento específico."),
    required_permission="audit.reports.read",
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "document_type": {"type": "string"},
            "document_id": {"type": "string"},
            "page": {"type": "integer", "default": 1},
            "page_size": {"type": "integer", "default": 100, "maximum": 500},
        },
        "required": ["company_id", "document_type", "document_id"],
    },
)
def get_document_timeline_handler(
    *,
    context: QueryContext,
    company_id: str,
    document_type: str,
    document_id: str,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Obtiene la línea de tiempo de auditoría de un documento específico."""
    validate_permission(
        context,
        required_permission="audit.reports.read",
        company_id=company_id,
    )

    _page, _page_size = paginate(page, page_size)

    start = (_page - 1) * _page_size
    page_entries, total = get_document_timeline_page(
        document_type,
        document_id,
        company_id,
        offset=start,
        limit=_page_size,
    )

    items = [
        {
            "id": e.id,
            "timestamp": e.timestamp.isoformat() if e.timestamp else None,
            "action": e.action,
            "actor_user_id": e.actor_user_id,
            "actor_name": e.actor_name,
            "comment": e.comment,
            "ip_address": e.ip_address,
            "document_type": e.document_type,
            "document_id": e.document_id,
            "document_no": e.document_no,
        }
        for e in page_entries
    ]

    result = PaginatedResult(
        page=_page,
        page_size=_page_size,
        total_items=total,
        items=items,
    )
    return result.to_dict()


# Los parámetros públicos del handler reflejan el contrato del QueryTool.
# pylint: disable=too-many-arguments
@query_tool(
    name="audit.get_user_activity_summary",
    description=_l("Resume eventos de auditoría por usuario y acción, sin exponer payloads internos."),
    required_permission="audit.reports.read",
    parameters_schema={
        "type": "object",
        "properties": {
            "company_id": {"type": "string"},
            "date_from": {"type": "string", "format": "date"},
            "date_to": {"type": "string", "format": "date"},
            "actor_user_id": {"type": "string"},
            "page": {"type": "integer", "minimum": 1, "default": 1},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
        },
        "required": ["company_id"],
    },
)
def get_user_activity_summary(
    *,
    context: QueryContext,
    company_id: str,
    date_from: str | None = None,
    date_to: str | None = None,
    actor_user_id: str | None = None,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    """Resume eventos de auditoría de una compañía en un rango inclusivo UTC."""
    validate_permission(context, "audit.reports.read", None, company_id)
    current_page, size = paginate(page, page_size)
    query = database.select(
        AuditTrail.actor_user_id,
        AuditTrail.actor_name,
        AuditTrail.action,
        AuditTrail.document_type,
        func.count(AuditTrail.id).label("event_count"),
    ).where(AuditTrail.company == company_id)
    start_at, end_at = _utc_activity_bounds(date_from, date_to)
    if start_at is not None:
        query = query.where(AuditTrail.timestamp >= start_at)
    if end_at is not None:
        query = query.where(AuditTrail.timestamp < end_at)
    if actor_user_id:
        query = query.where(AuditTrail.actor_user_id == actor_user_id)
    query = query.group_by(AuditTrail.actor_user_id, AuditTrail.actor_name, AuditTrail.action, AuditTrail.document_type)
    total = database.session.execute(database.select(func.count()).select_from(query.subquery())).scalar() or 0
    rows = database.session.execute(
        query.order_by(func.count(AuditTrail.id).desc()).offset((current_page - 1) * size).limit(size)
    ).all()
    return {
        "page": {"number": current_page, "size": size, "total_items": total, "has_more": current_page * size < total},
        "items": [
            {
                "actor_user_id": row.actor_user_id,
                "actor_name": row.actor_name,
                "action": row.action,
                "document_type": row.document_type,
                "event_count": row.event_count,
            }
            for row in rows
        ],
        "provenance": {
            "company_id": company_id,
            "filters": {"date_from": date_from, "date_to": date_to, "actor_user_id": actor_user_id},
            "completeness": {"truncated": current_page * size < total, "returned_items": len(rows), "total_items": total},
        },
    }


def _utc_activity_bounds(date_from: str | None, date_to: str | None) -> tuple[datetime | None, datetime | None]:
    """Valida fechas ISO inclusivas y devuelve límites de medianoche UTC para filtrar SQL."""
    start_date = parse_iso_date(date_from)
    end_date = parse_iso_date(date_to)
    if start_date is not None and end_date is not None and start_date > end_date:
        raise QueryToolError(
            code=ErrorCode.INVALID_PARAMETER,
            message=_l("La fecha inicial no puede ser posterior a la fecha final."),
        )

    start_at = datetime.combine(start_date, time.min, tzinfo=timezone.utc) if start_date is not None else None
    end_at = None
    if end_date is not None and end_date < date.max:
        end_at = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=timezone.utc)
    return start_at, end_at
