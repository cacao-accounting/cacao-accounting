# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2109: el detalle de confirmación se renderiza con snapshot ausente/vacío.

`_verified_snapshot_for_detail()` devuelve `{}` cuando el snapshot es NULL,
vacío o tiene hash inválido; la ruta normaliza `items`/`totals` para que la
plantilla no interprete `snapshot["items"]` como el método `dict.items` ni
produzca HTTP 500.
"""

from __future__ import annotations

from datetime import date
import json

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.auth import proteger_passwd
from cacao_accounting.contabilidad.balance_confirmation import compute_snapshot_hash
from cacao_accounting.database import BalanceConfirmation, Currency, Entity, Modules, Party, User, UserCompanyAccess, database

CONTRASENA = "Snapshot-Admin-2109!"


@pytest.fixture
def confirmation_snapshot_scenario(tmp_path):
    """Compañía, admin y confirmación sin snapshot, en base de archivo."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'snapshot.sqlite'}",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
            "SECRET_KEY": "snapshot-test",
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="accounting", default=False, enabled=True),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                User(
                    id="admin",
                    user="admin",
                    name="Admin",
                    password=proteger_passwd(CONTRASENA),
                    classification="admin",
                    active=True,
                    company="cacao",
                ),
            ]
        )
        database.session.flush()
        party = Party(code="CLI-2109", name="Cliente", is_customer=True, is_active=True)
        database.session.add(party)
        database.session.flush()
        confirmation = BalanceConfirmation(
            company="cacao",
            party_type="customer",
            party_id=party.id,
            cutoff_date=date(2026, 5, 15),
            status="draft",
            snapshot_json=None,
            snapshot_hash=None,
        )
        database.session.add(confirmation)
        database.session.add(UserCompanyAccess(user_id="admin", company_code="cacao"))
        database.session.commit()
        cid = confirmation.id
    yield app, cid
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _admin_client(application):
    """Log in the cloud administrator used by the detail route."""
    client = application.test_client()
    response = client.post(
        "/login",
        data={"usuario": "admin", "acceso": CONTRASENA},
        follow_redirects=True,
    )
    assert response.status_code == 200
    return client


def test_detalle_oculta_snapshot_ausente(confirmation_snapshot_scenario):
    """The detail route fails closed when a confirmation has no snapshot."""
    application, cid = confirmation_snapshot_scenario
    response = _admin_client(application).get(f"/accounting/balance-confirmations/{cid}")

    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_data(as_text=True)
    assert "No se pudo verificar la integridad del snapshot" in body
    assert "Partidas Incluidas en Snapshot" in body


def test_detalle_normaliza_items_y_totals_invalidos(confirmation_snapshot_scenario):
    """Un snapshot verificado con forma inesperada se presenta como vacío."""
    application, cid = confirmation_snapshot_scenario
    snapshot = {"items": {"malformed": "entry"}, "totals": ["malformed"]}
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, cid)
        confirmation.snapshot_json = json.dumps(snapshot)
        confirmation.snapshot_hash = compute_snapshot_hash(snapshot)
        database.session.commit()

    response = _admin_client(application).get(f"/accounting/balance-confirmations/{cid}")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Integridad del snapshot verificada." in body
    assert "El snapshot no contiene partidas abiertas." in body
    assert "malformed" not in body
