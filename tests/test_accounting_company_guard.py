# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Aislamiento por compañía en cierres, recurrentes y revalorización."""

from __future__ import annotations

from datetime import date

import pytest

from cacao_accounting import create_app
from cacao_accounting.auth import proteger_passwd
from cacao_accounting.auth.permisos import cargar_permisos_predeterminados
from cacao_accounting.auth.roles import asigna_rol_a_usuario, crea_roles_predeterminados
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    AccountingPeriod,
    Book,
    Currency,
    Entity,
    ExchangeRevaluation,
    Modules,
    PeriodCloseCheck,
    PeriodCloseRun,
    RecurringJournalTemplate,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)

CONTRASENA = "guard-compania-2026"
FECHA = date(2026, 10, 31)


@pytest.fixture
def guard_contable():
    """Cloud con recursos Beta y un contralor autorizado solo en Alpha."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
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
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="accounting", default=False, enabled=True),
                Entity(
                    code="alpha",
                    name="Alpha",
                    company_name="Alpha SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                Entity(
                    code="beta",
                    name="Beta",
                    company_name="Beta SA",
                    tax_id="J0002",
                    currency="NIO",
                    enabled=True,
                    status="activo",
                ),
                User(
                    id="contralor",
                    user="contralor",
                    name="Contralor Alpha",
                    password=proteger_passwd(CONTRASENA),
                    active=True,
                ),
                UserCompanyAccess(user_id="contralor", company_code="alpha"),
            ]
        )
        database.session.flush()
        period = AccountingPeriod(
            entity="beta",
            name="PERIODO-BETA-10",
            start=date(2026, 10, 1),
            end=FECHA,
            enabled=True,
            is_closed=False,
        )
        database.session.add(period)
        database.session.flush()
        run = PeriodCloseRun(company="beta", period_id=period.id, run_status="open")
        template = RecurringJournalTemplate(
            code="RECURRING-BETA",
            company="beta",
            name="Plantilla Beta",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            frequency="monthly",
            status="draft",
        )
        revaluation = ExchangeRevaluation(
            company="beta",
            posting_date=FECHA,
            run_date=FECHA,
            year=2026,
            month=10,
            status="posted",
            docstatus=1,
        )
        database.session.add_all([run, template, revaluation])
        database.session.commit()
        ids = {"close_run": run.id, "template": template.id, "revaluation": revaluation.id}
        crea_roles_predeterminados()
        cargar_permisos_predeterminados()
        asigna_rol_a_usuario("contralor", "accounting_user")
        database.session.commit()
    yield application, ids
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def _iniciar(client) -> None:
    """Authenticate the Alpha-only accounting user."""
    response = client.post("/login", data={"usuario": "contralor", "acceso": CONTRASENA}, follow_redirects=True)
    assert response.status_code == 200


@pytest.mark.parametrize(
    "path_key,path_template",
    [
        ("close_run", "/accounting/period-close/monthly/{identifier}"),
        ("template", "/accounting/journal/recurring/{identifier}"),
        ("revaluation", "/accounting/exchange-revaluation/{identifier}"),
    ],
)
def test_recursos_contables_de_otra_compania_no_se_exponen(guard_contable, path_key, path_template):
    """Cross-company close, recurring, and revaluation details fail closed."""
    application, ids = guard_contable
    client = application.test_client()
    _iniciar(client)

    response = client.get(path_template.format(identifier=ids[path_key]))

    assert response.status_code == 403
    assert "Beta SA" not in response.get_data(as_text=True)


def test_edicion_de_libro_de_otra_compania_se_rechaza(guard_contable):
    """La ruta de edición de libros aplica el mismo aislamiento que la consulta (#2802)."""
    application, _ids = guard_contable
    with application.app_context():
        book = Book(
            code="BOOK-BETA-2802",
            name="Libro Beta",
            entity="beta",
            currency="NIO",
            status="activo",
            is_primary=False,
        )
        database.session.add(book)
        database.session.commit()
    client = application.test_client()
    _iniciar(client)

    for path in ("/accounting/book/BOOK-BETA-2802", "/accounting/book/edit/BOOK-BETA-2802"):
        response = client.get(path)
        assert response.status_code == 403
        assert "Beta SA" not in response.get_data(as_text=True)


def test_post_de_cierre_de_otra_compania_no_escribe_checks(guard_contable):
    """A cross-company close action is rejected before it mutates the run."""
    application, ids = guard_contable
    client = application.test_client()
    _iniciar(client)

    response = client.post(f"/accounting/period-close/monthly/{ids['close_run']}/apply-recurring")

    assert response.status_code == 403
    with application.app_context():
        run = database.session.get(PeriodCloseRun, ids["close_run"])
        assert run is not None and run.run_status == "open"
        assert (
            database.session.execute(
                database.select(PeriodCloseCheck).filter_by(close_run_id=ids["close_run"])
            ).scalar_one_or_none()
            is None
        )


def test_revalorizacion_de_compania_autorizada_sigue_disponible(guard_contable):
    """A company grant still allows the normal revaluation detail route."""
    application, _ = guard_contable
    with application.app_context():
        revaluation = ExchangeRevaluation(
            company="alpha",
            posting_date=FECHA,
            run_date=FECHA,
            year=2026,
            month=10,
            status="posted",
            docstatus=1,
        )
        database.session.add(revaluation)
        database.session.commit()
        identifier = revaluation.id

    client = application.test_client()
    _iniciar(client)
    response = client.get(f"/accounting/exchange-revaluation/{identifier}")

    assert response.status_code == 200


def test_post_de_accion_propia_se_ejecuta_sin_permiso_autorizar():
    """#1797: un POST permitido por editar no exige también autorizar."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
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
                Modules(module="accounting", default=True, enabled=True),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="alpha",
                    name="Alpha",
                    company_name="Alpha SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                User(
                    id="auxiliar",
                    user="auxiliar",
                    name="Auxiliar Alpha",
                    password=proteger_passwd(CONTRASENA),
                    active=True,
                ),
                UserCompanyAccess(user_id="auxiliar", company_code="alpha"),
            ]
        )
        database.session.flush()
        database.session.add(
            Book(entity="alpha", code="B1", name="Principal", currency="NIO", status="activo", is_primary=True)
        )
        period = AccountingPeriod(
            entity="alpha",
            name="PERIODO-ALPHA-10",
            start=date(2026, 10, 1),
            end=FECHA,
            enabled=True,
            is_closed=False,
        )
        database.session.add(period)
        database.session.flush()
        run = PeriodCloseRun(company="alpha", period_id=period.id, run_status="open")
        database.session.add(run)
        database.session.commit()
        run_id = run.id
        module_id = database.session.execute(database.select(Modules.id).filter_by(module="accounting")).scalar_one()
        role = Roles(name="action_editor_no_approver", note="Edita sin autorizar")
        database.session.add(role)
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(rol_id=role.id, module_id=module_id, access=True, view=True, edit=True, approve=False),
                RolesUser(user_id="auxiliar", role_id=role.id, active=True),
            ]
        )
        database.session.commit()
        auth_version = database.session.get(User, "auxiliar").auth_version
    try:
        client = application.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = "auxiliar"
            session["_auth_version"] = auth_version
            session["_fresh"] = True
        response = client.post(f"/accounting/period-close/monthly/{run_id}/project-capitalization")

        assert response.status_code == 302
        with application.app_context():
            run = database.session.get(PeriodCloseRun, run_id)
            checks = (
                database.session.execute(
                    database.select(PeriodCloseCheck).filter_by(close_run_id=run_id, check_type="project_capitalization")
                )
                .scalars()
                .all()
            )
            assert run is not None and run.run_status == "in_progress"
            assert len(checks) == 1
            assert checks[0].check_status == "passed"
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()
