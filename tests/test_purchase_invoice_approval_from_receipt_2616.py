# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2616: aprobar una factura de compra creada desde la recepción.

La conciliación automática no debe insertar un encabezado provisional con
``matched_amount`` en cero para luego reescribirlo: el guard append-only
rechaza esa mutación y la aprobación completa hace rollback, dejando la
factura en borrador y sin asientos GL.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import event, inspect

from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    CompanyDefaultAccount,
    CompanyParty,
    DocumentRelation,
    GLEntry,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseInvoiceReceiptAllocation,
    PurchaseMatchingConfig,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseReconciliation,
    PurchaseReconciliationItem,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)


def _approved_receipt_flow(
    environment,
    *,
    suffix: str,
    matching_type: str = "3-way",
    require_purchase_order: bool = True,
) -> dict[str, str]:
    """Crea una OC con su recepción aprobada y devuelve los identificadores."""
    app = environment.app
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
        matching.matching_type = matching_type
        matching.auto_reconcile = True
        matching.require_purchase_order = require_purchase_order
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
        order = PurchaseOrder(
            company=company,
            document_no=f"OC-2616-{suffix}",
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
        receipt = PurchaseReceipt(
            company=company,
            document_no=f"REC-2616-{suffix}",
            supplier_id=supplier_id,
            supplier_name=supplier.name,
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
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom=item.default_uom,
            rate=Decimal("10"),
            amount=Decimal("50"),
            warehouse=warehouse.code,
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
                qty=Decimal("5"),
                qty_in_base_uom=Decimal("5"),
                uom=item.default_uom,
                rate=Decimal("10"),
                amount=Decimal("50"),
                revision=1,
                status="active",
            )
        )
        database.session.commit()
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        return {
            "company": company,
            "supplier_id": supplier_id,
            "item_code": item.code,
            "item_name": item.name,
            "item_uom": item.default_uom,
            "order_id": order.id,
            "order_line_id": order_line.id,
            "receipt_id": receipt.id,
            "receipt_line_id": receipt_line.id,
            "warehouse_code": warehouse.code,
            "user_id": admin.id,
            "auth_version": admin.auth_version,
        }


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_aprueba_factura_de_recepcion_sin_reescribir_conciliacion(request, environment_fixture, desktop_mode):
    """La aprobación contabiliza y la conciliación se inserta una vez con cifra final."""
    environment = request.getfixturevalue(environment_fixture)
    app = environment.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    suffix = uuid4().hex[:8].upper()
    ids = _approved_receipt_flow(environment, suffix=suffix)
    company = ids["company"]

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = ids["user_id"]
        session["_auth_version"] = ids["auth_version"]
        session["_fresh"] = True

    received = client.post(f"/buying/purchase-receipt/{ids['receipt_id']}/submit", follow_redirects=True)
    assert received.status_code == 200
    assert "Recepción de compra aprobada." in received.get_data(as_text=True)

    created = client.post(
        f"/buying/purchase-invoice/new?from_receipt={ids['receipt_id']}",
        data={
            "from_receipt": ids["receipt_id"],
            "company": company,
            "supplier_id": ids["supplier_id"],
            "supplier_invoice_no": f"FAC-2616-{suffix}",
            "posting_date": "2026-05-12",
            "transaction_currency": "NIO",
            "document_type": "purchase_invoice",
            "item_code_0": ids["item_code"],
            "item_name_0": ids["item_name"],
            "qty_0": "5",
            "uom_0": ids["item_uom"],
            "rate_0": "10",
            "amount_0": "50",
            "source_type_0": "purchase_receipt",
            "source_id_0": ids["receipt_id"],
            "source_item_id_0": ids["receipt_line_id"],
        },
        follow_redirects=True,
    )
    assert created.status_code == 200
    assert "Factura de compra creada correctamente." in created.get_data(as_text=True)

    with app.app_context():
        invoice_id = (
            database.session.execute(database.select(PurchaseInvoice).filter_by(supplier_invoice_no=f"FAC-2616-{suffix}"))
            .scalar_one()
            .id
        )
        invoice_line = database.session.execute(
            database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id, is_superseded=False)
        ).scalar_one()
        assert invoice_line.warehouse == ids["warehouse_code"]

    inserted: list[str] = []
    mutated_amount: list[set[str]] = []

    def _capture_insert(mapper, connection, target):  # type: ignore[no-untyped-def]
        del mapper, connection
        inserted.append(str(target.id))

    def _capture_update(mapper, connection, target):  # type: ignore[no-untyped-def]
        del mapper, connection
        mutated_amount.append({attr.key for attr in inspect(target).attrs if attr.history.has_changes()})

    event.listen(PurchaseReconciliation, "after_insert", _capture_insert)
    event.listen(PurchaseReconciliation, "before_update", _capture_update)
    try:
        submitted = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    finally:
        event.remove(PurchaseReconciliation, "after_insert", _capture_insert)
        event.remove(PurchaseReconciliation, "before_update", _capture_update)

    body = submitted.get_data(as_text=True)
    assert submitted.status_code == 200
    assert "Factura de compra aprobada y contabilizada." in body
    assert "Los vínculos documentales son inmutables" not in body

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1

        gl_entries = (
            database.session.execute(
                database.select(GLEntry).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id)
            )
            .scalars()
            .all()
        )
        assert gl_entries, "la aprobación debe generar asientos GL para la factura"
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("50.0000")

        reconciliations = (
            database.session.execute(database.select(PurchaseReconciliation).filter_by(purchase_invoice_id=invoice_id))
            .scalars()
            .all()
        )
        assert len(reconciliations) == 1
        reconciliation = reconciliations[0]
        assert reconciliation.status == "reconciled"
        assert reconciliation.matching_type == "3-way"
        assert reconciliation.matched_amount == Decimal("50.0000")
        detail_total = sum(
            (
                amount
                for amount in database.session.execute(
                    database.select(PurchaseReconciliationItem.matched_amount).where(
                        PurchaseReconciliationItem.purchase_reconciliation_id == reconciliation.id
                    )
                ).scalars()
            ),
            Decimal("0"),
        )
        assert detail_total == reconciliation.matched_amount

        assert inserted == [reconciliation.id]
        assert all("matched_amount" not in changed for changed in mutated_amount)
        assert all(not changed for changed in mutated_amount)

    with app.app_context():
        source_line = database.session.execute(
            database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id, is_superseded=False)
        ).scalar_one()
        source_line_id = source_line.id

    note_marker = f"NC-2616-{suffix}"
    note_created = client.post(
        f"/buying/purchase-invoice/new?from_invoice={invoice_id}&document_type=purchase_credit_note",
        data={
            "company": company,
            "supplier_id": ids["supplier_id"],
            "supplier_invoice_no": note_marker,
            "posting_date": "2026-05-13",
            "transaction_currency": "NIO",
            "document_type": "purchase_credit_note",
            "credit_note_type": "commercial_adjustment",
            "from_invoice": invoice_id,
            "from_receipt": ids["receipt_id"],
            "item_code_0": ids["item_code"],
            "item_name_0": ids["item_name"],
            "qty_0": "1",
            "uom_0": ids["item_uom"],
            "rate_0": "10",
            "amount_0": "10",
            "source_type_0": "purchase_invoice",
            "source_id_0": invoice_id,
            "source_item_id_0": source_line_id,
        },
        follow_redirects=True,
    )
    assert note_created.status_code == 200
    with app.app_context():
        note_id = database.session.execute(
            database.select(PurchaseInvoice.id).filter_by(supplier_invoice_no=note_marker)
        ).scalar_one()
        from cacao_accounting.compras.services import _validate_invoice_quantities_against_receipt

        _validate_invoice_quantities_against_receipt(note_id)
    note_submitted = client.post(f"/buying/purchase-invoice/{note_id}/submit", follow_redirects=True)
    assert note_submitted.status_code == 200
    assert "Factura de compra aprobada y contabilizada." in note_submitted.get_data(as_text=True)
    assert "Cada línea debe conservar una relación activa" not in note_submitted.get_data(as_text=True)
    with app.app_context():
        note = database.session.get(PurchaseInvoice, note_id)
        assert note is not None and note.docstatus == 1
        source_invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert source_invoice is not None
        assert source_invoice.outstanding_amount == Decimal("40")
        assert ARAPLedgerEntry.document_balance("purchase_credit_note", note_id) == Decimal("-10.0000")


def test_factura_vacia_desde_una_recepcion_liquida_grni_por_relacion_de_linea(entorno_contable_sqlite_persistente):
    """A single line-linked receipt must still clear GRNI when invoice header is empty."""
    environment = entorno_contable_sqlite_persistente
    app = environment.app
    app.config["MODO_ESCRITORIO"] = True
    suffix = uuid4().hex[:8].upper()
    ids = _approved_receipt_flow(environment, suffix=suffix)
    with app.app_context():
        supplier_settings = database.session.execute(
            database.select(CompanyParty).filter_by(company=ids["company"], party_id=ids["supplier_id"])
        ).scalar_one()
        supplier_settings.allow_purchase_invoice_without_order = True
        supplier_settings.allow_purchase_invoice_without_receipt = True
        matching_config = database.session.execute(
            database.select(PurchaseMatchingConfig).filter_by(company=ids["company"])
        ).scalar_one()
        matching_config.require_purchase_order = False
        database.session.commit()
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = ids["user_id"]
        session["_auth_version"] = ids["auth_version"]
        session["_fresh"] = True

    received = client.post(f"/buying/purchase-receipt/{ids['receipt_id']}/submit", follow_redirects=True)
    assert received.status_code == 200
    created = client.post(
        "/buying/purchase-invoice/new",
        data={
            "company": ids["company"],
            "supplier_id": ids["supplier_id"],
            "supplier_invoice_no": f"FAC-MULTI-GUARD-{suffix}",
            "posting_date": "2026-05-12",
            "transaction_currency": "NIO",
            "document_type": "purchase_invoice",
            "item_code_0": ids["item_code"],
            "item_name_0": ids["item_name"],
            "qty_0": "5",
            "uom_0": ids["item_uom"],
            "rate_0": "10",
            "amount_0": "50",
            "source_type_0": "purchase_receipt",
            "source_id_0": ids["receipt_id"],
            "source_item_id_0": ids["receipt_line_id"],
        },
        follow_redirects=True,
    )
    assert created.status_code == 200
    with app.app_context():
        invoice = database.session.execute(
            database.select(PurchaseInvoice).filter_by(supplier_invoice_no=f"FAC-MULTI-GUARD-{suffix}")
        ).scalar_one()
        invoice_id = str(invoice.id)
        assert invoice.purchase_receipt_id is None

    submitted = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1, submitted.get_data(as_text=True)[-1000:]
        allocations = database.session.scalars(
            database.select(PurchaseInvoiceReceiptAllocation).where(
                PurchaseInvoiceReceiptAllocation.status == "active",
                PurchaseInvoiceReceiptAllocation.invoice_item_id.in_(
                    database.select(PurchaseInvoiceItem.id).filter_by(purchase_invoice_id=invoice_id)
                ),
            )
        ).all()
        assert len(allocations) == 1
        assert allocations[0].receipt_item_id == ids["receipt_line_id"]
        assert allocations[0].receipt_amount == Decimal("50.0000")

        defaults = database.session.execute(
            database.select(CompanyDefaultAccount).filter_by(company=ids["company"])
        ).scalar_one()
        assert defaults.bridge_account_id is not None
        receipt_and_invoice = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.account_id == defaults.bridge_account_id,
                GLEntry.voucher_id.in_([ids["receipt_id"], invoice_id]),
                GLEntry.is_cancelled.is_(False),
            )
        ).all()
        assert sum((entry.debit - entry.credit for entry in receipt_and_invoice), Decimal("0")) == Decimal("0")


@pytest.mark.parametrize("desktop_mode", [True, False], ids=["desktop", "cloud"])
# pylint: disable=too-many-locals
def test_aprueba_factura_de_recepcion_2way_con_bodega_heredada(request, desktop_mode):
    """A 2-way match accepts the receipt warehouse when the PO line is unspecified."""
    environment = request.getfixturevalue("entorno_contable_sqlite_persistente")
    app = environment.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    suffix = uuid4().hex[:8].upper()
    ids = _approved_receipt_flow(
        environment,
        suffix=suffix,
        matching_type="2-way",
        require_purchase_order=False,
    )

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = ids["user_id"]
        session["_auth_version"] = ids["auth_version"]
        session["_fresh"] = True

    received = client.post(f"/buying/purchase-receipt/{ids['receipt_id']}/submit", follow_redirects=True)
    assert received.status_code == 200
    with app.app_context():
        receipt = database.session.get(PurchaseReceipt, ids["receipt_id"])
        order_line = database.session.get(PurchaseOrderItem, ids["order_line_id"])
        assert receipt is not None and receipt.docstatus == 1
        assert order_line is not None and order_line.warehouse is None

    invoice_marker = f"FAC-2616-2WAY-{suffix}"
    created = client.post(
        f"/buying/purchase-invoice/new?from_receipt={ids['receipt_id']}",
        data={
            "from_receipt": ids["receipt_id"],
            "company": ids["company"],
            "supplier_id": ids["supplier_id"],
            "supplier_invoice_no": invoice_marker,
            "posting_date": "2026-05-12",
            "transaction_currency": "NIO",
            "document_type": "purchase_invoice",
            "item_code_0": ids["item_code"],
            "item_name_0": ids["item_name"],
            "qty_0": "5",
            "uom_0": ids["item_uom"],
            "rate_0": "10",
            "amount_0": "50",
            "source_type_0": "purchase_receipt",
            "source_id_0": ids["receipt_id"],
            "source_item_id_0": ids["receipt_line_id"],
        },
        follow_redirects=True,
    )
    assert created.status_code == 200
    assert "Factura de compra creada correctamente." in created.get_data(as_text=True)

    with app.app_context():
        invoice = database.session.execute(
            database.select(PurchaseInvoice).filter_by(supplier_invoice_no=invoice_marker)
        ).scalar_one()
        invoice_id = invoice.id
        invoice_line = database.session.execute(
            database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id, is_superseded=False)
        ).scalar_one()
        assert invoice_line.warehouse == ids["warehouse_code"]

    submitted = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200
    body = submitted.get_data(as_text=True)
    assert "Factura de compra aprobada y contabilizada." in body
    assert "No existe" not in body
    assert "Los datos financieros posteados son inmutables" not in body

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        reconciliation = database.session.execute(
            database.select(PurchaseReconciliation).filter_by(purchase_invoice_id=invoice_id)
        ).scalar_one()
        assert reconciliation.matching_type == "2-way"
        assert reconciliation.purchase_receipt_id is None
        assert reconciliation.status == "reconciled"
        assert reconciliation.matched_amount == Decimal("50.0000")
