"""Regression coverage for direct purchase invoice warehouse capture."""

from __future__ import annotations

from decimal import Decimal
from html import unescape
from uuid import uuid4

from cacao_accounting.database import (
    Accounts,
    ARAPLedgerEntry,
    CompanyParty,
    DocumentRelation,
    GLEntry,
    Item,
    LandedCostAllocation,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseMatchingConfig,
    PurchaseReceipt,
    StockBin,
    StockValuationLayer,
    Tax,
    TaxTemplate,
    TaxTemplateItem,
    User,
    Warehouse,
    WarehouseCompanyAccount,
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
        inventory_account = database.session.execute(
            database.select(Accounts).filter_by(entity="cacao", code="1109")
        ).scalar_one()
        tax_account = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="2105")).scalar_one()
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
        stock_bin = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code=item.code, warehouse=warehouse.code)
        ).scalar_one_or_none()
        if stock_bin is None:
            stock_bin = StockBin(
                company="cacao",
                item_code=item.code,
                warehouse=warehouse.code,
                actual_qty=Decimal("10"),
                stock_value=Decimal("1000"),
                valuation_rate=Decimal("100"),
            )
            database.session.add(stock_bin)
        else:
            stock_bin.actual_qty = Decimal("10")
            stock_bin.stock_value = Decimal("1000")
            stock_bin.valuation_rate = Decimal("100")
        suffix = uuid4().hex[:8]
        tax = Tax(
            id=f"CAP-2675-{suffix}",
            name=f"Impuesto capitalizable {suffix}",
            rate=Decimal("15"),
            tax_type="percentage",
            applies_to="purchase",
            account_id=tax_account.id,
            is_charge=False,
            is_capitalizable=True,
            is_active=True,
        )
        template = TaxTemplate(
            name=f"Plantilla capitalizable {suffix}",
            company="cacao",
            template_type="buying",
            currency="NIO",
            is_active=True,
        )
        database.session.add_all([tax, template])
        database.session.flush()
        database.session.add(
            TaxTemplateItem(
                tax_template_id=template.id,
                tax_id=tax.id,
                sequence=10,
                calculation_base="net_document",
                behavior="additive",
                is_inclusive=False,
            )
        )
        supplier_settings.tax_template_id = template.id
        database.session.commit()
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        return {
            "warehouse_code": warehouse.code,
            "warehouse_name": warehouse.name,
            "item_code": item.code,
            "item_name": item.name,
            "item_uom": item.default_uom,
            "supplier_id": supplier.id,
            "tax_template_id": template.id,
            "stock_value_before": Decimal("1000"),
            "user_id": admin.id,
            "auth_version": admin.auth_version,
        }


def test_direct_purchase_invoice_capitalizable_tax_posts_with_selected_warehouse(entorno_contable_aislado):
    """A direct invoice can capitalize tax when its line selects a company warehouse."""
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
    assert '"searchSelect": true' in html
    with app.app_context():
        from cacao_accounting.compras.services import _purchase_invoice_transaction_config

        config = _purchase_invoice_transaction_config(items=[], uoms=[], company_id="cacao")
    assert config["showLineWarehouse"] is True
    assert config["singleSourceDocumentTypes"] == []
    assert config["columns"][0]["searchSelect"] is True
    assert config["warehouses"] == [{"code": values["warehouse_code"], "name": values["warehouse_name"]}]
    warehouse_catalog = client.get("/api/search-select?doctype=warehouse&company=cacao&limit=50")
    assert warehouse_catalog.status_code == 200
    assert any(option["value"] == values["warehouse_code"] for option in warehouse_catalog.get_json()["results"])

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
        invoice_id = invoice.id
        assert invoice.grand_total == Decimal("115.0000")

    submitted = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert submitted.status_code == 200

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1, submitted.get_data(as_text=True)[-1200:]
        allocation = database.session.execute(
            database.select(LandedCostAllocation).filter_by(document_type="purchase_invoice", document_id=invoice_id)
        ).scalar_one()
        assert allocation.allocated_amount == Decimal("15.0000")
        layer = database.session.get(StockValuationLayer, allocation.stock_valuation_layer_id)
        assert layer is not None and layer.stock_value_difference == Decimal("15.0000")
        stock_bin = database.session.execute(
            database.select(StockBin).filter_by(
                company="cacao", item_code=values["item_code"], warehouse=values["warehouse_code"]
            )
        ).scalar_one()
        assert stock_bin.stock_value == values["stock_value_before"] + Decimal("15.0000")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("115.0000")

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


def test_purchase_invoice_accepts_receipt_sources_from_several_receipts(entorno_contable_aislado):
    """Multiple receipt sources are accepted; per-line matching validates each one."""
    from datetime import date

    from cacao_accounting.compras.services import _validate_invoice_quantities_against_receipt

    app = entorno_contable_aislado.app
    values = _prepare_invoice_test(app)
    suffix = uuid4().hex[:8]
    with app.app_context():
        invoice = PurchaseInvoice(
            company="cacao",
            document_type="purchase_invoice",
            document_no=f"MULTI-PI-{suffix}",
            supplier_invoice_no=f"MULTI-PI-{suffix}",
            supplier_id=values["supplier_id"],
            posting_date=date(2026, 5, 15),
            docstatus=0,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        receipts = [
            PurchaseReceipt(
                company="cacao",
                document_no=f"MULTI-PR-{suffix}-{index}",
                supplier_id=values["supplier_id"],
                posting_date=date(2026, 5, 14),
                docstatus=1,
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
            )
            for index in range(2)
        ]
        database.session.add_all([invoice, *receipts])
        database.session.flush()
        invoice_lines = [
            PurchaseInvoiceItem(
                purchase_invoice_id=invoice.id,
                item_code=values["item_code"],
                item_name=values["item_name"],
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom=values["item_uom"],
                rate=Decimal("10"),
                amount=Decimal("10"),
                base_amount=Decimal("10"),
                base_rate=Decimal("10"),
            )
            for _index in range(2)
        ]
        database.session.add_all(invoice_lines)
        database.session.flush()
        for index, (receipt, invoice_line) in enumerate(zip(receipts, invoice_lines, strict=True)):
            database.session.add(
                DocumentRelation(
                    company="cacao",
                    source_type="purchase_receipt",
                    source_id=receipt.id,
                    source_item_id=f"receipt-line-{index}",
                    target_type="purchase_invoice",
                    target_id=invoice.id,
                    target_item_id=invoice_line.id,
                    qty=Decimal("1"),
                    relation_type="billing",
                    status="active",
                )
            )
        database.session.flush()

        _validate_invoice_quantities_against_receipt(invoice.id)

        assert invoice.docstatus == 0
        assert database.session.query(GLEntry).filter_by(voucher_id=invoice.id).count() == 0
