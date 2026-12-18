# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: crear y postear landed cost por rutas HTTP reconcilia stock y GL."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyParty,
    CompanyDefaultAccount,
    DocumentRelation,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostItem,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseMatchingConfig,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockBin,
    StockLedgerBookEntry,
    StockLedgerEntry,
    StockValuationLayer,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)


def _seed_source_invoice(app) -> dict[str, str]:
    """Configure supplier, item, and accounts for an HTTP source invoice."""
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
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalar_one()
        inventory_account = database.session.execute(
            database.select(Accounts).filter_by(entity="cacao", code="1109")
        ).scalar_one()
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
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.bridge_account_id = bridge_account.id
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_company = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)
        ).scalar_one()
        supplier_company.allow_purchase_invoice_without_order = True
        supplier_company.allow_purchase_invoice_without_receipt = True
        matching = database.session.execute(
            database.select(PurchaseMatchingConfig).filter_by(company="cacao")
        ).scalar_one_or_none()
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
            database.select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=warehouse.code)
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
        database.session.commit()
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        return {
            "item_code": item_code,
            "item_name": item.name,
            "supplier_id": str(supplier.id),
            "admin_id": str(admin.id),
            "auth_version": str(admin.auth_version),
            "warehouse_code": database.session.execute(database.select(Warehouse).filter_by(company="cacao"))
            .scalar_one()
            .code,
            "posting_date": posting_date.isoformat(),
            "supplier_invoice_no": f"PI-1435-{suffix}",
        }


def _create_source_invoice(client, seed: dict[str, str]) -> tuple[str, str]:
    """Receive stock and post its purchase invoice through HTTP."""
    response = client.post(
        "/buying/purchase-receipt/new",
        data={
            "company": "cacao",
            "supplier_id": seed["supplier_id"],
            "posting_date": seed["posting_date"],
            "currency": "NIO",
            "transaction_currency": "NIO",
            "remarks": seed["supplier_invoice_no"],
            "to_warehouse": seed["warehouse_code"],
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "2",
            "uom_0": "UND",
            "rate_0": "100",
        },
    )
    assert response.status_code == 302
    with client.application.app_context():
        receipt = database.session.execute(
            database.select(PurchaseReceipt).filter_by(remarks=seed["supplier_invoice_no"])
        ).scalar_one()
        assert receipt.transaction_currency == "NIO"
        assert receipt.base_currency == "NIO"
        receipt_id = str(receipt.id)
        receipt_line = database.session.execute(
            database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt_id)
        ).scalar_one()
        receipt_line_id = str(receipt_line.id)
    response = client.post(f"/buying/purchase-receipt/{receipt_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        stock_bin = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code=seed["item_code"], warehouse=seed["warehouse_code"])
        ).scalar_one()
        assert stock_bin.actual_qty == Decimal("2")
        assert stock_bin.stock_value == Decimal("200")

    response = client.post(
        f"/buying/purchase-invoice/new?from_receipt={receipt_id}",
        data={
            "from_receipt": receipt_id,
            "company": "cacao",
            "supplier_id": seed["supplier_id"],
            "supplier_invoice_no": seed["supplier_invoice_no"],
            "posting_date": seed["posting_date"],
            "transaction_currency": "NIO",
            "document_type": "purchase_invoice",
            "item_code_0": seed["item_code"],
            "item_name_0": seed["item_name"],
            "qty_0": "2",
            "uom_0": "UND",
            "rate_0": "100",
            "amount_0": "200",
            "source_type_0": "purchase_receipt",
            "source_id_0": receipt_id,
            "source_item_id_0": receipt_line_id,
        },
    )
    assert response.status_code == 302
    with client.application.app_context():
        invoice = database.session.execute(
            database.select(PurchaseInvoice).filter_by(supplier_invoice_no=seed["supplier_invoice_no"])
        ).scalar_one()
        invoice_id = str(invoice.id)
        source_line = database.session.execute(
            database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id)
        ).scalar_one()
        source_line_id = str(source_line.id)
    response = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
    return invoice_id, source_line_id


def _create_landed_cost_draft(client, seed: dict[str, str], *, include_warehouse: bool = True) -> str:
    """Create a landed cost through the real HTTP form and verify its source link."""
    data = {
        "company": "cacao",
        "posting_date": seed["posting_date"],
        "from_invoice": seed["invoice_id"],
        "allocation_method": "by_value",
        "item_code_0": seed["item_code"],
        "item_name_0": "Artículo importado",
        "qty_0": "2",
        "uom_0": "UND",
        "rate_0": "10.00",
        "charge_concept_0": "Flete",
        "charge_type_0": "charge",
        "charge_amount_0": "20",
    }
    if include_warehouse:
        data["warehouse_0"] = seed["warehouse_code"]
    response = client.post("/buying/import-landed-cost/new", data=data)

    assert response.status_code == 302
    with client.application.app_context():
        landed_cost = database.session.execute(
            database.select(ImportLandedCost).filter_by(purchase_invoice_id=seed["invoice_id"])
        ).scalar_one()
        line = database.session.execute(
            database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed_cost.id)
        ).scalar_one()
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="purchase_invoice",
                source_id=seed["invoice_id"],
                source_item_id=seed["source_line_id"],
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
            Decimal("10"),
            Decimal("20"),
            Decimal("20"),
        )
        assert line.warehouse == seed["warehouse_code"]
        assert (relation.qty, relation.qty_in_base_uom) == (
            Decimal("2"),
            Decimal("2"),
        )
        return str(landed_cost.id)


def _assert_landed_cost_posted(app, landed_cost_id: str, item_code: str, warehouse_code: str) -> None:
    """Verify capitalized stock value and balanced book evidence after posting."""
    with app.app_context():
        landed_cost = database.session.get(ImportLandedCost, landed_cost_id)
        assert landed_cost is not None and landed_cost.docstatus == 1
        stock_bin = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=item_code, warehouse=warehouse_code)
        ).scalar_one()
        assert stock_bin.actual_qty == Decimal("2")
        assert stock_bin.stock_value == Decimal("220")
        movement = database.session.execute(
            select(StockLedgerEntry).filter_by(voucher_type="import_landed_cost", voucher_id=landed_cost_id)
        ).scalar_one()
        assert movement.qty_change == Decimal("0")
        assert movement.stock_value_difference == Decimal("20")
        layer = database.session.execute(
            select(StockValuationLayer).filter_by(voucher_type="import_landed_cost", voucher_id=landed_cost_id)
        ).scalar_one()
        assert layer.stock_value_difference == Decimal("20")
        active_books = database.session.scalars(select(Book).filter_by(entity="cacao", status="activo")).all()
        book_rows = database.session.scalars(select(StockLedgerBookEntry).filter_by(stock_ledger_entry_id=movement.id)).all()
        assert len(book_rows) == len(active_books)
        assert {row.book_amount for row in book_rows} == {Decimal("20")}
        gl_entries = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="import_landed_cost", voucher_id=landed_cost_id)
        ).all()
        assert len(gl_entries) == 2 * len(active_books)
        for book in active_books:
            book_entries = [entry for entry in gl_entries if entry.ledger_id == book.id]
            assert len(book_entries) == 2
            assert sum((entry.debit for entry in book_entries), Decimal("0")) == Decimal("20")
            assert sum((entry.credit for entry in book_entries), Decimal("0")) == Decimal("20")


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_alta_y_posteo_http_de_landed_cost_reconcilia_stock_y_gl(request, environment_fixture, desktop_mode):
    """HTTP submission capitalizes the charge without changing stock quantity."""
    app = request.getfixturevalue(environment_fixture).app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _seed_source_invoice(app)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = seed["admin_id"]
        session["_auth_version"] = int(seed["auth_version"])
        session["_fresh"] = True

    invoice_id, source_line_id = _create_source_invoice(client, seed)
    seed["invoice_id"] = invoice_id
    seed["source_line_id"] = source_line_id
    landed_cost_id = _create_landed_cost_draft(client, seed)
    response = client.post(f"/buying/import-landed-cost/{landed_cost_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    _assert_landed_cost_posted(app, landed_cost_id, seed["item_code"], seed["warehouse_code"])


def test_alta_sin_warehouse_explicito_hereda_bodega_de_factura_y_aprueba(entorno_contable_sqlite_persistente):
    """La línea hereda la bodega de la factura origen aunque el formulario no la envíe."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _seed_source_invoice(app)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = seed["admin_id"]
        session["_auth_version"] = int(seed["auth_version"])
        session["_fresh"] = True

    invoice_id, source_line_id = _create_source_invoice(client, seed)
    seed["invoice_id"] = invoice_id
    seed["source_line_id"] = source_line_id
    with app.app_context():
        source_line = database.session.get(PurchaseInvoiceItem, source_line_id)
        assert source_line is not None and source_line.warehouse == seed["warehouse_code"]

    landed_cost_id = _create_landed_cost_draft(client, seed, include_warehouse=False)
    response = client.post(f"/buying/import-landed-cost/{landed_cost_id}/submit", follow_redirects=True)

    assert response.status_code == 200
    _assert_landed_cost_posted(app, landed_cost_id, seed["item_code"], seed["warehouse_code"])
