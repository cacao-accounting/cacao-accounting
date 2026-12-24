# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Resolución canónica de fuentes fiscales para el FiscalEngine.

Las plantillas y las reglas generales son configuración. Este servicio las
convierte a ``TaxRuleContext`` antes del cálculo; el único responsable de
producir importes fiscales es ``FiscalEngine``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from cacao_accounting.accounting_engine.common.context import (
    AccountingReferences,
    CalculationContext,
    FiscalResult,
    ItemContext,
    TaxRuleContext,
)
from cacao_accounting.accounting_engine.common.fiscal import (
    affects_inventory_from_treatment,
    has_negative_tax_amounts,
    negative_manual_tax_amount_message,
    unique_concepts,
)
from cacao_accounting.accounting_engine.fiscal.engine import FiscalEngine
from cacao_accounting.database import CompanyParty, Entity, Tax, TaxRule, TaxTemplate, TaxTemplateItem, database
from cacao_accounting.i18n import _
from cacao_accounting.tax_rule_service import build_tax_rule_contexts, resolve_item_category_ids


class FiscalResolutionError(ValueError):
    """Error controlado al resolver la configuración fiscal de un documento."""


_TEMPLATE_TYPE_BY_DIRECTION = {"purchase": "buying", "sales": "selling", "buying": "buying", "selling": "selling"}
SETTLEMENT_DOCUMENT_TYPES = frozenset({"payment_entry", "collection_entry"})
_PAYMENT_EVENTS = frozenset({"payment", "payment_confirmed"})
_COLLECTION_EVENTS = frozenset({"collection", "collection_confirmed"})


def normalize_applies_to(value: str | None) -> str:
    """Normaliza aliases históricos al contrato purchase/sales/both."""
    normalized = str(value or "").strip().lower()
    match normalized:
        case "purchase" | "buying":
            return "purchase"
        case "sales" | "selling":
            return "sales"
        case "both":
            return "both"
    raise FiscalResolutionError(_("El tipo de operación fiscal '%(value)s' no es válido.") % {"value": value})


def company_country(company: str | None) -> str | None:
    """Devuelve el país normalizado de la compañía."""
    if not company:
        return None
    entity = database.session.execute(select(Entity).filter_by(code=company)).scalars().first()
    value = getattr(entity, "country", None)
    normalized = str(value).strip().upper() if value else ""
    return normalized or None


def company_currency(company: str | None) -> str | None:
    """Devuelve la moneda de la compañía, sin valores por defecto hardcodeados."""
    if not company:
        return None
    entity = database.session.execute(select(Entity).filter_by(code=company)).scalars().first()
    return str(getattr(entity, "currency", None) or "") or None


def _document_currency(document: Any, company: str | None) -> str | None:
    """Resuelve la moneda documental usada para validar la plantilla."""
    explicit = getattr(document, "transaction_currency", None) or getattr(document, "currency", None)
    if explicit:
        return str(explicit)
    return company_currency(company)


def fiscal_rounding_policy(currency: str | None) -> dict[str, Any]:
    """Resuelve la política de redondeo fiscal según la moneda del documento.

    La precisión final de cada línea monetaria es la de la moneda configurada;
    el motor cuantiza cada línea con esta política antes de sumar el total.
    Una moneda vacía conserva el redondeo por defecto del motor.
    """
    code = str(currency or "").strip()
    if not code:
        return {}
    from cacao_accounting.currency_precision import currency_decimals

    return {"precision": currency_decimals(code)}


def document_type_of(document: Any) -> str:
    """Resuelve el tipo documental estable de un modelo o payload."""
    return str(getattr(document, "document_type", None) or getattr(document, "__tablename__", ""))


def _document_party(document: Any) -> tuple[str, str]:
    """Resuelve tipo e identificador de tercero del documento."""
    supplier = getattr(document, "supplier_id", None)
    if supplier:
        return "supplier", str(supplier)
    customer = getattr(document, "customer_id", None)
    if customer:
        return "customer", str(customer)
    return "supplier", ""


def build_item_contexts(items: Iterable[Any]) -> list[ItemContext]:
    """Convierte líneas documentales en contextos de artículo del motor."""
    item_list = list(items)
    categories = resolve_item_category_ids(str(getattr(item, "item_code", "") or "") for item in item_list)
    contexts: list[ItemContext] = []
    for index, item in enumerate(item_list, start=1):
        item_code = str(getattr(item, "item_code", "") or f"ITEM-{index:03}")
        amount = Decimal(str(getattr(item, "amount", 0) or 0))
        contexts.append(
            ItemContext(
                line_id=str(getattr(item, "id", None) or f"LINE-{index:03}"),
                item_id=item_code,
                description=str(getattr(item, "item_name", None) or item_code),
                quantity=Decimal(str(getattr(item, "qty", 0) or 0)),
                unit_price=Decimal(str(getattr(item, "rate", 0) or 0)),
                gross_amount=amount,
                net_amount=amount,
                item_category=categories.get(item_code),
                uom=str(getattr(item, "uom", None) or "unit"),
                warehouse_id=str(getattr(item, "warehouse", None) or "") or None,
            )
        )
    return contexts


def default_party_tax_template_id(
    company: str | None,
    party_id: str | None,
    applies_to: str | None,
) -> str | None:
    """Resuelve la plantilla predeterminada del tercero para la compañía."""
    if not company or not party_id:
        return None
    direction = normalize_applies_to(applies_to or "sales")
    template_id = database.session.execute(
        select(CompanyParty.tax_template_id).filter_by(
            company=company,
            party_id=party_id,
            is_active=True,
        )
    ).scalar_one_or_none()
    if not template_id:
        return None
    template = database.session.get(TaxTemplate, template_id)
    expected = _TEMPLATE_TYPE_BY_DIRECTION.get(direction)
    if template is None or not template.is_active:
        return None
    if expected and template.template_type != expected:
        return None
    return str(template_id)


def _validate_template(
    template: TaxTemplate,
    *,
    company: str | None,
    applies_to: str,
    currency: str | None,
) -> str:
    """Valida plantilla, compañía, tipo de operación y moneda."""
    if template is None or not template.is_active:
        raise FiscalResolutionError(_("La plantilla de impuestos no existe o esta inactiva."))
    if template.company and company and template.company != company:
        raise FiscalResolutionError(_("La plantilla de impuestos pertenece a otra compañía."))
    expected_type = _TEMPLATE_TYPE_BY_DIRECTION.get(normalize_applies_to(applies_to))
    if expected_type and template.template_type != expected_type:
        raise FiscalResolutionError(_("La plantilla de impuestos no corresponde al tipo de operación del documento."))
    if template.currency and currency and template.currency != currency:
        raise FiscalResolutionError(_("La moneda de la plantilla no coincide con la moneda del documento."))
    return expected_type or template.template_type


def _template_item_rule_type(tax: Tax, template_item: TaxTemplateItem) -> str:
    """Resuelve el tipo fiscal canónico de una fila de plantilla."""
    if tax.is_charge:
        return "charge"
    if (template_item.behavior or "additive") == "deductive":
        return "withholding"
    return "tax"


def _template_item_method(tax: Tax) -> str:
    """Resuelve el método de cálculo soportado por el motor."""
    if tax.tax_type == "fixed":
        return "fixed"
    if tax.tax_type == "percentage":
        return "percentage"
    raise FiscalResolutionError(_("El tipo de impuesto seleccionado no es válido."))


def _tax_template_items(template_id: str) -> list[TaxTemplateItem]:
    """Carga las filas de una plantilla en orden determinista."""
    return list(
        database.session.execute(
            select(TaxTemplateItem)
            .filter_by(tax_template_id=template_id)
            .order_by(TaxTemplateItem.sequence, TaxTemplateItem.id)
        )
        .scalars()
        .all()
    )


def _template_rule_from_item(
    *,
    template: TaxTemplate,
    template_item: TaxTemplateItem,
    index: int,
    company: str | None,
    event_type: str,
    prior_concepts: dict[str, int],
) -> TaxRuleContext | None:
    """Convierte una fila de plantilla sin ejecutar ningún cálculo fiscal."""
    tax = database.session.get(Tax, template_item.tax_id)
    if tax is None or not tax.is_active:
        return None
    _validate_template_tax_applicability(template.template_type, tax.applies_to)
    calculation_base = str(template_item.calculation_base or "net_document")
    concept = str(tax.name or tax.id).strip().lower().replace(" ", "_")
    include_concepts: list[str] = []
    exclude_concepts: list[str] = []
    base_mode = "goods"
    if calculation_base == "previous_total":
        base_mode = "accumulated"
        include_concepts = ["goods"] + [key for key, sign in prior_concepts.items() if sign > 0]
        exclude_concepts = [key for key, sign in prior_concepts.items() if sign < 0]
    calculation_method = _template_item_method(tax)
    rule_type = _template_item_rule_type(tax, template_item)
    return TaxRuleContext(
        rule_id=str(tax.id),
        name=str(tax.name or tax.id),
        concept=concept,
        tax_type=rule_type,
        calculation_method=calculation_method,
        rate=Decimal(str(tax.rate or 0)),
        amount=Decimal(str(tax.rate or 0)) if calculation_method == "fixed" else Decimal("0"),
        base_mode=base_mode,
        include_concepts=include_concepts,
        exclude_concepts=exclude_concepts,
        participates_in_next_base=not bool(template_item.is_inclusive),
        order=int(template_item.sequence or index * 10),
        accounting_treatment=("capitalizable_inventory_cost" if tax.is_capitalizable else "separate_tax_account"),
        recognition_event=event_type,
        affects_inventory=bool(tax.is_capitalizable),
        affects_document_total=not bool(template_item.is_inclusive) or rule_type != "withholding",
        included_in_price=bool(template_item.is_inclusive),
        merge_strategy="append",
        level="transaction",
        account_id=tax.account_id,
        company=template.company or company,
        template_calculation_base=calculation_base,
    )


def build_template_tax_rules(
    *,
    template_id: str,
    document: Any,
    items: Iterable[Any],
    company: str | None,
    applies_to: str,
    event_type: str,
) -> list[TaxRuleContext]:
    """Convierte una plantilla fiscal en reglas sin calcular importes.

    Conserva la identidad de cada fila, la base configurada, la secuencia, la
    naturaleza, la cuenta y los flags de la plantilla. La descomposición de
    impuestos inclusivos y las bases acumuladas las resuelve FiscalEngine.
    """
    del items
    template = database.session.get(TaxTemplate, template_id)
    currency = _document_currency(document, company)
    _validate_template(template, company=company, applies_to=applies_to, currency=currency)
    assert template is not None
    template_items = _tax_template_items(template.id)
    if not template_items:
        return []
    rules: list[TaxRuleContext] = []
    prior_concepts: dict[str, int] = {}
    used_rule_ids: set[str] = set()
    for index, template_item in enumerate(template_items, start=1):
        rule = _template_rule_from_item(
            template=template,
            template_item=template_item,
            index=index,
            company=company,
            event_type=event_type,
            prior_concepts=prior_concepts,
        )
        if rule is None:
            continue
        if rule.rule_id in used_rule_ids:
            rule = TaxRuleContext(**{**rule.__dict__, "rule_id": f"{rule.rule_id}--{template_item.id}"})
        used_rule_ids.add(rule.rule_id)
        rules.append(rule)
        if not rule.included_in_price:
            prior_concepts[rule.concept] = -1 if rule.tax_type == "withholding" else 1
    return rules


def _validate_template_tax_applicability(template_type: str, applies_to: str) -> None:
    """Valida la aplicabilidad de un impuesto dentro de una plantilla."""
    allowed = {"buying": {"purchase", "both"}, "selling": {"sales", "both"}}
    if applies_to not in allowed.get(template_type, set()):
        raise FiscalResolutionError(_("El impuesto no es aplicable al tipo de plantilla."))


def _document_party_type(document: Any, direction: str) -> str | None:
    """Resuelve el tipo de tercero del documento sin asumir la dirección."""
    explicit = str(getattr(document, "party_type", None) or "").strip().lower()
    if explicit in {"supplier", "customer"}:
        return explicit
    if getattr(document, "supplier_id", None):
        return "supplier"
    if getattr(document, "customer_id", None):
        return "customer"
    return "supplier" if direction == "purchase" else "customer"


def _rule_is_valid_on_date(rule: TaxRule, at_date: Any) -> bool:
    """Valida vigencia temporal de una regla sin depender del navegador."""
    from datetime import date as _date

    if isinstance(at_date, _date):
        if rule.valid_from is not None and rule.valid_from > at_date:
            return False
        if rule.valid_to is not None and rule.valid_to < at_date:
            return False
    return True


def _rule_matches_currency(rule: TaxRule, currency: str | None) -> bool:
    """Una regla sin moneda aplica siempre; con moneda exige coincidencia."""
    rule_currency = str(getattr(rule, "currency", None) or "").strip()
    if not rule_currency:
        return True
    return bool(currency) and rule_currency.upper() == str(currency).strip().upper()


def _rule_matches_country(rule: TaxRule, country: str | None) -> bool:
    """Una regla sin país aplica siempre; con país exige coincidencia."""
    rule_country = str(getattr(rule, "country", None) or "").strip().upper()
    if not rule_country:
        return True
    return bool(country) and rule_country == str(country).strip().upper()


def configured_party_withholding_rule(
    *,
    company: str | None,
    party_type: str | None,
    party_id: str | None,
    direction: str,
    event_type: str,
    currency: str | None = None,
    at_date: Any = None,
    country: str | None = None,
) -> TaxRuleContext | None:
    """Resuelve la retención configurada del proveedor dentro del resolver común.

    Solo aplica a pagos a proveedores. La regla debe ser una retención activa,
    de la compañía (o global), aplicable a compras, al evento de pago, a la
    moneda, al país y a la fecha del documento. Una regla inválida se ignora sin
    descartar las retenciones genéricas.
    """
    if party_type != "supplier" or direction != "purchase" or event_type not in _PAYMENT_EVENTS:
        return None
    if not company or not party_id:
        return None
    from cacao_accounting.tax_rule_service import build_tax_rule_context, get_tax_rule

    link = database.session.execute(
        select(CompanyParty).filter_by(company=company, party_id=party_id, is_active=True)
    ).scalar_one_or_none()
    configured_rule_id = getattr(link, "default_tax_rule_id", None) if link else None
    if not configured_rule_id:
        return None
    rule = get_tax_rule(str(configured_rule_id))
    if rule is None or not rule.is_active:
        return None
    if rule.company not in (None, company):
        return None
    if rule.applies_to not in {"purchase", "both"}:
        return None
    if rule.tax_type != "withholding":
        return None
    if rule.recognition_event not in _PAYMENT_EVENTS:
        return None
    if not _rule_matches_currency(rule, currency):
        return None
    if not _rule_matches_country(rule, country):
        return None
    if not _rule_is_valid_on_date(rule, at_date):
        return None
    return build_tax_rule_context(str(configured_rule_id))


def _apply_party_withholding_override(
    rules: list[TaxRuleContext],
    *,
    document: Any,
    company: str | None,
    direction: str,
    event_type: str,
) -> list[TaxRuleContext]:
    """Sustituye solo las retenciones genéricas por la regla del proveedor."""
    override = configured_party_withholding_rule(
        company=company,
        party_type=_document_party_type(document, direction),
        party_id=str(getattr(document, "party_id", None) or getattr(document, "supplier_id", None) or "") or None,
        direction=direction,
        event_type=event_type,
        currency=_document_currency(document, company),
        at_date=getattr(document, "posting_date", None),
        country=company_country(company),
    )
    if override is None:
        return rules
    filtered = [rule for rule in rules if rule.tax_type != "withholding" and rule.rule_id != override.rule_id]
    return sorted([*filtered, override], key=lambda rule: (rule.order, rule.rule_id))


def resolve_document_tax_rules(
    document: Any,
    items: Iterable[Any],
    *,
    company: str | None,
    applies_to: str,
    event_type: str,
    template_id: str | None = None,
    include_snapshot: bool = True,
) -> list[TaxRuleContext]:
    """Resuelve reglas persistidas, plantilla o reglas generales, en ese orden.

    El snapshot confirmado es evidencia histórica y tiene prioridad para
    posting/reversas. Para borradores y preview se usa ``include_snapshot=False``
    y se resuelve la configuración vigente. La plantilla explícita del documento
    o del origen tiene prioridad sobre las reglas generales; en documentos de
    liquidación nunca se hereda automáticamente una plantilla de factura.
    """
    document_type = document_type_of(document)
    if include_snapshot and getattr(document, "id", None):
        from cacao_accounting.fiscal_persistence_service import build_tax_rule_contexts_from_snapshot

        snapshot_rules = build_tax_rule_contexts_from_snapshot(
            document_type=document_type,
            document_id=str(document.id),
            recognition_event=event_type,
        )
        if snapshot_rules:
            return snapshot_rules
    inherited_template = None if document_type in SETTLEMENT_DOCUMENT_TYPES else getattr(document, "tax_template_id", None)
    selected_template = template_id or inherited_template
    if selected_template:
        return build_template_tax_rules(
            template_id=str(selected_template),
            document=document,
            items=items,
            company=company,
            applies_to=applies_to,
            event_type=event_type,
        )
    normalized_direction = normalize_applies_to(applies_to)
    rules = build_tax_rule_contexts(
        company=company,
        applies_to=normalized_direction,
        currency=_document_currency(document, company),
        at_date=getattr(document, "posting_date", None),
        recognition_event=event_type,
        country=company_country(company),
        filter_country=True,
    )
    if document_type in SETTLEMENT_DOCUMENT_TYPES or event_type in _PAYMENT_EVENTS:
        rules = _apply_party_withholding_override(
            rules,
            document=document,
            company=company,
            direction=normalized_direction,
            event_type=event_type,
        )
    return rules


def calculate_document_fiscal_result(
    document: Any,
    items: Iterable[Any],
    *,
    company: str | None = None,
    applies_to: str | None = None,
    event_type: str | None = None,
    template_id: str | None = None,
    include_snapshot: bool = True,
    rounding_policy: dict[str, Any] | None = None,
    extra_rules: list[TaxRuleContext] | None = None,
    base_amount: Decimal | None = None,
    rules: list[TaxRuleContext] | None = None,
) -> FiscalResult:
    """Calcula un documento exclusivamente mediante FiscalEngine."""
    item_list = list(items)
    company_code = str(company or getattr(document, "company", "") or "")
    document_type = str(getattr(document, "document_type", None) or getattr(document, "__tablename__", "sales_invoice"))
    direction = normalize_applies_to(applies_to or ("purchase" if document_type.startswith("purchase") else "sales"))
    recognition_event = event_type or ("purchase_invoice_confirmed" if direction == "purchase" else "sales_invoice_confirmed")
    posting_date = getattr(document, "posting_date", None)
    if not isinstance(posting_date, date):
        posting_date = date.today()
    if rules is None:
        rules = resolve_document_tax_rules(
            document,
            item_list,
            company=company_code,
            applies_to=direction,
            event_type=recognition_event,
            template_id=template_id,
            include_snapshot=include_snapshot,
        )
    if extra_rules:
        rules = [*rules, *extra_rules]
    party_type, party_id = _document_party(document)
    currency = _document_currency(document, company_code) or ""
    item_contexts = build_item_contexts(item_list)
    if not item_contexts and base_amount is not None:
        item_contexts = [
            ItemContext(
                line_id="BASE-TOTAL",
                item_id="BASE-TOTAL",
                description="Document fiscal base",
                quantity=Decimal("0"),
                unit_price=Decimal("0"),
                gross_amount=base_amount,
                net_amount=base_amount,
            )
        ]
    context = CalculationContext(
        company_id=company_code,
        document_type=document_type,
        event_type=recognition_event,
        transaction_direction=direction,
        transaction_date=posting_date,
        posting_date=posting_date,
        party_type=party_type,
        party_id=party_id,
        currency=currency,
        company_currency=str(getattr(document, "base_currency", None) or currency),
        items=item_contexts,
        tax_rules=rules,
        rounding_policy=rounding_policy if rounding_policy is not None else fiscal_rounding_policy(currency),
        references=AccountingReferences(country=company_country(company_code)),
    )
    return FiscalEngine().calculate(context)


def _manual_rule_from_payload(raw_line: dict[str, Any], recognition_event: str, order: int) -> TaxRuleContext:
    """Convierte una línea manual del formulario a una regla del motor."""
    rule_id = str(raw_line.get("source_rule_id") or raw_line.get("rule_id") or "")
    base_amount = _finite_payload_decimal(raw_line.get("base_amount"))
    rate = _finite_payload_decimal(raw_line.get("rate"))
    amount = _finite_payload_decimal(raw_line.get("amount"))
    if has_negative_tax_amounts(base_amount, rate, amount):
        raise FiscalResolutionError(negative_manual_tax_amount_message())
    concept = str(raw_line.get("concept") or raw_line.get("name") or f"rule_{order}")
    raw_base_amount = raw_line.get("base_amount")
    has_captured_base = raw_base_amount is not None and str(raw_base_amount).strip() != ""
    return TaxRuleContext(
        rule_id=rule_id or f"MANUAL-{order:03}",
        name=concept,
        concept=concept,
        tax_type=str(raw_line.get("type") or raw_line.get("tax_type") or "tax"),
        calculation_method=str(raw_line.get("calculation_method") or "percentage"),
        rate=rate,
        amount=amount,
        base_amount=base_amount,
        base_mode="manual" if has_captured_base else str(raw_line.get("base_mode") or "goods"),
        include_concepts=unique_concepts(raw_line.get("include_concepts") or []),
        exclude_concepts=unique_concepts(raw_line.get("exclude_concepts") or []),
        order=order,
        accounting_treatment=str(raw_line.get("accounting_treatment") or "separate_tax_account"),
        recognition_event=recognition_event,
        affects_inventory=(
            bool(raw_line.get("affects_inventory"))
            if raw_line.get("affects_inventory") is not None
            else affects_inventory_from_treatment(str(raw_line.get("accounting_treatment") or "separate_tax_account"))
        ),
        affects_document_total=bool(raw_line.get("affects_document_total", True)),
        affects_settlement=bool(raw_line.get("affects_settlement")),
        included_in_price=bool(raw_line.get("included_in_price")),
        merge_strategy="append",
        is_manual=True,
        allocation_method=str(raw_line.get("allocation_method") or "") or None,
        account_id=raw_line.get("account_id"),
    )


def manual_tax_rules_from_payload(
    lines_payload: Any,
    recognition_event: str,
    *,
    start_order: int = 1,
) -> list[TaxRuleContext]:
    """Convierte líneas manuales validadas en reglas del motor único."""
    if not isinstance(lines_payload, list):
        return []
    rules: list[TaxRuleContext] = []
    for offset, raw_line in enumerate(lines_payload):
        if not isinstance(raw_line, dict):
            continue
        rule_id = str(raw_line.get("source_rule_id") or raw_line.get("rule_id") or "")
        if not (raw_line.get("manual") or rule_id.startswith("MANUAL-")):
            continue
        rules.append(_manual_rule_from_payload(raw_line, recognition_event, start_order + offset))
    return rules


def _finite_payload_decimal(value: Any) -> Decimal:
    """Convierte un importe de payload y exige un decimal finito."""
    try:
        decimal_value = Decimal(str(value or "0"))
    except (ArithmeticError, ValueError) as exc:
        raise FiscalResolutionError(_("Los valores fiscales deben ser números válidos.")) from exc
    if not decimal_value.is_finite():
        raise FiscalResolutionError(_("Los valores fiscales deben ser finitos."))
    return decimal_value


def fiscal_document_payable_delta(result: FiscalResult) -> Decimal:
    """Delta fiscal del documento para el total a pagar/cobrar.

    ``FiscalResult.document_tax_total`` excluye retenciones porque el mapper las
    contabiliza por separado; este helper las descuenta para que preview,
    guardado y posting compartan el mismo total neto. No duplica deducciones:
    solo agrega el signo de las líneas que ya calculó el motor.
    """
    delta = Decimal("0")
    for line in result.tax_lines:
        if not line.affects_document_total or line.included_in_price:
            continue
        delta += -line.amount if line.type in {"withholding", "deduction"} else line.amount
    return delta


def active_rule_ids(
    document: Any,
    items: Iterable[Any],
    *,
    company: str | None,
    applies_to: str,
    event_type: str,
) -> set[str]:
    """Identificadores de reglas que la resolución canónica produciría."""
    return {
        str(rule.rule_id)
        for rule in resolve_document_tax_rules(
            document,
            items,
            company=company,
            applies_to=applies_to,
            event_type=event_type,
            include_snapshot=False,
        )
    }
