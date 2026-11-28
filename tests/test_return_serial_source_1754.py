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
