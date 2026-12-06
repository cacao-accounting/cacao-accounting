# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1297: las facturas aplican la plantilla fiscal elegida por el flujo."""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import (
    CompanyParty,
    Party,
    PurchaseInvoice,
    PurchaseMatchingConfig,
    SalesInvoice,
    SalesMatchingConfig,
    TaxTemplate,
    User,
    database,
)


def _authenticated_client(app):
    """Return a client authenticated as the isolated fixture administrator."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        user_id = str(admin.id)
        auth_version = admin.auth_version
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


def _party_with_templates(app, suffix: str, role: str):
    """Create a company-linked party with distinct default and explicit templates."""
    with app.app_context():
        party = Party(
            code=f"{role[:3].upper()}-1297-{suffix}",
            name=f"Tercero plantilla {suffix}",
            is_supplier=role == "purchase",
            is_customer=role == "sales",
            is_active=True,
        )
        default_template = TaxTemplate(
            name=f"Plantilla tercero {suffix}",
            company="cacao",
            template_type="buying" if role == "purchase" else "selling",
            currency="NIO",
            is_active=True,
        )
        explicit_template = TaxTemplate(
            name=f"Plantilla documento {suffix}",
            company="cacao",
            template_type="buying" if role == "purchase" else "selling",
            currency="NIO",
            is_active=True,
        )
        database.session.add_all([party, default_template, explicit_template])
        database.session.flush()
        database.session.add(
            CompanyParty(
                company="cacao",
                party_id=party.id,
                is_active=True,
                tax_template_id=default_template.id,
                allow_purchase_invoice_without_order=role == "purchase",
                allow_purchase_invoice_without_receipt=role == "purchase",
            )
        )
        database.session.commit()
        return str(party.id), str(default_template.id), str(explicit_template.id)


def _allow_unmatched_invoice(app, role: str) -> None:
    """Configure the company matching policy to allow a standalone draft invoice."""
    with app.app_context():
        if role == "purchase":
            config = database.session.execute(select(PurchaseMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
            if config is None:
                config = PurchaseMatchingConfig(
                    company="cacao",
                    matching_type="2-way",
                    require_purchase_order=False,
                    bridge_account_required=False,
                    auto_reconcile=False,
                )
                database.session.add(config)
            else:
                config.require_purchase_order = False
        else:
            config = database.session.execute(select(SalesMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
            if config is None:
                database.session.add(SalesMatchingConfig(company="cacao", matching_type="2-way", require_sales_order=False))
            else:
                config.require_sales_order = False
        database.session.commit()


def _invoice_payload(role: str, party_id: str, marker: str, explicit_template_id: str | None = None) -> dict[str, str]:
    """Build a valid one-line invoice payload for either operational flow."""
    payload = {
        "company": "cacao",
        "posting_date": "2026-05-15",
        "transaction_currency": "NIO",
        "item_code_0": "ART01",
        "item_name_0": "Articulo Comercial",
        "qty_0": "1",
        "uom_0": "UND",
        "rate_0": "100",
        "amount_0": "100",
    }
    if role == "purchase":
        payload.update(
            supplier_id=party_id,
            supplier_invoice_no=marker,
            document_type="purchase_invoice",
        )
    else:
        payload.update(customer_id=party_id, remarks=marker)
    if explicit_template_id:
        payload["tax_template_id"] = explicit_template_id
    return payload


def test_factura_manual_hereda_plantilla_fiscal_del_tercero(entorno_contable_aislado):
    """Purchase and sales invoice drafts persist the linked party's default template."""
    app = entorno_contable_aislado.app
    client = _authenticated_client(app)
    for role, endpoint, model in (
        ("purchase", "/buying/purchase-invoice/new", PurchaseInvoice),
        ("sales", "/sales/sales-invoice/new", SalesInvoice),
    ):
        suffix = uuid4().hex[:8]
        party_id, default_id, _explicit_id = _party_with_templates(app, suffix, role)
        _allow_unmatched_invoice(app, role)

        response = client.post(endpoint, data=_invoice_payload(role, party_id, f"PARTY-{suffix}"))

        assert response.status_code == 302, response.get_data(as_text=True)
        with app.app_context():
            document = database.session.execute(
                select(model).filter_by(supplier_invoice_no=f"PARTY-{suffix}")
                if role == "purchase"
                else select(model).filter_by(remarks=f"PARTY-{suffix}")
            ).scalar_one()
            assert document.tax_template_id == default_id


def test_plantilla_explicita_del_documento_prevalece(entorno_contable_aislado):
    """A purchase invoice draft keeps its explicit template over the party default."""
    app = entorno_contable_aislado.app
    client = _authenticated_client(app)
    suffix = uuid4().hex[:8]
    party_id, _default_id, explicit_id = _party_with_templates(app, suffix, "purchase")
    _allow_unmatched_invoice(app, "purchase")
    marker = f"EXPLICIT-{suffix}"

    response = client.post(
        "/buying/purchase-invoice/new",
        data=_invoice_payload("purchase", party_id, marker, explicit_id),
    )

    assert response.status_code == 302, response.get_data(as_text=True)
    with app.app_context():
        document = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no=marker)).scalar_one()
        assert document.tax_template_id == explicit_id
