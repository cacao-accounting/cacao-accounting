# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1514: la fecha contable usa usuario → compañía → sistema.

La zona configurada se persiste en `User.timezone` y `Entity.timezone`; una
zona ausente o inválida cae al siguiente nivel y, sin configuración, el
navegador calcula el día con sus getters locales.
"""

from __future__ import annotations

from flask_login import login_user
from sqlalchemy import select

from cacao_accounting.database import Entity, User, database
from cacao_accounting.timezone_context import effective_timezone, normalize_timezone, resolve_timezone


def test_normaliza_solo_zonas_iana_validas() -> None:
    """Una zona IANA válida se conserva; el resto se descarta."""
    assert normalize_timezone("America/Managua") == "America/Managua"
    assert normalize_timezone(" Asia/Tokyo ") == "Asia/Tokyo"
    assert normalize_timezone("") is None
    assert normalize_timezone(None) is None
    assert normalize_timezone("Invalid/Zone") is None
    assert normalize_timezone("../../../etc/passwd") is None


def test_prioridad_usuario_luego_compania() -> None:
    """La zona del usuario gana; si falta o es inválida, aplica la compañía."""
    assert resolve_timezone("Asia/Tokyo", "America/Managua") == "Asia/Tokyo"
    assert resolve_timezone(None, "America/Managua") == "America/Managua"
    assert resolve_timezone("Invalid/Zone", "America/Managua") == "America/Managua"
    assert resolve_timezone("", "") is None


def test_plantilla_recibe_la_zona_efectiva(entorno_contable_aislado):
    """El global de plantilla entrega la zona resuelta para el formulario."""
    from flask import render_template_string

    app = entorno_contable_aislado.app
    with app.test_request_context("/"):
        user = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        company = database.session.execute(select(Entity).filter_by(code="cacao")).scalar_one()
        user.timezone = None
        company.timezone = "America/Managua"
        database.session.flush()
        login_user(user)

        assert render_template_string("{{ cacao_timezone() }}") == "America/Managua"

        user.timezone = "Invalid/Zone"
        database.session.flush()
        assert render_template_string("{{ cacao_timezone() }}") == "America/Managua"


def test_efectiva_usa_usuario_y_cae_a_compania_y_sistema(entorno_contable_aislado):
    """La cadena completa se resuelve con la sesión y la compañía activa."""
    app = entorno_contable_aislado.app
    with app.test_request_context("/"):
        user = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        company = database.session.execute(select(Entity).filter_by(code="cacao")).scalar_one()
        login_user(user)

        user.timezone = "Asia/Tokyo"
        company.timezone = "America/Managua"
        database.session.flush()
        assert effective_timezone() == "Asia/Tokyo"

        user.timezone = "Invalid/Zone"
        database.session.flush()
        assert effective_timezone() == "America/Managua"

        company.timezone = "Invalid/Zone"
        database.session.flush()
        assert effective_timezone() is None

        user.timezone = None
        company.timezone = "America/Managua"
        database.session.flush()
        assert effective_timezone() == "America/Managua"

        company.timezone = None
        database.session.flush()
        assert effective_timezone() is None
