# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Regresión HTTP de la moneda predeterminada (#1766).

El catálogo debe mantener una única moneda predeterminada, activa y coherente
tanto al crear monedas como al editarlas o desactivarlas.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Modules, User, database

pytestmark = pytest.mark.database


@pytest.fixture
def application() -> Iterator[Flask]:
    """Crea un catálogo aislado con una moneda predeterminada inicial."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False},
            },
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Modules(module="accounting", default=False, enabled=True),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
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
        database.session.commit()
    try:
        yield app
    finally:
        with app.app_context():
            database.session.remove()
            database.engine.dispose()


@pytest.fixture
def concurrent_application(tmp_path) -> Iterator[dict[str, object]]:
    """App aislada en SQLite temporal o en el motor configurado por la matriz."""
    database_uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    if database_uri.startswith("sqlite"):
        database_uri = f"sqlite:///{tmp_path / 'currency-default.sqlite'}"
    elif os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true y una base dedicada.")

    engine_options: dict[str, Any] = dict(configuracion.get("SQLALCHEMY_ENGINE_OPTIONS") or {})
    engine_options["pool_size"] = 4
    engine_options["max_overflow"] = 0
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": database_uri,
            "SQLALCHEMY_ENGINE_OPTIONS": engine_options,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6].upper()
    codes = {"base": f"B{suffix}", "first": f"Z{suffix}", "second": f"Y{suffix}"}
    with app.app_context():
        database.create_all()
        accounting = database.session.execute(database.select(Modules).filter_by(module="accounting")).scalar_one_or_none()
        created_accounting = accounting is None
        if accounting is None:
            accounting = Modules(module="accounting", default=False, enabled=True)
            database.session.add(accounting)
        elif not accounting.enabled and not database_uri.startswith("sqlite"):
            database.session.remove()
            database.engine.dispose()
            pytest.skip("La base externa debe tener el módulo accounting habilitado.")
        original_defaults = set(
            database.session.execute(database.select(Currency.code).where(Currency.default.is_(True))).scalars()
        )
        database.session.execute(database.update(Currency).values(default=False))
        admin = User(
            id=f"u{suffix}",
            user=f"currency_admin_{suffix}",
            name="Administrador de monedas",
            password=b"x",
            active=True,
            classification="admin",
        )
        database.session.add_all(
            [
                admin,
                Currency(code=codes["base"], name="Moneda base", decimals=2, active=True, default=True),
            ]
        )
        database.session.commit()
        admin_id = str(admin.id)
        accounting_id = accounting.id if created_accounting else None

    yield {"app": app, "admin_id": admin_id, "codes": codes}

    with app.app_context():
        database.session.execute(database.delete(Currency).where(Currency.code.in_(list(codes.values()))))
        database.session.execute(database.update(Currency).values(default=False))
        if original_defaults:
            database.session.execute(
                database.update(Currency).where(Currency.code.in_(original_defaults)).values(default=True)
            )
        database.session.execute(database.delete(User).where(User.id == admin_id))
        if accounting_id is not None:
            database.session.execute(database.delete(Modules).where(Modules.id == accounting_id))
        database.session.commit()
        database.session.remove()
        database.engine.dispose()


def _cliente(application: Flask, user_id: str = "admin") -> FlaskClient:
    """Autentica un administrador sin pasar por el formulario de acceso."""
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _defaults() -> set[str]:
    """Devuelve los códigos actualmente marcados como predeterminados."""
    return {
        currency.code
        for currency in database.session.execute(database.select(Currency).where(Currency.default.is_(True))).scalars()
    }


def test_crear_predeterminada_retira_la_anterior(application):
    """Al marcar la nueva moneda, la anterior deja de ser predeterminada."""
    client = _cliente(application)
    respuesta = client.post(
        "/accounting/currency/new",
        data={"code": "ZZZ", "name": "Moneda Z", "decimals": "2", "active": "y", "default": "y"},
    )

    assert respuesta.status_code == 302
    with application.app_context():
        assert _defaults() == {"ZZZ"}
        nueva = database.session.execute(database.select(Currency).filter_by(code="ZZZ")).scalar_one()
        assert nueva.active is True
        assert nueva.default is True


def test_crear_sin_predeterminada_conserva_la_actual(application):
    """Una moneda normal no altera la predeterminada existente."""
    client = _cliente(application)
    respuesta = client.post(
        "/accounting/currency/new",
        data={"code": "ZZZ", "name": "Moneda Z", "decimals": "2", "active": "y"},
    )

    assert respuesta.status_code == 302
    with application.app_context():
        assert _defaults() == {"NIO"}
        nueva = database.session.execute(database.select(Currency).filter_by(code="ZZZ")).scalar_one()
        assert nueva.active is True
        assert nueva.default is False


def test_codigo_duplicado_muestra_validacion_y_conserva_el_formulario(application):
    """Un código ya registrado se presenta como error de formulario, sin fila parcial."""
    client = _cliente(application)
    respuesta = client.post(
        "/accounting/currency/new",
        data={"code": "NIO", "name": "Duplicada QA", "decimals": "3", "active": "y"},
    )

    assert respuesta.status_code == 200
    cuerpo = respuesta.get_data(as_text=True)
    assert "El código de moneda ya existe." in cuerpo
    assert 'value="NIO"' in cuerpo
    assert 'value="Duplicada QA"' in cuerpo
    with application.app_context():
        monedas = database.session.execute(database.select(Currency).where(Currency.code == "NIO")).scalars().all()
        assert len(monedas) == 1
        assert monedas[0].name == "Córdoba"
        assert (
            database.session.execute(database.select(Currency).where(Currency.name == "Duplicada QA")).scalar_one_or_none()
            is None
        )


def test_no_crea_predeterminada_inactiva(application):
    """Una moneda predeterminada debe permanecer activa desde su alta."""
    client = _cliente(application)
    respuesta = client.post(
        "/accounting/currency/new",
        data={"code": "ZZZ", "name": "Moneda Z", "decimals": "2", "default": "y"},
    )

    assert respuesta.status_code == 200
    assert "La moneda predeterminada del sistema debe permanecer activa." in respuesta.get_data(as_text=True)
    with application.app_context():
        assert database.session.execute(database.select(Currency).filter_by(code="ZZZ")).scalar_one_or_none() is None
        assert _defaults() == {"NIO"}


def test_el_editor_tambien_normaliza(application):
    """Editar una moneda normal como predeterminada retira la marca anterior."""
    with application.app_context():
        database.session.add(Currency(code="ZZZ", name="Moneda Z", decimals=2, active=True, default=False))
        database.session.commit()

    client = _cliente(application)
    respuesta = client.post(
        "/accounting/currency/ZZZ/edit",
        data={"code": "ZZZ", "name": "Moneda Z", "decimals": "2", "active": "y", "default": "y"},
    )

    assert respuesta.status_code == 302
    with application.app_context():
        assert _defaults() == {"ZZZ"}


def test_precision_se_crea_actualiza_y_se_muestra_desde_la_ui(application):
    """La UI persiste y muestra la precision configurada en alta y edicion."""
    client = _cliente(application)
    created = client.post(
        "/accounting/currency/new",
        data={"code": "ZZZ", "name": "Moneda Z", "decimals": "3", "active": "y"},
    )

    assert created.status_code == 302
    with application.app_context():
        currency = database.session.execute(database.select(Currency).filter_by(code="ZZZ")).scalar_one()
        assert currency.decimals == 3

    read = client.get("/accounting/currency/ZZZ")
    assert read.status_code == 200
    assert "<p>3</p>" in read.get_data(as_text=True)

    updated = client.post(
        "/accounting/currency/ZZZ/edit",
        data={"code": "ZZZ", "name": "Moneda Z", "decimals": "8", "active": "y"},
    )

    assert updated.status_code == 302
    with application.app_context():
        currency = database.session.execute(database.select(Currency).filter_by(code="ZZZ")).scalar_one()
        assert currency.decimals == 8
    assert "<p>8</p>" in client.get("/accounting/currency/ZZZ").get_data(as_text=True)


def test_precision_vacia_no_se_guarda_en_alta_ni_edicion(application):
    """Una precision vacia se muestra como error y no altera el catalogo."""
    client = _cliente(application)
    created = client.post(
        "/accounting/currency/new",
        data={"code": "ZZZ", "name": "Moneda Z", "decimals": "", "active": "y"},
    )

    assert created.status_code == 200
    assert "La precisión decimal es obligatoria." in created.get_data(as_text=True)
    with application.app_context():
        assert database.session.execute(database.select(Currency).filter_by(code="ZZZ")).scalar_one_or_none() is None
        database.session.add(Currency(code="ZZZ", name="Moneda Z", decimals=3, active=True, default=False))
        database.session.commit()

    updated = client.post(
        "/accounting/currency/ZZZ/edit",
        data={"code": "ZZZ", "name": "Moneda Z", "decimals": "", "active": "y"},
    )

    assert updated.status_code == 200
    assert "La precisión decimal es obligatoria." in updated.get_data(as_text=True)
    with application.app_context():
        currency = database.session.execute(database.select(Currency).filter_by(code="ZZZ")).scalar_one()
        assert currency.decimals == 3


def test_currency_database_default_and_domain_guard_validate_precision(application):
    """La base aplica dos decimales por defecto y el dominio rechaza escalas invalidas."""
    from cacao_accounting.contabilidad.currency_guard import CurrencyGuard, CurrencyGuardError

    with application.app_context():
        database.session.execute(Currency.__table__.insert().values(code="ZZZ", name="Moneda Z", active=True, default=False))
        database.session.commit()
        currency = database.session.execute(database.select(Currency).filter_by(code="ZZZ")).scalar_one()
        assert currency.decimals == 2

        with pytest.raises(IntegrityError):
            database.session.execute(
                Currency.__table__.insert().values(
                    code="NONULL", name="Moneda sin precisión", decimals=None, active=True, default=False
                )
            )
        database.session.rollback()

        invalid = Currency(code="BAD", name="Moneda inválida", decimals=9, active=True, default=False)
        with pytest.raises(CurrencyGuardError, match="entero entre 0 y 8"):
            CurrencyGuard().apply_currency_create(invalid, active=True, default=False)


def test_no_desactiva_la_moneda_predeterminada(application):
    """La acción HTTP de desactivar protege la moneda predeterminada."""
    client = _cliente(application)
    respuesta = client.post("/accounting/currency/NIO/toggle-active", follow_redirects=True)

    assert respuesta.status_code == 200
    assert "No se puede deshabilitar la moneda predeterminada del sistema." in respuesta.get_data(as_text=True)
    with application.app_context():
        moneda = database.session.execute(database.select(Currency).filter_by(code="NIO")).scalar_one()
        assert moneda.active is True
        assert moneda.default is True
        assert _defaults() == {"NIO"}


def test_dos_altas_predeterminadas_concurrentes_dejan_una_sola(concurrent_application, monkeypatch):
    """La segunda transición espera el lock global y vuelve a normalizar."""
    from cacao_accounting.contabilidad import currency_guard
    from cacao_accounting.contabilidad.currency_guard import CurrencyGuard

    app = concurrent_application["app"]
    admin_id = str(concurrent_application["admin_id"])
    codes = concurrent_application["codes"]
    assert isinstance(codes, dict)
    original_lock = currency_guard.lock_default_scope
    original_clear = CurrencyGuard._clear_other_defaults
    first_clearing = Event()
    second_lock_attempted = Event()
    second_clearing = Event()
    release_first = Event()

    def observed_lock(category: str, *parts: str | None) -> None:
        if first_clearing.is_set():
            second_lock_attempted.set()
        original_lock(category, *parts)

    def controlled_clear(self, code: str) -> None:
        if not first_clearing.is_set():
            first_clearing.set()
            if not release_first.wait(timeout=15):
                raise AssertionError("La primera normalización no fue liberada.")
        else:
            second_clearing.set()
        original_clear(self, code)

    monkeypatch.setattr(currency_guard, "lock_default_scope", observed_lock)
    monkeypatch.setattr(CurrencyGuard, "_clear_other_defaults", controlled_clear)

    with app.app_context():
        assert _defaults() == {str(codes["base"])}

    def create(code: str) -> int:
        response = _cliente(app, admin_id).post(
            "/accounting/currency/new",
            data={"code": code, "name": f"Moneda {code}", "decimals": "2", "active": "y", "default": "y"},
        )
        return response.status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(create, str(codes["first"]))
            try:
                assert first_clearing.wait(timeout=10)
                second = workers.submit(create, str(codes["second"]))
                assert second_lock_attempted.wait(timeout=10)
                assert not second_clearing.wait(timeout=0.3), "La segunda transición no esperó el lock global."
            finally:
                release_first.set()
            statuses = [first.result(timeout=20), second.result(timeout=20)]
        assert statuses == [302, 302]
        with app.app_context():
            defaults = _defaults()
            assert len(defaults) == 1
            assert defaults <= {str(codes["first"]), str(codes["second"])}
            selected = database.session.execute(database.select(Currency).filter_by(code=next(iter(defaults)))).scalar_one()
            assert selected.active is True
    finally:
        release_first.set()
        with app.app_context():
            database.session.remove()
            database.engine.dispose()
