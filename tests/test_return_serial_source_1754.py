# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1754: la devolución solo puede usar seriales del documento origen."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.contabilidad.posting_service import PostingError, _validate_return_serial_source
from cacao_accounting.database import (
    DeliveryNote,
    DeliveryNoteItem,
    Item,
    PurchaseReceipt,
    PurchaseReceiptItem,
    database,
)

FECHA = date(2026, 5, 15)


def test_devolucion_venta_rechaza_serial_de_otro_documento(entorno_contable_aislado):
    """SN-B no puede devolverse contra una entrega que solo entregó SN-A."""
    with entorno_contable_aislado.app.app_context():
        entrega = DeliveryNote(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            is_return=False,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(entrega)
        database.session.flush()
        database.session.add(
            DeliveryNoteItem(
                delivery_note_id=entrega.id,
                item_code="ART01",
                serial_no="SN-A",
                qty=Decimal("1"),
                uom="UND",
                qty_in_base_uom=Decimal("1"),
                rate=Decimal("10"),
                amount=Decimal("10"),
            )
        )
        devolucion = DeliveryNote(
            company="cacao",
            posting_date=FECHA,
            docstatus=0,
            is_return=True,
            reversal_of=entrega.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(devolucion)
        database.session.flush()
        linea = DeliveryNoteItem(
            delivery_note_id=devolucion.id,
            item_code="ART01",
            serial_no="SN-B",
            qty=Decimal("1"),
            uom="UND",
            qty_in_base_uom=Decimal("1"),
            rate=Decimal("10"),
            amount=Decimal("10"),
        )
        database.session.add(linea)
        database.session.flush()

        with pytest.raises(PostingError, match="no pertenece al documento origen"):
            _validate_return_serial_source(devolucion, [linea])


def test_devolucion_compra_rechaza_serial_de_otra_recepcion(entorno_contable_aislado):
    """La devolución de compra tampoco puede cambiar el serial de la recepción origen."""
    with entorno_contable_aislado.app.app_context():
        recepcion = PurchaseReceipt(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            is_return=False,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(recepcion)
        database.session.flush()
        database.session.add(
            PurchaseReceiptItem(
                purchase_receipt_id=recepcion.id,
                item_code="ART01",
                serial_no="SN-A",
                qty=Decimal("1"),
                uom="UND",
                qty_in_base_uom=Decimal("1"),
                rate=Decimal("10"),
                amount=Decimal("10"),
            )
        )
        devolucion = PurchaseReceipt(
            company="cacao",
            posting_date=FECHA,
            docstatus=0,
            is_return=True,
            reversal_of=recepcion.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(devolucion)
        database.session.flush()
        linea = PurchaseReceiptItem(
            purchase_receipt_id=devolucion.id,
            item_code="ART01",
            serial_no="SN-B",
            qty=Decimal("1"),
            uom="UND",
            qty_in_base_uom=Decimal("1"),
            rate=Decimal("10"),
            amount=Decimal("10"),
        )
        database.session.add(linea)
        database.session.flush()

        with pytest.raises(PostingError, match="no pertenece al documento origen"):
            _validate_return_serial_source(devolucion, [linea])


@pytest.mark.parametrize("flujo", ["venta", "compra"])
@pytest.mark.parametrize("escenario", ["sin_serial", "otro_item"])
def test_devolucion_rechaza_serial_sin_respaldo_en_origen(entorno_contable_aislado, flujo, escenario):
    """Un serial no puede devolverse si el origen no lo respalda para ese artículo."""
    with entorno_contable_aislado.app.app_context():
        if escenario == "otro_item":
            database.session.add(
                Item(code="ART02", name="Artículo sin serial", item_type="goods", is_stock_item=True, default_uom="UND")
            )
            database.session.flush()
        source_item = "ART01" if escenario == "sin_serial" else "ART02"
        source_serial = None if escenario == "sin_serial" else "SN-ORIGEN"
        comunes = {
            "company": "cacao",
            "posting_date": FECHA,
            "transaction_currency": "NIO",
            "base_currency": "NIO",
            "exchange_rate": Decimal("1"),
        }
        if flujo == "venta":
            origen = DeliveryNote(**comunes, docstatus=1, is_return=False)
            database.session.add(origen)
            database.session.flush()
            database.session.add(
                DeliveryNoteItem(
                    delivery_note_id=origen.id,
                    item_code=source_item,
                    serial_no=source_serial,
                    qty=Decimal("1"),
                    uom="UND",
                    qty_in_base_uom=Decimal("1"),
                    rate=Decimal("10"),
                    amount=Decimal("10"),
                )
            )
            devolucion = DeliveryNote(**comunes, docstatus=0, is_return=True, reversal_of=origen.id)
            database.session.add(devolucion)
            database.session.flush()
            linea = DeliveryNoteItem(
                delivery_note_id=devolucion.id,
                item_code="ART01",
                serial_no="SN-INVENTADO",
                qty=Decimal("1"),
                uom="UND",
                qty_in_base_uom=Decimal("1"),
                rate=Decimal("10"),
                amount=Decimal("10"),
            )
        else:
            origen = PurchaseReceipt(**comunes, docstatus=1, is_return=False)
            database.session.add(origen)
            database.session.flush()
            database.session.add(
                PurchaseReceiptItem(
                    purchase_receipt_id=origen.id,
                    item_code=source_item,
                    serial_no=source_serial,
                    qty=Decimal("1"),
                    uom="UND",
                    qty_in_base_uom=Decimal("1"),
                    rate=Decimal("10"),
                    amount=Decimal("10"),
                )
            )
            devolucion = PurchaseReceipt(**comunes, docstatus=0, is_return=True, reversal_of=origen.id)
            database.session.add(devolucion)
            database.session.flush()
            linea = PurchaseReceiptItem(
                purchase_receipt_id=devolucion.id,
                item_code="ART01",
                serial_no="SN-INVENTADO",
                qty=Decimal("1"),
                uom="UND",
                qty_in_base_uom=Decimal("1"),
                rate=Decimal("10"),
                amount=Decimal("10"),
            )
        database.session.add(linea)
        database.session.flush()

        with pytest.raises(PostingError, match="no pertenece al documento origen"):
            _validate_return_serial_source(devolucion, [linea])
