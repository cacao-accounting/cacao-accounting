# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1197: la importación real conserva el indicador de anticipo del diario."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    ComprobanteContable,
    ComprobanteContableDetalle,
    GLEntry,
    User,
    database,
)
from cacao_accounting.imports.models import ImportBatch, ImportBatchError
from cacao_accounting.imports.services.import_service import ImportService


def _crear_lote(app, tmp_path: Path, advance: str) -> tuple[str, str]:
    """Crea un lote CSV real con el indicador de anticipo solicitado."""
    referencia = f"IMP-1197-{uuid4().hex[:8]}"
    ruta = tmp_path / f"{referencia}.csv"
    with ruta.open("w", encoding="utf-8", newline="") as archivo:
        escritor = csv.writer(archivo)
        escritor.writerow(["document_ref", "fecha", "cuenta", "debito", "credito", "is_advance"])
        escritor.writerow([referencia, "2026-05-15", "1101", "100", "0", advance])
        escritor.writerow([referencia, "2026-05-15", "4101", "0", "100", advance])

    with app.app_context():
        actor_id = database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one()
        batch = ImportBatch(
            company_id="cacao",
            record_type="journal_entry",
            source_format="csv",
            source_filename=ruta.name,
            source_path=str(ruta),
            import_status=1,
            accounting_book_id="DEFAULT_BOOK",
            created_by=actor_id,
        )
        database.session.add(batch)
        database.session.commit()
        return batch.id, referencia


def _lineas_persistidas(referencia: str) -> list[tuple[str, Decimal, bool]]:
    """Devuelve cuenta, importe firmado e indicador del diario importado."""
    journal = database.session.execute(
        database.select(ComprobanteContable).where(ComprobanteContable.reference == referencia)
    ).scalar_one()
    details = database.session.execute(
        database.select(ComprobanteContableDetalle)
        .where(ComprobanteContableDetalle.transaction_id == journal.id)
        .order_by(ComprobanteContableDetalle.order)
    ).scalars()
    return [(detail.account, Decimal(str(detail.value)), detail.is_advance) for detail in details]


@pytest.mark.parametrize(("advance", "expected"), [("false", False), ("true", True)])
def test_importacion_csv_conserva_is_advance(entorno_contable_aislado, tmp_path, advance: str, expected: bool) -> None:
    """El lote CSV valida, ejecuta y persiste ambas líneas con el booleano recibido."""
    app = entorno_contable_aislado.app
    batch_id, reference = _crear_lote(app, tmp_path, advance)
    service = ImportService()

    with app.app_context():
        assert service.validate(batch_id) is True
        batch = database.session.get(ImportBatch, batch_id)
        assert batch is not None
        assert batch.import_status == 3
        assert batch.total_rows == 2
        assert batch.success_rows == 0
        assert ImportBatchError.query.filter_by(batch_id=batch_id, is_current=True).count() == 0

        assert service.execute(batch_id) is True
        database.session.remove()

        batch = database.session.get(ImportBatch, batch_id)
        assert batch is not None
        assert batch.import_status == 5
        assert batch.success_rows == 2
        assert _lineas_persistidas(reference) == [
            ("1101", Decimal("100"), expected),
            ("4101", Decimal("-100"), expected),
        ]


def test_importacion_csv_rechaza_is_advance_ambiguo_sin_persistir(entorno_contable_aislado, tmp_path) -> None:
    """Un valor desconocido deja el lote inválido y no crea diario ni GL."""
    app = entorno_contable_aislado.app
    batch_id, reference = _crear_lote(app, tmp_path, "quizá")
    service = ImportService()

    with app.app_context():
        assert service.validate(batch_id) is True
        batch = database.session.get(ImportBatch, batch_id)
        assert batch is not None
        assert batch.import_status == 2
        assert batch.success_rows == 0
        errors = ImportBatchError.query.filter_by(batch_id=batch_id, is_current=True).all()
        assert len(errors) == 1
        assert errors[0].error_type == "BUSINESS_RULE"
        assert "booleano válido" in errors[0].message
        assert service.execute(batch_id) is False

        assert (
            database.session.execute(database.select(ComprobanteContable).where(ComprobanteContable.reference == reference))
            .scalars()
            .all()
            == []
        )
        assert database.session.execute(database.select(ComprobanteContableDetalle)).scalars().all() == []
        assert database.session.execute(database.select(GLEntry)).scalars().all() == []
