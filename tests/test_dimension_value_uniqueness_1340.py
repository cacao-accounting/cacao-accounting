# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Moreno Reyes
"""#1340: unicidad física de valores dimensionales, incluidos los globales."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex

from cacao_accounting import create_app
from cacao_accounting.admin import routes as admin_routes
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, DimensionType, DimensionValue, Entity, Modules, database
from cacao_accounting.dimension_identity import normalize_dimension_value
from cacao_accounting.dimension_service import dimension_values_statement


@pytest.fixture
def dimension_apps(tmp_path):
    """Construye aplicaciones aisladas que pueden compartir una base SQLite."""
    applications = []

    def build(name: str = "dimensiones"):
        application = create_app(
            {
                **configuracion,
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / f'{name}.sqlite'}",
                "SQLALCHEMY_ENGINE_OPTIONS": {"connect_args": {"timeout": 30}},
                "SQLALCHEMY_TRACK_MODIFICATIONS": False,
                "WTF_CSRF_ENABLED": False,
                "TESTING": True,
                "MODO_ESCRITORIO": False,
                "SECRET_KEY": "dimension-test-secret",
            }
        )
        with application.app_context():
            database.create_all()
            if not database.session.execute(select(Currency).filter_by(code="NIO")).scalar_one_or_none():
                database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
            for code in ("alpha", "beta"):
                if not database.session.execute(select(Entity).filter_by(code=code)).scalar_one_or_none():
                    database.session.add(
                        Entity(code=code, name=code.title(), company_name=f"{code.title()} SA", tax_id=f"TAX-{code}")
                    )
            database.session.commit()
        applications.append(application)
        return application

    yield build

    for application in reversed(applications):
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def _dimension_type(application, name: str | None = None) -> str:
    """Crea un tipo dimensional aislado y devuelve su identificador."""
    with application.app_context():
        dimension_type = DimensionType(name=name or f"Dimensión {uuid4().hex[:10]}", is_active=True)
        database.session.add(dimension_type)
        database.session.commit()
        return str(dimension_type.id)


def _value(dimension_type_id: str, value: str, company: str | None = None, *, active: bool = True) -> DimensionValue:
    """Construye un valor cuya clave normalizada deriva el ORM."""
    return DimensionValue(
        dimension_type_id=dimension_type_id,
        value=value,
        company=company,
        is_active=active,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  Norte  ", "norte"),
        ("Área   Norte", "área norte"),
        ("área\tNORTE", "área norte"),
        ("Centro-Norte", "centro-norte"),
        ("A\u0301rea", "área"),
    ],
)
def test_normalizacion_textual_minima(value, expected):
    """La clave es NFC, colapsa espacios y usa casefold sin borrar signos."""
    assert normalize_dimension_value(value) == expected


def test_normalizacion_rechaza_resultado_vacio():
    """Una clave compuesta solo por espacios no representa una opción válida."""
    with pytest.raises(ValueError, match="vacío"):
        normalize_dimension_value(" \t\n ")


def test_modelo_deriva_clave_y_conserva_valor_legible(dimension_apps):
    """El ORM pobra la clave antes del insert y no reescribe la presentación."""
    application = dimension_apps()
    dimension_type_id = _dimension_type(application)
    with application.app_context():
        row = _value(dimension_type_id, "  Área   Norte  ", "alpha")
        database.session.add(row)
        database.session.commit()

        assert row.normalized_value == "área norte"
        assert row.value == "  Área   Norte  "
        row.value = "NORTE"
        database.session.commit()
        assert row.normalized_value == "norte"


@pytest.mark.parametrize("company", [None, "alpha"])
def test_duplicado_normalizado_en_el_mismo_ambito_es_rechazado(dimension_apps, company):
    """La variante de caso/espacios no puede duplicar un valor activo o inactivo."""
    application = dimension_apps()
    dimension_type_id = _dimension_type(application)
    with application.app_context():
        database.session.add(_value(dimension_type_id, "Área   Norte", company, active=False))
        database.session.commit()
        database.session.add(_value(dimension_type_id, "área\tnorte", company))
        with pytest.raises(IntegrityError):
            database.session.commit()
        database.session.rollback()
        assert database.session.execute(select(DimensionValue)).scalars().all()[0].is_active is False


def test_global_y_locales_coexisten_sin_fusionar_referencias(dimension_apps):
    """La misma clave admite un global y un valor por compañía distinta."""
    application = dimension_apps()
    dimension_type_id = _dimension_type(application)
    other_type_id = _dimension_type(application)
    with application.app_context():
        database.session.add_all(
            [
                _value(dimension_type_id, "Norte"),
                _value(dimension_type_id, "NORTE", "alpha"),
                _value(dimension_type_id, "norte", "beta"),
                _value(other_type_id, "Norte", "alpha"),
            ]
        )
        database.session.commit()
        rows = database.session.execute(select(DimensionValue)).scalars().all()
        assert len(rows) == 4
        assert len({row.id for row in rows}) == 4


def test_dos_sesiones_crean_una_sola_opcion_global(dimension_apps):
    """El índice físico arbitra la carrera incluso cuando ambas ven ausente la fila."""
    first = dimension_apps("carrera-a")
    second = dimension_apps("carrera-b")
    dimension_type_id = _dimension_type(first)
    barrier = Barrier(2, timeout=30)

    def create(application):
        with application.app_context():
            barrier.wait(timeout=10)
            database.session.add(_value(dimension_type_id, "Norte"))
            try:
                database.session.commit()
            except IntegrityError:
                database.session.rollback()
                return "duplicado"
            return "creado"

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(create, application) for application in (first, second)]
        outcomes = [future.result(timeout=40) for future in futures]

    assert sorted(outcomes) == ["creado", "duplicado"]
    with first.app_context():
        assert len(database.session.execute(select(DimensionValue)).scalars().all()) == 1


def test_clave_normalizada_usa_collation_binaria_por_dialecto():
    """La unicidad no puede fusionar acentos por la collación por defecto de MySQL."""
    column = DimensionValue.__table__.c.normalized_value
    assert column.type.dialect_impl(postgresql.dialect()).collation == "C"
    assert column.type.dialect_impl(mysql.dialect()).collation == "utf8mb4_bin"


@pytest.mark.parametrize("dialect", [sqlite.dialect(), postgresql.dialect(), mysql.dialect()])
def test_indice_de_identidad_compila_en_los_motores_soportados(dialect):
    """La expresión coalesce evita depender del comportamiento NULL de UNIQUE."""
    index = next(
        index for index in DimensionValue.__table__.indexes if index.name == "uq_dimension_value_type_normalized_company"
    )
    statement = str(CreateIndex(index).compile(dialect=dialect))
    assert "UNIQUE" in statement.upper()
    assert "company IS NOT NULL" in statement
    assert "coalesce" in statement.lower()


def _enable_admin_module(application) -> None:
    """Habilita el módulo administrativo en la aplicación compartida de pruebas."""
    with application.app_context():
        module = database.session.execute(select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if module is None:
            database.session.add(Modules(module="admin", default=False, enabled=True))
        else:
            module.enabled = True
        database.session.commit()


def test_admin_rechaza_duplicado_y_admite_global_mas_local(app, authenticated_client):
    """El POST ofrece un mensaje controlado y no crea una segunda fila equivalente."""
    _enable_admin_module(app)
    client = authenticated_client("admin")
    with app.app_context():
        dimension_type = DimensionType(name=f"Dimensión {uuid4().hex[:10]}", is_active=True)
        database.session.add(dimension_type)
        database.session.commit()
        dimension_type_id = str(dimension_type.id)

    payload = {"action": "add_value", "dimension_type_id": dimension_type_id, "value": "Norte"}
    assert client.post("/settings/dimensions", data=payload, follow_redirects=True).status_code == 200
    duplicate = client.post("/settings/dimensions", data={**payload, "value": "  NORTE  "}, follow_redirects=True)
    assert "Ya existe un valor de dimensión con ese nombre en este ámbito." in duplicate.get_data(as_text=True)
    local = client.post("/settings/dimensions", data={**payload, "company": "cacao"}, follow_redirects=True)
    assert "Valor de dimensión agregado correctamente." in local.get_data(as_text=True)

    with app.app_context():
        rows = database.session.execute(select(DimensionValue).filter_by(dimension_type_id=dimension_type_id)).scalars().all()
        assert len(rows) == 2
        assert {row.company for row in rows} == {None, "cacao"}


def test_admin_convierte_colision_fisica_en_mensaje_controlado(app, authenticated_client, monkeypatch):
    """Una carrera que gana otro escritor no termina en HTTP 500 ni crea duplicados."""
    _enable_admin_module(app)
    client = authenticated_client("admin")
    with app.app_context():
        dimension_type = DimensionType(name=f"Dimensión {uuid4().hex[:10]}", is_active=True)
        database.session.add(dimension_type)
        database.session.commit()
        dimension_type_id = str(dimension_type.id)

    checks = iter([False, True])
    monkeypatch.setattr(admin_routes, "dimension_value_exists", lambda *args: next(checks))

    def fail_commit():
        raise IntegrityError("duplicate dimension value", {}, Exception("unique collision"))

    monkeypatch.setattr(database.session, "commit", fail_commit)
    response = client.post(
        "/settings/dimensions",
        data={"action": "add_value", "dimension_type_id": dimension_type_id, "value": "Norte"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Ya existe un valor de dimensión con ese nombre en este ámbito." in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(select(DimensionValue).filter_by(dimension_type_id=dimension_type_id)).all() == []


@pytest.mark.database
def test_unicidad_y_precedencia_en_el_motor_configurado():
    """PostgreSQL/MySQL validan la restricción física y el resolver portable."""
    configured_uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    if configured_uri.startswith("sqlite"):
        pytest.skip("SQLite ya está cubierto por las pruebas aisladas de este archivo.")
    if os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true.")
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": configured_uri,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:8]
    company = f"d{suffix}"[:10]
    try:
        with application.app_context():
            database.create_all()
            entity = Entity(code=company, name="Dimensión externa", company_name="Dimensión externa", tax_id=f"TAX-{suffix}")
            dimension_type = DimensionType(name=f"Dimensión externa {suffix}", is_active=True)
            database.session.add_all([entity, dimension_type])
            database.session.flush()
            database.session.add_all(
                [
                    _value(dimension_type.id, "Norte"),
                    _value(dimension_type.id, "NORTE", company),
                ]
            )
            database.session.commit()
            database.session.add(_value(dimension_type.id, "norte"))
            with pytest.raises(IntegrityError):
                database.session.commit()
            database.session.rollback()

            rows = (
                database.session.execute(
                    dimension_values_statement(company_id=company, dimension_type_id=dimension_type.id, query="NORTE")
                )
                .scalars()
                .all()
            )
            assert len(rows) == 1
            assert rows[0].company == company
            assert rows[0].normalized_value == "norte"
            database.session.delete(rows[0])
            global_row = database.session.execute(
                select(DimensionValue).filter_by(dimension_type_id=dimension_type.id, company=None)
            ).scalar_one()
            database.session.delete(global_row)
            database.session.flush()
            database.session.delete(dimension_type)
            database.session.delete(entity)
            database.session.commit()
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()
