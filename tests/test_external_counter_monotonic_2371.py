# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2371: last_used del contador externo es un máximo monotónico.

Dos sesiones cargan el contador con el mismo valor. La primera registra un
número mayor y confirma; la segunda, con el objeto desfasado, registra un
número menor. El contador no puede retroceder.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    Entity,
    ExternalCounter,
    ExternalNumberUsage,
    database,
)
from cacao_accounting.document_identifiers import _register_external_number


@pytest.mark.database
# pylint: disable=too-many-locals,too-many-statements
def test_last_used_no_retrocede_con_commit_invertido(tmp_path):
    """El contador conserva el mayor número aunque la transacción tardía sea menor."""
    configured = str(configuracion.get("SQLALCHEMY_DATABASE_URI", ""))
    if os.environ.get("CHECK_DATABASE", "").strip().lower() in {"1", "true", "yes", "on"} and not configured.startswith(
        "sqlite:"
    ):
        uri = configured
    else:
        uri = f"sqlite:///{tmp_path / 'external-counter-2371.sqlite'}"
    settings = {
        **configuracion,
        "SQLALCHEMY_DATABASE_URI": uri,
        "SQLALCHEMY_ENGINE_OPTIONS": {"pool_size": 4, "max_overflow": 0},
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "WTF_CSRF_ENABLED": False,
        "TESTING": True,
    }
    app = create_app(settings)
    suffix = uuid4().hex[:6].upper()
    company = f"C{suffix}"
    currency = f"N{suffix}"
    with app.app_context():
        database.create_all()
        database.session.add(Currency(code=currency, name="Moneda 2371", decimals=2, active=True, default=False))
        database.session.add(
            Entity(
                code=company,
                name=f"Compañía {suffix}",
                company_name=f"Compañía {suffix} SA",
                tax_id=f"J-{suffix}",
                currency=currency,
                enabled=True,
            )
        )
        database.session.flush()
        counter = ExternalCounter(company=company, name="Facturas", prefix="INV-", last_used=10, is_active=True)
        database.session.add(counter)
        database.session.commit()
        counter_id = counter.id

    both_loaded = Barrier(2, timeout=20)
    first_committed = Event()
    results: dict[str, str] = {}

    def worker(role: str, number: str) -> None:
        with app.app_context():
            try:
                counter = database.session.get(ExternalCounter, counter_id)
                both_loaded.wait(timeout=15)
                if role == "second":
                    assert first_committed.wait(timeout=15)
                _register_external_number(
                    counter=counter,
                    external_number=number,
                    entity_type="sales_invoice",
                    entity_id=f"{role}-{number}",
                )
                database.session.commit()
                results[role] = "registrado"
                if role == "first":
                    first_committed.set()
            # La excepción queda en el resultado para reportar el estado del worker al padre.
            except Exception as exc:  # pylint: disable=broad-exception-caught
                database.session.rollback()
                results[role] = repr(exc)
                if role == "first":
                    first_committed.set()
            finally:
                database.session.remove()

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(lambda args: worker(*args), [("first", "INV-15"), ("second", "INV-12")]))
    finally:
        with app.app_context():
            database.session.remove()
            database.engine.dispose()

    assert results == {"first": "registrado", "second": "registrado"}, results
    with app.app_context():
        database.session.expire_all()
        counter = database.session.get(ExternalCounter, counter_id)
        assert counter is not None
        assert counter.last_used == 15
        assert counter.next_suggested == 16
        usados = {
            row.external_number
            for row in database.session.execute(database.select(ExternalNumberUsage).filter_by(external_counter_id=counter_id))
            .scalars()
            .all()
        }
        assert len(usados) == 2
        assert usados == {"INV-15", "INV-12"}
        assert f"INV-{counter.next_suggested}" not in usados
        database.session.remove()
        database.engine.dispose()
