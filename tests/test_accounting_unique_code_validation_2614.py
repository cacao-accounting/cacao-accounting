# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Los codigos unicos se validan antes del POST y en el servidor (#2614)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from babel.messages.pofile import read_po
from sqlalchemy.exc import IntegrityError

from cacao_accounting.contabilidad.unique_code import (
    INVALID_MODEL_MESSAGE,
    commit_unique_code,
    ensure_unique_code,
    is_code_taken,
)
from cacao_accounting.database import Accounts, Book, CostCenter, Entity, Project, Unit, database

MENSAJE_DUPLICADO = "El código {code} ya existe para esta compañía."
CATALOGO_INGLES = Path(__file__).resolve().parents[1] / "cacao_accounting/translations/en/LC_MESSAGES/messages.po"


@pytest.fixture
def creados(app):
    """Elimina al finalizar las filas creadas por la prueba."""
    filas: list[tuple[Any, str]] = []
    yield filas
    with app.app_context():
        for modelo, codigo in filas:
            registro = database.session.execute(database.select(modelo).filter_by(code=codigo)).scalar_one_or_none()
            if registro is not None:
                database.session.delete(registro)
        database.session.commit()


def _factory_account(code: str) -> dict[str, Any]:
    return {
        "entity": "cacao",
        "code": code,
        "name": "Cuenta duplicada QA",
        "group": False,
        "active": True,
        "enabled": True,
        "classification": "asset",
    }


def _factory_cost_center(code: str) -> dict[str, Any]:
    return {
        "entity": "cacao",
        "code": code,
        "name": "Centro duplicado QA",
        "active": True,
        "enabled": True,
        "default": False,
        "group": False,
        "status": "activo",
    }


def _factory_unit(code: str) -> dict[str, Any]:
    return {"entity": "cacao", "code": code, "name": "Unidad duplicada QA", "enabled": True, "status": "activo"}


def _factory_book(code: str) -> dict[str, Any]:
    return {"entity": "cacao", "code": code, "name": "Libro duplicado QA", "currency": "NIO", "status": "activo"}


def _factory_project(code: str) -> dict[str, Any]:
    return {"entity": "cacao", "code": code, "name": "Proyecto duplicado QA", "enabled": True}


def _payload_account(code: str) -> dict[str, str]:
    return {
        "code": code,
        "name": "Cuenta duplicada QA",
        "entidad": "cacao",
        "clasificacion": "asset",
        "account_type": "asset",
        "activo": "on",
    }


def _payload_cost_center(code: str) -> dict[str, str]:
    return {"id": code, "nombre": "Centro duplicado QA", "entidad": "cacao", "activo": "on"}


def _payload_unit(code: str) -> dict[str, str]:
    return {"id": code, "nombre": "Unidad duplicada QA", "entidad": "cacao", "habilitado": "on"}


def _payload_book(code: str) -> dict[str, str]:
    return {"id": code, "nombre": "Libro duplicado QA", "entidad": "cacao", "moneda": "NIO", "estado": "activo"}


def _payload_project(code: str) -> dict[str, str]:
    return {
        "id": code,
        "nombre": "Proyecto duplicado QA",
        "entidad": "cacao",
        "presupuesto": "10",
        "status": "open",
        "habilitado": "on",
    }


CASOS: dict[str, dict[str, Any]] = {
    "account": {
        "modelo": Accounts,
        "ruta": "/accounting/account/new",
        "fabrica": _factory_account,
        "payload": _payload_account,
    },
    "cost_center": {
        "modelo": CostCenter,
        "ruta": "/accounting/costs_center/new",
        "fabrica": _factory_cost_center,
        "payload": _payload_cost_center,
    },
    "unit": {
        "modelo": Unit,
        "ruta": "/accounting/unit/new",
        "fabrica": _factory_unit,
        "payload": _payload_unit,
    },
    "book": {
        "modelo": Book,
        "ruta": "/accounting/book/new",
        "fabrica": _factory_book,
        "payload": _payload_book,
    },
    "project": {
        "modelo": Project,
        "ruta": "/accounting/project/new",
        "fabrica": _factory_project,
        "payload": _payload_project,
    },
}


@pytest.mark.parametrize("caso", CASOS, ids=list(CASOS))
def test_duplicate_code_returns_validation_without_integrity_error(
    app,
    authenticated_client,
    creados: list[tuple[Any, str]],
    caso: str,
):
    """Un codigo repetido en la misma compania se rechaza y conserva el formulario."""
    datos = CASOS[caso]
    codigo = f"QA{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(datos["modelo"](**datos["fabrica"](codigo)))
        database.session.commit()
    creados.append((datos["modelo"], codigo))

    response = authenticated_client().post(datos["ruta"], data=datos["payload"](codigo))

    cuerpo = response.get_data(as_text=True)
    assert response.status_code == 200
    assert MENSAJE_DUPLICADO.format(code=codigo) in cuerpo
    assert "IntegrityError" not in cuerpo
    assert "UNIQUE constraint failed" not in cuerpo
    with app.app_context():
        filas = (
            database.session.execute(database.select(datos["modelo"]).filter_by(entity="cacao", code=codigo)).scalars().all()
        )
    assert len(filas) == 1


def test_same_code_is_allowed_for_another_company(app, creados: list[tuple[Any, str]]):
    """La unicidad se evalua por compania, no de forma global."""
    codigo = f"QA{uuid4().hex[:8].upper()}"
    sufijo = uuid4().hex[:8].upper()
    codigo_entidad = f"CO{sufijo}"
    with app.app_context():
        entidad = Entity(
            code=codigo_entidad,
            name=f"Compania {sufijo}",
            company_name=f"Compania {sufijo}",
            tax_id=f"J{sufijo}",
            currency="NIO",
            enabled=True,
        )
        database.session.add(entidad)
        database.session.flush()
        datos_cuenta = _factory_account(codigo)
        datos_cuenta["entity"] = codigo_entidad
        database.session.add(Accounts(**datos_cuenta))
        database.session.commit()
        creados.append((Accounts, codigo))
        creados.append((Entity, codigo_entidad))

        assert is_code_taken("account", codigo_entidad, codigo) is True
        assert is_code_taken("account", "cacao", codigo) is False


def test_unique_code_service_rejects_duplicate_and_honors_exclude(app, creados: list[tuple[Any, str]]):
    """El servicio compartido excluye el propio registro durante una edicion."""
    codigo = f"QA{uuid4().hex[:8].upper()}"
    with app.app_context():
        cuenta = Accounts(**_factory_account(codigo))
        database.session.add(cuenta)
        database.session.commit()
        creados.append((Accounts, codigo))

        with pytest.raises(ValueError, match=codigo):
            ensure_unique_code("account", "cacao", codigo)
        ensure_unique_code("account", "cacao", codigo, exclude_id=cuenta.id)
        ensure_unique_code("account", "cacao", f"{codigo}X")
        with pytest.raises(ValueError, match=str(INVALID_MODEL_MESSAGE)):
            ensure_unique_code("desconocido", "cacao", codigo)


def test_commit_guard_converts_a_concurrent_duplicate_into_validation(app, monkeypatch, creados: list[tuple[Any, str]]):
    """Una carrera entre la consulta y el commit no expone el IntegrityError."""
    codigo = f"QA{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(Accounts(**_factory_account(codigo)))
        database.session.commit()
        creados.append((Accounts, codigo))

    with app.app_context():
        database.session.add(Accounts(**_factory_account(codigo)))

        def commit_conflict() -> None:
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))

        monkeypatch.setattr(database.session, "commit", commit_conflict)
        with pytest.raises(ValueError, match=codigo):
            commit_unique_code("account", "cacao", codigo)
        monkeypatch.undo()


def test_unique_code_endpoint_reports_existing_code(app, authenticated_client, creados: list[tuple[Any, str]]):
    """El endpoint usado por el formulario informa existencia y mensaje."""
    codigo = f"QA{uuid4().hex[:8].upper()}"
    with app.app_context():
        cuenta = Accounts(**_factory_account(codigo))
        database.session.add(cuenta)
        database.session.commit()
        creados.append((Accounts, codigo))
        cuenta_id = cuenta.id

    respuesta = authenticated_client().get(
        "/accounting/unique-code",
        query_string={"model": "account", "entity": "cacao", "code": codigo},
    )
    datos = respuesta.get_json()
    assert respuesta.status_code == 200
    assert datos["exists"] is True
    assert datos["message"] == MENSAJE_DUPLICADO.format(code=codigo)

    respuesta_libre = authenticated_client().get(
        "/accounting/unique-code",
        query_string={"model": "account", "entity": "cacao", "code": f"{codigo}X"},
    )
    assert respuesta_libre.get_json()["exists"] is False

    respuesta_excluida = authenticated_client().get(
        "/accounting/unique-code",
        query_string={
            "model": "account",
            "entity": "cacao",
            "code": codigo,
            "exclude_id": cuenta_id,
        },
    )
    assert respuesta_excluida.get_json()["exists"] is False


@pytest.mark.parametrize(
    ("query_string", "codigo_estado"),
    [
        ({"model": "desconocido", "entity": "cacao", "code": "X"}, 400),
        ({"model": "account", "entity": "cacao"}, 400),
        ({"model": "", "entity": "cacao", "code": "X"}, 400),
    ],
)
def test_unique_code_endpoint_rejects_invalid_requests(authenticated_client, query_string, codigo_estado):
    """Parametros incompletos o modelos no soportados no consultan la base."""
    respuesta = authenticated_client().get("/accounting/unique-code", query_string=query_string)
    assert respuesta.status_code == codigo_estado
    assert "error" in respuesta.get_json()


@pytest.mark.parametrize(
    "ruta",
    [
        "/accounting/account/new",
        "/accounting/costs_center/new",
        "/accounting/unit/new",
        "/accounting/book/new",
        "/accounting/project/new",
    ],
)
def test_create_pages_share_the_same_unique_code_component(authenticated_client, ruta):
    """Todos los formularios usan el mismo componente y bloquean el boton."""
    respuesta = authenticated_client().get(ruta)
    cuerpo = respuesta.get_data(as_text=True)

    assert respuesta.status_code == 200
    assert "uniqueCodeCheck(" in cuerpo
    assert 'endpoint: "/accounting/unique-code"' in cuerpo
    assert ':disabled="exists || checking"' in cuerpo
    assert "No se pudo verificar el c" in cuerpo


def test_unique_code_messages_have_english_translations():
    """Los avisos nuevos del componente tienen traduccion al ingles."""
    catalogo = read_po(CATALOGO_INGLES.open("rb"))

    assert catalogo.get("El código %(code)s ya existe para esta compañía.").string == (
        "The code %(code)s already exists for this company."
    )
    assert catalogo.get("El tipo de registro no es válido para validar el código.").string == (
        "The record type is not valid for code validation."
    )
    assert catalogo.get("Faltan datos para validar el código.").string == "Data is missing to validate the code."
    assert catalogo.get("Verificando código...").string == "Checking code..."
    assert catalogo.get("No se pudo verificar el código. Se validará al guardar.").string == (
        "The code could not be verified. It will be validated when saving."
    )
