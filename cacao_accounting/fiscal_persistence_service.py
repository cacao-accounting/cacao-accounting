# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Persistencia fiscal por documento y conversión a contexto contable."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select

from cacao_accounting.accounting_engine.common.context import TaxRuleContext
from cacao_accounting.accounting_engine.common.fiscal import (
    SUPPORTED_TAX_CALCULATION_METHODS,
    affects_inventory_from_treatment,
    calculate_accumulated_tax_base,
    find_duplicate_rule_id,
    has_negative_tax_amounts,
    negative_manual_tax_amount_message,
    unique_concepts,
)
from cacao_accounting.database import Accounts, DocumentTaxLine, DocumentTaxSummary, TaxRule, database
from cacao_accounting.i18n import _


def calculate_document_total_with_taxes(
    document: Any, subtotal: Decimal, items: list[Any], summary_payload: Any = None, tax_lines_payload: Any = None
) -> Decimal:
    """Calcula el total persistible de una factura con impuestos server-side.

    Cuando existe una plantilla fiscal, ésta es la fuente de verdad y evita
    confiar en totales manipulables del navegador. Sin plantilla, el total
    persistible es la suma server-side de las líneas; el resumen del cliente
    nunca modifica el importe contable.
    """
    template_id = getattr(document, "tax_template_id", None)
    if template_id:
        from cacao_accounting.tax_pricing_service import calculate_taxes

        setattr(document, "_tax_items", items)
        tax_result = calculate_taxes(document, template_id)
        total = subtotal + tax_result.payable_delta
    else:
        lines_payload = _normalize_lines_payload(tax_lines_payload)
        if lines_payload:
            _validate_client_tax_lines(document, lines_payload)
            total = _document_total_from_canonical_tax_lines(
                company=str(getattr(document, "company", "") or ""),
                subtotal=subtotal,
                tax_lines_payload=tax_lines_payload,
            )
        else:
            total = _document_total_from_active_rules(document=document, items=items, subtotal=subtotal)
    if not total.is_finite():
        raise ValueError(_("El total fiscal debe ser finito."))
    if total < 0:
        raise ValueError(_("El total fiscal no puede ser negativo."))
    return total


def _reject_duplicate_tax_line_ids(lines_payload: list[dict[str, Any]]) -> None:
    """Rechaza líneas fiscales con identificadores repetidos."""
    duplicate_rule_id = find_duplicate_rule_id(_document_tax_line_rule_id(line) for line in lines_payload)
    if duplicate_rule_id is not None:
        raise ValueError(_("Las líneas fiscales no pueden repetir el identificador '%(rule)s'.") % {"rule": duplicate_rule_id})


def _applicable_tax_rule_ids(document: Any) -> set[str]:
    """Devuelve las reglas vigentes que el servidor resolvería para el documento."""
    company = getattr(document, "company", None)
    if not company:
        return set()
    from cacao_accounting.accounting_engine.document_builders import _company_country
    from cacao_accounting.tax_rule_service import build_tax_rule_contexts

    document_type = str(getattr(document, "document_type", None) or getattr(document, "__tablename__", "sales_invoice"))
    applies_to = "purchase" if document_type.startswith("purchase") else "sales"
    event = "purchase_invoice_confirmed" if applies_to == "purchase" else "sales_invoice_confirmed"
    currency = str(getattr(document, "transaction_currency", None) or getattr(document, "base_currency", None) or "")
    contexts = build_tax_rule_contexts(
        company=company,
        applies_to=applies_to,
        currency=currency or None,
        at_date=getattr(document, "posting_date", None),
        recognition_event=event,
        country=_company_country(company),
        filter_country=True,
    )
    return {str(context.rule_id) for context in contexts}


def _is_invoice_like_document(document: Any) -> bool:
    """Indica si el documento usa reglas de factura para su snapshot."""
    document_type = str(getattr(document, "document_type", None) or getattr(document, "__tablename__", ""))
    return document_type in {
        "sales_invoice",
        "sales_credit_note",
        "sales_debit_note",
        "sales_return",
        "purchase_invoice",
        "purchase_credit_note",
        "purchase_debit_note",
        "purchase_return",
    }


def _client_tax_rule_ids(lines_payload: list[dict[str, Any]]) -> set[str]:
    """Extrae los IDs de reglas enviados por el navegador, ignorando manuales."""
    rule_ids: set[str] = set()
    for line_payload in lines_payload:
        rule_id = _document_tax_line_rule_id(line_payload)
        if not rule_id or bool(line_payload.get("manual")) or str(rule_id).startswith("MANUAL-"):
            continue
        rule_ids.add(str(rule_id))
    return rule_ids


def _validate_client_tax_lines(document: Any, lines_payload: list[dict[str, Any]]) -> None:
    """Rechaza reglas no aplicables y la omisión de reglas obligatorias."""
    applicable = _applicable_tax_rule_ids(document)
    sent = _client_tax_rule_ids(lines_payload)
    if not sent.issubset(applicable):
        raise ValueError(_("La regla fiscal seleccionada no corresponde a este documento."))
    if not applicable.issubset(sent):
        raise ValueError(_("Faltan reglas fiscales aplicables en el documento."))


def _document_total_from_canonical_tax_lines(*, company: str, subtotal: Decimal, tax_lines_payload: Any) -> Decimal:
    """Calculate the payable total from the same canonical lines persisted for posting."""
    lines_payload = _normalize_lines_payload(tax_lines_payload)
    if not lines_payload:
        return subtotal
    _reject_duplicate_tax_line_ids(lines_payload)
    concept_amounts = {"goods": subtotal}
    delta = Decimal("0")
    for line_payload in lines_payload:
        rule_id = _document_tax_line_rule_id(line_payload)
        is_manual = bool(line_payload.get("manual")) or str(rule_id or "").startswith("MANUAL-")
        tax_rule = None if is_manual else _matching_tax_rule(company=company, rule_id=rule_id)
        canonical = _canonical_tax_line_payload(
            company=company,
            line_payload=line_payload,
            tax_rule=tax_rule,
            server_subtotal=subtotal,
            concept_amounts=concept_amounts,
        )
        amount = _decimal_or_none(canonical.get("amount")) or Decimal("0")
        _acumula_importe_de_concepto(tax_rule=tax_rule, canonical=canonical, concept_amounts=concept_amounts)
        if (
            bool(canonical.get("affects_document_total", True))
            and not bool(canonical.get("included_in_price"))
            and str(canonical.get("type") or canonical.get("tax_type") or "tax") != "withholding"
        ):
            delta += amount
    return subtotal + delta


def _acumula_importe_de_concepto(
    *,
    tax_rule: TaxRule | None,
    canonical: dict[str, Any],
    concept_amounts: dict[str, Decimal],
) -> None:
    """Agrega el importe canónico al acumulado de su concepto.

    Solo las reglas que participan en la base siguiente alimentan el
    acumulado; el calculador de totales y la persistencia de líneas
    usan este mismo criterio para que el total del documento sea
    reconstruible desde las líneas persistidas.
    """
    concept = str(canonical.get("concept") or "")
    if tax_rule is None or not tax_rule.participates_in_next_base or not concept:
        return
    amount = _decimal_or_none(canonical.get("amount")) or Decimal("0")
    concept_amounts[concept] = concept_amounts.get(concept, Decimal("0")) + amount


def _company_country(company: str | None) -> str | None:
    """Devuelve el país normalizado de la compañía para filtrar reglas."""
    from cacao_accounting.database import Entity, database

    if not company:
        return None
    entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalars().first()
    value = getattr(entity, "country", None)
    normalized = str(value).strip().upper() if value else ""
    return normalized or None


def _document_total_from_active_rules(*, document: Any, items: list[Any], subtotal: Decimal) -> Decimal:
    """Calculate totals from the active rules used by the fallback posting path."""
    if not getattr(document, "company", None):
        return subtotal
    from cacao_accounting.accounting_engine.common.context import AccountingReferences, CalculationContext, ItemContext
    from cacao_accounting.accounting_engine.document_builders import _company_country
    from cacao_accounting.accounting_engine.fiscal.engine import FiscalEngine
    from cacao_accounting.tax_rule_service import build_tax_rule_contexts

    document_type = str(getattr(document, "document_type", None) or getattr(document, "__tablename__", "sales_invoice"))
    applies_to = "purchase" if document_type.startswith("purchase") else "sales"
    event = "purchase_invoice_confirmed" if applies_to == "purchase" else "sales_invoice_confirmed"
    currency = str(getattr(document, "transaction_currency", None) or getattr(document, "base_currency", None) or "")
    country = _company_country(str(getattr(document, "company", "")))
    rules = build_tax_rule_contexts(
        company=getattr(document, "company", None),
        applies_to=applies_to,
        currency=currency or None,
        at_date=getattr(document, "posting_date", None),
        recognition_event=event,
        country=country,
        filter_country=True,
    )
    if not rules:
        return subtotal
    from cacao_accounting.tax_rule_service import resolve_item_category_ids

    item_categories = resolve_item_category_ids(getattr(item, "item_code", None) for item in items)
    contexts = [
        ItemContext(
            line_id=str(getattr(item, "id", index)),
            item_id=str(getattr(item, "item_code", "")),
            description=str(getattr(item, "item_name", "")),
            quantity=Decimal(str(getattr(item, "qty", 0) or 0)),
            unit_price=Decimal(str(getattr(item, "rate", 0) or 0)),
            gross_amount=Decimal(str(getattr(item, "amount", 0) or 0)),
            net_amount=Decimal(str(getattr(item, "amount", 0) or 0)),
            item_category=item_categories.get(str(getattr(item, "item_code", ""))),
        )
        for index, item in enumerate(items, start=1)
    ]
    posting_date_val = getattr(document, "posting_date", None)
    if not isinstance(posting_date_val, date):
        posting_date_val = date.today()
    result = FiscalEngine().calculate(
        CalculationContext(
            company_id=str(getattr(document, "company", "")),
            document_type=document_type,
            event_type=event,
            transaction_direction=applies_to,
            transaction_date=posting_date_val,
            posting_date=posting_date_val,
            party_type="supplier" if applies_to == "purchase" else "customer",
            party_id=str(getattr(document, "supplier_id", None) or getattr(document, "customer_id", None) or ""),
            currency=currency,
            company_currency=str(getattr(document, "base_currency", None) or currency),
            items=contexts,
            tax_rules=rules,
            references=AccountingReferences(country=_company_country(getattr(document, "company", None))),
        )
    )
    if result.errors:
        raise ValueError("; ".join(result.errors))
    return subtotal + result.document_tax_total


def persist_document_fiscal_snapshot(
    *,
    company: str,
    document_type: str,
    document_id: str,
    currency: str | None,
    tax_lines: Any,
    tax_summary: Any,
    server_subtotal: Decimal | None = None,
    server_total: Decimal | None = None,
    category_subtotals: Mapping[str, Decimal] | None = None,
    document: Any | None = None,
) -> None:
    """Reemplaza el snapshot fiscal persistido de un documento.

    ``category_subtotals`` expone el subtotal por categoría de artículo del
    documento para recalcular en servidor la base de una regla restringida por
    categoría (#1353), sin confiar en el importe enviado por el cliente.
    """
    lines_payload = _normalize_lines_payload(tax_lines)
    _reject_duplicate_tax_line_ids(lines_payload)
    if document is not None and lines_payload and _is_invoice_like_document(document):
        _validate_client_tax_lines(document, lines_payload)
    summary_payload = _normalize_summary_payload(tax_summary)
    if server_subtotal is not None:
        summary_payload["subtotal"] = str(server_subtotal)
    if server_total is not None:
        summary_payload["grand_total"] = str(server_total)
    _validate_tax_calculation_methods(company=company, lines_payload=lines_payload)
    _delete_document_fiscal_snapshot(document_type=document_type, document_id=document_id)
    if not lines_payload and not summary_payload:
        return
    summary_row = _build_document_tax_summary(
        company=company,
        document_type=document_type,
        document_id=document_id,
        currency=currency,
        summary_payload=summary_payload,
    )
    database.session.add(summary_row)
    database.session.flush()
    _persist_document_tax_lines(
        company=company,
        summary_id=summary_row.id,
        lines_payload=lines_payload,
        server_subtotal=server_subtotal,
        category_subtotals=category_subtotals,
    )


def build_tax_rule_contexts_from_snapshot(
    *,
    document_type: str,
    document_id: str,
    recognition_event: str,
) -> list[TaxRuleContext]:
    """Convierte líneas fiscales persistidas de un documento en reglas inmutables."""
    summary = _get_document_summary(document_type=document_type, document_id=document_id)
    if not summary:
        return []
    rows = _load_document_tax_lines(summary.id)
    return [
        _document_tax_context_from_row(document_type=document_type, recognition_event=recognition_event, row=row)
        for row in rows
    ]


def load_document_fiscal_lines(document_type: str, document_id: str) -> list[DocumentTaxLine]:
    """Obtiene líneas fiscales persistidas para pruebas o inspección."""
    summary = _get_document_summary(document_type=document_type, document_id=document_id)
    if not summary:
        return []
    return list(
        database.session.execute(
            select(DocumentTaxLine).filter_by(document_tax_summary_id=summary.id).order_by(DocumentTaxLine.line_index.asc())
        )
        .scalars()
        .all()
    )


def copy_document_fiscal_snapshot(
    *,
    source_document_type: str,
    source_document_id: str,
    target_document_type: str,
    target_document_id: str,
) -> None:
    """Copia el snapshot fiscal a otro documento sin reutilizar sus identificadores."""
    summary = _get_document_summary(document_type=source_document_type, document_id=source_document_id)
    if summary is None:
        return
    copied = DocumentTaxSummary(
        company=summary.company,
        document_type=target_document_type,
        document_id=target_document_id,
        currency=summary.currency,
        subtotal=summary.subtotal,
        document_tax_total=summary.document_tax_total,
        capitalizable_tax_total=summary.capitalizable_tax_total,
        separate_tax_total=summary.separate_tax_total,
        withholding_total=summary.withholding_total,
        grand_total=summary.grand_total,
        source_payload_json=summary.source_payload_json,
    )
    database.session.add(copied)
    database.session.flush()
    for line in _load_document_tax_lines(summary.id):
        database.session.add(
            DocumentTaxLine(
                document_tax_summary_id=copied.id,
                line_index=line.line_index,
                rule_id=line.rule_id,
                concept=line.concept,
                tax_type=line.tax_type,
                calculation_method=line.calculation_method,
                base_amount=line.base_amount,
                rate=line.rate,
                amount=line.amount,
                accounting_treatment=line.accounting_treatment,
                account_id=line.account_id,
                affects_inventory=line.affects_inventory,
                affects_document_total=line.affects_document_total,
                included_in_price=line.included_in_price,
                notes=line.notes,
                allocation_method=line.allocation_method,
                metadata_json=line.metadata_json,
                rule_snapshot_json=line.rule_snapshot_json,
                source_payload_json=line.source_payload_json,
            )
        )


def _get_document_summary(*, document_type: str, document_id: str) -> DocumentTaxSummary | None:
    return database.session.execute(
        select(DocumentTaxSummary).filter_by(document_type=document_type, document_id=document_id)
    ).scalar_one_or_none()


def _build_document_tax_summary(
    *,
    company: str,
    document_type: str,
    document_id: str,
    currency: str | None,
    summary_payload: dict[str, Any],
) -> DocumentTaxSummary:
    return DocumentTaxSummary(
        company=company,
        document_type=document_type,
        document_id=document_id,
        currency=currency,
        subtotal=_decimal_or_none(summary_payload.get("subtotal")),
        document_tax_total=_decimal_or_none(summary_payload.get("document_tax_total")),
        capitalizable_tax_total=_decimal_or_none(summary_payload.get("capitalizable_tax_total")),
        separate_tax_total=_decimal_or_none(summary_payload.get("separate_tax_total")),
        withholding_total=_decimal_or_none(summary_payload.get("withholding_total")),
        grand_total=_decimal_or_none(summary_payload.get("grand_total")),
        source_payload_json=json.dumps(summary_payload, ensure_ascii=False) if summary_payload else None,
    )


def _build_document_tax_line(
    *,
    company: str,
    summary_id: str,
    index: int,
    line_payload: dict[str, Any],
    server_subtotal: Decimal | None = None,
    concept_amounts: dict[str, Decimal] | None = None,
    tax_rule: TaxRule | None = None,
    category_subtotals: Mapping[str, Decimal] | None = None,
) -> DocumentTaxLine:
    rule_id = _document_tax_line_rule_id(line_payload)
    if tax_rule is None:
        tax_rule = _matching_tax_rule(company=company, rule_id=rule_id)
    canonical_payload = _canonical_tax_line_payload(
        company=company,
        line_payload=line_payload,
        tax_rule=tax_rule,
        server_subtotal=server_subtotal,
        concept_amounts=concept_amounts or {},
        category_subtotals=category_subtotals,
    )
    accounting_treatment = _document_tax_line_accounting_treatment(canonical_payload)
    return DocumentTaxLine(
        document_tax_summary_id=summary_id,
        line_index=index,
        rule_id=_document_tax_line_rule_id(canonical_payload),
        concept=_document_tax_line_concept(index, canonical_payload),
        tax_type=_document_tax_line_tax_type(canonical_payload),
        calculation_method=_document_tax_line_calculation_method(canonical_payload),
        base_amount=_decimal_or_none(canonical_payload.get("base_amount")),
        rate=_decimal_or_none(canonical_payload.get("rate")),
        amount=_decimal_or_none(canonical_payload.get("amount")) or Decimal("0"),
        accounting_treatment=accounting_treatment,
        account_id=_validated_tax_account_id(company, canonical_payload.get("account_id")),
        affects_inventory=(
            bool(canonical_payload["affects_inventory"])
            if "affects_inventory" in canonical_payload
            else affects_inventory_from_treatment(accounting_treatment)
        ),
        affects_document_total=bool(canonical_payload.get("affects_document_total", True)),
        included_in_price=bool(canonical_payload.get("included_in_price")),
        notes=str(canonical_payload.get("notes") or ""),
        allocation_method=_clean_optional_id(canonical_payload.get("allocation_method")),
        metadata_json=_document_tax_line_metadata_json(canonical_payload),
        rule_snapshot_json=_document_tax_line_snapshot_json(company=company, line_payload=canonical_payload),
        source_payload_json=json.dumps(line_payload, ensure_ascii=False),
    )


def _persist_document_tax_lines(
    *,
    company: str,
    summary_id: str,
    lines_payload: list[dict[str, Any]],
    server_subtotal: Decimal | None = None,
    category_subtotals: Mapping[str, Decimal] | None = None,
) -> None:
    _reject_duplicate_tax_line_ids(lines_payload)
    concept_amounts: dict[str, Decimal] = {}
    for index, line_payload in enumerate(lines_payload, start=1):
        rule_id = _document_tax_line_rule_id(line_payload)
        is_manual = bool(line_payload.get("manual")) or str(rule_id or "").startswith("MANUAL-")
        tax_rule = None if is_manual else _matching_tax_rule(company=company, rule_id=rule_id)
        row = _build_document_tax_line(
            company=company,
            summary_id=summary_id,
            index=index,
            line_payload=line_payload,
            server_subtotal=server_subtotal,
            concept_amounts=concept_amounts,
            tax_rule=tax_rule,
            category_subtotals=category_subtotals,
        )
        _acumula_importe_de_concepto(
            tax_rule=tax_rule,
            canonical={"concept": row.concept, "amount": row.amount},
            concept_amounts=concept_amounts,
        )
        database.session.add(row)


def _load_document_tax_lines(summary_id: str) -> list[DocumentTaxLine]:
    return list(
        database.session.execute(
            select(DocumentTaxLine).filter_by(document_tax_summary_id=summary_id).order_by(DocumentTaxLine.line_index.asc())
        )
        .scalars()
        .all()
    )


def _document_tax_context_from_row(
    *,
    document_type: str,
    recognition_event: str,
    row: DocumentTaxLine,
) -> TaxRuleContext:
    snapshot = _load_json_dict(row.rule_snapshot_json)
    rule_id = str(row.rule_id or snapshot.get("rule_id") or f"{document_type}-line-{row.line_index}")
    concept = str(row.concept or snapshot.get("concept") or f"line_{row.line_index}")
    return TaxRuleContext(
        rule_id=rule_id,
        name=str(snapshot.get("name") or concept),
        concept=concept,
        tax_type=str(row.tax_type or snapshot.get("tax_type") or "tax"),
        calculation_method="manual",
        rate=_to_decimal(row.rate),
        amount=_to_decimal(row.amount),
        base_mode=str(snapshot.get("base_mode") or "goods"),
        include_concepts=unique_concepts(_as_list(snapshot.get("include_concepts"))),
        exclude_concepts=unique_concepts(_as_list(snapshot.get("exclude_concepts"))),
        allowed_item_categories=_as_list(snapshot.get("allowed_item_categories")),
        participates_in_next_base=bool(snapshot.get("participates_in_next_base", False)),
        order=int(snapshot.get("sequence") or snapshot.get("order") or row.line_index),
        accounting_treatment=str(row.accounting_treatment or snapshot.get("accounting_treatment") or "tax"),
        recognition_event=recognition_event,
        affects_inventory=bool(
            row.affects_inventory
            or snapshot.get("affects_inventory")
            or affects_inventory_from_treatment(
                str(row.accounting_treatment or snapshot.get("accounting_treatment") or "separate_tax_account")
            )
        ),
        affects_document_total=bool(row.affects_document_total),
        included_in_price=bool(row.included_in_price),
        allocation_method=row.allocation_method,
        account_id=row.account_id,
        merge_strategy="append",
    )


def _document_tax_line_rule_id(line_payload: dict[str, Any]) -> str | None:
    return str(line_payload.get("source_rule_id") or line_payload.get("rule_id") or "").strip() or None


def _canonical_tax_line_payload(
    *,
    company: str,
    line_payload: dict[str, Any],
    tax_rule: TaxRule | None,
    server_subtotal: Decimal | None,
    concept_amounts: dict[str, Decimal],
    category_subtotals: Mapping[str, Decimal] | None = None,
) -> dict[str, Any]:
    """Build a fiscal line from the stored rule or a validated manual line."""
    rule_id = _document_tax_line_rule_id(line_payload)
    is_manual = bool(line_payload.get("manual")) or str(rule_id or "").startswith("MANUAL-")
    if tax_rule is None and not is_manual:
        raise ValueError(
            _("La regla fiscal '%(rule)s' no es válida para la compañía.") % {"rule": rule_id or _("sin identificador")}
        )

    if tax_rule is not None:
        base_amount = _canonical_tax_rule_base(tax_rule, server_subtotal, concept_amounts, line_payload, category_subtotals)
        rate = _to_decimal(tax_rule.rate)
        amount = _canonical_tax_rule_amount(tax_rule, base_amount, rate)
        if not base_amount.is_finite() or not amount.is_finite():
            raise ValueError(_("La regla fiscal '%(rule)s' produjo un importe no finito.") % {"rule": tax_rule.id})
        if amount < 0:
            raise ValueError(_("La regla fiscal '%(rule)s' produjo un importe negativo.") % {"rule": tax_rule.id})
        return {
            "source_rule_id": tax_rule.id,
            "concept": tax_rule.concept,
            "type": tax_rule.tax_type,
            "calculation_method": tax_rule.calculation_method,
            "base_amount": str(base_amount),
            "rate": str(rate),
            "amount": str(amount),
            "accounting_treatment": tax_rule.accounting_treatment,
            "affects_inventory": bool(tax_rule.affects_inventory or tax_rule.affects_cost),
            "affects_document_total": bool(tax_rule.affects_document_total),
            "included_in_price": bool(getattr(tax_rule, "included_in_price", False)),
            "allocation_method": tax_rule.allocation_method,
            "account_id": tax_rule.account_id,
            "notes": line_payload.get("notes") or "",
        }

    base_amount = _decimal_or_none(line_payload.get("base_amount")) or Decimal("0")
    rate = _decimal_or_none(line_payload.get("rate")) or Decimal("0")
    amount = _decimal_or_none(line_payload.get("amount")) or Decimal("0")
    calculation_method = _validated_tax_calculation_method(line_payload.get("calculation_method"))
    if has_negative_tax_amounts(base_amount, rate, amount):
        raise ValueError(negative_manual_tax_amount_message())
    return {
        **line_payload,
        "source_rule_id": rule_id or f"MANUAL-{line_payload.get('concept') or 'LINE'}",
        "manual": True,
        "calculation_method": calculation_method,
        "base_amount": str(base_amount),
        "rate": str(rate),
        "amount": str(amount),
        "account_id": _clean_optional_id(line_payload.get("account_id")),
    }


def _canonical_tax_rule_base(
    tax_rule: TaxRule,
    server_subtotal: Decimal | None,
    concept_amounts: dict[str, Decimal],
    line_payload: dict[str, Any],
    category_subtotals: Mapping[str, Decimal] | None = None,
) -> Decimal:
    """Resolve a rule base from server totals and previously canonical lines."""
    if tax_rule.allowed_item_categories:
        base_amount = _restricted_rule_base(tax_rule, line_payload, category_subtotals)
    elif server_subtotal is None:
        base_amount = _decimal_or_none(line_payload.get("base_amount")) or Decimal("0")
    elif tax_rule.base_mode == "accumulated":
        base_amount = calculate_accumulated_tax_base(
            server_subtotal,
            concept_amounts,
            unique_concepts(_as_list(tax_rule.include_concepts)),
            unique_concepts(_as_list(tax_rule.exclude_concepts)),
        )
    else:
        base_amount = server_subtotal
    if base_amount < 0:
        raise ValueError(_("La regla fiscal '%(rule)s' produjo una base negativa.") % {"rule": tax_rule.id})
    return base_amount


def _restricted_rule_base(
    tax_rule: TaxRule,
    line_payload: dict[str, Any],
    category_subtotals: Mapping[str, Decimal] | None,
) -> Decimal:
    """Calcula en servidor la base de una regla restringida por categoría.

    Cuando el llamador aporta el subtotal por categoría del documento, la base
    es la suma de las categorías permitidas; los artículos sin categoría no
    coinciden. Sin ese dato (p. ej. eventos de pago) se conserva la base
    reportada por el motor en el payload.
    """
    if category_subtotals is None:
        return _decimal_or_none(line_payload.get("base_amount")) or Decimal("0")
    allowed = set(_as_list(tax_rule.allowed_item_categories))
    return sum(
        (value for category, value in category_subtotals.items() if str(category) in allowed),
        Decimal("0"),
    )


def document_item_category_subtotals(items: Iterable[Any]) -> dict[str, Decimal]:
    """Agrupa el importe de líneas de documento por categoría de artículo.

    Resuelve las categorías con una sola consulta; las líneas sin categoría no
    entran al mapa porque no coinciden con reglas restringidas (#1353).
    """
    from cacao_accounting.tax_rule_service import resolve_item_category_ids

    item_list = list(items)
    categories = resolve_item_category_ids(getattr(item, "item_code", None) for item in item_list)
    totals: dict[str, Decimal] = {}
    for item in item_list:
        category_id = categories.get(str(getattr(item, "item_code", "")))
        if not category_id:
            continue
        amount = Decimal(str(getattr(item, "amount", 0) or 0))
        totals[category_id] = totals.get(category_id, Decimal("0")) + amount
    return totals


def _canonical_tax_rule_amount(tax_rule: TaxRule, base_amount: Decimal, rate: Decimal) -> Decimal:
    """Calculate the persisted amount from canonical rule values."""
    calculation_method = _validated_tax_calculation_method(tax_rule.calculation_method)
    if calculation_method == "percentage":
        return (base_amount * rate / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if calculation_method in {"fixed", "manual"}:
        return _to_decimal(tax_rule.amount)
    raise ValueError(_("El método de cálculo fiscal no está soportado: %(method)s.") % {"method": calculation_method})


def _validated_tax_calculation_method(value: Any) -> str:
    """Return an implemented tax method or reject a method without semantics."""
    method = str(value or "manual")
    if method not in SUPPORTED_TAX_CALCULATION_METHODS:
        raise ValueError(_("El método de cálculo fiscal no está soportado: %(method)s.") % {"method": method})
    return method


def _validate_tax_calculation_methods(*, company: str, lines_payload: list[dict[str, Any]]) -> None:
    """Reject unsupported methods before replacing a document's existing snapshot."""
    for line_payload in lines_payload:
        rule_id = _document_tax_line_rule_id(line_payload)
        is_manual = bool(line_payload.get("manual")) or str(rule_id or "").startswith("MANUAL-")
        if is_manual:
            _validated_tax_calculation_method(line_payload.get("calculation_method"))
            continue
        tax_rule = _matching_tax_rule(company=company, rule_id=rule_id)
        if tax_rule is not None:
            _validated_tax_calculation_method(tax_rule.calculation_method)


def _validated_tax_account_id(company: str, account_id: Any) -> str | None:
    """Validate that a fiscal account belongs to the document company."""
    cleaned = _clean_optional_id(account_id)
    if not cleaned:
        return None
    account = database.session.get(Accounts, cleaned)
    if account is None or account.entity != company:
        raise ValueError(_("La cuenta fiscal debe pertenecer a la compañía del documento."))
    return cleaned


def _document_tax_line_concept(index: int, line_payload: dict[str, Any]) -> str:
    return str(line_payload.get("concept") or f"line_{index}")


def _document_tax_line_tax_type(line_payload: dict[str, Any]) -> str:
    return str(line_payload.get("type") or line_payload.get("tax_type") or "tax")


def _document_tax_line_calculation_method(line_payload: dict[str, Any]) -> str:
    return _validated_tax_calculation_method(line_payload.get("calculation_method"))


def _document_tax_line_accounting_treatment(line_payload: dict[str, Any]) -> str:
    return str(line_payload.get("accounting_treatment") or "separate_tax_account")


def _document_tax_line_metadata_json(line_payload: dict[str, Any]) -> str | None:
    metadata_payload = line_payload.get("metadata")
    if not isinstance(metadata_payload, dict):
        return None
    return json.dumps(metadata_payload, ensure_ascii=False)


def _document_tax_line_snapshot_json(*, company: str, line_payload: dict[str, Any]) -> str:
    rule_id = _document_tax_line_rule_id(line_payload)
    return json.dumps(
        _resolve_rule_snapshot(company=company, rule_id=rule_id, line_payload=line_payload),
        ensure_ascii=False,
    )


def _delete_document_fiscal_snapshot(*, document_type: str, document_id: str) -> None:
    summary = _get_document_summary(document_type=document_type, document_id=document_id)
    if not summary:
        return
    for row in database.session.execute(select(DocumentTaxLine).filter_by(document_tax_summary_id=summary.id)).scalars():
        database.session.delete(row)
    database.session.delete(summary)
    database.session.flush()


def _resolve_rule_snapshot(*, company: str, rule_id: str | None, line_payload: dict[str, Any]) -> dict[str, Any]:
    tax_rule = _matching_tax_rule(company=company, rule_id=rule_id)
    if tax_rule:
        return _tax_rule_snapshot(tax_rule)
    return _line_payload_snapshot(rule_id=rule_id, line_payload=line_payload)


def _matching_tax_rule(*, company: str, rule_id: str | None) -> TaxRule | None:
    if not rule_id:
        return None
    tax_rule = database.session.get(TaxRule, rule_id)
    if tax_rule and tax_rule.is_active and (tax_rule.company is None or tax_rule.company == company):
        return tax_rule
    return None


def _tax_rule_snapshot(tax_rule: TaxRule) -> dict[str, Any]:
    return {
        "rule_id": tax_rule.id,
        "name": tax_rule.name,
        "concept": tax_rule.concept,
        "tax_type": tax_rule.tax_type,
        "calculation_method": tax_rule.calculation_method,
        "rate": str(tax_rule.rate or "0"),
        "amount": str(tax_rule.amount or "0"),
        "base_mode": tax_rule.base_mode,
        "include_concepts": unique_concepts(_as_list(tax_rule.include_concepts)),
        "exclude_concepts": unique_concepts(_as_list(tax_rule.exclude_concepts)),
        "allowed_item_categories": _as_list(tax_rule.allowed_item_categories),
        "sequence": int(tax_rule.sequence or 0),
        "accounting_treatment": tax_rule.accounting_treatment,
        "recognition_event": tax_rule.recognition_event,
        "affects_inventory": bool(tax_rule.affects_inventory or tax_rule.affects_cost),
        "affects_document_total": bool(tax_rule.affects_document_total),
        "included_in_price": bool(getattr(tax_rule, "included_in_price", False)),
        "participates_in_next_base": bool(tax_rule.participates_in_next_base),
        "allocation_method": tax_rule.allocation_method,
        "account_id": tax_rule.account_id,
    }


def _line_payload_snapshot(*, rule_id: str | None, line_payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "name": line_payload.get("name") or line_payload.get("concept"),
        "concept": line_payload.get("concept"),
        "tax_type": line_payload.get("type") or line_payload.get("tax_type"),
        "calculation_method": line_payload.get("calculation_method"),
        "rate": str(line_payload.get("rate") or "0"),
        "amount": str(line_payload.get("amount") or "0"),
        "base_mode": line_payload.get("base_mode"),
        "include_concepts": _as_list(line_payload.get("include_concepts")),
        "exclude_concepts": _as_list(line_payload.get("exclude_concepts")),
        "sequence": line_payload.get("sequence"),
        "accounting_treatment": line_payload.get("accounting_treatment"),
        "recognition_event": line_payload.get("recognition_event"),
        "affects_inventory": (
            bool(line_payload.get("affects_inventory"))
            if line_payload.get("affects_inventory") is not None
            else affects_inventory_from_treatment(str(line_payload.get("accounting_treatment") or "separate_tax_account"))
        ),
        "affects_document_total": bool(line_payload.get("affects_document_total", True)),
        "included_in_price": bool(line_payload.get("included_in_price")),
        "participates_in_next_base": bool(line_payload.get("participates_in_next_base")),
        "allocation_method": line_payload.get("allocation_method"),
        "account_id": _clean_optional_id(line_payload.get("account_id")),
    }


def _normalize_lines_payload(raw_payload: Any) -> list[dict[str, Any]]:
    if isinstance(raw_payload, str):
        text = raw_payload.strip()
        if not text:
            return []
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(_("tax_lines_payload inválido.")) from exc
    else:
        loaded = raw_payload
    if not isinstance(loaded, list):
        return []
    return [item for item in loaded if isinstance(item, dict)]


def _normalize_summary_payload(raw_payload: Any) -> dict[str, Any]:
    if isinstance(raw_payload, str):
        text = raw_payload.strip()
        if not text:
            return {}
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(_("tax_summary_payload inválido.")) from exc
    else:
        loaded = raw_payload
    return loaded if isinstance(loaded, dict) else {}


def _load_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _decimal_or_none(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        amount = Decimal(str(value))
    except ArithmeticError as exc:
        raise ValueError(_("Los valores fiscales deben ser números válidos.")) from exc
    if not amount.is_finite():
        raise ValueError(_("Los valores fiscales deben ser finitos."))
    return amount


def _clean_optional_id(value: Any) -> str | None:
    cleaned = str(value or "").strip()
    return cleaned or None


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        amount = value
    else:
        try:
            amount = Decimal(str(value if value not in (None, "") else "0"))
        except ArithmeticError as exc:
            raise ValueError(_("Los valores fiscales deben ser números válidos.")) from exc
    if not amount.is_finite():
        raise ValueError(_("Los valores fiscales deben ser finitos."))
    return amount


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return []
