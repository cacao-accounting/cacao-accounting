# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""La edición de tasas de cambio no colisiona con otra fila.

Escenario de negocio (issue #1763): el modelo impone unicidad por
(origen, destino, fecha), pero la ruta asignaba y confirmaba sin comprobar el
conflicto; IntegrityError terminaba en HTTP 500.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.contabilidad import routes as accounting_routes
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    Entity,
    ExchangeRate,
    ExchangeRevaluation,
    ExchangeRevaluationItem,
    GLEntry,
    Modules,
    User,
    database,
)


def _crear_app(database_uri: str = "sqlite://"):
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": database_uri,
            "SQLALCHEMY_ENGINE_OPTIONS": (
                {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
                if database_uri.startswith("sqlite")
                else {}
            ),
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Modules(module="accounting", default=False, enabled=True),
                Currency(code="USD", name="Dólar", decimals=2, active=True, default=False),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                User(
                    id="admin",
                    user="admin",
                    name="Administrador",
                    password=b"x",
                    active=True,
                    classification="admin",
                ),
            ]
        )
        database.session.flush()
        primera = ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36"), date=date(2026, 1, 10))
        segunda = ExchangeRate(origin="USD", destination="NIO", rate=Decimal("37"), date=date(2026, 1, 11))
        database.session.add_all([primera, segunda])
        database.session.commit()
        ids = {"primera": primera.id, "segunda": segunda.id}
    return application, ids


def _cliente(application):
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = "admin"
        session["_fresh"] = True
    return client


def _simular_conflicto_confirmado_despues_del_precheck(monkeypatch):
    """Model a concurrent winner while leaving the database constraint real."""
    original = accounting_routes._exchange_rate_conflicts
    precheck_was_stale = False

    def check_after_concurrent_write(*args, **kwargs):
        nonlocal precheck_was_stale
        if not precheck_was_stale:
            precheck_was_stale = True
            return False
        return original(*args, **kwargs)

    monkeypatch.setattr(accounting_routes, "_exchange_rate_conflicts", check_after_concurrent_write)


@pytest.fixture
def postgres_rate_app():
    """Crea una base PostgreSQL descartable para probar locks entre sesiones."""
    url = make_url(str(configuracion.get("SQLALCHEMY_DATABASE_URI", "")))
    if not url.drivername.startswith("postgresql"):
        pytest.skip("La carrera de edición y contabilización requiere PostgreSQL Tier 1.")
    if os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true y una base dedicada.")

    database_name = f"exchange_rate_{uuid4().hex[:10]}"
    admin_url = url.set(database="postgres")
    admin_engine = create_engine(admin_url)
    try:
        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f'CREATE DATABASE "{database_name}"'))
    finally:
        admin_engine.dispose()

    application = None
    try:
        application, ids = _crear_app(url.set(database=database_name).render_as_string(hide_password=False))
        yield application, ids
    finally:
        if application is not None:
            with application.app_context():
                database.session.remove()
                database.engine.dispose()
        admin_engine = create_engine(admin_url)
        try:
            with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                try:
                    connection.execute(
                        text(
                            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                            "WHERE datname = :database_name AND pid <> pg_backend_pid()"
                        ),
                        {"database_name": database_name},
                    )
                except ProgrammingError:
                    pass
                connection.execute(text(f'DROP DATABASE IF EXISTS "{database_name}"'))
        finally:
            admin_engine.dispose()


def test_edicion_duplicada_responde_formulario_y_conserva_filas():
    """#1763: el par y fecha de otra tasa se rechaza sin HTTP 500."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        respuesta = client.post(
            f"/accounting/exchange/{ids['primera']}/edit",
            data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-11"},
        )

        assert respuesta.status_code == 200
        assert "Ya existe una tasa de cambio para ese par de monedas y fecha." in respuesta.get_data(as_text=True)
        with application.app_context():
            primera = database.session.get(ExchangeRate, ids["primera"])
            segunda = database.session.get(ExchangeRate, ids["segunda"])
            assert primera is not None and primera.date == date(2026, 1, 10)
            assert primera.rate == Decimal("36.000000000")
            assert segunda is not None and segunda.rate == Decimal("37.000000000")
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_edicion_sin_colision_se_guarda():
    """#1763: cambiar a un par/fecha libre sigue funcionando."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        respuesta = client.post(
            f"/accounting/exchange/{ids['primera']}/edit",
            data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-12"},
        )

        assert respuesta.status_code == 302
        with application.app_context():
            primera = database.session.get(ExchangeRate, ids["primera"])
            assert primera is not None
            assert primera.date == date(2026, 1, 12)
            assert primera.rate == Decimal("38.000000000")
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_edicion_rechaza_tasa_usada_por_gl_en_fecha_posterior():
    """Una tasa permanece inmutable durante su intervalo histórico de vigencia."""
    application, ids = _crear_app()
    try:
        with application.app_context():
            database.session.add_all(
                [
                    GLEntry(
                        posting_date=date(2026, 1, 15),
                        company="cacao",
                        debit=Decimal("37"),
                        credit=Decimal("0"),
                        debit_in_account_currency=Decimal("1"),
                        account_currency="USD",
                        company_currency="NIO",
                        exchange_rate=Decimal("37"),
                        voucher_type="journal_entry",
                        voucher_id="posted-journal",
                    ),
                    GLEntry(
                        posting_date=date(2026, 1, 15),
                        company="cacao",
                        debit=Decimal("0"),
                        credit=Decimal("37"),
                        credit_in_account_currency=Decimal("37"),
                        account_currency="NIO",
                        company_currency="NIO",
                        exchange_rate=Decimal("1"),
                        voucher_type="journal_entry",
                        voucher_id="posted-journal",
                    ),
                ],
            )
            database.session.commit()

        response = _cliente(application).post(
            f"/accounting/exchange/{ids['segunda']}/edit",
            data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-12"},
        )

        assert response.status_code == 200
        assert "No se puede editar una tasa que ya fue utilizada en contabilidad" in response.get_data(as_text=True)
        with application.app_context():
            rate = database.session.get(ExchangeRate, ids["segunda"])
            assert rate is not None
            assert (rate.date, rate.rate) == (date(2026, 1, 11), Decimal("37.000000000"))
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_edicion_rechaza_tasa_usada_por_revaluacion_posterior():
    """El snapshot de tasa en una revaluación protege la fila histórica fuente."""
    application, ids = _crear_app()
    try:
        with application.app_context():
            run = ExchangeRevaluation(
                company="cacao",
                status="posted",
                docstatus=1,
                run_date=date(2026, 1, 15),
                month=1,
                year=2026,
                currency="NIO",
                document_no="EXR-2026-01",
            )
            database.session.add(run)
            database.session.flush()
            database.session.add(
                ExchangeRevaluationItem(
                    revaluation_id=run.id,
                    reference_type="sales_invoice",
                    reference_id="invoice-1",
                    original_currency_id="USD",
                    ledger_currency_id="NIO",
                    closing_rate=Decimal("37"),
                )
            )
            database.session.commit()

        response = _cliente(application).post(
            f"/accounting/exchange/{ids['segunda']}/edit",
            data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-12"},
        )

        assert response.status_code == 200
        assert "No se puede editar una tasa que ya fue utilizada en contabilidad" in response.get_data(as_text=True)
        with application.app_context():
            rate = database.session.get(ExchangeRate, ids["segunda"])
            assert rate is not None
            assert (rate.date, rate.rate) == (date(2026, 1, 11), Decimal("37.000000000"))
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_edicion_rechaza_tasa_usada_por_revaluacion_sin_run_date():
    """La fecha de posting conserva el uso histórico cuando run_date es nulo."""
    application, ids = _crear_app()
    try:
        with application.app_context():
            run = ExchangeRevaluation(
                company="cacao",
                status="posted",
                docstatus=1,
                run_date=None,
                posting_date=date(2026, 1, 15),
                month=1,
                year=2026,
                currency="NIO",
                document_no="EXR-LEGACY-2026-01",
            )
            database.session.add(run)
            database.session.flush()
            database.session.add(
                ExchangeRevaluationItem(
                    revaluation_id=run.id,
                    reference_type="sales_invoice",
                    reference_id="invoice-legacy",
                    original_currency_id="USD",
                    ledger_currency_id="NIO",
                    closing_rate=Decimal("37"),
                )
            )
            database.session.commit()

        response = _cliente(application).post(
            f"/accounting/exchange/{ids['segunda']}/edit",
            data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-12"},
        )

        assert response.status_code == 200
        assert "No se puede editar una tasa que ya fue utilizada en contabilidad" in response.get_data(as_text=True)
        with application.app_context():
            rate = database.session.get(ExchangeRate, ids["segunda"])
            assert rate is not None
            assert (rate.date, rate.rate) == (date(2026, 1, 11), Decimal("37.000000000"))
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_edicion_maneja_conflicto_ganado_tras_precheck(monkeypatch):
    """A stale precheck is resolved by the database constraint and returns the form."""
    application, ids = _crear_app()
    try:
        _simular_conflicto_confirmado_despues_del_precheck(monkeypatch)
        respuesta = _cliente(application).post(
            f"/accounting/exchange/{ids['primera']}/edit",
            data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-11"},
        )

        assert respuesta.status_code == 200
        assert "Ya existe una tasa de cambio para ese par de monedas y fecha." in respuesta.get_data(as_text=True)
        with application.app_context():
            primera = database.session.get(ExchangeRate, ids["primera"])
            segunda = database.session.get(ExchangeRate, ids["segunda"])
            assert primera is not None and primera.date == date(2026, 1, 10)
            assert primera.rate == Decimal("36.000000000")
            assert segunda is not None and segunda.rate == Decimal("37.000000000")
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_alta_duplicada_responde_formulario_y_conserva_filas():
    """El alta rechaza un par/fecha ocupado sin producir HTTP 500 ni reemplazar la tasa."""
    application, _ids = _crear_app()
    try:
        respuesta = _cliente(application).post(
            "/accounting/exchange/new",
            data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-10"},
        )

        assert respuesta.status_code == 200
        assert "Ya existe una tasa de cambio para ese par de monedas y fecha." in respuesta.get_data(as_text=True)
        with application.app_context():
            tasas = database.session.execute(database.select(ExchangeRate).order_by(ExchangeRate.date)).scalars().all()
            assert [(rate.date, rate.rate) for rate in tasas] == [
                (date(2026, 1, 10), Decimal("36.000000000")),
                (date(2026, 1, 11), Decimal("37.000000000")),
            ]
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_alta_maneja_conflicto_ganado_tras_precheck(monkeypatch):
    """A concurrent duplicate commit is reported without changing either rate."""
    application, _ids = _crear_app()
    try:
        _simular_conflicto_confirmado_despues_del_precheck(monkeypatch)
        respuesta = _cliente(application).post(
            "/accounting/exchange/new",
            data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-10"},
        )

        assert respuesta.status_code == 200
        assert "Ya existe una tasa de cambio para ese par de monedas y fecha." in respuesta.get_data(as_text=True)
        with application.app_context():
            tasas = database.session.execute(database.select(ExchangeRate).order_by(ExchangeRate.date)).scalars().all()
            assert [(rate.date, rate.rate) for rate in tasas] == [
                (date(2026, 1, 10), Decimal("36.000000000")),
                (date(2026, 1, 11), Decimal("37.000000000")),
            ]
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_alta_sin_colision_se_guarda():
    """El control positivo conserva el alta de tasas para un día libre."""
    application, _ids = _crear_app()
    try:
        respuesta = _cliente(application).post(
            "/accounting/exchange/new",
            data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-12"},
        )

        assert respuesta.status_code == 302
        with application.app_context():
            tasa = database.session.execute(
                database.select(ExchangeRate).filter_by(origin="USD", destination="NIO", date=date(2026, 1, 12))
            ).scalar_one()
            assert tasa.rate == Decimal("38.000000000")
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


@pytest.mark.database
def test_posting_y_edicion_se_serializan_sobre_la_tasa_usada(postgres_rate_app):
    """La edición espera al posting y luego ve su snapshot antes de mutar (#546)."""
    from cacao_accounting.contabilidad.posting_service import _lookup_exchange_rate_details

    application, ids = postgres_rate_app

    rate_selected = threading.Event()
    editor_started = threading.Event()
    editor_done = threading.Event()
    release_posting = threading.Event()
    result: dict[str, object] = {}

    def post_gl_snapshot() -> None:
        with application.app_context():
            try:
                connection = database.session.connection()
                result["posting_pid"] = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
                rate, _rate_date = _lookup_exchange_rate_details("USD", "NIO", date(2026, 1, 15))
                result["posted_rate"] = rate
                rate_selected.set()
                if not release_posting.wait(timeout=15):
                    raise TimeoutError("La prueba no liberó el posting.")
                database.session.add_all(
                    [
                        GLEntry(
                            posting_date=date(2026, 1, 15),
                            company="cacao",
                            debit=Decimal("37"),
                            credit=Decimal("0"),
                            debit_in_account_currency=Decimal("1"),
                            account_currency="USD",
                            company_currency="NIO",
                            exchange_rate=rate,
                            voucher_type="journal_entry",
                            voucher_id="rate-lock-posting",
                        ),
                        GLEntry(
                            posting_date=date(2026, 1, 15),
                            company="cacao",
                            debit=Decimal("0"),
                            credit=Decimal("37"),
                            credit_in_account_currency=Decimal("37"),
                            account_currency="NIO",
                            company_currency="NIO",
                            exchange_rate=Decimal("1"),
                            voucher_type="journal_entry",
                            voucher_id="rate-lock-posting",
                        ),
                    ],
                )
                database.session.commit()
            except Exception as error:  # pragma: no cover - diagnostics for thread failures
                result["posting_error"] = repr(error)
                database.session.rollback()
            finally:
                database.session.remove()

    def edit_rate() -> None:
        with application.app_context():
            try:
                connection = database.session.connection()
                result["editor_pid"] = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
                editor_started.set()
                response = _cliente(application).post(
                    f"/accounting/exchange/{ids['segunda']}/edit",
                    data={"origin": "USD", "destination": "NIO", "rate": "38", "date": "2026-01-12"},
                )
                result["editor_status"] = response.status_code
                result["editor_body"] = response.get_data(as_text=True)
            except Exception as error:  # pragma: no cover - diagnostics for thread failures
                result["editor_error"] = repr(error)
            finally:
                database.session.remove()
                editor_done.set()

    monitor_engine = create_engine(application.config["SQLALCHEMY_DATABASE_URI"])
    with ThreadPoolExecutor(max_workers=2) as executor:
        posting_future = executor.submit(post_gl_snapshot)
        try:
            assert rate_selected.wait(timeout=10), "El posting no resolvió la tasa histórica."
            editor_future = executor.submit(edit_rate)
            assert editor_started.wait(timeout=10), "La edición no inició la solicitud."

            blocked_by_posting = False
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not editor_done.is_set():
                editor_pid = result.get("editor_pid")
                posting_pid = result.get("posting_pid")
                if editor_pid and posting_pid:
                    with monitor_engine.connect() as monitor:
                        wait = (
                            monitor.execute(
                                text(
                                    "SELECT wait_event_type, state, pg_blocking_pids(pid) AS blockers "
                                    "FROM pg_stat_activity WHERE pid = :pid"
                                ),
                                {"pid": editor_pid},
                            )
                            .mappings()
                            .one_or_none()
                        )
                    if wait is not None:
                        blockers = [int(pid) for pid in (wait["blockers"] or [])]
                        blocked_by_posting = (
                            wait["wait_event_type"] == "Lock" and wait["state"] == "active" and int(posting_pid) in blockers
                        )
                        if blocked_by_posting:
                            break
                time.sleep(0.05)

            assert blocked_by_posting, "La edición no esperó el lock que mantiene el posting."
            release_posting.set()
            posting_future.result(timeout=15)
            editor_future.result(timeout=15)
        finally:
            release_posting.set()
            monitor_engine.dispose()

    assert "posting_error" not in result, result.get("posting_error")
    assert "editor_error" not in result, result.get("editor_error")
    assert result.get("editor_status") == 200
    assert "No se puede editar una tasa que ya fue utilizada en contabilidad" in str(result.get("editor_body"))
    with application.app_context():
        rate = database.session.get(ExchangeRate, ids["segunda"])
        assert rate is not None
        assert (rate.date, rate.rate) == (date(2026, 1, 11), Decimal("37.000000000"))
        snapshot = database.session.execute(
            database.select(GLEntry.exchange_rate).filter_by(
                voucher_id="rate-lock-posting",
                account_currency="USD",
            )
        ).scalar_one()
        assert snapshot == Decimal("37")
