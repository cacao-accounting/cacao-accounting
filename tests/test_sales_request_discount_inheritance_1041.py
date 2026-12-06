# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1041: el descuento del pedido de venta se hereda al documento derivado."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import SalesRequest, SalesRequestItem, database
from cacao_accounting.ventas.services import _source_line_discount


def test_cotizacion_hereda_descuento_del_pedido(entorno_contable):
    """Una línea de pedido con 15% no cae al descuento del formulario."""
    app = entorno_contable.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        pedido = SalesRequest(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            status="open",
            customer_name="Cliente 1041",
            document_no=f"SR-1041-{suffix}",
        )
        database.session.add(pedido)
        database.session.flush()
        linea = SalesRequestItem(
            sales_request_id=pedido.id,
            item_code="ART01",
            item_name="Artículo 1041",
            qty=Decimal("1"),
            uom="UND",
            qty_in_base_uom=Decimal("1"),
            rate=Decimal("100"),
            amount=Decimal("85"),
            discount_percentage=Decimal("15"),
            discount_amount=Decimal("15"),
        )
        database.session.add(linea)
        database.session.commit()
        pedido_id, linea_id = pedido.id, linea.id

        with app.test_request_context(
            "/",
            method="POST",
            data={
                "source_type_0": "sales_request",
                "source_id_0": pedido_id,
                "source_item_id_0": linea_id,
                "discount_percentage_0": "0",
                "discount_amount_0": "0",
            },
        ):
            resultado = _source_line_discount(0, Decimal("100"), "NIO")

    assert resultado == (Decimal("15"), Decimal("15.0000"), Decimal("85.0000"))
