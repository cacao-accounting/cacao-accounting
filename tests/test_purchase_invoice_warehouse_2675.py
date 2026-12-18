"""Regression coverage for direct purchase invoice warehouse capture."""

from __future__ import annotations

from html import unescape
from uuid import uuid4

from cacao_accounting.database import (
    CompanyParty,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseMatchingConfig,
    User,
    Warehouse,
    database,
)


def _prepare_invoice_test(app):
    """Prepare company data and return the identifiers needed by the HTTP flow."""
    with app.app_context():
        warehouse = (
            database.session.execute(database.select(Warehouse).filter_by(company="cacao", is_active=True)).scalars().first()
        )
        assert warehouse is not None
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_settings = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)
        ).scalar_one()
        supplier_settings.allow_purchase_invoice_without_order = True
        supplier_settings.allow_purchase_invoice_without_receipt = True
        matching_config = database.session.execute(
            database.select(PurchaseMatchingConfig).filter_by(company="cacao")
        ).scalar_one_or_none()
        if matching_config is None:
            matching_config = PurchaseMatchingConfig(
                company="cacao",
                matching_type="2-way",
                require_purchase_order=False,
                bridge_account_required=False,
                auto_reconcile=False,
            )
            database.session.add(matching_config)
        else:
            matching_config.require_purchase_order = False
        database.session.commit()
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        return {
            "warehouse_code": warehouse.code,
            "warehouse_name": warehouse.name,
            "item_code": item.code,
            "item_name": item.name,
            "item_uom": item.default_uom,
            "supplier_id": supplier.id,
            "user_id": admin.id,
            "auth_version": admin.auth_version,
        }


def test_direct_purchase_invoice_form_exposes_company_warehouses(entorno_contable_aislado):
    """A direct invoice form offers warehouse selection for each line."""
    app = entorno_contable_aislado.app
    values = _prepare_invoice_test(app)

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = values["user_id"]
        session["_auth_version"] = values["auth_version"]
        session["_fresh"] = True

    response = client.get("/buying/purchase-invoice/new")

    assert response.status_code == 200
    html = unescape(response.get_data(as_text=True))
    assert '"field": "warehouse"' in html
    with app.app_context():
        from cacao_accounting.compras.services import _purchase_invoice_transaction_config

        config = _purchase_invoice_transaction_config(items=[], uoms=[], company_id="cacao")
    assert config["showLineWarehouse"] is True
    assert config["warehouses"] == [{"code": values["warehouse_code"], "name": values["warehouse_name"]}]

    suffix = uuid4().hex[:10]
    payload = {
        "company": "cacao",
        "supplier_id": values["supplier_id"],
        "supplier_invoice_no": f"DIR-{suffix}",
        "posting_date": "2026-05-15",
        "transaction_currency": "NIO",
        "document_type": "purchase_invoice",
        "item_code_0": values["item_code"],
        "item_name_0": values["item_name"],
        "qty_0": "1",
        "uom_0": values["item_uom"],
        "rate_0": "100",
        "amount_0": "100",
        "warehouse_0": values["warehouse_code"],
    }
    created = client.post("/buying/purchase-invoice/new", data=payload, follow_redirects=True)
    assert created.status_code == 200
    with app.app_context():
        invoice = database.session.execute(
            database.select(PurchaseInvoice).filter_by(supplier_invoice_no=f"DIR-{suffix}")
        ).scalar_one()
        line = database.session.execute(
            database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice.id, is_superseded=False)
        ).scalar_one()
        assert line.warehouse == values["warehouse_code"]

    payload["supplier_invoice_no"] = f"INVALID-{suffix}"
    payload["warehouse_0"] = "BOD-NO-PERTENECE"
    rejected = client.post("/buying/purchase-invoice/new", data=payload, follow_redirects=True)
    assert rejected.status_code == 200
    with app.app_context():
        assert (
            database.session.execute(
                database.select(PurchaseInvoice).filter_by(supplier_invoice_no=f"INVALID-{suffix}")
            ).scalar_one_or_none()
            is None
        )
