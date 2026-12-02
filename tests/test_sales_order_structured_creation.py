# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Pruebas de creación estructurada de órdenes de venta para integraciones."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    CompanyParty,
    ItemPrice,
    Party,
    PriceList,
    SalesOrder,
    SalesOrderItem,
    database,
)
from cacao_accounting.ventas.services import create_sales_order_from_lines

FECHA = date(2026, 5, 15)


def _sembrar_precio(entorno) -> str:
    """Crea una lista de venta por defecto y la vincula al cliente de la prueba."""
    with entorno.app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        lista = PriceList(
            name=f"Lista {uuid4().hex[:8]}",
            company="cacao",
            currency="NIO",
            is_selling=True,
            is_buying=False,
            is_default=True,
            is_active=True,
        )
        database.session.add(lista)
        database.session.flush()
        database.session.add(
            ItemPrice(
                item_code="ART01",
                price_list_id=lista.id,
                uom="UND",
                price=Decimal("100"),
            )
        )
        vinculo = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=cliente.id)
        ).scalar_one()
        vinculo.default_price_list_id = lista.id
        database.session.commit()
        return cliente.id


def test_crea_orden_desde_lineas_con_precio_y_descuento(entorno_contable_aislado) -> None:
    """La orden estructurada reutiliza precios, descuentos y conversión de UOM."""
    customer_id = _sembrar_precio(entorno_contable_aislado)
    with entorno_contable_aislado.app.app_context():
        orden = create_sales_order_from_lines(
            company="cacao",
            customer_id=customer_id,
            posting_date=FECHA,
            transaction_currency="NIO",
            remarks="Pedido EverShop",
            lines=[
                {
                    "item_code": "ART01",
                    "qty": Decimal("2"),
                    "uom": "UND",
                    "warehouse": "BOD01",
                    "discount_percentage": Decimal("10"),
                    "description": "Línea externa",
                }
            ],
        )
        order_id = orden.id
        database.session.commit()

        guardada = database.session.get(SalesOrder, order_id)
        linea = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=order_id)).scalar_one()
        assert guardada is not None
        assert guardada.total == Decimal("180.0000")
        assert guardada.remarks == "Pedido EverShop"
        assert linea.rate == Decimal("100.0000")
        assert linea.amount == Decimal("180.0000")
        assert linea.discount_percentage == Decimal("10.0000")
        assert linea.discount_amount == Decimal("20.0000")
        assert linea.warehouse == "BOD01"
        assert linea.qty_in_base_uom == Decimal("2.000000000")


def test_rechaza_precio_manual_sin_coincidencia_de_catalogo(entorno_contable_aislado) -> None:
    """Una integración no puede introducir un precio distinto al catálogo vigente."""
    customer_id = _sembrar_precio(entorno_contable_aislado)
    with entorno_contable_aislado.app.app_context():
        with pytest.raises(ValueError, match="no coincide"):
            create_sales_order_from_lines(
                company="cacao",
                customer_id=customer_id,
                posting_date=FECHA,
                transaction_currency="NIO",
                lines=[{"item_code": "ART01", "qty": Decimal("1"), "rate": Decimal("99")}],
            )
        assert database.session.execute(database.select(SalesOrder)).first() is None


def test_rechaza_lineas_invalidas_y_articulos_repetidos(entorno_contable_aislado) -> None:
    """El servicio exige líneas, cantidades positivas y un SKU único por orden."""
    customer_id = _sembrar_precio(entorno_contable_aislado)
    with entorno_contable_aislado.app.app_context():
        base = {
            "company": "cacao",
            "customer_id": customer_id,
            "posting_date": FECHA,
            "transaction_currency": "NIO",
        }
        with pytest.raises(ValueError, match="al menos una línea"):
            create_sales_order_from_lines(**base, lines=[])
        with pytest.raises(ValueError, match="mayor a cero"):
            create_sales_order_from_lines(**base, lines=[{"item_code": "ART01", "qty": Decimal("0")}])
        with pytest.raises(ValueError, match="no puede repetirse"):
            create_sales_order_from_lines(
                **base,
                lines=[
                    {"item_code": "ART01", "qty": Decimal("1")},
                    {"item_code": "ART01", "qty": Decimal("1")},
                ],
            )
        with pytest.raises(ValueError, match="excede"):
            create_sales_order_from_lines(
                **base,
                lines=[
                    {
                        "item_code": "ART01",
                        "qty": Decimal("1"),
                        "discount_amount": Decimal("101"),
                    }
                ],
            )


def test_rechaza_bodega_ajena_y_fecha_ausente(entorno_contable_aislado) -> None:
    """La creación estructurada conserva el aislamiento por compañía y fechas."""
    customer_id = _sembrar_precio(entorno_contable_aislado)
    with entorno_contable_aislado.app.app_context():
        with pytest.raises(ValueError, match="fecha"):
            create_sales_order_from_lines(
                company="cacao",
                customer_id=customer_id,
                posting_date=None,
                transaction_currency="NIO",
                lines=[{"item_code": "ART01", "qty": Decimal("1")}],
            )
        with pytest.raises(Exception, match="bodega"):
            create_sales_order_from_lines(
                company="cacao",
                customer_id=customer_id,
                posting_date=FECHA,
                transaction_currency="NIO",
                lines=[{"item_code": "ART01", "qty": Decimal("1"), "warehouse": "BOD-AJENA"}],
            )
