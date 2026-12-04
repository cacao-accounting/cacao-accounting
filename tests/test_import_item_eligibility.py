# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1060: imported lines enforce item roles and active UOMs."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.api.line_import import _validate_import_row
from cacao_accounting.api.line_import_registry import LineImportSchemaRegistry
from cacao_accounting.database import Item, ItemUOMConversion, Party, UOM, Warehouse, database
from cacao_accounting.imports.adapters.transaction_documents import (
    PurchaseOrderAdapter,
    SalesOrderAdapter as RegisteredSalesOrderAdapter,
)
from cacao_accounting.imports.utils.validation import (
    item_import_uom,
    validate_import_item,
    validate_import_uom,
    validate_import_warehouse,
)

pytestmark = pytest.mark.usefixtures("entorno_contable")


def _item(*, active: bool = True, purchase: bool = True, sale: bool = True, uom_active: bool = True) -> Item:
    """Create a unique item with configurable import eligibility and base UOM."""
    suffix = uuid4().hex[:10]
    uom = UOM(code=f"U{suffix}", name="Unidad de prueba", is_active=uom_active)
    database.session.add(uom)
    database.session.flush()
    item = Item(
        code=f"I{suffix}",
        name="Artículo de importación",
        item_type="service",
        is_stock_item=False,
        is_purchase_item=purchase,
        is_sale_item=sale,
        is_active=active,
        default_uom=uom.code,
    )
    database.session.add(item)
    database.session.flush()
    return item


def _line_row(item: Item, uom: str | None = None) -> dict[str, str]:
    """Build a line import row valid for a purchase or sales schema."""
    row = {"item_code": item.code, "quantity": "1", "rate": "10"}
    if uom is not None:
        row["uom"] = uom
    return row


def _validate_api_line(item: Item, doctype: str, uom: str | None = None) -> list[dict[str, object]]:
    """Run the real shared line-import row validator."""
    schema = LineImportSchemaRegistry.get_schema(doctype)
    row = _line_row(item, uom)
    errors, _validated = _validate_import_row(
        row=row,
        row_no=2,
        schema=schema,
        doctype=doctype,
        company_id="cacao",
    )
    return errors


@pytest.mark.parametrize(
    ("doctype", "purchase", "sale", "expected"),
    [
        ("purchase_order", False, True, "compra"),
        ("sales_order", True, False, "venta"),
    ],
)
def test_line_import_rejects_item_without_document_role(doctype, purchase, sale, expected):
    """Shared line validation applies the matching purchase or sales role."""
    item = _item(purchase=purchase, sale=sale)

    errors = _validate_api_line(item, doctype)

    assert [error["message"] for error in errors if error["field"] == "item_code"] == [
        f"El artículo '{item.code}' no está habilitado para {expected}."
    ]


@pytest.mark.parametrize("doctype", ["purchase_order", "sales_order", "stock_entry"])
def test_line_import_rejects_inactive_item_for_every_document(doctype):
    """Inventory and operational line imports cannot use inactive items."""
    item = _item(active=False)

    errors = _validate_api_line(item, doctype)

    assert [error["message"] for error in errors if error["field"] == "item_code"] == [
        f"El artículo '{item.code}' está inactivo."
    ]


def test_line_import_rejects_inactive_explicit_and_fallback_uom():
    """An explicit or default UOM must be active, and required columns stay required."""
    inactive_default = _item(uom_active=False)
    active_item = _item()
    inactive_default.purchase_uom = active_item.default_uom
    inactive_default.sale_uom = active_item.default_uom
    database.session.flush()
    inactive_uom = UOM(code=f"X{uuid4().hex[:10]}", name="Unidad inactiva", is_active=False)
    database.session.add(inactive_uom)
    database.session.flush()

    fallback_errors = _validate_api_line(inactive_default, "purchase_order", uom=None)
    explicit_errors = _validate_api_line(active_item, "purchase_order", uom=inactive_uom.code)

    assert [error["message"] for error in fallback_errors if error["field"] == "uom"] == [
        "Campo requerido faltante.",
        "La unidad de medida está inactiva.",
    ]
    assert [error["message"] for error in explicit_errors if error["field"] == "uom"] == ["La unidad de medida está inactiva."]
    assert item_import_uom(active_item) == active_item.default_uom
    assert validate_import_uom("MISSING-UOM") == "La unidad de medida no existe."


@pytest.mark.parametrize("doctype", ["purchase_order", "sales_order", "stock_entry"])
def test_line_import_rejects_active_uom_without_item_conversion(doctype):
    """An active global UOM is valid only if the item converts to its base UOM."""
    item = _item()
    alternate_uom = UOM(code=f"C{uuid4().hex[:10]}", name="Unidad alternativa", is_active=True)
    database.session.add(alternate_uom)
    database.session.flush()

    errors = _validate_api_line(item, doctype, alternate_uom.code)

    assert [error["message"] for error in errors if error["field"] == "uom"] == [
        f"No se pudo convertir 1 {alternate_uom.code} a {item.default_uom} para el artículo {item.code}. "
        "Configure la conversión de UOM antes de relacionar las líneas."
    ]
    database.session.add(
        ItemUOMConversion(
            item_code=item.code,
            from_uom=alternate_uom.code,
            to_uom=item.default_uom,
            conversion_factor=2,
        )
    )
    database.session.flush()

    errors_with_conversion = _validate_api_line(item, doctype, alternate_uom.code)

    assert not errors_with_conversion


def test_item_validation_handles_missing_and_unknown_references():
    """Missing and unknown item references return actionable validation errors."""
    assert validate_import_item(None, "purchase_order") == (None, None)
    item, error = validate_import_item("MISSING-ITEM", "purchase_order")

    assert item is None
    assert error == "El artículo no existe."


def test_import_warehouse_requires_active_company_owned_location(entorno_contable):
    """An optional warehouse must belong to the company and remain active."""
    with entorno_contable.app.app_context():
        warehouse = Warehouse(code=f"W{uuid4().hex[:10]}", name="Bodega de prueba", company="cacao", is_active=True)
        database.session.add(warehouse)
        database.session.flush()
        assert validate_import_warehouse(None, "cacao") is None
        assert validate_import_warehouse(warehouse.code, "cacao") is None
        expected_error = f"La bodega '{warehouse.code}' no pertenece a la compañía o está inactiva."
        assert validate_import_warehouse(warehouse.code, "other") == expected_error
        assert validate_import_warehouse("UNKNOWN-WAREHOUSE", "cacao") == (
            "La bodega 'UNKNOWN-WAREHOUSE' no pertenece a la compañía o está inactiva."
        )
        warehouse.is_active = False
        database.session.flush()
        assert validate_import_warehouse(warehouse.code, "cacao") == expected_error


@pytest.mark.parametrize(
    ("active", "purchase", "expected"),
    [(False, True, "inactivo"), (True, False, "compra")],
    ids=["inactive-item", "wrong-role"],
)
def test_purchase_order_adapter_rejects_ineligible_items(active, purchase, expected):
    """The registered purchase-order adapter rejects inactive or non-purchasable items."""
    item = _item(active=active, purchase=purchase)
    supplier = database.session.query(Party).filter_by(code="PRV001").one()
    row = {
        "document_ref": "PO-ITEM-ELIGIBILITY",
        "fecha": "2026-05-15",
        "moneda": "NIO",
        "tipo_cambio": "1",
        "tercero": supplier.id,
        "producto": item.code,
        "cantidad": "1",
        "precio_unitario": "10",
    }
    row["uom"] = item.default_uom
    adapter = PurchaseOrderAdapter()

    errors = adapter.validate_document([row], {"company_id": "cacao"})

    expected_message = (
        f"El artículo '{item.code}' está inactivo."
        if expected == "inactivo"
        else f"El artículo '{item.code}' no está habilitado para compra."
    )
    assert errors == [expected_message]
    with pytest.raises(ValueError) as error:
        adapter.build_document([row], {"company_id": "cacao"})
    assert str(error.value) == expected_message


@pytest.mark.parametrize(
    ("active", "sale", "expected"),
    [(False, True, "inactivo"), (True, False, "venta")],
    ids=["inactive-item", "wrong-role"],
)
def test_sales_order_import_rejects_ineligible_items(active, sale, expected):
    """The registered sales adapter applies the same item checks as the UI."""
    item = _item(active=active, sale=sale)
    customer = database.session.query(Party).filter_by(code="CLI001").one()
    row = {
        "document_ref": "SO-ITEM-ELIGIBILITY",
        "fecha": "2026-05-15",
        "moneda": "NIO",
        "tipo_cambio": "1",
        "tercero": customer.id,
        "producto": item.code,
        "cantidad": "1",
        "precio_unitario": "10",
        "uom": item.default_uom,
    }
    adapter = RegisteredSalesOrderAdapter()

    errors = adapter.validate_document([row], {"company_id": "cacao"})

    expected_message = (
        f"El artículo '{item.code}' está inactivo."
        if expected == "inactivo"
        else f"El artículo '{item.code}' no está habilitado para venta."
    )
    assert errors == [expected_message]
    with pytest.raises(ValueError) as error:
        adapter.build_document([row], {"company_id": "cacao"})
    assert str(error.value) == expected_message


def test_purchase_order_builder_persists_the_uom_used_for_conversion():
    """An omitted UOM falls back consistently to the active item base UOM."""
    item = _item()
    preferred_uom = UOM(code=f"P{uuid4().hex[:10]}", name="Unidad preferida", is_active=True)
    database.session.add(preferred_uom)
    database.session.flush()
    item.purchase_uom = preferred_uom.code
    database.session.flush()
    supplier = database.session.query(Party).filter_by(code="PRV001").one()
    row = {
        "document_ref": "PO-UOM-FALLBACK",
        "fecha": "2026-05-15",
        "moneda": "NIO",
        "tipo_cambio": "1",
        "tercero": supplier.id,
        "producto": item.code,
        "cantidad": "1",
        "precio_unitario": "10",
    }
    document = PurchaseOrderAdapter().build_document([row], {"company_id": "cacao"})

    assert document["items"][0].uom == item.default_uom
    assert document["items"][0].qty_in_base_uom == 1


def test_purchase_order_builder_converts_quantity_to_item_base_uom():
    """An imported alternate UOM stores the corresponding base quantity."""
    item = _item()
    alternate_uom = UOM(code=f"C{uuid4().hex[:10]}", name="Caja", is_active=True)
    database.session.add(alternate_uom)
    database.session.flush()
    database.session.add(
        ItemUOMConversion(
            item_code=item.code,
            from_uom=alternate_uom.code,
            to_uom=item.default_uom,
            conversion_factor=2,
        )
    )
    database.session.flush()
    supplier = database.session.query(Party).filter_by(code="PRV001").one()
    row = {
        "document_ref": "PO-UOM-CONVERSION",
        "fecha": "2026-05-15",
        "moneda": "NIO",
        "tipo_cambio": "1",
        "tercero": supplier.id,
        "producto": item.code,
        "cantidad": "1.5",
        "precio_unitario": "10",
        "uom": alternate_uom.code,
    }

    document = PurchaseOrderAdapter().build_document([row], {"company_id": "cacao"})

    assert document["items"][0].uom == alternate_uom.code
    assert document["items"][0].qty_in_base_uom == Decimal("3.0")


def test_sales_order_builder_persists_base_uom_when_line_uom_is_omitted():
    """Sales import validates and stores the same default UOM used in conversion."""
    item = _item()
    preferred_uom = UOM(code=f"S{uuid4().hex[:10]}", name="Unidad de venta", is_active=True)
    database.session.add(preferred_uom)
    database.session.flush()
    item.sale_uom = preferred_uom.code
    database.session.flush()
    customer = database.session.query(Party).filter_by(code="CLI001").one()
    row = {
        "document_ref": "SO-UOM-FALLBACK",
        "fecha": "2026-05-15",
        "moneda": "NIO",
        "tipo_cambio": "1",
        "tercero": customer.id,
        "producto": item.code,
        "cantidad": "1",
        "precio_unitario": "10",
    }

    document = RegisteredSalesOrderAdapter().build_document([row], {"company_id": "cacao"})

    assert document["items"][0].uom == item.default_uom
    assert document["items"][0].qty_in_base_uom == 1
