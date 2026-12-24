# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Persistencia fiscal por documento y conversión a contexto contable."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import replace
from decimal import Decimal

from typing import Any

from sqlalchemy import select

from cacao_accounting.accounting_engine.common.context import TaxRuleContext
from cacao_accounting.accounting_engine.common.fiscal import (
    SUPPORTED_TAX_CALCULATION_METHODS,
    affects_inventory_from_treatment,
    find_duplicate_rule_id,
    unique_concepts,
)
from cacao_accounting.database import Accounts, DocumentTaxLine, DocumentTaxSummary, TaxRule, database
from cacao_accounting.fiscal_resolution_service import fiscal_document_payable_delta, manual_tax_rules_from_payload
from cacao_accounting.i18n import _
from cacao_accounting.numbers import quantize_scale


def calculate_document_total_with_taxes(
    document: Any, subtotal: Decimal, items: list[Any], summary_payload: Any = None, tax_lines_payload: Any = None
) -> Decimal:
    """Calcula el total persistible de una factura con impuestos server-side.

    Cuando existe una plantilla fiscal, ésta es la fuente de verdad y evita
    confiar en totales manipulables del navegador. Sin plantilla, el total
    persistible es la suma server-side de las líneas; el resumen del cliente
    nunca modifica el importe contable.
    """
    del summary_payload
    template_id = getattr(document, "tax_template_id", None)
    if template_id:
        from cacao_accounting.fiscal_resolution_service import (
            calculate_document_fiscal_result,
            fiscal_document_payable_delta,
        )

        setattr(document, "_tax_items", items)
        result = calculate_document_fiscal_result(
            document,
            items,
            company=getattr(document, "company", None),
            template_id=str(template_id),
            include_snapshot=False,
            base_amount=subtotal,
        )
        if result.errors:
            raise ValueError("; ".join(result.errors))
        total = subtotal + fiscal_document_payable_delta(result)
    else:
        from cacao_accounting.fiscal_resolution_service import (
            calculate_document_fiscal_result,
            fiscal_document_payable_delta,
            manual_tax_rules_from_payload,
        )

        from cacao_accounting.tax_rule_service import build_tax_rule_context

        lines_payload = _normalize_lines_payload(tax_lines_payload)
        manual_rules = []
        selected_rules = None
        if lines_payload:
            _validate_client_tax_lines(document, lines_payload)
            recognition_event = (
                "purchase_invoice_confirmed"
                if str(getattr(document, "document_type", "") or "").startswith("purchase")
                else "sales_invoice_confirmed"
            )
            selected_rules = [
                replace(rule, merge_strategy="append")
                for rule_id in sorted(_client_tax_rule_ids(lines_payload))
                if (rule := build_tax_rule_context(rule_id)) is not None
            ]
            manual_rules = manual_tax_rules_from_payload(lines_payload, recognition_event)
        setattr(document, "_tax_items", items)
        result = calculate_document_fiscal_result(
            document,
            items,
            company=getattr(document, "company", None),
            include_snapshot=False,
            extra_rules=manual_rules,
            base_amount=subtotal,
            rules=selected_rules,
        )
        if result.errors:
            raise ValueError("; ".join(result.errors))
        total = subtotal + fiscal_document_payable_delta(result)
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
    """Devuelve las reglas que el resolver canónico produciría para el documento."""
    from cacao_accounting.fiscal_resolution_service import active_rule_ids

    company = getattr(document, "company", None)
    if not company:
        return set()
    document_type = str(getattr(document, "document_type", None) or getattr(document, "__tablename__", "sales_invoice"))
    applies_to = "purchase" if document_type.startswith("purchase") else "sales"
    event = "purchase_invoice_confirmed" if applies_to == "purchase" else "sales_invoice_confirmed"
    return active_rule_ids(
        document,
        [],
        company=str(company),
        applies_to=applies_to,
        event_type=event,
    )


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
    """Reemplaza el snapshot fiscal persistido con las líneas del motor único.

    El motor se invoca una sola vez con la configuración server-side; las cifras
    enviadas por el navegador no se usan como verdad. ``server_total`` se valida
    contra el total canónico para detectar divergencias antes de persistir.
    """
    del server_total  # El total canónico se recalcula; no se confía en el cliente.
    lines_payload = _normalize_lines_payload(tax_lines)
    _reject_duplicate_tax_line_ids(lines_payload)
    if document is not None and lines_payload and _is_invoice_like_document(document):
        _validate_client_tax_lines(document, lines_payload)
    summary_payload = _normalize_summary_payload(tax_summary)
    if not lines_payload and not summary_payload:
        _delete_document_fiscal_snapshot(document_type=document_type, document_id=document_id)
        return
    result, subtotal = _snapshot_engine_result(
        company=company,
        document_type=document_type,
        currency=currency,
        document=document,
        lines_payload=lines_payload,
        server_subtotal=server_subtotal,
        summary_payload=summary_payload,
        category_subtotals=category_subtotals,
    )
    canonical_lines = _fiscal_result_line_payloads(result, lines_payload)
    gross_subtotal = subtotal
    if any(line.included_in_price for line in result.tax_lines):
        subtotal = result.net_goods_total
    summary_payload["subtotal"] = str(subtotal)
    summary_payload["document_tax_total"] = str(result.document_tax_total)
    summary_payload["capitalizable_tax_total"] = str(result.capitalizable_tax_total)
    summary_payload["separate_tax_total"] = str(result.separate_tax_total)
    summary_payload["withholding_total"] = str(result.withholding_total)
    summary_payload["grand_total"] = str(gross_subtotal + fiscal_document_payable_delta(result))
    _delete_document_fiscal_snapshot(document_type=document_type, document_id=document_id)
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
        lines_payload=canonical_lines,
    )


def _snapshot_engine_result(
    *,
    company: str,
    document_type: str,
    currency: str | None,
    document: Any | None,
    lines_payload: list[dict[str, Any]],
    server_subtotal: Decimal | None,
    summary_payload: dict[str, Any],
    category_subtotals: Mapping[str, Decimal] | None,
) -> tuple[Any, Decimal]:
    """Calcula una sola vez el resultado fiscal canónico del snapshot."""
    from cacao_accounting.accounting_engine.fiscal.engine import FiscalEngine

    effective_type = _snapshot_document_type(document, document_type)
    direction = _snapshot_direction(document, effective_type)
    event_type = _snapshot_event(effective_type, direction)
    rules = _snapshot_rules_for(
        document=document,
        company=company,
        direction=direction,
        event_type=event_type,
        lines_payload=lines_payload,
    )
    subtotal = _snapshot_subtotal(server_subtotal, summary_payload, lines_payload)
    context = _snapshot_calculation_context(
        company=company,
        effective_type=effective_type,
        direction=direction,
        event_type=event_type,
        currency=currency,
        document=document,
        subtotal=subtotal,
        category_subtotals=category_subtotals,
        rules=rules,
    )
    result = FiscalEngine().calculate(context)
    if result.errors:
        raise ValueError("; ".join(result.errors))
    if subtotal == 0 and result.net_goods_total:
        subtotal = result.net_goods_total
    return result, subtotal


def _snapshot_rules_for(
    *,
    document: Any | None,
    company: str,
    direction: str,
    event_type: str,
    lines_payload: list[dict[str, Any]],
) -> list[Any]:
    """Resuelve las reglas del snapshot desde el documento o desde el payload."""
    from cacao_accounting.fiscal_resolution_service import resolve_document_tax_rules

    manual_rules = manual_tax_rules_from_payload(lines_payload, event_type)
    if document is None:
        return [*_snapshot_payload_rules(company=company, lines_payload=lines_payload), *manual_rules]
    rules = resolve_document_tax_rules(
        document,
        [],
        company=company,
        applies_to=direction,
        event_type=event_type,
        include_snapshot=False,
    )
    submitted_ids = _client_tax_rule_ids(lines_payload)
    if submitted_ids and not submitted_ids.issubset({rule.rule_id for rule in rules}):
        raise ValueError(_("La regla fiscal seleccionada no corresponde a este documento."))
    return [*rules, *manual_rules]


def _snapshot_payload_rules(*, company: str, lines_payload: list[dict[str, Any]]) -> list[Any]:
    """Construye reglas para snapshots sin documento (pagos/eventos externos)."""
    from dataclasses import replace

    from cacao_accounting.tax_rule_service import build_tax_rule_context

    rules: list[Any] = []
    for line_payload in lines_payload:
        rule_id = _document_tax_line_rule_id(line_payload)
        if not rule_id or _is_manual_payload(line_payload):
            continue
        if _matching_tax_rule(company=company, rule_id=rule_id) is None:
            raise ValueError(_("La regla fiscal '%(rule)s' no es válida para la compañía.") % {"rule": rule_id})
        rule_context = build_tax_rule_context(str(rule_id))
        if rule_context is not None:
            # El payload puede incluir líneas del mismo concepto (histórico
            # #1008); se conservan en lugar de colapsarlas por merge.
            rules.append(replace(rule_context, merge_strategy="append"))
    return rules


def _snapshot_calculation_context(
    *,
    company: str,
    effective_type: str,
    direction: str,
    event_type: str,
    currency: str | None,
    document: Any | None,
    subtotal: Decimal,
    category_subtotals: Mapping[str, Decimal] | None,
    rules: list[Any],
) -> Any:
    """Construye el contexto mínimo que consume el motor fiscal."""
    from cacao_accounting.accounting_engine.common.context import AccountingReferences, CalculationContext
    from cacao_accounting.fiscal_resolution_service import (
        company_country,
        fiscal_rounding_policy,
        normalize_applies_to,
    )

    posting_date = getattr(document, "posting_date", None) or _snapshot_posting_date()
    effective_currency = currency or _snapshot_company_currency(company)
    return CalculationContext(
        company_id=company,
        document_type=effective_type,
        event_type=event_type,
        transaction_direction=normalize_applies_to(direction),
        transaction_date=posting_date,
        posting_date=posting_date,
        party_type=_snapshot_party_type(document, direction),
        party_id=str(getattr(document, "party_id", None) or getattr(document, "supplier_id", None) or ""),
        currency=effective_currency,
        company_currency=_snapshot_company_currency(company),
        items=_snapshot_item_contexts(subtotal, category_subtotals, rules),
        tax_rules=rules,
        rounding_policy=fiscal_rounding_policy(effective_currency),
        references=AccountingReferences(country=company_country(company)),
    )


def _snapshot_document_type(document: Any | None, document_type: str) -> str:
    """Normaliza el tipo documental persistido."""
    return str(getattr(document, "document_type", None) or document_type or "sales_invoice")


def _snapshot_direction(document: Any | None, document_type: str) -> str:
    """Resuelve purchase/sales para el contexto del snapshot."""
    if document is not None and document_type == "payment_entry":
        payment_type = str(getattr(document, "payment_type", None) or "").lower()
        party_type = str(getattr(document, "party_type", None) or "").lower()
        if payment_type == "receive" or party_type == "customer":
            return "sales"
        return "purchase"
    return "purchase" if str(document_type).startswith("purchase") else "sales"


def _snapshot_event(document_type: str, direction: str) -> str:
    """Mapea el tipo documental al evento de reconocimiento fiscal."""
    events = {
        "sales_invoice": "sales_invoice_confirmed",
        "sales_credit_note": "sales_credit_note_confirmed",
        "sales_debit_note": "sales_invoice_confirmed",
        "purchase_invoice": "purchase_invoice_confirmed",
        "purchase_credit_note": "purchase_credit_note_confirmed",
        "purchase_debit_note": "purchase_invoice_confirmed",
        "purchase_receipt": "purchase_receipt_confirmed",
        "delivery_note": "delivery_note_confirmed",
    }
    if document_type in {"payment_entry", "collection_entry"}:
        return "collection_confirmed" if direction == "sales" else "payment_confirmed"
    return events.get(document_type, "purchase_invoice_confirmed" if direction == "purchase" else "sales_invoice_confirmed")


def _snapshot_party_type(document: Any | None, direction: str) -> str:
    """Resuelve el tipo de tercero del contexto."""
    explicit = str(getattr(document, "party_type", None) or "").lower() if document is not None else ""
    if explicit in {"supplier", "customer"}:
        return explicit
    return "supplier" if direction == "purchase" else "customer"


def _snapshot_posting_date() -> Any:
    """Fecha de contexto cuando el documento no expone posting_date."""
    from datetime import date

    return date.today()


def _snapshot_company_currency(company: str) -> str:
    """Moneda de compañía para el contexto del snapshot."""
    from cacao_accounting.fiscal_resolution_service import company_currency

    return company_currency(company) or ""


def _snapshot_subtotal(
    server_subtotal: Decimal | None,
    summary_payload: dict[str, Any],
    lines_payload: list[dict[str, Any]],
) -> Decimal:
    """Resuelve el subtotal server-side sin depender del total del cliente."""
    if server_subtotal is not None:
        return _to_decimal(server_subtotal)
    bases = [base for line in lines_payload if (base := _decimal_or_none(line.get("base_amount"))) is not None and base > 0]
    if bases:
        return max(bases)
    summary_subtotal = _decimal_or_none(summary_payload.get("subtotal"))
    return summary_subtotal if summary_subtotal is not None else Decimal("0")


def _snapshot_item_contexts(
    subtotal: Decimal,
    category_subtotals: Mapping[str, Decimal] | None,
    rules: list[Any],
) -> list[Any]:
    """Sintetiza las líneas de contexto que reproducen las bases del snapshot."""
    from cacao_accounting.accounting_engine.common.context import ItemContext

    items: list[ItemContext] = []
    restricted_categories = {tuple(sorted(rule.allowed_item_categories)) for rule in rules if rule.allowed_item_categories}
    fallback_category = next(iter(restricted_categories))[0] if len(restricted_categories) == 1 else None
    fallback_enabled = not category_subtotals
    remaining = subtotal
    for index, (category, value) in enumerate((category_subtotals or {}).items(), start=1):
        amount = _to_decimal(value)
        if amount == 0:
            continue
        items.append(
            ItemContext(
                line_id=f"SNAPSHOT-CAT-{index:03}",
                item_id=f"CATEGORY-{category}",
                description=f"Subtotal categoría {category}",
                quantity=Decimal("1"),
                unit_price=amount,
                gross_amount=amount,
                net_amount=amount,
                item_category=str(category),
            )
        )
        remaining -= amount
    if not items or remaining != 0:
        amount = remaining if items else subtotal
        items.append(
            ItemContext(
                line_id="SNAPSHOT-BASE",
                item_id="SNAPSHOT-BASE",
                description="Base fiscal del documento",
                quantity=Decimal("1"),
                unit_price=amount,
                gross_amount=amount,
                net_amount=amount,
                item_category=fallback_category if fallback_enabled else None,
            )
        )
    return items


def _is_manual_payload(line_payload: dict[str, Any]) -> bool:
    """Identifica una línea manual del payload fiscal."""
    rule_id = _document_tax_line_rule_id(line_payload)
    return bool(line_payload.get("manual")) or str(rule_id or "").startswith("MANUAL-")


def _fiscal_result_line_payloads(result: Any, submitted_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convierte las líneas canónicas del motor al payload persistible."""
    submitted = {str(_document_tax_line_rule_id(line) or ""): line for line in submitted_lines}
    payloads: list[dict[str, Any]] = []
    for line in result.tax_lines:
        original = submitted.get(str(line.source_rule_id), {})
        payloads.append(
            {
                "source_rule_id": line.source_rule_id,
                "concept": line.concept,
                "type": line.type,
                "calculation_method": line.calculation_method,
                "base_amount": str(line.base_amount),
                "rate": str(line.rate),
                "amount": str(line.amount),
                "accounting_treatment": line.accounting_treatment,
                "affects_inventory": bool(line.affects_inventory),
                "affects_document_total": bool(line.affects_document_total),
                "affects_settlement": bool(line.affects_settlement),
                "included_in_price": bool(line.included_in_price),
                "participates_in_next_base": bool(line.participates_in_next_base),
                "allocation_method": line.allocation_method,
                "account_id": original.get("account_id") or line.account_id,
                "notes": original.get("notes") or "",
                "manual": _is_manual_payload(original) or str(line.source_rule_id).startswith("MANUAL-"),
                "metadata": original.get("metadata"),
            }
        )
    return payloads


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
                affects_settlement=line.affects_settlement,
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
) -> DocumentTaxLine:
    """Persist a fiscal line already calculated by the canonical engine."""
    accounting_treatment = _document_tax_line_accounting_treatment(line_payload)
    base_amount = _decimal_or_none(line_payload.get("base_amount"))
    rate = _decimal_or_none(line_payload.get("rate"))
    amount = _decimal_or_none(line_payload.get("amount"))
    if base_amount is None or rate is None or amount is None:
        raise ValueError(_("La línea fiscal del motor debe contener base, tasa e importe."))
    if not base_amount.is_finite() or not rate.is_finite() or not amount.is_finite():
        raise ValueError(_("La línea fiscal del motor debe contener importes finitos."))
    if base_amount < 0 or amount < 0:
        raise ValueError(_("La línea fiscal del motor no puede tener importes negativos."))
    # Contrato de las columnas: base y tasa Numeric(20, 9), importe Numeric(24, 8).
    base_amount = quantize_scale(base_amount, 9)
    rate = quantize_scale(rate, 9)
    amount = quantize_scale(amount, 8)
    return DocumentTaxLine(
        document_tax_summary_id=summary_id,
        line_index=index,
        rule_id=_document_tax_line_rule_id(line_payload),
        concept=_document_tax_line_concept(index, line_payload),
        tax_type=_document_tax_line_tax_type(line_payload),
        calculation_method=_document_tax_line_calculation_method(line_payload),
        base_amount=base_amount,
        rate=rate,
        amount=amount,
        accounting_treatment=accounting_treatment,
        account_id=_validated_tax_account_id(company, line_payload.get("account_id")),
        affects_inventory=(
            bool(line_payload["affects_inventory"])
            if "affects_inventory" in line_payload
            else affects_inventory_from_treatment(accounting_treatment)
        ),
        affects_document_total=bool(line_payload.get("affects_document_total", True)),
        affects_settlement=bool(line_payload.get("affects_settlement")),
        included_in_price=bool(line_payload.get("included_in_price")),
        notes=str(line_payload.get("notes") or ""),
        allocation_method=_clean_optional_id(line_payload.get("allocation_method")),
        metadata_json=_document_tax_line_metadata_json(line_payload),
        rule_snapshot_json=_document_tax_line_snapshot_json(company=company, line_payload=line_payload),
        source_payload_json=json.dumps(line_payload, ensure_ascii=False),
    )


def _persist_document_tax_lines(
    *,
    company: str,
    summary_id: str,
    lines_payload: list[dict[str, Any]],
) -> None:
    """Persist canonical lines without recalculating bases or amounts."""
    _reject_duplicate_tax_line_ids(lines_payload)
    for index, line_payload in enumerate(lines_payload, start=1):
        database.session.add(
            _build_document_tax_line(
                company=company,
                summary_id=summary_id,
                index=index,
                line_payload=line_payload,
            )
        )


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
        base_amount=_to_decimal(row.base_amount),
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
        affects_settlement=bool(row.affects_settlement or snapshot.get("affects_settlement")),
        included_in_price=bool(row.included_in_price),
        allocation_method=row.allocation_method,
        account_id=row.account_id,
        merge_strategy="append",
    )


def _document_tax_line_rule_id(line_payload: dict[str, Any]) -> str | None:
    """Respeta la longitud de `DocumentTaxLine.rule_id` (String(26)) en PostgreSQL."""
    rule_id = str(line_payload.get("source_rule_id") or line_payload.get("rule_id") or "").strip()
    return rule_id[:26] or None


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


def _validated_tax_calculation_method(value: Any) -> str:
    """Return an implemented tax method or reject a method without semantics."""
    method = str(value or "manual")
    if method not in SUPPORTED_TAX_CALCULATION_METHODS:
        raise ValueError(_("El método de cálculo fiscal no está soportado: %(method)s.") % {"method": method})
    return method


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
        "affects_settlement": bool(tax_rule.affects_settlement),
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
        "affects_settlement": bool(line_payload.get("affects_settlement")),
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
