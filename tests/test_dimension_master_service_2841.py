# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Tipos y valores dimensionales con servicios compartidos."""

from uuid import uuid4

import pytest

from cacao_accounting.admin.dimension_master_service import create_dimension_type, create_dimension_value, toggle_dimension
from cacao_accounting.database import AuditTrail, DimensionType, DimensionValue, User, database
from cacao_accounting.internal_control_service import audit_actor


def test_dimension_value_web_and_service_share_normalization_and_audit(app, authenticated_client):
    """Web y Python registran la misma identidad dimensional y actor."""
    suffix = uuid4().hex[:8]
    client = authenticated_client("admin")
    response = client.post("/settings/dimensions", data={"action": "create_type", "name": f"Dim {suffix}", "is_active": "on"})
    assert response.status_code == 302
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        dimension_type = database.session.execute(database.select(DimensionType).filter_by(name=f"Dim {suffix}")).scalar_one()
        type_id = dimension_type.id
    response = client.post(
        "/settings/dimensions", data={"action": "add_value", "dimension_type_id": type_id, "value": "  Norte  "}
    )
    assert response.status_code == 302
    with app.app_context():
        web = database.session.execute(database.select(DimensionValue).filter_by(dimension_type_id=type_id)).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            internal_type = create_dimension_type(f"Servicio {suffix}", is_active=True)
            internal = create_dimension_value(internal_type.id, "  Norte  ")
            database.session.commit()
        assert (web.value, web.normalized_value, web.is_active) == (
            internal.value,
            internal.normalized_value,
            internal.is_active,
        )
        for value in (web, internal):
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="dimension_value", document_id=value.id, action="created")
            ).scalar_one()
            assert event.actor_user_id == actor.id


def test_dimension_operations_reject_anonymous_duplicate_and_inactive_type(app):
    """Ninguna vía omite identidad, unicidad o estado de la referencia."""
    with app.app_context():
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            create_dimension_type("Anónimo", is_active=True)
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            dimension_type = create_dimension_type(f"Dim {uuid4().hex}", is_active=True)
            create_dimension_value(dimension_type.id, "Norte")
            database.session.commit()
            with pytest.raises(ValueError):
                create_dimension_value(dimension_type.id, " NORTE ")
            toggle_dimension(dimension_type)
            database.session.commit()
            with pytest.raises(ValueError):
                create_dimension_value(dimension_type.id, "Sur")
            assert (
                len(
                    database.session.execute(database.select(DimensionValue).filter_by(dimension_type_id=dimension_type.id))
                    .scalars()
                    .all()
                )
                == 1
            )
