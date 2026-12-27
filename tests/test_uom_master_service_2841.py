# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Alta de unidades de medida por la web y por consumidores internos."""

from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from cacao_accounting.database import AuditTrail, UOM, User, database
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.inventario.master_data_service import create_uom


def test_uom_web_and_internal_create_share_rules_and_audit(app, authenticated_client):
    """Ambos canales crean la misma unidad y registran al usuario."""
    suffix = uuid4().hex[:8]
    response = authenticated_client("admin").post("/inventory/uom/new", data={"code": f"W{suffix}", "name": "Unidad"})
    assert response.status_code == 302
    with app.app_context():
        user = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        web = database.session.execute(database.select(UOM).filter_by(code=f"W{suffix}")).scalar_one()
        with audit_actor(str(user.id), user.name):
            internal = create_uom(f"S{suffix}", "Unidad")
            database.session.commit()
        for uom in (web, internal):
            assert (uom.name, uom.is_active) == ("Unidad", True)
            audit = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="uom", document_id=uom.id, action="created")
            ).scalar_one()
            assert audit.actor_user_id == user.id


def test_uom_requires_actor_and_valid_values(app):
    """Se rechazan actores anónimos y nombres vacíos antes de guardar."""
    with app.app_context():
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            create_uom("ZZ2841", "Unidad")
        user = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(user.id), user.name), pytest.raises(ValueError):
            create_uom("ZZ2841", "   ")
        assert database.session.execute(database.select(UOM).filter_by(code="ZZ2841")).first() is None


def test_uom_duplicate_rolls_back_without_extra_audit(app):
    """Un código repetido no persiste una segunda unidad ni otra auditoría."""
    code = f"D{uuid4().hex[:8]}"
    with app.app_context():
        user = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(user.id), user.name):
            original = create_uom(code, "Original")
            database.session.commit()
            original_id = original.id
            with pytest.raises(IntegrityError):
                create_uom(code, "Duplicada")
            database.session.rollback()
        assert database.session.execute(database.select(UOM).filter_by(code=code)).scalar_one().name == "Original"
        events = database.session.execute(database.select(AuditTrail).filter_by(document_type="uom", document_id=original_id))
        assert len(events.scalars().all()) == 1
