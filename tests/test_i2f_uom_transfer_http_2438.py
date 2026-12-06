# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: I2F convierte UOM en recepciones y transferencias HTTP."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyDefaultAccount,
    GLEntry,
    Item,
    ItemUOMConversion,
    NamingSeries,
    StockBin,
    StockEntry,
    StockEntryItem,
    StockLedgerBookEntry,
    StockLedgerEntry,
    StockValuationLayer,
    UOM,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company


def _prepare(app, suffix: str) -> dict[str, str]:
    """Seed item masters and valid account mappings for the HTTP scenario."""
    with app.app_context():
        base_uom = database.session.execute(select(UOM).filter_by(code="UND")).scalar_one()
        box = UOM(code=f"BX{suffix}", name="Caja de prueba", is_active=True)
        item = Item(
            code=f"I2F-{suffix}",
            name="Artículo con caja comercial",
            item_type="goods",
            is_stock_item=True,
            is_purchase_item=True,
            is_sale_item=True,
            default_uom=base_uom.code,
        )
        database.session.add_all([box, item])
        database.session.flush()
        database.session.add(
            ItemUOMConversion(
                item_code=item.code,
                from_uom=box.code,
                to_uom=base_uom.code,
                conversion_factor=Decimal("12"),
            )
        )
        source_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        adjustment = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        target_account = Accounts(
            entity="cacao",
            code=f"I{suffix}",
            name="Inventario destino I2F",
            classification="asset",
            account_type="inventory",
            active=True,
            enabled=True,
            group=False,
        )
        target = Warehouse(code=f"W{suffix}", name="Bodega destino I2F", company="cacao", is_active=True)
        database.session.add_all([target_account, target])
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.inventory_adjustment_account_id = adjustment.id
        source_mapping = database.session.execute(
            select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code="BOD01")
        ).scalar_one_or_none()
        if source_mapping is None:
            database.session.add(
                WarehouseCompanyAccount(
                    company="cacao", warehouse_code="BOD01", inventory_account_id=source_account.id, is_active=True
                )
            )
        else:
            source_mapping.inventory_account_id = source_account.id
            source_mapping.is_active = True
        database.session.add(
            WarehouseCompanyAccount(
                company="cacao", warehouse_code=target.code, inventory_account_id=target_account.id, is_active=True
            )
        )
        ensure_default_naming_series_for_company("cacao", ["stock_entry"])
        series_id = database.session.execute(
            select(NamingSeries.id).filter_by(entity_type="stock_entry", company="cacao")
        ).scalar_one()
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        database.session.commit()
        return {
            "item_code": item.code,
            "item_name": item.name,
            "box_uom": box.code,
            "warehouse": target.code,
            "series_id": str(series_id),
            "user_id": str(admin.id),
            "auth_version": str(admin.auth_version),
        }


def _client(app, seed: dict[str, str]):
    """Return an authenticated Flask test client."""
    client = app.test_client()
    with client.session_transaction() as session:
        session.update({"_user_id": seed["user_id"], "_auth_version": int(seed["auth_version"]), "_fresh": True})
    return client


def _entry(client, path: str, payload: dict[str, str], marker: str) -> str:
    """Create and post a stock document using its HTTP routes."""
    response = client.post(path, data=payload)
    assert response.status_code == 302, response.get_data(as_text=True)[-1000:]
    with client.application.app_context():
        entry = database.session.execute(select(StockEntry).filter_by(remarks=marker)).scalar_one()
        entry_id = str(entry.id)
    response = client.post(f"/inventory/stock-entry/{entry_id}/submit", follow_redirects=True)
    assert response.status_code == 200, response.get_data(as_text=True)[-1000:]
    return entry_id


def _payload(seed: dict[str, str], marker: str, *, purpose: str, qty: str) -> dict[str, str]:
    """Build receipt or transfer form data in the commercial box UOM."""
    target = seed["warehouse"] if purpose == "material_transfer" else "BOD01"
    return {
        "purpose": purpose,
        "company": "cacao",
        "naming_series": seed["series_id"],
        "posting_date": "2026-05-15",
        "transaction_currency": "NIO",
        "from_warehouse": "BOD01",
        "to_warehouse": target,
        "remarks": marker,
        "item_code_0": seed["item_code"],
        "item_name_0": seed["item_name"],
        "qty_0": qty,
        "rate_0": "120",
        "uom_0": seed["box_uom"],
        "source_warehouse_0": "BOD01",
        "target_warehouse_0": target,
    }


def _bins(app, seed: dict[str, str]) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Return quantity and value for source and target warehouses."""
    with app.app_context():
        source = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=seed["item_code"], warehouse="BOD01")
        ).scalar_one()
        target = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=seed["item_code"], warehouse=seed["warehouse"])
        ).scalar_one_or_none()
        return (
            source.actual_qty,
            source.stock_value,
            target.actual_qty if target else Decimal("0"),
            target.stock_value if target else Decimal("0"),
        )


def _assert_book_balance(app, voucher_id: str, amount: Decimal) -> None:
    """Check each active book has a balanced two-line posting."""
    with app.app_context():
        books = database.session.scalars(select(Book).filter_by(entity="cacao", status="activo")).all()
        entries = database.session.scalars(select(GLEntry).filter_by(voucher_id=voucher_id)).all()
        assert len(entries) == 2 * len(books)
        for book in books:
            rows = [row for row in entries if row.ledger_id == book.id]
            assert len(rows) == 2
            assert sum((row.debit for row in rows), Decimal("0")) == amount
            assert sum((row.credit for row in rows), Decimal("0")) == amount


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_i2f_uom_posting_y_sobregiro_http_son_consistentes(request, environment_fixture, desktop_mode):
    """HTTP I2F converts UOM across ledgers and atomically rejects negative stock."""
    app = request.getfixturevalue(environment_fixture).app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    seed = _prepare(app, uuid4().hex[:6].upper())
    client = _client(app, seed)

    receipt_marker = f"I2F-REC-{uuid4().hex[:8]}"
    receipt_id = _entry(
        client,
        "/inventory/stock-entry/material-receipt/new",
        _payload(seed, receipt_marker, purpose="material_receipt", qty="2"),
        receipt_marker,
    )
    assert _bins(app, seed) == (Decimal("24"), Decimal("240"), Decimal("0"), Decimal("0"))
    with app.app_context():
        line = database.session.execute(select(StockEntryItem).filter_by(stock_entry_id=receipt_id)).scalar_one()
        assert (line.qty, line.qty_in_base_uom, line.rate, line.amount) == (
            Decimal("2"),
            Decimal("24"),
            Decimal("120"),
            Decimal("240"),
        )
        receipt_movements = database.session.scalars(
            select(StockLedgerEntry).filter_by(voucher_type="stock_entry", voucher_id=receipt_id)
        ).all()
        assert len(receipt_movements) == 1
        receipt_book_rows = database.session.scalars(
            select(StockLedgerBookEntry).filter_by(stock_ledger_entry_id=receipt_movements[0].id)
        ).all()
        active_books = database.session.scalars(select(Book).filter_by(entity="cacao", status="activo")).all()
        assert len(receipt_book_rows) == len(active_books)
        assert {row.book_amount for row in receipt_book_rows} == {Decimal("240")}
    _assert_book_balance(app, receipt_id, Decimal("240"))

    transfer_marker = f"I2F-MOV-{uuid4().hex[:8]}"
    transfer_id = _entry(
        client,
        "/inventory/stock-entry/material-transfer/new",
        _payload(seed, transfer_marker, purpose="material_transfer", qty="1"),
        transfer_marker,
    )
    assert _bins(app, seed) == (Decimal("12"), Decimal("120"), Decimal("12"), Decimal("120"))
    _assert_book_balance(app, transfer_id, Decimal("120"))
    with app.app_context():
        movements = database.session.scalars(
            select(StockLedgerEntry).filter_by(voucher_type="stock_entry", voucher_id=transfer_id)
        ).all()
        assert {row.qty_change for row in movements} == {Decimal("-12"), Decimal("12")}
        assert {row.stock_value_difference for row in movements} == {Decimal("-120"), Decimal("120")}
        book_rows = database.session.scalars(
            select(StockLedgerBookEntry).where(StockLedgerBookEntry.stock_ledger_entry_id.in_([row.id for row in movements]))
        ).all()
        active_books = database.session.scalars(select(Book).filter_by(entity="cacao", status="activo")).all()
        assert len(book_rows) == len(movements) * len(active_books)
        movement_values = {row.id: row.stock_value_difference for row in movements}
        assert {(row.stock_ledger_entry_id, row.ledger_id): row.book_amount for row in book_rows} == {
            (movement_id, book.id): amount for movement_id, amount in movement_values.items() for book in active_books
        }
        layers = database.session.scalars(
            select(StockValuationLayer).filter_by(voucher_type="stock_entry", voucher_id=transfer_id)
        ).all()
        assert len(layers) == 2
        gl_before = database.session.scalar(select(func.count(GLEntry.id)))
        sle_before = database.session.scalar(select(func.count(StockLedgerEntry.id)))

    blocked_marker = f"I2F-OVERDRAW-{uuid4().hex[:8]}"
    response = client.post(
        "/inventory/stock-entry/material-transfer/new",
        data=_payload(seed, blocked_marker, purpose="material_transfer", qty="2"),
    )
    assert response.status_code == 302
    with app.app_context():
        blocked = database.session.execute(select(StockEntry).filter_by(remarks=blocked_marker)).scalar_one()
        blocked_id = str(blocked.id)
    rejected = client.post(f"/inventory/stock-entry/{blocked_id}/submit", follow_redirects=True)
    assert rejected.status_code == 200
    assert "no permite stock negativo" in rejected.get_data(as_text=True).lower()
    assert _bins(app, seed) == (Decimal("12"), Decimal("120"), Decimal("12"), Decimal("120"))
    with app.app_context():
        blocked = database.session.get(StockEntry, blocked_id)
        assert blocked is not None and blocked.docstatus == 0
        assert database.session.scalar(select(func.count(GLEntry.id))) == gl_before
        assert database.session.scalar(select(func.count(StockLedgerEntry.id))) == sle_before
