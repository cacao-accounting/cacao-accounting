# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Importing an account serializes parent validation with hierarchy edits."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import event

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Accounts, Currency, Entity, database
from cacao_accounting.default_scope import lock_default_scope
from cacao_accounting.imports.adapters.chart_of_accounts import ChartOfAccountsAdapter

pytestmark = pytest.mark.database


def _database_uri(tmp_path) -> str:
    """Usa SQLite temporal o el motor externo dedicado de CI."""
    uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    if uri.startswith("sqlite"):
        return f"sqlite:///{tmp_path / 'accounts.sqlite'}"
    if os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true y una base dedicada.")
    return uri


def test_import_waits_for_parent_demotion_and_rejects_child(tmp_path):  # pylint: disable=too-many-locals,too-many-statements
    """A second transaction must observe a committed demotion before import."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": _database_uri(tmp_path),
            "SQLALCHEMY_ENGINE_OPTIONS": {"pool_size": 4, "max_overflow": 0},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "MODO_ESCRITORIO": True,
        }
    )
    sufijo = uuid4().hex[:6].upper()
    company = f"AC-{sufijo}"
    currency_code = sufijo[:3]
    parent_code = f"PARENT-{sufijo}"
    child_code = f"CHILD-{sufijo}"
    with app.app_context():
        database.create_all()
        database.session.add(Currency(code=currency_code, name="Test", decimals=2, active=True))
        database.session.flush()
        database.session.add(
            Entity(
                code=company,
                name="Cacao",
                company_name=f"Cacao {company} SA",
                tax_id=f"J-{company}",
                currency=currency_code,
                enabled=True,
            )
        )
        database.session.flush()
        database.session.add(Accounts(entity=company, code=parent_code, name="Grupo", group=True, active=True, enabled=True))
        database.session.commit()

    demoted = Event()
    release = Event()
    lock_attempted = Event()

    def demote_parent():
        with app.app_context():
            try:
                lock_default_scope("account_hierarchy", company)
                parent = database.session.execute(
                    database.select(Accounts).filter_by(entity=company, code=parent_code)
                ).scalar_one()
                parent.group = False
                database.session.flush()
                demoted.set()
                assert release.wait(timeout=10)
                database.session.commit()
            finally:
                database.session.remove()

    def import_child():
        with app.app_context():
            try:
                child = Accounts(entity=company, code=child_code, name="Hija", parent=parent_code, group=False)
                ChartOfAccountsAdapter().persist_document(child)
                database.session.commit()
                return "created"
            except ValueError:
                database.session.rollback()
                return "rejected"
            finally:
                database.session.remove()

    with app.app_context():
        engine = database.engine

    def observe_lock_attempt(_connection, _cursor, statement, _parameters, _context, _executemany):
        normalized = statement.strip().lower()
        if normalized == "begin immediate" or (normalized.startswith("insert") and "default_scope_lock" in normalized):
            lock_attempted.set()

    listener_installed = False
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(demote_parent)
            assert demoted.wait(timeout=10)
            event.listen(engine, "before_cursor_execute", observe_lock_attempt)
            listener_installed = True
            second = workers.submit(import_child)
            assert lock_attempted.wait(timeout=10), "the import did not attempt to acquire the hierarchy lock"
            try:
                second.result(timeout=0.5)
                finished_early = True
            except FutureTimeoutError:
                finished_early = False
            release.set()
            first.result(timeout=10)
            assert second.result(timeout=10) == "rejected"
        assert not finished_early
        with app.app_context():
            assert (
                database.session.execute(
                    database.select(Accounts).filter_by(entity=company, code=child_code)
                ).scalar_one_or_none()
                is None
            )
            assert (
                database.session.execute(database.select(Accounts).filter_by(entity=company, code=parent_code))
                .scalar_one()
                .group
                is False
            )
    finally:
        release.set()
        if listener_installed:
            event.remove(engine, "before_cursor_execute", observe_lock_attempt)
        with app.app_context():
            database.session.rollback()
            database.session.execute(database.delete(Accounts).filter_by(entity=company))
            database.session.execute(database.delete(Entity).filter_by(code=company))
            database.session.execute(database.delete(Currency).filter_by(code=currency_code))
            database.session.commit()
            database.session.remove()
            database.engine.dispose()
