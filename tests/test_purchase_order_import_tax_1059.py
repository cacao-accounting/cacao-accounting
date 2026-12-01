# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1059: purchase-order imports calculate and retain configured taxes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect

from cacao_accounting.database import (
    Accounts,
    CompanyParty,
    Party,
    PurchaseOrder,
    Tax,
    TaxTemplate,
    TaxTemplateItem,
    database,
)
from cacao_accounting.imports.adapters.transaction_documents import PurchaseOrderAdapter


def _supplier_and_template():
    """Create an eligible supplier configured with a 15% buying template."""
    suffix = uuid4().hex[:8]
    supplier = Party(code=f"PO-TAX-{suffix}", name="Proveedor impuesto", is_supplier=True, is_active=True)
    database.session.add(supplier)
    database.session.flush()
    account = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="2105")).scalar_one()
    tax = Tax(
        id=f"TAX-PO-{suffix}",
        name="IVA de prueba",
        rate=15,
        tax_type="percentage",
        applies_to="purchase",
        is_active=True,
        account_id=account.id,
    )
    template = TaxTemplate(name=f"Plantilla PO {suffix}", company="cacao", template_type="buying", currency="NIO")
    database.session.add_all([tax, template])
    database.session.flush()
    database.session.add_all(
        [
            CompanyParty(company="cacao", party_id=supplier.id, is_active=True, tax_template_id=template.id),
            TaxTemplateItem(
                tax_template_id=template.id,
                tax_id=tax.id,
                sequence=10,
                calculation_base="net_document",
                behavior="additive",
                is_inclusive=False,
            ),
        ]
    )
    database.session.flush()
    return supplier, template


def _row(supplier_id: str, observed_tax: str | None = "15") -> dict[str, str | None]:
    """Return one representative import line."""
    return {
        "document_ref": "PO-TAX-1059",
        "fecha": "2026-05-15",
        "moneda": "NIO",
        "tipo_cambio": "1",
        "tercero": supplier_id,
        "producto": "ART01",
        "cantidad": "1",
        "precio_unitario": "100",
        "impuesto": observed_tax,
    }


def test_import_calculates_and_persists_purchase_order_tax(entorno_contable_aislado):
    """The configured template, tax amount, and gross totals are retained."""
    app = entorno_contable_aislado.app
    with app.app_context():
        supplier, template = _supplier_and_template()
        rows = [_row(supplier.id)]
        adapter = PurchaseOrderAdapter()

        assert adapter.validate_document(rows, {"company_id": "cacao"}) == []
        document = adapter.build_document(rows, {"company_id": "cacao"})
        header = document["header"]

        assert header.tax_template_id == template.id
        assert header.total == Decimal("100")
        assert header.tax_total == Decimal("15.0000")
        assert header.grand_total == Decimal("115.0000")
        assert header.base_grand_total == Decimal("115.0000")


def test_create_all_builds_purchase_order_tax_template_foreign_key(entorno_contable_aislado):
    """Fresh fixture schema includes the indexed fiscal-template reference."""
    with entorno_contable_aislado.app.app_context():
        inspector = inspect(database.engine)

        assert "tax_template_id" in {column["name"] for column in inspector.get_columns("purchase_order")}
        assert any(
            key["constrained_columns"] == ["tax_template_id"] and key["referred_table"] == "tax_template"
            for key in inspector.get_foreign_keys("purchase_order")
        )
        assert any("tax_template_id" in index["column_names"] for index in inspector.get_indexes("purchase_order"))


def test_purchase_invoice_form_receives_source_order_tax_template(entorno_contable_aislado):
    """An invoice created from an order receives its template as initial context."""
    from sqlalchemy import inspect as sqlalchemy_inspect

    app = entorno_contable_aislado.app
    with app.app_context():
        supplier, template = _supplier_and_template()
        order = PurchaseOrder(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            tax_template_id=template.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("100"),
            tax_total=Decimal("15"),
            grand_total=Decimal("115"),
        )
        database.session.add(order)
        database.session.commit()
        order_id = order.id
        template_id = template.id
        user_id = str(sqlalchemy_inspect(entorno_contable_aislado.admin_user).identity[0])

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    response = client.get(f"/buying/purchase-invoice/new?from_order={order_id}")

    assert response.status_code == 200, response.get_data(as_text=True)
    assert template_id in response.get_data(as_text=True)


def test_import_rejects_observed_tax_that_differs_from_template(entorno_contable_aislado):
    """A row cannot claim a tax amount that differs from canonical calculation."""
    with entorno_contable_aislado.app.app_context():
        supplier, _template = _supplier_and_template()
        rows = [_row(supplier.id, "14.99")]

        errors = PurchaseOrderAdapter().validate_document(rows, {"company_id": "cacao"})

        assert any("no coincide" in error for error in errors)
        with pytest.raises(ValueError, match="no coincide"):
            PurchaseOrderAdapter().build_document(rows, {"company_id": "cacao"})


def test_import_rejects_observed_tax_without_supplier_template(entorno_contable_aislado):
    """A nonzero observed amount cannot be silently accepted without a rule."""
    with entorno_contable_aislado.app.app_context():
        supplier = Party(code=f"PO-NOTPL-{uuid4().hex[:8]}", name="Proveedor sin plantilla", is_supplier=True, is_active=True)
        database.session.add(supplier)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=supplier.id, is_active=True))
        database.session.flush()
        rows = [_row(supplier.id, "15")]

        errors = PurchaseOrderAdapter().validate_document(rows, {"company_id": "cacao"})

        assert any("sin una plantilla" in error for error in errors)
        with pytest.raises(ValueError, match="sin una plantilla"):
            PurchaseOrderAdapter().build_document(rows, {"company_id": "cacao"})


def test_import_calculates_tax_when_observed_amount_is_blank(entorno_contable_aislado):
    """The configured template remains authoritative when tax column is blank."""
    with entorno_contable_aislado.app.app_context():
        supplier, _template = _supplier_and_template()
        document = PurchaseOrderAdapter().build_document([_row(supplier.id, None)], {"company_id": "cacao"})

        assert document["header"].tax_total == Decimal("15.0000")
        assert document["header"].grand_total == Decimal("115.0000")
