# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1865/#2375: la edición de entrada vinculada conserva relaciones documentales."""

from datetime import date
from decimal import Decimal

import importlib

from cacao_accounting.database import (
    DocumentRelation,
    Item,
    StockEntry,
    StockEntryItem,
    UOM,
    Warehouse,
    database,
)
from cacao_accounting.inventario.services import _handle_stock_entry_edit_post


def _linked_entry(env, *, source_warehouse: str = "BOD01") -> dict[str, str]:
    """Crea un StockEntry en borrador vinculado con una línea y sus bodegas."""
    with env.app.app_context():
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        uom = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one()
        bodega = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one()
        if database.session.execute(database.select(Warehouse).filter_by(code="BOD02")).scalar_one_or_none() is None:
            database.session.add(Warehouse(code="BOD02", name="Bodega 2", company="cacao", is_active=True))
            database.session.flush()
        entry = StockEntry(
            company="cacao",
            purpose="material_receipt",
            posting_date=date(2026, 5, 15),
            remarks="Original",
            from_warehouse=bodega.code,
            to_warehouse=bodega.code,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=0,
        )
        database.session.add(entry)
        database.session.flush()
        line = StockEntryItem(
            stock_entry_id=entry.id,
            item_code=item.code,
            qty=Decimal("5"),
            uom=uom.code,
            qty_in_base_uom=Decimal("5"),
            basic_rate=Decimal("10"),
            amount=Decimal("50"),
            source_warehouse=source_warehouse,
            target_warehouse=bodega.code,
        )
        database.session.add(line)
        database.session.flush()
        relation = DocumentRelation(
            source_type="purchase_receipt",
            source_id="PR-2375",
            source_item_id="PRL-2375",
            target_type="stock_entry",
            target_id=entry.id,
            target_item_id=line.id,
            qty=Decimal("5"),
            relation_type="stock",
            status="active",
            company="cacao",
        )
        database.session.add(relation)
        database.session.commit()
        return {
            "entry": str(entry.id),
            "line": str(line.id),
            "relation": str(relation.id),
            "item": item.code,
            "uom": uom.code,
            "warehouse": bodega.code,
            "source_warehouse": source_warehouse,
        }


def _edit_form(ids: dict[str, str], *, source_warehouse: str, remarks: str = "Editado") -> dict[str, str]:
    """Formulario completo con la línea vinculada y sus bodegas reales."""
    return {
        "company": "cacao",
        "purpose": "material_receipt",
        "posting_date": "2026-05-15",
        "from_warehouse": ids["warehouse"],
        "to_warehouse": ids["warehouse"],
        "transaction_currency": "NIO",
        "remarks": remarks,
        "item_code_0": ids["item"],
        "qty_0": "5",
        "uom_0": ids["uom"],
        "rate_0": "10",
        "amount_0": "50",
        "source_warehouse_0": source_warehouse,
        "target_warehouse_0": ids["warehouse"],
        "source_type_0": "purchase_receipt",
        "source_id_0": "PR-2375",
        "source_item_id_0": "PRL-2375",
    }


def test_cambiar_solo_la_bodega_de_una_linea_vinculada_se_rechaza(entorno_contable_aislado, monkeypatch):
    """#2375: la firma usa la bodega de la línea; el cambio no se acepta."""
    monkeypatch.setattr(
        importlib.import_module("cacao_accounting.inventario.services"),
        "exige_acceso_compania",
        lambda *_a, **_k: None,
    )
    ids = _linked_entry(entorno_contable_aislado)
    with entorno_contable_aislado.app.app_context():
        entry = database.session.get(StockEntry, ids["entry"])
        with entorno_contable_aislado.app.test_request_context(
            "/stock-entry/test/edit",
            method="POST",
            data=_edit_form(ids, source_warehouse="BOD02"),
        ):
            response = _handle_stock_entry_edit_post(entry)

    assert response is None
    with entorno_contable_aislado.app.app_context():
        persisted = database.session.get(StockEntry, ids["entry"])
        line = database.session.get(StockEntryItem, ids["line"])
        relation = database.session.get(DocumentRelation, ids["relation"])
        assert persisted is not None and persisted.remarks == "Original"
        assert line is not None and line.source_warehouse == ids["source_warehouse"]
        assert relation is not None and relation.status == "active"


def test_edicion_de_cabecera_sin_cambiar_bodegas_de_linea_se_conserva(entorno_contable_aislado, monkeypatch):
    """El control positivo: con las mismas bodegas la edición de cabecera procede."""
    monkeypatch.setattr(
        importlib.import_module("cacao_accounting.inventario.services"),
        "exige_acceso_compania",
        lambda *_a, **_k: None,
    )
    ids = _linked_entry(entorno_contable_aislado)
    with entorno_contable_aislado.app.app_context():
        entry = database.session.get(StockEntry, ids["entry"])
        with entorno_contable_aislado.app.test_request_context(
            "/stock-entry/test/edit",
            method="POST",
            data=_edit_form(ids, source_warehouse=ids["source_warehouse"]),
        ):
            response = _handle_stock_entry_edit_post(entry)

    assert response is not None and response.status_code == 302
    with entorno_contable_aislado.app.app_context():
        persisted = database.session.get(StockEntry, ids["entry"])
        line = database.session.get(StockEntryItem, ids["line"])
        relation = database.session.get(DocumentRelation, ids["relation"])
        assert persisted is not None and persisted.remarks == "Editado"
        assert line is not None and line.source_warehouse == ids["source_warehouse"]
        assert relation is not None and relation.status == "active"


def test_editar_entrada_vinculada_restringe_y_conserva_relaciones(app):
    """La edición de una entrada con relaciones activas se rechaza sin borrar evidencia (#1865)."""
    with app.app_context():
        database.session.add(UOM(code="UNI-1865", name="Unidad 1865"))
        database.session.flush()
        database.session.add(
            Item(
                code="ART-1865",
                name="Articulo 1865",
                item_type="goods",
                is_stock_item=False,
                default_uom="UNI-1865",
            )
        )
        database.session.flush()
        entry = StockEntry(company="cacao", purpose="material_receipt", remarks="Original")
        database.session.add(entry)
        database.session.flush()
        item = StockEntryItem(
            stock_entry_id=entry.id,
            item_code="ART-1865",
            qty=Decimal("5"),
            uom="UNI-1865",
            qty_in_base_uom=Decimal("5"),
        )
        database.session.add(item)
        database.session.flush()
        relation = DocumentRelation(
            source_type="purchase_receipt",
            source_id="PR-1865",
            source_item_id="PRL-1865",
            target_type="stock_entry",
            target_id=entry.id,
            target_item_id=item.id,
            qty=Decimal("5"),
            relation_type="stock",
            company="cacao",
        )
        database.session.add(relation)
        database.session.commit()
        entry_id = entry.id
        relation_id = relation.id
        item_id = item.id

    with app.test_request_context("/stock-entry/test/edit", method="POST", data={"remarks": "Edicion intentada"}):
        response = _handle_stock_entry_edit_post(entry)

    assert response is None
    with app.app_context():
        persisted = database.session.get(StockEntry, entry_id)
        assert persisted is not None
        assert persisted.remarks == "Original"
        assert database.session.get(DocumentRelation, relation_id) is not None
        assert database.session.get(StockEntryItem, item_id) is not None
