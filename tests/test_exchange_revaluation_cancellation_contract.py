# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1313: la revaluación solo se anula por su flujo dedicado."""

from datetime import date

import pytest

from cacao_accounting.contabilidad.journal_service import JournalValidationError, cancel_submitted_journal
from cacao_accounting.database import ComprobanteContable, GLEntry, database

FECHA = date(2026, 5, 15)


def _revaluation_journal() -> str:
    """Crea el comprobante de soporte que produce una revaluación."""
    journal = ComprobanteContable(
        entity="cacao",
        date=FECHA,
        status="submitted",
        voucher_type="exchange_revaluation",
        voucher_id="RUN-1313",
        document_no="REV-1313",
    )
    database.session.add(journal)
    database.session.commit()
    return str(journal.id)


def test_anulacion_generica_del_journal_de_revaluacion_se_bloquea(entorno_contable_aislado):
    """El servicio genérico guía a la operación dedicada y no cambia evidencia."""
    app = entorno_contable_aislado.app
    with app.app_context():
        journal_id = _revaluation_journal()
        journal = database.session.get(ComprobanteContable, journal_id)
        assert journal is not None
        gl_before = (
            database.session.execute(
                database.select(GLEntry.id).filter_by(voucher_type=journal.voucher_type, voucher_id=journal.voucher_id)
            )
            .scalars()
            .all()
        )

        with pytest.raises(JournalValidationError, match="flujo dedicado"):
            cancel_submitted_journal(journal_id, reason="Intento genérico")

        journal = database.session.get(ComprobanteContable, journal_id)
        assert journal is not None and journal.status == "submitted"
        gl_after = (
            database.session.execute(
                database.select(GLEntry.id).filter_by(voucher_type=journal.voucher_type, voucher_id=journal.voucher_id)
            )
            .scalars()
            .all()
        )
        assert gl_after == gl_before
