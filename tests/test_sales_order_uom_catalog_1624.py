# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1624: el catálogo de la orden conserva la UOM comercial validada."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import Item, ItemUOMConversion, Party, SalesOrder, SalesOrderItem, UOM, database
from cacao_accounting.ventas.routes import _item_catalog_for_transaction_form
from cacao_accounting.ventas.services import _save_sales_order_items


def test_catalogo_y_persistencia_conservan_uom_comercial(app, entorno_contable, monkeypatch):
    """La orden guarda 2 cajas como 2 cajas y 24 unidades base, no 2 unidades."""
    del entorno_contable
    from cacao_accounting.ventas import services as ventas_services

    monkeypatch.setattr(ventas_services, "is_sales_price_editor", lambda _user_id: True)
    sufijo = uuid4().hex[:6].upper()
    comercial = f"BX{sufijo}"
    with app.app_context():
        base = "UND"
        database.session.add(UOM(code=comercial, name="Caja temporal"))
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        item.is_sale_item = True
        item.is_active = True
        database.session.add(
            ItemUOMConversion(
                item_code=item.code,
                from_uom=comercial,
                to_uom=base,
                conversion_factor=Decimal("12"),
            )
        )
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        orden = SalesOrder(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_no=f"SO-UOM-{sufijo}",
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(orden)
        database.session.flush()
        orden_id = orden.id
        database.session.commit()

        choice = next(choice for choice in _item_catalog_for_transaction_form() if choice["code"] == "ART01")
        assert comercial in choice["allowed_uoms"]
        assert choice["uom_factors"][comercial] == "12.000000000"
        assert Decimal("2") * Decimal(choice["uom_factors"][comercial]) == Decimal("24")

        with app.test_request_context(
            "/sales/sales-order/new",
            method="POST",
            data={
                "item_code_0": "ART01",
                "item_name_0": "Articulo Comercial",
                "qty_0": "2",
                "uom_0": comercial,
                "rate_0": "5",
            },
        ):
            _save_sales_order_items(orden_id)

        linea = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=orden_id)).scalar_one()
        assert linea.qty == Decimal("2")
        assert linea.uom == comercial
        assert linea.qty_in_base_uom == Decimal("24")
        database.session.rollback()
