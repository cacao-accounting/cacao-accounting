# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1737: las UOM de compra/venta requieren conversión configurada.

Un artículo con `purchase_uom`/`sale_uom` distinta de la base y sin fila de
conversión se persistía igual, y luego los flujos de compra/venta no podían
normalizar la cantidad a la UOM base.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta la fixture por parámetro.

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, Item, ItemUOMConversion, Modules, UOM, database
from cacao_accounting.inventario.service import (
    InventoryServiceError,
    ItemParams,
    ItemUOMRow,
    create_item_with_uoms,
    update_item_with_uoms,
)

FECHA = date(2026, 5, 15)


@pytest.fixture
def item_uom_scenario(master_actor_for):
    """Compañía con UOM base EA y alternativa BOX."""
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
                UOM(code="HALF", name="Media caja", is_active=True),
            ]
        )
        database.session.commit()
    with master_actor_for(app):
        yield app
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _params(**overrides) -> ItemParams:
    values = {
        "name": "Artículo UOM",
        "item_type": "goods",
        "is_stock_item": True,
        "default_uom": "EA",
    }
    values.update(overrides)
    return ItemParams(**values)


def test_creacion_rechaza_uom_compra_sin_conversion(item_uom_scenario):
    """Una purchase_uom distinta de la base sin conversión se rechaza."""
    with item_uom_scenario.app_context():
        with pytest.raises(InventoryServiceError, match="requiere una conversión"):
            create_item_with_uoms(_params(purchase_uom="BOX", uom_rows=[]))
        assert database.session.execute(database.select(Item.id)).first() is None


def test_creacion_rechaza_uom_venta_sin_conversion(item_uom_scenario):
    """Una sale_uom distinta de la base sin conversión se rechaza."""
    with item_uom_scenario.app_context():
        with pytest.raises(InventoryServiceError, match="requiere una conversión"):
            create_item_with_uoms(_params(sale_uom="BOX", uom_rows=[]))
        assert database.session.execute(database.select(Item.id)).first() is None


def test_creacion_acepta_uom_compra_con_conversion(item_uom_scenario):
    """Control positivo: con conversión configurada el artículo se crea."""
    with item_uom_scenario.app_context():
        item = create_item_with_uoms(
            _params(purchase_uom="BOX", sale_uom="BOX", uom_rows=[ItemUOMRow(uom_code="BOX", conversion_factor=Decimal("12"))])
        )
        item_code = item.code
        database.session.commit()
        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        conversion = database.session.execute(
            database.select(ItemUOMConversion).filter_by(item_code=item_code, from_uom="BOX")
        ).scalar_one()
        assert persisted_item.purchase_uom == "BOX"
        assert persisted_item.sale_uom == "BOX"
        assert conversion.conversion_factor == Decimal("12")


def test_creacion_acepta_uom_compra_igual_a_base(item_uom_scenario):
    """Control positivo: usar la UOM base no requiere conversión."""
    with item_uom_scenario.app_context():
        item = create_item_with_uoms(_params(purchase_uom="EA", sale_uom="EA"))
        item_code = item.code
        database.session.commit()
        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert persisted_item.purchase_uom == "EA"
        assert persisted_item.sale_uom == "EA"
        assert database.session.execute(database.select(ItemUOMConversion).filter_by(item_code=item_code)).first() is None


def test_creacion_completa_uom_operativas_ausentes_con_base(item_uom_scenario):
    """Crear sin UOM operativas deja la unidad base en compra y venta."""
    with item_uom_scenario.app_context():
        item = create_item_with_uoms(_params(purchase_uom=None, sale_uom=None))
        item_code = item.code
        database.session.commit()
        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert persisted_item.default_uom == "EA"
        assert persisted_item.purchase_uom == "EA"
        assert persisted_item.sale_uom == "EA"


def test_primer_ingreso_conserva_uom_operativa_explicita_al_cambiar_base(item_uom_scenario):
    """#2832: una UOM comercial explícita requiere conversión contra la nueva base."""
    with item_uom_scenario.app_context():
        item = create_item_with_uoms(
            _params(
                purchase_uom="HALF",
                sale_uom="HALF",
                uom_rows=[ItemUOMRow(uom_code="HALF", conversion_factor=Decimal("0.5"))],
            )
        )
        item_code = item.code
        database.session.commit()

        with pytest.raises(InventoryServiceError, match="requiere una conversión configurada"):
            update_item_with_uoms(
                item_code,
                _params(default_uom="BOX", purchase_uom="HALF", sale_uom="HALF", uom_rows=[]),
            )
        database.session.rollback()

        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert persisted_item.default_uom == "EA"
        assert persisted_item.purchase_uom == "HALF"
        assert persisted_item.sale_uom == "HALF"
        assert database.session.execute(database.select(ItemUOMConversion).filter_by(item_code=item_code)).first() is not None


def test_cambio_base_rechaza_reutilizar_conversion_existente(item_uom_scenario):
    """#2832: mudar la base no puede reinterpretar el factor ya configurado."""
    with item_uom_scenario.app_context():
        item = create_item_with_uoms(
            _params(
                purchase_uom=None,
                sale_uom=None,
                uom_rows=[ItemUOMRow(uom_code="HALF", conversion_factor=Decimal("0.5"))],
            )
        )
        item_code = item.code
        database.session.commit()

        with pytest.raises(InventoryServiceError, match="actualice el factor de conversión"):
            update_item_with_uoms(
                item_code,
                _params(
                    default_uom="BOX",
                    purchase_uom=None,
                    sale_uom=None,
                    uom_rows=[ItemUOMRow(uom_code="HALF", conversion_factor=Decimal("0.5"))],
                ),
            )
        database.session.rollback()

        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        conversion = database.session.execute(
            database.select(ItemUOMConversion).filter_by(item_code=item_code, from_uom="HALF")
        ).scalar_one()
        assert persisted_item.default_uom == "EA"
        assert persisted_item.purchase_uom == "EA"
        assert conversion.to_uom == "EA"
        assert conversion.conversion_factor == Decimal("0.5")

        update_item_with_uoms(
            item_code,
            _params(
                default_uom="BOX",
                purchase_uom=None,
                sale_uom=None,
                uom_rows=[ItemUOMRow(uom_code="HALF", conversion_factor=Decimal("2"))],
            ),
        )
        database.session.commit()

        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        conversion = database.session.execute(
            database.select(ItemUOMConversion).filter_by(item_code=item_code, from_uom="HALF")
        ).scalar_one()
        assert persisted_item.default_uom == "BOX"
        assert persisted_item.purchase_uom == "BOX"
        assert persisted_item.sale_uom == "BOX"
        assert conversion.to_uom == "BOX"
        assert conversion.conversion_factor == Decimal("2")


def test_uom_base_con_movimiento_sigue_exigiendo_conversion(item_uom_scenario):
    """#2832: si el artículo ya tiene movimiento, no se cambia la base sobre la marcha."""
    from datetime import date

    from cacao_accounting.database import StockLedgerEntry, Warehouse

    with item_uom_scenario.app_context():
        warehouse = Warehouse(company="cacao", code="WH-2832", name="Bodega 2832")
        item = create_item_with_uoms(_params(purchase_uom=None, sale_uom=None))
        item_code = item.code
        database.session.add(warehouse)
        database.session.flush()
        database.session.add(
            StockLedgerEntry(
                company="cacao",
                item_code=item_code,
                warehouse=warehouse.code,
                posting_date=date(2026, 5, 15),
                qty_change=Decimal("1"),
                stock_value_difference=Decimal("10"),
                voucher_type="stock_entry",
                voucher_id="STOCK-2832",
            )
        )
        database.session.commit()

        with pytest.raises(InventoryServiceError, match="No se puede cambiar la UOM base"):
            update_item_with_uoms(item_code, _params(default_uom="BOX", purchase_uom="EA", sale_uom="EA"))
        database.session.rollback()

        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert persisted_item.default_uom == "EA"
        assert persisted_item.purchase_uom == "EA"
        assert persisted_item.sale_uom == "EA"


def test_edicion_completa_uom_operativas_ausentes_con_base(item_uom_scenario):
    """Editar sin UOM operativas también conserva la unidad base."""
    with item_uom_scenario.app_context():
        item = create_item_with_uoms(_params())
        item_code = item.code
        database.session.commit()
        update_item_with_uoms(item_code, _params(purchase_uom=None, sale_uom=None))
        database.session.commit()
        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert persisted_item.purchase_uom == "EA"
        assert persisted_item.sale_uom == "EA"


def test_creacion_rechaza_uom_base_vacia(item_uom_scenario):
    """La unidad base sigue siendo obligatoria para una carga completa."""
    with item_uom_scenario.app_context():
        with pytest.raises(InventoryServiceError, match="predeterminada es obligatoria"):
            create_item_with_uoms(_params(default_uom=""))
        assert database.session.execute(database.select(Item.id)).first() is None


@pytest.mark.parametrize("field_name", ["purchase_uom", "sale_uom"])
def test_edicion_rechaza_uom_operativa_sin_conversion(item_uom_scenario, field_name):
    """An existing item cannot acquire a commercial UOM without its conversion."""
    with item_uom_scenario.app_context():
        item = create_item_with_uoms(_params())
        item_code = item.code
        database.session.commit()

        with pytest.raises(InventoryServiceError, match="requiere una conversión"):
            update_item_with_uoms(item_code, _params(**{field_name: "BOX"}))

        database.session.rollback()
        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert persisted_item.default_uom == "EA"
        assert persisted_item.purchase_uom == "EA"
        assert persisted_item.sale_uom == "EA"
        assert database.session.execute(database.select(ItemUOMConversion).filter_by(item_code=item_code)).first() is None


def test_edicion_no_cambia_conversiones_con_documento_historico(item_uom_scenario):
    """Una solicitud de venta congela el factor de conversión usado."""
    from cacao_accounting.database import Party, SalesRequest, SalesRequestItem

    with item_uom_scenario.app_context():
        item = create_item_with_uoms(
            _params(purchase_uom="BOX", sale_uom="BOX", uom_rows=[ItemUOMRow(uom_code="BOX", conversion_factor=Decimal("12"))])
        )
        customer = Party(code="CLI-1180", name="Cliente 1180", is_customer=True)
        request = SalesRequest(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            customer_id=customer.id,
            customer_name=customer.name,
        )
        database.session.add_all([customer, request])
        database.session.flush()
        database.session.add(
            SalesRequestItem(
                sales_request_id=request.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("12"),
                uom="BOX",
                rate=Decimal("10"),
                amount=Decimal("10"),
            )
        )
        database.session.commit()

        with pytest.raises(InventoryServiceError, match="conversiones de UOM"):
            update_item_with_uoms(
                item.code,
                _params(
                    purchase_uom="BOX",
                    sale_uom="BOX",
                    uom_rows=[ItemUOMRow(uom_code="BOX", conversion_factor=Decimal("13"))],
                ),
            )

        database.session.rollback()
        persisted_item = database.session.execute(database.select(Item).filter_by(code=item.code)).scalar_one()
        conversion = database.session.execute(
            database.select(ItemUOMConversion).filter_by(item_code=item.code, from_uom="BOX")
        ).scalar_one()
        persisted_line = database.session.execute(
            database.select(SalesRequestItem).filter_by(sales_request_id=request.id)
        ).scalar_one()
        assert persisted_item.purchase_uom == "BOX"
        assert persisted_item.sale_uom == "BOX"
        assert conversion.conversion_factor == Decimal("12")
        assert persisted_line.qty == Decimal("1")
        assert persisted_line.qty_in_base_uom == Decimal("12")
        assert persisted_line.uom == "BOX"
        assert persisted_line.rate == Decimal("10")
        assert persisted_line.amount == Decimal("10")


def test_primer_ingreso_migra_uom_operativas_heredadas_al_cambiar_base(item_uom_scenario):
    """#2832: cambiar la base de un artículo sin movimientos arrastra las UOM heredadas.

    El formulario de edición reenvía la base anterior en compra/venta cuando
    nunca se configuraron UOM explícitas. Sin documentos ni movimientos, esas
    unidades deben seguir a la nueva base en lugar de exigir conversiones.
    """
    with item_uom_scenario.app_context():
        item = create_item_with_uoms(_params(purchase_uom=None, sale_uom=None))
        item_code = item.code
        assert item.purchase_uom == "EA"
        assert item.sale_uom == "EA"
        database.session.commit()

        update_item_with_uoms(
            item_code,
            _params(default_uom="BOX", purchase_uom="EA", sale_uom="EA", uom_rows=[]),
        )
        database.session.commit()

        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert persisted_item.default_uom == "BOX"
        assert persisted_item.purchase_uom == "BOX"
        assert persisted_item.sale_uom == "BOX"
        assert database.session.execute(database.select(ItemUOMConversion).filter_by(item_code=item_code)).first() is None


def test_saldo_en_bodega_sin_kardex_bloquea_cambio_de_uom_base(item_uom_scenario):
    """#2832: un saldo migrado en StockBin cuenta como historia aunque no haya kardex."""
    from cacao_accounting.database import StockBin, Warehouse

    with item_uom_scenario.app_context():
        warehouse = Warehouse(company="cacao", code="WH-2832B", name="Bodega 2832B")
        item = create_item_with_uoms(_params())
        item_code = item.code
        database.session.add(warehouse)
        database.session.flush()
        database.session.add(
            StockBin(
                company="cacao",
                item_code=item_code,
                warehouse=warehouse.code,
                actual_qty=Decimal("5"),
                reserved_qty=Decimal("0"),
                stock_value=Decimal("50"),
            )
        )
        database.session.commit()

        with pytest.raises(InventoryServiceError, match="No se puede cambiar la UOM base"):
            update_item_with_uoms(item_code, _params(default_uom="BOX", uom_rows=[]))
        database.session.rollback()

        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert persisted_item.default_uom == "EA"


def test_conversion_a_base_relee_el_articulo_contra_instancia_obsoleta(item_uom_scenario):
    """#2832: el cálculo base no puede resolver la UOM sobre una instancia cacheada.

    Una segunda sesión cambia la base del artículo. El funnel de conversión
    debe ver la base real (lectura fresca) y normalizar contra ella, en lugar
    de tratar EA como base vigente desde la instancia ya cargada en sesión.
    """
    from sqlalchemy import update as sql_update
    from sqlalchemy.orm import Session

    from cacao_accounting.inventario.service import item_qty_in_base_uom

    with item_uom_scenario.app_context():
        item = create_item_with_uoms(_params(uom_rows=[ItemUOMRow(uom_code="BOX", conversion_factor=Decimal("12"))]))
        item_code = item.code
        database.session.commit()

        stale_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert stale_item.default_uom == "EA"
        with Session(database.engine) as other_session:
            other_session.execute(sql_update(Item).where(Item.code == item_code).values(default_uom="BOX"))
            other_session.commit()
        assert stale_item.default_uom == "EA"

        # La base vigente es BOX: EA deja de ser base y la conversión
        # existente (BOX->EA = 12) invierte su factor sobre la lectura fresca.
        assert item_qty_in_base_uom(item_code, Decimal("1"), "EA") == Decimal("0.083333333")


def test_documento_confirmado_durante_la_edicion_aborta_el_cambio_de_base(item_uom_scenario, monkeypatch):
    """#2832: si otra sesión confirma uso tras la comprobación, la edición se descarta.

    Reproducción determinista de la intercalación observada: la primera
    comprobación de uso pasa sin registros y, justo después, otra sesión
    guarda y confirma una solicitud de venta en la base antigua. La
    revalidación posterior al UPDATE debe ver ese documento y abortar la
    edición completa, dejando el artículo con su base original.
    """
    from cacao_accounting.database import Party, SalesRequest, SalesRequestItem
    from cacao_accounting.inventario import service as inventario_service

    with item_uom_scenario.app_context():
        item = create_item_with_uoms(_params())
        item_code = item.code
        database.session.commit()

        original_check = inventario_service._item_has_records
        fired = {"done": False}

        def _commit_document_after_first_check(code: str) -> bool:
            has_records = original_check(code)
            if not fired["done"]:
                fired["done"] = True
                with database.session.no_autoflush:
                    customer = Party(code="CLI-RACE-2832", name="Cliente carrera 2832", is_customer=True)
                    request = SalesRequest(
                        company="cacao",
                        posting_date=FECHA,
                        docstatus=1,
                        customer_id=customer.id,
                        customer_name=customer.name,
                    )
                    database.session.add_all([customer, request])
                    database.session.flush()
                    database.session.add(
                        SalesRequestItem(
                            sales_request_id=request.id,
                            item_code=code,
                            item_name="Artículo UOM",
                            qty=Decimal("1"),
                            qty_in_base_uom=Decimal("1"),
                            uom="EA",
                            rate=Decimal("10"),
                            amount=Decimal("10"),
                        )
                    )
                    database.session.commit()
            return has_records

        monkeypatch.setattr(inventario_service, "_item_has_records", _commit_document_after_first_check)
        with pytest.raises(InventoryServiceError, match="durante la edición"):
            update_item_with_uoms(item_code, _params(default_uom="BOX", uom_rows=[]))
        database.session.rollback()

        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        assert persisted_item.default_uom == "EA"
        request_line = database.session.execute(database.select(SalesRequestItem).filter_by(item_code=item_code)).scalar_one()
        assert request_line.uom == "EA"
        assert request_line.qty_in_base_uom == Decimal("1")
