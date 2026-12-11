# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Banco reproducible para medir el costo de la capa decimal exacta en SQLite.

Uso:
    python scripts/benchmark_decimal_sqlite.py --rows 10000 100000
    python scripts/benchmark_decimal_sqlite.py --rows 1000000 --window

Compara una tabla con ``ExactNumeric`` (texto canónico + funciones Python)
contra una tabla de control con ``Numeric`` nativo de SQLite (REAL) para
cuantificar el costo de la exactitud. La tabla de control es solo una
referencia de rendimiento: sus sumas no son exactas.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
import time
import tracemalloc
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Column, Integer, MetaData, Numeric, Table, create_engine, func, select

from cacao_accounting.database.decimal import ExactNumeric


def _rows(total: int):
    """Genera filas deterministas con signos alternados y escala de ocho."""
    for index in range(1, total + 1):
        amount = (Decimal(index % 100000) / Decimal(100)).quantize(Decimal("0.00000001"))
        if index % 3 == 0:
            amount = -amount
        yield {"id": index, "amount": amount, "qty": Decimal(index % 1000)}


def _create_table(engine, exacto: bool) -> Table:
    metadata = MetaData()
    tipo = ExactNumeric(24, 8) if exacto else Numeric(24, 8)
    table = Table(
        "benchmark_exacto" if exacto else "benchmark_nativo",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("amount", tipo, nullable=False),
        Column("qty", tipo, nullable=False),
    )
    metadata.create_all(engine)
    return table


def _insert_contiguous(engine, table: Table, rows: int, batch: int = 5000) -> float:
    """Inserta por lotes contiguos sin recalcular la secuencia desde cero."""
    inicio = time.perf_counter()
    generador = _rows(rows)
    with engine.begin() as connection:
        while True:
            lote = []
            for _ in range(batch):
                try:
                    lote.append(next(generador))
                except StopIteration:
                    break
            if not lote:
                break
            connection.execute(table.insert(), lote)
    return time.perf_counter() - inicio


def _medir(connection, consulta, repeticiones: int = 3) -> float:
    """Devuelve la mediana en segundos de una consulta."""
    tiempos = []
    for _ in range(repeticiones):
        inicio = time.perf_counter()
        connection.execute(consulta).all()
        tiempos.append(time.perf_counter() - inicio)
    return statistics.median(tiempos)


def _benchmark(engine, nombre: str, exacto: bool, rows: int, con_ventana: bool) -> dict:
    table = _create_table(engine, exacto)
    insercion = _insert_contiguous(engine, table, rows)
    with engine.connect() as connection:
        agregado = _medir(connection, select(func.sum(table.c.amount)))
        agrupado = _medir(
            connection,
            select(table.c.qty, func.sum(table.c.amount)).group_by(table.c.qty).order_by(table.c.qty),
        )
        filtro = _medir(connection, select(func.count()).where(table.c.amount > 0))
        orden = _medir(connection, select(table.c.amount).order_by(table.c.amount).limit(100))
        ventana = None
        if con_ventana:
            acumulado = func.sum(table.c.amount).over(order_by=table.c.id)
            ventana = _medir(connection, select(acumulado).order_by(table.c.id))
        # La memoria se mide en una pasada separada: tracemalloc distorsiona
        # materialmente los tiempos de las funciones Python por fila.
        tracemalloc.start()
        connection.execute(select(func.sum(table.c.amount))).all()
        _, pico = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    tamano = os.path.getsize(engine.url.database) if engine.url.database and engine.url.database != ":memory:" else 0
    return {
        "tabla": nombre,
        "filas": rows,
        "insercion_s": round(insercion, 3),
        "sum_s": round(agregado, 3),
        "sum_agrupado_s": round(agrupado, 3),
        "filtro_s": round(filtro, 3),
        "orden_s": round(orden, 3),
        "ventana_s": None if ventana is None else round(ventana, 3),
        "tamano_mb": round(tamano / (1024 * 1024), 2) if tamano else None,
        "pico_memoria_mb": round(pico / (1024 * 1024), 2),
    }


def main() -> None:
    """Ejecuta el benchmark para los tamaños solicitados e imprime JSON por línea."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, nargs="+", default=[10000, 100000])
    parser.add_argument("--window", action="store_true", help="Incluye la suma de ventana (saldo acumulado).")
    parser.add_argument("--keep", action="store_true", help="Conserva la base temporal para inspección.")
    args = parser.parse_args()

    for rows in args.rows:
        with tempfile.TemporaryDirectory() as directory:
            ruta = Path(directory) / "benchmark.sqlite"
            engine = create_engine(f"sqlite:///{ruta.as_posix()}")
            try:
                resultados = [
                    _benchmark(engine, "ExactNumeric", True, rows, args.window),
                    _benchmark(engine, "Numeric nativo (REAL)", False, rows, args.window),
                ]
            finally:
                engine.dispose()
            for resultado in resultados:
                print(json.dumps(resultado, ensure_ascii=False))
            if args.keep:
                destino = Path.cwd() / "benchmark.sqlite"
                destino.write_bytes(ruta.read_bytes())


if __name__ == "__main__":
    main()
