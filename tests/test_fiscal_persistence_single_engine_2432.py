# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2432: la persistencia fiscal consume el motor único y conserva el snapshot."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.accounting_engine.document_builders import build_calculation_context
from cacao_accounting.accounting_engine.orchestrator.event_orchestrator import BusinessEventOrchestrator
from cacao_accounting.database import (
    Accounts,
    DocumentTaxSummary,
    Party,
    PaymentEntry,
    SalesInvoice,
    Tax,
    TaxRule,
    TaxTemplate,
    TaxTemplateItem,
    database,
)
from cacao_accounting.fiscal_persistence_service import (
    calculate_document_total_with_taxes,
    copy_document_fiscal_snapshot,
    load_document_fiscal_lines,
    persist_document_fiscal_snapshot,
)
from cacao_accounting.fiscal_preview_service import fiscal_preview
from cacao_accounting.fiscal_resolution_service import resolve_document_tax_rules

FECHA = date(2026, 5, 15)


def _account(code: str, name: str, account_type: str = "expense") -> Accounts:
    """Crea o reutiliza una cuenta del escenario."""
    account = database.session.execute(select(Accounts).filter_by(entity="cacao", code=code)).scalar_one_or_none()
    if account is None:
        account = Accounts(
            entity="cacao",
            code=code,
            name=name,
            account_type=account_type,
            classification="expense" if account_type == "expense" else "liability",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
    return account


def _rule(
    *,
    suffix: str,
    event: str = "sales_invoice_confirmed",
    rate: str = "10",
    tax_type: str = "tax",
    method: str = "percentage",
    amount: str = "0",
    affects_settlement: bool = False,
    account_id: str | None = None,
) -> TaxRule:
    """Crea una regla fiscal persistida."""
    rule = TaxRule(
        company="cacao",
        name=f"Regla {suffix}",
        concept=f"concepto_{suffix}",
        applies_to="both",
        recognition_event=event,
        tax_type=tax_type,
        calculation_method=method,
        rate=Decimal(rate),
        amount=Decimal(amount),
        affects_settlement=affects_settlement,
        account_id=account_id,
        is_active=True,
    )
    database.session.add(rule)
    database.session.flush()
    return rule


def _template(suffix: str) -> TaxTemplate:
    """Plantilla con IVA aditivo y retención deductiva sobre total previo."""
    iva = Tax(
        id=f"IVA-{suffix}",
        name="IVA",
        rate=Decimal("10"),
        tax_type="percentage",
        applies_to="both",
        is_active=True,
    )
    retention = Tax(
        id=f"WHT-{suffix}",
        name="Retención",
        rate=Decimal("20"),
        tax_type="percentage",
        applies_to="both",
        is_active=True,
    )
    template = TaxTemplate(
        name=f"Plantilla {suffix}",
        company="cacao",
        template_type="selling",
        currency="NIO",
        is_active=True,
    )
    database.session.add_all([iva, retention, template])
    database.session.flush()
    database.session.add_all(
        [
            TaxTemplateItem(
                tax_template_id=template.id,
                tax_id=iva.id,
                sequence=10,
                calculation_base="net_document",
                behavior="additive",
                is_inclusive=False,
            ),
            TaxTemplateItem(
                tax_template_id=template.id,
                tax_id=retention.id,
                sequence=20,
                calculation_base="previous_total",
                behavior="deductive",
                is_inclusive=False,
            ),
        ]
    )
    database.session.flush()
    return template


def test_persistencia_usa_el_importe_del_motor_no_una_formula_propia(entorno_contable_aislado):
    """Una regla fija se persiste con el importe del motor (12), no con base*rate."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        rule = _rule(suffix=f"fixed-{suffix}", method="fixed", rate="0", amount="12")
        document_id = f"INV-FIXED-{suffix}"
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=document_id,
            currency="NIO",
            tax_lines=[{"source_rule_id": rule.id}],
            tax_summary={"subtotal": "100"},
            server_subtotal=Decimal("100"),
        )
        database.session.commit()
        rows = load_document_fiscal_lines("sales_invoice", document_id)

    assert [(row.base_amount, row.amount) for row in rows] == [(Decimal("100.000000000"), Decimal("12.0000"))]


@pytest.mark.parametrize("flag", [True, False])
def test_affects_settlement_sobrevive_snapshot_copia_y_replay(entorno_contable_aislado, flag):
    """El flag de liquidación se conserva en persistencia, copia y contexto reconstruido."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        account = _account(f"T-{suffix}", "Cuenta de liquidación", "tax")
        supplier_id = database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one()
        _rule(
            suffix=f"settle-{suffix}",
            event="payment_confirmed",
            rate="10",
            affects_settlement=flag,
            account_id=account.id,
        )
        payment = PaymentEntry(
            company="cacao",
            payment_type="pay",
            party_type="supplier",
            party_id=supplier_id,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            base_paid_amount=Decimal("100"),
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(payment)
        database.session.flush()
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="payment_entry",
            document_id=payment.id,
            currency="NIO",
            tax_lines=[],
            tax_summary={"subtotal": "100"},
            server_subtotal=Decimal("100"),
            document=payment,
        )
        copy_document_fiscal_snapshot(
            source_document_type="payment_entry",
            source_document_id=payment.id,
            target_document_type="payment_entry",
            target_document_id=f"{payment.id}-COPY",
        )
        database.session.commit()

        rows = load_document_fiscal_lines("payment_entry", payment.id)
        copied = load_document_fiscal_lines("payment_entry", f"{payment.id}-COPY")
        context = build_calculation_context(payment)
        assert context is not None
        results = BusinessEventOrchestrator().handle_event(context)

    assert rows and rows[0].affects_settlement is flag
    assert copied and copied[0].affects_settlement is flag
    assert any(rule.affects_settlement is flag for rule in context.tax_rules)
    settlement = results["settlement"]
    assert settlement.withholding_amount == (Decimal("10") if flag else Decimal("0"))
    assert bool(settlement.settlement_lines) is flag


def test_snapshot_confirmado_prevalece_tras_cambiar_y_desactivar_regla(entorno_contable_aislado):
    """Cambiar o desactivar la regla no altera importes, cuentas ni flags históricos."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        account = _account(f"H-{suffix}", "Cuenta histórica", "tax")
        rule = _rule(
            suffix=f"hist-{suffix}",
            rate="10",
            affects_settlement=True,
            account_id=account.id,
        )
        document_id = f"INV-HIST-{suffix}"
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=document_id,
            currency="NIO",
            tax_lines=[{"source_rule_id": rule.id}],
            tax_summary={"subtotal": "100"},
            server_subtotal=Decimal("100"),
        )
        database.session.commit()

        rule.rate = Decimal("50")
        rule.is_active = False
        rule.affects_settlement = False
        rule.account_id = None
        database.session.commit()

        document = SimpleNamespace(
            id=document_id,
            company="cacao",
            document_type="sales_invoice",
            posting_date=FECHA,
            transaction_currency="NIO",
        )
        historical = resolve_document_tax_rules(
            document,
            [],
            company="cacao",
            applies_to="sales",
            event_type="sales_invoice_confirmed",
            include_snapshot=True,
        )
        current = resolve_document_tax_rules(
            document,
            [],
            company="cacao",
            applies_to="sales",
            event_type="sales_invoice_confirmed",
            include_snapshot=False,
        )
        historical_account_id = account.id

    assert len(historical) == 1
    assert historical[0].calculation_method == "manual"
    assert historical[0].amount == Decimal("10.0000")
    assert historical[0].rate == Decimal("10")
    assert historical[0].account_id == historical_account_id
    assert historical[0].affects_settlement is True
    assert current == []


def test_preview_total_y_snapshot_comparten_total_deductivo(entorno_contable_aislado):
    """Preview, cálculo del total y snapshot usan el mismo total neto (88)."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        template = _template(suffix)
        customer_id = str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())
        invoice = SalesInvoice(
            company="cacao",
            document_type="sales_invoice",
            posting_date=FECHA,
            customer_id=customer_id,
            tax_template_id=template.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(invoice)
        database.session.flush()

        preview = fiscal_preview(
            {
                "document_type": "sales_invoice",
                "company": "cacao",
                "posting_date": FECHA.isoformat(),
                "currency": "NIO",
                "party_id": customer_id,
                "tax_template_id": template.id,
                "lines": [{"qty": "1", "rate": "100", "amount": "100"}],
            }
        )
        total = calculate_document_total_with_taxes(invoice, Decimal("100"), [])
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=invoice.id,
            currency="NIO",
            tax_lines=preview["tax_lines"],
            tax_summary=preview["summary"],
            server_subtotal=Decimal("100"),
            document=invoice,
        )
        database.session.commit()
        summary = database.session.execute(
            select(DocumentTaxSummary).filter_by(document_type="sales_invoice", document_id=invoice.id)
        ).scalar_one()
        rows = load_document_fiscal_lines("sales_invoice", invoice.id)

    assert preview["errors"] == []
    assert Decimal(preview["summary"]["grand_total"]) == Decimal("88")
    assert total == Decimal("88")
    assert summary.grand_total == Decimal("88.0000")
    assert [row.amount for row in rows] == [Decimal("10.0000"), Decimal("22.0000")]
    assert [row.tax_type for row in rows] == ["tax", "withholding"]


def test_persistencia_invalida_conserva_snapshot_previo(entorno_contable_aislado):
    """Un payload inválido no borra ni reescribe la evidencia confirmada."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with app.app_context():
        rule = _rule(suffix=f"rollback-{suffix}", rate="10")
        document_id = f"INV-RB-{suffix}"
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=document_id,
            currency="NIO",
            tax_lines=[{"source_rule_id": rule.id}],
            tax_summary={"subtotal": "100"},
            server_subtotal=Decimal("100"),
        )
        database.session.commit()
        original_lines = [
            (
                row.id,
                row.rule_id,
                row.amount,
                row.accounting_treatment,
                row.account_id,
                row.affects_inventory,
                row.affects_settlement,
            )
            for row in load_document_fiscal_lines("sales_invoice", document_id)
        ]
        original_summary = database.session.execute(
            select(DocumentTaxSummary).filter_by(document_type="sales_invoice", document_id=document_id)
        ).scalar_one()
        summary_state = (
            original_summary.id,
            original_summary.subtotal,
            original_summary.document_tax_total,
            original_summary.capitalizable_tax_total,
            original_summary.separate_tax_total,
            original_summary.withholding_total,
            original_summary.grand_total,
            original_summary.source_payload_json,
        )

        with pytest.raises(ValueError, match="no es válida para la compañía"):
            persist_document_fiscal_snapshot(
                company="cacao",
                document_type="sales_invoice",
                document_id=document_id,
                currency="NIO",
                tax_lines=[{"source_rule_id": "NO-EXISTE"}],
                tax_summary={"subtotal": "100"},
                server_subtotal=Decimal("100"),
            )

        summary_after_rejection = database.session.execute(
            select(DocumentTaxSummary).filter_by(document_type="sales_invoice", document_id=document_id)
        ).scalar_one()
        lines_after_rejection = [
            (
                row.id,
                row.rule_id,
                row.amount,
                row.accounting_treatment,
                row.account_id,
                row.affects_inventory,
                row.affects_settlement,
            )
            for row in load_document_fiscal_lines("sales_invoice", document_id)
        ]
        assert (
            summary_after_rejection.id,
            summary_after_rejection.subtotal,
            summary_after_rejection.document_tax_total,
            summary_after_rejection.capitalizable_tax_total,
            summary_after_rejection.separate_tax_total,
            summary_after_rejection.withholding_total,
            summary_after_rejection.grand_total,
            summary_after_rejection.source_payload_json,
        ) == summary_state
        assert lines_after_rejection == original_lines

        database.session.rollback()
        database.session.expire_all()
        assert [
            (
                row.id,
                row.rule_id,
                row.amount,
                row.accounting_treatment,
                row.account_id,
                row.affects_inventory,
                row.affects_settlement,
            )
            for row in load_document_fiscal_lines("sales_invoice", document_id)
        ] == original_lines
