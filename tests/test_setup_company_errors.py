# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Los errores de negocio del asistente no terminan en HTTP 500.

Escenario de negocio (issue #2101): finalize_setup propaga ValueError por
código de compañía duplicado, catálogo ausente o límite de compañías. El paso
empresa no lo capturaba y el usuario recibía 500 en lugar de un mensaje
corregible con el formulario intacto.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, FiscalYear, User, database
from cacao_accounting.setup.repository import create_default_fiscal_year

CONTRASENA = "setup-company-2026"


def _crear_app():
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False},
            },
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
            "SECRET_KEY": "setup-company-secret",
        }
    )
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="CAFE",
                    name="Cafe",
                    company_name="Cafe SA",
                    tax_id="J-CAFE",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                User(
                    id="admin",
                    user="admin",
                    name="Administrador",
                    password=b"x",
                    active=True,
                    classification="admin",
                ),
            ]
        )
        database.session.commit()
    return application


def _cliente(application):
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = "admin"
        session["_fresh"] = True
        session["setup_step"] = 3
    return client


def _formulario(codigo: str) -> dict[str, str]:
    return {
        "id": codigo,
        "razon_social": "Compañía de Prueba",
        "nombre_comercial": "Prueba",
        "id_fiscal": "J-PRUEBA",
        "tipo_entidad": "Sociedad Anonima",
        "inicio_anio_fiscal": "2026-01-01",
        "fin_anio_fiscal": "2026-12-31",
        "catalogo": "en_cero",
        "step": "3",
        "action": "next",
    }


def test_codigo_duplicado_no_produce_500():
    """El error de compañía existente se muestra en el formulario."""
    application = _crear_app()
    try:
        client = _cliente(application)
        respuesta = client.post("/setup/", data=_formulario("CAFE"))

        assert respuesta.status_code == 200
        assert "ya existe" in respuesta.get_data(as_text=True)
        with application.app_context():
            assert database.session.execute(database.select(Entity)).scalars().all() != []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_rango_fiscal_invertido_no_crea_compania():
    """Un inicio posterior al fin se rechaza en el formulario, sin 500."""
    application = _crear_app()
    try:
        client = _cliente(application)
        datos = _formulario("INVERTIDO")
        datos["inicio_anio_fiscal"] = "2026-12-31"
        datos["fin_anio_fiscal"] = "2026-01-01"

        respuesta = client.post("/setup/", data=datos)

        assert respuesta.status_code == 200
        assert "anterior a la fecha de inicio" in respuesta.get_data(as_text=True)
        with application.app_context():
            creada = database.session.execute(database.select(Entity).filter_by(code="INVERTIDO")).scalar_one_or_none()
            assert creada is None
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


@pytest.mark.parametrize(
    ("inicio", "fin"),
    [
        ("2020-04-01", ""),
        ("", "2020-04-30"),
    ],
)
def test_rango_fiscal_parcial_no_crea_compania(inicio, fin):
    """Una sola fecha fiscal se rechaza en lugar de sustituirse por el año calendario."""
    application = _crear_app()
    try:
        client = _cliente(application)
        datos = _formulario("PARCIAL")
        datos["inicio_anio_fiscal"] = inicio
        datos["fin_anio_fiscal"] = fin

        respuesta = client.post("/setup/", data=datos)

        assert respuesta.status_code == 200
        assert "o ninguna de las dos" in respuesta.get_data(as_text=True)
        with application.app_context():
            creada = database.session.execute(database.select(Entity).filter_by(code="PARCIAL")).scalar_one_or_none()
            assert creada is None
            assert database.session.execute(database.select(FiscalYear)).scalars().all() == []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_repositorio_rechaza_una_sola_fecha_fiscal():
    """El servicio tampoco sustituye una fecha parcial por el año calendario."""
    application = _crear_app()
    try:
        with application.app_context():
            entidad = database.session.execute(database.select(Entity).filter_by(code="CAFE")).scalar_one()

            with pytest.raises(ValueError, match="o ninguna de las dos"):
                create_default_fiscal_year(entidad, year_start_date=date(2020, 4, 1), reference_date=date(2026, 10, 31))

            assert database.session.execute(database.select(FiscalYear)).scalars().all() == []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_alta_valida_completa_el_asistente():
    """El control positivo crea la compañía y redirige a la aplicación."""
    application = _crear_app()
    try:
        client = _cliente(application)
        respuesta = client.post("/setup/", data=_formulario("NEWCO"))

        assert respuesta.status_code == 302
        with application.app_context():
            entidad = database.session.execute(database.select(Entity).filter_by(code="NEWCO")).scalar_one()
            assert entidad.company_name == "Compañía de Prueba"
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_error_de_base_de_datos_no_produce_500(monkeypatch):
    """Una falla SQLAlchemy al crear la compañía mantiene el formulario."""
    from sqlalchemy.exc import IntegrityError

    import cacao_accounting.setup as setup_module

    def fallar(*_args, **_kwargs):
        raise IntegrityError("INSERT entity", {}, Exception("falla simulada"))

    monkeypatch.setattr(setup_module, "finalize_setup", fallar)
    application = _crear_app()
    try:
        client = _cliente(application)
        respuesta = client.post("/setup/", data=_formulario("NEWCO"))

        assert respuesta.status_code == 200
        assert "Compañía" in respuesta.get_data(as_text=True)
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()
