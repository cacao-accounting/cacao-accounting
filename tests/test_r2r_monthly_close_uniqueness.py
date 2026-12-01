# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""A monthly close period can be opened only once under concurrent requests."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier, Event, current_thread
from uuid import uuid4

import pytest
from flask import url_for
from cacao_accounting import control_review_service, create_app
from cacao_accounting.config import configuracion
from cacao_accounting.contabilidad import exchange_revaluation_service, project_capitalization_service
from cacao_accounting.contabilidad import routes as accounting_routes
from cacao_accounting.contabilidad import services as accounting_services
from cacao_accounting.contabilidad.services import PeriodCloseError
from cacao_accounting.database import (
    Accounts,
    AccountingPeriod,
    Book,
    CompanyDefaultAccount,
    CostCenter,
    Currency,
    Entity,
    FiscalYear,
    Modules,
    PeriodCloseCheck,
    PeriodCloseRun,
    RecurringJournalItem,
    RecurringJournalTemplate,
    Roles,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)

pytestmark = pytest.mark.database


@pytest.fixture
def monthly_close_scenario(tmp_path, request):
    """Provide an accountant, an open period, and a dedicated database engine."""
    database_uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    isolation_level = getattr(request, "param", None)
    if database_uri.startswith("sqlite"):
        if isolation_level:
            pytest.skip("La regresión REPEATABLE READ requiere PostgreSQL.")
        database_uri = f"sqlite:///{tmp_path / 'monthly-close.sqlite'}"
    elif os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true y una base dedicada.")
    elif isolation_level and not database_uri.startswith("postgresql"):
        pytest.skip("La regresión REPEATABLE READ requiere PostgreSQL.")

    settings = {
        **configuracion,
        "SQLALCHEMY_DATABASE_URI": database_uri,
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
    }
    if isolation_level:
        settings["SQLALCHEMY_ENGINE_OPTIONS"] = {
            **configuracion.get("SQLALCHEMY_ENGINE_OPTIONS", {}),
            "isolation_level": isolation_level,
        }
    app = create_app(settings)
    with app.app_context():
        database.create_all()
        suffix = uuid4().hex[:7].upper()
        currency = Currency(code=f"M{suffix}", name="Moneda de cierre", decimals=2, active=True, default=False)
        company = Entity(
            code=f"C{suffix}",
            name=f"Empresa cierre {suffix}",
            company_name=f"Empresa cierre {suffix} SA",
            tax_id=f"T{suffix}",
            currency=currency.code,
            enabled=True,
            status="default",
        )
        database.session.add_all([currency, company])
        database.session.flush()
        fiscal_year = FiscalYear(
            entity=company.code,
            name=f"FY-{suffix}",
            year_start_date=date(2026, 1, 1),
            year_end_date=date(2026, 12, 31),
        )
        database.session.add(fiscal_year)
        database.session.flush()
        period = AccountingPeriod(
            entity=company.code,
            fiscal_year_id=fiscal_year.id,
            name="Mayo 2026",
            start=date(2026, 5, 1),
            end=date(2026, 5, 31),
            enabled=True,
            is_closed=False,
        )
        user = User(
            user=f"close-{suffix}",
            name="Responsable de cierre",
            password=b"business-test",
            classification="admin",
            active=True,
            company=company.code,
        )
        database.session.add_all([period, user])
        module = database.session.execute(database.select(Modules).filter_by(module="accounting")).scalar_one_or_none()
        if module is None:
            database.session.add(Modules(module="accounting", default=True, enabled=True))
        elif module.enabled is not True:
            pytest.skip("El módulo de contabilidad debe estar activo en la base de pruebas.")

        admin_role = database.session.execute(database.select(Roles).filter_by(name="admin")).scalar_one_or_none()
        if admin_role is None:
            admin_role = Roles(name="admin", note="Administrator")
            database.session.add(admin_role)
        database.session.flush()
        database.session.add(RolesUser(user_id=user.id, role_id=admin_role.id, active=True))
        # #1828: en Cloud la clasificación admin no concede compañías por sí sola.
        database.session.add(UserCompanyAccess(user_id=user.id, company_code=company.code))
        company_code = company.code
        database.session.commit()
        period_id = period.id
        user_id = user.id
        with app.test_request_context():
            endpoint = url_for("contabilidad.nuevo_cierre_mensual")

    yield app, company_code, period_id, user_id, endpoint

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


@pytest.mark.parametrize("monthly_close_scenario", [None, "REPEATABLE READ"], indirect=True)
def test_concurrent_monthly_close_requests_share_one_period_run(monthly_close_scenario, monkeypatch):
    """Parallel close requests resolve to the same open run for one period."""
    app, company, period_id, user_id, endpoint = monthly_close_scenario
    after_authorization = Barrier(2, timeout=30)
    original_create = accounting_routes.create_monthly_close_run

    def synchronize_after_authorization(company_code: str, selected_period_id: str):
        after_authorization.wait(timeout=10)
        return original_create(company_code, selected_period_id)

    monkeypatch.setattr(accounting_routes, "create_monthly_close_run", synchronize_after_authorization)

    def request_close() -> tuple[int, str | None]:
        client = app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(user_id)
            session["_fresh"] = True
        response = client.post(endpoint, data={"period_id": period_id}, follow_redirects=False)
        return response.status_code, response.headers.get("Location")

    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda _: request_close(), range(2)))

    with app.app_context():
        runs = (
            database.session.execute(database.select(PeriodCloseRun).filter_by(company=company, period_id=period_id))
            .scalars()
            .all()
        )
        period = database.session.get(AccountingPeriod, period_id)
        assert len(runs) == 1
        assert runs[0].run_status == "open"
        assert period is not None and period.is_closed is False
        assert [status for status, _ in responses] == [302, 302]
        assert responses[0][1] == responses[1][1]


def test_closed_period_rejects_monthly_close_creation(monthly_close_scenario):
    """A closed accounting period cannot acquire a new open close run."""
    app, company, period_id, user_id, endpoint = monthly_close_scenario
    with app.app_context():
        period = database.session.get(AccountingPeriod, period_id)
        assert period is not None
        period.is_closed = True
        database.session.commit()

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True

    response = client.post(endpoint, data={"period_id": period_id}, follow_redirects=False)

    with app.app_context():
        runs = (
            database.session.execute(database.select(PeriodCloseRun).filter_by(company=company, period_id=period_id))
            .scalars()
            .all()
        )
        assert runs == []
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/period-close/monthly")
        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
        assert any("periodo ya se encuentra cerrado" in message for _, message in flashes)


def test_monthly_close_retry_and_finalization_use_the_same_lock_order(monthly_close_scenario, monkeypatch):
    """A retry and finalization cannot deadlock by taking period/run locks in reverse order."""
    app, company, period_id, user_id, endpoint = monthly_close_scenario
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True
    initial_response = client.post(endpoint, data={"period_id": period_id}, follow_redirects=False)
    assert initial_response.status_code == 302

    with app.app_context():
        close_run = database.session.execute(
            database.select(PeriodCloseRun).filter_by(company=company, period_id=period_id)
        ).scalar_one()
        close_run_id = close_run.id
        database.session.commit()

    creator_has_period = Event()
    release_creator = Event()
    finalizer_attempted_lock = Event()
    original_lock_period = accounting_services._lock_monthly_close_period
    original_lock_state = accounting_services.lock_monthly_close_state

    def coordinate_period_lock(company_code: str, selected_period_id: str):
        if current_thread().name.endswith("_0"):
            period = original_lock_period(company_code, selected_period_id)
            creator_has_period.set()
            assert release_creator.wait(timeout=10)
            return period
        return original_lock_period(company_code, selected_period_id)

    def coordinate_close_lock(identifier: str):
        if current_thread().name.endswith("_1"):
            finalizer_attempted_lock.set()
        return original_lock_state(identifier)

    monkeypatch.setattr(accounting_services, "_lock_monthly_close_period", coordinate_period_lock)
    monkeypatch.setattr(accounting_services, "lock_monthly_close_state", coordinate_close_lock)

    def retry_creation() -> str:
        with app.app_context():
            try:
                close_run, created = accounting_services.create_monthly_close_run(company, period_id)
                database.session.commit()
                assert created is False
                return close_run.id
            finally:
                database.session.remove()

    def finalize_existing_run() -> str:
        with app.app_context():
            try:
                accounting_services.finalize_monthly_close(close_run_id, str(user_id))
                return "closed"
            except PeriodCloseError:
                database.session.rollback()
                return "validation_failed"
            finally:
                database.session.remove()

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="monthly-close") as workers:
        creator = workers.submit(retry_creation)
        assert creator_has_period.wait(timeout=10)
        finalizer = workers.submit(finalize_existing_run)
        assert finalizer_attempted_lock.wait(timeout=10)
        release_creator.set()
        assert creator.result(timeout=10) == close_run_id
        assert finalizer.result(timeout=10) in {"closed", "validation_failed"}

    with app.app_context():
        runs = (
            database.session.execute(database.select(PeriodCloseRun).filter_by(company=company, period_id=period_id))
            .scalars()
            .all()
        )
        assert len(runs) == 1


CLOSE_STEP_CASES = (
    ("project-capitalization", "project_capitalization"),
    ("apply-recurring", "apply_recurring_journals"),
    ("exchange-revaluation", "exchange_revaluation"),
)


def _seed_open_close(app, company: str, period_id: str) -> tuple[str, set[str]]:
    """Crea una corrida abierta con todas las verificaciones previas aprobadas."""
    with app.app_context():
        run = PeriodCloseRun(company=company, period_id=period_id, run_status="open")
        database.session.add(run)
        database.session.flush()
        database.session.add_all(
            [
                PeriodCloseCheck(close_run_id=run.id, check_type=check_type, check_status="passed", message="Listo.")
                for check_type in sorted(accounting_services.REQUIRED_MONTHLY_CLOSE_CHECKS)
            ]
        )
        database.session.commit()
        baseline_ids = {
            check.id
            for check in database.session.execute(database.select(PeriodCloseCheck).filter_by(close_run_id=run.id)).scalars()
        }
        return run.id, baseline_ids


def _seed_close_step_dependencies(app, company: str) -> str:
    """Siembra libro, cuentas y plantilla para ejercitar los servicios reales."""
    sufijo = uuid4().hex[:6].upper()
    with app.app_context():
        currency = database.session.execute(database.select(Entity.currency).filter_by(code=company)).scalar_one()
        book = Book(
            code=f"B{sufijo}", name=f"Libro {sufijo}", entity=company, currency=currency, status="activo", is_primary=True
        )
        gasto = Accounts(
            code=f"G-{sufijo}",
            name=f"Gasto {sufijo}",
            entity=company,
            active=True,
            enabled=True,
            group=False,
            classification="Gastos",
            account_type="expense",
        )
        caja = Accounts(
            code=f"A-{sufijo}",
            name=f"Caja {sufijo}",
            entity=company,
            active=True,
            enabled=True,
            group=False,
            classification="Activo",
            account_type="cash",
        )
        ingreso = Accounts(
            code=f"I-{sufijo}",
            name=f"Ingreso {sufijo}",
            entity=company,
            active=True,
            enabled=True,
            group=False,
            classification="Ingresos",
            account_type="income",
        )
        perdida = Accounts(
            code=f"P-{sufijo}",
            name=f"Perdida {sufijo}",
            entity=company,
            active=True,
            enabled=True,
            group=False,
            classification="Gastos",
            account_type="expense",
        )
        centro = CostCenter(
            code=f"CC{sufijo}",
            name=f"Centro {sufijo}",
            entity=company,
            active=True,
            enabled=True,
            default=True,
            group=False,
        )
        database.session.add_all([book, gasto, caja, ingreso, perdida, centro])
        database.session.flush()
        database.session.add(
            CompanyDefaultAccount(
                company=company,
                default_cash=caja.id,
                default_bank=caja.id,
                default_expense=gasto.id,
                default_income=ingreso.id,
                unrealized_exchange_gain_account_id=ingreso.id,
                unrealized_exchange_loss_account_id=perdida.id,
            )
        )
        plantilla = RecurringJournalTemplate(
            company=company,
            ledger_id=book.id,
            code=f"REC-{sufijo}",
            name=f"Recurrente {sufijo}",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            frequency="monthly",
            currency=currency,
            status="approved",
            docstatus=1,
        )
        database.session.add(plantilla)
        database.session.flush()
        database.session.add_all(
            [
                RecurringJournalItem(
                    template_id=plantilla.id,
                    account_code=gasto.code,
                    debit=Decimal("10"),
                    credit=Decimal("0"),
                    description="Gasto recurrente",
                    cost_center=centro.code,
                ),
                RecurringJournalItem(
                    template_id=plantilla.id,
                    account_code=caja.code,
                    debit=Decimal("0"),
                    credit=Decimal("10"),
                    description="Contrapartida recurrente",
                    cost_center=centro.code,
                ),
            ]
        )
        database.session.commit()
        return plantilla.id


def _authenticated_close_client(app, user_id: str):
    """Crea un cliente aislado para una petición concurrente de cierre."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _pause_real_close_step(monkeypatch, step: str, entered: Event, release: Event) -> None:
    """Ejecuta el servicio real y pausa después de su commit transaccional."""

    def pause_after_commit(result):
        entered.set()
        assert release.wait(timeout=20)
        return result

    if step == "project-capitalization":
        original_capitalization = project_capitalization_service.ProjectCapitalizationService.run_capitalization

        def paused_capitalization(self, *args, **kwargs):
            return pause_after_commit(original_capitalization(self, *args, **kwargs))

        monkeypatch.setattr(
            project_capitalization_service.ProjectCapitalizationService, "run_capitalization", paused_capitalization
        )
    elif step == "apply-recurring":
        original_recurring = accounting_routes._apply_recurring_templates

        def paused_recurring(*args, **kwargs):
            return pause_after_commit(original_recurring(*args, **kwargs))

        monkeypatch.setattr(accounting_routes, "_apply_recurring_templates", paused_recurring)
    else:
        original_revaluation = exchange_revaluation_service.ExchangeRevaluationService.run

        def paused_revaluation(self, *args, **kwargs):
            return pause_after_commit(original_revaluation(self, *args, **kwargs))

        monkeypatch.setattr(exchange_revaluation_service.ExchangeRevaluationService, "run", paused_revaluation)


@pytest.mark.parametrize("monthly_close_scenario", [None, "REPEATABLE READ"], indirect=True)
@pytest.mark.parametrize("order", ["step_first", "close_first"])
@pytest.mark.parametrize("step,check_type", CLOSE_STEP_CASES)
def test_close_steps_serialize_with_finalization(monthly_close_scenario, monkeypatch, order, step, check_type):
    """Ningún paso muta una corrida que el cierre concurrente ya bloqueó."""
    app, company, period_id, user_id, _ = monthly_close_scenario
    run_id, baseline_ids = _seed_open_close(app, company, period_id)
    template_id = _seed_close_step_dependencies(app, company)
    step_path = f"/accounting/period-close/monthly/{run_id}/{step}"
    close_path = f"/accounting/period-close/monthly/{run_id}/close"
    step_entered = Event()
    release_step = Event()
    close_held = Event()
    release_close = Event()
    lock_attempted = Event()
    second_lock_acquired = Event()
    _pause_real_close_step(monkeypatch, step, step_entered, release_step)
    monkeypatch.setattr(accounting_services, "_record_monthly_integrity_checks", lambda *_args, **_kwargs: None)

    original_lock = accounting_services.lock_monthly_close_state

    def observe_lock(identifier: str):
        second = current_thread().name.endswith("_1")
        if second:
            lock_attempted.set()
        locked_state = original_lock(identifier)
        if second:
            second_lock_acquired.set()
        return locked_state

    monkeypatch.setattr(accounting_routes, "lock_monthly_close_state", observe_lock)
    monkeypatch.setattr(accounting_services, "lock_monthly_close_state", observe_lock)

    def hold_review(*_args, **_kwargs):
        close_held.set()
        assert release_close.wait(timeout=20)
        return None

    monkeypatch.setattr(control_review_service, "require_review", hold_review)

    def request_step():
        data = {"template_ids": [template_id]} if step == "apply-recurring" else {}
        return _authenticated_close_client(app, user_id).post(step_path, data=data)

    def request_close():
        return _authenticated_close_client(app, user_id).post(close_path)

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="close-step") as workers:
        if order == "step_first":
            release_close.set()
            step_future = workers.submit(request_step)
            assert step_entered.wait(timeout=10)
            close_future = workers.submit(request_close)
            assert close_future.result(timeout=30).status_code == 302
            release_step.set()
            assert step_future.result(timeout=30).status_code == 302
        else:
            close_future = workers.submit(request_close)
            assert close_held.wait(timeout=10)
            step_future = workers.submit(request_step)
            assert lock_attempted.wait(timeout=10)
            assert not second_lock_acquired.wait(timeout=0.2)
            release_close.set()
            assert close_future.result(timeout=30).status_code == 302
            assert step_future.result(timeout=30).status_code == 302

    with app.app_context():
        run = database.session.get(PeriodCloseRun, run_id)
        period = database.session.get(AccountingPeriod, period_id)
        new_checks = (
            database.session.execute(
                database.select(PeriodCloseCheck).filter(
                    PeriodCloseCheck.close_run_id == run_id,
                    PeriodCloseCheck.id.not_in(baseline_ids),
                )
            )
            .scalars()
            .all()
        )
        assert run.run_status == "closed"
        assert period is not None and period.is_closed is True
        assert new_checks == [], f"El paso {check_type} escribió evidencia después del cierre"
        if order == "close_first":
            assert step_entered.is_set() is False
        else:
            assert step_entered.is_set() is True


def test_exchange_rollback_revalidates_before_failure_check(monthly_close_scenario, monkeypatch):
    """Un rollback real no permite escribir evidencia sobre una corrida ya cerrada."""
    app, company, period_id, user_id, _ = monthly_close_scenario
    run_id, baseline_ids = _seed_open_close(app, company, period_id)
    _seed_close_step_dependencies(app, company)
    step_path = f"/accounting/period-close/monthly/{run_id}/exchange-revaluation"
    close_path = f"/accounting/period-close/monthly/{run_id}/close"
    rolled_back = Event()
    release_step = Event()
    original_run = exchange_revaluation_service.ExchangeRevaluationService.run

    def fail_candidates(self, *_args, **_kwargs):
        raise exchange_revaluation_service.ExchangeRevaluationError("Fallo de prueba")

    def paused_failure(self, *args, **kwargs):
        try:
            return original_run(self, *args, **kwargs)
        except exchange_revaluation_service.ExchangeRevaluationError:
            rolled_back.set()
            assert release_step.wait(timeout=20)
            raise

    monkeypatch.setattr(exchange_revaluation_service.ExchangeRevaluationService, "_open_candidates", fail_candidates)
    monkeypatch.setattr(exchange_revaluation_service.ExchangeRevaluationService, "run", paused_failure)
    monkeypatch.setattr(accounting_services, "_record_monthly_integrity_checks", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(control_review_service, "require_review", lambda *_args, **_kwargs: None)

    def request_step():
        return _authenticated_close_client(app, user_id).post(step_path)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="close-rollback") as workers:
        step_future = workers.submit(request_step)
        assert rolled_back.wait(timeout=10)
        assert _authenticated_close_client(app, user_id).post(close_path).status_code == 302
        release_step.set()
        assert step_future.result(timeout=30).status_code == 302

    with app.app_context():
        run = database.session.get(PeriodCloseRun, run_id)
        period = database.session.get(AccountingPeriod, period_id)
        new_checks = (
            database.session.execute(
                database.select(PeriodCloseCheck).filter(
                    PeriodCloseCheck.close_run_id == run_id,
                    PeriodCloseCheck.id.not_in(baseline_ids),
                )
            )
            .scalars()
            .all()
        )
        assert run.run_status == "closed"
        assert period is not None and period.is_closed is True
        assert new_checks == []
