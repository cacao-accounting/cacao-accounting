# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1297: la plantilla fiscal del tercero se usa cuando el documento no trae una."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.compras.services import _resolve_purchase_tax_template
from cacao_accounting.database import CompanyParty, Party, TaxTemplate, database
from cacao_accounting.ventas.services import _resolve_sales_tax_template


def test_resuelve_plantilla_del_proveedor_y_cliente(entorno_contable_aislado):
    """El documento sin plantilla hereda la configurada en CompanyParty."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        supplier = Party(
            code=f"SUP-1297-{suffix}",
            name="Proveedor plantilla",
            is_supplier=True,
            is_active=True,
        )
        customer = Party(
            code=f"CLI-1297-{suffix}",
            name="Cliente plantilla",
            is_customer=True,
            is_active=True,
        )
        buying = TaxTemplate(
            name=f"Compra {suffix}",
            company="cacao",
            template_type="buying",
            currency="NIO",
            is_active=True,
        )
        selling = TaxTemplate(
            name=f"Venta {suffix}",
            company="cacao",
            template_type="selling",
            currency="NIO",
            is_active=True,
        )
        database.session.add_all([supplier, customer, buying, selling])
        database.session.flush()
        database.session.add_all(
            [
                CompanyParty(
                    company="cacao",
                    party_id=supplier.id,
                    is_active=True,
                    tax_template_id=buying.id,
                ),
                CompanyParty(
                    company="cacao",
                    party_id=customer.id,
                    is_active=True,
                    tax_template_id=selling.id,
                ),
            ]
        )
        database.session.commit()

        purchase_template = _resolve_purchase_tax_template(
            company="cacao",
            supplier_id=supplier.id,
            explicit_template_id=None,
            transaction_currency="NIO",
        )
        sales_template = _resolve_sales_tax_template(
            company="cacao",
            customer_id=customer.id,
            explicit_template_id=None,
            transaction_currency="NIO",
        )

    assert purchase_template == buying.id
    assert sales_template == selling.id


def test_plantilla_explicita_del_documento_prevalece(entorno_contable_aislado):
    """Una plantilla elegida en el documento no se reemplaza por la del tercero."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        supplier = Party(
            code=f"SUP-1297-E-{suffix}",
            name="Proveedor explícito",
            is_supplier=True,
            is_active=True,
        )
        party_template = TaxTemplate(name=f"Compra tercero {suffix}", company="cacao", template_type="buying")
        explicit_template = TaxTemplate(name=f"Compra documento {suffix}", company="cacao", template_type="buying")
        database.session.add_all([supplier, party_template, explicit_template])
        database.session.flush()
        database.session.add(
            CompanyParty(
                company="cacao",
                party_id=supplier.id,
                is_active=True,
                tax_template_id=party_template.id,
            )
        )
        database.session.commit()

        resolved = _resolve_purchase_tax_template(
            company="cacao",
            supplier_id=supplier.id,
            explicit_template_id=explicit_template.id,
            transaction_currency=None,
        )

    assert resolved == explicit_template.id
