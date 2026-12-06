# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2367: adjudicación y desactivación del proveedor se serializan."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.compras.purchase_sourcing_service import (
    PurchaseSourcingError,
    _validate_award_suppliers,
)
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    CompanyParty,
    Currency,
    Entity,
    Party,
    SupplierQuotation,
    User,
    database,
)

pytestmark = pytest.mark.database


def _app(tmp_path):
    """Crea una app aislada en el motor de la matriz o SQLite local."""
    configured = str(configuracion.get("SQLALCHEMY_DATABASE_URI", ""))
    if os.environ.get("CHECK_DATABASE", "").strip().lower() in {"1", "true", "yes", "on"} and not configured.startswith(
        "sqlite:"
    ):
        uri = configured
    else:
        uri = f"sqlite:///{tmp_path / 'award-supplier-2367.sqlite'}"
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": uri,
            "SQLALCHEMY_ENGINE_OPTIONS": {"pool_size": 4, "max_overflow": 0},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6]
    company = f"C{suffix}"
    currency = f"N{suffix}"
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code=currency, name="Moneda 2367", decimals=2, active=True, default=False),
                Entity(
                    code=company,
                    name=f"Compañía {suffix}",
                    company_name=f"Compañía {suffix} SA",
                    tax_id=f"J-{suffix}",
                    currency=currency,
                    enabled=True,
                ),
            ]
        )
        database.session.flush()
        supplier = Party(
            code=f"P{suffix}",
            name="Proveedor 2367",
            is_supplier=True,
            is_active=True,
        )
        database.session.add(supplier)
        database.session.flush()
        database.session.add(CompanyParty(company=company, party_id=supplier.id, is_active=True))
        offer = SupplierQuotation(
            company=company,
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            docstatus=1,
            document_no=f"SQ-2367-{suffix}",
        )
        database.session.add(offer)
        database.session.flush()
        admin = User(id=f"u{suffix}", user=f"u{suffix}", name="Admin", password=b"unused", active=True)
        database.session.add(admin)
        database.session.commit()
        ids = {
            "company": company,
            "supplier": supplier.id,
            "offer": offer.id,
            "offer_item": offer.id,
        }
    return app, ids


def _deactivate(app, ids, locked: Event, release: Event) -> str:
    with app.app_context():
        try:
            supplier = database.session.get(Party, ids["supplier"], with_for_update=True)
            membership = database.session.execute(
                database.select(CompanyParty)
                .filter_by(company=ids["company"], party_id=ids["supplier"])
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one()
            supplier.is_active = False
            membership.is_active = False
            locked.set()
            assert release.wait(timeout=20)
            database.session.commit()
            return "deactivated"
        finally:
            database.session.remove()


def _validate(app, ids, locked: Event, release: Event | None = None) -> str:
    with app.app_context():
        try:
            offer = database.session.get(SupplierQuotation, ids["offer"])
            assert offer is not None
            _validate_award_suppliers(ids["company"], [offer], {ids["offer_item"]: offer.id})
            if release is not None:
                locked.set()
                assert release.wait(timeout=20)
            database.session.commit()
            return "valid"
        except PurchaseSourcingError:
            database.session.rollback()
            return "rejected"
        finally:
            database.session.remove()


def test_desactivacion_confirmada_antes_de_adjudicar(tmp_path):
    """La adjudicación espera el lock y rechaza la vigencia ya revocada."""
    app, ids = _app(tmp_path)
    locked, release = Event(), Event()
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(_deactivate, app, ids, locked, release)
            assert locked.wait(timeout=20)
            second = workers.submit(_validate, app, ids, locked)
            release.set()
            assert first.result(timeout=30) == "deactivated"
            assert second.result(timeout=30) == "rejected"
    finally:
        release.set()
        with app.app_context():
            database.session.remove()
            database.engine.dispose()


def test_adjudicacion_confirmada_antes_de_desactivar(tmp_path):
    """La desactivación espera a que la adjudicación cierre su transacción."""
    app, ids = _app(tmp_path)
    locked, release = Event(), Event()
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(_validate, app, ids, locked, release)
            assert locked.wait(timeout=20)
            second = workers.submit(_deactivate, app, ids, locked, release)
            release.set()
            assert first.result(timeout=30) == "valid"
            assert second.result(timeout=30) == "deactivated"
        with app.app_context():
            supplier = database.session.get(Party, ids["supplier"])
            assert supplier is not None and supplier.is_active is False
            database.session.remove()
    finally:
        release.set()
        with app.app_context():
            database.session.remove()
            database.engine.dispose()
