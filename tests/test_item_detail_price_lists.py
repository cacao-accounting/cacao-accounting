# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Tabla de precios de compra y venta en el detalle del artículo."""

# pylint: disable=redefined-outer-name  # pytest injects fixtures as test arguments.

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    Entity,
    Item,
    ItemPrice,
    Modules,
    PriceList,
    Roles,
    RolesAccess,
    RolesUser,
    UOM,
    User,
    UserCompanyAccess,
    database,
)


@pytest.fixture
def item_price_detail_scenario():
    """Crea un artículo con listas de compra y venta en dos compañías."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6]
    local_company = f"l{suffix}"
    secret_company = f"s{suffix}"
    item_code = f"ITEM-{suffix}"
    editor_id = f"editor-{suffix}"
    reader_id = f"reader-{suffix}"

    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="inventory", default=False, enabled=True),
                Modules(module="admin", default=False, enabled=True),
                Modules(module="sales", default=False, enabled=True),
                Entity(
                    code=local_company,
                    name="Local",
                    company_name=f"Compañía Local {suffix}",
                    tax_id=f"TAX-L-{suffix}",
                    currency="NIO",
                    enabled=True,
                ),
                Entity(
                    code=secret_company,
                    name="Secret",
                    company_name=f"Compañía Secreta {suffix}",
                    tax_id=f"TAX-S-{suffix}",
                    currency="NIO",
                    enabled=True,
                ),
                UOM(code="EA", name="Each", is_active=True),
            ]
        )
        database.session.flush()
        database.session.add(
            Item(
                code=item_code,
                name=f"Artículo de prueba {suffix}",
                item_type="goods",
                is_stock_item=True,
                is_sale_item=True,
                is_purchase_item=True,
                default_uom="EA",
                is_active=True,
            )
        )
        database.session.commit()

        inventory_module_id = database.session.execute(database.select(Modules.id).filter_by(module="inventory")).scalar_one()
        database.session.add_all(
            [
                User(
                    id=editor_id,
                    user=editor_id,
                    name="Price Editor",
                    password=b"unused",
                    active=True,
                    company=local_company,
                    classification="admin",
                ),
                User(
                    id=reader_id,
                    user=reader_id,
                    name="Item Reader",
                    password=b"unused",
                    active=True,
                    company=local_company,
                ),
            ]
        )
        reader_role = Roles(name=f"item-reader-{suffix}", note="Consulta de inventario")
        database.session.add(reader_role)
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(rol_id=reader_role.id, module_id=inventory_module_id, access=True, view=True),
                RolesUser(user_id=reader_id, role_id=reader_role.id, active=True),
                UserCompanyAccess(user_id=editor_id, company_code=local_company),
                UserCompanyAccess(user_id=reader_id, company_code=local_company),
            ]
        )
        purchase_list = PriceList(
            name=f"Compra {suffix}",
            company=local_company,
            currency="NIO",
            is_buying=True,
            is_selling=False,
            is_active=True,
        )
        sale_list = PriceList(
            name=f"Venta {suffix}",
            company=local_company,
            currency="NIO",
            is_buying=False,
            is_selling=True,
            is_active=True,
        )
        empty_sale_list = PriceList(
            name=f"Venta sin precio {suffix}",
            company=local_company,
            currency="NIO",
            is_buying=False,
            is_selling=True,
            is_active=True,
        )
        inactive_list = PriceList(
            name=f"Lista inactiva {suffix}",
            company=local_company,
            currency="NIO",
            is_buying=False,
            is_selling=True,
            is_active=False,
        )
        secret_sale_list = PriceList(
            name=f"Venta secreta {suffix}",
            company=secret_company,
            currency="NIO",
            is_buying=False,
            is_selling=True,
            is_active=True,
        )
        database.session.add_all([purchase_list, sale_list, empty_sale_list, inactive_list, secret_sale_list])
        database.session.flush()
        purchase_price = ItemPrice(
            item_code=item_code,
            price_list_id=purchase_list.id,
            uom="EA",
            price=Decimal("12.50"),
        )
        sale_price = ItemPrice(
            item_code=item_code,
            price_list_id=sale_list.id,
            uom="EA",
            price=Decimal("18.75"),
            min_qty=Decimal("2"),
            valid_from=date(2026, 1, 1),
            valid_upto=date(2026, 12, 31),
        )
        inactive_price = ItemPrice(
            item_code=item_code,
            price_list_id=inactive_list.id,
            uom="EA",
            price=Decimal("77"),
        )
        secret_price = ItemPrice(
            item_code=item_code,
            price_list_id=secret_sale_list.id,
            uom="EA",
            price=Decimal("99"),
        )
        database.session.add_all([purchase_price, sale_price, inactive_price, secret_price])
        database.session.commit()
        ids = {
            "item_code": item_code,
            "local_company": local_company,
            "secret_company": secret_company,
            "purchase_list_name": purchase_list.name,
            "sale_list_name": sale_list.name,
            "empty_sale_list_name": empty_sale_list.name,
            "inactive_list_name": inactive_list.name,
            "secret_sale_list_name": secret_sale_list.name,
            "purchase_price_id": purchase_price.id,
            "sale_price_id": sale_price.id,
            "inactive_price_id": inactive_price.id,
            "secret_price_id": secret_price.id,
            "editor_id": editor_id,
            "reader_id": reader_id,
        }

    yield app, ids

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba con el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = 0
        session["_fresh"] = True
    return client


def test_detalle_muestra_precios_por_compania_y_lista_con_edicion_de_venta(item_price_detail_scenario):
    """El detalle muestra compra y venta, oculta compañías ajenas y solo edita venta."""
    app, ids = item_price_detail_scenario
    client = _authenticated_client(app, ids["editor_id"])
    item_url = f"/inventory/item/{ids['item_code']}"

    response = client.get(item_url)

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert ids["local_company"] in body
    assert ids["purchase_list_name"] in body
    assert ids["sale_list_name"] in body
    assert ids["empty_sale_list_name"] in body
    assert "12.50" in body
    assert "18.75" in body
    assert "NIO" in body
    assert "EA" in body
    assert "Solo lectura" in body
    assert "Sin precio" in body
    assert f"editSalePrice-{ids['sale_price_id']}" in body
    assert f"/settings/item-prices/{ids['sale_price_id']}" in body
    assert f'value="{item_url}"' in body
    assert ids["purchase_price_id"] not in body
    assert f"editSalePrice-{ids['purchase_price_id']}" not in body
    assert ids["secret_company"] not in body
    assert ids["secret_sale_list_name"] not in body
    assert ids["secret_price_id"] not in body
    assert ids["inactive_list_name"] not in body
    assert ids["inactive_price_id"] not in body


def test_editar_precio_de_venta_desde_detalle_vuelve_al_articulo(item_price_detail_scenario):
    """Guardar el precio de venta conserva criterios y regresa al detalle del artículo."""
    app, ids = item_price_detail_scenario
    client = _authenticated_client(app, ids["editor_id"])
    item_url = f"/inventory/item/{ids['item_code']}"

    response = client.post(
        f"/settings/item-prices/{ids['sale_price_id']}",
        data={"price": "21.50", "expected_price": "18.75", "return_url": item_url},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert response.history[0].status_code == 302
    assert response.history[0].headers["Location"] == item_url
    body = response.get_data(as_text=True)
    assert "Precio de item actualizado correctamente." in body
    assert "21.5" in body
    with app.app_context():
        updated = database.session.get(ItemPrice, ids["sale_price_id"])
        assert updated is not None
        assert updated.price == Decimal("21.50")
        assert updated.min_qty == Decimal("2")
        assert updated.valid_from == date(2026, 1, 1)
        assert updated.valid_upto == date(2026, 12, 31)


def test_errores_de_edicion_regresan_al_detalle_y_rechazan_destinos_externos(item_price_detail_scenario):
    """La versión desfasada no cambia el precio; un return_url externo se descarta."""
    app, ids = item_price_detail_scenario
    client = _authenticated_client(app, ids["editor_id"])
    item_url = f"/inventory/item/{ids['item_code']}"

    stale = client.post(
        f"/settings/item-prices/{ids['sale_price_id']}",
        data={"price": "99", "expected_price": "1", "return_url": item_url},
    )
    assert stale.status_code == 302
    assert stale.headers["Location"] == item_url
    with app.app_context():
        unchanged = database.session.get(ItemPrice, ids["sale_price_id"])
        assert unchanged is not None
        assert unchanged.price == Decimal("18.75")

    unsafe = client.post(
        f"/settings/item-prices/{ids['sale_price_id']}",
        data={"price": "21.50", "expected_price": "18.75", "return_url": "https://example.test/phishing"},
    )
    assert unsafe.status_code == 302
    assert unsafe.headers["Location"] == "/settings/item-prices"
    with app.app_context():
        updated = database.session.get(ItemPrice, ids["sale_price_id"])
        assert updated is not None
        assert updated.price == Decimal("21.50")


def test_usuario_sin_permiso_de_edicion_ve_precios_pero_no_formulario(item_price_detail_scenario):
    """Un lector de inventario no recibe formulario de venta ni puede actualizar tarifas."""
    app, ids = item_price_detail_scenario
    client = _authenticated_client(app, ids["reader_id"])
    item_url = f"/inventory/item/{ids['item_code']}"

    response = client.get(item_url)

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert ids["purchase_list_name"] in body
    assert ids["sale_list_name"] in body
    assert "12.50" in body
    assert "18.75" in body
    assert "editSalePrice-" not in body
    assert "/settings/item-prices/" not in body

    denied = client.post(
        f"/settings/item-prices/{ids['sale_price_id']}",
        data={"price": "99", "expected_price": "18.75", "return_url": item_url},
    )
    assert denied.status_code == 403
    with app.app_context():
        unchanged = database.session.get(ItemPrice, ids["sale_price_id"])
        assert unchanged is not None
        assert unchanged.price == Decimal("18.75")
