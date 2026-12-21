# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2742: el descuento comercial de la OC llega a la recepción."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.compras.services import _save_purchase_invoice_items, _save_purchase_receipt_items
from cacao_accounting.database import (
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    database,
)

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
