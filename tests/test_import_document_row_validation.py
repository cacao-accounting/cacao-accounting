# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1198: la importación de documentos resuelve el artículo por código y exige bodega."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

from cacao_accounting.database import Item, Party, UOM, database
from cacao_accounting.imports.adapters.transaction_documents import DeliveryNoteAdapter, PurchaseReceiptAdapter


def _item_stock() -> Item:
    sufijo = uuid4().hex[:6]
    uom = UOM(code=f"U{sufijo}", name="Unidad", is_active=True)
    database.session.add(uom)
    database.session.flush()
    item = Item(
        code=f"STK{sufijo}",
        name="Artículo con stock",
        item_type="stock",
        is_stock_item=True,
        is_purchase_item=True,
        is_sale_item=True,
        default_uom=uom.code,
    )
    database.session.add(item)
    database.session.commit()
    return item


@pytest.mark.parametrize("adapter_class", [DeliveryNoteAdapter, PurchaseReceiptAdapter])
@pytest.mark.usefixtures("entorno_contable")
def test_articulo_se_resuelve_por_codigo_y_exige_bodega(app, adapter_class):
    """`producto` es un código, no la PK del artículo; sin bodega se rechaza."""
    with app.app_context():
        item = _item_stock()
        adapter = adapter_class()
        party_code = "CLI001" if adapter_class is DeliveryNoteAdapter else "PRV001"
        party_id = database.session.execute(database.select(Party.id).filter_by(code=party_code)).scalar_one()
        errors = adapter.validate_document(
            [
                {
                    "document_ref": "ROW-VALIDATION",
                    "fecha": date(2026, 5, 15),
                    "tercero": party_id,
                    "producto": item.code,
                    "cantidad": "1",
                    "precio_unitario": "10",
                    "moneda": "NIO",
                }
            ],
            {"company_id": "cacao"},
        )

        assert errors == [f"El item de inventario '{item.code}' requiere una bodega."]


@pytest.mark.parametrize("adapter_class", [DeliveryNoteAdapter, PurchaseReceiptAdapter])
@pytest.mark.usefixtures("entorno_contable")
def test_con_bodega_valida_no_genera_error_de_bodega(app, adapter_class):
    """Con bodega presente la regla no aplica."""
    with app.app_context():
        item = _item_stock()
        adapter = adapter_class()
        party_code = "CLI001" if adapter_class is DeliveryNoteAdapter else "PRV001"
        party_id = database.session.execute(database.select(Party.id).filter_by(code=party_code)).scalar_one()
        errors = adapter.validate_document(
            [
                {
                    "document_ref": "ROW-VALIDATION",
                    "fecha": date(2026, 5, 15),
                    "tercero": party_id,
                    "producto": item.code,
                    "cantidad": "1",
                    "precio_unitario": "10",
                    "moneda": "NIO",
                    "bodega": "BOD01",
                }
            ],
            {"company_id": "cacao"},
        )

        assert errors == []
