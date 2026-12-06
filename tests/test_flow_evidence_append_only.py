# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#923: la evidencia del flujo documental y de conciliación es inmutable.

`DocumentRelation`, `PurchaseReconciliation` y `PurchaseReconciliationItem`
son la fuente de verdad de cantidades consumidas y resultados de matching.
Reescribir sus cifras o borrarlas rompe la trazabilidad frente al ledger, así
que el guard estructural debe rechazar UPDATE/DELETE por ORM, Core y SQL
textual en Desktop y Cloud, dejando la fila y sus importes intactos.

Las transiciones legítimas de `status` se ejecutan por los servicios
autorizados y no forman parte de este contrato de inmutabilidad.
"""

# pytest parametrizes the ``desktop`` fixture and injects ``flow_app`` by name.
# The realistic seed builder intentionally creates the linked business records.
# pylint: disable=redefined-outer-name,unused-argument,too-many-locals

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    Entity,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseReconciliation,
    PurchaseReconciliationItem,
    SalesInvoice,
    SalesInvoiceItem,
    SalesOrder,
    SalesOrderItem,
    UOM,
    database,
)


def _build_app(desktop: bool):
    """Crea una app con el guard estructural de evidencia habilitado."""
    return create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": desktop,
            "INTERNAL_CONTROLS_ENFORCE": True,
        }
    )


@pytest.fixture
def flow_app(desktop):
    """Create and dispose an isolated app/database for each scenario."""
    app = _build_app(desktop)
    yield app
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _seed_flow_evidence(app) -> dict[str, Any]:
    """Siembra una recepción/factura conciliada real y su relación documental.

    Devuelve por tabla el modelo, el id, el campo de evidencia que no debe
    mutarse y los valores usados por ORM/Core y por SQL textual.
    """
    suffix = uuid4().hex[:6].upper()
    item_code = f"ITEM-{suffix}"
    supplier_code = f"SUP-{suffix}"
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="alpha",
                    name="Alfa",
                    company_name=f"Compañía Alfa {suffix}",
                    tax_id=f"TAX-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                UOM(code="EA", name="Each", is_active=True),
            ]
        )
        database.session.flush()
        database.session.add(Item(code=item_code, name="Artículo", item_type="goods", is_stock_item=True, default_uom="EA"))
        database.session.flush()
        supplier = Party(code=supplier_code, name="Proveedor", is_supplier=True, is_active=True)
        database.session.add(supplier)
        database.session.flush()
        order = PurchaseOrder(
            company="alpha",
            document_no=f"PO-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 5, 10),
            docstatus=1,
            transaction_currency="NIO",
        )
        database.session.add(order)
        database.session.flush()
        order_item = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=item_code,
            item_name="Artículo",
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="EA",
            rate=Decimal("10"),
            amount=Decimal("50"),
        )
        invoice = PurchaseInvoice(
            company="alpha",
            document_type="purchase_invoice",
            document_no=f"PI-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            supplier_invoice_no=f"FAC-{suffix}",
            posting_date=date(2026, 5, 12),
            docstatus=1,
            purchase_order_id=order.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add_all([order_item, invoice])
        database.session.flush()
        invoice_item = PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=item_code,
            item_name="Artículo",
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="EA",
            rate=Decimal("10"),
            amount=Decimal("50"),
        )
        database.session.add(invoice_item)
        database.session.flush()
        reconciliation = PurchaseReconciliation(
            company="alpha",
            purchase_order_id=order.id,
            purchase_invoice_id=invoice.id,
            idempotency_key=f"recon-{suffix}",
            matching_type="2-way",
            matched_amount=Decimal("50"),
            matched_date=date(2026, 5, 12),
            status="reconciled",
        )
        database.session.add(reconciliation)
        database.session.flush()
        reconciliation_item = PurchaseReconciliationItem(
            purchase_reconciliation_id=reconciliation.id,
            purchase_order_item_id=order_item.id,
            purchase_invoice_item_id=invoice_item.id,
            item_code=item_code,
            uom="EA",
            received_qty=Decimal("5"),
            invoiced_qty=Decimal("5"),
            matched_qty=Decimal("5"),
            received_amount=Decimal("50"),
            invoiced_amount=Decimal("50"),
            matched_amount=Decimal("50"),
            status="reconciled",
        )
        relation = DocumentRelation(
            company="alpha",
            source_type="purchase_order",
            source_id=order.id,
            source_item_id=order_item.id,
            target_type="purchase_invoice",
            target_id=invoice.id,
            target_item_id=invoice_item.id,
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="EA",
            rate=Decimal("10"),
            amount=Decimal("50"),
            relation_type="invoice_from_order",
            revision=1,
            status="active",
        )
        database.session.add_all([reconciliation_item, relation])
        receipt = PurchaseReceipt(
            company="alpha",
            document_no=f"PR-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 5, 11),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        sales_order = SalesOrder(
            company="alpha",
            document_no=f"SO-{suffix}",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add_all([receipt, sales_order])
        database.session.flush()
        receipt_item = PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code=item_code,
            item_name="Artículo",
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="EA",
            rate=Decimal("10"),
            amount=Decimal("20"),
        )
        sales_order_item = SalesOrderItem(
            sales_order_id=sales_order.id,
            item_code=item_code,
            item_name="Artículo",
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="EA",
            rate=Decimal("10"),
            amount=Decimal("50"),
        )
        delivery_note = DeliveryNote(
            company="alpha",
            document_no=f"DN-{suffix}",
            posting_date=date(2026, 5, 11),
            docstatus=1,
            sales_order_id=sales_order.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        sales_invoice = SalesInvoice(
            company="alpha",
            document_no=f"SI-{suffix}",
            posting_date=date(2026, 5, 12),
            docstatus=1,
            sales_order_id=sales_order.id,
            delivery_note_id=None,
            document_type="sales_invoice",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add_all([receipt_item, sales_order_item, delivery_note, sales_invoice])
        database.session.flush()
        delivery_item = DeliveryNoteItem(
            delivery_note_id=delivery_note.id,
            item_code=item_code,
            item_name="Artículo",
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="EA",
            rate=Decimal("10"),
            amount=Decimal("20"),
        )
        sales_invoice_item = SalesInvoiceItem(
            sales_invoice_id=sales_invoice.id,
            item_code=item_code,
            item_name="Artículo",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="EA",
            rate=Decimal("10"),
            amount=Decimal("10"),
        )
        database.session.add_all([delivery_item, sales_invoice_item])
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company="alpha",
                source_type="purchase_order",
                source_id=order.id,
                source_item_id=order_item.id,
                target_type="purchase_receipt",
                target_id=receipt.id,
                target_item_id=receipt_item.id,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="EA",
                rate=Decimal("10"),
                amount=Decimal("20"),
                relation_type="receipt_from_order",
                revision=1,
                status="active",
            )
        )
        database.session.add_all(
            [
                DocumentRelation(
                    company="alpha",
                    source_type="sales_order",
                    source_id=sales_order.id,
                    source_item_id=sales_order_item.id,
                    target_type="delivery_note",
                    target_id=delivery_note.id,
                    target_item_id=delivery_item.id,
                    qty=Decimal("2"),
                    qty_in_base_uom=Decimal("2"),
                    uom="EA",
                    rate=Decimal("10"),
                    amount=Decimal("20"),
                    relation_type="delivery_from_order",
                    revision=1,
                    status="active",
                ),
                DocumentRelation(
                    company="alpha",
                    source_type="delivery_note",
                    source_id=delivery_note.id,
                    source_item_id=delivery_item.id,
                    target_type="sales_invoice",
                    target_id=sales_invoice.id,
                    target_item_id=sales_invoice_item.id,
                    qty=Decimal("1"),
                    qty_in_base_uom=Decimal("1"),
                    uom="EA",
                    rate=Decimal("10"),
                    amount=Decimal("10"),
                    relation_type="invoice_from_delivery",
                    revision=1,
                    status="active",
                ),
            ]
        )
        database.session.commit()
        return {
            "purchase_order_id": order.id,
            "purchase_order_item_id": order_item.id,
            "purchase_receipt_id": receipt.id,
            "purchase_invoice_id": invoice.id,
            "sales_order_id": sales_order.id,
            "sales_order_item_id": sales_order_item.id,
            "sales_delivery_note_id": delivery_note.id,
            "sales_invoice_id": sales_invoice.id,
            "sales_delivery_item_id": delivery_item.id,
            "sales_invoice_item_id": sales_invoice_item.id,
            "document_relation": (DocumentRelation, relation.id, "qty", Decimal("9"), 9),
            "purchase_reconciliation": (
                PurchaseReconciliation,
                reconciliation.id,
                "matched_amount",
                Decimal("9"),
                9,
            ),
            "purchase_reconciliation_item": (
                PurchaseReconciliationItem,
                reconciliation_item.id,
                "matched_qty",
                Decimal("9"),
                9,
            ),
        }


@pytest.mark.parametrize("channel", ["orm", "core", "textual"])
@pytest.mark.parametrize("operation", ["update", "delete"])
@pytest.mark.parametrize(
    "table_name",
    ["document_relation", "purchase_reconciliation", "purchase_reconciliation_item"],
)
@pytest.mark.parametrize("desktop", [True, False], ids=["desktop", "cloud"])
def test_flow_evidence_rejects_mutation(channel, operation, table_name, desktop, flow_app):
    """Ni ORM, ni Core, ni SQL textual pueden reescribir o borrar la evidencia."""
    app = flow_app
    evidence = _seed_flow_evidence(app)
    model, row_id, field_name, orm_value, sql_value = evidence[table_name]

    with app.app_context():
        with pytest.raises(ValueError):
            if channel == "orm":
                row = database.session.get(model, row_id)
                assert row is not None
                if operation == "delete":
                    database.session.delete(row)
                else:
                    setattr(row, field_name, orm_value)
                database.session.commit()
            elif channel == "core":
                statement = (
                    database.delete(model) if operation == "delete" else database.update(model).values({field_name: orm_value})
                )
                database.session.execute(statement.where(model.id == row_id))
                database.session.commit()
            else:
                if operation == "delete":
                    statement = text(f"DELETE FROM {table_name} WHERE id = :row_id")
                    parameters = {"row_id": row_id}
                else:
                    statement = text(f"UPDATE {table_name} SET {field_name} = :value WHERE id = :row_id")
                    parameters = {"row_id": row_id, "value": sql_value}
                database.session.execute(statement, parameters)
                database.session.commit()
        database.session.rollback()

    with app.app_context():
        row = database.session.get(model, row_id)
        assert row is not None
        expected = {"document_relation": "5", "purchase_reconciliation": "50", "purchase_reconciliation_item": "5"}
        assert Decimal(str(getattr(row, field_name))) == Decimal(expected[table_name])


@pytest.mark.parametrize("desktop", [True, False], ids=["desktop", "cloud"])
def test_posted_operational_flows_refresh_source_quantity_caches(desktop, flow_app):
    """Approved source orders accept cache refreshes while flow evidence stays authoritative."""
    from cacao_accounting.document_flow import refresh_source_caches_for_target

    app = flow_app
    seeded = _seed_flow_evidence(app)
    with app.app_context():
        refresh_source_caches_for_target("purchase_receipt", seeded["purchase_receipt_id"])
        refresh_source_caches_for_target("purchase_invoice", seeded["purchase_invoice_id"])
        refresh_source_caches_for_target("delivery_note", seeded["sales_delivery_note_id"])
        refresh_source_caches_for_target("sales_invoice", seeded["sales_invoice_id"])
        database.session.commit()

        purchase_line = database.session.get(PurchaseOrderItem, seeded["purchase_order_item_id"])
        sales_line = database.session.get(SalesOrderItem, seeded["sales_order_item_id"])
        assert purchase_line is not None and sales_line is not None
        assert Decimal(str(purchase_line.received_qty)) == Decimal("2")
        assert Decimal(str(purchase_line.billed_qty)) == Decimal("5")
        assert Decimal(str(sales_line.delivered_qty)) == Decimal("2")
        assert Decimal(str(sales_line.billed_qty)) == Decimal("1")

        purchase_line.qty = Decimal("9")
        with pytest.raises(ValueError, match="inmutables"):
            database.session.commit()
        database.session.rollback()

        purchase_line = database.session.get(PurchaseOrderItem, seeded["purchase_order_item_id"])
        assert purchase_line is not None
        assert purchase_line.qty == Decimal("5")
        assert purchase_line.received_qty == Decimal("2")

        sales_line = database.session.get(SalesOrderItem, seeded["sales_order_item_id"])
        assert sales_line is not None
        sales_line.qty = Decimal("9")
        with pytest.raises(ValueError, match="inmutables"):
            database.session.commit()
        database.session.rollback()

        sales_line = database.session.get(SalesOrderItem, seeded["sales_order_item_id"])
        assert sales_line is not None
        assert sales_line.qty == Decimal("5")
        assert sales_line.delivered_qty == Decimal("2")
        assert sales_line.billed_qty == Decimal("1")


def test_derived_cache_whitelist_matches_document_flow_writers():
    """Todo cache que el flujo escribe debe estar clasificado en el guard."""
    import ast
    import inspect

    from cacao_accounting import document_flow
    from cacao_accounting.internal_control_service import DERIVED_FLOW_CACHE_FIELDS

    source = inspect.getsource(document_flow.service)
    tree = ast.parse(source)
    assigned = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)}
    declared = {field for fields in DERIVED_FLOW_CACHE_FIELDS.values() for field in fields}
    assert declared <= assigned


@pytest.mark.parametrize("desktop", [True, False], ids=["desktop", "cloud"])
def test_mixed_cache_and_evidence_change_is_rejected(desktop, flow_app):
    """Un flush que mezcla cache derivado con cifras de evidencia sigue bloqueado."""
    app = flow_app
    seeded = _seed_flow_evidence(app)
    with app.app_context():
        line = database.session.get(PurchaseOrderItem, seeded["purchase_order_item_id"])
        assert line is not None
        line.received_qty = Decimal("3")
        line.qty = Decimal("4")
        with pytest.raises(ValueError, match="inmutables"):
            database.session.commit()
        database.session.rollback()


@pytest.mark.parametrize("desktop", [True, False], ids=["desktop", "cloud"])
def test_core_cache_update_remains_fail_closed(desktop, flow_app):
    """Core/bulk no heredan la excepción ORM de caches: fallan cerrados."""
    app = flow_app
    seeded = _seed_flow_evidence(app)
    with app.app_context():
        statement = (
            database.update(PurchaseOrderItem)
            .values(received_qty=Decimal("3"))
            .where(PurchaseOrderItem.id == seeded["purchase_order_item_id"])
        )
        with pytest.raises(ValueError):
            database.session.execute(statement)
            database.session.commit()
        database.session.rollback()


@pytest.mark.parametrize("desktop", [True, False], ids=["desktop", "cloud"])
def test_reservation_state_and_generated_delivery_link_allow_only_supported_transitions(desktop, flow_app):
    """Reservation state and the active invoice delivery pointer can advance after posting."""
    from cacao_accounting.internal_control_service import sales_delivery_link_transition

    app = flow_app
    seeded = _seed_flow_evidence(app)
    with app.app_context():
        order = database.session.get(SalesOrder, seeded["sales_order_id"])
        delivery = database.session.get(DeliveryNote, seeded["sales_delivery_note_id"])
        invoice = database.session.get(SalesInvoice, seeded["sales_invoice_id"])
        assert order is not None and delivery is not None and invoice is not None

        order.stock_reservation_status = "released"
        delivery.reservation_released = True
        with sales_delivery_link_transition(invoice, delivery.id):
            invoice.delivery_note_id = delivery.id
            database.session.flush()
        database.session.commit()

        assert order.stock_reservation_status == "released"
        assert delivery.reservation_released is True
        assert invoice.delivery_note_id == delivery.id

        invoice.delivery_note_id = None
        with pytest.raises(ValueError, match="inmutables"):
            database.session.commit()
        database.session.rollback()

        invoice = database.session.get(SalesInvoice, seeded["sales_invoice_id"])
        assert invoice is not None
        assert invoice.delivery_note_id == delivery.id
