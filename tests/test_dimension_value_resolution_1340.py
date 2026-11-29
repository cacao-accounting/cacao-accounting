# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Moreno Reyes
"""#1340: precedencia local/global compartida por discovery y Smart Select."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import (
    DimensionType,
    DimensionValue,
    Entity,
    Modules,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    database,
)
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.handlers.discovery import search_dimension_values
from cacao_accounting.search_select import SearchSelectError, search_select


def _seed_options(app):
    """Siembra opciones globales, locales, inactivas y de otro tipo."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        if not database.session.execute(select(Entity).filter_by(code="beta")).scalar_one_or_none():
            database.session.add(Entity(code="beta", name="Beta", company_name="Beta SA", tax_id=f"TAX-{suffix}"))
        dimension_type = DimensionType(name=f"Dimensión {suffix}", is_active=True)
        other_type = DimensionType(name=f"Otra dimensión {suffix}", is_active=True)
        database.session.add_all([dimension_type, other_type])
        database.session.flush()
        rows = [
            DimensionValue(dimension_type_id=dimension_type.id, value="Norte", company=None),
            DimensionValue(dimension_type_id=dimension_type.id, value="NORTE", company="cacao"),
            DimensionValue(dimension_type_id=dimension_type.id, value="Norte", company="alpha"),
            DimensionValue(dimension_type_id=dimension_type.id, value="Sur", company=None),
            DimensionValue(dimension_type_id=dimension_type.id, value="Este", company="cacao", is_active=False),
            DimensionValue(dimension_type_id=dimension_type.id, value="Sur", company="cacao", is_active=False),
            DimensionValue(dimension_type_id=dimension_type.id, value="Oeste", company=None, is_active=False),
            DimensionValue(dimension_type_id=other_type.id, value="Norte", company="cacao"),
        ]
        database.session.add_all(rows)
        database.session.commit()
        ids = {row.value: str(row.id) for row in rows if row.company == "cacao" or row.company is None}
        ids["global_norte"] = str(rows[0].id)
        ids["local_norte"] = str(rows[1].id)
        ids["global_sur"] = str(rows[3].id)
        ids["type"] = str(dimension_type.id)
        return ids


def _context() -> QueryContext:
    """Contexto de servicio con permiso contable y una compañía permitida."""
    return QueryContext(
        user_id="dimension-service",
        company_ids=["cacao"],
        permissions={"accounting.reports.read"},
        is_service_principal=True,
    )


def _accounting_client(app):
    """Concede a un usuario de referencia permiso contable y compañía cacao."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        user = database.session.execute(select(User).filter_by(user="writer")).scalar_one()
        role = Roles(name=f"dimension-reader-role-{suffix}", note="Consultar dimensiones")
        database.session.add(role)
        database.session.flush()
        module = database.session.execute(select(Modules).filter_by(module="accounting")).scalar_one()
        database.session.add_all(
            [
                RolesAccess(rol_id=role.id, module_id=module.id, access=True, view=True),
                RolesUser(user_id=user.id, role_id=role.id, active=True),
            ]
        )
        database.session.commit()
        loaded = database.session.get(User, user.id)

    from flask import session
    from flask_login import login_user

    with app.test_request_context("/api/search-select"):
        login_user(loaded)
        auth_session = dict(session)
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(auth_session)
    return client


def test_discovery_aplica_precedencia_antes_de_contar_y_paginar(app):
    """El global sombreado no consume el límite ni aparece en el resultado."""
    ids = _seed_options(app)
    with app.app_context():
        result = search_dimension_values.handler(
            context=_context(),
            company_id="cacao",
            dimension_type_id=ids["type"],
            page_size=1,
        )

        assert result["total_items"] == 2
        assert result["has_next_page"] is True
        first_id = result["items"][0]["id"]
        second = search_dimension_values.handler(
            context=_context(),
            company_id="cacao",
            dimension_type_id=ids["type"],
            page=2,
            page_size=1,
        )
        assert {first_id, second["items"][0]["id"]} == {ids["local_norte"], ids["global_sur"]}
        assert ids["global_norte"] not in {first_id, second["items"][0]["id"]}


def test_busqueda_normalizada_encuentra_solo_la_opcion_vigente(app):
    """La búsqueda usa la clave canónica y no expone el global reemplazado."""
    ids = _seed_options(app)
    with app.app_context():
        result = search_dimension_values.handler(
            context=_context(),
            company_id="cacao",
            dimension_type_id=ids["type"],
            query="  NORTE  ",
        )
        assert [item["id"] for item in result["items"]] == [ids["local_norte"]]


def test_smart_select_devuelve_la_misma_precedencia_y_paginacion(app, authenticated_client):
    """El endpoint comparte el resolver y no ofrece duplicados indistinguibles."""
    ids = _seed_options(app)
    denied = authenticated_client("reader").get(
        "/api/search-select",
        query_string={"doctype": "dimension_value", "company": "cacao", "dimension_type_id": ids["type"]},
    )
    assert denied.status_code == 403

    client = _accounting_client(app)
    response = client.get(
        "/api/search-select",
        query_string={
            "doctype": "dimension_value",
            "company": "cacao",
            "dimension_type_id": ids["type"],
            "limit": 1,
        },
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    payload = response.get_json()
    assert payload["has_more"] is True
    assert payload["results"][0]["id"] in {ids["local_norte"], ids["global_sur"]}

    complete = client.get(
        "/api/search-select",
        query_string={"doctype": "dimension_value", "company": "cacao", "dimension_type_id": ids["type"]},
    )
    assert complete.status_code == 200
    assert {item["id"] for item in complete.get_json()["results"]} == {ids["local_norte"], ids["global_sur"]}


def test_smart_select_exige_compania_y_tipo_activo(app):
    """El servicio falla cerrado sin ámbito o con un tipo inexistente/inactivo."""
    ids = _seed_options(app)
    with app.app_context():
        with pytest.raises(SearchSelectError) as missing:
            search_select("dimension_value", "", {"dimension_type_id": ids["type"]}, company_scope={"cacao"})
        assert missing.value.status_code == 400

        inactive = DimensionType(name=f"Inactiva {uuid4().hex[:8]}", is_active=False)
        database.session.add(inactive)
        database.session.commit()
        with pytest.raises(SearchSelectError) as inactive_error:
            search_select(
                "dimension_value",
                "",
                {"company": ["cacao"], "dimension_type_id": [inactive.id]},
                company_scope={"cacao"},
            )
        assert inactive_error.value.status_code == 404


def test_smart_select_rechaza_compania_fuera_del_alcance(app):
    """Un scope autorizado no puede consultar valores locales de otra compañía."""
    ids = _seed_options(app)
    with app.app_context():
        with pytest.raises(SearchSelectError) as denied:
            search_select(
                "dimension_value",
                "",
                {"company": ["alpha"], "dimension_type_id": [ids["type"]]},
                company_scope={"cacao"},
            )
        assert denied.value.status_code == 403


def test_resolver_no_mutina_identidades_ni_estados(app):
    """La precedencia es una vista de lectura; no reasigna ni desactiva filas."""
    ids = _seed_options(app)
    with app.app_context():
        before = database.session.execute(
            select(DimensionValue.id, DimensionValue.company, DimensionValue.is_active).order_by(DimensionValue.id)
        ).all()
        search_dimension_values.handler(
            context=_context(),
            company_id="cacao",
            dimension_type_id=ids["type"],
        )
        after = database.session.execute(
            select(DimensionValue.id, DimensionValue.company, DimensionValue.is_active).order_by(DimensionValue.id)
        ).all()
        assert after == before
