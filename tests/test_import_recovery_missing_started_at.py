# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1203: la recuperación incluye lotes en proceso sin `started_at`."""

from __future__ import annotations

# pylint: disable=protected-access

from cacao_accounting.database import database
from cacao_accounting.imports.models import ImportBatch, ImportBatchError
from cacao_accounting.imports.services.import_service import ImportService
from cacao_accounting.imports.utils.recovery import recover_crashed_batches


def test_lote_en_proceso_sin_marca_se_recupera(entorno_contable_aislado):
    """Un lote en estado 4 sin `started_at` no queda zombi."""
    app = entorno_contable_aislado.app
    with app.app_context():
        lote = ImportBatch(
            company_id="cacao",
            record_type="journal_entry",
            source_format="csv",
            source_filename="lote.csv",
            import_status=4,
            started_at=None,
        )
        database.session.add(lote)
        database.session.commit()
        lote_id = lote.id

    with app.app_context():
        recuperados = recover_crashed_batches()

        assert recuperados == 1
        persistido = database.session.get(ImportBatch, lote_id)
        assert persistido.import_status == 7
        errores = database.session.execute(database.select(ImportBatchError).filter_by(batch_id=lote_id)).scalars().all()
        assert len(errores) == 1
        assert errores[0].error_type == "SYSTEM_TIMEOUT"


def test_worker_no_persiste_documento_si_recovery_ya_gano(entorno_contable_aislado):
    """Un lote recuperado no puede crear documentos financieros tardíos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        lote = ImportBatch(
            company_id="cacao",
            record_type="journal_entry",
            source_format="csv",
            source_filename="lote.csv",
            import_status=7,
            started_at=None,
        )
        database.session.add(lote)
        database.session.commit()
        lote_id = lote.id
        persistencias = []

        class Adapter:
            """Registra si el worker intentó persistir después de perder el lote."""

            @staticmethod
            def build_document(_rows, _context):
                """Devuelve un documento mínimo para alcanzar la persistencia."""
                return {}

            @staticmethod
            def persist_document(document):
                """Registra una llamada que no debe ocurrir tras recovery."""
                persistencias.append(document)

        resultado = ImportService()._process_document(Adapter(), "doc-1", [{}], {}, lote, lote_id)

        assert resultado is None
        assert not persistencias
        assert lote.import_status == 7
        errores = database.session.execute(database.select(ImportBatchError).filter_by(batch_id=lote_id)).scalars().all()
        assert errores == []
