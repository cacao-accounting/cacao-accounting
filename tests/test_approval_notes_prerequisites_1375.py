# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1375: las notas no evitan la revalidación final de aprobación."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import Party, PurchaseInvoice, SalesInvoice, database


@pytest.mark.parametrize(
    ("doctype", "model", "party_field", "document_type"),
    [
        ("sales_credit_note", SalesInvoice, "customer_id", "sales_credit_note"),
        ("sales_debit_note", SalesInvoice, "customer_id", "sales_debit_note"),
        ("purchase_credit_note", PurchaseInvoice, "supplier_id", "purchase_credit_note"),
        ("purchase_debit_note", PurchaseInvoice, "supplier_id", "purchase_debit_note"),
    ],
)
def test_nota_sin_lineas_falla_en_validacion_final(entorno_contable, doctype, model, party_field, document_type):
    """La validación no retorna antes de consultar líneas y prerrequisitos."""
    with entorno_contable.app.app_context():
        party_code = "CLI001" if party_field == "customer_id" else "PRV001"
        party = database.session.execute(database.select(Party).filter_by(code=party_code)).scalar_one()
        document = model(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            document_no=f"DOC-1375-{doctype}",
            document_type=document_type,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            **{party_field: party.id},
        )
        database.session.add(document)
        database.session.flush()

        with pytest.raises(ValueError):
            ApprovalEngine._validate_final_submission(doctype, document)
