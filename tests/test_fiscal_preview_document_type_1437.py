# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1437: el preview fiscal recibe el tipo documental real del formulario.

Las notas de crédito reutilizan la configuración de factura en JavaScript.
La configuración debe declarar el tipo documental real para que el preview
seleccione las mismas reglas que usará la contabilización.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, Party, PurchaseInvoice, TaxRule, database
from cacao_accounting.fiscal_preview_service import fiscal_preview, get_fiscal_document_profile


@pytest.fixture
def fiscal_scene():
    """Aplicación aislada con compañía y moneda para probar el preview."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {"poolclass": StaticPool},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "MODO_ESCRITORIO": True,
        }
    )
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id=f"J-{uuid4().hex[:6]}",
                    currency="NIO",
                    country="NI",
                    enabled=True,
                    status="default",
                ),
            ]
        )
        database.session.commit()
    yield application
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def _tax_rule(*, applies_to: str, event: str, rate: str, tax_type: str = "tax", concept: str = "IVA") -> str:
    rule = TaxRule(
        company="cacao",
        name=f"Regla {event} {concept}",
        applies_to=applies_to,
        concept=concept,
        tax_type=tax_type,
        calculation_method="percentage",
        rate=Decimal(rate),
        recognition_event=event,
        currency="NIO",
        is_active=True,
    )
    database.session.add(rule)
    database.session.commit()
    return str(rule.id)


def test_purchase_credit_note_form_declares_its_document_type(app, entorno_contable, authenticated_client):
    """El alta de nota de crédito de compra envía su propio tipo al preview."""
    del app, entorno_contable

    respuesta = authenticated_client("admin").get("/buying/purchase-invoice/new?document_type=purchase_credit_note")

    assert respuesta.status_code == 200
    assert '"documentType": "purchase_credit_note"' in respuesta.get_data(as_text=True)


def test_sales_credit_note_form_declares_its_document_type(app, entorno_contable, authenticated_client):
    """El alta de nota de crédito de venta envía su propio tipo al preview."""
    del app, entorno_contable

    respuesta = authenticated_client("admin").get("/sales/sales-invoice/new?document_type=sales_credit_note")

    assert respuesta.status_code == 200
    assert '"documentType": "sales_credit_note"' in respuesta.get_data(as_text=True)


def test_purchase_credit_note_edit_declares_its_document_type(app, entorno_contable, authenticated_client):
    """Editar una nota de crédito conserva su tipo en la configuración del preview."""
    del entorno_contable
    with app.app_context():
        sufijo = uuid4().hex[:8]
        proveedor = Party(code=f"PRV-1437-{sufijo}", name=f"Proveedor 1437 {sufijo}", is_supplier=True)
        database.session.add(proveedor)
        database.session.flush()
        nota = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            document_no=f"NC-1437-{sufijo}",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            document_type="purchase_credit_note",
            is_return=True,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(nota)
        database.session.commit()
        nota_id = str(nota.id)

    respuesta = authenticated_client("admin").get(f"/buying/purchase-invoice/{nota_id}/edit")

    assert respuesta.status_code == 200
    assert '"documentType": "purchase_credit_note"' in respuesta.get_data(as_text=True)


@pytest.mark.parametrize(
    ("document_type", "applies_to", "recognition_event"),
    [
        ("purchase_credit_note", "purchase", "purchase_credit_note_confirmed"),
        ("sales_credit_note", "sales", "sales_credit_note_confirmed"),
        ("sales_return", "sales", "sales_credit_note_confirmed"),
    ],
)
def test_credit_note_profiles_use_the_posting_event(document_type, applies_to, recognition_event):
    """La matriz del preview resuelve el mismo evento que la contabilización."""
    profile = get_fiscal_document_profile(document_type)

    assert profile.document_type == document_type
    assert profile.applies_to == applies_to
    assert profile.recognition_event == recognition_event
    assert profile.supports_taxes is True


def test_credit_note_preview_ignores_invoice_rules(fiscal_scene):
    """El preview de nota de crédito toma sus reglas y no las de factura."""
    with fiscal_scene.app_context():
        _tax_rule(applies_to="sales", event="sales_invoice_confirmed", rate="15")
        _tax_rule(applies_to="sales", event="sales_credit_note_confirmed", rate="5")

        result = fiscal_preview(
            {
                "document_type": "sales_credit_note",
                "company": "cacao",
                "currency": "NIO",
                "posting_date": "2026-05-15",
                "party_type": "customer",
                "party_id": "CLI-1",
                "lines": [{"item_code": "ITEM-1", "qty": "1", "rate": "100"}],
            }
        )

    assert result["profile"]["recognition_event"] == "sales_credit_note_confirmed"
    assert [Decimal(line["rate"]) for line in result["tax_lines"]] == [Decimal("5")]
    assert Decimal(result["summary"]["document_tax_total"]) == Decimal("5")
    assert Decimal(result["summary"]["grand_total"]) == Decimal("105")


def test_regla_deduction_resta_del_total(fiscal_scene):
    """Una regla de descuento reduce el total del preview, no lo incrementa."""
    with fiscal_scene.app_context():
        _tax_rule(
            applies_to="sales",
            event="sales_invoice_confirmed",
            rate="10",
            tax_type="deduction",
            concept="Descuento",
        )

        result = fiscal_preview(
            {
                "document_type": "sales_invoice",
                "company": "cacao",
                "currency": "NIO",
                "posting_date": "2026-05-15",
                "party_type": "customer",
                "party_id": "CLI-1",
                "lines": [{"item_code": "ITEM-1", "qty": "1", "rate": "100"}],
            }
        )

    assert result["tax_lines"][0]["type"] == "deduction"
    assert Decimal(result["summary"]["document_tax_total"]) == Decimal("-10")
    assert Decimal(result["summary"]["grand_total"]) == Decimal("90")
