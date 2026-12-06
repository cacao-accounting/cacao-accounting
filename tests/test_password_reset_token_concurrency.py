# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2187: la emisión concurrente deja un único token de recuperación vigente."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Barrier, Event, Thread, current_thread
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from cacao_accounting import create_app
from cacao_accounting.auth import device_verification
from cacao_accounting.auth.device_verification import generar_token_recuperacion, validar_token_recuperacion
from cacao_accounting.config import configuracion
from cacao_accounting.database import PasswordResetToken, User, database


def test_emisiones_concurrentes_conservan_un_solo_token(tmp_path):
    """Dos solicitudes simultáneas se serializan y solo el último enlace sirve."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'reset-token.sqlite'}",
            "SQLALCHEMY_ENGINE_OPTIONS": {"pool_size": 4, "max_overflow": 0, "connect_args": {"timeout": 30}},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    user_id = f"reset-{uuid4().hex[:8]}"
    with app.app_context():
        database.create_all()
        database.session.add(User(id=user_id, user=user_id, name="Usuario", password=b"x", active=True))
        database.session.commit()

    barrier = Barrier(2, timeout=30)

    with ThreadPoolExecutor(max_workers=2) as workers:
        tokens = list(workers.map(lambda _: _issue_token(app, user_id, barrier), range(2)))

    _assert_single_active_token(app, user_id, tokens)


def _issue_token(app, user_id: str, barrier: Barrier | None = None) -> str:
    """Issue and commit one recovery token in an independent app context."""
    with app.app_context():
        try:
            if barrier is not None:
                barrier.wait(timeout=10)
            token = generar_token_recuperacion(user_id)
            database.session.commit()
            return token
        finally:
            database.session.remove()


def _assert_single_active_token(app, user_id: str, tokens: list[str]) -> None:
    """Assert each concurrent issuance is unique and exactly one link remains usable."""
    assert len(set(tokens)) == 2
    with app.app_context():
        active = database.session.scalars(database.select(PasswordResetToken).filter_by(user_id=user_id, consumed=False)).all()
        assert len(active) == 1
        assert sum(validar_token_recuperacion(token) is not None for token in tokens) == 1
        database.session.commit()


@dataclass
class _PostgresLockCoordinator:
    """Pause the first PostgreSQL issuer while the second requests the same lock."""

    original_lock: Any
    first_thread: Thread | None = None
    first_locked: Event = field(default_factory=Event)
    release_first: Event = field(default_factory=Event)
    second_attempting: Event = field(default_factory=Event)
    second_acquired: Event = field(default_factory=Event)

    def observe(self, user_id: str) -> None:
        """Wait around the real locking operation to make its blocking observable."""
        thread = current_thread()
        if self.first_thread is None:
            self.first_thread = thread
            self.original_lock(user_id)
            self.first_locked.set()
            if not self.release_first.wait(timeout=30):
                raise RuntimeError("El primer emisor no fue liberado a tiempo.")
            return
        if thread is self.first_thread:
            self.original_lock(user_id)
            return
        self.second_attempting.set()
        self.original_lock(user_id)
        self.second_acquired.set()


@pytest.mark.database
def test_emisiones_concurrentes_en_postgresql_bloquean_al_segundo(monkeypatch):
    """El segundo emisor no avanza hasta que el primero confirma su token."""
    uri = str(configuracion.get("SQLALCHEMY_DATABASE_URI", ""))
    if not uri.startswith("postgresql"):
        pytest.skip("La carrera de emisión requiere PostgreSQL.")
    if os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true.")

    schema_name = f"reset_race_{uuid4().hex[:12]}"
    bootstrap_engine = create_engine(uri)
    with bootstrap_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))
    engine_options: Any = {
        "pool_size": 2,
        "max_overflow": 0,
        "connect_args": {"options": f"-csearch_path={schema_name}"},
    }
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": uri,
            "SQLALCHEMY_ENGINE_OPTIONS": cast(Any, engine_options),
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    user_id = f"reset-{uuid4().hex[:8]}"
    coordinator = _PostgresLockCoordinator(device_verification._lock_secret_issuance)  # pylint: disable=protected-access
    monkeypatch.setattr(device_verification, "_lock_secret_issuance", coordinator.observe)
    try:
        with app.app_context():
            database.create_all()
            database.session.add(User(id=user_id, user=user_id, name="Usuario", password=b"x", active=True))
            database.session.commit()
            database.session.remove()

        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(_issue_token, app, user_id)
            assert coordinator.first_locked.wait(timeout=15)
            second = workers.submit(_issue_token, app, user_id)
            assert coordinator.second_attempting.wait(timeout=15)
            assert not coordinator.second_acquired.wait(timeout=0.5)
            coordinator.release_first.set()
            tokens = [first.result(timeout=30), second.result(timeout=30)]

        _assert_single_active_token(app, user_id, tokens)
    finally:
        coordinator.release_first.set()
        with app.app_context():
            database.session.remove()
            database.engine.dispose()
        with bootstrap_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
        bootstrap_engine.dispose()
