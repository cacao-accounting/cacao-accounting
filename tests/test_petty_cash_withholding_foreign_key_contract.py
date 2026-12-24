# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""La migración completa las FK de retención de caja chica (#contrato-1898).

Las revisiones 20261221_0002/0005 crearon columnas de retención sin las
claves foráneas que declaran los modelos; esta cadena agrega las cuatro
restricciones faltantes, preserva datos y es reversible.
"""

from __future__ import annotations

import sqlite3

import sqlalchemy as sa

from cacao_accounting import alembic, create_app
from cacao_accounting.database import database

_TARGETS = (
    ("petty_cash_expense", "withholding_account_id", "accounts"),
    ("petty_cash_expense", "withholding_tax_rule_id", "tax_rule"),
    ("petty_cash_expense_tax_line", "account_id", "accounts"),
    ("petty_cash_expense_tax_line", "tax_rule_id", "tax_rule"),
)


def _firmas(uri: str) -> set[tuple[tuple[str, ...], str, tuple[str, ...]]]:
    """Firmas de FK presentes en las dos tablas de caja chica.

    Usa un engine efímero: el engine de la app puede retener reflejos de
    esquema previos a los rebuilds batch de Alembic dentro del mismo proceso.
    """
    engine = sa.create_engine(uri)
    try:
        inspector = sa.inspect(engine)
        firmas: set[tuple[tuple[str, ...], str, tuple[str, ...]]] = set()
        for tabla, columna, referencia in _TARGETS:
            for foreign_key in inspector.get_foreign_keys(tabla):
                columnas = tuple(foreign_key.get("constrained_columns") or ())
                if columna in columnas:
                    firmas.add(
                        ((columna,), str(foreign_key.get("referred_table")), tuple(foreign_key.get("referred_columns") or ()))
                    )
        return firmas
    finally:
        engine.dispose()


def _esperadas() -> set[tuple[tuple[str, ...], str, tuple[str, ...]]]:
    """Firmas que los modelos declaran para las columnas de retención."""
    return {((columna,), referencia, ("id",)) for _, columna, referencia in _TARGETS}


def _esquema_previo(uri: str) -> None:
    """Crea el estado que dejaron 0002/0005: columnas de retención sin FK."""
    engine = sa.create_engine(uri)
    with engine.begin() as connection:
        # Tablas mínimas exigidas por la cadena al subir desde el baseline
        # (ver test_migracion_cuenta_landed_cost de test_migration_chain).
        for tabla in (
            "party",
            "purchase_order",
            "purchase_invoice",
            "purchase_receipt",
            "import_landed_cost",
            "import_landed_cost_charge",
            "purchase_invoice_item",
        ):
            connection.exec_driver_sql(f"CREATE TABLE {tabla} (id VARCHAR(26) PRIMARY KEY)")
        connection.exec_driver_sql(
            "CREATE TABLE company_default_account (id VARCHAR(26) PRIMARY KEY, company VARCHAR(10) UNIQUE NOT NULL)"
        )
        connection.exec_driver_sql(
            "ALTER TABLE import_landed_cost ADD COLUMN purchase_invoice_id VARCHAR(26) NOT NULL DEFAULT 'legacy-invoice'"
        )
        connection.exec_driver_sql("CREATE TABLE accounts (id VARCHAR(26) PRIMARY KEY)")
        connection.exec_driver_sql("CREATE TABLE tax_rule (id VARCHAR(26) PRIMARY KEY)")
        connection.exec_driver_sql("CREATE TABLE petty_cash_account (id VARCHAR(26) PRIMARY KEY)")
        connection.exec_driver_sql(
            "CREATE TABLE petty_cash_expense ("
            "id VARCHAR(26) PRIMARY KEY, petty_cash_id VARCHAR(26) NOT NULL, "
            "concept VARCHAR(255) NOT NULL, expense_account_code VARCHAR(50) NOT NULL, "
            "taxable_base NUMERIC, withholding_amount NUMERIC, net_cash_amount NUMERIC, "
            "withholding_account_id VARCHAR(26), withholding_tax_rule_id VARCHAR(26))"
        )
        connection.exec_driver_sql(
            "CREATE TABLE petty_cash_expense_tax_line ("
            "id VARCHAR(26) PRIMARY KEY, expense_id VARCHAR(26) NOT NULL, "
            "tax_rule_id VARCHAR(26), concept VARCHAR(100) NOT NULL, "
            "base_amount NUMERIC, rate NUMERIC, amount NUMERIC, account_id VARCHAR(26), "
            "is_included BOOLEAN NOT NULL, is_exempt BOOLEAN NOT NULL)"
        )
        connection.execute(sa.table("accounts", sa.column("id")).insert().values([{"id": "cuenta-1"}, {"id": "cuenta-2"}]))
        connection.execute(sa.table("tax_rule", sa.column("id")).insert().values(id="regla-1"))
        connection.execute(sa.table("petty_cash_account", sa.column("id")).insert().values(id="pc-1"))
        connection.execute(
            sa.table(
                "petty_cash_expense",
                sa.column("id"),
                sa.column("petty_cash_id"),
                sa.column("concept"),
                sa.column("expense_account_code"),
                sa.column("withholding_account_id"),
                sa.column("withholding_tax_rule_id"),
            )
            .insert()
            .values(
                id="gasto-1",
                petty_cash_id="pc-1",
                concept="Pasajes",
                expense_account_code="51.01",
                withholding_account_id="cuenta-1",
                withholding_tax_rule_id="regla-1",
            )
        )
        connection.execute(
            sa.table(
                "petty_cash_expense_tax_line",
                sa.column("id"),
                sa.column("expense_id"),
                sa.column("account_id"),
                sa.column("tax_rule_id"),
                sa.column("concept"),
                sa.column("is_included"),
                sa.column("is_exempt"),
            )
            .insert()
            .values(
                id="linea-1",
                expense_id="gasto-1",
                account_id="cuenta-2",
                tax_rule_id="regla-1",
                concept="IVA",
                is_included=False,
                is_exempt=False,
            )
        )
    engine.dispose()


def test_migracion_fk_retencion_completa_contrato_y_preserva_datos(tmp_path):
    """Las cuatro FK se agregan, sobreviven a idempotencia y conservan datos."""
    uri = f"sqlite:///{tmp_path / 'withholding-fk.sqlite'}"
    app = create_app(
        {
            "SQLALCHEMY_DATABASE_URI": uri,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "withholding-fk-test",
        }
    )
    _esquema_previo(uri)

    with app.app_context():
        heads = alembic.script_directory.get_heads()
        alembic.stamp("20260809_0001")
        alembic.upgrade("head")
        assert {script.revision for script in alembic.current()} == set(heads)
        assert _esperadas() <= _firmas(uri)

        # Datos de evidencia intactos tras las restricciones nuevas.
        with database.engine.connect() as connection:
            gasto = connection.execute(
                sa.text("SELECT withholding_account_id, withholding_tax_rule_id FROM petty_cash_expense WHERE id='gasto-1'")
            ).one()
            linea = connection.execute(
                sa.text("SELECT account_id, tax_rule_id FROM petty_cash_expense_tax_line WHERE id='linea-1'")
            ).one()
        assert tuple(gasto) == ("cuenta-1", "regla-1")
        assert tuple(linea) == ("cuenta-2", "regla-1")

        # Round-trip: idempotencia de upgrade y reversa conservando evidencia.
        alembic.upgrade("head")
        assert _esperadas() <= _firmas(uri)
        alembic.downgrade("20261221_0006")
        assert not _esperadas() & _firmas(uri)
        with database.engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM petty_cash_expense_tax_line")).scalar_one() == 1
            assert connection.execute(sa.text("SELECT count(*) FROM petty_cash_expense")).scalar_one() == 1
        alembic.upgrade("head")
        assert _esperadas() <= _firmas(uri)
        with database.engine.connect() as connection:
            assert connection.execute(sa.text("SELECT count(*) FROM petty_cash_expense_tax_line")).scalar_one() == 1
            assert connection.execute(sa.text("SELECT count(*) FROM petty_cash_expense")).scalar_one() == 1

        database.session.remove()
        database.engine.dispose()


def test_migracion_fk_sobre_tablas_ausentes_es_inocua(tmp_path):
    """Si las tablas no existen la revisión no falla ni crea tablas."""
    uri = f"sqlite:///{tmp_path / 'fk-inocua.sqlite'}"
    app = create_app(
        {
            "SQLALCHEMY_DATABASE_URI": uri,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "fk-inocua-test",
        }
    )
    with app.app_context():
        database.create_all()
        with database.engine.begin() as connection:
            for tabla in ("petty_cash_expense", "petty_cash_expense_tax_line"):
                connection.exec_driver_sql(f"DROP TABLE {tabla}")

        alembic.stamp("20261221_0006")
        alembic.upgrade("head")
        tablas = set(sa.inspect(database.engine).get_table_names())
        assert "petty_cash_expense" not in tablas
        assert "petty_cash_expense_tax_line" not in tablas
        assert {script.revision for script in alembic.current()} == set(alembic.script_directory.get_heads())
        database.session.remove()
        database.engine.dispose()


def test_restricciones_rechazan_huerfanos(tmp_path):
    """Con las FK aplicadas el motor rechaza referencias inexistentes."""
    ruta = tmp_path / "fk-huerfanos.sqlite"
    uri = f"sqlite:///{ruta}"
    app = create_app(
        {
            "SQLALCHEMY_DATABASE_URI": uri,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "fk-huerfanos-test",
        }
    )
    _esquema_previo(uri)
    with app.app_context():
        alembic.stamp("20260809_0001")
        alembic.upgrade("head")
    database.engine.dispose()

    # El nivel de base de datos es el que aplica RESTRICT; se verifica con una
    # conexión directa para que el driver imponga la FK (SQLite exige PRAGMA).
    conexion = sqlite3.connect(ruta)
    try:
        conexion.execute("PRAGMA foreign_keys=ON")
        with __import__("pytest").raises(sqlite3.IntegrityError):
            conexion.execute(
                "INSERT INTO petty_cash_expense (id, petty_cash_id, concept, expense_account_code, withholding_account_id) "
                "VALUES ('gasto-2', 'pc-1', 'Copias', '51.01', 'inexistente')"
            )
        conexion.execute(
            "INSERT INTO petty_cash_expense (id, petty_cash_id, concept, expense_account_code, withholding_account_id) "
            "VALUES ('gasto-3', 'pc-1', 'Fotocopias', '51.01', 'cuenta-1')"
        )
        conexion.commit()
        huerfanos = conexion.execute(
            "SELECT count(*) FROM petty_cash_expense e LEFT JOIN accounts a ON e.withholding_account_id = a.id "
            "WHERE e.withholding_account_id IS NOT NULL AND a.id IS NULL"
        ).fetchone()[0]
    finally:
        conexion.close()
    assert huerfanos == 0
