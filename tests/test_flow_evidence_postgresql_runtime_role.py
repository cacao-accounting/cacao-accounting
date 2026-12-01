# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Verify PostgreSQL runtime privileges for append-only flow evidence (#923)."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError

_FLOW_EVIDENCE_TABLES = (
    "document_relation",
    "purchase_reconciliation",
    "purchase_reconciliation_item",
    "purchase_invoice_receipt_allocation",
    "purchase_receipt_return_allocation",
    "purchase_credit_note_allocation",
)
_FLOW_EVIDENCE_FIELDS = {
    "document_relation": "qty",
    "purchase_reconciliation": "matched_amount",
    "purchase_reconciliation_item": "matched_qty",
    "purchase_invoice_receipt_allocation": "invoice_amount",
    "purchase_receipt_return_allocation": "qty",
    "purchase_credit_note_allocation": "amount",
}


def _postgres_urls() -> tuple[URL, URL]:
    """Read isolated owner/runtime connection URLs or skip without PostgreSQL credentials."""
    owner_url = os.environ.get("CACAO_TEST_PG_OWNER_URL")
    runtime_url = os.environ.get("CACAO_TEST_PG_RUNTIME_URL")
    if not owner_url or not runtime_url:
        pytest.skip("Set CACAO_TEST_PG_OWNER_URL and CACAO_TEST_PG_RUNTIME_URL for PostgreSQL role checks")

    owner = make_url(owner_url)
    runtime = make_url(runtime_url)
    if not owner.drivername.startswith("postgresql") or not runtime.drivername.startswith("postgresql"):
        pytest.fail("Both PostgreSQL role-check URLs must use a PostgreSQL driver")
    if (owner.host, owner.port, owner.database) != (runtime.host, runtime.port, runtime.database):
        pytest.fail("Owner and runtime URLs must target the same isolated PostgreSQL database")
    if not (owner.database or "").startswith("cacao_test_"):
        pytest.fail("Use an isolated PostgreSQL database whose name starts with 'cacao_test_'")
    return owner, runtime


def _qualified_name(connection, schema: str, table: str) -> str:
    """Quote the schema and protected table name for direct privilege probes."""
    preparer = connection.dialect.identifier_preparer
    return f"{preparer.quote(schema)}.{preparer.quote(table)}"


def _assert_permission_denied(connection, statement: str) -> None:
    """Require PostgreSQL's permission-denied SQLSTATE rather than another failure."""
    savepoint = connection.begin_nested()
    try:
        connection.execute(text(statement))
    except DBAPIError as error:
        savepoint.rollback()
        original = error.orig
        sqlstate = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
        assert sqlstate == "42501", f"Expected permission denied (42501), received {sqlstate!r}"
    else:
        savepoint.rollback()
        pytest.fail(f"Runtime role unexpectedly executed: {statement}")


def test_flow_evidence_runtime_role_has_minimal_postgresql_privileges() -> None:
    """Runtime can read/append evidence but cannot rewrite or remove protected rows."""
    owner_url, runtime_url = _postgres_urls()
    owner_engine = create_engine(owner_url, pool_pre_ping=True)
    runtime_engine = create_engine(runtime_url, pool_pre_ping=True)
    try:
        with owner_engine.connect() as owner_connection:
            table_metadata = owner_connection.execute(
                text("""
                    SELECT namespace.nspname, relation.relname, owner.rolname
                    FROM pg_class AS relation
                    JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                    JOIN pg_roles AS owner ON owner.oid = relation.relowner
                    WHERE relation.relkind IN ('r', 'p')
                      AND relation.relname = ANY(:table_names)
                    """),
                {"table_names": list(_FLOW_EVIDENCE_TABLES)},
            ).all()

        tables = {table: (schema, owner) for schema, table, owner in table_metadata}
        assert set(tables) == set(_FLOW_EVIDENCE_TABLES), "Run create_all before the role privilege test"

        with runtime_engine.begin() as runtime_connection:
            role = runtime_connection.execute(
                text("SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user")
            ).one()
            assert role.rolsuper is False

            for table in _FLOW_EVIDENCE_TABLES:
                schema, table_owner = tables[table]
                qualified = _qualified_name(runtime_connection, schema, table)
                assert role.current_user != table_owner
                assert not runtime_connection.scalar(
                    text("SELECT pg_has_role(current_user, :owner_name, 'MEMBER')"),
                    {"owner_name": table_owner},
                ), f"Runtime role inherits table-owner privileges for {table}"
                assert not runtime_connection.scalar(
                    text("SELECT has_schema_privilege(current_user, :schema_name, 'CREATE')"),
                    {"schema_name": schema},
                ), f"Runtime role can create objects in {schema}"

                assert runtime_connection.scalar(text(f"SELECT count(*) FROM {qualified}")) >= 0
                runtime_connection.execute(text(f"INSERT INTO {qualified} (id) SELECT 'role-probe' WHERE FALSE"))
                evidence_field = _FLOW_EVIDENCE_FIELDS[table]
                _assert_permission_denied(
                    runtime_connection,
                    f"UPDATE {qualified} SET {evidence_field} = {evidence_field} WHERE FALSE",
                )
                _assert_permission_denied(runtime_connection, f"DELETE FROM {qualified} WHERE FALSE")
                _assert_permission_denied(runtime_connection, f"TRUNCATE TABLE {qualified}")
                assert runtime_connection.scalar(
                    text("SELECT has_column_privilege(current_user, :table_name, 'status', 'UPDATE')"),
                    {"table_name": f'"{schema}"."{table}"'},
                )
    finally:
        owner_engine.dispose()
        runtime_engine.dispose()
