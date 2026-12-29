# SPDX-License-Identifier: Apache-2.0
"""Reglas compartidas de validación y confirmación de borradores operativos."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.contabilidad.posting import submit_document
from cacao_accounting.database import StockEntry, StockEntryItem, database
from cacao_accounting.document_flow import validate_submit_prerequisites
from cacao_accounting.i18n import _


def validate_stock_entry_submission(registro: StockEntry):
    """Valida el borrador antes de solicitar revisión o confirmar."""
    items = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=registro.id)).scalars().all()
    validate_submit_prerequisites(
        registro,
        items=items,
        require_party=False,
        require_warehouse=True,
        require_qty_positive=registro.purpose not in {"stock_reconciliation", "adjustment_positive", "adjustment_negative"},
        require_rate_positive=registro.purpose not in {"adjustment_positive", "adjustment_negative"},
    )
    if registro.purpose in {"adjustment_positive", "adjustment_negative"}:
        if any(Decimal(str(item.qty or 0)) == 0 and Decimal(str(item.amount or 0)) <= 0 for item in items):
            raise ValueError(_("Un ajuste de solo valor requiere un monto mayor a cero."))
    from cacao_accounting.inventario.service import validate_batch_serial_draft

    validate_batch_serial_draft(items)


def apply_stock_entry_submission(registro: StockEntry, record_submission):
    """Aplica la transición validada dentro de la transacción del llamador."""
    submit_document(registro)
    record_submission(registro)
