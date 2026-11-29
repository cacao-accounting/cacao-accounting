# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Resolución de la zona horaria para fechas contables predeterminadas.

Prioridad aprobada en #1514: zona del usuario, luego la de la compañía y, por
último, la del sistema (el navegador cuando no hay configuración válida).
"""

from __future__ import annotations

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def normalize_timezone(value: object) -> str | None:
    """Devuelve la zona IANA válida o ``None`` si está ausente o es inválida."""
    timezone = str(value or "").strip()
    if not timezone:
        return None
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return timezone


def resolve_timezone(user_timezone: object = None, company_timezone: object = None) -> str | None:
    """Aplica la cadena usuario → compañía → sistema.

    El último nivel (sistema) se representa con ``None``: el navegador calcula
    el día con sus getters locales.
    """
    return normalize_timezone(user_timezone) or normalize_timezone(company_timezone)


def effective_timezone() -> str | None:
    """Resuelve la zona del usuario y la compañía activa para la plantilla."""
    from flask import has_request_context

    if not has_request_context():
        return None
    from flask_login import current_user

    try:
        user_timezone = getattr(current_user, "timezone", None) if current_user.is_authenticated else None
    except Exception:  # pragma: no cover - proxy fuera de una sesión válida
        user_timezone = None
    return resolve_timezone(user_timezone, _active_company_timezone())


def _active_company_timezone() -> str | None:
    """Lee el snapshot de zona horaria de la compañía activa."""
    try:
        from flask_login import current_user

        from cacao_accounting.company_context import get_active_company
        from cacao_accounting.database import Entity, database

        company = get_active_company() or getattr(current_user, "company", None)
        if not company:
            return None
        return database.session.execute(database.select(Entity.timezone).where(Entity.code == company)).scalar_one_or_none()
    except Exception:  # pragma: no cover - sin contexto o base aún no inicializada
        return None
