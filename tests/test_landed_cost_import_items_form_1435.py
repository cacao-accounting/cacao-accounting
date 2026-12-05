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
    CompanyDefaultAccount,
    DocumentRelation,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostItem,
    Item,
    PurchaseInvoice,
    PurchaseInvoiceItem,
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
    """Create an approved source invoice with an available stock item line."""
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
        bridge_account = Accounts(
            entity="cacao",
            code=f"LCB{suffix}",
            name="Puente de landed cost",
            classification="liability",
            account_type=None,
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(bridge_account)
        database.session.flush()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.bridge_account_id = bridge_account.id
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
        invoice = PurchaseInvoice(
            company="cacao",
            document_type="purchase_invoice",
            document_no=f"PI-1435-{suffix}",
            posting_date=posting_date,
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add_all([item, invoice])
        database.session.flush()
        source_line = PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=item_code,
            item_name=item.name,
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("200"),
        )
        source_line.warehouse = warehouse.code
        database.session.add_all(
            [
                source_line,
                StockBin(
                    company="cacao",
                    item_code=item_code,
                    warehouse=warehouse.code,
                    actual_qty=Decimal("2"),
                    stock_value=Decimal("200"),
                    valuation_rate=Decimal("100"),
                ),
            ]
        )
        database.session.commit()
        return {
            "item_code": item_code,
            "invoice_id": str(invoice.id),
            "source_line_id": str(source_line.id),
            "admin_id": str(database.session.execute(database.select(User).filter_by(user="admin")).scalar_one().id),
            "warehouse_code": database.session.execute(database.select(Warehouse).filter_by(company="cacao"))
            .scalar_one()
            .code,
            "posting_date": posting_date.isoformat(),
        }


def _create_landed_cost_draft(client, seed: dict[str, str]) -> str:
    """Create a landed cost through the real HTTP form and verify its source link."""
    response = client.post(
        "/buying/import-landed-cost/new",
        data={
            "company": "cacao",
            "posting_date": seed["posting_date"],
            "from_invoice": seed["invoice_id"],
            "allocation_method": "by_value",
            "item_code_0": seed["item_code"],
            "item_name_0": "Artículo importado",
            "qty_0": "2",
            "uom_0": "UND",
            "rate_0": "10.00",
            "warehouse_0": seed["warehouse_code"],
            "charge_concept_0": "Flete",
            "charge_type_0": "charge",
            "charge_amount_0": "20",
        },
    )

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


@pytest.mark.parametrize("desktop_mode", [True, False], ids=["desktop", "cloud-sqlite"])
def test_alta_y_posteo_http_de_landed_cost_reconcilia_stock_y_gl(entorno_contable_aislado, desktop_mode):
    """HTTP submission capitalizes the charge without changing stock quantity."""
    app = entorno_contable_aislado.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _seed_source_invoice(app)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = seed["admin_id"]
        session["_fresh"] = True

    landed_cost_id = _create_landed_cost_draft(client, seed)
    response = client.post(f"/buying/import-landed-cost/{landed_cost_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    _assert_landed_cost_posted(app, landed_cost_id, seed["item_code"], seed["warehouse_code"])
