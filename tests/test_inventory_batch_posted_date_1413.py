# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1413: la disponibilidad de lote se valida al corte de la fecha del movimiento.

`_validate_batch` ignoraba ``posting_date`` al sumar el saldo del lote, de modo
que una salida retroactiva podía respaldarse con existencias recibidas después de
la fecha contable del movimiento. El validador ahora recibe la fecha del movimiento
y solo considera los movimientos con ``posting_date`` previo o igual al corte.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting.database import Batch, Item, StockLedgerEntry, database
from cacao_accounting.inventario.service import InventoryServiceError, validate_batch_serial

MENSAJE_SALDO_INSUFICIENTE = "El lote no tiene saldo suficiente en la bodega de salida."


def _articulo(code: str) -> Item:
    """Artículo inventariable con control de lote."""
    return Item(
        code=code,
        name=f"Artículo {code}",
        item_type="goods",
        is_stock_item=True,
        has_batch=True,
        default_uom="UND",
    )


def _sembrar(app, inbound_date: date, qty: Decimal = Decimal("10")) -> dict[str, str]:
    """Crea el artículo, el lote y la entrada inicial dentro de la fecha indicada."""
    sufijo = uuid4().hex[:6].upper()
    codigo = f"SKU-LOT-{sufijo}"
    with app.app_context():
        database.session.add(_articulo(codigo))
        database.session.flush()
        lote = Batch(batch_no=f"LOTE-{sufijo}", item_code=codigo, is_active=True)
        database.session.add(lote)
        database.session.flush()
        database.session.add(
            StockLedgerEntry(
                company="cacao",
                posting_date=inbound_date,
                item_code=codigo,
                warehouse="BOD01",
                qty_change=qty,
                voucher_type="purchase_receipt",
                voucher_id=f"RC-{sufijo}",
                batch_id=lote.id,
            )
        )
        database.session.commit()
        return {"item": codigo, "lote": lote.id}


def _limpiar(app, datos: dict[str, str]) -> None:
    """Remove only the stock evidence and master rows created by this case."""
    with app.app_context():
        database.session.execute(database.delete(StockLedgerEntry).where(StockLedgerEntry.batch_id == datos["lote"]))
        database.session.execute(database.delete(Batch).where(Batch.id == datos["lote"]))
        database.session.execute(database.delete(Item).where(Item.code == datos["item"]))
        database.session.commit()


def _linea(item_code: str, lote: str, qty: Decimal = Decimal("1")) -> SimpleNamespace:
    """Línea mínima que consume el validador de lote/serial."""
    return SimpleNamespace(
        item_code=item_code,
        batch_id=lote,
        qty=qty,
        uom="UND",
        qty_in_base_uom=qty,
    )


def test_salida_retroactiva_rechazada_con_entrada_posterior_a_la_fecha(app, entorno_contable) -> None:
    """Una salida anterior a la entrada del lote no puede consumir saldo futuro (#1413)."""
    del entorno_contable
    datos = _sembrar(app, inbound_date=date(2026, 11, 10))

    try:
        with app.app_context():
            with pytest.raises(InventoryServiceError) as error:
                validate_batch_serial(
                    _linea(datos["item"], datos["lote"]),
                    outgoing=True,
                    warehouse="BOD01",
                    posting_date=date(2026, 11, 1),
                )
        assert str(error.value) == MENSAJE_SALDO_INSUFICIENTE
    finally:
        _limpiar(app, datos)


def test_salida_valida_con_entrada_previa_a_la_fecha(app, entorno_contable) -> None:
    """Una salida con entrada previa al corte consume el saldo disponible (#1413)."""
    del entorno_contable
    datos = _sembrar(app, inbound_date=date(2026, 11, 1))

    try:
        with app.app_context():
            validate_batch_serial(
                _linea(datos["item"], datos["lote"]),
                outgoing=True,
                warehouse="BOD01",
                posting_date=date(2026, 11, 1),
            )
    finally:
        _limpiar(app, datos)
