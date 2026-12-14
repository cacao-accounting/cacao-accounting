# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Inventory batch routes expose only authorized companies' stock evidence."""

from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from uuid import uuid4

import pytest

# pylint: disable=redefined-outer-name

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Batch,
    Currency,
    Entity,
    Item,
    Modules,
    Roles,
    RolesAccess,
    RolesUser,
    StockLedgerEntry,
    UOM,
    User,
    UserCompanyAccess,
    Warehouse,
    database,
)


class _TableRows(HTMLParser):
    """Collect rendered table cell values for semantic assertions."""

    def __init__(self):
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        del attrs
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self._row is not None and self._cell is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None


@pytest.fixture
def batch_company_scope_scenario():
    """Create a batch used in two companies and a user authorized in only one."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:8]
    company_alpha = f"a{suffix}"
    company_beta = f"b{suffix}"
    user_id = f"user-{suffix}"
    denied_user_id = f"denied-{suffix}"
    role_name = f"inventory-reader-{suffix}"

    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Modules(module="inventory", default=False, enabled=True),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code=company_alpha,
                    name="Alpha",
                    company_name="Alpha SA",
                    tax_id=f"TAX-A-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="activo",
                ),
                Entity(
                    code=company_beta,
                    name="Beta",
                    company_name="Beta SA",
                    tax_id=f"TAX-B-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="activo",
                ),
                User(id=user_id, user=user_id, name="Alpha Inventory Reader", password=b"unused", active=True),
                User(
                    id=denied_user_id,
                    user=denied_user_id,
                    name="Inventory User Without View Permission",
                    password=b"unused",
                    active=True,
                ),
                UOM(code="EA", name="Each", is_active=True),
            ]
        )
        database.session.flush()
        module_id = database.session.execute(database.select(Modules.id).filter_by(module="inventory")).scalar_one()
        role = Roles(name=role_name, note="Inventory view limited to Alpha")
        database.session.add(role)
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(rol_id=role.id, module_id=module_id, access=True, view=True),
                RolesUser(user_id=user_id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=user_id, company_code=company_alpha),
                UserCompanyAccess(user_id=denied_user_id, company_code=company_alpha),
                Item(
                    code=f"ITEM-{suffix}",
                    name="Shared lot item",
                    item_type="goods",
                    is_stock_item=True,
                    has_batch=True,
                    default_uom="EA",
                ),
            ]
        )
        database.session.flush()
        item_code = f"ITEM-{suffix}"
        shared_batch = Batch(item_code=item_code, batch_no=f"SHARED-{suffix}")
        beta_batch = Batch(item_code=item_code, batch_no=f"BETA-ONLY-{suffix}")
        no_evidence_batch = Batch(item_code=item_code, batch_no=f"NO-EVIDENCE-{suffix}")
        warehouse_alpha = Warehouse(code=f"A-{suffix}", name="Alpha warehouse", company=company_alpha)
        warehouse_beta = Warehouse(code=f"B-{suffix}", name="Beta warehouse", company=company_beta)
        database.session.add_all([shared_batch, beta_batch, no_evidence_batch, warehouse_alpha, warehouse_beta])
        database.session.flush()
        database.session.add_all(
            [
                StockLedgerEntry(
                    posting_date=date(2026, 11, 1),
                    item_code=item_code,
                    warehouse=warehouse_alpha.code,
                    company=company_alpha,
                    qty_change=5,
                    qty_after_transaction=5,
                    valuation_rate=10,
                    stock_value_difference=50,
                    stock_value=50,
                    voucher_type="stock_entry",
                    voucher_id=f"VOUCHER-ALPHA-{suffix}",
                    batch_id=shared_batch.id,
                ),
                StockLedgerEntry(
                    posting_date=date(2026, 11, 1),
                    item_code=item_code,
                    warehouse=warehouse_beta.code,
                    company=company_beta,
                    qty_change=70,
                    qty_after_transaction=70,
                    valuation_rate=10,
                    stock_value_difference=700,
                    stock_value=700,
                    voucher_type="stock_entry",
                    voucher_id=f"VOUCHER-BETA-SECRET-{suffix}",
                    batch_id=shared_batch.id,
                ),
                StockLedgerEntry(
                    posting_date=date(2026, 11, 1),
                    item_code=item_code,
                    warehouse=warehouse_beta.code,
                    company=company_beta,
                    qty_change=9,
                    qty_after_transaction=9,
                    valuation_rate=10,
                    stock_value_difference=90,
                    stock_value=90,
                    voucher_type="stock_entry",
                    voucher_id=f"VOUCHER-BETA-ONLY-{suffix}",
                    batch_id=beta_batch.id,
                ),
            ]
        )
        database.session.commit()
        ids = {
            "shared_batch": shared_batch.id,
            "beta_batch": beta_batch.id,
            "no_evidence_batch": no_evidence_batch.id,
            "item_code": item_code,
            "shared_batch_no": shared_batch.batch_no,
            "beta_batch_no": beta_batch.batch_no,
            "user_id": user_id,
            "denied_user_id": denied_user_id,
            "alpha_warehouse": warehouse_alpha.code,
            "beta_warehouse": warehouse_beta.code,
            "suffix": suffix,
        }

    yield app, ids

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _authenticated_client(app, user_id: str):
    """Authenticate a test client with the given seeded user ID."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_batch_routes_require_view_permission(batch_company_scope_scenario):
    """Authenticated users without Inventory view permission cannot read batch routes."""
    app, ids = batch_company_scope_scenario
    client = _authenticated_client(app, ids["denied_user_id"])

    assert client.get("/inventory/batch/list").status_code == 403
    assert client.get(f"/inventory/batch/{ids['shared_batch']}").status_code == 403


def test_batch_routes_limit_lists_balances_and_movements_to_authorized_companies(batch_company_scope_scenario):
    """A shared lot shows only authorized activity and a foreign-only lot stays hidden."""
    app, ids = batch_company_scope_scenario
    client = _authenticated_client(app, ids["user_id"])

    listing = client.get("/inventory/batch/list")
    assert listing.status_code == 200
    assert ids["shared_batch_no"] in listing.get_data(as_text=True)
    assert ids["beta_batch_no"] not in listing.get_data(as_text=True)

    detail = client.get(f"/inventory/batch/{ids['shared_batch']}")
    assert detail.status_code == 200
    detail_html = detail.get_data(as_text=True)
    assert ids["alpha_warehouse"] in detail_html
    assert ids["beta_warehouse"] not in detail_html
    assert f"VOUCHER-BETA-SECRET-{ids['suffix']}" not in detail_html

    tables = _TableRows()
    tables.feed(detail_html)
    balance_row = next(row for row in tables.rows if row and row[0] == ids["alpha_warehouse"])
    movement_row = next(
        row
        for row in tables.rows
        if len(row) == 5 and row[1] == ids["alpha_warehouse"] and f"VOUCHER-ALPHA-{ids['suffix']}" in row[2]
    )
    assert Decimal(balance_row[1]) == Decimal("5")
    assert Decimal(balance_row[2]) == Decimal("50")
    assert Decimal(movement_row[3]) == Decimal("5")

    assert client.get(f"/inventory/batch/{ids['beta_batch']}").status_code == 404
    assert client.get(f"/inventory/batch/{ids['no_evidence_batch']}").status_code == 404


def test_desktop_batch_creation_redirects_to_accessible_detail(batch_company_scope_scenario):
    """A newly created Desktop batch opens before its first stock movement."""
    app, ids = batch_company_scope_scenario
    app.config["MODO_ESCRITORIO"] = True
    with app.app_context():
        access = database.session.execute(
            database.select(RolesAccess)
            .join(RolesUser, RolesUser.role_id == RolesAccess.rol_id)
            .join(Modules, Modules.id == RolesAccess.module_id)
            .where(RolesUser.user_id == ids["user_id"], Modules.module == "inventory")
        ).scalar_one()
        access.create = True
        database.session.commit()
    client = _authenticated_client(app, ids["user_id"])

    response = client.post(
        "/inventory/batch/new",
        data={"item_code": ids["item_code"], "batch_no": "LOTE-DESKTOP-NEW", "is_active": "y"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "LOTE-DESKTOP-NEW" in body
    assert "Lote creado correctamente." in body
    with app.app_context():
        created = database.session.execute(database.select(Batch).filter_by(batch_no="LOTE-DESKTOP-NEW")).scalar_one()
        assert not database.session.execute(
            database.select(StockLedgerEntry.id).filter_by(batch_id=created.id)
        ).first()
