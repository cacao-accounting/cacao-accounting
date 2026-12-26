# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2834: RBAC de precios de compra/venta y accesos directos desde los menús."""

from __future__ import annotations

import io
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.pool import StaticPool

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
def price_role_scenario():
    """Escenario aislado con gerentes de venta y compra y listas de ambos tipos."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6]
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="admin", default=True, enabled=True),
                Modules(module="sales", default=True, enabled=True),
                Modules(module="purchases", default=True, enabled=True),
                Entity(
                    code="alpha",
                    name="Alpha",
                    company_name=f"Alpha {suffix}",
                    tax_id=f"TAX-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                UOM(code="UND", name="Unidad", is_active=True),
            ]
        )
        database.session.flush()
        database.session.add(
            Item(
                code=f"ART-{suffix}",
                name="Artículo precios",
                item_type="service",
                is_stock_item=False,
                is_sale_item=True,
                is_purchase_item=True,
                default_uom="UND",
                is_active=True,
            )
        )
        database.session.flush()
        database.session.add_all(
            [
                User(id=f"sales-{suffix}", user=f"sales-{suffix}", name="Ventas", password=b"x", active=True, company="alpha"),
                User(
                    id=f"buyer-{suffix}",
                    user=f"buyer-{suffix}",
                    name="Compras",
                    password=b"x",
                    active=True,
                    company="alpha",
                ),
                User(
                    id=f"revoked-{suffix}",
                    user=f"revoked-{suffix}",
                    name="Revocado",
                    password=b"x",
                    active=True,
                    company="alpha",
                ),
                User(
                    id=f"member-{suffix}", user=f"member-{suffix}", name="Miembro", password=b"x", active=True, company="alpha"
                ),
            ]
        )
        sales_module = database.session.execute(database.select(Modules.id).filter_by(module="sales")).scalar_one()
        purchases_module = database.session.execute(database.select(Modules.id).filter_by(module="purchases")).scalar_one()
        sales_role = Roles(name="sales_manager", note="Gerente de Ventas")
        purchases_role = Roles(name="purchasing_manager", note="Jefe de Compras")
        database.session.add_all([sales_role, purchases_role])
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(
                    rol_id=sales_role.id,
                    module_id=sales_module,
                    access=True,
                    view=True,
                    edit=True,
                    setup=True,
                ),
                RolesAccess(
                    rol_id=purchases_role.id,
                    module_id=purchases_module,
                    access=True,
                    view=True,
                    edit=True,
                    setup=True,
                ),
                RolesUser(user_id=f"sales-{suffix}", role_id=sales_role.id, active=True),
                RolesUser(user_id=f"buyer-{suffix}", role_id=purchases_role.id, active=True),
                RolesUser(user_id=f"revoked-{suffix}", role_id=sales_role.id, active=False),
                UserCompanyAccess(user_id=f"sales-{suffix}", company_code="alpha"),
                UserCompanyAccess(user_id=f"buyer-{suffix}", company_code="alpha"),
                UserCompanyAccess(user_id=f"revoked-{suffix}", company_code="alpha"),
                UserCompanyAccess(user_id=f"member-{suffix}", company_code="alpha"),
            ]
        )
        selling = PriceList(
            name=f"Venta {suffix}", company="alpha", currency="NIO", is_selling=True, is_buying=False, is_active=True
        )
        buying = PriceList(
            name=f"Compra {suffix}", company="alpha", currency="NIO", is_selling=False, is_buying=True, is_active=True
        )
        database.session.add_all([selling, buying])
        database.session.flush()
        database.session.add(
            ItemPrice(
                item_code=f"ART-{suffix}",
                price_list_id=selling.id,
                uom="UND",
                price=Decimal("10"),
                min_qty=Decimal("0"),
            )
        )
        database.session.commit()
        ids = {
            "sales": f"sales-{suffix}",
            "buyer": f"buyer-{suffix}",
            "revoked": f"revoked-{suffix}",
            "member": f"member-{suffix}",
            "item": f"ART-{suffix}",
            "selling_name": selling.name,
            "buying_name": buying.name,
            "selling_id": selling.id,
            "buying_id": buying.id,
        }
    yield application, ids
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def _client(application, user_id: str):
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_ventas_solo_administra_listas_y_precios_de_venta(price_role_scenario):
    """El gerente de ventas no ve ni modifica listas de compra."""
    application, ids = price_role_scenario
    client = _client(application, ids["sales"])

    response = client.get("/settings/price-lists?kind=selling")
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert ids["selling_name"] in body
    assert ids["buying_name"] not in body

    forbidden = client.post(f"/settings/price-lists/{ids['buying_id']}", data={"edit_name": "No permitido"})
    assert forbidden.status_code == 403

    price_forbidden = client.post(
        "/settings/item-prices",
        data={"price_list_id": ids["buying_id"], "item_code": ids["item"], "uom": "UND", "price": "5", "min_qty": "0"},
    )
    assert price_forbidden.status_code == 403

    menu = client.get("/sales", follow_redirects=True).get_data(as_text=True)
    assert "kind=selling" in menu
    assert "Listas de precios de venta" in menu


def test_compras_administra_precios_de_compra_y_acceso_directo(price_role_scenario):
    """El jefe de compras edita precios de compra y tiene enlace directo en su menú."""
    application, ids = price_role_scenario
    client = _client(application, ids["buyer"])

    response = client.get("/settings/price-lists?kind=buying")
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert ids["buying_name"] in body
    assert ids["selling_name"] not in body

    renamed_name = f"Compra editada {ids['buying_name']}"
    updated = client.post(
        f"/settings/price-lists/{ids['buying_id']}",
        data={
            "edit_name": renamed_name,
            "company": "alpha",
            "currency": "NIO",
            "is_buying": "on",
            "is_active": "on",
        },
    )
    assert updated.status_code == 302

    created = client.post(
        "/settings/item-prices",
        data={"price_list_id": ids["buying_id"], "item_code": ids["item"], "uom": "UND", "price": "5.50", "min_qty": "0"},
    )
    assert created.status_code == 302
    with application.app_context():
        price = database.session.execute(database.select(ItemPrice).filter_by(price_list_id=ids["buying_id"])).scalar_one()
        price_id = price.id
        assert price.price == Decimal("5.50")

    edited = client.post(f"/settings/item-prices/{price_id}", data={"price": "6.25", "expected_price": "5.50"})
    assert edited.status_code == 302
    with application.app_context():
        assert database.session.get(ItemPrice, price_id).price == Decimal("6.25")

    item_prices_page = client.get(f"/settings/item-prices?price_list_id={ids['buying_id']}")
    assert item_prices_page.status_code == 200
    assert renamed_name in item_prices_page.get_data(as_text=True)

    csv_file = (
        "Compañía,Lista de precios,Artículo,UOM,Precio,Cantidad mínima,Válido desde,Válido hasta\n"
        f"alpha,{renamed_name},{ids['item']},UND,7.75,0,,\n"
    ).encode("utf-8")
    preview = client.post(
        "/settings/item-prices/import/preview",
        data={"file": (io.BytesIO(csv_file), "compras.csv")},
        content_type="multipart/form-data",
    )
    assert preview.status_code == 200
    assert "Actualizar" in preview.get_data(as_text=True)
    confirm = client.post("/settings/item-prices/import/confirm", follow_redirects=True)
    assert confirm.status_code == 200
    with application.app_context():
        assert database.session.get(ItemPrice, price_id).price == Decimal("7.75")

    menu = client.get("/buying", follow_redirects=True).get_data(as_text=True)
    assert "kind=buying" in menu
    assert "Listas de precios de compra" in menu

    selling_forbidden = client.post(f"/settings/price-lists/{ids['selling_id']}", data={"edit_name": "No permitido"})
    assert selling_forbidden.status_code == 403


def test_roles_revocados_o_sin_rol_no_acceden_a_precios(price_role_scenario):
    """Un rol revocado o sin rol de gerencia no administra listas de precios."""
    application, ids = price_role_scenario
    assert _client(application, ids["revoked"]).get("/settings/price-lists").status_code == 403
    assert _client(application, ids["member"]).get("/settings/price-lists").status_code == 403
    menu_member = _client(application, ids["member"]).get("/sales", follow_redirects=True).get_data(as_text=True)
    assert "kind=selling" not in menu_member
    assert "ca-no-access" in menu_member


def test_lista_con_precios_no_cambia_compania_ni_moneda(price_role_scenario):
    """Cambiar compañía o moneda no reinterpreta precios ya configurados."""
    application, ids = price_role_scenario
    with application.app_context():
        suffix = ids["buyer"].rsplit("-", maxsplit=1)[-1]
        database.session.add_all(
            [
                Currency(code="USD", name="Dólar", decimals=2, active=True, default=False),
                Entity(
                    code="beta",
                    name="Beta",
                    company_name=f"Beta {suffix}",
                    tax_id=f"TAX-BETA-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                UserCompanyAccess(user_id=ids["buyer"], company_code="beta"),
                ItemPrice(
                    item_code=ids["item"],
                    price_list_id=ids["buying_id"],
                    uom="UND",
                    price=Decimal("25"),
                    min_qty=Decimal("0"),
                ),
            ]
        )
        database.session.commit()

    client = _client(application, ids["buyer"])
    changes = (
        {"company": "beta", "currency": "NIO"},
        {"company": "alpha", "currency": "USD"},
    )
    for change in changes:
        response = client.post(
            f"/settings/price-lists/{ids['buying_id']}",
            data={
                **change,
                "edit_name": ids["buying_name"],
                "is_buying": "on",
                "is_active": "on",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "No se puede cambiar la compañía o moneda" in response.get_data(as_text=True)

    with application.app_context():
        price_list = database.session.get(PriceList, ids["buying_id"])
        price = database.session.execute(database.select(ItemPrice).filter_by(price_list_id=ids["buying_id"])).scalar_one()
        assert price_list.company == "alpha"
        assert price_list.currency == "NIO"
        assert price.price == Decimal("25")
