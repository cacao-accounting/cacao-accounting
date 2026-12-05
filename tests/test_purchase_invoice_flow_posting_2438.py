# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: el posteo de factura actualiza caches de flujo de una OC aprobada."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect

from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    CompanyDefaultAccount,
    DocumentRelation,
    PurchaseInvoice,
    PurchaseMatchingConfig,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseReconciliation,
    Item,
    Party,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)


@pytest.mark.parametrize(("matching_type", "auto_reconcile"), [("2-way", False), ("3-way", True)])
@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_postear_factura_desde_recepcion_actualiza_caches_sin_error(
    request, environment_fixture, desktop_mode, matching_type, auto_reconcile
):
    """El posteo S2P confirma AP y cantidades derivadas sin mutar evidencia origen."""
    environment = request.getfixturevalue(environment_fixture)
    app = environment.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    suffix = uuid4().hex[:8].upper()
    company = "cacao"
    supplier_id = inspect(environment.supplier).identity[0]
    item_code = inspect(environment.item).identity[0]
    warehouse_code = inspect(environment.warehouse).identity[0]
    with app.app_context():
        supplier = database.session.get(Party, supplier_id)
        item = database.session.get(Item, item_code)
        warehouse = database.session.get(Warehouse, warehouse_code)
        assert supplier is not None and item is not None and warehouse is not None
        matching = database.session.execute(
            database.select(PurchaseMatchingConfig).filter_by(company=company)
        ).scalar_one_or_none()
        if matching is None:
            matching = PurchaseMatchingConfig(
                company=company,
                matching_type=matching_type,
                auto_reconcile=auto_reconcile,
            )
            database.session.add(matching)
        matching.matching_type = matching_type
        matching.auto_reconcile = auto_reconcile
        matching.bridge_account_required = False
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company=company)).scalar_one()
        bridge = database.session.execute(
            database.select(Accounts).filter_by(entity=company, code="2103")
        ).scalar_one_or_none()
        if bridge is None:
            bridge = Accounts(entity=company, code="2103", name="Puente de compras", account_type="bridge")
            database.session.add(bridge)
            database.session.flush()
        inventory_account = database.session.execute(
            database.select(Accounts).filter_by(entity=company, code="1109")
        ).scalar_one()
        defaults.bridge_account_id = bridge.id
        warehouse_account = database.session.execute(
            database.select(WarehouseCompanyAccount).filter_by(company=company, warehouse_code=warehouse.code)
        ).scalar_one_or_none()
        if warehouse_account is None:
            warehouse_account = WarehouseCompanyAccount(
                company=company,
                warehouse_code=warehouse.code,
                inventory_account_id=inventory_account.id,
            )
            database.session.add(warehouse_account)
        else:
            warehouse_account.inventory_account_id = inventory_account.id
        supplier_id, supplier_name = supplier.id, supplier.name
        item_code, item_name, item_uom = item.code, item.name, item.default_uom
        warehouse_code = warehouse.code
        order = PurchaseOrder(
            company=company,
            document_no=f"OC-2438-{suffix}",
            supplier_id=supplier_id,
            supplier_name=supplier_name,
            posting_date=date(2026, 5, 10),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(order)
        database.session.flush()
        order_line = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=item_code,
            item_name=item_name,
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom=item_uom,
            rate=Decimal("10"),
            amount=Decimal("50"),
        )
        receipt = PurchaseReceipt(
            company=company,
            document_no=f"REC-2438-{suffix}",
            supplier_id=supplier_id,
            supplier_name=supplier_name,
            purchase_order_id=order.id,
            posting_date=date(2026, 5, 11),
            docstatus=0,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add_all([order_line, receipt])
        database.session.flush()
        receipt_line = PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code=item_code,
            item_name=item_name,
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom=item_uom,
            rate=Decimal("10"),
            amount=Decimal("20"),
            warehouse=warehouse_code,
        )
        database.session.add(receipt_line)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company=company,
                source_type="purchase_order",
                source_id=order.id,
                source_item_id=order_line.id,
                target_type="purchase_receipt",
                target_id=receipt.id,
                target_item_id=receipt_line.id,
                relation_type="receipt",
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom=item_uom,
                rate=Decimal("10"),
                amount=Decimal("20"),
                revision=1,
                status="active",
            )
        )
        database.session.commit()
        order_id, order_line_id, receipt_id, receipt_line_id = order.id, order_line.id, receipt.id, receipt_line.id
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        user_id, auth_version = admin.id, admin.auth_version

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True

    received = client.post(f"/buying/purchase-receipt/{receipt_id}/submit", follow_redirects=True)
    assert received.status_code == 200
    assert "Recepción de compra aprobada." in received.get_data(as_text=True)

    created = client.post(
        f"/buying/purchase-invoice/new?from_receipt={receipt_id}",
        data={
            "from_receipt": receipt_id,
            "company": company,
            "supplier_id": supplier_id,
            "supplier_invoice_no": f"FAC-2438-{suffix}",
            "posting_date": "2026-05-12",
            "transaction_currency": "NIO",
            "document_type": "purchase_invoice",
            "item_code_0": item_code,
            "item_name_0": item_name,
            "qty_0": "2",
            "uom_0": item_uom,
            "rate_0": "10",
            "amount_0": "20",
            "source_type_0": "purchase_receipt",
            "source_id_0": receipt_id,
            "source_item_id_0": receipt_line_id,
        },
        follow_redirects=True,
    )
    assert created.status_code == 200
    assert "Factura de compra creada correctamente." in created.get_data(as_text=True)

    with app.app_context():
        invoice = database.session.execute(
            database.select(PurchaseInvoice).filter_by(supplier_invoice_no=f"FAC-2438-{suffix}")
        ).scalar_one()
        invoice_id = invoice.id

    submitted = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        order_line = database.session.get(PurchaseOrderItem, order_line_id)
        receipt_line = database.session.get(PurchaseReceiptItem, receipt_line_id)
        assert invoice is not None and invoice.docstatus == 1, submitted.get_data(as_text=True).split("alert", 1)[-1][:300]
        assert order_line is not None and order_line.qty == Decimal("5")
        assert order_line.received_qty == Decimal("2")
        assert order_line.billed_qty == Decimal("2")
        assert receipt_line is not None and receipt_line.qty == Decimal("2")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("20.0000")
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="purchase_receipt",
                source_id=receipt_id,
                source_item_id=receipt_line_id,
                target_type="purchase_invoice",
                target_id=invoice_id,
                status="active",
            )
        ).scalar_one()
        assert relation.qty == Decimal("2")
        assert database.session.get(PurchaseOrder, order_id) is not None
        reconciliations = (
            database.session.execute(database.select(PurchaseReconciliation).filter_by(purchase_invoice_id=invoice_id))
            .scalars()
            .all()
        )
        if auto_reconcile:
            assert len(reconciliations) == 1
            assert reconciliations[0].matching_type == "3-way"
            assert reconciliations[0].status == "reconciled"
            assert reconciliations[0].matched_amount == Decimal("20.0000")

        # The service may append matching evidence during posting, but direct
        # ORM insertion under a posted receipt remains rejected afterward.
        database.session.add(
            PurchaseReconciliation(
                company=company,
                purchase_order_id=order_id,
                purchase_receipt_id=receipt_id,
                purchase_invoice_id=invoice_id,
                matching_type="3-way",
                matched_amount=Decimal("20"),
                matched_date=date(2026, 5, 12),
                status="reconciled",
            )
        )
        with pytest.raises(ValueError, match="Los datos financieros posteados son inmutables"):
            database.session.flush()
        database.session.rollback()
