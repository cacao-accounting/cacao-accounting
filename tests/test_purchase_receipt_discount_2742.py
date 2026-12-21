# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2742: el descuento comercial de la OC llega a la recepción."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.compras.services import _save_purchase_invoice_items, _save_purchase_receipt_items
from cacao_accounting.database import (
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    database,
)
from cacao_accounting.document_flow import DocumentFlowError, project_source_line

FECHA = date(2026, 5, 15)


def test_recepcion_persiste_descuento_y_valor_neto(entorno_contable_aislado):
    """1 × 100 con 20 % de descuento se guarda como 80 y conserva la tarifa."""
    app = entorno_contable_aislado.app
    receipt = PurchaseReceipt(
        company="cacao",
        posting_date=FECHA,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
    )
    database.session.add(receipt)
    database.session.commit()

    with app.test_request_context(
        "/",
        method="POST",
        data={
            "item_code_0": "ART01",
            "item_name_0": "Articulo Comercial",
            "qty_0": "1",
            "uom_0": "UND",
            "rate_0": "100",
            "discount_percentage_0": "20",
            "warehouse_0": "BOD01",
        },
    ):
        _save_purchase_receipt_items(receipt.id)

    item = database.session.execute(select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id)).scalar_one()
    assert item.rate == Decimal("100.00")
    assert item.discount_percentage == Decimal("20.000000000")
    assert item.amount == Decimal("80.00")


def test_factura_persiste_descuento_y_valor_neto(entorno_contable_aislado):
    """La factura de compra conserva descuento y usa el neto como importe."""
    app = entorno_contable_aislado.app
    invoice = PurchaseInvoice(
        company="cacao",
        posting_date=FECHA,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
    )
    database.session.add(invoice)
    database.session.commit()

    with app.test_request_context(
        "/",
        method="POST",
        data={
            "item_code_0": "ART01",
            "item_name_0": "Articulo Comercial",
            "qty_0": "1",
            "uom_0": "UND",
            "rate_0": "100",
            "discount_percentage_0": "20",
            "company": "cacao",
            "warehouse_0": "BOD01",
        },
    ):
        _save_purchase_invoice_items(invoice.id)

    item = database.session.execute(select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice.id)).scalar_one()
    assert item.rate == Decimal("100.00")
    assert item.discount_percentage == Decimal("20.000000000")
    assert item.amount == Decimal("80.00")


def test_recepcion_omite_la_linea_en_cero(entorno_contable_aislado):
    """#2741: excluir una línea del embarque no bloquea la recepción del resto."""
    app = entorno_contable_aislado.app
    receipt = PurchaseReceipt(
        company="cacao",
        posting_date=FECHA,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
    )
    database.session.add(receipt)
    database.session.commit()

    with app.test_request_context(
        "/",
        method="POST",
        data={
            "item_code_0": "ART01",
            "qty_0": "1",
            "uom_0": "UND",
            "rate_0": "100",
            "warehouse_0": "BOD01",
            "item_code_1": "ART01",
            "qty_1": "0",
            "uom_1": "UND",
            "rate_1": "100",
            "warehouse_1": "BOD01",
        },
    ):
        _save_purchase_receipt_items(receipt.id)

    items = database.session.execute(select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id)).scalars().all()
    assert len(items) == 1
    assert items[0].qty == Decimal("1.000000000")


def _approved_order_with_discount() -> tuple[PurchaseOrder, PurchaseOrderItem]:
    """Orden aprobada con una línea 1×100 y 20 % de descuento (neto 80)."""
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    order = PurchaseOrder(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        posting_date=FECHA,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
    )
    database.session.add(order)
    database.session.flush()
    item = PurchaseOrderItem(
        purchase_order_id=order.id,
        item_code="ART01",
        item_name="Articulo Comercial",
        description="Articulo Comercial",
        qty=Decimal("1"),
        qty_in_base_uom=Decimal("1"),
        uom="UND",
        rate=Decimal("100"),
        amount=Decimal("80"),
        base_rate=Decimal("100"),
        base_amount=Decimal("80"),
        discount_percentage=Decimal("20"),
        discount_amount=None,
        warehouse="BOD01",
    )
    database.session.add(item)
    database.session.commit()
    return order, item


def test_recepcion_hereda_descuento_de_la_orden_sin_duplicarlo(entorno_contable_aislado):
    """La recepción desde OC conserva tarifa 100 y aplica el 20 % una sola vez."""
    app = entorno_contable_aislado.app
    with app.app_context():
        order, order_item = _approved_order_with_discount()
        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=order.supplier_id,
            supplier_name=order.supplier_name,
            posting_date=FECHA,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=0,
        )
        database.session.add(receipt)
        database.session.commit()
        order_id, order_item_id, receipt_id = str(order.id), str(order_item.id), str(receipt.id)

    with app.test_request_context(
        "/",
        method="POST",
        data={
            "item_code_0": "ART01",
            "item_name_0": "Articulo Comercial",
            "qty_0": "1",
            "uom_0": "UND",
            "rate_0": "100",
            "warehouse_0": "BOD01",
            "source_type_0": "purchase_order",
            "source_id_0": order_id,
            "source_item_id_0": order_item_id,
        },
    ):
        _save_purchase_receipt_items(receipt_id)

    item = database.session.execute(select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt_id)).scalar_one()
    assert item.rate == Decimal("100.00")
    assert item.discount_percentage == Decimal("20.000000000")
    assert item.amount == Decimal("80.00")


def test_factura_hereda_descuento_de_la_recepcion_sin_duplicarlo(entorno_contable_aislado):
    """La factura desde recepción conserva tarifa 100 y aplica el 20 % una sola vez."""
    app = entorno_contable_aislado.app
    with app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=FECHA,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=1,
        )
        database.session.add(receipt)
        database.session.flush()
        receipt_item = PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code="ART01",
            item_name="Articulo Comercial",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("80"),
            discount_percentage=Decimal("20"),
            warehouse="BOD01",
        )
        database.session.add(receipt_item)
        invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=FECHA,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=0,
        )
        database.session.add(invoice)
        database.session.commit()
        receipt_id, receipt_item_id, invoice_id = str(receipt.id), str(receipt_item.id), str(invoice.id)

    with app.test_request_context(
        "/",
        method="POST",
        data={
            "company": "cacao",
            "item_code_0": "ART01",
            "item_name_0": "Articulo Comercial",
            "qty_0": "1",
            "uom_0": "UND",
            "rate_0": "100",
            "warehouse_0": "BOD01",
            "source_type_0": "purchase_receipt",
            "source_id_0": receipt_id,
            "source_item_id_0": receipt_item_id,
        },
    ):
        _save_purchase_invoice_items(invoice_id)

    item = database.session.execute(select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id)).scalar_one()
    assert item.rate == Decimal("100.00")
    assert item.discount_percentage == Decimal("20.000000000")
    assert item.amount == Decimal("80.00")


def test_proyeccion_de_linea_de_compra_conserva_descuento(entorno_contable_aislado):
    """La hidratación de la línea de OC informa el descuento a la grilla destino."""
    del entorno_contable_aislado
    order, order_item = _approved_order_with_discount()

    payload = project_source_line("purchase_order", str(order.id), order_item, "purchase_receipt")

    assert Decimal(payload["discount_percentage"]) == Decimal("20")
    assert Decimal(payload["discount_amount"]) == Decimal("0")


def test_recepcion_rechaza_cantidad_negativa(entorno_contable_aislado):
    """Solo la cantidad cero excluye una línea; una cantidad negativa es inválida."""
    app = entorno_contable_aislado.app
    receipt = PurchaseReceipt(
        company="cacao",
        posting_date=FECHA,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
    )
    database.session.add(receipt)
    database.session.commit()

    with app.test_request_context(
        "/",
        method="POST",
        data={
            "item_code_0": "ART01",
            "qty_0": "-1",
            "uom_0": "UND",
            "rate_0": "100",
            "warehouse_0": "BOD01",
        },
    ):
        with pytest.raises(DocumentFlowError, match="mayor a cero"):
            _save_purchase_receipt_items(receipt.id)

    assert database.session.execute(select(PurchaseReceiptItem)).scalars().all() == []
