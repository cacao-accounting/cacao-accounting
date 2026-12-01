# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1686: preview, guardado y posting comparten un único motor fiscal."""

from __future__ import annotations

import inspect
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.accounting_engine.fiscal.engine import FiscalEngine
from cacao_accounting.database import (
    CompanyParty,
    Party,
    SalesInvoice,
    Tax,
    TaxRule,
    TaxTemplate,
    TaxTemplateItem,
    database,
)
from cacao_accounting.fiscal_persistence_service import (
    calculate_document_total_with_taxes,
    load_document_fiscal_lines,
    persist_document_fiscal_snapshot,
)
from cacao_accounting.fiscal_preview_service import fiscal_preview
from cacao_accounting.tax_pricing_service import calculate_taxes

FECHA = date(2026, 5, 15)


def _template(suffix: str, rate: str = "10") -> TaxTemplate:
    """Crea una plantilla de venta con un impuesto aditivo."""
    tax = Tax(
        id=f"TAX-1686-{suffix}",
        name=f"IVA plantilla {suffix}",
        rate=Decimal(rate),
        tax_type="percentage",
        applies_to="sales",
        is_active=True,
    )
    template = TaxTemplate(
        name=f"Plantilla 1686 {suffix}",
        company="cacao",
        template_type="selling",
        currency="NIO",
        is_active=True,
    )
    database.session.add_all([tax, template])
    database.session.flush()
    database.session.add(
        TaxTemplateItem(
            tax_template_id=template.id,
            tax_id=tax.id,
            sequence=10,
            calculation_base="net_document",
            behavior="additive",
            is_inclusive=False,
        )
    )
    database.session.flush()
    return template


def _rule(suffix: str, rate: str = "15") -> TaxRule:
    """Crea una regla general de venta."""
    rule = TaxRule(
        company="cacao",
        name=f"Regla general {suffix}",
        applies_to="sales",
        concept=f"IVA general {suffix}",
        tax_type="tax",
        calculation_method="percentage",
        rate=Decimal(rate),
        recognition_event="sales_invoice_confirmed",
        currency="NIO",
        is_active=True,
    )
    database.session.add(rule)
    database.session.flush()
    return rule


def _document(template_id: str | None = None) -> SalesInvoice:
    """Documento mínimo para el cálculo de total y snapshot."""
    return SalesInvoice(
        company="cacao",
        document_type="sales_invoice",
        posting_date=FECHA,
        transaction_currency="NIO",
        base_currency="NIO",
        tax_template_id=template_id,
    )


def _preview(template_id: str | None = None, *, party_id: str | None = None) -> dict:
    """Payload de preview equivalente a una factura de 100."""
    payload = {
        "document_type": "sales_invoice",
        "company": "cacao",
        "posting_date": FECHA.isoformat(),
        "currency": "NIO",
        "lines": [{"qty": "1", "rate": "100", "amount": "100"}],
    }
    if template_id:
        payload["tax_template_id"] = template_id
    if party_id:
        payload["party_id"] = party_id
    return payload


def test_payload_sin_plantilla_usa_reglas_generales(entorno_contable_aislado):
    """Preview y guardado aplican la misma regla general."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        _rule(suffix)
        template_preview = fiscal_preview(_preview())
        total = calculate_document_total_with_taxes(_document(), Decimal("100"), [])

    assert Decimal(template_preview["summary"]["document_tax_total"]) == Decimal("15")
    assert total == Decimal("115.00")


def test_plantilla_del_documento_prevalece_sobre_reglas_generales(entorno_contable_aislado):
    """Una plantilla explícita no se suma a las reglas generales."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        _rule(suffix, rate="15")
        template = _template(suffix, rate="10")
        preview = fiscal_preview(_preview(template.id))
        total = calculate_document_total_with_taxes(_document(template.id), Decimal("100"), [])

    assert Decimal(preview["summary"]["document_tax_total"]) == Decimal("10")
    assert total == Decimal("110.00")


def test_plantilla_predeterminada_del_tercero_llega_al_preview(entorno_contable_aislado):
    """El preview resuelve la plantilla configurada en CompanyParty."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        template = _template(suffix, rate="8")
        company_party = database.session.execute(
            select(CompanyParty).filter_by(company="cacao", party_id=customer.id)
        ).scalar_one_or_none()
        if company_party is None:
            company_party = CompanyParty(company="cacao", party_id=customer.id, is_active=True)
            database.session.add(company_party)
        company_party.tax_template_id = template.id
        database.session.flush()

        preview = fiscal_preview(_preview(party_id=customer.id))

    assert Decimal(preview["summary"]["document_tax_total"]) == Decimal("8")


def test_sin_plantilla_ni_reglas_el_total_es_el_subtotal(entorno_contable_aislado):
    """La ausencia de configuración no inventa impuestos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        preview = fiscal_preview(_preview())
        total = calculate_document_total_with_taxes(_document(), Decimal("100"), [])

    assert Decimal(preview["summary"]["document_tax_total"]) == Decimal("0")
    assert total == Decimal("100.00")


def test_linea_manual_es_consistente_entre_preview_y_guardado(entorno_contable_aislado):
    """Una línea manual usa el mismo motor en preview y persistencia."""
    app = entorno_contable_aislado.app
    with app.app_context():
        payload = _preview()
        payload["tax_lines"] = [
            {
                "source_rule_id": "MANUAL-1686",
                "manual": True,
                "concept": "Ajuste manual",
                "type": "tax",
                "calculation_method": "percentage",
                "rate": "10",
                "base_amount": "100",
                "amount": "10",
            }
        ]
        preview = fiscal_preview(payload)
        total = calculate_document_total_with_taxes(
            _document(),
            Decimal("100"),
            [],
            tax_lines_payload=payload["tax_lines"],
        )

    assert Decimal(preview["summary"]["document_tax_total"]) == Decimal("10")
    assert total == Decimal("110.00")


def test_snapshot_de_plantilla_conserva_lineas_canonicas(entorno_contable_aislado):
    """La plantilla aprobada se persiste como snapshot reproducible."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        template = _template(suffix, rate="10")
        preview = fiscal_preview(_preview(template.id))
        total = calculate_document_total_with_taxes(_document(template.id), Decimal("100"), [])
        document_id = f"INV-1686-{suffix}"
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=document_id,
            currency="NIO",
            tax_lines=preview["tax_lines"],
            tax_summary=preview["summary"],
            server_subtotal=Decimal("100"),
            server_total=total,
            document=_document(template.id),
        )
        database.session.commit()
        rows = load_document_fiscal_lines("sales_invoice", document_id)

    assert [row.amount for row in rows] == [Decimal("10.0000")]
    assert rows[0].base_amount == Decimal("100.0000")


def test_calculate_taxes_es_solo_un_adaptador_del_motor(entorno_contable_aislado, monkeypatch):
    """La interfaz histórica no calcula por su cuenta: invoca FiscalEngine."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        template = _template(suffix, rate="10")
        calls: list[object] = []
        original = FiscalEngine.calculate

        def observed(self, context):
            calls.append(context)
            return original(self, context)

        monkeypatch.setattr(FiscalEngine, "calculate", observed)
        resultado = calculate_taxes(
            SimpleNamespace(company="cacao", _tax_items=[SimpleNamespace(amount=Decimal("100"))]),
            template.id,
        )

    assert calls
    assert resultado.lines[0].amount == Decimal("10.0000")


def test_guard_arquitectonico_no_permite_segundo_calculador():
    """El módulo de pricing conserva precios, pero no un algoritmo fiscal propio."""
    source = inspect.getsource(calculate_taxes)
    assert "calculate_document_fiscal_result" in source
    module_source = inspect.getsource(inspect.getmodule(calculate_taxes))
    for removed in (
        "_calculate_template_item_tax",
        "_inclusive_tax_bases",
        "_previous_total_inclusive_amounts",
        "_apply_tax_result",
    ):
        assert removed not in module_source
