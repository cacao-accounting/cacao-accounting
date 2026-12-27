# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2721: editar un artículo con conversiones UOM no falla y la línea las ofrece.

Dos defectos verificados en QA sobre HEAD:

* Guardar un artículo que ya tiene una conversión UOM respondía HTTP 500 con
  ``UNIQUE constraint failed: item_uom_conversion.item_code, from_uom`` porque
  el servicio borraba y reinsertaba la misma fila en un solo flush.
* La grilla de recepción/remisión solo ofrecía la UOM base aunque existiera la
  conversión, porque los catálogos que alimentan el formulario no enviaban
  ``allowed_uoms`` ni ``uom_factors``.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

from decimal import Decimal

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, Item, ItemUOMConversion, Modules, UOM, database
from cacao_accounting.inventario.service import ItemParams, ItemUOMRow, create_item_with_uoms, update_item_with_uoms


@pytest.fixture
def item_uom_edit_scenario(master_actor_for):
    """Compañía con un artículo que ya tiene la conversión BOX -> EA."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Modules(module="inventory", default=False, enabled=True),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                UOM(code="EA", name="Unidad", is_active=True),
                UOM(code="BOX", name="Caja", is_active=True),
            ]
        )
        database.session.commit()
        with master_actor_for(app):
            item = create_item_with_uoms(
                ItemParams(
                    name="Artículo con conversión",
                    item_type="goods",
                    is_stock_item=True,
                    default_uom="EA",
                    uom_rows=[ItemUOMRow(uom_code="BOX", conversion_factor=Decimal("12"))],
                )
            )
            item_code = item.code
            database.session.commit()
    with master_actor_for(app):
        yield app, item_code
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _edit_params(**overrides) -> ItemParams:
    values = {
        "name": "Artículo con conversión editado",
        "item_type": "goods",
        "is_stock_item": True,
        "default_uom": "EA",
        "uom_rows": [ItemUOMRow(uom_code="BOX", conversion_factor=Decimal("12"))],
    }
    values.update(overrides)
    return ItemParams(**values)


def test_editar_articulo_con_conversion_existente_no_duplica_la_fila(item_uom_edit_scenario):
    """Guardar sin cambiar la conversión conserva la fila y no viola la unicidad."""
    app, item_code = item_uom_edit_scenario
    with app.app_context():
        update_item_with_uoms(item_code, _edit_params())
        database.session.commit()

        conversiones = (
            database.session.execute(database.select(ItemUOMConversion).filter_by(item_code=item_code)).scalars().all()
        )
        assert [(c.from_uom, c.to_uom) for c in conversiones] == [("BOX", "EA")]
        assert conversiones[0].conversion_factor == Decimal("12")
        assert database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one().name == (
            "Artículo con conversión editado"
        )


def test_editar_articulo_actualiza_y_elimina_conversiones(item_uom_edit_scenario):
    """El reemplazo completo sigue actualizando factores y eliminando filas quitadas."""
    app, item_code = item_uom_edit_scenario
    with app.app_context():
        database.session.add(UOM(code="PACK", name="Paquete", is_active=True))
        database.session.flush()

        update_item_with_uoms(
            item_code,
            _edit_params(
                uom_rows=[
                    ItemUOMRow(uom_code="BOX", conversion_factor=Decimal("24")),
                    ItemUOMRow(uom_code="PACK", conversion_factor=Decimal("6")),
                ]
            ),
        )
        database.session.commit()

        conversiones = {
            c.from_uom: c.conversion_factor
            for c in database.session.execute(database.select(ItemUOMConversion).filter_by(item_code=item_code)).scalars()
        }
        assert conversiones == {"BOX": Decimal("24"), "PACK": Decimal("6")}


def test_catalogos_de_transaccion_exponen_uom_y_factores(item_uom_edit_scenario):
    """La grilla de recepción y remisión conoce la conversión configurada."""
    app, item_code = item_uom_edit_scenario
    with app.app_context():
        from cacao_accounting.compras.routes import _receipt_catalogs
        from cacao_accounting.ventas.routes import _delivery_note_catalogs

        for catalogo in (_receipt_catalogs("cacao")[0], _delivery_note_catalogs("cacao")[0]):
            entrada = next(choice for choice in catalogo if choice["code"] == item_code)
            assert set(entrada["allowed_uoms"]) == {"EA", "BOX"}
            assert {code: Decimal(factor) for code, factor in entrada["uom_factors"].items()} == {
                "EA": Decimal("1"),
                "BOX": Decimal("12"),
            }
            assert entrada["has_batch"] is False
            assert entrada["has_serial_no"] is False
            assert entrada["has_expiry_date"] is False
