# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1802: la devolución de una entrega se valida contra la entrega origen."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.database import (
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    Party,
    SalesOrder,
    SalesOrderItem,
    database,
)
from cacao_accounting.ventas.services import (
    _validate_delivery_note_submit_source,
    _validate_sales_source_link,
)

FECHA = date(2026, 5, 15)


def _escenario(entorno) -> tuple[str, str]:
    with entorno.app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        orden = SalesOrder(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(orden)
        database.session.flush()
        orden_linea = SalesOrderItem(
            sales_order_id=orden.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("5"),
            uom="UND",
            qty_in_base_uom=Decimal("5"),
            rate=Decimal("10"),
            amount=Decimal("50"),
        )
        database.session.add(orden_linea)
        database.session.flush()
        entrega = DeliveryNote(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            sales_order_id=orden.id,
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(entrega)
        database.session.flush()
        entrega_linea = DeliveryNoteItem(
            delivery_note_id=entrega.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("2"),
            uom="UND",
            qty_in_base_uom=Decimal("2"),
            rate=Decimal("10"),
            amount=Decimal("20"),
        )
        database.session.add(entrega_linea)
        database.session.flush()
        devolucion = DeliveryNote(
            company="cacao",
            posting_date=FECHA,
            docstatus=0,
            reversal_of=entrega.id,
            sales_order_id=orden.id,
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(devolucion)
        database.session.flush()
        devolucion_linea = DeliveryNoteItem(
            delivery_note_id=devolucion.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("2"),
            uom="UND",
            qty_in_base_uom=Decimal("2"),
            rate=Decimal("10"),
            amount=Decimal("20"),
        )
        database.session.add(devolucion_linea)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="delivery_note",
                source_id=entrega.id,
                source_item_id=entrega_linea.id,
                target_type="delivery_note",
                target_id=devolucion.id,
                target_item_id=devolucion_linea.id,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("20"),
                relation_type="delivery_return",
                status="active",
            )
        )
        database.session.commit()
        return devolucion.id, orden.id


def test_devolucion_valida_contra_la_entrega_origen(entorno_contable_aislado):
    """El submit usa delivery_note y no el sales_order heredado en el header."""
    with entorno_contable_aislado.app.app_context():
        devolucion_id, orden_id = _escenario(entorno_contable_aislado)
        devolucion = database.session.get(DeliveryNote, devolucion_id)
        items = list(
            database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=devolucion_id)).scalars()
        )
        assert devolucion is not None

        _validate_delivery_note_submit_source(devolucion, items)

        with pytest.raises(ValueError, match="relación activa con el documento origen"):
            _validate_sales_source_link(devolucion, "sales_order", orden_id, items)
