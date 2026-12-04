# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1375: las notas no evitan la revalidación final de aprobación."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import (
    ApprovalAction,
    ApprovalRequest,
    GLEntry,
    Party,
    PurchaseInvoice,
    SalesInvoice,
    User,
    database,
)


@pytest.mark.parametrize(
    ("doctype", "model", "party_field", "document_type"),
    [
        ("sales_credit_note", SalesInvoice, "customer_id", "sales_credit_note"),
        ("sales_debit_note", SalesInvoice, "customer_id", "sales_debit_note"),
        ("purchase_credit_note", PurchaseInvoice, "supplier_id", "purchase_credit_note"),
        ("purchase_debit_note", PurchaseInvoice, "supplier_id", "purchase_debit_note"),
    ],
)
def test_nota_sin_lineas_no_se_aprueba(entorno_contable, monkeypatch, doctype, model, party_field, document_type):
    """Final approval rejects notes without lines and preserves the pending request."""
    app = entorno_contable.app
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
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
        request = ApprovalRequest(
            document_type=doctype,
            document_id=document.id,
            company_id="cacao",
            requested_by=admin.id,
            current_level=1,
            required_level=1,
            status="Pending Approval",
        )
        database.session.add(request)
        database.session.commit()

        with pytest.raises(ValueError, match="al menos una linea de detalle"):
            ApprovalEngine.approve(document, admin, request=request)
        database.session.rollback()

        persisted_request = database.session.get(ApprovalRequest, request.id)
        persisted_document = database.session.get(model, document.id)
        actions = (
            database.session.execute(database.select(ApprovalAction).filter_by(approval_request_id=request.id)).scalars().all()
        )
        ledger_entries = database.session.execute(database.select(GLEntry).filter_by(voucher_id=document.id)).scalars().all()
        assert persisted_request is not None and persisted_request.status == "Pending Approval"
        assert persisted_document is not None and persisted_document.docstatus == 0
        assert actions == []
        assert ledger_entries == []
