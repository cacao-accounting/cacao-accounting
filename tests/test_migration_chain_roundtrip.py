# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Migraciones del esquema compatibles con bases existentes (#1898, #2686)."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from datetime import date
from decimal import Decimal

from cacao_accounting import alembic, create_app
from cacao_accounting.database import (
    Entity,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostChargeClosure,
    ImportLandedCostChargeTarget,
    database,
)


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
        assert heads == ["20261221_0003"]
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


def test_migracion_cierre_sobre_esquema_completo_preserva_cargos(tmp_path):
    """A real prior schema upgrades, round-trips and refuses to discard closure evidence."""
    app = create_app(
        {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'closure-migration.sqlite'}",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "closure-migration-test",
        }
    )
    with app.app_context():
        database.create_all()
        company = Entity(code="QA01", name="QA", company_name="QA", tax_id="QA01", enabled=True)
        landed = ImportLandedCost(company="QA01", document_type="import_landed_cost", allocation_method="by_value")
        database.session.add_all([company, landed])
        database.session.flush()
        charge = ImportLandedCostCharge(
            import_landed_cost_id=landed.id,
            concept="Flete",
            charge_type="charge",
            amount=Decimal("100"),
            accounting_treatment="capitalizable_inventory_cost",
        )
        database.session.add(charge)
        database.session.commit()
        charge_id = str(charge.id)
        expected_checks = {
            check["name"]
            for check in sa.inspect(database.engine).get_check_constraints(ImportLandedCostChargeClosure.__tablename__)
        }
        with database.engine.begin() as connection:
            ImportLandedCostChargeClosure.__table__.drop(connection)
            ImportLandedCostChargeTarget.__table__.drop(connection)

        alembic.stamp("20261218_0002")
        alembic.upgrade("head")
        inspector = sa.inspect(database.engine)
        target_table = ImportLandedCostChargeTarget.__table__
        assert {column["name"] for column in inspector.get_columns(target_table.name)} == {
            column.name for column in target_table.columns
        }
        assert {index["name"] for index in inspector.get_indexes(target_table.name)} == {
            index.name for index in target_table.indexes
        }
        target_columns = {column["name"]: column for column in inspector.get_columns(target_table.name)}
        assert all(target_columns[column.name]["nullable"] == column.nullable for column in target_table.columns)
        target_fks = {
            (fk["constrained_columns"][0], fk["referred_table"], fk["referred_columns"][0])
            for fk in inspector.get_foreign_keys(target_table.name)
        }
        expected_target_fks = {
            (foreign_key.parent.name, foreign_key.column.table.name, foreign_key.column.name)
            for foreign_key in target_table.foreign_keys
        }
        assert target_fks == expected_target_fks
        table = ImportLandedCostChargeClosure.__table__
        assert {column["name"] for column in inspector.get_columns(table.name)} == {column.name for column in table.columns}
        assert {index["name"] for index in inspector.get_indexes(table.name)} == {index.name for index in table.indexes}
        actual_columns = {column["name"]: column for column in inspector.get_columns(table.name)}
        assert all(actual_columns[column.name]["nullable"] == column.nullable for column in table.columns)
        actual_fks = {
            (fk["constrained_columns"][0], fk["referred_table"], fk["referred_columns"][0])
            for fk in inspector.get_foreign_keys(table.name)
        }
        expected_fks = {
            (foreign_key.parent.name, foreign_key.column.table.name, foreign_key.column.name)
            for foreign_key in table.foreign_keys
        }
        assert actual_fks == expected_fks
        assert {check["name"] for check in inspector.get_check_constraints(table.name)} == expected_checks
        assert database.session.get(ImportLandedCostCharge, charge_id).amount == Decimal("100")

        alembic.downgrade("20261218_0002")
        assert table.name not in sa.inspect(database.engine).get_table_names()
        alembic.upgrade("head")
        database.session.add(
            ImportLandedCostChargeClosure(
                company="QA01",
                charge_id=charge_id,
                posting_date=date(2026, 5, 20),
                invoice_lines_snapshot="[]",
                recognized_base_amount=Decimal("100"),
                invoiced_base_amount=Decimal("150"),
                adjustment_base_amount=Decimal("50"),
            )
        )
        database.session.commit()
        with pytest.raises(RuntimeError, match="closure documents exist"):
            alembic.downgrade("20261218_0002")
        assert (
            database.session.execute(sa.select(sa.func.count()).select_from(ImportLandedCostChargeClosure)).scalar_one() == 1
        )
        assert database.session.get(ImportLandedCostCharge, charge_id).amount == Decimal("100")
        database.session.remove()
        database.engine.dispose()
