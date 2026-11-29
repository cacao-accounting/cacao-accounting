# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1592: servicios facturados y órdenes mixtas no exigen entrega física."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.database import (
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    Item,
    SalesInvoice,
    SalesInvoiceItem,
    SalesOrder,
    SalesOrderItem,
    database,
)
from cacao_accounting.document_flow.status import calculate_document_status

FECHA = date(2026, 5, 15)
SERVICIO = "SRV-1592S"


@pytest.fixture
def venta_servicio(entorno_contable_aislado):
    """Agrega un artículo de servicio vendible al escenario aislado."""
    with entorno_contable_aislado.app.app_context():
        database.session.add(
            Item(
                code=SERVICIO,
                name="Servicio vendido",
                item_type="service",
                is_stock_item=False,
                is_sale_item=True,
                default_uom="UND",
            )
        )
        database.session.commit()
    return entorno_contable_aislado


def _crear_orden(entorno, lineas: list[tuple[str, str]]) -> tuple[str, dict[str, str]]:
    with entorno.app.app_context():
        orden = SalesOrder(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            status="open",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(orden)
        database.session.flush()
        ids: dict[str, str] = {}
        for item_code, cantidad in lineas:
            linea = SalesOrderItem(
                sales_order_id=orden.id,
                item_code=item_code,
                item_name=item_code,
                qty=Decimal(cantidad),
                uom="UND",
                qty_in_base_uom=Decimal(cantidad),
                rate=Decimal("100"),
                amount=Decimal(cantidad) * Decimal("100"),
            )
            database.session.add(linea)
            database.session.flush()
            ids[item_code] = linea.id
        database.session.commit()
        return orden.id, ids


def _facturar(entorno, orden_id: str, linea_id: str, item_code: str, cantidad: str) -> None:
    with entorno.app.app_context():
        factura = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_type="sales_invoice",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal(cantidad) * Decimal("100"),
            base_grand_total=Decimal(cantidad) * Decimal("100"),
        )
        database.session.add(factura)
        database.session.flush()
        linea = SalesInvoiceItem(
            sales_invoice_id=factura.id,
            item_code=item_code,
            item_name=item_code,
            qty=Decimal(cantidad),
            uom="UND",
            qty_in_base_uom=Decimal(cantidad),
            rate=Decimal("100"),
            amount=Decimal(cantidad) * Decimal("100"),
        )
        database.session.add(linea)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="sales_order",
                source_id=orden_id,
                source_item_id=linea_id,
                target_type="sales_invoice",
                target_id=factura.id,
                target_item_id=linea.id,
                qty=Decimal(cantidad),
                qty_in_base_uom=Decimal(cantidad),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal(cantidad) * Decimal("100"),
                relation_type="billing",
                status="active",
            )
        )
        database.session.commit()


def _entregar(entorno, orden_id: str, linea_id: str, item_code: str, cantidad: str) -> None:
    with entorno.app.app_context():
        entrega = DeliveryNote(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            sales_order_id=orden_id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(entrega)
        database.session.flush()
        linea = DeliveryNoteItem(
            delivery_note_id=entrega.id,
            item_code=item_code,
            item_name=item_code,
            qty=Decimal(cantidad),
            uom="UND",
            qty_in_base_uom=Decimal(cantidad),
            rate=Decimal("100"),
            amount=Decimal(cantidad) * Decimal("100"),
        )
        database.session.add(linea)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="sales_order",
                source_id=orden_id,
                source_item_id=linea_id,
                target_type="delivery_note",
                target_id=entrega.id,
                target_item_id=linea.id,
                qty=Decimal(cantidad),
                qty_in_base_uom=Decimal(cantidad),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal(cantidad) * Decimal("100"),
                relation_type="delivery",
                status="active",
            )
        )
        database.session.commit()


def _estado(entorno, orden_id: str):
    with entorno.app.app_context():
        orden = database.session.get(SalesOrder, orden_id)
        return calculate_document_status("sales_order", orden)


def test_orden_de_servicio_facturada_no_pide_entrega(venta_servicio):
    """Una línea de servicio facturada cierra la orden sin nota de entrega."""
    orden_id, lineas = _crear_orden(venta_servicio, [(SERVICIO, "3")])
    _facturar(venta_servicio, orden_id, lineas[SERVICIO], SERVICIO, "3")

    assert _estado(venta_servicio, orden_id).code == "completed"


def test_orden_de_servicio_sin_factura_queda_pendiente_de_facturar(venta_servicio):
    """Sin factura, la orden de servicio no se presenta como pendiente de entrega."""
    orden_id, _lineas = _crear_orden(venta_servicio, [(SERVICIO, "3")])

    assert _estado(venta_servicio, orden_id).code == "pending_billing"


def test_orden_de_servicio_parcial_queda_parcialmente_facturada(venta_servicio):
    """Una factura parcial de servicio conserva el estado de facturación parcial."""
    orden_id, lineas = _crear_orden(venta_servicio, [(SERVICIO, "3")])
    _facturar(venta_servicio, orden_id, lineas[SERVICIO], SERVICIO, "2")

    assert _estado(venta_servicio, orden_id).code == "partially_billed"


def test_orden_con_inventario_sigue_pendiente_de_entrega(venta_servicio):
    """Una línea de inventario conserva el control de entrega física."""
    orden_id, _lineas = _crear_orden(venta_servicio, [("ART01", "3")])

    assert _estado(venta_servicio, orden_id).code == "pending_delivery"


def test_orden_mixta_inventario_entregado_servicio_facturado_pendiente_facturar_stock(venta_servicio):
    """Inventario entregado y servicio facturado: falta facturar inventario."""
    orden_id, lineas = _crear_orden(venta_servicio, [("ART01", "5"), (SERVICIO, "5")])
    _entregar(venta_servicio, orden_id, lineas["ART01"], "ART01", "5")
    _facturar(venta_servicio, orden_id, lineas[SERVICIO], SERVICIO, "5")

    assert _estado(venta_servicio, orden_id).code == "partially_billed"


def test_orden_mixta_stock_completo_servicio_pendiente_facturar(venta_servicio):
    """#1592 QA: stock completo pero servicio sin factura no debe completarse."""
    orden_id, lineas = _crear_orden(venta_servicio, [("ART01", "5"), (SERVICIO, "5")])
    _entregar(venta_servicio, orden_id, lineas["ART01"], "ART01", "5")

    assert _estado(venta_servicio, orden_id).code == "pending_billing"


def test_orden_mixta_con_inventario_parcial_sigue_parcial(venta_servicio):
    """El servicio facturado no completa una entrega de inventario parcial."""
    orden_id, lineas = _crear_orden(venta_servicio, [("ART01", "5"), (SERVICIO, "5")])
    _entregar(venta_servicio, orden_id, lineas["ART01"], "ART01", "2")
    _facturar(venta_servicio, orden_id, lineas[SERVICIO], SERVICIO, "5")

    assert _estado(venta_servicio, orden_id).code == "partially_delivered"
