# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2636: editar un artículo precarga la UOM base del formulario.

El smart select de la UOM base recibía ``initialValue`` pero no
``initialLabel``: el campo visible (``required``) arrancaba vacío aunque el
valor oculto tuviera la UOM persistida, y el navegador bloqueaba el guardado
hasta reseleccionarla.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting.database import Item, UOM, database


@pytest.fixture(params=[True, False], ids=["uom-activa", "uom-historica-inactiva"])
def item_con_uom(request, app):
    """Artículo con una UOM base persistida, activa o histórica inactiva."""
    sufijo = uuid4().hex[:5]
    with app.app_context():
        uom = UOM(code=f"U{sufijo}", name=f"Unidad {sufijo}", is_active=request.param)
        database.session.add(uom)
        database.session.flush()
        item = Item(
            code=f"ITEM-{sufijo}",
            name="Artículo con UOM",
            item_type="goods",
            is_stock_item=True,
            default_uom=uom.code,
        )
        database.session.add(item)
        database.session.commit()
        codes = {"uom": uom.code, "item": item.code, "uom_name": uom.name}
    yield codes
    with app.app_context():
        database.session.execute(database.delete(Item).where(Item.code == codes["item"]))
        database.session.execute(database.delete(UOM).where(UOM.code == codes["uom"]))
        database.session.commit()


def _bloque_uom_base(html: str) -> str:
    """Extrae la configuración del smart select de la UOM base."""
    bloques = [segmento.split("})")[0] for segmento in html.split("smartSelect({")[1:]]
    bloque = next((b for b in bloques if 'name: "default_uom"' in b), None)
    assert bloque is not None, "No se encontró el smart select de la UOM base"
    return bloque


def test_la_edicion_precarga_la_uom_base(authenticated_client, item_con_uom):
    """El campo visible inicia con la UOM persistida y no bloquea el guardado."""
    response = authenticated_client("admin").get(f"/inventory/item/{item_con_uom['item']}/edit")

    assert response.status_code == 200
    bloque = _bloque_uom_base(response.get_data(as_text=True))
    assert f'initialValue: "{item_con_uom["uom"]}"' in bloque, bloque
    assert f'initialLabel: "{item_con_uom["uom"]} - {item_con_uom["uom_name"]}"' in bloque, bloque
