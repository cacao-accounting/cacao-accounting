# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1599: el dashboard no cuenta órdenes completadas como abiertas."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from cacao_accounting.api.dashboard import get_purchases_data
from cacao_accounting.database import (
    DocumentRelation,
    Item,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    database,
)
from cacao_accounting.document_flow.status import calculate_document_status


def _crear_orden(entorno, cantidad: str, *, recibida: bool) -> str:
    """Crea una orden aprobada y, opcionalmente, su recepción completa."""
    with entorno.app.app_context():
        orden = PurchaseOrder(company="cacao", posting_date=date(2026, 5, 15), docstatus=1, status="open")
        database.session.add(orden)
        database.session.flush()
        linea = PurchaseOrderItem(
            purchase_order_id=orden.id,
            item_code="ART01",
            item_name="Articulo Comercial",
            qty=Decimal(cantidad),
            uom="UND",
            qty_in_base_uom=Decimal(cantidad),
            rate=Decimal("10"),
            amount=Decimal(cantidad) * Decimal("10"),
        )
        database.session.add(linea)
        database.session.flush()
        if recibida:
            recepcion = PurchaseReceipt(company="cacao", posting_date=date(2026, 5, 16), docstatus=1)
            database.session.add(recepcion)
            database.session.flush()
            linea_recepcion = PurchaseReceiptItem(
                purchase_receipt_id=recepcion.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=Decimal(cantidad),
                uom="UND",
                qty_in_base_uom=Decimal(cantidad),
                rate=Decimal("10"),
                amount=Decimal(cantidad) * Decimal("10"),
            )
            database.session.add(linea_recepcion)
            database.session.flush()
            database.session.add(
                DocumentRelation(
                    company="cacao",
                    source_type="purchase_order",
                    source_id=orden.id,
                    source_item_id=linea.id,
                    target_type="purchase_receipt",
                    target_id=recepcion.id,
                    target_item_id=linea_recepcion.id,
                    qty=Decimal(cantidad),
                    qty_in_base_uom=Decimal(cantidad),
                    uom="UND",
                    rate=Decimal("10"),
                    amount=Decimal(cantidad) * Decimal("10"),
                    relation_type="receives",
                    status="active",
                )
            )
            factura = PurchaseInvoice(
                company="cacao",
                posting_date=date(2026, 5, 17),
                docstatus=1,
                document_type="purchase_invoice",
                grand_total=Decimal(cantidad) * Decimal("10"),
            )
            database.session.add(factura)
            database.session.flush()
            linea_factura = PurchaseInvoiceItem(
                purchase_invoice_id=factura.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=Decimal(cantidad),
                qty_in_base_uom=Decimal(cantidad),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal(cantidad) * Decimal("10"),
            )
            database.session.add(linea_factura)
            database.session.flush()
            database.session.add(
                DocumentRelation(
                    company="cacao",
                    source_type="purchase_order",
                    source_id=orden.id,
                    source_item_id=linea.id,
                    target_type="purchase_invoice",
                    target_id=factura.id,
                    target_item_id=linea_factura.id,
                    qty=Decimal(cantidad),
                    qty_in_base_uom=Decimal(cantidad),
                    uom="UND",
                    rate=Decimal("10"),
                    amount=Decimal(cantidad) * Decimal("10"),
                    relation_type="bills",
                    status="active",
                )
            )
        database.session.commit()
        return orden.id


def test_orden_con_flujo_completado_no_cuenta_como_abierta(entorno_contable_aislado):
    """Una orden recibida por completo deja de sumar en el KPI de abiertas."""
    entorno = entorno_contable_aislado
    completada = _crear_orden(entorno, "10", recibida=True)
    _crear_orden(entorno, "5", recibida=False)

    with entorno.app.app_context():
        orden = database.session.get(PurchaseOrder, completada)
        assert calculate_document_status("purchase_order", orden).code == "completed"

        payload = get_purchases_data("cacao", "NIO", None, None)

    assert payload["kpis"]["open_orders"]["value"] == 1


def _crear_orden_con_cantidades(
    entorno,
    cantidad: str,
    *,
    recibida: str,
    facturada: str,
) -> str:
    """Crea una orden con los acumulados operativos de sus líneas."""
    with entorno.app.app_context():
        orden = PurchaseOrder(company="cacao", posting_date=date(2026, 5, 15), docstatus=1, status="open")
        database.session.add(orden)
        database.session.flush()
        database.session.add(
            PurchaseOrderItem(
                purchase_order_id=orden.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=Decimal(cantidad),
                uom="UND",
                qty_in_base_uom=Decimal(cantidad),
                rate=Decimal("10"),
                amount=Decimal(cantidad) * Decimal("10"),
                received_qty=Decimal(recibida),
                billed_qty=Decimal(facturada),
            )
        )
        database.session.commit()
        return orden.id


def test_orden_recibida_y_facturada_por_linea_no_cuenta_como_abierta(entorno_contable_aislado):
    """El estado operativo por línea cierra la orden aunque falte la relación."""
    entorno = entorno_contable_aislado
    _crear_orden_con_cantidades(entorno, "10", recibida="10", facturada="10")
    _crear_orden_con_cantidades(entorno, "5", recibida="0", facturada="0")

    with entorno.app.app_context():
        payload = get_purchases_data("cacao", "NIO", None, None)

    assert payload["kpis"]["open_orders"]["value"] == 1


def test_orden_recibida_sin_facturar_sigue_abierta(entorno_contable_aislado):
    """Recibir todo no cierra la orden si aún falta facturar."""
    entorno = entorno_contable_aislado
    _crear_orden_con_cantidades(entorno, "10", recibida="10", facturada="0")

    with entorno.app.app_context():
        payload = get_purchases_data("cacao", "NIO", None, None)

    assert payload["kpis"]["open_orders"]["value"] == 1


def test_orden_con_recepcion_parcial_sigue_abierta(entorno_contable_aislado):
    """Una recepción parcial mantiene la orden en el KPI de abiertas."""
    entorno = entorno_contable_aislado
    _crear_orden_con_cantidades(entorno, "10", recibida="4", facturada="10")

    with entorno.app.app_context():
        payload = get_purchases_data("cacao", "NIO", None, None)

    assert payload["kpis"]["open_orders"]["value"] == 1


def test_orden_mixta_recibida_con_servicio_sin_facturar_sigue_abierta(entorno_contable_aislado):
    """#1559 QA: completar inventario no oculta el servicio pendiente de facturar."""
    entorno = entorno_contable_aislado
    with entorno.app.app_context():
        database.session.add(
            Item(
                code="SRV-1559",
                name="Servicio pendiente",
                item_type="service",
                is_stock_item=False,
                default_uom="UND",
            )
        )
        orden = PurchaseOrder(company="cacao", posting_date=date(2026, 5, 15), docstatus=1, status="open")
        database.session.add(orden)
        database.session.flush()
        linea_stock = PurchaseOrderItem(
            purchase_order_id=orden.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("50"),
            received_qty=Decimal("5"),
            billed_qty=Decimal("5"),
        )
        linea_servicio = PurchaseOrderItem(
            purchase_order_id=orden.id,
            item_code="SRV-1559",
            item_name="Servicio",
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("50"),
            received_qty=Decimal("0"),
            billed_qty=Decimal("0"),
        )
        database.session.add_all([linea_stock, linea_servicio])
        database.session.flush()
        recepcion = PurchaseReceipt(company="cacao", posting_date=date(2026, 5, 16), docstatus=1)
        database.session.add(recepcion)
        database.session.flush()
        linea_recepcion = PurchaseReceiptItem(
            purchase_receipt_id=recepcion.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("50"),
        )
        database.session.add(linea_recepcion)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="purchase_order",
                source_id=orden.id,
                source_item_id=linea_stock.id,
                target_type="purchase_receipt",
                target_id=recepcion.id,
                target_item_id=linea_recepcion.id,
                qty=Decimal("5"),
                qty_in_base_uom=Decimal("5"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("50"),
                relation_type="receives",
                status="active",
            )
        )
        database.session.commit()

        assert calculate_document_status("purchase_order", orden).code == "pending_billing"
        payload = get_purchases_data("cacao", "NIO", None, None)

    assert payload["kpis"]["open_orders"]["value"] == 1
