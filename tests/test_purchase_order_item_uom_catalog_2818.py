# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2818: los formularios de compra exponen las UOM convertidas del artículo.

El catálogo de artículos de las grillas de transacción debe incluir cada UOM
con conversión configurada; si el formulario arma su propia lista con solo la
UOM base, la unidad comercial (por ejemplo CAJA) nunca se ofrece. Cubre alta y
edición de orden de compra, solicitud de cotización y cotización de proveedor.
"""

from __future__ import annotations

import html
import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    Item,
    ItemUOMConversion,
    PurchaseOrder,
    PurchaseQuotation,
    SupplierQuotation,
    UOM,
    database,
)


def _transaction_config(html_body: str) -> dict:
    """Extrae el JSON de ``transactionForm`` renderizado en la página."""
    body = html.unescape(html_body)
    marker = "transactionForm("
    start = body.index(marker) + len(marker)
    depth = 0
    for index in range(start, len(body)):
        char = body[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return json.loads(body[start : index + 1])
    raise AssertionError("No se encontró la configuración del formulario")


@pytest.fixture
def escenario_uom_comercial(app, entorno_contable):
    """Artículo con conversión CAJA = 12 UND y borradores de los documentos del flujo."""
    del entorno_contable
    suffix = uuid4().hex[:6]
    item_code = f"IT{suffix}"
    crea_caja = False
    with app.app_context():
        if database.session.get(UOM, "CAJA") is None:
            database.session.add(UOM(code="CAJA", name="Caja", is_active=True))
            crea_caja = True
            database.session.flush()
        database.session.add(
            Item(code=item_code, name="Articulo UOM", item_type="goods", is_stock_item=True, default_uom="UND")
        )
        database.session.add(
            ItemUOMConversion(item_code=item_code, from_uom="CAJA", to_uom="UND", conversion_factor=Decimal("12"))
        )
        orden = PurchaseOrder(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            transaction_currency="NIO",
            base_currency="NIO",
        )
        solicitud = PurchaseQuotation(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            transaction_currency="NIO",
            base_currency="NIO",
        )
        cotizacion = SupplierQuotation(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add_all([orden, solicitud, cotizacion])
        database.session.commit()
        ids = {
            "item_code": item_code,
            "orden": orden.id,
            "solicitud": solicitud.id,
            "cotizacion": cotizacion.id,
        }
    yield ids
    with app.app_context():
        database.session.execute(database.delete(PurchaseOrder).where(PurchaseOrder.id == ids["orden"]))
        database.session.execute(database.delete(PurchaseQuotation).where(PurchaseQuotation.id == ids["solicitud"]))
        database.session.execute(database.delete(SupplierQuotation).where(SupplierQuotation.id == ids["cotizacion"]))
        database.session.execute(database.delete(ItemUOMConversion).where(ItemUOMConversion.item_code == item_code))
        database.session.execute(database.delete(Item).where(Item.code == item_code))
        if crea_caja:
            database.session.execute(database.delete(UOM).where(UOM.code == "CAJA"))
        database.session.commit()


@pytest.mark.parametrize(
    "endpoint",
    [
        "/buying/purchase-order/new",
        "/buying/purchase-order/{orden}/edit",
        "/buying/request-for-quotation/new",
        "/buying/supplier-quotation/new",
        "/buying/supplier-quotation/{cotizacion}/edit",
    ],
)
def test_formularios_de_compra_ofrecen_las_uom_convertidas(
    app, entorno_contable, authenticated_client, escenario_uom_comercial, endpoint
):
    """Alta/edición de OC, solicitud de cotización y cotización de proveedor exponen UND y CAJA."""
    del entorno_contable
    ids = escenario_uom_comercial
    url = endpoint.format(**ids)
    response = authenticated_client("admin").get(url)

    assert response.status_code == 200
    config = _transaction_config(response.get_data(as_text=True))
    item = next(row for row in config["items"] if row["code"] == ids["item_code"])
    assert item["uom"] == "UND"
    assert item["allowed_uoms"] == ["UND", "CAJA"]
    assert set(item["uom_factors"]) == {"UND", "CAJA"}
    assert Decimal(item["uom_factors"]["UND"]) == Decimal("1")
    assert Decimal(item["uom_factors"]["CAJA"]) == Decimal("12")
    assert any(uom["code"] == "CAJA" for uom in config["uoms"])
