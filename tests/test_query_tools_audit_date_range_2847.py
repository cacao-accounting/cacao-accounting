# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2847: los filtros de actividad de auditoría enlazan instantes UTC desde el registro."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

import pytest

from cacao_accounting.database import AuditTrail, database
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.handlers import audit_trail
from cacao_accounting.query_tools.registry import registry

TOOL_NAME = "audit.get_user_activity_summary"
COMPANY = "cacao"
ACTOR_NAME = "Audit range #2847"
EVENT_DATE = "2041-01-15"


def _registered_handler() -> Callable[..., Any]:
    """Devuelve el handler de auditoría registrado y valida su procedencia."""
    tool = registry.get(TOOL_NAME)
    assert tool.handler is audit_trail.get_user_activity_summary.handler
    assert tool.handler is not None
    return tool.handler


def _context() -> QueryContext:
    """Construye un contexto de compañía autorizado para la herramienta registrada."""
    return QueryContext(
        user_id="tester",
        company_ids=[COMPANY],
        permissions={"audit.reports.read"},
        is_service_principal=True,
    )


def _audit_event(timestamp: datetime, suffix: str) -> AuditTrail:
    """Crea un evento de auditoría persistible para las pruebas de límites."""
    return AuditTrail(
        company=COMPANY,
        actor_name=ACTOR_NAME,
        action="updated",
        document_type="invoice",
        document_id=f"AUD2847-{suffix}",
        timestamp=timestamp,
    )


@pytest.mark.database
def test_registered_activity_summary_includes_the_full_utc_day(entorno_contable_aislado_o_postgresql):
    """Incluye ambos límites del día seleccionado y excluye los días vecinos."""
    env = entorno_contable_aislado_o_postgresql
    handler = _registered_handler()
    with env.app.app_context():
        database.session.add_all(
            [
                _audit_event(datetime(2041, 1, 14, 23, 59, 59, 999999, tzinfo=timezone.utc), "before"),
                _audit_event(datetime(2041, 1, 15, 0, 0, tzinfo=timezone.utc), "start"),
                _audit_event(datetime(2041, 1, 15, 23, 59, 59, 999999, tzinfo=timezone.utc), "end"),
                _audit_event(datetime(2041, 1, 16, 0, 0, tzinfo=timezone.utc), "after"),
            ]
        )
        database.session.commit()

        result = handler(context=_context(), company_id=COMPANY, date_from=EVENT_DATE, date_to=EVENT_DATE)

    assert result["page"]["total_items"] == 1
    assert result["items"] == [
        {
            "actor_user_id": None,
            "actor_name": ACTOR_NAME,
            "action": "updated",
            "document_type": "invoice",
            "event_count": 2,
        }
    ]

    with env.app.app_context():
        filtered = handler(
            context=_context(),
            company_id=COMPANY,
            date_from=EVENT_DATE,
            date_to=EVENT_DATE,
            actor_user_id="missing-user",
        )

    assert filtered["items"] == []
    assert filtered["page"]["total_items"] == 0


@pytest.mark.database
def test_registered_activity_summary_returns_empty_for_valid_day_without_events(entorno_contable_aislado_o_postgresql):
    """Un rango válido sin eventos coincidentes devuelve un resumen vacío."""
    env = entorno_contable_aislado_o_postgresql
    handler = _registered_handler()
    with env.app.app_context():
        result = handler(context=_context(), company_id=COMPANY, date_from="2041-01-16", date_to="2041-01-16")

    assert result["items"] == []
    assert result["page"]["total_items"] == 0


@pytest.mark.database
def test_registered_activity_summary_handles_maximum_date_without_overflow(entorno_contable_aislado_o_postgresql):
    """El último día representable conserva el límite inclusivo sin desbordamiento."""
    env = entorno_contable_aislado_o_postgresql
    handler = _registered_handler()
    max_date = datetime.max.replace(tzinfo=timezone.utc)
    with env.app.app_context():
        database.session.add(_audit_event(max_date, "max"))
        database.session.commit()

        result = handler(context=_context(), company_id=COMPANY, date_from="9999-12-31", date_to="9999-12-31")

    assert result["page"]["total_items"] == 1
    assert result["items"][0]["event_count"] == 1


@pytest.mark.database
def test_registered_document_timeline_returns_matching_audit_event(entorno_contable_aislado_o_postgresql):
    """La herramienta registrada de línea de tiempo devuelve el evento persistido."""
    env = entorno_contable_aislado_o_postgresql
    tool = registry.get("audit.get_document_timeline")
    assert tool.handler is audit_trail.get_document_timeline_handler.handler
    assert tool.handler is not None
    with env.app.app_context():
        database.session.add(_audit_event(datetime(2041, 2, 1, 12, tzinfo=timezone.utc), "timeline"))
        database.session.commit()

        result = tool.handler(
            context=_context(),
            company_id=COMPANY,
            document_type="invoice",
            document_id="AUD2847-timeline",
        )

    assert result["total_items"] == 1
    assert result["items"][0]["document_id"] == "AUD2847-timeline"
    assert result["items"][0]["timestamp"] == "2041-02-01T12:00:00+00:00"
