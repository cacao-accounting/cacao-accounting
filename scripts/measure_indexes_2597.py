"""Medición reproducible de Fase C (#2597) sobre SQLite real.

Uso: PYTHONPATH=. python scripts/measure_indexes_2597.py

Crea una base desechable desde los modelos, siembra gl_entry y mide el plan, el
tiempo de consultas representativas y el costo de escritura antes y después de
los índices de cobertura de FKs del gl_entry.
"""

import os
import statistics
import time
from datetime import date, timedelta

os.environ.setdefault("CACAO_TEST", "True")

from sqlalchemy import create_engine, text  # noqa: E402

from cacao_accounting.database import database  # noqa: E402

FILAS = 100_000
DB = "/root/pytest-tmp/measure-2597.sqlite"

INDICES = {
    "ix_gl_entry_party_id": "CREATE INDEX ix_gl_entry_party_id ON gl_entry (party_id)",
    "ix_gl_entry_accounting_period_id": "CREATE INDEX ix_gl_entry_accounting_period_id ON gl_entry (accounting_period_id)",
    "ix_gl_entry_fiscal_year_id": "CREATE INDEX ix_gl_entry_fiscal_year_id ON gl_entry (fiscal_year_id)",
    "ix_gl_entry_company_cost_center": "CREATE INDEX ix_gl_entry_company_cost_center ON gl_entry (company, cost_center_code)",
    "ix_gl_entry_reference_open_item_id": (
        "CREATE INDEX ix_gl_entry_reference_open_item_id ON gl_entry (reference_open_item_id)"
    ),
}

CONSULTAS = {
    "party por id (FK)": "SELECT count(*) FROM gl_entry WHERE party_id = 'P000000000000000000000042'",
    "party por par tipo+id": (
        "SELECT count(*) FROM gl_entry WHERE party_type='customer' AND party_id='P000000000000000000000042'"
    ),
    "periodo (FK)": "SELECT count(*) FROM gl_entry WHERE accounting_period_id='PER0000000000000000000003'",
    "ejercicio (FK)": "SELECT count(*) FROM gl_entry WHERE fiscal_year_id='FY2026'",
    "centro de costo compuesto": "SELECT count(*) FROM gl_entry WHERE company='cacao' AND cost_center_code='CC2'",
    "partida abierta (FK)": "SELECT count(*) FROM gl_entry WHERE reference_open_item_id='OI000000000000000000000123'",
}


def _fila(i, prefijo="GL"):
    """Construye una fila sintética de gl_entry con distribución sesgada."""
    return {
        "id": f"{prefijo}{i:024d}",
        "posting_date": (date(2026, 1, 1) + timedelta(days=i % 365)).isoformat(),
        "company": "cacao",
        "voucher_type": "sales_invoice",
        "voucher_id": f"V{i % 5000:024d}",
        "account_id": f"A{i % 200:024d}",
        "account_code": f"{i % 200:04d}",
        "ledger_id": f"L{i % 4:024d}",
        "debit": f"{i % 997 + 1}.50000000",
        "credit": "0.00000000",
        "party_type": "customer" if i % 2 else "supplier",
        "party_id": f"P{i % 300:024d}",
        "accounting_period_id": f"PER{i % 12:024d}",
        "fiscal_year_id": "FY2026",
        "cost_center_code": f"CC{i % 5}",
        "reference_open_item_id": f"OI{i % 1000:024d}",
        "is_advance": 0,
        "is_fiscal_year_closing": 0,
        "is_reversal": 0,
        "is_cancelled": 0,
        "created": "2026-01-01 00:00:00.000000",
    }


def _insertar(connection, filas):
    """Inserta filas por el mismo contrato de columnas."""
    connection.execute(
        text(
            "INSERT INTO gl_entry (id, posting_date, company, voucher_type, voucher_id, account_id, account_code, "
            "ledger_id, debit, credit, party_type, party_id, accounting_period_id, fiscal_year_id, cost_center_code, "
            "reference_open_item_id, is_advance, is_fiscal_year_closing, is_reversal, is_cancelled, created) VALUES "
            "(:id, :posting_date, :company, :voucher_type, :voucher_id, :account_id, "
            ":account_code, :ledger_id, :debit, :credit, :party_type, :party_id, :accounting_period_id, :fiscal_year_id, "
            ":cost_center_code, :reference_open_item_id, :is_advance, :is_fiscal_year_closing, :is_reversal, :is_cancelled, "
            ":created)"
        ),
        filas,
    )


def medir(c, sql):
    """Devuelve el plan y la mediana de tiempo de una consulta."""
    plan = [row[-1] for row in c.execute(text(f"EXPLAIN QUERY PLAN {sql}"))]
    tiempos = []
    for _ in range(7):
        inicio = time.perf_counter()
        c.execute(text(sql)).scalar()
        tiempos.append(time.perf_counter() - inicio)
    return plan, statistics.median(tiempos)


def _medir_escritura(connection, base):
    """Mide la inserción de 10.000 filas con el esquema vigente."""
    inicio = time.perf_counter()
    _insertar(connection, [_fila(base + i, "GLX") for i in range(10_000)])
    return time.perf_counter() - inicio


def main():
    """Ejecuta la medición completa antes/después."""
    engine = create_engine(f"sqlite:///{DB}")
    database.metadata.create_all(engine)

    with engine.begin() as c:
        c.execute(text("PRAGMA foreign_keys=OFF"))
        c.execute(text("DELETE FROM gl_entry"))
        _insertar(c, [_fila(i) for i in range(FILAS)])
        # El esquema ya declara estos índices: se retiran para medir el «antes».
        for nombre in INDICES:
            c.execute(text(f"DROP INDEX IF EXISTS {nombre}"))

    with engine.begin() as c:
        escritura_antes = _medir_escritura(c, 1_000_000)

    with engine.connect() as c:
        print("=== ANTES ===")
        antes = {nombre: medir(c, sql) for nombre, sql in CONSULTAS.items()}
        for nombre, (plan, mediana) in antes.items():
            print(f"{nombre}: {mediana * 1000:.2f} ms | {plan}")

    with engine.begin() as c:
        for ddl in INDICES.values():
            c.execute(text(ddl))
        c.execute(text("ANALYZE"))

    with engine.begin() as c:
        escritura_despues = _medir_escritura(c, 2_000_000)

    with engine.connect() as c:
        print("\n=== DESPUES ===")
        for nombre, sql in CONSULTAS.items():
            plan, mediana = medir(c, sql)
            previa = antes[nombre][1]
            print(f"{nombre}: {mediana * 1000:.2f} ms (antes {previa * 1000:.2f}) | {plan}")

    print(
        f"\nEscritura de 10.000 filas: antes {escritura_antes * 1000:.1f} ms, "
        f"despues {escritura_despues * 1000:.1f} ms"
    )
    engine.dispose()


if __name__ == "__main__":
    main()
