# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Los codigos de Unit/Book/Project estan reservados entre companias y se avisa (#2619).

El servicio compartido valida la regla de negocio ``(entity, code)``. En las
dimensiones analiticas que el ledger referencia por codigo (unidad de negocio,
libro y proyecto) el esquema ademas reserva el codigo entre companias, asi que
el backend debe decirlo antes de guardar y sin revelar cual compania lo tomo.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from babel.messages.pofile import read_po
from sqlalchemy import text

from cacao_accounting.contabilidad.unique_code import (
    commit_unique_code,
    ensure_unique_code,
    find_code_conflict,
    is_code_taken,
    is_code_used_by_other_company,
)
from cacao_accounting.database import Accounts, Book, CostCenter, Entity, GLEntry, Project, Unit, database

MENSAJE_DUPLICADO = "El código {code} ya existe para esta compañía."
MENSAJE_OTRA_COMPANIA = "El código {code} está en uso en otra compañía."
CODIGOS_GLOBALES = ("unit", "book", "project")
CODIGOS_COMPARTIBLES = ("account", "cost_center")
CATALOGO_INGLES = Path(__file__).resolve().parents[1] / "cacao_accounting/translations/en/LC_MESSAGES/messages.po"

MODELOS: dict[str, Any] = {
    "unit": Unit,
    "book": Book,
    "project": Project,
    "account": Accounts,
    "cost_center": CostCenter,
}

ALTA: dict[str, dict[str, Any]] = {
    "unit": {
        "ruta": "/accounting/unit/new",
        "payload": lambda codigo: {"id": codigo, "nombre": "Unidad QA", "entidad": "cacao", "habilitado": "on"},
    },
    "book": {
        "ruta": "/accounting/book/new",
        "payload": lambda codigo: {
            "id": codigo,
            "nombre": "Libro QA",
            "entidad": "cacao",
            "moneda": "NIO",
            "estado": "activo",
        },
    },
    "project": {
        "ruta": "/accounting/project/new",
        "payload": lambda codigo: {
            "id": codigo,
            "nombre": "Proyecto QA",
            "entidad": "cacao",
            "presupuesto": "10",
            "status": "open",
            "habilitado": "on",
        },
    },
}


def _crear_compania(sufijo: str) -> str:
    """Registra una compania habilitada y devuelve su codigo."""
    codigo = f"CO{sufijo}"
    database.session.add(
        Entity(
            code=codigo,
            name=f"Compania {sufijo}",
            company_name=f"Compania {sufijo} SA",
            tax_id=f"J{sufijo}",
            currency="NIO",
            enabled=True,
        )
    )
    database.session.flush()
    return codigo


def _fabrica(model_key: str, entity: str, code: str) -> Any:
    """Construye un registro de catalogo sin persistirlo."""
    if model_key == "unit":
        return Unit(entity=entity, code=code, name="Unidad QA", enabled=True, status="activo")
    if model_key == "book":
        return Book(entity=entity, code=code, name="Libro QA", currency="NIO", status="activo")
    if model_key == "project":
        return Project(entity=entity, code=code, name="Proyecto QA", enabled=True)
    if model_key == "account":
        return Accounts(
            entity=entity,
            code=code,
            name="Cuenta QA",
            group=False,
            active=True,
            enabled=True,
            classification="asset",
        )
    return CostCenter(entity=entity, code=code, name="Centro QA", active=True, enabled=True, default=False, group=False)


def _sembrar(model_key: str, entity: str, code: str) -> None:
    """Inserta un registro de catalogo en la compania indicada."""
    database.session.add(_fabrica(model_key, entity, code))
    database.session.commit()


def _filas(model_key: str, entity: str, code: str) -> list[Any]:
    """Devuelve las filas de un catalogo para una compania y codigo dados."""
    return list(database.session.execute(database.select(MODELOS[model_key]).filter_by(entity=entity, code=code)).scalars())


@pytest.mark.parametrize("model_key", CODIGOS_GLOBALES)
def test_code_taken_by_another_company_is_blocked_before_saving(app, model_key: str):
    """El servicio distingue el duplicado propio del codigo tomado por otra compania."""
    sufijo = uuid4().hex[:8].upper()
    codigo = f"QA{sufijo}"
    with app.app_context():
        otra = _crear_compania(sufijo)
        _sembrar(model_key, otra, codigo)

        assert is_code_taken(model_key, "cacao", codigo) is False
        assert is_code_used_by_other_company(model_key, "cacao", codigo) is True
        assert find_code_conflict(model_key, "cacao", codigo) == MENSAJE_OTRA_COMPANIA.format(code=codigo)

        with pytest.raises(
            ValueError, match=MENSAJE_OTRA_COMPANIA.format(code=codigo).replace("(", "\\(").replace(")", "\\)")
        ):
            ensure_unique_code(model_key, "cacao", codigo)


@pytest.mark.parametrize("model_key", CODIGOS_COMPARTIBLES)
def test_shared_catalogs_may_repeat_a_code_across_companies(app, model_key: str):
    """Cuentas y centros de costo comparten codigos entre companias con normalidad."""
    sufijo = uuid4().hex[:8].upper()
    codigo = f"QA{sufijo}"
    with app.app_context():
        otra = _crear_compania(sufijo)
        _sembrar(model_key, otra, codigo)

        assert find_code_conflict(model_key, "cacao", codigo) is None
        ensure_unique_code(model_key, "cacao", codigo)

        _sembrar(model_key, "cacao", codigo)
        assert _filas(model_key, otra, codigo)
        assert _filas(model_key, "cacao", codigo)


@pytest.mark.parametrize("model_key", CODIGOS_COMPARTIBLES)
def test_same_company_duplicate_is_still_blocked_in_shared_catalogs(app, model_key: str):
    """Repetir el codigo dentro de la compania se rechaza con el mensaje propio."""
    codigo = f"QA{uuid4().hex[:8].upper()}"
    with app.app_context():
        _sembrar(model_key, "cacao", codigo)
        registro = _filas(model_key, "cacao", codigo)[0]

        assert find_code_conflict(model_key, "cacao", codigo) == MENSAJE_DUPLICADO.format(code=codigo)
        assert find_code_conflict(model_key, "cacao", codigo, exclude_id=registro.id) is None


@pytest.mark.parametrize("model_key", CODIGOS_GLOBALES)
def test_forms_reject_a_code_used_by_another_company_without_exposing_it(app, authenticated_client, model_key: str):
    """El alta muestra el motivo exacto y no filtra la compania ni el SQL."""
    sufijo = uuid4().hex[:8].upper()
    codigo = f"QA{sufijo}"
    with app.app_context():
        otra = _crear_compania(sufijo)
        _sembrar(model_key, otra, codigo)

    response = authenticated_client().post(ALTA[model_key]["ruta"], data=ALTA[model_key]["payload"](codigo))

    cuerpo = response.get_data(as_text=True)
    assert response.status_code == 200
    assert MENSAJE_OTRA_COMPANIA.format(code=codigo) in cuerpo
    assert otra not in cuerpo
    assert "IntegrityError" not in cuerpo
    assert "UNIQUE constraint failed" not in cuerpo
    with app.app_context():
        assert _filas(model_key, "cacao", codigo) == []


@pytest.mark.parametrize("model_key", CODIGOS_GLOBALES)
def test_endpoint_reports_the_cross_company_conflict(app, authenticated_client, model_key: str):
    """La validacion previa del navegador bloquea el boton con el mensaje correcto."""
    sufijo = uuid4().hex[:8].upper()
    codigo = f"QA{sufijo}"
    with app.app_context():
        otra = _crear_compania(sufijo)
        _sembrar(model_key, otra, codigo)

    respuesta = authenticated_client().get(
        "/accounting/unique-code",
        query_string={"model": model_key, "entity": "cacao", "code": codigo},
    )

    datos = respuesta.get_json()
    assert respuesta.status_code == 200
    assert datos["exists"] is True
    assert datos["message"] == MENSAJE_OTRA_COMPANIA.format(code=codigo)
    assert otra not in respuesta.get_data(as_text=True)


def test_commit_race_on_a_reserved_code_becomes_validation(app):
    """Una carrera contra el indice unico global no expone la excepcion de integridad."""
    sufijo = uuid4().hex[:8].upper()
    codigo = f"QA{sufijo}"
    with app.app_context():
        otra = _crear_compania(sufijo)
        _sembrar("book", otra, codigo)

        database.session.add(Book(entity="cacao", code=codigo, name="Libro carrera", currency="NIO", status="activo"))
        with pytest.raises(ValueError, match="otra compañía"):
            commit_unique_code("book", "cacao", codigo)

        assert _filas("book", "cacao", codigo) == []


def test_book_without_company_still_reserves_the_code(app):
    """Una fila sin compania ocupa el codigo en el indice unico global (#2619).

    ``NULL <> 'cacao'`` no es verdadero en SQL, pero el indice global no distingue
    filas sin compania: el alta moriria en IntegrityError si el servicio la ignorara.
    """
    codigo = f"QA{uuid4().hex[:8].upper()}"
    with app.app_context():
        _sembrar("book", None, codigo)

        assert is_code_used_by_other_company("book", "cacao", codigo) is True
        assert find_code_conflict("book", "cacao", codigo) == MENSAJE_OTRA_COMPANIA.format(code=codigo)


@pytest.mark.parametrize("model_key", ("unit", "project"))
def test_hierarchy_commit_race_is_explained(app, authenticated_client, monkeypatch, model_key: str):
    """Una carrera que rompe el indice global no expone la excepcion de integridad.

    Se desactiva solo la consulta previa para abrir la ventana de carrera: el alta,
    el indice unico y el commit siguen siendo reales, como en la carrera del libro.
    """
    sufijo = uuid4().hex[:8].upper()
    codigo = f"QA{sufijo}"
    with app.app_context():
        otra = _crear_compania(sufijo)
        _sembrar(model_key, otra, codigo)

    import importlib

    routes_module = importlib.import_module("cacao_accounting.contabilidad.routes")
    monkeypatch.setattr(routes_module, "ensure_unique_code", lambda *args, **kwargs: None)
    response = authenticated_client().post(ALTA[model_key]["ruta"], data=ALTA[model_key]["payload"](codigo))

    cuerpo = response.get_data(as_text=True)
    assert response.status_code == 200
    assert MENSAJE_OTRA_COMPANIA.format(code=codigo) in cuerpo
    assert "IntegrityError" not in cuerpo
    assert "UNIQUE constraint failed" not in cuerpo
    with app.app_context():
        assert _filas(model_key, "cacao", codigo) == []


@pytest.mark.parametrize("model_key", ("unit", "project"))
def test_commit_conflict_message_falls_back_to_the_generic_notice(app, model_key: str):
    """Sin conflicto de codigo, el aviso del commit conserva el mensaje generico."""
    from cacao_accounting.contabilidad.routes import _commit_conflict_message

    with app.app_context():
        assert _commit_conflict_message(model_key, "cacao", f"QA{uuid4().hex[:8].upper()}") == (
            "No se pudo guardar porque los datos entran en conflicto con otro registro. " "Revise el código y las referencias."
        )


def test_ledger_catalogs_reserve_the_code_in_the_schema(app):
    """Unit/Book/Project mantienen el indice unico global y Accounts/CostCenter no.

    Ese indice es la razon por la que el ledger puede referenciar la dimension por
    codigo: sin el, la clave ajena de ``gl_entry`` deja de ser validable.
    """
    with app.app_context():
        for model_key in CODIGOS_GLOBALES:
            unicos = _indices_unicos(MODELOS[model_key])
            assert ("code",) in unicos, model_key
        for model_key in CODIGOS_COMPARTIBLES:
            unicos = _indices_unicos(MODELOS[model_key])
            assert ("code",) not in unicos, model_key


def _indices_unicos(model: Any) -> set[tuple[str, ...]]:
    """Devuelve las columnas cubiertas por indices unicos del modelo."""
    return {tuple(column.name for column in index.columns) for index in model.__table__.indexes if index.unique}


def test_without_the_global_index_the_ledger_stops_posting(app):
    """Retirar el indice unico global rompe el asiento en ``gl_entry`` (#2619).

    La prueba documenta el motivo por el que #2619 no se resuelve con una
    migracion: las claves ajenas de gl_entry, stock_entry y petty_cash_* apuntan
    a unit.code y SQLite exige que la columna referenciada sea unica.
    """
    codigo = f"QA{uuid4().hex[:8].upper()}"
    with app.app_context():
        _sembrar("unit", "cacao", codigo)
        database.session.execute(text("DROP INDEX ix_unit_code"))
        database.session.execute(text("CREATE INDEX ix_unit_code ON unit (code)"))
        database.session.commit()

        with pytest.raises(Exception, match="foreign key mismatch"):
            database.session.add(
                GLEntry(
                    posting_date=date(2026, 12, 13),
                    company="cacao",
                    debit=1,
                    credit=0,
                    voucher_type="JE",
                    voucher_id=f"X{codigo}",
                    unit_code=codigo,
                )
            )
            database.session.commit()


def test_cross_company_message_is_translated():
    """El aviso nuevo tiene traduccion al ingles."""
    catalogo = read_po(CATALOGO_INGLES.open("rb"))

    assert catalogo.get("El código %(code)s está en uso en otra compañía.").string == (
        "The code %(code)s is already in use by another company."
    )
