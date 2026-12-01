# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1214: una salida no se valora con capas posteriores a su fecha."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.contabilidad.posting_service import (
    PostingError,
    _consume_stock_valuation_layers,
    _valuation_queue,
)
from cacao_accounting.database import Entity, Item, StockBin, StockValuationLayer, UOM, Warehouse, database

RECEPCION = date(2026, 5, 10)
SALIDA = date(2026, 5, 5)


def _escenario() -> tuple[str, str]:
    suffix = uuid4().hex[:8].upper()
    item_code = f"ART-1214-{suffix}"
    warehouse = f"WH-1214-{suffix}"
    uom = f"U-1214-{suffix}"
    database.session.add(UOM(code=uom, name="Unidad 1214", is_active=True))
    database.session.flush()
    database.session.add_all(
        [
            Item(
                code=item_code,
                name="Artículo 1214",
                item_type="goods",
                is_stock_item=True,
                allow_negative_stock=False,
                default_uom=uom,
            ),
            Warehouse(code=warehouse, name="Bodega 1214", company="cacao"),
        ]
    )
    database.session.flush()
    database.session.add(
        StockValuationLayer(
            company="cacao",
            item_code=item_code,
            warehouse=warehouse,
            posting_date=RECEPCION,
            qty=Decimal("5"),
            remaining_qty=Decimal("5"),
            rate=Decimal("10"),
            stock_value_difference=Decimal("50"),
            remaining_stock_value=Decimal("50"),
            voucher_type="purchase_receipt",
            voucher_id=f"REC-{suffix}",
        )
    )
    database.session.commit()
    return item_code, warehouse


def test_salida_retroactiva_no_usa_recepcion_futura(entorno_contable):
    """La capa del 10 de mayo no cubre una salida del 5 de mayo."""
    with entorno_contable.app.app_context():
        item_code, warehouse = _escenario()

        assert _valuation_queue("cacao", item_code, warehouse, as_of_date=SALIDA) == []
        with pytest.raises(PostingError, match="No hay suficiente inventario"):
            _consume_stock_valuation_layers(
                "cacao",
                item_code,
                warehouse,
                Decimal("5"),
                as_of_date=SALIDA,
            )


def test_promedio_movil_retroactivo_ignora_recepciones_futuras(entorno_contable):
    """El atajo bin_value/bin_qty no incorpora stock posterior a la salida histórica."""
    with entorno_contable.app.app_context():
        entity = database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one()
        entity.valuation_method = "moving_average"
        suffix = uuid4().hex[:8].upper()
        item_code = f"ART-2425-{suffix}"
        warehouse = f"WH-2425-{suffix}"
        uom = f"U-2425-{suffix}"
        database.session.add(UOM(code=uom, name="Unidad 2425", is_active=True))
        database.session.flush()
        database.session.add_all(
            [
                Item(code=item_code, name="Artículo 2425", item_type="goods", is_stock_item=True, default_uom=uom),
                Warehouse(code=warehouse, name="Bodega 2425", company="cacao"),
            ]
        )
        database.session.flush()
        database.session.add(
            StockBin(
                company="cacao",
                item_code=item_code,
                warehouse=warehouse,
                actual_qty=Decimal("20"),
                stock_value=Decimal("1100"),
                valuation_rate=Decimal("55"),
            )
        )
        database.session.add_all(
            [
                StockValuationLayer(
                    company="cacao",
                    item_code=item_code,
                    warehouse=warehouse,
                    posting_date=date(2026, 5, 1),
                    qty=Decimal("10"),
                    remaining_qty=Decimal("10"),
                    rate=Decimal("10"),
                    stock_value_difference=Decimal("100"),
                    remaining_stock_value=Decimal("100"),
                    voucher_type="purchase_receipt",
                    voucher_id=f"REC-A-{suffix}",
                ),
                StockValuationLayer(
                    company="cacao",
                    item_code=item_code,
                    warehouse=warehouse,
                    posting_date=date(2026, 5, 10),
                    qty=Decimal("10"),
                    remaining_qty=Decimal("10"),
                    rate=Decimal("100"),
                    stock_value_difference=Decimal("1000"),
                    remaining_stock_value=Decimal("1000"),
                    voucher_type="purchase_receipt",
                    voucher_id=f"REC-B-{suffix}",
                ),
            ]
        )
        database.session.commit()

        cost, rate, _source, _layers = _consume_stock_valuation_layers(
            "cacao",
            item_code,
            warehouse,
            Decimal("10"),
            as_of_date=date(2026, 5, 5),
        )

    assert cost == Decimal("100")
    assert rate == Decimal("10")


def test_salida_en_la_fecha_de_recepcion_si_consume_la_capa(entorno_contable):
    """La misma salida fechada el 10 de mayo encuentra la capa disponible."""
    with entorno_contable.app.app_context():
        item_code, warehouse = _escenario()

        cost, rate, _source, _layers = _consume_stock_valuation_layers(
            "cacao",
            item_code,
            warehouse,
            Decimal("5"),
            as_of_date=RECEPCION,
        )

    assert cost == Decimal("50")
    assert rate == Decimal("10")
