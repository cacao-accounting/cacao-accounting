# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresiones de la auditoría de seguridad independiente (sesión propia).

Cubre: el JWT nunca se persiste en claro en la caché, las guardas de pago
de servicios fallan cerradas sin usuario autenticado y la administración de
impresión acepta la clasificación ``admin`` igual que el resto de ``/admin``.
"""

from __future__ import annotations

import hashlib

import pytest
from werkzeug.exceptions import HTTPException

from cacao_accounting import cache as cache_module
from cacao_accounting.database import User, database


class _CacheRegistradora:
    """Caché que registra lo que se le pide guardar."""

    def __init__(self) -> None:
        self.valores: dict[str, str] = {}
        self.borrados: list[str] = []

    def get(self, key):
        return self.valores.get(key)

    def set(self, key, value, timeout=0):
        self.valores[key] = value
        return True

    def delete(self, key):
        self.borrados.append(key)
        self.valores.pop(key, None)
        return True


def test_jwt_no_se_persiste_en_claro_en_la_cache(app, reference_users, monkeypatch):
    """Ni la emisión ni la revocación dejan el JWT en claro en la caché."""
    registradora = _CacheRegistradora()
    monkeypatch.setattr(cache_module, "cache", registradora)
    with app.app_context():
        usuario = database.session.get(User, reference_users["admin"].id)
        usuario.token = "jwt-secreto-de-prueba"

        assert usuario.token == "jwt-secreto-de-prueba"
        assert usuario.api_token_hash == hashlib.sha256(b"jwt-secreto-de-prueba").hexdigest()
        assert f"jwt_token:{usuario.id}" not in registradora.valores

        usuario.token = None

        assert f"jwt_token:{usuario.id}" in registradora.borrados
        assert f"jwt_token:{usuario.id}" not in registradora.valores


def test_guarda_compania_deniega_sin_sesion_por_defecto(app):
    """Sin opt-in explícito de llamante interno, la guarda responde 403."""
    from cacao_accounting.decorators import exige_acceso_compania

    with app.app_context():
        with pytest.raises(HTTPException) as excinfo:
            exige_acceso_compania("cash", "alfa", "crear")

    assert excinfo.value.code == 403


@pytest.fixture
def impresion_clasificacion_admin():
    """Aplicación Cloud con un administrador solo por clasificación (sin rol)."""
    from cacao_accounting import create_app
    from cacao_accounting.auth import proteger_passwd
    from cacao_accounting.config import configuracion
    from cacao_accounting.database import Currency, Entity, UserCompanyAccess

    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
            "SECRET_KEY": "clave-estable-de-prueba",
        }
    )
    with application.app_context():
        database.create_all()
        if database.session.execute(database.select(Currency).filter_by(code="NIO")).scalar_one_or_none() is None:
            database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
        database.session.add(
            Entity(code="alfa", name="alfa", company_name="alfa", tax_id="J-ALFA", currency="NIO", enabled=True)
        )
        database.session.add(
            User(
                id="admin-clasificacion",
                user="admin-clasificacion",
                name="Admin Clasificación",
                password=proteger_passwd("clasificacion-2026"),
                active=True,
                classification="admin",
            )
        )
        database.session.flush()
        database.session.add(UserCompanyAccess(user_id="admin-clasificacion", company_code="alfa"))
        database.session.commit()
    yield application
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def test_administrador_por_clasificacion_accede_a_plantillas(impresion_clasificacion_admin):
    """Un admin por clasificación (sin rol) lista plantillas, como en /admin."""
    client = impresion_clasificacion_admin.test_client()
    client.post(
        "/login",
        data={"usuario": "admin-clasificacion", "acceso": "clasificacion-2026"},
        follow_redirects=True,
    )

    response = client.get("/admin/print-templates")

    assert response.status_code == 200
