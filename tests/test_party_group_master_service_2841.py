# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Operaciones compartidas para grupos de terceros."""

from uuid import uuid4

import pytest

from cacao_accounting.admin.party_group_service import create_party_group, toggle_party_group, update_party_group
from cacao_accounting.database import AuditTrail, Party, PartyGroup, User, database
from cacao_accounting.internal_control_service import audit_actor


def test_party_group_web_and_service_record_the_same_fields_and_actor(app, authenticated_client):
    """La creación y edición conservan datos y trazabilidad en ambos canales."""
    suffix = uuid4().hex[:8]
    client = authenticated_client("admin")
    response = client.post(
        "/settings/party-groups", data={"name": f"Web {suffix}", "group_type": "supplier", "is_active": "on"}
    )
    assert response.status_code == 302
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        web = database.session.execute(database.select(PartyGroup).filter_by(name=f"Web {suffix}")).scalar_one()
        web_id = web.id
        with audit_actor(str(actor.id), actor.name):
            service = create_party_group({"name": f"Servicio {suffix}", "group_type": "supplier", "is_active": True})
            database.session.commit()
            service_id = service.id
    response = client.post(
        f"/settings/party-groups/{web_id}/edit", data={"name": "Editado web", "group_type": "supplier", "is_active": "on"}
    )
    assert response.status_code == 302
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            service = update_party_group(service_id, {"description": "Descripción"}, partial=True)
            assert service.is_active is True
            toggle_party_group(service)
            database.session.commit()
        for group_id in (web_id, service_id):
            events = (
                database.session.execute(
                    database.select(AuditTrail).filter_by(document_type="party_group", document_id=group_id)
                )
                .scalars()
                .all()
            )
            assert len(events) >= 2
            assert all(event.actor_user_id == actor.id for event in events)


def test_party_group_rejects_anonymous_and_incompatible_role_change(app):
    """Un cambio incompatible y una operación anónima no alteran el grupo."""
    with app.app_context():
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            create_party_group({"name": "Anónimo", "group_type": "supplier"})
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            group = create_party_group({"name": f"Grupo {uuid4().hex}", "group_type": "supplier", "is_active": True})
            database.session.add(Party(code=uuid4().hex[:20], name="Proveedor", is_supplier=True, party_group_id=group.id))
            database.session.commit()
            with pytest.raises(ValueError):
                update_party_group(group.id, {"group_type": "customer"}, partial=True)
            database.session.rollback()
            assert database.session.get(PartyGroup, group.id).group_type == "supplier"
