# SPDX-License-Identifier: Apache-2.0
"""Regresión #1111: el formulario de confirmación agrega correos con toLowerCase()."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (CompanyParty, Currency, Entity, Modules,
                                       Party, Roles, RolesAccess, RolesUser,
                                       User, UserCompanyAccess, database)

RUTA = "/accounting/balance-confirmations/new"


@pytest.fixture
def app_confirmacion():
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6].upper()
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="accounting", default=True, enabled=True),
                Entity(code="alpha", name="Alpha", company_name="Alpha SA", tax_id="A-1", currency="NIO", enabled=True),
            ]
        )
        database.session.flush()
        modulo = database.session.execute(database.select(Modules).filter_by(module="accounting")).scalar_one()
        party = Party(code=f"CLI-{suffix}", name="Cliente", is_customer=True)
        database.session.add(party)
        database.session.flush()
        database.session.add(CompanyParty(company="alpha", party_id=party.id, is_active=True))
        user_id = f"user-{suffix}"
        role = Roles(name=f"rol-{suffix}", note="Confirmaciones")
        database.session.add_all(
            [
                User(id=user_id, user=user_id, name="Solicitante", password=b"unused", active=True, company="alpha"),
                role,
            ]
        )
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(rol_id=role.id, module_id=modulo.id, access=True, view=True, create=True, request=True),
                RolesUser(user_id=user_id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=user_id, company_code="alpha"),
            ]
        )
        database.session.commit()
        ids = {"party": party.id, "user": user_id}
    yield application, ids
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def test_formulario_usa_tolowercase_en_ambos_controles(app_confirmacion):
    application, ids = app_confirmacion
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = ids["user"]
        session["_fresh"] = True

    response = client.get(f"{RUTA}?party_id={ids['party']}&party_type=customer&company_id=alpha")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "newEmail.trim().toLowerCase()" in html
    assert "newEmail.trim().lower()" not in html
    assert html.count("const normalized = newEmail.trim().toLowerCase();") >= 2
