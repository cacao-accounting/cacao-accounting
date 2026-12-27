# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Alta de lotes con identidad y auditoría en ambos canales."""

from uuid import uuid4

import pytest

from cacao_accounting.database import AuditTrail, Batch, Item, UOM, User, database
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.inventario.service import BatchParams, InventoryServiceError, create_batch


def test_batch_web_and_service_use_same_rules_and_audited_actor(app, authenticated_client):
    """El lote web y el interno quedan asociados al mismo artículo y usuario."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        unit = UOM(code=f"U{suffix}", name="Unidad")
        database.session.add(unit)
        database.session.flush()
        item = Item(
            code=f"I{suffix}", name="Artículo", item_type="goods", is_stock_item=True, has_batch=True, default_uom=unit.code
        )
        database.session.add(item)
        database.session.commit()
        item_code = item.code
    response = authenticated_client("admin").post(
        "/inventory/batch/new", data={"item_code": item_code, "batch_no": f"W{suffix}", "is_active": "on"}
    )
    assert response.status_code == 302
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        web = database.session.execute(
            database.select(Batch).filter_by(item_code=item_code, batch_no=f"W{suffix}")
        ).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            internal = create_batch(BatchParams(item_code=item_code, batch_no=f"S{suffix}"))
            database.session.commit()
        for batch in (web, internal):
            assert batch.item_code == item_code
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="batch", document_id=batch.id, action="created")
            ).scalar_one()
            assert event.actor_user_id == actor.id
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            create_batch(BatchParams(item_code=item_code, batch_no="anónimo"))
        with audit_actor(str(actor.id), actor.name), pytest.raises(InventoryServiceError):
            create_batch(BatchParams(item_code=item_code, batch_no=f"S{suffix}"))
