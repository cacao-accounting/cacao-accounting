# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1435: el expediente de landed cost parte de una orden y alimenta la recepción."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import re
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    DocumentRelation,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostItem,
    Item,
    Party,
    PurchaseMatchingConfig,
    PurchaseOrder,
    PurchaseOrderItem,
    StockLedgerEntry,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)


def _seed_source_order(app) -> dict[str, str]:
    """Configure supplier, item, accounts and an approved purchase order."""
    suffix = uuid4().hex[:8].upper()
    item_code = f"LC-{suffix}"
    posting_date = date(2026, 5, 20)

    with app.app_context():
        item = Item(
            code=item_code,
            name="Artículo importado",
            item_type="goods",
            is_active=True,
            is_purchase_item=True,
            is_stock_item=True,
            default_uom="UND",
        )
        warehouse = database.session.execute(select(Warehouse).filter_by(company="cacao")).scalar_one()
        inventory_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        inventory_account.account_type = "inventory"
        bridge_account = Accounts(
            entity="cacao",
            code=f"LCB{suffix}",
            name="Puente de landed cost",
            classification="liability",
            account_type="bridge",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(bridge_account)
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.bridge_account_id = bridge_account.id
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        matching = database.session.execute(select(PurchaseMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
        if matching is None:
            matching = PurchaseMatchingConfig(
                company="cacao",
                matching_type="2-way",
                require_purchase_order=False,
                bridge_account_required=False,
                auto_reconcile=False,
            )
            database.session.add(matching)
        matching.require_purchase_order = False
        matching.bridge_account_required = False
        matching.auto_reconcile = False
        warehouse_account = database.session.execute(
            select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=warehouse.code)
        ).scalar_one_or_none()
        if warehouse_account is None:
            database.session.add(
                WarehouseCompanyAccount(
                    company="cacao",
                    warehouse_code=warehouse.code,
                    inventory_account_id=inventory_account.id,
                    is_active=True,
                )
            )
        else:
            warehouse_account.inventory_account_id = inventory_account.id
            warehouse_account.is_active = True
        database.session.add(item)
        database.session.flush()
        order = PurchaseOrder(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"PO-1435-{suffix}",
            posting_date=posting_date,
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(order)
        database.session.flush()
        order_item = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=item_code,
            item_name=item.name,
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("200"),
            warehouse=warehouse.code,
        )
        database.session.add(order_item)
        database.session.commit()
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        return {
            "item_code": item_code,
            "item_name": item.name,
            "supplier_id": str(supplier.id),
            "admin_id": str(admin.id),
            "auth_version": str(admin.auth_version),
            "warehouse_code": warehouse.code,
            "posting_date": posting_date.isoformat(),
            "order_id": str(order.id),
            "order_item_id": str(order_item.id),
        }


def _create_landed_cost_draft(client, seed: dict[str, str], *, include_warehouse: bool = True) -> str:
    """Create a landed cost from its order through the real HTTP form."""
    data = {
        "company": "cacao",
        "posting_date": seed["posting_date"],
        "from_order": seed["order_id"],
        "allocation_method": "by_value",
        "item_item_code_0": seed["item_code"],
        "item_item_name_0": "Artículo importado",
        "item_qty_0": "2",
        "item_uom_0": "UND",
        "item_rate_0": "100.00",
        "item_source_type_0": "purchase_order",
        "item_source_id_0": seed["order_id"],
        "item_source_item_id_0": seed["order_item_id"],
        "charge_concept_0": "Flete",
        "charge_type_0": "charge",
        "charge_amount_0": "20",
        "charge_accounting_treatment_0": "capitalizable_inventory_cost",
        "charge_supplier_id_0": seed["supplier_id"],
        "charge_support_reference_0": "SOPORTE-1435",
    }
    if include_warehouse:
        data["warehouse_0"] = seed["warehouse_code"]
    response = client.post("/buying/import-landed-cost/new", data=data)

    assert response.status_code == 302
    with client.application.app_context():
        landed_cost = database.session.execute(
            select(ImportLandedCost).filter_by(purchase_order_id=seed["order_id"])
        ).scalar_one()
        line = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed_cost.id)
        ).scalar_one()
        relation = database.session.execute(
            select(DocumentRelation).filter_by(
                source_type="purchase_order",
                source_id=seed["order_id"],
                source_item_id=seed["order_item_id"],
                target_type="import_landed_cost",
                target_id=landed_cost.id,
                target_item_id=line.id,
                status="active",
            )
        ).scalar_one()

        assert line.item_code == seed["item_code"]
        assert (line.qty, line.uom, line.rate, line.amount, line.base_amount) == (
            Decimal("2"),
            "UND",
            Decimal("100"),
            Decimal("200"),
            Decimal("200"),
        )
        assert line.warehouse == seed["warehouse_code"]
        assert (relation.qty, relation.qty_in_base_uom) == (Decimal("2"), Decimal("2"))
        return str(landed_cost.id)


def test_totales_del_expediente_separan_base_cargos_y_formatean_moneda(entorno_contable_sqlite_persistente):
    """El resumen muestra base de mercancía y cargos en renglones monetarios distintos."""
    app = entorno_contable_sqlite_persistente.app
    seed = _seed_source_order(app)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = seed["admin_id"]
        session["_auth_version"] = int(seed["auth_version"])
        session["_fresh"] = True

    landed_cost_id = _create_landed_cost_draft(client, seed)
    with app.app_context():
        landed = database.session.get(ImportLandedCost, landed_cost_id)
        assert landed is not None
        assert landed.total_base_amount == Decimal("200")
        assert landed.total_charges_amount == Decimal("20")
        assert landed.total_inventory_value == Decimal("220")
        assert landed.grand_total == Decimal("220")

    response = client.get(f"/buying/import-landed-cost/{landed_cost_id}")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "NIO 200.00" in html
    assert "NIO 20.00" in html
    assert "NIO 220.00" in html
    assert "200.00000000" not in html


def test_detalle_recalcula_base_de_mercancia_en_expedientes_historicos(entorno_contable_sqlite_persistente):
    """Un expediente previo con total_base inflado muestra solo la base de sus líneas."""
    app = entorno_contable_sqlite_persistente.app
    seed = _seed_source_order(app)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = seed["admin_id"]
        session["_auth_version"] = int(seed["auth_version"])
        session["_fresh"] = True

    landed_cost_id = _create_landed_cost_draft(client, seed)
    with app.app_context():
        landed = database.session.get(ImportLandedCost, landed_cost_id)
        assert landed is not None
        landed.total_base_amount = Decimal("220")
        database.session.commit()

    response = client.get(f"/buying/import-landed-cost/{landed_cost_id}")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert re.search(r"Total base.*?NIO 200\.00", html, re.DOTALL)
    assert not re.search(r"Total base.{0,300}NIO 220\.00", html, re.DOTALL)
    assert "220.00000000" not in html


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_alta_http_desde_orden_y_recepcion_vinculada(request, environment_fixture, desktop_mode):
    """Approving the shipment does not post; its receipt form imports the lines."""
    app = request.getfixturevalue(environment_fixture).app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _seed_source_order(app)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = seed["admin_id"]
        session["_auth_version"] = int(seed["auth_version"])
        session["_fresh"] = True

    landed_cost_id = _create_landed_cost_draft(client, seed)
    response = client.post(f"/buying/import-landed-cost/{landed_cost_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        landed = database.session.get(ImportLandedCost, landed_cost_id)
        assert landed is not None and landed.docstatus == 1
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=landed_cost_id)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=landed_cost_id)).scalars().all() == []

    response = client.get(f"/buying/purchase-receipt/new?from_landed_cost={landed_cost_id}&from_order={seed['order_id']}")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f'name="from_landed_cost" value="{landed_cost_id}"' in html
    assert "source_type=import_landed_cost" in html
    pending = client.get(
        "/api/document-flow/pending-lines?source_type=import_landed_cost"
        f"&target_type=purchase_receipt&source_id={landed_cost_id}&company=cacao"
    )
    assert pending.status_code == 200
    lines = pending.get_json()["items"]
    assert [(line["item_code"], line["pending_qty_in_base_uom"]) for line in lines] == [(seed["item_code"], "2.000000000")]


def test_alta_sin_warehouse_explicito_hereda_bodega_de_la_orden(entorno_contable_sqlite_persistente):
    """La línea hereda la bodega de la orden origen aunque el formulario no la envíe."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _seed_source_order(app)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = seed["admin_id"]
        session["_auth_version"] = int(seed["auth_version"])
        session["_fresh"] = True

    _create_landed_cost_draft(client, seed, include_warehouse=False)
