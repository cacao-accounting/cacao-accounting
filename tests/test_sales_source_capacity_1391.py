# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1391: aprobar dos destinos O2C no puede exceder la capacidad del origen."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import pytest

from cacao_accounting.database import (
    DocumentRelation,
    SalesOrder,
    SalesOrderItem,
    SalesQuotation,
    SalesQuotationItem,
    SalesRequest,
    SalesRequestItem,
    database,
)
from cacao_accounting.ventas.services import (
    _validate_sales_order_source_capacities,
    _validate_sales_source_capacity,
)


def test_segunda_cotizacion_no_excede_la_solicitud_aprobada(entorno_contable):
    """La primera cotización consume la solicitud; la segunda ya no puede aprobarse."""
    with entorno_contable.app.app_context():
        request = SalesRequest(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            customer_name="Cliente 1391",
        )
        database.session.add(request)
        database.session.flush()
        request_item = SalesRequestItem(
            sales_request_id=request.id,
            item_code="ART01",
            item_name="Artículo 1391",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.add(request_item)
        first = SalesQuotation(company="cacao", posting_date=date(2026, 5, 15), docstatus=0, customer_name="Cliente 1391")
        second = SalesQuotation(company="cacao", posting_date=date(2026, 5, 15), docstatus=0, customer_name="Cliente 1391")
        database.session.add_all([first, second])
        database.session.flush()
        first_item = SalesQuotationItem(
            sales_quotation_id=first.id,
            item_code="ART01",
            item_name="Artículo 1391",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        second_item = SalesQuotationItem(
            sales_quotation_id=second.id,
            item_code="ART01",
            item_name="Artículo 1391",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.add_all([first_item, second_item])
        database.session.flush()
        for quotation_id, item_id in ((first.id, first_item.id), (second.id, second_item.id)):
            database.session.add(
                DocumentRelation(
                    company="cacao",
                    source_type="sales_request",
                    source_id=request.id,
                    source_item_id=request_item.id,
                    target_type="sales_quotation",
                    target_id=quotation_id,
                    target_item_id=item_id,
                    qty=Decimal("10"),
                    qty_in_base_uom=Decimal("10"),
                    uom="UND",
                    rate=Decimal("10"),
                    amount=Decimal("100"),
                    relation_type="quotation",
                    revision=1,
                    status="active",
                )
            )
        database.session.commit()

        _validate_sales_source_capacity(first, "sales_request", request.id, [first_item])

        first.docstatus = 1
        database.session.commit()
        with pytest.raises(ValueError, match="excede la capacidad"):
            _validate_sales_source_capacity(second, "sales_request", request.id, [second_item])


def test_segunda_orden_desde_solicitud_no_excede_la_capacidad(entorno_contable):
    """La orden creada sin cotización también revalida su solicitud de origen."""
    with entorno_contable.app.app_context():
        request = SalesRequest(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            customer_name="Cliente 1391 orden",
        )
        database.session.add(request)
        database.session.flush()
        request_item = SalesRequestItem(
            sales_request_id=request.id,
            item_code="ART01",
            item_name="Servicio 1391",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.add(request_item)
        first = SalesOrder(company="cacao", posting_date=date(2026, 5, 15), docstatus=0, customer_name="Cliente 1391")
        second = SalesOrder(company="cacao", posting_date=date(2026, 5, 15), docstatus=0, customer_name="Cliente 1391")
        database.session.add_all([first, second])
        database.session.flush()
        first_item = SalesOrderItem(
            sales_order_id=first.id,
            item_code="ART01",
            item_name="Servicio 1391",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        second_item = SalesOrderItem(
            sales_order_id=second.id,
            item_code="ART01",
            item_name="Servicio 1391",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.add_all([first_item, second_item])
        database.session.flush()
        for order_id, item_id in ((first.id, first_item.id), (second.id, second_item.id)):
            database.session.add(
                DocumentRelation(
                    company="cacao",
                    source_type="sales_request",
                    source_id=request.id,
                    source_item_id=request_item.id,
                    target_type="sales_order",
                    target_id=order_id,
                    target_item_id=item_id,
                    qty=Decimal("10"),
                    qty_in_base_uom=Decimal("10"),
                    uom="UND",
                    rate=Decimal("10"),
                    amount=Decimal("100"),
                    relation_type="order",
                    revision=1,
                    status="active",
                )
            )
        database.session.commit()

        _validate_sales_order_source_capacities(first, [first_item])
        first.docstatus = 1
        database.session.commit()

        with pytest.raises(ValueError, match="excede la capacidad"):
            _validate_sales_order_source_capacities(second, [second_item])
