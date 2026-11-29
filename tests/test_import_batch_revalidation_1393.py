# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1393: lotes con errores de validación pueden corregirse y revalidarse."""

from __future__ import annotations

import csv
from uuid import uuid4

from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, database
from cacao_accounting.imports.models import ImportBatch
from cacao_accounting.imports.services.import_service import ImportService


def _crear_app():
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "SECRET_KEY": "test-import-revalidation-1393",
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
        database.session.commit()
    return app


def _company(suffix: str) -> str:
    code = f"c{suffix[:7]}"
    database.session.add(
        Entity(
            code=code,
            name=code,
            company_name=f"Company {suffix}",
            tax_id=f"TAX-{suffix}",
            currency="NIO",
            enabled=True,
        )
    )
    database.session.flush()
    return code


def _csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def test_validate_reclaims_recoverable_batch_with_started_at(tmp_path):
    """#1393: un lote recuperable con started_at residual puede revalidarse."""
    app = _crear_app()
    try:
        suffix = uuid4().hex[:8]
        with app.app_context():
            company = _company(suffix)
            path = tmp_path / "customers.csv"
            _csv(path, [{"nombre": ""}])
            batch = ImportBatch(
                company_id=company,
                record_type="customer",
                source_format="csv",
                source_filename="customers.csv",
                source_path=str(path),
                import_status=2,
                started_at=database.func.now(),
            )
            database.session.add(batch)
            database.session.commit()
            batch_id = batch.id

            _csv(path, [{"nombre": f"Cliente {suffix}"}])
            assert ImportService().validate(batch_id) is True
            repaired = database.session.get(ImportBatch, batch_id)
            assert repaired.import_status == 3
            assert repaired.started_at is None
    finally:
        with app.app_context():
            database.session.remove()
            database.engine.dispose()


def test_detail_template_shows_recovery_actions_for_error_batch():
    """#1393: la plantilla expone reemplazo y validación en estados 2 y 7."""
    template = open("cacao_accounting/imports/templates/imports/detail.html", encoding="utf-8").read()
    assert "batch.import_status in (0, 1, 2, 3, 7)" in template
    assert "Reemplazar Archivo" in template
    assert "batch.import_status in (1, 2, 3, 7)" in template


def test_upload_route_resets_recoverable_batch(app, tmp_path):
    """#1393: upload en estado 2/7 resetea el lote para nueva validación."""
    from io import BytesIO

    from cacao_accounting.auth import proteger_passwd
    from cacao_accounting.database import Modules, Roles, RolesAccess, RolesUser, User, UserCompanyAccess

    with app.app_context():
        mod = database.session.execute(database.select(Modules).filter_by(module="imports")).scalar_one_or_none()
        if mod is None:
            mod = Modules(module="imports", default=True, enabled=True)
            database.session.add(mod)
            database.session.flush()
        suffix = uuid4().hex[:8]
        user = User(
            id=f"u-{suffix}",
            user=f"admin-{suffix}",
            name="Admin",
            e_mail=f"a{suffix}@example.com",
            password=proteger_passwd("test-pass"),
            classification="admin",
            active=True,
        )
        database.session.add(user)
        role = Roles(name=f"import-{suffix}", note="test")
        database.session.add(role)
        database.session.flush()
        database.session.add(RolesUser(user_id=user.id, role_id=role.id, active=True))
        database.session.add(RolesAccess(rol_id=role.id, module_id=mod.id, access=True, update=True, validate=True, view=True))
        database.session.add(UserCompanyAccess(user_id=user.id, company_code="cacao"))
        batch = ImportBatch(
            company_id="cacao",
            record_type="customer",
            source_format="csv",
            source_filename="old.csv",
            source_path=str(tmp_path / "old.csv"),
            import_status=7,
            started_at=None,
            success_rows=0,
            processed_rows=0,
            error_rows=2,
            total_rows=2,
        )
        database.session.add(batch)
        database.session.commit()
        batch_id = batch.id
        user_id = user.id

    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = user_id
        sess["_fresh"] = True

    data = {"file": (BytesIO(b"nombre\nCliente\n"), "fixed.csv")}
    response = client.post(f"/imports/{batch_id}/upload", data=data, content_type="multipart/form-data")
    assert response.status_code in (302, 303)

    with app.app_context():
        refreshed = database.session.get(ImportBatch, batch_id)
        assert refreshed.import_status == 1
        assert refreshed.started_at is None
        assert refreshed.error_rows == 0
        assert refreshed.total_rows == 0
        assert refreshed.processed_rows == 0
        assert refreshed.cancel_requested is False
