# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1393: lotes con errores de validación pueden corregirse y revalidarse."""

from __future__ import annotations

import csv
import os
import threading
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, database
from cacao_accounting.imports.models import ImportBatch, ImportBatchError
from cacao_accounting.imports.services.import_service import ImportService

DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


def _crear_app(database_uri: str = "sqlite://", *, seed_currency: bool = True):
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": database_uri,
            "SQLALCHEMY_ENGINE_OPTIONS": {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "SECRET_KEY": "test-import-revalidation-1393",
        }
    )
    with app.app_context():
        database.create_all()
        if seed_currency:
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


# El escenario cubre permisos, UI y efectos persistidos para dos estados recuperables.
@pytest.mark.skipif(DESKTOP, reason="Las rutas de importación están deshabilitadas en modo escritorio.")
# pylint: disable=too-many-locals,too-many-statements
def test_upload_route_resets_recoverable_batch(app, tmp_path, monkeypatch):
    """#1393: upload en estado 2/7 resetea el lote para nueva validación."""
    from io import BytesIO

    from cacao_accounting.auth import proteger_passwd
    from cacao_accounting.database import Modules, Roles, RolesAccess, RolesUser, User, UserCompanyAccess
    from cacao_accounting.imports import routes as import_routes

    monkeypatch.setattr(import_routes, "_load_magic", lambda: None)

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
        previous_file = tmp_path / "old.csv"
        previous_file.write_text("nombre\nCliente anterior\n", encoding="utf-8")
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
        another_recoverable_batch = ImportBatch(
            company_id="cacao",
            record_type="customer",
            source_format="csv",
            source_filename="old.csv",
            source_path=str(previous_file),
            import_status=2,
            started_at=None,
            success_rows=0,
            processed_rows=0,
            error_rows=1,
            total_rows=1,
        )
        database.session.add_all([batch, another_recoverable_batch])
        database.session.flush()
        prior_error = ImportBatchError(
            batch_id=batch.id,
            field_name="nombre",
            error_type="BUSINESS_RULE",
            message="error previo del archivo anterior",
        )
        database.session.add(prior_error)
        database.session.commit()
        batch_id = batch.id
        prior_error_id = prior_error.id
        other_batch_id = another_recoverable_batch.id
        user_id = user.id

    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = user_id
        sess["_fresh"] = True

    for recoverable_batch_id in (batch_id, other_batch_id):
        detail = client.get(f"/imports/{recoverable_batch_id}")
        page = detail.get_data(as_text=True)
        assert detail.status_code == 200
        assert "Reemplazar Archivo" in page
        assert f'action="/imports/{recoverable_batch_id}/upload"' in page
        assert f'action="/imports/{recoverable_batch_id}/validate"' in page

    data = {"file": (BytesIO(b"nombre\nCliente\n"), "fixed.csv")}
    response = client.post(f"/imports/{batch_id}/upload", data=data, content_type="multipart/form-data")
    assert response.status_code == 302

    with app.app_context():
        refreshed = database.session.get(ImportBatch, batch_id)
        assert refreshed.import_status == 1
        assert refreshed.started_at is None
        assert refreshed.error_rows == 0
        assert refreshed.total_rows == 0
        assert refreshed.processed_rows == 0
        assert refreshed.cancel_requested is False
        assert refreshed.source_filename == "fixed.csv"
        assert Path(refreshed.source_path).name != "fixed.csv"
        database.session.expire_all()
        previous_error = database.session.get(ImportBatchError, prior_error_id)
        assert previous_error is not None
        assert previous_error.is_current is False


def _run_thread(app, operation, result):
    """Ejecuta una operación en su propio contexto Flask y captura errores."""

    def target():
        try:
            with app.app_context():
                result["value"] = operation()
        except Exception as exc:  # pylint: disable=broad-exception-caught  # Reenvía errores de worker al hilo de pytest.
            result["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    return thread


def _race_apps(tmp_path, suffix):
    """Crea dos apps independientes sobre el mismo archivo SQLite."""
    database_path = tmp_path / f"race-{suffix}.db"
    uri = f"sqlite:///{database_path.as_posix()}"
    return _crear_app(uri), _crear_app(uri, seed_currency=False)


def _race_batch(app, old_path, new_path):
    """Siembra un lote recuperable con un error del archivo anterior."""
    with app.app_context():
        company = _company(uuid4().hex[:8])
        batch = ImportBatch(
            company_id=company,
            record_type="customer",
            source_format="csv",
            source_filename="old.csv",
            source_path=str(old_path),
            import_status=2,
            error_rows=1,
            total_rows=1,
        )
        database.session.add(batch)
        database.session.flush()
        database.session.add(
            ImportBatchError(
                batch_id=batch.id,
                field_name="nombre",
                error_type="BUSINESS_RULE",
                message="error del archivo anterior",
            )
        )
        database.session.commit()
        return batch.id, str(old_path), str(new_path)


def test_upload_que_gana_carrera_es_el_archivo_que_valida(
    tmp_path, monkeypatch
):  # pylint: disable=too-many-locals,protected-access
    """Si reemplazo gana, la validación reclama y lee únicamente el archivo nuevo."""
    old_path = tmp_path / "old.csv"
    new_path = tmp_path / "new.csv"
    _csv(old_path, [{"nombre": ""}])
    _csv(new_path, [{"nombre": "Cliente válido"}])
    app_write, app_validate = _race_apps(tmp_path, uuid4().hex[:8])
    batch_id, _, new_source = _race_batch(app_write, old_path, new_path)
    original_claim = ImportService._claim_batch
    ready = threading.Event()
    proceed = threading.Event()

    def delayed_claim(self, batch_id, allowed_statuses):
        ready.set()
        assert proceed.wait(10)
        return original_claim(self, batch_id, allowed_statuses)

    monkeypatch.setattr(ImportService, "_claim_batch", delayed_claim)
    result = {}
    thread = _run_thread(app_validate, lambda: ImportService().validate(batch_id), result)
    try:
        assert ready.wait(10)
        with app_write.app_context():
            assert (
                ImportService().replace_source(
                    batch_id,
                    filename="new.csv",
                    source_format="csv",
                    source_path=new_source,
                )
                is True
            )
        proceed.set()
        thread.join(10)
        assert not thread.is_alive()
        assert "error" not in result
        assert result["value"] is True
        with app_write.app_context():
            batch = database.session.get(ImportBatch, batch_id)
            assert batch.import_status == 3
            assert batch.source_path == new_source
            assert batch.started_at is None
            errors = database.session.execute(database.select(ImportBatchError).filter_by(batch_id=batch_id)).scalars().all()
            assert len(errors) == 1
            assert errors[0].message == "error del archivo anterior"
            assert errors[0].is_current is False
    finally:
        proceed.set()
        thread.join(10)
        for app in (app_write, app_validate):
            with app.app_context():
                database.session.remove()
                database.engine.dispose()


def test_validate_que_gana_carrera_no_es_sobrescrita_por_upload(
    tmp_path, monkeypatch
):  # pylint: disable=too-many-locals,protected-access
    """Si validación gana, el reemplazo posterior se rechaza y conserva errores/ruta."""
    old_path = tmp_path / "old.csv"
    new_path = tmp_path / "new.csv"
    _csv(old_path, [{"nombre": ""}])
    _csv(new_path, [{"nombre": "Cliente válido"}])
    app_validate, app_write = _race_apps(tmp_path, uuid4().hex[:8])
    batch_id, old_source, new_source = _race_batch(app_validate, old_path, new_path)
    original_claim = ImportService._claim_batch
    claimed = threading.Event()
    resume = threading.Event()

    def paused_claim(self, batch_id, allowed_statuses):
        result = original_claim(self, batch_id, allowed_statuses)
        claimed.set()
        assert resume.wait(10)
        return result

    monkeypatch.setattr(ImportService, "_claim_batch", paused_claim)
    result = {}
    thread = _run_thread(app_validate, lambda: ImportService().validate(batch_id), result)
    try:
        assert claimed.wait(10)
        with app_write.app_context():
            assert (
                ImportService().replace_source(
                    batch_id,
                    filename="new.csv",
                    source_format="csv",
                    source_path=new_source,
                )
                is False
            )
        resume.set()
        thread.join(10)
        assert not thread.is_alive()
        assert "error" not in result
        assert result["value"] is True
        with app_validate.app_context():
            batch = database.session.get(ImportBatch, batch_id)
            assert batch.import_status == 2
            assert batch.source_path == old_source
            assert batch.started_at is None
            errores = database.session.execute(database.select(ImportBatchError).filter_by(batch_id=batch_id)).scalars().all()
            current_errors = [error for error in errores if error.is_current]
            assert len(errores) == 2
            assert len(current_errors) == 1
            assert current_errors[0].message == "Columna requerida faltante: nombre"
            assert sum(not error.is_current for error in errores) == 1
    finally:
        resume.set()
        thread.join(10)
        for app in (app_validate, app_write):
            with app.app_context():
                database.session.remove()
                database.engine.dispose()
