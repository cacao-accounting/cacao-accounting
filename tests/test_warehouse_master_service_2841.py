# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Alta de bodegas y cuentas mediante los canales web y Python."""

import json
from uuid import uuid4

import pytest

from cacao_accounting.database import Accounts, AuditTrail, User, Warehouse, WarehouseCompanyAccount, database
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.inventario.master_data_service import create_warehouse


@pytest.fixture
def warehouse_account(app):
    """Crea una cuenta real de inventario para la compañía del actor."""
    with app.app_context():
        account = Accounts(
            entity="cacao",
            code=f"I{uuid4().hex[:8]}",
            name="Inventario",
            classification="asset",
            account_type="inventory",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(account)
        database.session.commit()
        return account.id


def test_warehouse_web_and_service_persist_company_and_audit(app, authenticated_client, warehouse_account):
    """Ambos canales conservan la cuenta y registran al actor y la configuración."""
    suffix = uuid4().hex[:8]
    web_code, service_code = f"W{suffix}", f"S{suffix}"
    response = authenticated_client("admin").post(
        "/inventory/warehouse/new",
        data={
            "code": web_code,
            "name": "Bodega",
            "warehouse_company": "cacao",
            "warehouse_inventory_account_id": warehouse_account,
        },
    )
    assert response.status_code == 302
    with app.app_context():
        user = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(user.id), user.name):
            create_warehouse(service_code, "Bodega", [{"company": "cacao", "inventory_account_id": warehouse_account}])
            database.session.commit()
        for code in (web_code, service_code):
            warehouse = database.session.execute(database.select(Warehouse).filter_by(code=code)).scalar_one()
            link = database.session.execute(
                database.select(WarehouseCompanyAccount).filter_by(warehouse_code=code)
            ).scalar_one()
            assert (warehouse.name, warehouse.company, link.inventory_account_id) == ("Bodega", "cacao", warehouse_account)
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="warehouse", document_id=warehouse.id, action="created")
            ).scalar_one()
            assert event.actor_user_id == user.id
            assert json.loads(event.after_json)["company_settings"][0]["inventory_account_id"] == warehouse_account


def test_warehouse_rejects_anonymous_or_invalid_company_configuration(app, warehouse_account):
    """Sin identidad o con referencia inválida no se crea evidencia parcial."""
    code = f"W{uuid4().hex[:8]}"
    rows = [{"company": "cacao", "inventory_account_id": warehouse_account}]
    with app.app_context():
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            create_warehouse(code, "Bodega", rows)
        user = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(user.id), user.name), pytest.raises(ValueError):
            create_warehouse(code, "Bodega", [{"company": "cacao", "inventory_account_id": "inexistente"}])
        database.session.rollback()
        assert database.session.execute(database.select(Warehouse).filter_by(code=code)).first() is None
        assert (
            database.session.execute(database.select(WarehouseCompanyAccount).filter_by(warehouse_code=code)).first() is None
        )
