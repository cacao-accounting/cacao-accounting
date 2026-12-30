# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Listas de precios mediante la web y consumidores internos."""

import json
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.admin.price_list_service import create_price_list, update_price_list
from cacao_accounting.database import AuditTrail, Item, ItemPrice, PriceList, UOM, User, database
from cacao_accounting.internal_control_service import audit_actor


def test_price_list_web_and_service_match_and_audit(app, authenticated_client):
    """Ambos canales persisten banderas y auditoría bajo el mismo actor."""
    suffix = uuid4().hex[:8]
    web_name = f"Web {suffix} "
    service_name = f"Servicio {suffix} "
    values = {"company": "cacao", "currency": "NIO", "is_selling": "on", "is_active": "on"}
    response = authenticated_client("admin").post("/settings/price-lists", data={**values, "name": web_name})
    assert response.status_code == 302
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        web = database.session.execute(database.select(PriceList).filter_by(name=web_name)).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            internal = create_price_list({**values, "name": service_name})
            database.session.commit()
            assert internal.name == service_name
            update_price_list(internal.id, {"name": "Edición parcial"}, partial=True)
            database.session.commit()
        for price_list in (web, internal):
            assert (price_list.company, price_list.currency, price_list.is_selling, price_list.is_active) == (
                "cacao",
                "NIO",
                True,
                True,
            )
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="price_list", document_id=price_list.id, action="created")
            ).scalar_one()
            assert event.actor_user_id == actor.id
        assert web.name == web_name
        assert internal.name == "Edición parcial"


def test_price_list_rejects_blank_name_in_web_and_service(app, authenticated_client):
    """El alta web y su servicio rechazan nombres vacíos incluso sin validación del navegador."""
    values = {"company": "cacao", "currency": "NIO", "is_selling": "on", "is_active": "on"}
    blank_names = ("", "   ")
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(actor.id), actor.name):
            for name in blank_names:
                with pytest.raises(ValueError, match="nombre de la lista de precios es obligatorio"):
                    create_price_list({**values, "name": name})

    client = authenticated_client("admin")
    for name in blank_names:
        response = client.post("/settings/price-lists", data={**values, "name": name})
        assert response.status_code == 302

    with app.app_context():
        assert database.session.execute(database.select(PriceList).where(PriceList.name.in_(blank_names))).first() is None


def test_price_list_default_propagation_and_transactional_audit(app):
    """La lista predeterminada genera tarifas y reemplaza la anterior atómicamente."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        unit = UOM(code=f"U{suffix}", name="Unidad")
        database.session.add(unit)
        database.session.flush()
        item = Item(
            code=f"I{suffix}",
            name="Artículo",
            default_uom=unit.code,
            item_type="goods",
            is_sale_item=True,
            is_active=True,
            standard_rate=Decimal("12.5"),
        )
        database.session.add(item)
        database.session.commit()
        with audit_actor(str(actor.id), actor.name):
            first = create_price_list(
                {
                    "name": f"Primera {suffix}",
                    "company": "cacao",
                    "currency": "NIO",
                    "is_selling": True,
                    "is_default": True,
                    "is_active": True,
                }
            )
            database.session.commit()
            second = create_price_list(
                {
                    "name": f"Segunda {suffix}",
                    "company": "cacao",
                    "currency": "NIO",
                    "is_selling": True,
                    "is_default": True,
                    "is_active": True,
                }
            )
            database.session.commit()
        database.session.refresh(first)
        assert first.is_default is False
        price = database.session.execute(
            database.select(ItemPrice).filter_by(price_list_id=second.id, item_code=item.code)
        ).scalar_one()
        assert price.price == Decimal("12.5")
        event = database.session.execute(
            database.select(AuditTrail).filter_by(document_type="price_list", document_id=second.id)
        ).scalar_one()
        snapshot = json.loads(event.after_json)
        assert first.id in snapshot["replaced_defaults"]
        assert any(row["item_code"] == item.code for row in snapshot["item_prices"])


def test_price_list_rejects_anonymous_and_unauthorized_actor(app):
    """No se confía en compañía ni permiso declarados por el payload."""
    values = {"name": "No autorizada", "company": "cacao", "currency": "NIO", "is_selling": True, "is_active": True}
    with app.app_context():
        denied = database.session.execute(database.select(User).filter_by(user="no_access")).scalar_one()
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            create_price_list(values)
        with audit_actor(str(denied.id), denied.name), pytest.raises(PermissionError):
            create_price_list(values)
        assert database.session.execute(database.select(PriceList).filter_by(name=values["name"])).first() is None
