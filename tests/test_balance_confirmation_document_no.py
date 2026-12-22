# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1703: el número visible de confirmación no colisiona con ULID próximos."""

from __future__ import annotations

from datetime import date
from importlib import import_module

import pytest
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.contabilidad.balance_confirmation import create_balance_confirmation
from cacao_accounting.database import CompanyParty, Currency, Entity, Party, database


@pytest.fixture
def confirmation_scene():
    """Compañía con un cliente activo para emitir confirmaciones."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {"poolclass": StaticPool},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": True,
        }
    )
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id="TAX-1703",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
            ]
        )
        database.session.flush()
        party = Party(code="CLI-1703", name="Cliente", is_customer=True, is_active=True)
        database.session.add(party)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=party.id, is_active=True))
        database.session.commit()
        party_id = party.id
    yield application, party_id
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def test_confirmaciones_consecutivas_no_repiten_numero(confirmation_scene, monkeypatch):
    """Cada confirmación emite un número derivado de su propio ID completo."""
    application, party_id = confirmation_scene
    random_suffixes = iter("0123456789ABCDEFGHJKMNPQRSTVWXYZ")
    database_module = import_module("cacao_accounting.database")
    monkeypatch.setattr(database_module, "ULID", lambda: f"01M6D476VBKD3RKJRQKE7FWC0{next(random_suffixes)}")

    with application.app_context():
        primera = create_balance_confirmation("cacao", party_id, "customer", date(2026, 5, 15), ["cliente@example.com"], None)
        segunda = create_balance_confirmation("cacao", party_id, "customer", date(2026, 5, 15), ["cliente@example.com"], None)
        database.session.commit()

        assert primera.id[:-1] == segunda.id[:-1]
        assert primera.document_no == f"CONF-{primera.id.upper()}"
        assert segunda.document_no == f"CONF-{segunda.id.upper()}"
        assert primera.document_no != segunda.document_no


def test_numero_de_confirmacion_no_se_reescribe_despues_del_alta(confirmation_scene):
    """#2756: la autorización de alta no deja reescribible el número visible."""
    application, party_id = confirmation_scene
    with application.app_context():
        application.config["MODO_ESCRITORIO"] = False
        application.config["INTERNAL_CONTROLS_ENFORCE"] = True
        confirmation = create_balance_confirmation(
            "cacao", party_id, "customer", date(2026, 5, 15), ["cliente@example.com"], None
        )
        database.session.commit()
        identificador = confirmation.id
        numero_original = confirmation.document_no

        confirmation.document_no = "CONF-MANIPULADO"
        with pytest.raises(ValueError, match="inmutable"):
            database.session.flush()
        database.session.rollback()

        persisted = database.session.get(type(confirmation), identificador)
        assert persisted is not None
        assert persisted.document_no == numero_original
