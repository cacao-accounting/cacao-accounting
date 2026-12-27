# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Paridad y autorización de maestros bancarios en web y Python."""

from uuid import uuid4

import pytest

from cacao_accounting.bancos.master_data_service import create_bank, update_bank
from cacao_accounting.database import AuditTrail, Bank, User, database
from cacao_accounting.internal_control_service import audit_actor


def test_bank_web_and_internal_create_and_edit(app, authenticated_client):
    """Los dos canales persisten los mismos valores y dejan trazabilidad."""
    suffix = uuid4().hex[:8]
    client = authenticated_client("admin")
    response = client.post("/cash_management/bank/new", data={"name": f"Web {suffix}", "swift_code": "ABC"})
    assert response.status_code == 302
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        web = database.session.execute(database.select(Bank).filter_by(name=f"Web {suffix}")).scalar_one()
        web_id = web.id
        with audit_actor(str(actor.id), actor.name):
            internal = create_bank({"name": f"Servicio {suffix}", "swift_code": "ABC"})
            database.session.commit()
            internal_id = internal.id
    response = client.post(f"/cash_management/bank/{web_id}/edit", data={"name": "Editado", "swift_code": "XYZ"})
    assert response.status_code == 302
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        internal = database.session.get(Bank, internal_id)
        with audit_actor(str(actor.id), actor.name):
            update_bank(internal, {"name": "Editado", "swift_code": "XYZ"})
            database.session.commit()
        for bank_id in (web_id, internal_id):
            bank = database.session.get(Bank, bank_id)
            assert (bank.name, bank.swift_code, bank.is_active) == ("Editado", "XYZ", True)
            events = (
                database.session.execute(
                    database.select(AuditTrail)
                    .filter_by(document_type="bank", document_id=bank_id)
                    .order_by(AuditTrail.timestamp)
                )
                .scalars()
                .all()
            )
            assert [event.action for event in events] == ["created", "updated"]
            assert all(event.actor_user_id == actor.id for event in events)


def test_bank_requires_actor_validates_inputs_and_preserves_partial_values(app):
    """Un banco no admite anonimato ni entradas inválidas y soporta edición parcial."""
    with app.app_context():
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            create_bank({"name": "Anónimo"})
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            with pytest.raises(ValueError):
                create_bank({"name": " "})
            with pytest.raises(ValueError):
                create_bank({"name": "Banco", "swift_code": "X" * 21})
            bank = create_bank({"name": f"Banco {uuid4().hex}", "swift_code": "ABC"})
            database.session.commit()
            update_bank(bank, {"name": "Cambio parcial"})
            database.session.commit()
            assert bank.swift_code == "ABC"
            assert bank.is_active is True
            update_bank(bank, {"is_active": False})
            database.session.commit()
            assert bank.is_active is False
            assert bank.swift_code == "ABC"
