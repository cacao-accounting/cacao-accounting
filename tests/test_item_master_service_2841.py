# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Escritura autorizada y edición parcial del maestro de artículos."""

import json
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import AuditTrail, Item, ItemUOMConversion, UOM, User, database
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.inventario.service import (
    InventoryServiceError,
    ItemParams,
    ItemUOMRow,
    create_item_with_uoms,
    update_item_with_uoms,
)


@pytest.mark.usefixtures("master_actor")
def test_item_partial_update_preserves_fields_conversions_and_audit(app):
    """La edición parcial no borra conversiones ni campos ausentes."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        base, box = f"B{suffix}", f"C{suffix}"
        database.session.add_all([UOM(code=base, name="Unidad"), UOM(code=box, name="Caja")])
        database.session.flush()
        item = create_item_with_uoms(
            ItemParams(
                name="Artículo",
                item_type="goods",
                is_stock_item=True,
                default_uom=base,
                description="Descripción",
                uom_rows=[ItemUOMRow(uom_code=box, conversion_factor=Decimal("12"))],
            ),
            code=f"I{suffix}",
        )
        database.session.commit()
        item_id, item_code = item.id, item.code
        update_item_with_uoms(item_code, {"name": "Artículo editado"})
        database.session.commit()
        database.session.expire_all()
        saved = database.session.get(Item, item_id)
        assert (saved.name, saved.description, saved.default_uom) == ("Artículo editado", "Descripción", base)
        conversion = database.session.execute(database.select(ItemUOMConversion).filter_by(item_code=item_code)).scalar_one()
        assert (conversion.from_uom, conversion.conversion_factor) == (box, Decimal("12"))
        events = (
            database.session.execute(
                database.select(AuditTrail).filter_by(document_type="item", document_id=item_id).order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        assert [event.action for event in events] == ["created", "updated"]
        assert all(event.actor_user_id == actor.id for event in events)
        assert json.loads(events[0].after_json)["uom_conversions"][0]["from_uom"] == box


@pytest.mark.usefixtures("master_actor")
def test_item_service_rejects_anonymous_and_invalid_web_choices(app):
    """El canal interno exige actor y aplica las opciones válidas del formulario."""
    with app.app_context():
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            create_item_with_uoms(ItemParams(name="Anónimo", default_uom=""), code="ANON-2841")
        for params in (
            ItemParams(name=" ", default_uom=""),
            ItemParams(name="Invalido", item_type="other", default_uom=""),
            ItemParams(name="Invalido", item_category_id="inexistente", default_uom=""),
            ItemParams(name="Invalido", currency="XXX", default_uom=""),
        ):
            with pytest.raises(InventoryServiceError):
                create_item_with_uoms(params, code="INVALID-2841")
        assert database.session.execute(database.select(Item).filter_by(code="INVALID-2841")).first() is None


@pytest.mark.usefixtures("master_actor")
def test_item_web_and_internal_create_share_fields_and_conversions(app, authenticated_client, entorno_contable):
    """El alta web y la interna producen el mismo artículo y conversión."""
    del entorno_contable
    suffix = uuid4().hex[:8]
    base, box = f"B{suffix}", f"C{suffix}"
    with app.app_context():
        database.session.add_all([UOM(code=base, name="Unidad"), UOM(code=box, name="Caja")])
        database.session.commit()
    web_name, service_name = f"Web {suffix}", f"Servicio {suffix}"
    response = authenticated_client("admin").post(
        "/inventory/item/new",
        data={
            "name": web_name,
            "item_type": "goods",
            "is_stock_item": "on",
            "is_purchase_item": "on",
            "is_sale_item": "on",
            "default_uom": base,
            "purchase_uom": box,
            "sale_uom": box,
            "uom_code": box,
            "uom_conversion_factor": "12",
            "currency": "NIO",
        },
    )
    assert response.status_code == 302
    with app.app_context():
        web = database.session.execute(database.select(Item).filter_by(name=web_name)).scalar_one()
        internal = create_item_with_uoms(
            ItemParams(
                name=service_name,
                item_type="goods",
                is_stock_item=True,
                default_uom=base,
                purchase_uom=box,
                sale_uom=box,
                currency="NIO",
                uom_rows=[ItemUOMRow(uom_code=box, conversion_factor=Decimal("12"))],
            ),
            code=f"S{suffix}",
        )
        database.session.commit()
        for item in (web, internal):
            assert (item.item_type, item.is_stock_item, item.default_uom, item.purchase_uom, item.sale_uom, item.currency) == (
                "goods",
                True,
                base,
                box,
                box,
                "NIO",
            )
            conversion = database.session.execute(
                database.select(ItemUOMConversion).filter_by(item_code=item.code)
            ).scalar_one()
            assert (conversion.from_uom, conversion.conversion_factor) == (box, Decimal("12"))
