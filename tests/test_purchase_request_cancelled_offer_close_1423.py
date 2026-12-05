# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1423: una oferta cancelada no acredita la cobertura de una línea de solicitud."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.compras.purchase_request_comparison_service import (
    purchase_request_comparison_covered_item_ids,
    purchase_request_is_ready_to_close,
    purchase_request_line_closure_reasons,
)
from cacao_accounting.document_flow.service import refresh_source_caches_for_target, revert_relations_for_target
from cacao_accounting.database import (
    DocumentRelation,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseRequest,
    PurchaseRequestComparison,
    PurchaseRequestComparisonLine,
    PurchaseRequestItem,
    SupplierQuotation,
    database,
)

FECHA = date(2026, 5, 15)


@pytest.fixture
def solicitud(entorno_contable_aislado):
    """Solicitud aprobada con una línea y comparativo con oferta cancelada."""
    app = entorno_contable_aislado.app
    with app.app_context():
        request = PurchaseRequest(company="cacao", posting_date=FECHA, docstatus=1, status="open")
        database.session.add(request)
        database.session.flush()
        line = PurchaseRequestItem(
            purchase_request_id=request.id,
            item_code="ART01",
            item_name="Artículo",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        offer = SupplierQuotation(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no="SC-CANCELADA-1423",
            supplier_name="Proveedor",
            transaction_currency="NIO",
        )
        comparison = PurchaseRequestComparison(
            company="cacao",
            purchase_request_id=request.id,
            document_no="CMP-1423",
            posting_date=FECHA,
            status="finalized",
        )
        database.session.add_all([line, offer, comparison])
        database.session.flush()
        database.session.add(
            PurchaseRequestComparisonLine(
                comparison_id=comparison.id,
                purchase_request_item_id=line.id,
                selected_supplier_quotation_id=offer.id,
            )
        )
        database.session.commit()
        offer_id = offer.id
        # Reproduce la cancelación real de la oferta: revierte relaciones y
        # refresca cachés de origen antes de anular el comprobante.
        revert_relations_for_target("supplier_quotation", offer_id)
        refresh_source_caches_for_target("supplier_quotation", offer_id)
        database.session.get(SupplierQuotation, offer_id).docstatus = 2
        database.session.commit()
        yield app, request, line.id


def _agregar_orden_que_cubre(request_id: str, line_id: str) -> None:
    """Crea una orden aprobada que consume toda la cantidad de la línea."""
    order = PurchaseOrder(company="cacao", posting_date=FECHA, docstatus=1, status="open")
    database.session.add(order)
    database.session.flush()
    order_line = PurchaseOrderItem(
        purchase_order_id=order.id,
        item_code="ART01",
        item_name="Artículo",
        qty=Decimal("10"),
        qty_in_base_uom=Decimal("10"),
        uom="UND",
        rate=Decimal("10"),
        amount=Decimal("100"),
    )
    database.session.add(order_line)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type="purchase_request",
            source_id=request_id,
            source_item_id=line_id,
            target_type="purchase_order",
            target_id=order.id,
            target_item_id=order_line.id,
            company="cacao",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
            relation_type="order",
            status="active",
        )
    )
    database.session.commit()


def test_oferta_cancelada_no_cierra_la_solicitud(solicitud):
    """Sin orden vigente, la oferta anulada no puede cerrar la línea."""
    app, request, _line_id = solicitud
    with app.app_context():
        assert purchase_request_comparison_covered_item_ids(request) == set()
        assert purchase_request_line_closure_reasons(request) == {}
        assert purchase_request_is_ready_to_close(request) is False


def test_oferta_cancelada_no_es_el_motivo_de_cierre(solicitud):
    """Con una orden que cubre, el cierre se acredita a la orden, no al comparativo anulado."""
    app, request, line_id = solicitud
    with app.app_context():
        _agregar_orden_que_cubre(request.id, line_id)
        request = database.session.get(PurchaseRequest, request.id)

        assert purchase_request_is_ready_to_close(request) is True
        reason = purchase_request_line_closure_reasons(request)[line_id]
        assert reason.startswith("Orden de Compra directa")
        assert "Comparativo" not in reason
