# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2642: el movimiento de inventario captura el lote de la línea.

La grilla solo tenía un input oculto de ``batch_id``: un artículo con control
por lote no podía indicarse desde la interfaz y el guardado se rechazaba. El
número de lote capturado se resuelve contra el maestro del artículo.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting.database import Batch, Item, NamingSeries, StockEntry, StockEntryItem, database
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company

RUTA = "/inventory/stock-entry/adjustment-positive/new"


@pytest.fixture
def articulo_con_lote(app, entorno_contable):
    """Artículo inventariable con control por lote y un lote activo."""
    del entorno_contable
    sufijo = uuid4().hex[:6]
    with app.app_context():
        ensure_default_naming_series_for_company("cacao", ["stock_entry"])
        item = Item(
            code=f"LOT-{sufijo}",
            name="Artículo con lote",
            item_type="goods",
            is_stock_item=True,
            default_uom="UND",
            has_batch=True,
        )
        database.session.add(item)
        database.session.flush()
        lote = Batch(item_code=item.code, batch_no=f"LOTE-{sufijo}", is_active=True)
        database.session.add(lote)
        database.session.commit()
        series_id = database.session.execute(
            database.select(NamingSeries.id).filter_by(entity_type="stock_entry", company="cacao")
        ).scalar_one()
        datos = {"item": item.code, "batch_no": lote.batch_no, "batch_id": lote.id, "series": series_id}
    yield datos
    with app.app_context():
        database.session.execute(database.delete(Batch).where(Batch.id == datos["batch_id"]))
        database.session.execute(database.delete(Item).where(Item.code == datos["item"]))
        database.session.commit()


def _formulario(datos: dict, marcador: str, batch_no: str) -> dict[str, str]:
    """Datos del movimiento de ajuste positivo con el lote capturado."""
    return {
        "purpose": "adjustment_positive",
        "company": "cacao",
        "naming_series": datos["series"],
        "posting_date": "2026-05-15",
        "transaction_currency": "NIO",
        "to_warehouse": "BOD01",
        "target_warehouse_0": "BOD01",
        "item_code_0": datos["item"],
        "qty_0": "2",
        "rate_0": "50",
        "uom_0": "UND",
        "batch_no_0": batch_no,
        "remarks": marcador,
    }


def test_movimiento_http_resuelve_el_lote_por_su_numero(app, articulo_con_lote, authenticated_client):
    """El número de lote capturado en la línea se persiste como su ID."""
    marcador = f"BATCH-2642-{uuid4().hex[:8]}"

    response = authenticated_client().post(RUTA, data=_formulario(articulo_con_lote, marcador, articulo_con_lote["batch_no"]))

    assert response.status_code == 302, response.get_data(as_text=True)
    with app.app_context():
        entrada = database.session.execute(database.select(StockEntry).filter_by(remarks=marcador)).scalar_one()
        try:
            linea = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=entrada.id)).scalar_one()
            assert linea.batch_id == articulo_con_lote["batch_id"]
        finally:
            database.session.delete(entrada)
            database.session.commit()


def test_movimiento_http_rechaza_un_lote_inexistente(app, articulo_con_lote, authenticated_client):
    """Un número de lote desconocido devuelve validación legible sin persistir."""
    marcador = f"BATCH-2642-{uuid4().hex[:8]}"

    response = authenticated_client().post(RUTA, data=_formulario(articulo_con_lote, marcador, "NO-EXISTE-2642"))

    assert response.status_code == 200
    assert "no existe para el item" in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(database.select(StockEntry).filter_by(remarks=marcador)).scalar_one_or_none() is None
