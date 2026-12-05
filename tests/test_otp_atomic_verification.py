# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1696: el OTP se reclama y consume intentos de forma atómica.

Bajo concurrencia, un mismo código solo puede validarse una vez y cada
intento fallido ocupa exactamente un cupo del límite persistido.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError

from cacao_accounting import create_app
from cacao_accounting.auth import device_verification
from cacao_accounting.auth.device_verification import OTP_MAX_ATTEMPTS, generar_otp, validar_otp
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, OtpVerification, User, database

WORKERS = 6


@pytest.fixture
def otp_atomic_scenario(tmp_path):
    """Create a file-backed SQLite app so concurrent sessions see one row."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'otp-atomic.sqlite'}",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6]

    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                User(
                    id=f"otp-{suffix}",
                    user=f"otp-{suffix}",
                    name="Usuario OTP",
                    password=b"unused",
                    active=True,
                ),
            ]
        )
        database.session.commit()
        ids = {"user": f"otp-{suffix}"}

    yield app, ids

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _issue_code(app, user_id: str) -> str:
    """Issue and persist one pending OTP for the user."""
    with app.app_context():
        code = generar_otp(user_id)
        database.session.commit()
        return code


def _run_concurrently(app, user_id: str, codes: list[str]) -> list[bool]:
    """Validate each code once concurrently and retry only SQLite lock failures."""
    start = Barrier(len(codes))

    def attempt(code: str) -> bool | None:
        with app.app_context():
            try:
                start.wait(timeout=20)
                result = validar_otp(user_id, code)
                database.session.commit()
                return result
            except OperationalError as exc:
                if "locked" not in str(exc).lower():
                    raise
                database.session.rollback()
                return None
            finally:
                database.session.remove()

    with ThreadPoolExecutor(max_workers=len(codes)) as workers:
        concurrent_outcomes = list(workers.map(attempt, codes))

    outcomes = []
    for index, outcome in enumerate(concurrent_outcomes):
        if outcome is None:
            outcome = _retry_locked(lambda code=codes[index]: _validate_and_commit(app, user_id, code))
        outcomes.append(outcome)
    return outcomes


def _validate_and_commit(app, user_id: str, code: str) -> bool:
    """Retry one failed SQLite transaction without replaying successful requests."""
    with app.app_context():
        try:
            result = validar_otp(user_id, code)
            database.session.commit()
            return result
        finally:
            database.session.remove()


# pylint: disable=protected-access  # The race barrier wraps the digest seam.
def _sync_digest_after_read(monkeypatch, workers: int) -> None:
    """Pause the first validation from each worker after its read."""
    barrier = Barrier(workers)
    calls_lock = Lock()
    calls = 0
    original = device_verification._otp_digest

    def synchronized(user_id: str, purpose: str, code: str) -> str:
        nonlocal calls
        digest = original(user_id, purpose, code)
        with calls_lock:
            synchronize = calls < workers
            calls += 1
        if synchronize:
            barrier.wait(timeout=20)
        return digest

    monkeypatch.setattr(device_verification, "_otp_digest", synchronized)


def _retry_locked(callable_, attempts: int = 5):
    """Retry one rolled-back SQLite transaction after a transient lock."""
    for attempt in range(attempts):
        try:
            return callable_()
        except OperationalError as exc:  # pragma: no cover - depends on scheduler
            if "locked" not in str(exc).lower():
                raise
            if attempt == attempts - 1:
                raise
    raise AssertionError("El reintento agotado debe propagar la última excepción de SQLite.")


# pylint: disable=redefined-outer-name  # pytest injects the scenario fixture by name.
def test_concurrent_validations_accept_the_code_only_once(otp_atomic_scenario, monkeypatch):
    """Two or more simultaneous correct validations cannot all succeed."""
    app, ids = otp_atomic_scenario
    code = _issue_code(app, ids["user"])
    _sync_digest_after_read(monkeypatch, WORKERS)

    outcomes = _run_concurrently(app, ids["user"], [code] * WORKERS)

    assert outcomes.count(True) == 1
    assert outcomes.count(False) == WORKERS - 1
    with app.app_context():
        registro = database.session.execute(database.select(OtpVerification).filter_by(user_id=ids["user"])).scalar_one()
        assert registro.attempts == 1
        assert registro.consumed is True


# pylint: disable=redefined-outer-name  # pytest injects the scenario fixture by name.
def test_concurrent_wrong_attempts_consume_the_persisted_limit(otp_atomic_scenario, monkeypatch):
    """Parallel wrong attempts reach the limit and block the valid code."""
    app, ids = otp_atomic_scenario
    code = _issue_code(app, ids["user"])
    wrong = "000000" if code != "000000" else "111111"
    _sync_digest_after_read(monkeypatch, WORKERS)

    outcomes = _run_concurrently(app, ids["user"], [wrong] * WORKERS)

    assert outcomes.count(True) == 0
    with app.app_context():
        registro = database.session.execute(database.select(OtpVerification).filter_by(user_id=ids["user"])).scalar_one()
        assert registro.attempts == OTP_MAX_ATTEMPTS
        assert registro.consumed is True
        assert validar_otp(ids["user"], code) is False
        database.session.commit()
        database.session.refresh(registro)
        assert registro.attempts == OTP_MAX_ATTEMPTS
        assert registro.consumed is True
