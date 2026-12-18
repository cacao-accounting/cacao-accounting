# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Tax-rule administration preserves input and enforces fiscal domains."""

import re
from datetime import date
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.accounting_engine.common.context import CalculationContext, ItemContext
from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.accounting_engine.fiscal.engine import FiscalEngine
from cacao_accounting.database import (
    Accounts,
    CompanyParty,
    DocumentTaxLine,
    DocumentTaxSummary,
    Entity,
    GLEntry,
    Item,
    Modules,
    Party,
    PaymentEntry,
    SalesInvoice,
    SalesInvoiceItem,
    TaxRule,
    User,
    database,
)
from cacao_accounting.accounting_engine.document_builders import build_calculation_context
from cacao_accounting.contabilidad.posting_service import PostingError, submit_document
from cacao_accounting.fiscal_persistence_service import persist_document_fiscal_snapshot
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.tax_rule_service import build_tax_rule_contexts


@pytest.fixture
def active_admin_module(app):
    """Enable the real administration module for this route-level scenario."""
    with app.app_context():
        module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if module is None:
            module = Modules(module="admin", default=False, enabled=True)
            database.session.add(module)
            was_created = True
            was_enabled = True
        else:
            was_created = False
            was_enabled = module.enabled
            module.enabled = True
        database.session.commit()

    yield

    with app.app_context():
        module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if module is not None:
            if was_created:
                database.session.delete(module)
            else:
                module.enabled = was_enabled
            database.session.commit()


def test_invalid_tax_rule_reference_rerenders_submitted_business_values(
    app, authenticated_client, entorno_contable, active_admin_module
):
    """An invalid account cannot save a tax rule or erase its submitted values."""
    suffix = uuid4().hex[:8]
    rule_name = f"IVA de importación {suffix}"
    data = {
        "name": rule_name,
        "company": "cacao",
        "concept": "impuesto de importación",
        "applies_to": "purchase",
        "level": "transaction",
        "tax_type": "withholding",
        "calculation_method": "percentage",
        "rate": "12.50",
        "account_id": f"MISSING-{suffix}",
        "currency": "NIO",
        "recognition_event": "purchase_invoice_confirmed",
        "sequence": "25",
    }

    response = authenticated_client().post("/settings/tax-rules", data=data)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f'value="{rule_name}"' in html
    assert 'name="concept"' in html and 'value="impuesto de importación"' in html
    assert '<option value="purchase" selected>' in html
    assert 'name="rate"' in html and 'value="12.50"' in html
    assert f'value="MISSING-{suffix}"' in html
    with app.app_context():
        assert database.session.execute(database.select(TaxRule).filter_by(name=rule_name)).scalar_one_or_none() is None


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("applies_to", "garbage"),
        ("level", "unknown"),
        ("tax_type", "mystery"),
        ("calculation_method", "mystery"),
        ("calculation_method", "quantity"),
        ("base_mode", "other"),
        ("accounting_treatment", "unknown"),
        ("recognition_event", "whenever"),
        ("allocation_method", "by_amount"),
    ],
)
def test_invalid_fiscal_domain_is_rejected_before_it_can_change_a_report(
    app, authenticated_client, entorno_contable, active_admin_module, field, invalid_value
):
    """A tampered enum cannot persist a tax rule that builders omit or miscalculate."""
    suffix = uuid4().hex[:8]
    rule_name = f"Regla fiscal inválida {suffix}"
    data = {
        "name": rule_name,
        "company": "cacao",
        "concept": "iva",
        "applies_to": "purchase",
        "level": "transaction",
        "tax_type": "tax",
        "calculation_method": "percentage",
        "rate": "15",
        "amount": "0",
        "base_mode": "goods",
        "accounting_treatment": "separate_tax_account",
        "recognition_event": "invoice",
        "currency": "NIO",
        "sequence": "10",
        field: invalid_value,
    }

    client = authenticated_client()
    response = client.post("/settings/tax-rules", data=data)

    assert response.status_code == 200
    with app.app_context():
        assert database.session.execute(database.select(TaxRule).filter_by(name=rule_name)).scalar_one_or_none() is None

    valid_data = {
        **data,
        field: {
            "applies_to": "purchase",
            "level": "transaction",
            "tax_type": "tax",
            "calculation_method": "percentage",
            "base_mode": "goods",
            "accounting_treatment": "separate_tax_account",
            "recognition_event": "invoice",
            "allocation_method": "by_value",
        }[field],
        "is_active": "on",
        "affects_document_total": "on",
    }
    assert client.post("/settings/tax-rules", data=valid_data).status_code == 302
    with app.app_context():
        rule = database.session.execute(database.select(TaxRule).filter_by(name=rule_name)).scalar_one()
        rule_id = rule.id

    update_response = client.post(f"/settings/tax-rules/{rule_id}/edit", data=data)

    assert update_response.status_code == 200
    with app.app_context():
        database.session.expire_all()
        persisted_rule = database.session.get(TaxRule, rule_id)
        assert persisted_rule is not None
        assert getattr(persisted_rule, field) == valid_data[field]


def test_valid_fiscal_domains_reach_context_and_calculate_capitalized_tax(
    app, authenticated_client, entorno_contable, active_admin_module
):
    """The selected purchase event and treatment survive persistence and affect the fiscal result."""
    rule_name = f"Arancel capitalizable {uuid4().hex[:8]}"
    response = authenticated_client().post(
        "/settings/tax-rules",
        data={
            "name": rule_name,
            "company": "cacao",
            "concept": "arancel",
            "applies_to": "purchase",
            "level": "item",
            "tax_type": "charge",
            "calculation_method": "fixed",
            "rate": "0",
            "amount": "5",
            "base_mode": "accumulated",
            "accounting_treatment": "capitalizable_inventory_cost",
            "recognition_event": "purchase_invoice_confirmed",
            "currency": "NIO",
            "sequence": "10",
            "is_active": "on",
            "affects_document_total": "on",
        },
    )
    assert response.status_code == 302

    credit_note_rules = {
        "purchase_credit_note_confirmed": ("purchase", f"NC compra {uuid4().hex[:8]}"),
        "sales_credit_note_confirmed": ("sales", f"NC venta {uuid4().hex[:8]}"),
    }
    client = authenticated_client()
    for event, (direction, name) in credit_note_rules.items():
        credit_response = client.post(
            "/settings/tax-rules",
            data={
                "name": name,
                "company": "cacao",
                "concept": "nota_credito",
                "applies_to": direction,
                "level": "transaction",
                "tax_type": "tax",
                "calculation_method": "fixed",
                "rate": "0",
                "amount": "5",
                "base_mode": "goods",
                "accounting_treatment": "separate_tax_account",
                "recognition_event": event,
                "currency": "NIO",
                "sequence": "10",
                "is_active": "on",
                "affects_document_total": "on",
            },
        )
        assert credit_response.status_code == 302

    with app.app_context():
        contexts = build_tax_rule_contexts(
            company="cacao",
            applies_to="purchase",
            currency="NIO",
            recognition_event="purchase_invoice_confirmed",
        )
        contexts = [rule for rule in contexts if rule.name == rule_name]
        assert len(contexts) == 1
        invoice_rules = build_tax_rule_contexts(
            company="cacao", applies_to="purchase", currency="NIO", recognition_event="invoice"
        )
        assert all(rule.name != rule_name for rule in invoice_rules)
        for event, (direction, name) in credit_note_rules.items():
            matching_rules = build_tax_rule_contexts(
                company="cacao",
                applies_to=direction,
                currency="NIO",
                recognition_event=event,
            )
            assert [rule.name for rule in matching_rules if rule.name == name] == [name]
            assert all(
                rule.name != name
                for rule in build_tax_rule_contexts(
                    company="cacao",
                    applies_to=direction,
                    currency="NIO",
                    recognition_event="invoice",
                )
            )

    calculation = CalculationContext(
        company_id="cacao",
        document_type="purchase_invoice",
        event_type="purchase_invoice_confirmed",
        transaction_direction="purchase",
        transaction_date=date(2026, 5, 1),
        posting_date=date(2026, 5, 1),
        party_type="supplier",
        party_id="SUPPLIER",
        currency="NIO",
        company_currency="NIO",
        items=[
            ItemContext(
                line_id="line-1",
                item_id="item-1",
                description="Material importado",
                quantity=Decimal("3"),
                unit_price=Decimal("100"),
                gross_amount=Decimal("300"),
                net_amount=Decimal("300"),
            )
        ],
        tax_rules=contexts,
    )
    result = FiscalEngine().calculate(calculation)

    assert result.errors == []
    assert result.capitalizable_tax_total == Decimal("5.0000")
    assert result.tax_lines[0].recognition_event == "purchase_invoice_confirmed"
    assert result.tax_lines[0].accounting_treatment == "capitalizable_inventory_cost"
    assert result.tax_lines[0].affects_inventory is True

    unsupported_rule = replace(contexts[0], calculation_method="quantity")
    unsupported_result = FiscalEngine().calculate(replace(calculation, tax_rules=[unsupported_rule]))
    assert unsupported_result.tax_lines == []
    assert any("método de cálculo fiscal no está soportado" in error for error in unsupported_result.errors)


def test_unsupported_manual_method_preserves_existing_fiscal_snapshot(app, entorno_contable):
    """Reject a forged manual method before replacing the document's persisted fiscal evidence."""
    document_type = "sales_invoice"
    document_id = uuid4().hex[:26]
    valid_line = {
        "manual": True,
        "source_rule_id": f"MANUAL-{document_id}",
        "concept": "cargo manual",
        "type": "charge",
        "calculation_method": "manual",
        "base_amount": "100",
        "rate": "0",
        "amount": "5",
        "accounting_treatment": "separate_tax_account",
        "affects_document_total": True,
    }

    with app.app_context():
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type=document_type,
            document_id=document_id,
            currency="NIO",
            tax_lines=[valid_line],
            tax_summary={"subtotal": "100", "grand_total": "105"},
            server_subtotal=Decimal("100"),
            server_total=Decimal("105"),
        )
        database.session.commit()
        original_summary = database.session.execute(
            database.select(DocumentTaxSummary).filter_by(document_type=document_type, document_id=document_id)
        ).scalar_one()
        original_line = database.session.execute(
            database.select(DocumentTaxLine).filter_by(document_tax_summary_id=original_summary.id)
        ).scalar_one()
        summary_id = original_summary.id
        line_id = original_line.id

        invalid_line = {**valid_line, "calculation_method": "quantity"}
        with pytest.raises(ValueError, match="método de cálculo fiscal no está soportado"):
            persist_document_fiscal_snapshot(
                company="cacao",
                document_type=document_type,
                document_id=document_id,
                currency="NIO",
                tax_lines=[invalid_line],
                tax_summary={"subtotal": "100", "grand_total": "105"},
                server_subtotal=Decimal("100"),
                server_total=Decimal("105"),
            )

        database.session.expire_all()
        persisted_summary = database.session.get(DocumentTaxSummary, summary_id)
        persisted_line = database.session.get(DocumentTaxLine, line_id)
        assert persisted_summary is not None
        assert persisted_line is not None
        assert persisted_line.calculation_method == "manual"
        assert persisted_line.amount == Decimal("5.0000")

        database.session.delete(persisted_summary)
        database.session.commit()


def _tax_rule_payload(name: str, **overrides) -> dict[str, str]:
    """Build a valid administrative tax-rule form payload."""
    data = {
        "name": name,
        "company": "cacao",
        "concept": "iva",
        "applies_to": "sales",
        "level": "transaction",
        "tax_type": "tax",
        "calculation_method": "percentage",
        "rate": "15",
        "amount": "0",
        "base_mode": "goods",
        "accounting_treatment": "separate_tax_account",
        "recognition_event": "sales_invoice_confirmed",
        "currency": "NIO",
        "sequence": "10",
        "is_active": "on",
        "affects_document_total": "on",
    }
    data.update(overrides)
    return data


@pytest.mark.usefixtures("entorno_contable", "active_admin_module")
def test_tax_rule_list_search_and_create_form_are_separate(app, authenticated_client):
    """The listing is searchable and saved blank values never leak as `None`."""
    suffix = uuid4().hex[:8]
    rule_name = f"Regla visible {suffix}"
    client = authenticated_client()
    created = client.post(
        "/settings/tax-rules",
        data=_tax_rule_payload(
            rule_name,
            concept=f"iva-{suffix}",
            rate="0",
            amount="0",
            account_id="",
            currency="",
            country="",
        ),
        follow_redirects=False,
    )
    assert created.status_code == 302
    assert created.headers["Location"].endswith("/settings/tax-rules")

    canonical_listing = client.get("/tax-rules")
    assert canonical_listing.status_code == 200
    listing = client.get("/settings/tax-rules")
    listing_html = listing.get_data(as_text=True)
    assert listing.status_code == 200
    assert rule_name in listing_html
    assert 'name="tax-rule-company"' not in listing_html
    assert "Nueva Regla" in listing_html
    assert "Cuenta de impuesto separada" in listing_html
    assert "NIO" in listing_html
    assert "Sí" in listing_html
    filtered = client.get(f"/settings/tax-rules?name={suffix}").get_data(as_text=True)
    excluded = client.get("/settings/tax-rules?name=sin-coincidencia").get_data(as_text=True)
    assert rule_name in filtered
    assert rule_name not in excluded
    assert "No se encontraron reglas fiscales." in excluded

    with app.app_context():
        rule_id = database.session.execute(database.select(TaxRule.id).filter_by(name=rule_name)).scalar_one()
    edit_html = client.get(f"/settings/tax-rules/{rule_id}/edit").get_data(as_text=True)
    assert 'name="rate"' in edit_html and 'value="0.00"' in edit_html
    assert 'name="amount"' in edit_html and 'value="0.00"' in edit_html
    assert 'name="currency"' in edit_html and 'name="country"' in edit_html
    assert 'value="None"' not in edit_html


@pytest.mark.usefixtures("entorno_contable", "active_admin_module")
def test_tax_rule_new_form_keeps_tax_account_selector_filter(authenticated_client):
    """Creating a rule exposes the selector constrained to tax accounts."""
    response = authenticated_client().get("/settings/tax-rules?new=1")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '"account_type": "tax"' in html
    assert "Lista de reglas fiscales configuradas" not in html


def _create_foreign_tax_account(company_code: str) -> str:
    """Create a real account owned by a different company for ownership regressions."""
    database.session.add(
        Entity(
            code=company_code,
            name=f"Otra compañía {company_code}",
            company_name=f"Otra compañía {company_code} SA",
            tax_id=f"TAX-{company_code}",
            currency="NIO",
            enabled=True,
            status="activo",
        )
    )
    database.session.flush()
    account = Accounts(
        entity=company_code,
        code=f"TAX-{company_code}",
        name="Cuenta fiscal ajena",
        account_type="tax",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add(account)
    database.session.commit()
    return account.id


def _create_tax_account(state: str) -> str:
    """Crea una cuenta fiscal real con el estado de contrato indicado."""
    sufijo = uuid4().hex[:8]
    account = Accounts(
        entity="cacao",
        code=f"TAX-{state}-{sufijo}",
        name=f"Cuenta fiscal {state}",
        account_type="tax",
        active=state != "inactive",
        enabled=state != "disabled",
        group=state == "group",
    )
    database.session.add(account)
    database.session.commit()
    return account.id


@pytest.mark.parametrize("invalid_reference", ["company", "currency"])
def test_tax_rule_creation_rejects_invalid_company_and_currency(
    app, authenticated_client, entorno_contable, active_admin_module, invalid_reference
):
    """Creating a tax rule rejects unknown companies and currencies (#2018)."""
    suffix = uuid4().hex[:8]
    name = f"Referencia inválida {suffix}"
    overrides = {}
    with app.app_context():
        if invalid_reference == "company":
            overrides["company"] = f"MISSING-{suffix}"
            expected_message = "La compañía de la regla fiscal no existe."
        else:
            overrides["currency"] = f"ZZ{suffix[:1]}"
            expected_message = "La moneda de la regla fiscal no existe."

    client = authenticated_client()
    response = client.post("/settings/tax-rules", data=_tax_rule_payload(name, **overrides))

    assert response.status_code == 200
    assert expected_message in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.execute(database.select(TaxRule).filter_by(name=name)).scalar_one_or_none() is None


@pytest.mark.parametrize("invalid_reference", ["company", "currency"])
def test_tax_rule_edit_preserves_existing_values_for_invalid_company_or_currency(
    app, authenticated_client, entorno_contable, active_admin_module, invalid_reference
):
    """An invalid company or currency cannot partially alter an existing rule (#2018)."""
    suffix = uuid4().hex[:8]
    name = f"Regla preservada {suffix}"
    client = authenticated_client()
    assert client.post("/settings/tax-rules", data=_tax_rule_payload(name)).status_code == 302
    overrides = {}
    with app.app_context():
        rule_id = database.session.execute(database.select(TaxRule.id).filter_by(name=name)).scalar_one()
        if invalid_reference == "company":
            overrides["company"] = f"MISSING-{suffix}"
            expected_message = "La compañía de la regla fiscal no existe."
        else:
            overrides["currency"] = f"ZZ{suffix[:1]}"
            expected_message = "La moneda de la regla fiscal no existe."

    response = client.post(f"/settings/tax-rules/{rule_id}/edit", data=_tax_rule_payload(name, **overrides))

    assert response.status_code == 200
    assert expected_message in response.get_data(as_text=True)
    with app.app_context():
        database.session.expire_all()
        persisted = database.session.get(TaxRule, rule_id)
        assert persisted is not None
        assert persisted.company == "cacao"
        assert persisted.currency == "NIO"
        assert persisted.account_id is None


def test_invalid_tax_rule_update_rerenders_submitted_values_including_range_and_sequence(
    app, authenticated_client, entorno_contable, active_admin_module
):
    """An invalid edit keeps the proposed range, order and values in the re-rendered form (#2017)."""
    suffix = uuid4().hex[:8]
    original_name = f"Regla original {suffix}"
    proposed_name = f"Regla propuesta {suffix}"
    client = authenticated_client()
    assert client.post("/settings/tax-rules", data=_tax_rule_payload(original_name)).status_code == 302
    with app.app_context():
        rule_id = database.session.execute(database.select(TaxRule.id).filter_by(name=original_name)).scalar_one()

    proposed = _tax_rule_payload(
        proposed_name,
        concept="iva propuesto",
        rate="Infinity",
        sequence="42",
        valid_from="2026-01-15",
        valid_to="2026-12-31",
        country="NI",
        allocation_method="by_amount",
    )
    response = client.post(f"/settings/tax-rules/{rule_id}/edit", data=proposed)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "finito" in html.lower()
    assert f'value="{proposed_name}"' in html
    assert 'name="concept"' in html and 'value="iva propuesto"' in html
    assert 'name="rate"' in html and 'value="Infinity"' in html
    assert 'name="sequence"' in html and 'value="42"' in html
    assert 'name="valid_from"' in html and 'value="2026-01-15"' in html
    assert 'name="valid_to"' in html and 'value="2026-12-31"' in html
    assert 'name="country"' in html and 'value="NI"' in html
    assert 'name="allocation_method"' in html and 'value="by_amount"' in html
    with app.app_context():
        database.session.expire_all()
        persisted = database.session.get(TaxRule, rule_id)
        assert persisted is not None
        assert persisted.name == original_name
        assert persisted.sequence == 10
        assert persisted.valid_from is None
        assert persisted.valid_to is None


def _valor_de_input(html: str, campo: str) -> str:
    """Extrae el valor renderizado de un input por su nombre."""
    coincidencia = re.search(rf'name="{campo}"[^>]*value="([^"]*)"', html)
    assert coincidencia is not None, f"El campo {campo} no se renderizó"
    return coincidencia.group(1)


def test_invalid_tax_rule_creation_preserves_empty_fields(app, authenticated_client, entorno_contable, active_admin_module):
    """Un alta rechazada conserva vacíos rate, amount, sequence y fechas (#2017)."""
    suffix = uuid4().hex[:8]
    rule_name = f"Regla vacía {suffix}"
    data = _tax_rule_payload(
        rule_name,
        rate="",
        amount="",
        sequence="",
        valid_from="",
        valid_to="",
        country="",
        allocation_method="",
        accounting_treatment="",
        recognition_event="",
        account_id=f"MISSING-{suffix}",
    )

    response = authenticated_client().post("/settings/tax-rules", data=data)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    for campo in (
        "rate",
        "amount",
        "sequence",
        "valid_from",
        "valid_to",
        "country",
        "allocation_method",
        "accounting_treatment",
        "recognition_event",
    ):
        assert _valor_de_input(html, campo) == "", campo
    with app.app_context():
        assert database.session.execute(database.select(TaxRule).filter_by(name=rule_name)).scalar_one_or_none() is None


def test_invalid_tax_rule_edit_preserves_empty_fields_and_persisted_row(
    app, authenticated_client, entorno_contable, active_admin_module
):
    """Una edición rechazada conserva vacíos enviados y la fila original (#2017)."""
    suffix = uuid4().hex[:8]
    original_name = f"Regla original vacía {suffix}"
    proposed_name = f"Regla propuesta vacía {suffix}"
    client = authenticated_client()
    assert client.post("/settings/tax-rules", data=_tax_rule_payload(original_name)).status_code == 302
    with app.app_context():
        rule = database.session.execute(database.select(TaxRule).filter_by(name=original_name)).scalar_one()
        rule_id = rule.id
        original = (rule.name, rule.rate, rule.amount, rule.sequence, rule.valid_from, rule.valid_to)

    proposed = _tax_rule_payload(
        proposed_name,
        rate="",
        amount="",
        sequence="",
        valid_from="",
        valid_to="",
        country="",
        allocation_method="",
        accounting_treatment="",
        recognition_event="",
        account_id=f"MISSING-{suffix}",
    )
    response = client.post(f"/settings/tax-rules/{rule_id}/edit", data=proposed)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    for campo in (
        "rate",
        "amount",
        "sequence",
        "valid_from",
        "valid_to",
        "country",
        "allocation_method",
        "accounting_treatment",
        "recognition_event",
    ):
        assert _valor_de_input(html, campo) == "", campo
    with app.app_context():
        database.session.expire_all()
        persisted = database.session.get(TaxRule, rule_id)
        assert persisted is not None
        assert (
            persisted.name,
            persisted.rate,
            persisted.amount,
            persisted.sequence,
            persisted.valid_from,
            persisted.valid_to,
        ) == original


def test_tax_rule_accepts_same_company_account_and_exposes_it_to_context(
    app, authenticated_client, entorno_contable, active_admin_module
):
    """A valid company-owned account persists and remains available to fiscal builders."""
    rule_name = f"Regla con cuenta válida {uuid4().hex[:8]}"
    with app.app_context():
        account = database.session.execute(
            database.select(Accounts)
            .where(Accounts.entity == "cacao", Accounts.account_type == "tax")
            .order_by(Accounts.code)
            .limit(1)
        ).scalar_one()
        account_id = account.id
        account_code = account.code

    client = authenticated_client()
    form = client.get("/settings/tax-rules?new=1")
    assert form.status_code == 200
    assert '"account_type": "tax"' in form.get_data(as_text=True)
    options = client.get(f"/api/search-select?doctype=account&company=cacao&account_type=tax&q={account_code}").get_json()[
        "results"
    ]
    assert any(option["value"] == account_id for option in options)
    response = client.post(
        "/settings/tax-rules",
        data=_tax_rule_payload(rule_name, account_id=account_id),
    )

    assert response.status_code == 302
    with app.app_context():
        contexts = build_tax_rule_contexts(
            company="cacao",
            applies_to="sales",
            currency="NIO",
            recognition_event="sales_invoice_confirmed",
        )
        matching = [rule for rule in contexts if rule.name == rule_name]
        assert len(matching) == 1
        assert matching[0].account_id == account_id


@pytest.mark.parametrize("operation", ["create", "edit"])
@pytest.mark.parametrize("account_type", ["bank", "cash", "receivable", "payable", "income", "expense"])
def test_tax_rule_rejects_non_tax_account_without_mutation(
    app, authenticated_client, entorno_contable, active_admin_module, operation, account_type
):
    """Only tax-type ledger accounts can be assigned to tax rules."""
    suffix = uuid4().hex[:8]
    rule_name = f"Regla fiscal cuenta no fiscal {suffix}"
    client = authenticated_client()
    rule_id = None
    if operation == "edit":
        assert client.post("/settings/tax-rules", data=_tax_rule_payload(rule_name)).status_code == 302
        with app.app_context():
            rule_id = database.session.execute(database.select(TaxRule.id).filter_by(name=rule_name)).scalar_one()

    with app.app_context():
        account = Accounts(
            entity="cacao",
            code=f"NON-TAX-{suffix}",
            name=f"Cuenta {account_type}",
            account_type=account_type,
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(account)
        database.session.commit()
        account_id = account.id

    endpoint = "/settings/tax-rules" if operation == "create" else f"/settings/tax-rules/{rule_id}/edit"
    response = client.post(
        endpoint,
        data=_tax_rule_payload(rule_name, account_id=account_id, rate="99", concept="cambio rechazado"),
    )

    assert response.status_code == 200
    assert "La cuenta de una regla fiscal debe ser de tipo impuesto." in response.get_data(as_text=True)
    with app.app_context():
        database.session.expire_all()
        if operation == "create":
            assert database.session.execute(database.select(TaxRule).filter_by(name=rule_name)).scalar_one_or_none() is None
        else:
            persisted = database.session.get(TaxRule, rule_id)
            assert persisted is not None
            assert (persisted.company, persisted.account_id, persisted.rate, persisted.concept) == (
                "cacao",
                None,
                Decimal("15"),
                "iva",
            )


@pytest.mark.parametrize("operation", ["create", "edit"])
@pytest.mark.parametrize("account_state", ["missing", "inactive", "disabled", "group", "foreign"])
def test_tax_rule_rejects_unusable_account_without_mutation(
    app, authenticated_client, entorno_contable, active_admin_module, operation, account_state
):
    """Crear o editar una regla exige el mismo contrato de cuenta contable."""
    sufijo = uuid4().hex[:8]
    nombre = f"Cuenta fiscal inválida {sufijo}"
    cliente = authenticated_client()
    regla_id = None
    if operation == "edit":
        assert cliente.post("/settings/tax-rules", data=_tax_rule_payload(nombre)).status_code == 302
        with app.app_context():
            regla_id = database.session.execute(database.select(TaxRule.id).filter_by(name=nombre)).scalar_one()

    with app.app_context():
        if account_state == "missing":
            cuenta_invalida = f"MISSING-{sufijo}"
            mensaje = "La cuenta contable de la regla fiscal no existe."
        elif account_state == "foreign":
            cuenta_invalida = _create_foreign_tax_account(f"x{sufijo}")
            mensaje = "La cuenta contable no pertenece a la compañía de la regla fiscal."
        else:
            cuenta_invalida = _create_tax_account(account_state)
            mensaje = "La cuenta contable debe estar activa, habilitada y ser una cuenta hoja."

    endpoint = "/settings/tax-rules" if operation == "create" else f"/settings/tax-rules/{regla_id}/edit"
    respuesta = cliente.post(
        endpoint,
        data=_tax_rule_payload(nombre, account_id=cuenta_invalida, rate="99", concept="cambio no permitido"),
    )

    assert respuesta.status_code == 200
    assert mensaje in respuesta.get_data(as_text=True)
    with app.app_context():
        database.session.expire_all()
        if operation == "create":
            assert database.session.execute(database.select(TaxRule).filter_by(name=nombre)).scalar_one_or_none() is None
        else:
            persistida = database.session.get(TaxRule, regla_id)
            assert persistida is not None
            assert (persistida.name, persistida.company, persistida.account_id, persistida.rate, persistida.concept) == (
                nombre,
                "cacao",
                None,
                Decimal("15"),
                "iva",
            )


def test_global_tax_rule_rejects_company_specific_account(app, authenticated_client, entorno_contable, active_admin_module):
    """A global tax rule cannot persist an account scoped to one company."""
    suffix = uuid4().hex[:8]
    rule_name = f"Regla global con cuenta {suffix}"
    with app.app_context():
        account_id = database.session.execute(
            database.select(Accounts.id).where(Accounts.entity == "cacao").order_by(Accounts.code).limit(1)
        ).scalar_one()

    response = authenticated_client().post(
        "/settings/tax-rules",
        data=_tax_rule_payload(rule_name, company="", account_id=account_id),
    )

    assert response.status_code == 200
    assert "regla fiscal global" in response.get_data(as_text=True).lower()
    with app.app_context():
        assert database.session.execute(database.select(TaxRule).filter_by(name=rule_name)).scalar_one_or_none() is None


def test_tax_rule_update_cannot_move_company_account_to_global_scope(
    app, authenticated_client, entorno_contable, active_admin_module
):
    """A rejected global conversion preserves the previously scoped rule."""
    suffix = uuid4().hex[:8]
    rule_name = f"Regla que conserva compañía {suffix}"
    client = authenticated_client()
    assert client.post("/settings/tax-rules", data=_tax_rule_payload(rule_name)).status_code == 302
    with app.app_context():
        rule_id = database.session.execute(database.select(TaxRule.id).filter_by(name=rule_name)).scalar_one()
        account_id = database.session.execute(
            database.select(Accounts.id).where(Accounts.entity == "cacao").order_by(Accounts.code).limit(1)
        ).scalar_one()

    response = client.post(
        f"/settings/tax-rules/{rule_id}/edit",
        data=_tax_rule_payload(rule_name, company="", account_id=account_id),
    )

    assert response.status_code == 200
    assert "regla fiscal global" in response.get_data(as_text=True).lower()
    with app.app_context():
        database.session.expire_all()
        persisted = database.session.get(TaxRule, rule_id)
        assert persisted is not None
        assert persisted.company == "cacao"
        assert persisted.account_id is None


def test_payment_ignores_supplier_default_rule_from_another_company(app, entorno_contable, active_admin_module):
    """A legacy cross-company supplier rule must not affect payment posting (#2018)."""
    foreign_company = f"x{uuid4().hex[:8]}"
    with app.app_context():
        database.session.add(
            Entity(
                code=foreign_company,
                name="Otra compañía",
                company_name="Otra compañía SA",
                tax_id=f"TAX-{foreign_company}",
                currency="NIO",
                enabled=True,
                status="activo",
            )
        )
        database.session.flush()
        rule = TaxRule(
            company=foreign_company,
            name=f"Retención ajena {foreign_company}",
            concept="withholding",
            applies_to="purchase",
            tax_type="withholding",
            recognition_event="payment_confirmed",
            is_active=True,
        )
        database.session.add(rule)
        generic_rule = TaxRule(
            company="cacao",
            name=f"Retención genérica {foreign_company}",
            concept="withholding",
            applies_to="purchase",
            tax_type="withholding",
            calculation_method="percentage",
            rate=Decimal("5"),
            recognition_event="payment_confirmed",
            is_active=True,
            currency="NIO",
        )
        database.session.add(generic_rule)
        database.session.flush()
        foreign_rule_id = rule.id
        generic_rule_id = generic_rule.id
        supplier_id = database.session.execute(database.select(Party.id).filter_by(code="PRV001")).scalar_one()
        supplier_link = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=supplier_id)
        ).scalar_one()
        supplier_link.default_tax_rule_id = rule.id
        database.session.flush()

        payment = PaymentEntry(
            company="cacao",
            payment_type="pay",
            party_type="supplier",
            party_id=supplier_id,
            posting_date=date(2026, 5, 1),
            paid_amount=Decimal("100"),
            received_amount=Decimal("100"),
            base_paid_amount=Decimal("100"),
            base_received_amount=Decimal("100"),
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=0,
            document_no=f"PAY-{uuid4().hex[:8]}",
        )
        context = build_calculation_context(payment, include_snapshot=False)

        assert context is not None
        context_rule_ids = {rule.rule_id for rule in context.tax_rules}
        assert generic_rule_id in context_rule_ids
        assert foreign_rule_id not in context_rule_ids


def test_tax_posting_rejects_account_owned_by_another_company(app, entorno_contable):
    """Invoice posting rejects a foreign tax account without persisting GL or approval."""
    suffix = uuid4().hex[:8]
    foreign_account_id = _create_foreign_tax_account(f"x{suffix}")
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        income_account = database.session.execute(
            database.select(Accounts).filter_by(entity="cacao", code="4101")
        ).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=0,
            customer_id=customer.id,
            customer_name=customer.name,
            document_no=f"FV-TAX-{suffix}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("100"),
            base_total=Decimal("100"),
            grand_total=Decimal("110"),
            base_grand_total=Decimal("110"),
            outstanding_amount=Decimal("110"),
            base_outstanding_amount=Decimal("110"),
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom=item.default_uom,
                rate=Decimal("100"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
                income_account_id=income_account.id,
            )
        )
        # Simulate a previously stored corrupt snapshot: the public snapshot
        # writer rejects this cross-company account before it can be created.
        summary = DocumentTaxSummary(
            company="cacao",
            document_type="sales_invoice",
            document_id=invoice.id,
            currency="NIO",
            subtotal=Decimal("100"),
            document_tax_total=Decimal("10"),
            separate_tax_total=Decimal("10"),
            grand_total=Decimal("110"),
        )
        database.session.add(summary)
        database.session.flush()
        database.session.add(
            DocumentTaxLine(
                document_tax_summary_id=summary.id,
                line_index=0,
                concept="iva",
                tax_type="tax",
                calculation_method="percentage",
                base_amount=Decimal("100"),
                rate=Decimal("10"),
                amount=Decimal("10"),
                accounting_treatment="separate_tax_account",
                affects_document_total=True,
                account_id=foreign_account_id,
            )
        )
        database.session.commit()
        invoice_id = invoice.id
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()

    with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
        with pytest.raises(PostingError, match="pertenecer a la compañía del documento"):
            submit_document(invoice)

    with app.app_context():
        database.session.expire_all()
        persisted_invoice = database.session.get(SalesInvoice, invoice_id)
        entries = database.session.execute(database.select(GLEntry).filter_by(voucher_id=invoice_id)).scalars().all()
        assert persisted_invoice is not None
        assert persisted_invoice.docstatus == 0
        assert entries == []


def test_deactivating_tax_rule_preserves_history_and_removes_future_use(
    app, authenticated_client, entorno_contable, active_admin_module
):
    """Una regla en uso se desactiva sin borrar su evidencia y deja de aplicarse (#2014)."""
    rule_name = f"Regla fiscal en uso {uuid4().hex[:8]}"
    client = authenticated_client()
    assert client.post("/settings/tax-rules", data=_tax_rule_payload(rule_name)).status_code == 302
    with app.app_context():
        rule = database.session.execute(database.select(TaxRule).filter_by(name=rule_name)).scalar_one()
        supplier_id = database.session.execute(database.select(Party.id).filter_by(code="PRV001")).scalar_one()
        supplier_link = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=supplier_id)
        ).scalar_one()
        supplier_link.default_tax_rule_id = rule.id
        database.session.commit()
        rule_id = rule.id

    pagina = client.get("/settings/tax-rules")
    assert pagina.status_code == 200
    cuerpo_listado = pagina.get_data(as_text=True)
    assert f"/settings/tax-rules/{rule_id}/deactivate" in cuerpo_listado
    assert f"/settings/tax-rules/{rule_id}/delete" not in cuerpo_listado

    response = client.post(f"/settings/tax-rules/{rule_id}/deactivate", follow_redirects=True)

    assert response.status_code == 200
    assert "Regla fiscal desactivada correctamente." in response.get_data(as_text=True)
    with app.app_context():
        persistida = database.session.get(TaxRule, rule_id)
        assert persistida is not None
        assert persistida.is_active is False
        contextos = build_tax_rule_contexts(
            company="cacao",
            applies_to="sales",
            currency="NIO",
            recognition_event="sales_invoice_confirmed",
        )
        assert all(contexto.rule_id != rule_id for contexto in contextos)


@pytest.mark.parametrize("value", ["NaN", "sNaN", "Infinity", "-Infinity"])
def test_tax_rule_creation_rejects_non_finite_rate(app, authenticated_client, entorno_contable, active_admin_module, value):
    """A non-finite rate is rejected before the rule is persisted (#1010)."""
    rule_name = f"Regla no finita {uuid4().hex[:8]}"

    response = authenticated_client().post(
        "/settings/tax-rules",
        data=_tax_rule_payload(rule_name, rate=value),
    )

    assert response.status_code == 200
    assert "finito" in response.get_data(as_text=True).lower()
    with app.app_context():
        assert database.session.execute(database.select(TaxRule).filter_by(name=rule_name)).scalar_one_or_none() is None


def test_tax_rule_update_rejects_non_finite_amount(app, authenticated_client, entorno_contable, active_admin_module):
    """Editing with a non-finite amount keeps the stored rule unchanged."""
    rule_name = f"Regla editable {uuid4().hex[:8]}"
    client = authenticated_client()
    assert client.post("/settings/tax-rules", data=_tax_rule_payload(rule_name)).status_code == 302
    with app.app_context():
        rule_id = database.session.execute(database.select(TaxRule.id).filter_by(name=rule_name)).scalar_one()

    response = client.post(
        f"/settings/tax-rules/{rule_id}/edit",
        data=_tax_rule_payload(rule_name, amount="Infinity", rate="0"),
    )

    assert response.status_code == 200
    assert "finito" in response.get_data(as_text=True).lower()
    with app.app_context():
        database.session.expire_all()
        rule = database.session.get(TaxRule, rule_id)
        assert rule is not None
        assert rule.amount == Decimal("0")
        assert rule.rate == Decimal("15")
