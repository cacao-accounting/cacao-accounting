# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Verifica que el posteo directo actualice los caches de Document Flow O2C."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect

from cacao_accounting.database import (
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    Entity,
    Item,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    SalesOrder,
    SalesOrderItem,
    StockBin,
    StockLedgerEntry,
    StockValuationLayer,
    WarehouseCompanyAccount,
    Warehouse,
    database,
)
from cacao_accounting.document_flow import create_document_relation
from cacao_accounting.database import Accounts

FECHA = date(2026, 5, 15)


def _cliente(entorno):
    """Autentica al administrador sobre la app SQLite aislada."""
    client = entorno.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(inspect(entorno.admin_user).identity[0])
        session["_fresh"] = True
    return client


def _orden_y_entrega_borrador(entorno, sufijo: str) -> tuple[str, str, str]:
    """Crea la orden y entrega relacionadas con inventario valorizado."""
    with entorno.app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        warehouse = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one()
        cogs = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5101")).scalar_one()
        inventory = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        entity = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        entity.valuation_method = "fifo"
        defaults.default_cogs = cogs.id
        mapping = database.session.execute(
            database.select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=warehouse.code)
        ).scalar_one_or_none()
        if mapping is None:
            database.session.add(
                WarehouseCompanyAccount(
                    company="cacao",
                    warehouse_code=warehouse.code,
                    inventory_account_id=inventory.id,
                )
            )
        else:
            mapping.inventory_account_id = inventory.id

        order = SalesOrder(
            company="cacao",
            document_no=f"SO-CACHE-{sufijo}",
            posting_date=FECHA,
            docstatus=1,
            status="open",
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(order)
        database.session.flush()
        order_line = SalesOrderItem(
            sales_order_id=order.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("50"),
            warehouse=warehouse.code,
        )
        note = DeliveryNote(
            company="cacao",
            document_no=f"DN-CACHE-{sufijo}",
            posting_date=FECHA,
            docstatus=0,
            sales_order_id=order.id,
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("10"),
            base_total=Decimal("10"),
            grand_total=Decimal("10"),
            base_grand_total=Decimal("10"),
        )
        database.session.add_all([order_line, note])
        database.session.flush()
        note_line = DeliveryNoteItem(
            delivery_note_id=note.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("10"),
            warehouse=warehouse.code,
        )
        database.session.add(note_line)
        database.session.flush()
        create_document_relation(
            source_type="sales_order",
            source_id=order.id,
            source_item_id=order_line.id,
            target_type="delivery_note",
            target_id=note.id,
            target_item_id=note_line.id,
            qty=Decimal("1"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("10"),
        )
        database.session.add(
            StockBin(
                company="cacao",
                item_code=item.code,
                warehouse=warehouse.code,
                actual_qty=Decimal("5"),
                reserved_qty=Decimal("0"),
                stock_value=Decimal("50"),
                valuation_rate=Decimal("10"),
            )
        )
        database.session.add(
            StockValuationLayer(
                company="cacao",
                item_code=item.code,
                warehouse=warehouse.code,
                qty=Decimal("5"),
                rate=Decimal("10"),
                stock_value_difference=Decimal("50"),
                remaining_qty=Decimal("5"),
                remaining_stock_value=Decimal("50"),
                posting_date=date(2026, 5, 1),
                voucher_type="stock_entry",
                voucher_id=f"SEED-CACHE-{sufijo}",
            )
        )
        database.session.commit()
        assert order_line.delivered_qty == Decimal("0")
        return str(order.id), str(order_line.id), str(note.id)


@pytest.mark.parametrize("desktop_mode", [True, False], ids=["desktop", "cloud"])
def test_posteo_http_de_entrega_refresca_cantidad_entregada(entorno_contable_aislado, desktop_mode):
    """El envío directo actualiza el caché solo después de postear la entrega."""
    app = entorno_contable_aislado.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    order_id, order_line_id, note_id = _orden_y_entrega_borrador(entorno_contable_aislado, uuid4().hex[:8].upper())

    response = _cliente(entorno_contable_aislado).post(f"/sales/delivery-note/{note_id}/submit", follow_redirects=True)

    assert response.status_code == 200
    assert "Nota de entrega aprobada." in response.get_data(as_text=True)
    with app.app_context():
        order_line = database.session.get(SalesOrderItem, order_line_id)
        note = database.session.get(DeliveryNote, note_id)
        stock = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="sales_order",
                source_id=order_id,
                source_item_id=order_line_id,
                target_type="delivery_note",
                target_id=note_id,
                status="active",
            )
        ).scalar_one()
        stock_entries = (
            database.session.execute(
                database.select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=note_id)
            )
            .scalars()
            .all()
        )

        assert note is not None and note.docstatus == 1
        assert relation.qty_in_base_uom == Decimal("1")
        assert order_line is not None and order_line.delivered_qty == Decimal("1")
        assert stock.actual_qty == Decimal("4")
        assert stock.stock_value == Decimal("40")
        assert len(stock_entries) == 1
        assert stock_entries[0].qty_change == Decimal("-1")
        assert stock_entries[0].stock_value_difference == Decimal("-10")


def _preparar_factura_y_orden(entorno, suffix: str, *, update_inventory: bool = True) -> tuple[str, str]:
    """Prepare posted source evidence and a draft inventory invoice."""
    with entorno.app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        income = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        cogs = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5101")).scalar_one()
        inventory = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        warehouse = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        entity = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        entity.valuation_method = "fifo"
        defaults.default_cogs = cogs.id
        mapping = database.session.execute(
            database.select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=warehouse.code)
        ).scalar_one_or_none()
        if mapping is None:
            database.session.add(
                WarehouseCompanyAccount(
                    company="cacao",
                    warehouse_code=warehouse.code,
                    inventory_account_id=inventory.id,
                )
            )
        else:
            mapping.inventory_account_id = inventory.id

        order = SalesOrder(
            company="cacao",
            document_no=f"SO-BILL-CACHE-{suffix}",
            posting_date=FECHA,
            docstatus=1,
            status="open",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("30"),
        )
        database.session.add(order)
        database.session.flush()
        order_line = SalesOrderItem(
            sales_order_id=order.id,
            item_code="ART01",
            item_name="Artículo Comercial",
            qty=Decimal("3"),
            qty_in_base_uom=Decimal("3"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("30"),
            warehouse=warehouse.code,
        )
        invoice = SalesInvoice(
            company="cacao",
            document_no=f"SI-BILL-CACHE-{suffix}",
            posting_date=FECHA,
            docstatus=0,
            document_type="sales_invoice",
            customer_id=customer.id,
            customer_name=customer.name,
            sales_order_id=order.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("20"),
            base_total=Decimal("20"),
            grand_total=Decimal("20"),
            base_grand_total=Decimal("20"),
            outstanding_amount=Decimal("20"),
            base_outstanding_amount=Decimal("20"),
            update_inventory=update_inventory,
        )
        database.session.add_all([order_line, invoice])
        database.session.flush()
        invoice_line = SalesInvoiceItem(
            sales_invoice_id=invoice.id,
            item_code="ART01",
            item_name="Artículo Comercial",
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("20"),
            base_amount=Decimal("20"),
            income_account_id=income.id,
            warehouse=warehouse.code,
        )
        database.session.add(invoice_line)
        database.session.flush()
        create_document_relation(
            source_type="sales_order",
            source_id=order.id,
            source_item_id=order_line.id,
            target_type="sales_invoice",
            target_id=invoice.id,
            target_item_id=invoice_line.id,
            qty=Decimal("2"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("20"),
        )
        database.session.add(
            StockBin(
                company="cacao",
                item_code="ART01",
                warehouse=warehouse.code,
                actual_qty=Decimal("5"),
                reserved_qty=Decimal("0"),
                stock_value=Decimal("50"),
                valuation_rate=Decimal("10"),
            )
        )
        database.session.add(
            StockValuationLayer(
                company="cacao",
                item_code="ART01",
                warehouse=warehouse.code,
                qty=Decimal("5"),
                rate=Decimal("10"),
                stock_value_difference=Decimal("50"),
                remaining_qty=Decimal("5"),
                remaining_stock_value=Decimal("50"),
                posting_date=date(2026, 5, 1),
                voucher_type="stock_entry",
                voucher_id=f"SEED-BILL-CACHE-{suffix}",
            )
        )
        database.session.commit()
        return str(invoice.id), str(order_line.id)


@pytest.mark.parametrize("desktop_mode", [True, False], ids=["desktop", "cloud"])
def test_posteo_http_de_factura_refresca_cantidad_facturada(entorno_contable_aislado, desktop_mode):
    """El envío directo de factura actualiza el caché facturado de la orden."""
    app = entorno_contable_aislado.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    invoice_id, order_line_id = _preparar_factura_y_orden(entorno_contable_aislado, uuid4().hex[:8].upper())

    response = _cliente(entorno_contable_aislado).post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True)

    assert response.status_code == 200
    assert "Factura de venta aprobada y contabilizada." in response.get_data(as_text=True)
    with app.app_context():
        order_line = database.session.get(SalesOrderItem, order_line_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        delivery = database.session.execute(
            database.select(DeliveryNote).filter_by(sales_order_id=invoice.sales_order_id)
        ).scalar_one()
        stock = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        stock_entries = database.session.execute(
            database.select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=delivery.id)
        ).scalars()
        assert delivery.docstatus == 1
        assert order_line is not None and order_line.delivered_qty == Decimal("2")
        assert order_line.billed_qty == Decimal("2")
        assert stock.actual_qty == Decimal("3")
        assert stock.stock_value == Decimal("30")
        assert [(entry.qty_change, entry.stock_value_difference) for entry in stock_entries] == [
            (Decimal("-2"), Decimal("-20"))
        ]


@pytest.mark.parametrize("desktop_mode", [True, False], ids=["desktop", "cloud"])
def test_posteo_http_de_factura_sin_inventario_refresca_facturacion(entorno_contable_aislado, desktop_mode):
    """El posteo directo de factura actualiza billed_qty sin depender de una entrega."""
    app = entorno_contable_aislado.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    invoice_id, order_line_id = _preparar_factura_y_orden(
        entorno_contable_aislado,
        uuid4().hex[:8].upper(),
        update_inventory=False,
    )

    response = _cliente(entorno_contable_aislado).post(f"/sales/sales-invoice/{invoice_id}/submit", follow_redirects=True)

    assert response.status_code == 200
    assert "Factura de venta aprobada y contabilizada." in response.get_data(as_text=True)
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        order_line = database.session.get(SalesOrderItem, order_line_id)
        assert invoice is not None and invoice.docstatus == 1
        deliveries = database.session.execute(
            database.select(DeliveryNote).filter_by(sales_order_id=invoice.sales_order_id)
        ).scalars()
        stock = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()

        assert not list(deliveries)
        assert order_line is not None and order_line.billed_qty == Decimal("2")
        assert order_line.delivered_qty == Decimal("0")
        assert stock.actual_qty == Decimal("5")
        assert stock.stock_value == Decimal("50")
