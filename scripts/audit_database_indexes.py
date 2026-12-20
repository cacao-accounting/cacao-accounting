# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Auditoría reproducible y de solo lectura de los índices del esquema (#2597).

Clasifica los índices declarados en la metadata SQLAlchemy:

* ``exact_duplicate``: índice no único cuyas columnas coinciden exactamente con
  la PK o un UNIQUE global. Es candidato inequívoco a eliminación.
* ``prefix_candidate``: índice cuyas columnas son prefijo de otro índice. NO es
  una eliminación autorizada: requiere medición con consultas reales.
* ``fk_uncovered``: FK sin ningún índice cuyo prefijo inicial cubra sus
  columnas; se prioriza por tabla según el issue.

Con ``--database-url`` se compara además la metadata con el esquema físico de
un motor real (solo lectura de catálogos). Uso:

    python scripts/audit_database_indexes.py
    python scripts/audit_database_indexes.py --database-url sqlite:////tmp/cacao.sqlite

Devuelve código 1 si encuentra duplicados exactos, para usarlo como guardia.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import sys
from collections import defaultdict

os.environ.setdefault("CACAO_TEST", "True")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from sqlalchemy import inspect  # noqa: E402

from cacao_accounting.database import database  # noqa: E402


def _columns(index) -> tuple[str, ...]:
    return tuple(column.name for column in index.columns)


def _is_exact_duplicate(index, columns: tuple[str, ...], primary: tuple[str, ...], uniques: set) -> bool:
    """Indica si un índice no único duplica exactamente una clave existente."""
    return not index.unique and (columns == primary or columns in uniques)


def _prefix_candidates(table_name: str, indexes: list) -> list[tuple]:
    """Devuelve los índices que son prefijo estricto de otro índice de tabla."""
    candidates = []
    for index in indexes:
        columns = _columns(index)
        for other in indexes:
            other_columns = _columns(other)
            if index is not other and len(columns) < len(other_columns) and other_columns[: len(columns)] == columns:
                candidates.append((table_name, index.name, columns, other.name, other_columns))
    return candidates


def _uncovered_foreign_keys(table, declared: set[tuple[str, ...]], primary: tuple[str, ...]) -> list[tuple]:
    """Devuelve las claves foráneas sin un índice cuyo prefijo las cubra."""
    uncovered = []
    for foreign_key in table.foreign_key_constraints:
        columns = tuple(element.parent.name for element in foreign_key.elements)
        covered = any(index_columns[: len(columns)] == columns for index_columns in declared)
        covered = covered or columns[:1] == primary[:1]
        if not covered:
            uncovered.append((table.name, foreign_key.referred_table.name, columns))
    return uncovered


def classify(metadata) -> dict[str, list]:
    """Clasifica índices de la metadata sin modificar el esquema."""
    result: dict[str, list] = {"exact_duplicate": [], "prefix_candidate": [], "fk_uncovered": []}
    for table in metadata.tables.values():
        primary = tuple(column.name for column in table.primary_key.columns)
        uniques = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        declared = {_columns(index) for index in table.indexes}
        indexes = list(table.indexes)
        for index in indexes:
            columns = _columns(index)
            if _is_exact_duplicate(index, columns, primary, uniques):
                result["exact_duplicate"].append((table.name, index.name, columns))
        result["prefix_candidate"].extend(_prefix_candidates(table.name, indexes))
        result["fk_uncovered"].extend(_uncovered_foreign_keys(table, declared, primary))
    return result


_TRUNCATED_NAME = re.compile(r"^(.*)_[0-9a-f]{4}$")


def _same_index_name(declared: str, physical: str) -> bool:
    """Compara nombres tolerando el truncado con hash de PostgreSQL."""
    if declared == physical:
        return True
    match = _TRUNCATED_NAME.match(physical)
    return bool(match and len(physical) >= 55 and declared.startswith(match.group(1)))


def physical_indexes(database_url: str) -> dict[str, set[str]]:
    """Lee los índices físicos de un motor real (catálogo, solo lectura)."""
    from sqlalchemy import create_engine

    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        report = {}
        if engine.dialect.name == "sqlite":
            # La reflexión de SQLAlchemy omite índices parciales en SQLite;
            # PRAGMA index_list es la fuente física completa.
            with engine.connect() as connection:
                for table in inspector.get_table_names():
                    rows = connection.exec_driver_sql(f'PRAGMA index_list("{table}")')
                    report[table] = {row[1] for row in rows}
            return report
        for table in inspector.get_table_names():
            # Un UNIQUE puede materializarse como índice del catálogo o como
            # restricción aparte según el motor; se consideran ambos.
            names = {index["name"] for index in inspector.get_indexes(table) if index.get("name")}
            names |= {constraint["name"] for constraint in inspector.get_unique_constraints(table) if constraint.get("name")}
            report[table] = names
        return report
    finally:
        engine.dispose()


def main() -> int:
    """Imprime el inventario clasificado y devuelve 1 ante duplicados exactos."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", help="Motor real a inspeccionar (solo lectura de catálogos).")
    parser.add_argument(
        "--max-list",
        type=int,
        default=20,
        help="Máximo de entradas detalladas por categoría.",
    )
    arguments = parser.parse_args()

    metadata = database.metadata
    total_indexes = sum(len(table.indexes) for table in metadata.tables.values())
    classified = classify(metadata)

    print(f"tablas: {len(metadata.tables)}")
    print(f"indices explicitos en metadata: {total_indexes}")
    for category in ("exact_duplicate", "prefix_candidate", "fk_uncovered"):
        entries = classified[category]
        print(f"\n{category}: {len(entries)}")
        for entry in entries[: arguments.max_list]:
            print("  ", entry)
        if len(entries) > arguments.max_list:
            print(f"   ... {len(entries) - arguments.max_list} más")

    if arguments.database_url:
        physical = physical_indexes(arguments.database_url)
        metadata_names = defaultdict(set)
        for table in metadata.tables.values():
            metadata_names[table.name] = {index.name for index in table.indexes}
        print(f"\nmotor: {arguments.database_url}")
        print(f"tablas fisicas: {len(physical)}")
        for table in sorted(set(metadata_names) & set(physical)):
            # PostgreSQL (63) trunca identificadores largos agregando un
            # sufijo de hash: el nombre físico no es idéntico.
            only_metadata = {
                name
                for name in metadata_names[table]
                if not any(_same_index_name(name, physical_name) for physical_name in physical[table])
            }
            if only_metadata:
                print(f"  {table}: declarados y no presentes -> {sorted(only_metadata)}")

    return 1 if classified["exact_duplicate"] else 0


if __name__ == "__main__":
    sys.exit(main())
