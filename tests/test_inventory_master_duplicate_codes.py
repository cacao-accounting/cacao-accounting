# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Validación de campos requeridos y códigos duplicados en maestros de inventario."""

from __future__ import annotations

from uuid import uuid4

import pytest

# pylint: disable=redefined-outer-name

from cacao_accounting.database import Accounts, UOM, Warehouse, WarehouseCompanyAccount, database


@pytest.fixture
def inventory_account(app):
    """Crea la cuenta de inventario que exige la configuración de bodega (#1739)."""
    suffix = uuid4().hex[:8].upper()
    code = f"INV{suffix}"
    with app.app_context():
        account = Accounts(
            entity="cacao",
            code=code,
            name="Inventario de prueba",
            classification="asset",
            account_type="inventory",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(account)
        database.session.commit()
        account_id = str(account.id)

    yield account_id

    with app.app_context():
        database.session.execute(
            database.delete(WarehouseCompanyAccount).where(WarehouseCompanyAccount.inventory_account_id == account_id)
        )
        account = database.session.execute(database.select(Accounts).filter_by(code=code)).scalar_one_or_none()
        if account is not None:
            database.session.delete(account)
        database.session.commit()


@pytest.fixture
def inventory_master_cleanup(app):
    """Registra códigos creados por las pruebas y elimina sus filas al finalizar."""
    created = {"uom": [], "warehouse": []}
    yield created
    with app.app_context():
        for code in created["warehouse"]:
            database.session.execute(
                database.delete(WarehouseCompanyAccount).where(WarehouseCompanyAccount.warehouse_code == code)
            )
            warehouse = database.session.execute(database.select(Warehouse).filter_by(code=code)).scalar_one_or_none()
            if warehouse is not None:
                database.session.delete(warehouse)
        for code in created["uom"]:
            uom = database.session.execute(database.select(UOM).filter_by(code=code)).scalar_one_or_none()
            if uom is not None:
                database.session.delete(uom)
        database.session.commit()


@pytest.fixture
def duplicate_inventory_codes(app):
    """Crea UOM y bodega existentes para probar rechazos de códigos repetidos."""
    suffix = uuid4().hex[:8].upper()
    codes = {"uom": f"U{suffix}", "warehouse": f"W{suffix}"}
    with app.app_context():
        database.session.add_all(
            [
                UOM(code=codes["uom"], name="Unidad existente"),
                Warehouse(code=codes["warehouse"], name="Bodega existente", company="cacao"),
            ]
        )
        database.session.commit()

    yield codes

    with app.app_context():
        database.session.execute(
            database.delete(WarehouseCompanyAccount).where(WarehouseCompanyAccount.warehouse_code == codes["warehouse"])
        )
        warehouse = database.session.execute(
            database.select(Warehouse).filter_by(code=codes["warehouse"])
        ).scalar_one_or_none()
        uom = database.session.execute(database.select(UOM).filter_by(code=codes["uom"])).scalar_one_or_none()
        if warehouse is not None:
            database.session.delete(warehouse)
        if uom is not None:
            database.session.delete(uom)
        database.session.commit()


@pytest.mark.parametrize("missing_field", ["code", "name"])
def test_uom_rejects_each_missing_required_field(app, authenticated_client, missing_field):
    """Each required UOM field is validated independently before persistence."""
    code = f"REQ{uuid4().hex[:8].upper()}"
    data = {"code": code, "name": "Unidad válida"}
    data[missing_field] = ""

    response = authenticated_client().post("/inventory/uom/new", data=data)

    assert response.status_code == 200
    assert "Este campo es obligatorio." in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(database.select(UOM).filter_by(code=data["code"])).scalar_one_or_none() is None


@pytest.mark.parametrize("missing_field", ["code", "name"])
def test_warehouse_rejects_each_missing_required_field(app, authenticated_client, inventory_account, missing_field):
    """Each required warehouse field is validated independently before persistence."""
    code = f"REQ{uuid4().hex[:8].upper()}"
    data = {
        "code": code,
        "name": "Bodega válida",
        "warehouse_company": ["cacao"],
        "warehouse_inventory_account_id": [inventory_account],
    }
    data[missing_field] = ""

    response = authenticated_client().post(
        "/inventory/warehouse/new",
        data=data,
    )

    assert response.status_code == 200
    assert "Este campo es obligatorio." in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(database.select(Warehouse).filter_by(code=data["code"])).scalar_one_or_none() is None


def test_uom_valid_post_persists_row(app, authenticated_client, inventory_master_cleanup):
    """A valid UOM POST stores the submitted code and name."""
    code = f"U{uuid4().hex[:8].upper()}"
    inventory_master_cleanup["uom"].append(code)

    response = authenticated_client().post("/inventory/uom/new", data={"code": code, "name": "Unidad válida"})

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/inventory/uom/list")
    with app.app_context():
        uom = database.session.execute(database.select(UOM).filter_by(code=code)).scalar_one()
        assert uom.name == "Unidad válida"


def test_warehouse_valid_post_persists_row(app, authenticated_client, inventory_master_cleanup, inventory_account):
    """A valid warehouse POST stores the warehouse and its company configuration."""
    code = f"W{uuid4().hex[:8].upper()}"
    inventory_master_cleanup["warehouse"].append(code)

    response = authenticated_client().post(
        "/inventory/warehouse/new",
        data={
            "code": code,
            "name": "Bodega válida",
            "warehouse_company": ["cacao"],
            "warehouse_inventory_account_id": [inventory_account],
        },
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/inventory/warehouse/list")
    with app.app_context():
        warehouse = database.session.execute(database.select(Warehouse).filter_by(code=code)).scalar_one()
        assert warehouse.name == "Bodega válida"
        assert warehouse.company == "cacao"
        configuration = database.session.execute(
            database.select(WarehouseCompanyAccount).filter_by(warehouse_code=code)
        ).scalar_one()
        assert configuration.company == "cacao"
        assert configuration.inventory_account_id == inventory_account
        assert configuration.is_active is True


def test_uom_duplicate_code_returns_controlled_error(app, authenticated_client, duplicate_inventory_codes):
    """A database uniqueness conflict returns to the form without duplicating the UOM."""
    code = duplicate_inventory_codes["uom"]

    response = authenticated_client().post("/inventory/uom/new", data={"code": code, "name": "Duplicada"})

    assert response.status_code == 200
    assert "El código ya está en uso." in response.get_data(as_text=True)
    with app.app_context():
        rows = database.session.execute(database.select(UOM).filter_by(code=code)).scalars().all()
        assert len(rows) == 1
        assert rows[0].name == "Unidad existente"


def test_warehouse_duplicate_code_returns_controlled_error(
    app, authenticated_client, duplicate_inventory_codes, inventory_account
):
    """A warehouse uniqueness conflict rolls back and preserves the original row."""
    code = duplicate_inventory_codes["warehouse"]

    response = authenticated_client().post(
        "/inventory/warehouse/new",
        data={
            "code": code,
            "name": "Duplicada",
            "warehouse_company": ["cacao"],
            "warehouse_inventory_account_id": [inventory_account],
        },
    )

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "El código ya está en uso." in html
    # #2605: el formulario rechazado conserva la selección y su etiqueta legible.
    with app.app_context():
        account = database.session.get(Accounts, inventory_account)
        expected_account_label = f"{account.code} - {account.name}"
    assert expected_account_label in html
    assert inventory_account in html
    with app.app_context():
        rows = database.session.execute(database.select(Warehouse).filter_by(code=code)).scalars().all()
        assert len(rows) == 1
        assert rows[0].name == "Bodega existente"
        configurations = (
            database.session.execute(database.select(WarehouseCompanyAccount).filter_by(warehouse_code=code)).scalars().all()
        )
        assert configurations == []
