# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1621: el estado de la solicitud suma el avance de sus destinos."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    SalesOrder,
    SalesQuotation,
    SalesQuotationItem,
    SalesRequest,
    SalesRequestItem,
    database,
)
from cacao_accounting.document_flow import create_document_relation
from cacao_accounting.document_flow.service import create_target_document
from cacao_accounting.document_flow.status import calculate_document_status

FECHA = date(2026, 5, 15)


def _crear_solicitud(app, cantidades: tuple[str, ...] = ("50",)) -> tuple[str, list[str]]:
    """Crea una solicitud aprobada con una línea por cantidad indicada."""
    sufijo = uuid4().hex[:6]
    with app.app_context():
        solicitud = SalesRequest(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            status="open",
            customer_name="Cliente 1621",
            document_no=f"SR-1621-{sufijo}",
        )
        database.session.add(solicitud)
        database.session.flush()
        lineas = []
        for cantidad in cantidades:
            linea = SalesRequestItem(
                sales_request_id=solicitud.id,
                item_code="ART01",
                item_name="Artículo de prueba",
                qty=Decimal(cantidad),
                uom="UND",
                qty_in_base_uom=Decimal(cantidad),
                rate=Decimal("10"),
                amount=Decimal(cantidad) * Decimal("10"),
            )
            database.session.add(linea)
            lineas.append(linea)
        database.session.commit()
        return solicitud.id, [linea.id for linea in lineas]


def _limpiar_solicitud(app, solicitud_id: str, linea_ids: list[str]) -> None:
    """Elimina las líneas y la solicitud de prueba."""
    with app.app_context():
        database.session.execute(database.delete(SalesRequestItem).where(SalesRequestItem.sales_request_id == solicitud_id))
        database.session.execute(database.delete(SalesRequest).where(SalesRequest.id == solicitud_id))
        database.session.commit()


def _crear_relacion_cotizacion(
    solicitud_id: str,
    linea_id: str,
    cantidad: str,
) -> tuple[str, str]:
    """Crea una cotización aprobada y su relación parcial con la solicitud."""
    sufijo = uuid4().hex[:6]
    cotizacion = SalesQuotation(
        company="cacao",
        posting_date=FECHA,
        docstatus=1,
        document_no=f"SQ-1621-{sufijo}",
    )
    database.session.add(cotizacion)
    database.session.flush()
    linea = SalesQuotationItem(
        sales_quotation_id=cotizacion.id,
        item_code="ART01",
        item_name="Artículo de prueba",
        qty=Decimal(cantidad),
        qty_in_base_uom=Decimal(cantidad),
        uom="UND",
        rate=Decimal("10"),
        amount=Decimal(cantidad) * Decimal("10"),
    )
    database.session.add(linea)
    database.session.flush()
    create_document_relation(
        source_type="sales_request",
        source_id=solicitud_id,
        source_item_id=linea_id,
        target_type="sales_quotation",
        target_id=cotizacion.id,
        target_item_id=linea.id,
        qty=Decimal(cantidad),
        uom="UND",
        rate=Decimal("10"),
        amount=Decimal(cantidad) * Decimal("10"),
    )
    return cotizacion.id, linea.id


def _crear_orden_directa(solicitud_id: str, linea_id: str, cantidad: str) -> dict:
    """Convierte una línea de la solicitud en una orden directa."""
    return create_target_document(
        {
            "target_document_type": "sales_order",
            "company": "cacao",
            "posting_date": FECHA.isoformat(),
            "lines": [
                {
                    "source_document_type": "sales_request",
                    "source_document_id": solicitud_id,
                    "source_row_id": linea_id,
                    "qty": cantidad,
                }
            ],
        },
        commit=False,
    )


def test_conversion_parcial_directa_no_marca_completada(app, entorno_contable):
    """Una orden directa por menos cantidad deja la solicitud abierta."""
    del entorno_contable
    solicitud_id, lineas = _crear_solicitud(app)
    try:
        with app.app_context():
            _crear_orden_directa(solicitud_id, lineas[0], "20")
            estado = calculate_document_status("sales_request", database.session.get(SalesRequest, solicitud_id))
            assert estado.code == "open"
            database.session.rollback()
    finally:
        _limpiar_solicitud(app, solicitud_id, lineas)


def test_cotizacion_parcial_mas_orden_directa_completan(app, entorno_contable):
    """El consumo de cotización y orden directa se suma para cerrar la solicitud."""
    del entorno_contable
    solicitud_id, lineas = _crear_solicitud(app)
    try:
        with app.app_context():
            _crear_relacion_cotizacion(solicitud_id, lineas[0], "20")
            _crear_orden_directa(solicitud_id, lineas[0], "30")
            estado = calculate_document_status("sales_request", database.session.get(SalesRequest, solicitud_id))
            assert estado.code == "completed"
            database.session.rollback()
    finally:
        _limpiar_solicitud(app, solicitud_id, lineas)


def test_orden_cancelada_no_consume_la_solicitud(app, entorno_contable):
    """Al cancelar el destino, su consumo deja de contar."""
    del entorno_contable
    solicitud_id, lineas = _crear_solicitud(app)
    try:
        with app.app_context():
            _crear_relacion_cotizacion(solicitud_id, lineas[0], "20")
            resultado = _crear_orden_directa(solicitud_id, lineas[0], "30")
            orden = database.session.get(SalesOrder, resultado["target_id"])
            assert orden is not None
            orden.docstatus = 2
            database.session.flush()
            estado = calculate_document_status("sales_request", database.session.get(SalesRequest, solicitud_id))
            assert estado.code == "open"
            database.session.rollback()
    finally:
        _limpiar_solicitud(app, solicitud_id, lineas)


def test_destinos_por_lineas_distintas_completan(app, entorno_contable):
    """Una línea consumida por cotización y otra por orden también completan."""
    del entorno_contable
    solicitud_id, lineas = _crear_solicitud(app, cantidades=("50", "50"))
    try:
        with app.app_context():
            _crear_relacion_cotizacion(solicitud_id, lineas[0], "50")
            _crear_orden_directa(solicitud_id, lineas[1], "50")
            estado = calculate_document_status("sales_request", database.session.get(SalesRequest, solicitud_id))
            assert estado.code == "completed"
            database.session.rollback()
    finally:
        _limpiar_solicitud(app, solicitud_id, lineas)
