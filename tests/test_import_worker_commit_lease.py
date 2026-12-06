# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1203: cada commit del adapter renueva la propiedad del lote."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, database
from cacao_accounting.imports.models import ImportBatch, ImportBatchError
from cacao_accounting.imports.services import import_service
from cacao_accounting.imports.services.import_service import ImportService
from cacao_accounting.imports.utils import recovery

pytestmark = pytest.mark.database


def _file_app(path):
    """Create the isolated database used by the independent-session race."""
    import os

    uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    if uri.startswith("sqlite"):
        uri = f"sqlite:///{path}"
    elif os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true y una base dedicada.")
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": uri,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "SECRET_KEY": "import-lease-test-secret",
        }
    )
    with application.app_context():
        database.create_all()
    return application


def test_commit_interno_del_adapter_renueva_el_lease(app, entorno_contable, monkeypatch):
    """Un commit interno durante un documento largo evita una recuperación prematura."""
    del entorno_contable
    # MySQL DATETIME stores second precision; align fixed times across supported backends.
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    advanced_time = now + timedelta(hours=5)

    with app.app_context():
        batch = ImportBatch(
            company_id="cacao",
            record_type="journal_entry",
            source_format="csv",
            source_filename=f"lease-{uuid4().hex[:8]}.csv",
            import_status=4,
            started_at=now,
        )
        database.session.add(batch)
        database.session.commit()
        batch_id = batch.id

        class AdapterWithInternalCommit:
            """Mirrors domain adapters whose service commits inside persist_document."""

            @staticmethod
            def build_document(_rows, _context):
                """Build the minimal payload consumed by the worker."""
                return {}

            @staticmethod
            def persist_document(_document):
                """Commit an error row like a domain service committing internally."""
                monkeypatch.setattr(import_service, "_utc_now_naive", lambda: advanced_time)
                database.session.add(ImportBatchError(batch_id=batch_id, error_type="TEST_DOCUMENT", message="Persistido"))
                database.session.commit()

        try:
            # pylint: disable=protected-access  # Exercises the worker commit boundary directly.
            result = ImportService()._process_document(
                AdapterWithInternalCommit(),
                "doc-1",
                [{}],
                {"import_fingerprint": "a" * 64},
                SimpleNamespace(company_id="cacao"),
                batch_id,
            )

            assert result == (1, 0)
            database.session.refresh(batch)
            assert batch.import_status == 4
            assert batch.started_at == advanced_time
        finally:
            database.session.execute(database.delete(ImportBatchError).where(ImportBatchError.batch_id == batch_id))
            database.session.execute(database.delete(ImportBatch).where(ImportBatch.id == batch_id))
            database.session.commit()


# pylint: disable=too-many-locals,too-many-statements
def test_recovery_en_sesion_separada_espera_commit_del_documento(tmp_path, monkeypatch):
    """Recovery no puede reclamar un lote mientras el worker confirma el documento."""
    application = _file_app(tmp_path / "lease-race.sqlite")
    worker_ready = Event()
    release_worker = Event()
    recovery_attempted = Event()
    recovery_done = Event()
    result: dict[str, object] = {}
    company = ""
    batch_id = ""
    currency_created = False
    # MySQL DATETIME stores second precision; keep the exact expected lease portable.
    lease_time = datetime.now(UTC).replace(tzinfo=None, microsecond=0)

    with application.app_context():
        sufijo = uuid4().hex[:6].upper()
        company = f"LE-{sufijo}"
        if database.session.execute(database.select(Currency).filter_by(code="NIO")).scalar_one_or_none() is None:
            database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
            database.session.flush()
            currency_created = True
        database.session.add(
            Entity(
                code=company,
                name=f"Lease {sufijo}",
                company_name=f"Lease SA {sufijo}",
                tax_id=f"LEASE-{sufijo}",
                currency="NIO",
                enabled=True,
            )
        )
        database.session.flush()
        batch = ImportBatch(
            company_id=company,
            record_type="journal_entry",
            source_format="csv",
            source_filename="lease.csv",
            import_status=4,
            started_at=lease_time - timedelta(hours=5),
        )
        database.session.add(batch)
        database.session.commit()
        batch_id = batch.id

    # pylint: disable=protected-access  # Signals when recovery reaches the row claim.
    original_claim = recovery._claim_expired_batch
    monkeypatch.setattr(import_service, "_utc_now_naive", lambda: lease_time)

    def observe_recovery_claim(candidate_id, timeout_limit):
        if candidate_id == batch_id:
            recovery_attempted.set()
        return original_claim(candidate_id, timeout_limit)

    monkeypatch.setattr(recovery, "_claim_expired_batch", observe_recovery_claim)

    def run_worker():
        try:
            with application.app_context():
                try:
                    batch_record = database.session.get(ImportBatch, batch_id)

                    class Adapter:
                        """Stage an import result and pause before its transaction commits."""

                        @staticmethod
                        def build_document(_rows, _context):
                            """Build the minimal payload consumed by the worker."""
                            return {}

                        @staticmethod
                        def persist_document(_document):
                            """Stage a row, then wait for recovery to contend on its lease."""
                            database.session.add(
                                ImportBatchError(batch_id=batch_id, error_type="WORKER_DOCUMENT", message="Committed")
                            )
                            worker_ready.set()
                            if not release_worker.wait(timeout=10):
                                raise TimeoutError("The test did not release the worker in time.")

                    # pylint: disable=protected-access  # Holds the real worker transaction.
                    result["worker"] = ImportService()._process_document(
                        Adapter(), "doc", [{}], {"import_fingerprint": "b" * 64}, batch_record, batch_id
                    )
                finally:
                    database.session.remove()
        except Exception as error:  # pylint: disable=broad-exception-caught
            # Captured and asserted in the controlling test thread.
            result["worker_error"] = error

    def run_recovery():
        try:
            with application.app_context():
                try:
                    result["recovered"] = recovery.recover_crashed_batches()
                finally:
                    database.session.remove()
        except Exception as error:  # pylint: disable=broad-exception-caught
            # Captured and asserted in the controlling test thread.
            result["recovery_error"] = error
        finally:
            recovery_done.set()

    worker = Thread(target=run_worker)
    recovery_thread = Thread(target=run_recovery)
    try:
        worker.start()
        assert worker_ready.wait(timeout=10)
        recovery_thread.start()
        assert recovery_attempted.wait(timeout=10)
        assert not recovery_done.wait(timeout=0.1)
        release_worker.set()
        worker.join(timeout=10)
        recovery_thread.join(timeout=10)

        assert not worker.is_alive()
        assert not recovery_thread.is_alive()
        assert "worker_error" not in result
        assert "recovery_error" not in result
        assert result["worker"] == (1, 0)
        assert result["recovered"] == 0

        with application.app_context():
            final_batch = database.session.get(ImportBatch, batch_id)
            assert final_batch.import_status == 4
            assert final_batch.started_at == lease_time
            errors = database.session.execute(database.select(ImportBatchError).filter_by(batch_id=batch_id)).scalars().all()
            assert [error.error_type for error in errors] == ["WORKER_DOCUMENT"]
    finally:
        release_worker.set()
        worker.join(timeout=10)
        recovery_thread.join(timeout=10)
        with application.app_context():
            database.session.remove()
            if batch_id:
                database.session.execute(database.delete(ImportBatchError).where(ImportBatchError.batch_id == batch_id))
                database.session.execute(database.delete(ImportBatch).where(ImportBatch.id == batch_id))
            if company:
                database.session.execute(database.delete(Entity).where(Entity.code == company))
            if currency_created:
                database.session.execute(database.delete(Currency).where(Currency.code == "NIO"))
            database.session.commit()
            database.engine.dispose()
