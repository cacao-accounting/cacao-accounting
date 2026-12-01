# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2364: la cancelación real de lote conserva saldo y evidencia append-only.

Contrato de orden intra-día documentado para el saldo diario del lote:
``StockLedgerEntry.posting_time`` es anulable y ninguna ruta de contabilización
lo asigna; ``created`` y ``id`` son datos técnicos sin contrato contable de
precedencia. Por tanto, los movimientos con igual ``posting_date`` se netean
sin inventar un orden. Modificar esa política exige primero evidencia de orden
auditable y una decisión separada (#2343).
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import PostingError, cancel_document
from cacao_accounting.database import (
    Batch,
    Book,
    DocumentTransition,
    Entity,
    StockBin,
    StockEntry,
    StockEntryItem,
    StockLedgerBookEntry,
    StockLedgerEntry,
    StockValuationLayer,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.ledger_queries import exclude_cancelled_stock_entries


def _movimiento(*, sufijo: str, numero: str, proposito: str, dia: date, cantidad: str, lote_id: str) -> StockEntry:
    """Crea un movimiento aprobado con línea y evidencia de lote."""
    entrada = StockEntry(
        company="cacao",
        purpose=proposito,
        posting_date=dia,
        document_no=f"{numero}-{sufijo}",
        status="submitted",
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        total_amount=Decimal(cantidad) * Decimal("10"),
    )
    if proposito == "material_receipt":
        entrada.to_warehouse = "BOD01"
    else:
        entrada.from_warehouse = "BOD01"
    database.session.add(entrada)
    database.session.flush()
    database.session.add(
        StockEntryItem(
            stock_entry_id=entrada.id,
            item_code="ART01",
            qty=Decimal(cantidad),
            qty_in_base_uom=Decimal(cantidad),
            uom="UND",
            basic_rate=Decimal("10"),
            amount=Decimal(cantidad) * Decimal("10"),
            batch_id=lote_id,
            source_warehouse=entrada.from_warehouse,
            target_warehouse=entrada.to_warehouse,
        )
    )
    return entrada


def _sle(*, movimiento: StockEntry, cantidad: str, dia: date, lote_id: str, saldo: str, valor: str) -> StockLedgerEntry:
    """Construye un movimiento de Stock Ledger con saldo acumulado real."""
    movimiento_sle = StockLedgerEntry(
        posting_date=dia,
        item_code="ART01",
        warehouse="BOD01",
        company="cacao",
        qty_change=Decimal(cantidad),
        qty_after_transaction=Decimal(saldo),
        valuation_rate=Decimal("10"),
        stock_value_difference=Decimal(cantidad) * Decimal("10"),
        stock_value=Decimal(valor),
        voucher_type="stock_entry",
        voucher_id=movimiento.id,
        batch_id=lote_id,
        is_cancelled=False,
    )
    database.session.add(movimiento_sle)
    return movimiento_sle


def _capa(
    *, movimiento: StockEntry, cantidad: str, dia: date, lote_id: str, restante: str, valor_restante: str
) -> StockValuationLayer:
    """Construye una capa FIFO histórica del movimiento."""
    capa = StockValuationLayer(
        item_code="ART01",
        warehouse="BOD01",
        company="cacao",
        qty=Decimal(cantidad),
        rate=Decimal("10"),
        stock_value_difference=Decimal(cantidad) * Decimal("10"),
        remaining_qty=Decimal(restante),
        remaining_stock_value=Decimal(valor_restante),
        voucher_type="stock_entry",
        voucher_id=movimiento.id,
        posting_date=dia,
        batch_id=lote_id,
    )
    database.session.add(capa)
    return capa


def _secuencia(entorno, dia_salida: date) -> tuple[str, str, str, str, str]:
    """Persiste recepción, salida y segunda recepción del mismo lote."""
    with entorno.app.app_context():
        sufijo = uuid4().hex[:8]
        lote = Batch(item_code="ART01", batch_no=f"LOTE-{sufijo}", is_active=True)
        database.session.add(lote)
        database.session.flush()
        database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one().valuation_method = "fifo"
        recepcion_1 = _movimiento(
            sufijo=sufijo,
            numero="R1",
            proposito="material_receipt",
            dia=date(2026, 5, 1),
            cantidad="10",
            lote_id=lote.id,
        )
        salida = _movimiento(
            sufijo=sufijo,
            numero="I1",
            proposito="material_issue",
            dia=dia_salida,
            cantidad="5",
            lote_id=lote.id,
        )
        recepcion_2 = _movimiento(
            sufijo=sufijo,
            numero="R2",
            proposito="material_receipt",
            dia=date(2026, 5, 4),
            cantidad="10",
            lote_id=lote.id,
        )
        capa_1 = _capa(
            movimiento=recepcion_1,
            cantidad="10",
            dia=date(2026, 5, 1),
            lote_id=lote.id,
            restante="5",
            valor_restante="50",
        )
        capa_2 = _capa(
            movimiento=recepcion_2,
            cantidad="10",
            dia=date(2026, 5, 4),
            lote_id=lote.id,
            restante="10",
            valor_restante="100",
        )
        capa_salida = _capa(
            movimiento=salida,
            cantidad="-5",
            dia=dia_salida,
            lote_id=lote.id,
            restante="0",
            valor_restante="0",
        )
        capa_salida.consumed_layers = json.dumps([{"layer_id": capa_1.id, "qty": "5", "rate": "10"}])
        sle_1 = _sle(
            movimiento=recepcion_1,
            cantidad="10",
            dia=date(2026, 5, 1),
            lote_id=lote.id,
            saldo="10",
            valor="100",
        )
        sle_salida = _sle(movimiento=salida, cantidad="-5", dia=dia_salida, lote_id=lote.id, saldo="5", valor="50")
        sle_2 = _sle(
            movimiento=recepcion_2,
            cantidad="10",
            dia=date(2026, 5, 4),
            lote_id=lote.id,
            saldo="15",
            valor="150",
        )
        database.session.flush()
        libros = database.session.execute(database.select(Book).filter_by(entity="cacao", status="activo")).scalars().all()
        for movimiento_sle in (sle_1, sle_salida, sle_2):
            for libro in libros:
                database.session.add(
                    StockLedgerBookEntry(
                        stock_ledger_entry_id=movimiento_sle.id,
                        ledger_id=libro.id,
                        posting_date=movimiento_sle.posting_date,
                        book_currency="NIO",
                        book_amount=movimiento_sle.stock_value_difference,
                        exchange_rate=Decimal("1"),
                    )
                )
        database.session.add(
            StockBin(
                company="cacao",
                item_code="ART01",
                warehouse="BOD01",
                actual_qty=Decimal("15"),
                stock_value=Decimal("150"),
                valuation_rate=Decimal("10"),
            )
        )
        database.session.commit()
        assert all(
            row.posting_time is None
            for row in database.session.execute(
                database.select(StockLedgerEntry).filter(StockLedgerEntry.batch_id == lote.id)
            ).scalars()
        )
        return recepcion_1.id, salida.id, recepcion_2.id, capa_2.id, lote.id


def _saldo_lote(lote_id: str) -> tuple[Decimal, Decimal]:
    """Lee el saldo vigente del lote con el mismo filtro que los reportes."""
    consulta = exclude_cancelled_stock_entries(
        database.select(
            database.func.coalesce(database.func.sum(StockLedgerEntry.qty_change), 0),
            database.func.coalesce(database.func.sum(StockLedgerEntry.stock_value_difference), 0),
        ).where(StockLedgerEntry.batch_id == lote_id)
    )
    cantidad, valor = database.session.execute(consulta).one()
    return Decimal(str(cantidad)), Decimal(str(valor))


def _cancelar(entorno, movimiento_id: str) -> None:
    """Ejecuta el servicio real de cancelación con actor y alcance autorizado."""
    with entorno.app.app_context():
        movimiento = database.session.get(StockEntry, movimiento_id)
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(movimiento, actor.id):
            cancel_document(
                movimiento,
                reason="Regresión de cancelación de lote #2364",
                actor_user_id=actor.id,
                cancellation_date=movimiento.posting_date,
            )
        database.session.commit()


@pytest.mark.parametrize(
    "dia_salida",
    [date(2026, 5, 1), date(2026, 5, 2)],
    ids=["salida-misma-fecha-que-R1", "salida-dia-posterior"],
)
def test_cancelar_recepcion_posterior_con_salida_anterior_revierte_y_concilia(entorno_contable_aislado, dia_salida):
    """La segunda recepción se cancela sin afectar la salida previa ni reescribir evidencia."""
    app = entorno_contable_aislado.app
    recepcion_1_id, salida_id, recepcion_2_id, capa_2_id, lote_id = _secuencia(entorno_contable_aislado, dia_salida)
    with app.app_context():
        original_sle = database.session.execute(
            database.select(StockLedgerEntry).filter_by(voucher_id=recepcion_2_id)
        ).scalar_one()
        original_capa = database.session.get(StockValuationLayer, capa_2_id)
        snapshot_sle = (original_sle.qty_change, original_sle.stock_value_difference, original_sle.is_cancelled)
        snapshot_capa = (original_capa.qty, original_capa.stock_value_difference, original_capa.remaining_qty)
        original_sle_id = original_sle.id

    _cancelar(entorno_contable_aislado, recepcion_2_id)

    with app.app_context():
        database.session.expire_all()
        assert database.session.get(StockEntry, recepcion_2_id).docstatus == 2
        assert database.session.get(StockEntry, recepcion_1_id).docstatus == 1
        assert database.session.get(StockEntry, salida_id).docstatus == 1
        original = database.session.get(StockLedgerEntry, original_sle_id)
        assert (original.qty_change, original.stock_value_difference) == snapshot_sle[:2]
        assert original.is_cancelled is True
        capa_original = database.session.get(StockValuationLayer, capa_2_id)
        assert (capa_original.qty, capa_original.stock_value_difference, capa_original.remaining_qty) == snapshot_capa

        reversa_sle = database.session.execute(
            database.select(StockLedgerEntry).filter_by(voucher_id=recepcion_2_id, is_cancelled=False)
        ).scalar_one()
        assert Decimal(str(reversa_sle.qty_change)) == Decimal("-10")
        assert Decimal(str(reversa_sle.stock_value_difference)) == Decimal("-100")
        assert reversa_sle.is_reversal is True
        assert reversa_sle.reversal_of == original_sle_id
        assert reversa_sle.id != original_sle_id
        reversos_libro = (
            database.session.execute(database.select(StockLedgerBookEntry).filter_by(stock_ledger_entry_id=reversa_sle.id))
            .scalars()
            .all()
        )
        assert len(reversos_libro) == 2
        assert all(Decimal(str(row.book_amount)) == Decimal("-100") for row in reversos_libro)
        reversa_capa = database.session.execute(
            database.select(StockValuationLayer).filter_by(voucher_id=recepcion_2_id, qty=Decimal("-10"))
        ).scalar_one()
        assert reversa_capa.source_layer_id == capa_2_id
        assert reversa_capa.id != capa_2_id
        assert Decimal(str(reversa_capa.stock_value_difference)) == Decimal("-100")
        transicion = database.session.execute(
            database.select(DocumentTransition).filter_by(
                source_type="stock_entry",
                source_id=recepcion_2_id,
                transition_type="cancellation",
            )
        ).scalar_one()
        assert transicion.posting_date == date(2026, 5, 4)
        assert transicion.reason == "Regresión de cancelación de lote #2364"

        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert Decimal(str(bin_row.actual_qty)) == Decimal("5")
        assert Decimal(str(bin_row.stock_value)) == Decimal("50")
        assert _saldo_lote(lote_id) == (Decimal("5"), Decimal("50"))


@pytest.mark.parametrize("dia_salida", [date(2026, 5, 1), date(2026, 5, 2)], ids=["misma-fecha", "dia-posterior"])
def test_cancelar_recepcion_consumida_rechaza_sin_evidencia_parcial(entorno_contable_aislado, dia_salida):
    """La salida dependiente bloquea R1; igual fecha se netea sin inventar orden intra-día."""
    app = entorno_contable_aislado.app
    recepcion_1_id, _, _, _, lote_id = _secuencia(entorno_contable_aislado, dia_salida)
    with app.app_context():
        sle_antes = database.session.execute(database.select(StockLedgerEntry).filter_by(batch_id=lote_id)).scalars().all()
        capas_antes = (
            database.session.execute(database.select(StockValuationLayer).filter_by(batch_id=lote_id)).scalars().all()
        )
        snapshot_sle = [(row.id, row.qty_change, row.stock_value_difference, row.is_cancelled) for row in sle_antes]
        snapshot_capas = [(row.id, row.qty, row.stock_value_difference) for row in capas_antes]
        libros_antes = (
            database.session.execute(
                database.select(StockLedgerBookEntry).filter(
                    StockLedgerBookEntry.stock_ledger_entry_id.in_([row.id for row in sle_antes])
                )
            )
            .scalars()
            .all()
        )
        snapshot_libros = [(row.id, row.book_amount, row.ledger_id) for row in libros_antes]

        with pytest.raises(PostingError, match="efectos activos"):
            _cancelar(entorno_contable_aislado, recepcion_1_id)
        database.session.rollback()
        database.session.expire_all()

        assert database.session.get(StockEntry, recepcion_1_id).docstatus == 1
        sle_despues = database.session.execute(database.select(StockLedgerEntry).filter_by(batch_id=lote_id)).scalars().all()
        capas_despues = (
            database.session.execute(database.select(StockValuationLayer).filter_by(batch_id=lote_id)).scalars().all()
        )
        assert [(row.id, row.qty_change, row.stock_value_difference, row.is_cancelled) for row in sle_despues] == snapshot_sle
        assert [(row.id, row.qty, row.stock_value_difference) for row in capas_despues] == snapshot_capas
        libros_despues = (
            database.session.execute(
                database.select(StockLedgerBookEntry).filter(
                    StockLedgerBookEntry.stock_ledger_entry_id.in_([row.id for row in sle_despues])
                )
            )
            .scalars()
            .all()
        )
        assert [(row.id, row.book_amount, row.ledger_id) for row in libros_despues] == snapshot_libros
        transiciones = (
            database.session.execute(
                database.select(DocumentTransition).filter_by(
                    source_type="stock_entry",
                    source_id=recepcion_1_id,
                    transition_type="cancellation",
                )
            )
            .scalars()
            .all()
        )
        assert transiciones == []
        bin_row = database.session.execute(
            database.select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert Decimal(str(bin_row.actual_qty)) == Decimal("15")
        assert Decimal(str(bin_row.stock_value)) == Decimal("150")
