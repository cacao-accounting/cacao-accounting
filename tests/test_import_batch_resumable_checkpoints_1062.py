# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1062: restart a partial import from durable document checkpoints."""

from __future__ import annotations

import csv
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from cacao_accounting.database import Party, database
from cacao_accounting.imports.models import ImportBatch, ImportBatchDocumentCheckpoint, ImportBatchError
from cacao_accounting.imports.services.import_service import ImportService
from cacao_accounting.imports.utils.recovery import recover_crashed_batches

DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


def _batch_with_two_customers(path, suffix: str) -> ImportBatch:
    """Create a two-document customer batch with stable, independent references."""
    with path.open("w", encoding="utf-8", newline="") as source:
        writer = csv.writer(source)
        writer.writerow(["nombre"])
        writer.writerow([f"Cliente {suffix} primero"])
        writer.writerow([f"Cliente {suffix} segundo"])
    batch = ImportBatch(
        company_id="cacao",
        record_type="customer",
        source_format="csv",
        source_filename=path.name,
        source_path=str(path),
        import_status=1,
    )
    database.session.add(batch)
    database.session.commit()
    return batch


def _simulate_crash_after_document_commit(monkeypatch, service: ImportService) -> None:
    """Stop immediately after the first committed document and its checkpoint."""

    def crash_before_progress(*_args, **_kwargs):
        raise SystemExit("simulated worker termination after durable document commit")

    monkeypatch.setattr(service, "_update_batch_progress", crash_before_progress)


@pytest.mark.skipif(DESKTOP, reason="La interfaz de importación está deshabilitada en modo escritorio.")
def test_partial_import_recovery_resumes_without_duplicate_documents(app, tmp_path, monkeypatch, authenticated_client):
    """A recovered worker skips checkpointed documents and imports only pending ones."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        batch = _batch_with_two_customers(tmp_path / "partial.csv", suffix)
        batch_id = batch.id
        service = ImportService()

        assert service.validate(batch_id)
        assert batch.import_status == 3
        _simulate_crash_after_document_commit(monkeypatch, service)
        with pytest.raises(SystemExit, match="after durable document commit"):
            service.execute(batch_id)

        database.session.rollback()
        first_checkpoint = database.session.execute(
            database.select(ImportBatchDocumentCheckpoint).filter_by(batch_id=batch_id)
        ).scalar_one()
        committed_name = f"Cliente {suffix} primero"
        assert database.session.execute(database.select(Party).filter_by(name=committed_name)).scalar_one_or_none()

        failed = database.session.get(ImportBatch, batch_id)
        failed.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=5)
        database.session.commit()
        assert recover_crashed_batches() >= 1

        response = authenticated_client().get(f"/imports/{batch_id}")
        page = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Hay documentos ya confirmados en este lote." in page
        assert "Reemplazar Archivo" not in page

        assert service.validate(batch_id)
        database.session.refresh(batch)
        assert batch.import_status == 3
        assert batch.success_rows == batch.processed_rows == first_checkpoint.row_count == 1
        timeout_error = ImportBatchError.query.filter_by(batch_id=batch_id, error_type="SYSTEM_TIMEOUT").one()
        assert timeout_error.is_current is False

        monkeypatch.undo()
        assert service.execute(batch_id)
        database.session.refresh(batch)
        assert batch.import_status == 5
        assert batch.success_rows == batch.processed_rows == 2
        assert (
            database.session.execute(database.select(ImportBatchDocumentCheckpoint).filter_by(batch_id=batch_id))
            .scalars()
            .all()
        )
        assert len(database.session.execute(database.select(Party).filter_by(name=committed_name)).scalars().all()) == 1
        assert database.session.execute(database.select(Party).filter_by(name=f"Cliente {suffix} segundo")).scalar_one()


def test_partial_import_rejects_changed_source_without_replacing_evidence(app, tmp_path, monkeypatch):
    """A changed source cannot be used to resume a batch with committed documents."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        path = tmp_path / "changed.csv"
        batch = _batch_with_two_customers(path, suffix)
        service = ImportService()
        assert service.validate(batch.id)
        _simulate_crash_after_document_commit(monkeypatch, service)
        with pytest.raises(SystemExit):
            service.execute(batch.id)
        database.session.rollback()

        with path.open("a", encoding="utf-8", newline="") as source:
            csv.writer(source).writerow([f"{suffix}-third", f"Cliente {suffix} tercero"])
        crashed = database.session.get(ImportBatch, batch.id)
        crashed.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=5)
        database.session.commit()
        recover_crashed_batches()

        assert service.validate(batch.id)
        database.session.refresh(batch)
        assert batch.import_status == 7
        assert ImportBatchDocumentCheckpoint.query.filter_by(batch_id=batch.id).count() == 1
        assert (
            service.replace_source(
                batch.id,
                filename="replacement.csv",
                source_format="csv",
                source_path=str(path),
            )
            is False
        )
        assert database.session.execute(database.select(Party).filter_by(name=f"Cliente {suffix} primero")).scalar_one()
