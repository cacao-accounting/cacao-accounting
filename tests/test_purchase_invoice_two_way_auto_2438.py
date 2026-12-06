# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: la conciliación 2-way automática postea contra una OC aprobada."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect

from cacao_accounting.compras.purchase_reconciliation_service import (
    MatchingConfig,
    MatchingResult,
    MatchingType,
    ToleranceType,
    _evaluate_matching_result,
)
from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    CompanyParty,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseMatchingConfig,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReconciliation,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)


def _strict_two_way_config(**overrides) -> MatchingConfig:
    """Build a strict 2-way configuration, optionally relaxing one tolerance."""
    values = {
        "matching_type": MatchingType.TWO_WAY.value,
        "price_tolerance_type": ToleranceType.PERCENTAGE.value,
        "price_tolerance_value": Decimal("0"),
        "qty_tolerance_type": ToleranceType.PERCENTAGE.value,
        "qty_tolerance_value": Decimal("0"),
        "require_purchase_order": True,
        "bridge_account_required": False,
        "auto_reconcile": True,
        "allow_price_difference": False,
    }
    values.update(overrides)
    return MatchingConfig(**values)


def test_two_way_mismatch_is_not_reconciled_and_tolerance_is_bounded():
    """Overbilling, over-receiving, or a subdeclared amount must fail strict matching."""
    config = _strict_two_way_config()
    over_qty = _evaluate_matching_result(
        total_invoiced_qty=Decimal("6"),
        total_reference_qty=Decimal("5"),
        total_price_difference=Decimal("10"),
        total_amount_difference=Decimal("10"),
        total_reference_amount=Decimal("50"),
        config=config,
    )
    over_price = _evaluate_matching_result(
        total_invoiced_qty=Decimal("5"),
        total_reference_qty=Decimal("5"),
        total_price_difference=Decimal("2"),
        total_amount_difference=Decimal("2"),
        total_reference_amount=Decimal("50"),
        config=config,
    )
    under_billed_same_qty = _evaluate_matching_result(
        total_invoiced_qty=Decimal("5"),
        total_reference_qty=Decimal("5"),
        total_price_difference=Decimal("-2"),
        total_amount_difference=Decimal("-2"),
        total_reference_amount=Decimal("50"),
        config=config,
    )

    assert over_qty is MatchingResult.MATCH_FAILED
    assert over_price is MatchingResult.MATCH_FAILED
    assert under_billed_same_qty is MatchingResult.MATCH_FAILED

    tolerant = _evaluate_matching_result(
        total_invoiced_qty=Decimal("5"),
        total_reference_qty=Decimal("5"),
        total_price_difference=Decimal("2"),
        total_amount_difference=Decimal("2"),
        total_reference_amount=Decimal("50"),
        config=_strict_two_way_config(price_tolerance_value=Decimal("5")),
    )
    assert tolerant is MatchingResult.MATCH_OK


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_postear_factura_2way_con_auto_conciliacion(request, environment_fixture, desktop_mode):
    """El matching 2-way se registra bajo la OC posteada sin abrir inserts externos."""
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
            matching = PurchaseMatchingConfig(company=company)
            database.session.add(matching)
        matching.matching_type = "2-way"
        matching.auto_reconcile = True
        matching.require_purchase_order = True
        matching.bridge_account_required = False
        supplier_flags = database.session.execute(
            database.select(CompanyParty).filter_by(company=company, party_id=supplier_id)
        ).scalar_one()
        supplier_flags.allow_purchase_invoice_without_receipt = True
        supplier_flags.allow_purchase_invoice_without_order = True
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
        order = PurchaseOrder(
            company=company,
            document_no=f"OC-2WAY-{suffix}",
            supplier_id=supplier_id,
            supplier_name=supplier.name,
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
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom=item.default_uom,
            rate=Decimal("10"),
            amount=Decimal("50"),
        )
        database.session.add(order_line)
        database.session.commit()
        order_id, order_line_id = order.id, order_line.id
        item_code, item_name, item_uom = item.code, item.name, item.default_uom
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        user_id, auth_version = admin.id, admin.auth_version

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True

    created = client.post(
        f"/buying/purchase-invoice/new?from_order={order_id}",
        data={
            "from_order": order_id,
            "company": company,
            "supplier_id": supplier_id,
            "supplier_invoice_no": f"FAC-2WAY-{suffix}",
            "posting_date": "2026-05-12",
            "transaction_currency": "NIO",
            "document_type": "purchase_invoice",
            "item_code_0": item_code,
            "item_name_0": item_name,
            "qty_0": "5",
            "uom_0": item_uom,
            "rate_0": "10",
            "amount_0": "50",
            "source_type_0": "purchase_order",
            "source_id_0": order_id,
            "source_item_id_0": order_line_id,
        },
        follow_redirects=True,
    )
    assert created.status_code == 200
    assert "Factura de compra creada correctamente." in created.get_data(as_text=True)
    with app.app_context():
        invoice = database.session.execute(
            database.select(PurchaseInvoice).filter_by(supplier_invoice_no=f"FAC-2WAY-{suffix}")
        ).scalar_one()
        invoice_id = invoice.id

    submitted = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        reconciliations = (
            database.session.execute(database.select(PurchaseReconciliation).filter_by(purchase_invoice_id=invoice_id))
            .scalars()
            .all()
        )
        assert len(reconciliations) == 1
        reconciliation = reconciliations[0]
        assert reconciliation.matching_type == "2-way"
        assert reconciliation.purchase_receipt_id is None
        assert reconciliation.status == "reconciled"

        # Un insert externo bajo la OC posteada sigue rechazado.
        database.session.add(
            PurchaseReconciliation(
                company=company,
                purchase_order_id=order_id,
                purchase_receipt_id=None,
                purchase_invoice_id=invoice_id,
                matching_type="2-way",
                matched_amount=Decimal("50"),
                matched_date=date(2026, 5, 12),
                status="reconciled",
            )
        )
        with pytest.raises(ValueError, match="Los datos financieros posteados son inmutables"):
            database.session.flush()
        database.session.rollback()
