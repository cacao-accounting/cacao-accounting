# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1634: precedencia y acumulación explícita de reglas fiscales.

Las reglas globales son predeterminadas; una regla de compañía equivalente con
``override`` las sustituye. La acumulación solo ocurre con ``append`` y las
reglas de conceptos o ámbitos independientes no se descartan.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from cacao_accounting import create_app
from cacao_accounting.accounting_engine.common.context import (
    AccountingReferences,
    CalculationContext,
    ItemContext,
    TaxRuleContext,
)
from cacao_accounting.accounting_engine.fiscal.engine import FiscalEngine
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    DocumentTaxSummary,
    Entity,
    Tax,
    TaxRule,
    TaxTemplate,
    TaxTemplateItem,
    database,
)
from cacao_accounting.fiscal_persistence_service import (
    build_tax_rule_contexts_from_snapshot,
    load_document_fiscal_lines,
    persist_document_fiscal_snapshot,
)
from cacao_accounting.fiscal_preview_service import fiscal_preview
from cacao_accounting.tax_rule_service import (
    TaxRuleServiceError,
    build_tax_rule_contexts,
    create_tax_rule,
)


def _item(category: str | None = None) -> ItemContext:
    """Línea de 100 NIO para el cálculo fiscal."""
    return ItemContext(
        line_id="L1",
        item_id="ART01",
        description="Artículo",
        quantity=Decimal("1"),
        unit_price=Decimal("100"),
        gross_amount=Decimal("100"),
        net_amount=Decimal("100"),
        item_category=category,
    )


def _rule(
    rule_id: str,
    *,
    concept: str = "IVA",
    rate: str = "15",
    company: str | None = None,
    level: str = "transaction",
    strategy: str = "override",
    tax_type: str = "tax",
    order: int = 10,
    categories: list[str] | None = None,
    treatment: str = "separate_tax_account",
    affects_inventory: bool = False,
) -> TaxRuleContext:
    """Regla fiscal de prueba con estrategia explícita."""
    return TaxRuleContext(
        rule_id=rule_id,
        name=rule_id,
        concept=concept,
        tax_type=tax_type,
        calculation_method="percentage",
        rate=Decimal(rate),
        recognition_event="sales_invoice_confirmed",
        level=level,
        merge_strategy=strategy,
        order=order,
        company=company,
        allowed_item_categories=categories or [],
        accounting_treatment=treatment,
        affects_inventory=affects_inventory,
    )


def _context(rules: list[TaxRuleContext], *, category: str | None = None) -> CalculationContext:
    """Contexto de venta en NIO con una línea de 100."""
    return CalculationContext(
        company_id="cacao",
        document_type="sales_invoice",
        event_type="sales_invoice_confirmed",
        transaction_direction="sales",
        transaction_date=date(2026, 5, 15),
        posting_date=date(2026, 5, 15),
        party_type="customer",
        party_id="CLI-1",
        currency="NIO",
        company_currency="NIO",
        items=[_item(category)],
        tax_rules=rules,
        references=AccountingReferences(country="NI"),
    )


def _rules(result) -> set[str]:
    """Identificadores de reglas aplicadas."""
    return {line.source_rule_id for line in result.tax_lines}


def test_override_de_compania_sustituye_la_global() -> None:
    """Una regla de compañía equivalente no se suma a la global."""
    result = FiscalEngine().calculate(
        _context(
            [
                _rule("GLOBAL-IVA", rate="15"),
                _rule("COMPANY-IVA", rate="8", company="cacao"),
            ]
        )
    )

    assert _rules(result) == {"COMPANY-IVA"}
    assert result.document_tax_total == Decimal("8.00")


def test_append_autoriza_la_acumulacion_explicita() -> None:
    """Con append ambas reglas del mismo ámbito se calculan."""
    result = FiscalEngine().calculate(
        _context(
            [
                _rule("GLOBAL-IVA", rate="15"),
                _rule("COMPANY-IVA", rate="8", company="cacao", strategy="append"),
            ]
        )
    )

    assert _rules(result) == {"GLOBAL-IVA", "COMPANY-IVA"}
    assert result.document_tax_total == Decimal("23.00")


def test_conceptos_independientes_se_conservan() -> None:
    """Dos reglas con conceptos distintos no compiten entre sí."""
    result = FiscalEngine().calculate(
        _context(
            [
                _rule("GLOBAL-IVA", concept="IVA", rate="15"),
                _rule("COMPANY-ICE", concept="ICE", rate="5", company="cacao"),
            ]
        )
    )

    assert _rules(result) == {"GLOBAL-IVA", "COMPANY-ICE"}
    assert result.document_tax_total == Decimal("20.00")


def test_nivel_item_prevalece_dentro_de_la_misma_compania() -> None:
    """La jerarquía item > transacción se respeta entre reglas de la compañía."""
    result = FiscalEngine().calculate(
        _context(
            [
                _rule("ITEM-IVA", rate="5", company="cacao", level="item"),
                _rule("TRANS-IVA", rate="8", company="cacao", level="transaction"),
            ]
        )
    )

    assert _rules(result) == {"ITEM-IVA"}
    assert result.document_tax_total == Decimal("5.00")


def test_exclude_conserva_la_regla_que_excluye() -> None:
    """Una regla de exclusión sustituye a la global sin sumar ambas."""
    result = FiscalEngine().calculate(
        _context(
            [
                _rule("GLOBAL-IVA", rate="15"),
                _rule("EXEMPT-IVA", rate="0", company="cacao", strategy="exclude"),
            ]
        )
    )

    assert _rules(result) == {"EXEMPT-IVA"}
    assert result.document_tax_total == Decimal("0.00")


def test_replace_group_descarta_reglas_de_nivel_inferior() -> None:
    """replace_group reemplaza todas las reglas de menor prioridad."""
    result = FiscalEngine().calculate(
        _context(
            [
                _rule("GLOBAL-IVA", concept="IVA", rate="15", level="item"),
                _rule(
                    "COMPANY-EXEMPT",
                    concept="EXEMPT",
                    rate="0",
                    company="cacao",
                    strategy="replace_group",
                ),
            ]
        )
    )

    assert _rules(result) == {"COMPANY-EXEMPT"}
    assert result.document_tax_total == Decimal("0.00")


def test_tipo_fiscal_distinto_no_es_equivalente() -> None:
    """Un impuesto y una retención del mismo concepto son ámbitos distintos."""
    result = FiscalEngine().calculate(
        _context(
            [
                _rule("WITHHOLDING", rate="10", tax_type="withholding"),
                _rule("COMPANY-TAX", rate="8", company="cacao", tax_type="tax"),
            ]
        )
    )

    assert _rules(result) == {"WITHHOLDING", "COMPANY-TAX"}


def test_ambito_de_categoria_distinto_es_independiente() -> None:
    """Una regla restringida a categoría no sustituye a la regla general."""
    result = FiscalEngine().calculate(
        _context(
            [
                _rule("GLOBAL-IVA", rate="15"),
                _rule("CATEGORY-IVA", rate="8", company="cacao", categories=["A"]),
            ],
            category="A",
        )
    )

    assert _rules(result) == {"GLOBAL-IVA", "CATEGORY-IVA"}


def test_mismo_ambito_elige_la_secuencia_menor_de_forma_determinista() -> None:
    """Dos overrides equivalentes no duplican el impuesto y el orden no importa."""
    first = _rule("IVA-10", rate="10", order=10)
    second = _rule("IVA-5", rate="5", order=5)

    forward = FiscalEngine().calculate(_context([first, second]))
    reverse = FiscalEngine().calculate(_context([second, first]))

    assert _rules(forward) == {"IVA-5"}
    assert _rules(reverse) == {"IVA-5"}
    assert forward.document_tax_total == reverse.document_tax_total == Decimal("5.00")


def _app():
    """Aplicación aislada con compañía y moneda para persistencia y preview."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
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
                    tax_id="J-1634",
                    currency="NIO",
                    country="NI",
                    enabled=True,
                    status="default",
                ),
            ]
        )
        database.session.commit()
    return application


def test_persiste_merge_strategy_y_lo_expone_al_motor() -> None:
    """create_tax_rule guarda la estrategia y build_tax_rule_contexts la entrega."""
    application = _app()
    try:
        with application.app_context():
            create_tax_rule(
                {
                    "name": "IVA compañía",
                    "company": "cacao",
                    "concept": "IVA",
                    "applies_to": "sales",
                    "level": "transaction",
                    "merge_strategy": "append",
                    "tax_type": "tax",
                    "calculation_method": "percentage",
                    "rate": "8",
                    "recognition_event": "sales_invoice_confirmed",
                    "is_active": "on",
                }
            )
            contexts = build_tax_rule_contexts(
                company="cacao",
                applies_to="sales",
                currency="NIO",
                recognition_event="sales_invoice_confirmed",
            )

        assert len(contexts) == 1
        assert contexts[0].merge_strategy == "append"
        assert contexts[0].company == "cacao"
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_rechaza_estrategia_desconocida() -> None:
    """Una estrategia fuera del contrato no se persiste."""
    application = _app()
    try:
        with application.app_context(), pytest.raises(TaxRuleServiceError):
            create_tax_rule(
                {
                    "name": "IVA inválido",
                    "company": "cacao",
                    "concept": "IVA",
                    "merge_strategy": "multiplicar",
                }
            )
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_preview_aplica_la_misma_precedencia_que_el_motor() -> None:
    """El preview de compañía muestra 8 y no la suma 15 + 8."""
    application = _app()
    try:
        with application.app_context():
            create_tax_rule(
                {
                    "name": "IVA global",
                    "company": None,
                    "concept": "IVA",
                    "applies_to": "sales",
                    "merge_strategy": "override",
                    "tax_type": "tax",
                    "calculation_method": "percentage",
                    "rate": "15",
                    "recognition_event": "sales_invoice_confirmed",
                    "affects_document_total": "on",
                    "is_active": "on",
                }
            )
            create_tax_rule(
                {
                    "name": "IVA compañía",
                    "company": "cacao",
                    "concept": "IVA",
                    "applies_to": "sales",
                    "merge_strategy": "override",
                    "tax_type": "tax",
                    "calculation_method": "percentage",
                    "rate": "8",
                    "recognition_event": "sales_invoice_confirmed",
                    "affects_document_total": "on",
                    "is_active": "on",
                }
            )
            preview = fiscal_preview(
                {
                    "document_type": "sales_invoice",
                    "company": "cacao",
                    "posting_date": "2026-05-15",
                    "currency": "NIO",
                    "lines": [{"qty": "1", "rate": "100", "amount": "100"}],
                }
            )

        assert len(preview["tax_lines"]) == 1
        assert preview["summary"]["document_tax_total"] == "8.00000000"
        assert preview["summary"]["grand_total"] == "108.00000000"
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_flag_de_inventario_capitaliza_aunque_el_tratamiento_sea_separado() -> None:
    """El check Afecta inventario gobierna la línea fiscal y el total capitalizable."""
    result = FiscalEngine().calculate(_context([_rule("INV-FLAG", affects_inventory=True, treatment="separate_tax_account")]))

    line = next(line for line in result.tax_lines if line.source_rule_id == "INV-FLAG")
    assert line.affects_inventory is True
    assert result.capitalizable_tax_total == Decimal("15")
    assert result.separate_tax_total == Decimal("0")


def test_snapshot_y_preview_conservan_affects_inventory() -> None:
    """El flujo fiscal observa y reconstruye el efecto del impuesto en inventario."""
    application = _app()
    document_id = "INV-SNAPSHOT"
    try:
        with application.app_context():
            database.session.add(
                TaxRule(
                    id="INV-SNAPSHOT-RULE",
                    company="cacao",
                    name="Inventario explícito",
                    concept="IVA",
                    applies_to="sales",
                    tax_type="tax",
                    calculation_method="percentage",
                    rate=Decimal("15"),
                    recognition_event="sales_invoice_confirmed",
                    accounting_treatment="separate_tax_account",
                    affects_inventory=True,
                    affects_document_total=True,
                    is_active=True,
                )
            )
            database.session.commit()
            preview = fiscal_preview(
                {
                    "document_type": "sales_invoice",
                    "company": "cacao",
                    "posting_date": "2026-05-15",
                    "currency": "NIO",
                    "lines": [{"qty": "1", "rate": "100", "amount": "100"}],
                }
            )
            assert preview["tax_lines"][0]["affects_inventory"] is True
            assert Decimal(preview["summary"]["capitalizable_tax_total"]) == Decimal("15.00")
            assert Decimal(preview["summary"]["separate_tax_total"]) == Decimal("0.00")
            assert Decimal(preview["summary"]["grand_total"]) == Decimal("115.00")

            persist_document_fiscal_snapshot(
                company="cacao",
                document_type="sales_invoice",
                document_id=document_id,
                currency="NIO",
                tax_lines=preview["tax_lines"],
                tax_summary=preview["summary"],
                server_subtotal=Decimal("100"),
            )
            database.session.commit()
            lines = load_document_fiscal_lines("sales_invoice", document_id)
            contexts = build_tax_rule_contexts_from_snapshot(
                document_type="sales_invoice",
                document_id=document_id,
                recognition_event="sales_invoice_confirmed",
            )

        assert len(lines) == 1
        assert lines[0].amount == Decimal("15.0000")
        assert lines[0].affects_inventory is True
        assert len(contexts) == 1
        assert contexts[0].affects_inventory is True
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_preview_y_snapshot_descomponen_iva_inclusivo() -> None:
    """El preview y el snapshot separan IVA incluido sin alterar el total bruto."""
    application = _app()
    document_id = "INV-INCLUSIVE-SNAPSHOT"
    try:
        with application.app_context():
            tax = Tax(
                id="INV-INCLUSIVE-TAX",
                name="IVA inclusivo",
                applies_to="sales",
                tax_type="percentage",
                rate=Decimal("15"),
                is_active=True,
            )
            template = TaxTemplate(
                name="Plantilla IVA inclusivo",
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
                    is_inclusive=True,
                )
            )
            database.session.flush()
            database.session.commit()
            preview = fiscal_preview(
                {
                    "document_type": "sales_invoice",
                    "company": "cacao",
                    "posting_date": "2026-05-15",
                    "currency": "NIO",
                    "tax_template_id": template.id,
                    "lines": [{"qty": "1", "rate": "115", "amount": "115"}],
                }
            )
            assert preview["errors"] == []
            assert Decimal(preview["summary"]["subtotal"]) == Decimal("100")
            assert Decimal(preview["summary"]["document_tax_total"]) == Decimal("15")
            assert Decimal(preview["summary"]["grand_total"]) == Decimal("115")

            persist_document_fiscal_snapshot(
                company="cacao",
                document_type="sales_invoice",
                document_id=document_id,
                currency="NIO",
                tax_lines=preview["tax_lines"],
                tax_summary=preview["summary"],
                server_subtotal=Decimal("115"),
                document=SimpleNamespace(
                    company="cacao",
                    tax_template_id=template.id,
                    document_type="sales_invoice",
                    transaction_currency="NIO",
                    currency="NIO",
                    posting_date=date(2026, 5, 15),
                    customer_id=None,
                    supplier_id=None,
                ),
            )
            database.session.commit()
            summary = database.session.execute(
                select(DocumentTaxSummary).filter_by(document_type="sales_invoice", document_id=document_id)
            ).scalar_one()
            assert summary.subtotal == Decimal("100")
            assert summary.document_tax_total == Decimal("15")
            assert summary.grand_total == Decimal("115")
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_snapshot_manual_conserva_affects_inventory() -> None:
    """Una línea manual mantiene su flag al persistir y reconstruir el snapshot."""
    application = _app()
    document_id = "MANUAL-INV-SNAPSHOT"
    try:
        with application.app_context():
            preview = fiscal_preview(
                {
                    "document_type": "sales_invoice",
                    "company": "cacao",
                    "posting_date": "2026-05-15",
                    "currency": "NIO",
                    "lines": [{"qty": "1", "rate": "100", "amount": "100"}],
                    "tax_lines": [
                        {
                            "source_rule_id": "MANUAL-INV",
                            "manual": True,
                            "concept": "Ajuste inventario",
                            "type": "tax",
                            "calculation_method": "fixed",
                            "amount": "15",
                            "accounting_treatment": "separate_tax_account",
                            "affects_inventory": True,
                            "affects_document_total": True,
                        }
                    ],
                }
            )
            assert preview["tax_lines"][0]["affects_inventory"] is True
            assert Decimal(preview["summary"]["capitalizable_tax_total"]) == Decimal("15.00")

            persist_document_fiscal_snapshot(
                company="cacao",
                document_type="sales_invoice",
                document_id=document_id,
                currency="NIO",
                tax_lines=preview["tax_lines"],
                tax_summary=preview["summary"],
                server_subtotal=Decimal("100"),
            )
            database.session.commit()
            lines = load_document_fiscal_lines("sales_invoice", document_id)
            contexts = build_tax_rule_contexts_from_snapshot(
                document_type="sales_invoice",
                document_id=document_id,
                recognition_event="sales_invoice_confirmed",
            )

        assert len(lines) == 1
        assert lines[0].amount == Decimal("15.0000")
        assert lines[0].affects_inventory is True
        assert len(contexts) == 1
        assert contexts[0].affects_inventory is True
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_tratamiento_capitalizable_activa_inventario_sin_flag() -> None:
    """El tratamiento contable sigue siendo fuente válida cuando el flag está apagado."""
    result = FiscalEngine().calculate(
        _context([_rule("INV-TREATMENT", affects_inventory=False, treatment="capitalizable_inventory_cost")])
    )

    line = next(line for line in result.tax_lines if line.source_rule_id == "INV-TREATMENT")
    assert line.affects_inventory is True
    assert result.capitalizable_tax_total == Decimal("15")
