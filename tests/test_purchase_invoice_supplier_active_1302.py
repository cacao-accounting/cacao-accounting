# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1302: la factura no se aprueba con proveedor inactivo o sin vínculo activo."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import CompanyParty, GLEntry, Party, PurchaseInvoice, User, database


def _draft_invoice(app) -> tuple[str, str, str]:
    """Crea una factura borrador con proveedor y vínculo inicialmente activos."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        supplier = Party(
            code=f"SUP-1302-{suffix}",
            name=f"Proveedor 1302 {suffix}",
            is_supplier=True,
            is_active=True,
        )
        database.session.add(supplier)
        database.session.flush()
        membership = CompanyParty(company="cacao", party_id=supplier.id, is_active=True)
        invoice = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 11, 1),
            docstatus=0,
            document_no=f"PI-1302-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_type="purchase_invoice",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add_all([membership, invoice])
        database.session.commit()
        return supplier.id, membership.id, invoice.id


def _admin_client(app):
    """Autentica un administrador de la aplicación de prueba aislada."""
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin_id, auth_version = admin.id, admin.auth_version
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


@pytest.mark.parametrize("invalidity", ["inactive_supplier", "inactive_membership"])
def test_submit_rechaza_proveedor_revocado_y_no_contabiliza(entorno_contable_aislado, invalidity):
    """Un cambio de vigencia posterior al borrador bloquea el submit sin asientos."""
    app = entorno_contable_aislado.app
    supplier_id, membership_id, invoice_id = _draft_invoice(app)
    with app.app_context():
        if invalidity == "inactive_supplier":
            database.session.get(Party, supplier_id).is_active = False
        else:
            database.session.get(CompanyParty, membership_id).is_active = False
        database.session.commit()

    response = _admin_client(app).post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)

    assert response.status_code == 200
    expected_message = (
        "no está habilitado como proveedor" if invalidity == "inactive_supplier" else "no está habilitado para la compañía"
    )
    assert expected_message in response.get_data(as_text=True)
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 0
        assert database.session.execute(database.select(GLEntry.id).filter_by(voucher_id=invoice_id)).first() is None


@pytest.mark.parametrize("invalidity", ["inactive_supplier", "inactive_membership"])
def test_edit_rechaza_proveedor_revocado_y_conserva_el_borrador(entorno_contable_aislado, invalidity):
    """La edición revalida la vigencia antes de reescribir líneas o relaciones."""
    from cacao_accounting.compras.services import _handle_purchase_invoice_edit_post

    app = entorno_contable_aislado.app
    supplier_id, membership_id, invoice_id = _draft_invoice(app)
    with app.app_context():
        if invalidity == "inactive_supplier":
            database.session.get(Party, supplier_id).is_active = False
        else:
            database.session.get(CompanyParty, membership_id).is_active = False
        database.session.commit()
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        version = invoice.version
        with app.test_request_context(
            "/purchase-invoice/edit",
            method="POST",
            data={"version": str(version), "supplier_id": supplier_id, "company": "cacao"},
        ):
            response = _handle_purchase_invoice_edit_post(invoice)

        assert response.status_code == 302
        database.session.expire_all()
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.supplier_id == supplier_id and invoice.docstatus == 0
        assert invoice.version == version
        assert database.session.execute(database.select(GLEntry.id).filter_by(voucher_id=invoice_id)).first() is None
