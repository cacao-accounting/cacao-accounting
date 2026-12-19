# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Migraciones del esquema compatibles con bases existentes (#1898, #2686)."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from cacao_accounting import alembic, create_app
from cacao_accounting.database import database


def test_migracion_cuenta_landed_cost_preserva_compania_y_reversa(tmp_path):
    """La nueva cuenta se agrega vacía, conserva datos y se puede revertir."""
    app = create_app(
        {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'landed-cost-migration.sqlite'}",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "landed-cost-migration-test",
        }
    )

    with app.app_context():
        with database.engine.begin() as connection:
            for table in (
                "accounts",
                "party",
                "purchase_order",
                "purchase_invoice",
                "purchase_receipt",
                "import_landed_cost",
                "import_landed_cost_charge",
                "purchase_invoice_item",
            ):
                connection.exec_driver_sql(f"CREATE TABLE {table} (id VARCHAR(26) PRIMARY KEY)")
            connection.exec_driver_sql(
                "CREATE TABLE company_default_account (id VARCHAR(26) PRIMARY KEY, company VARCHAR(10) UNIQUE NOT NULL)"
            )
            connection.exec_driver_sql("INSERT INTO accounts (id) VALUES ('bridge-lc')")
            purchase_order_table = sa.table("purchase_order", sa.column("id", sa.String()))
            connection.execute(purchase_order_table.insert().values(id="order-1"))
            connection.exec_driver_sql(
                "ALTER TABLE import_landed_cost ADD COLUMN purchase_invoice_id VARCHAR(26) NOT NULL DEFAULT 'legacy-invoice'"
            )
            landed_cost_table = sa.table(
                "import_landed_cost",
                sa.column("id", sa.String()),
                sa.column("purchase_invoice_id", sa.String()),
            )
            connection.execute(landed_cost_table.insert().values(id="landed-cost-1", purchase_invoice_id="legacy-invoice"))
            connection.exec_driver_sql("INSERT INTO company_default_account (id, company) VALUES ('defaults-1', 'QA01')")

        heads = alembic.script_directory.get_heads()
        assert heads == ["20261218_0002"]
        alembic.stamp("20260809_0001")
        alembic.upgrade("head")
        assert {script.revision for script in alembic.current()} == set(heads)
        columns = {column["name"] for column in sa.inspect(database.engine).get_columns("company_default_account")}
        assert "landed_cost_pending_account_id" in columns
        assert "purchase_order_id" in {
            column["name"] for column in sa.inspect(database.engine).get_columns("import_landed_cost")
        }
        assert "import_landed_cost_id" in {
            column["name"] for column in sa.inspect(database.engine).get_columns("purchase_receipt")
        }
        assert {"supplier_id", "support_reference"} <= {
            column["name"] for column in sa.inspect(database.engine).get_columns("import_landed_cost_charge")
        }
        assert "import_landed_cost_charge_id" in {
            column["name"] for column in sa.inspect(database.engine).get_columns("purchase_invoice_item")
        }
        assert "import_landed_cost_id" in {
            column["name"] for column in sa.inspect(database.engine).get_columns("purchase_invoice")
        }
        assert database.session.execute(sa.text("SELECT company FROM company_default_account")).scalar_one() == "QA01"
        assert (
            database.session.execute(sa.text("SELECT purchase_invoice_id FROM import_landed_cost")).scalar_one()
            == "legacy-invoice"
        )
        assert (
            database.session.execute(
                sa.text("SELECT landed_cost_pending_account_id FROM company_default_account")
            ).scalar_one()
            is None
        )

        landed_cost_table = sa.table(
            "import_landed_cost",
            sa.column("purchase_invoice_id", sa.String()),
            sa.column("purchase_order_id", sa.String()),
        )
        database.session.execute(landed_cost_table.update().values(purchase_invoice_id=None, purchase_order_id="order-1"))
        database.session.commit()
        with pytest.raises(RuntimeError, match="import_landed_cost.purchase_order_id contains data"):
            alembic.downgrade("20260809_0001")
        assert database.session.execute(sa.text("SELECT purchase_order_id FROM import_landed_cost")).scalar_one() == "order-1"
        database.session.execute(landed_cost_table.update().values(purchase_order_id=None))
        database.session.commit()
        with pytest.raises(RuntimeError, match="shipment has no source invoice"):
            alembic.downgrade("20260809_0001")
        assert {column["name"] for column in sa.inspect(database.engine).get_columns("purchase_receipt")} >= {
            "import_landed_cost_id"
        }
        database.session.execute(
            landed_cost_table.update().values(purchase_invoice_id="legacy-invoice", purchase_order_id=None)
        )
        database.session.commit()

        alembic.downgrade("20260809_0001")
        columns = {column["name"] for column in sa.inspect(database.engine).get_columns("company_default_account")}
        assert "landed_cost_pending_account_id" not in columns
        assert "purchase_order_id" not in {
            column["name"] for column in sa.inspect(database.engine).get_columns("import_landed_cost")
        }
        assert "import_landed_cost_id" not in {
            column["name"] for column in sa.inspect(database.engine).get_columns("purchase_receipt")
        }
        assert not {"supplier_id", "support_reference"} & {
            column["name"] for column in sa.inspect(database.engine).get_columns("import_landed_cost_charge")
        }
        assert "import_landed_cost_charge_id" not in {
            column["name"] for column in sa.inspect(database.engine).get_columns("purchase_invoice_item")
        }
        assert "import_landed_cost_id" not in {
            column["name"] for column in sa.inspect(database.engine).get_columns("purchase_invoice")
        }
        assert database.session.execute(sa.text("SELECT company FROM company_default_account")).scalar_one() == "QA01"
        alembic.downgrade("base")
        assert alembic.current() == ()
        database.session.remove()
        database.engine.dispose()
