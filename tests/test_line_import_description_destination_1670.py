# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1670: la descripción importada solo se acepta con destino en la línea.

Los tipos con columna ``description`` la persisten; ``stock_entry`` no tiene
ese destino en ``StockEntryItem``, por lo que su esquema ya no la declara y un
valor pegado se rechaza en lugar de descartarse en silencio.
"""

from __future__ import annotations

import pytest

MENSAJE_RECHAZO = "no admite descripción por línea"


@pytest.mark.parametrize(
    ("doctype", "admite_descripcion"),
    [
        ("stock_entry", False),
        ("purchase_order", True),
        ("purchase_request", True),
        ("sales_order", True),
        ("sales_invoice", True),
    ],
    ids=["stock_entry-no", "purchase_order-si", "purchase_request-si", "sales_order-si", "sales_invoice-si"],
)
def test_esquema_publico_declara_description_solo_con_destino(doctype, admite_descripcion, authenticated_client):
    """La API publica solo los campos que sus líneas pueden conservar."""
    respuesta = authenticated_client("admin").get(f"/api/line-import/schema?doctype={doctype}")

    assert respuesta.status_code == 200
    esquema = respuesta.get_json()
    columnas = {columna["key"] for columna in esquema["columns"]}
    assert esquema["doctype"] == doctype
    assert ("description" in columnas) is admite_descripcion


@pytest.mark.usefixtures("entorno_contable")
def test_la_validacion_rechaza_descripcion_sin_destino(authenticated_client):
    """Un pegado con descripción para stock_entry se rechaza antes de importar."""
    respuesta = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "stock_entry",
            "context": {"company_id": "cacao"},
            "rows": [
                {
                    "item_code": "ART01",
                    "quantity": "2",
                    "uom": "UND",
                    "description": "Especificación del comprador",
                }
            ],
        },
    )

    assert respuesta.status_code == 200
    resultado = respuesta.get_json()
    assert resultado["valid"] is False
    assert resultado["rows"] == []
    errores = resultado["errors"]
    assert len(errores) == 1
    assert errores[0]["field"] == "description"
    assert MENSAJE_RECHAZO in errores[0]["message"]


@pytest.mark.usefixtures("entorno_contable")
def test_la_validacion_acepta_stock_entry_sin_descripcion(authenticated_client):
    """La fila válida sin descripción sigue pasando la validación."""
    respuesta = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "stock_entry",
            "context": {"company_id": "cacao"},
            "rows": [{"item_code": "ART01", "quantity": "2", "uom": "UND"}],
        },
    )

    assert respuesta.status_code == 200
    resultado = respuesta.get_json()
    assert resultado["valid"] is True, resultado["errors"]
    assert len(resultado["rows"]) == 1
    errores = resultado["errors"]
    assert not any(error.get("field") == "description" for error in errores)


@pytest.mark.usefixtures("entorno_contable")
def test_sales_order_sigue_aceptando_descripcion(authenticated_client):
    """Un tipo con destino de descripción acepta y conserva el valor validado."""
    respuesta = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "sales_order",
            "context": {"company_id": "cacao"},
            "rows": [
                {
                    "item_code": "ART01",
                    "quantity": "2",
                    "uom": "UND",
                    "rate": "10.00",
                    "description": "Nota de venta",
                }
            ],
        },
    )

    assert respuesta.status_code == 200
    resultado = respuesta.get_json()
    assert resultado["valid"] is True, resultado["errors"]
    assert len(resultado["rows"]) == 1
    assert resultado["rows"][0]["description"] == "Nota de venta"
    errores = resultado["errors"]
    assert not any(error.get("field") == "description" for error in errores)
