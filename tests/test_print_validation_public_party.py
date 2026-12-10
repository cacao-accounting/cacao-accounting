# SPDX-License-Identifier: Apache-2.0

"""#2569: la verificación pública identifica al tercero del documento."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from cacao_accounting.database import SalesInvoice, database
from cacao_accounting.printing.validation import ValidationService


def test_validacion_publica_muestra_el_nombre_del_tercero_escapado(app, entorno_contable, monkeypatch):
    """La página QR muestra el tercero validado y escapa HTML proporcionado como nombre."""
    del entorno_contable
    token = uuid4().hex
    party_name = "<Cliente & asociado>"
    record = SimpleNamespace(
        public_token=token,
        company_code="cacao",
        document_type="sales_invoice",
        document_id=f"QR-{token[:8]}",
        document_number="F-QR-1",
        document_date=date(2026, 5, 15),
        document_status="posted",
    )
    with app.app_context():
        invoice = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_type="sales_invoice",
            transaction_currency="NIO",
            customer_name=party_name,
        )
        database.session.add(invoice)
        database.session.flush()
        invoice_id = invoice.id
        data = ValidationService().extract_document_data(invoice)
        assert data is not None
        assert data["party_name"] == party_name
        database.session.commit()

    monkeypatch.setattr("cacao_accounting.printing.routes.external_validation_enabled", lambda: True)

    def validation_result(self, requested_token: str):
        """Provide a stable, valid result from the public token verifier."""
        del self
        assert requested_token == token
        return {
            "status": "valid",
            "record": record,
            "data": data,
        }

    monkeypatch.setattr(ValidationService, "validate_token", validation_result)
    response = app.test_client().get(f"/public/validate_doc/{token}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Tercero:" in html
    assert "&lt;Cliente &amp; asociado&gt;" in html
    assert party_name not in html
    with app.app_context():
        database.session.delete(database.session.get(SalesInvoice, invoice_id))
        database.session.commit()
