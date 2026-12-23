# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2818: el formulario de OC expone las UOM convertidas del artículo.

El catálogo de artículos de las grillas de transacción debe incluir cada UOM
con conversión configurada; si el formulario arma su propia lista con solo la
UOM base, la unidad comercial (por ejemplo CAJA) nunca se ofrece.
"""

from __future__ import annotations

import html
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import Item, ItemUOMConversion, UOM, database


def test_formulario_de_oc_ofrece_las_uom_convertidas(app, entorno_contable, authenticated_client):
    """La OC publica UND y CAJA para un artículo con conversión CAJA = 12 UND."""
    del entorno_contable
    sufijo = uuid4().hex[:6]
    item_code = f"IT{sufijo}"
    crea_caja = False
    try:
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
            database.session.commit()

        cuerpo = html.unescape(authenticated_client("admin").get("/buying/purchase-order/new").get_data(as_text=True))
        indice = cuerpo.index(f'"code": "{item_code}"')
        assert '"allowed_uoms": ["UND", "CAJA"]' in cuerpo[max(0, indice - 400) : indice]
    finally:
        with app.app_context():
            database.session.execute(database.delete(ItemUOMConversion).where(ItemUOMConversion.item_code == item_code))
            database.session.execute(database.delete(Item).where(Item.code == item_code))
            if crea_caja:
                database.session.execute(database.delete(UOM).where(UOM.code == "CAJA"))
            database.session.commit()
