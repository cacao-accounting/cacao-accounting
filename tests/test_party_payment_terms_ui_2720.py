# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2720: condiciones de pago configurables para clientes y proveedores."""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import CompanyParty, Party, PaymentTerms, User, database


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _terms() -> PaymentTerms:
    """Condiciones de pago activas del escenario."""
    terms = PaymentTerms(name=f"30 días {uuid4().hex[:6]}", due_days=30, is_active=True)
    database.session.add(terms)
    database.session.commit()
    return terms


def test_cliente_y_proveedor_persisten_sus_condiciones_de_pago(entorno_contable_aislado):
    """La asignación por compañía se guarda y se muestra al reabrir el formulario."""
    app = entorno_contable_aislado.app
    with app.app_context():
        terms = _terms()
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        customer_id, supplier_id, terms_id = customer.id, supplier.id, terms.id
        terms_name = terms.name

    client = _authenticated_client(app, admin_id)
    for path, party_id in (
        (f"/sales/customer/{customer_id}/company-settings", customer_id),
        (f"/buying/supplier/{supplier_id}/company-settings", supplier_id),
    ):
        response = client.post(
            path,
            data={"company": "cacao", "company_is_active": "1", "payment_terms_id": terms_id},
        )
        assert response.status_code == 302
        with app.app_context():
            settings = database.session.execute(select(CompanyParty).filter_by(party_id=party_id)).scalar_one()
            assert settings.payment_terms_id == terms_id

    with app.app_context():
        html = _authenticated_client(app, admin_id).get(f"/sales/customer/{customer_id}/edit").get_data(as_text=True)
    assert terms_name in html


def test_condiciones_inexistentes_se_rechazan(entorno_contable_aislado):
    """Un identificador forjado no se persiste."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        customer_id = database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one()

    response = _authenticated_client(app, admin_id).post(
        f"/sales/customer/{customer_id}/company-settings",
        data={"company": "cacao", "company_is_active": "1", "payment_terms_id": "NO-EXISTE"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "no existen" in response.get_data(as_text=True)
    with app.app_context():
        settings = database.session.execute(select(CompanyParty).filter_by(party_id=customer_id)).scalar_one_or_none()
        assert settings is None or settings.payment_terms_id is None
