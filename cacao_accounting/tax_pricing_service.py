# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de impuestos, cargos y precios para documentos operativos."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import case, select

from cacao_accounting.database import ItemPrice, database


from cacao_accounting.i18n import _
from cacao_accounting.numbers import MAX_CURRENCY_DECIMALS, coerce_decimal


class TaxPricingError(ValueError):
    """Error controlado de impuestos, cargos o precios."""


@dataclass(frozen=True)
class TaxLineResult:
    """Resultado calculado para una linea de impuesto o cargo."""

    tax_id: str
    name: str
    account_id: str | None
    amount: Decimal
    behavior: str
    is_inclusive: bool
    is_charge: bool
    is_capitalizable: bool


@dataclass(frozen=True)
class TaxCalculationResult:
    """Resultado completo de impuestos de un documento."""

    lines: list[TaxLineResult]
    additive_total: Decimal
    deductive_total: Decimal
    inclusive_total: Decimal
    payable_delta: Decimal


def validate_tax_template_applicability(template_type: str, tax_applies_to: str) -> None:
    """Reject tax/template combinations outside the supported business flows."""
    allowed_applicability = {
        "buying": {"purchase", "both"},
        "selling": {"sales", "both"},
    }
    if tax_applies_to not in allowed_applicability.get(template_type, set()):
        raise TaxPricingError(_("El impuesto no es aplicable al tipo de plantilla."))


def calculate_taxes(document: Any, template_id: str) -> TaxCalculationResult:
    """Adapta la plantilla al contrato canónico de FiscalEngine.

    Se conserva la interfaz para consumidores existentes, pero no contiene
    fórmulas ni selección fiscal propia: resuelve la plantilla a reglas y
    delega el cálculo en el motor único.
    """
    from cacao_accounting.fiscal_resolution_service import (
        FiscalResolutionError,
        calculate_document_fiscal_result,
    )

    from cacao_accounting.database import TaxTemplate, database

    items = list(getattr(document, "_tax_items", None) or [])
    template = database.session.get(TaxTemplate, template_id)
    applies_to = None
    if template is not None:
        applies_to = {"buying": "purchase", "selling": "sales"}.get(template.template_type, "both")
    try:
        result = calculate_document_fiscal_result(
            document,
            items,
            company=getattr(document, "company", None),
            applies_to=applies_to,
            template_id=template_id,
            include_snapshot=False,
            rounding_policy={"precision": 8},
        )
    except FiscalResolutionError as exc:
        raise TaxPricingError(str(exc)) from exc
    if result.errors:
        raise TaxPricingError("; ".join(result.errors))
    return tax_calculation_result_from_fiscal(result)


def tax_calculation_result_from_fiscal(result: Any) -> TaxCalculationResult:
    """Adapta un ``FiscalResult`` al contrato histórico de consumo."""
    lines: list[TaxLineResult] = []
    additive_total = Decimal("0")
    deductive_total = Decimal("0")
    inclusive_total = Decimal("0")
    for line in result.tax_lines:
        is_inclusive = bool(line.included_in_price)
        is_deductive = line.type in {"withholding", "deduction"}
        if is_inclusive:
            inclusive_total += line.amount
        elif is_deductive:
            deductive_total += line.amount
        else:
            additive_total += line.amount
        lines.append(
            TaxLineResult(
                tax_id=line.source_rule_id,
                name=line.concept,
                account_id=line.account_id,
                amount=line.amount,
                behavior="deductive" if is_deductive else "additive",
                is_inclusive=is_inclusive,
                is_charge=line.type == "charge",
                is_capitalizable=bool(line.affects_inventory or line.accounting_treatment == "capitalizable_inventory_cost"),
            )
        )
    return TaxCalculationResult(
        lines=lines,
        additive_total=additive_total,
        deductive_total=deductive_total,
        inclusive_total=inclusive_total,
        payable_delta=additive_total - deductive_total,
    )


def resolve_item_price_record(
    item_code: str,
    price_list_id: str,
    qty: Decimal,
    uom: str | None,
    posting_date: date,
) -> ItemPrice | None:
    """Return the effective item price using quantity, date and UOM specificity."""
    query = (
        select(ItemPrice)
        .filter_by(item_code=item_code, price_list_id=price_list_id)
        .where((ItemPrice.valid_from.is_(None)) | (ItemPrice.valid_from <= posting_date))
        .where((ItemPrice.valid_upto.is_(None)) | (ItemPrice.valid_upto >= posting_date))
        .where((ItemPrice.min_qty.is_(None)) | (ItemPrice.min_qty <= qty))
        .order_by(
            case((ItemPrice.uom == uom, 0), else_=1),
            ItemPrice.min_qty.desc().nullslast(),
            ItemPrice.valid_from.desc().nullslast(),
        )
    )
    if uom:
        query = query.where((ItemPrice.uom.is_(None)) | (ItemPrice.uom == uom))
    candidates = [price for price in database.session.execute(query).scalars().all() if _is_valid_item_price(price)]
    if not candidates:
        return None
    return min(candidates, key=lambda price: _item_price_sort_key(price, uom))


def _is_valid_item_price(price: ItemPrice) -> bool:
    """Valida que el precio almacenado sea utilizable por el resolutor."""
    try:
        coerce_decimal(price.price, "precio", non_negative=True, max_fractional_digits=MAX_CURRENCY_DECIMALS)
    except ValueError:
        return False
    return True


def _item_price_sort_key(price: ItemPrice, requested_uom: str | None = None) -> tuple:
    """Orden determinista para empates de criterios efectivos.

    La UOM específica solicitada siempre prevalece sobre una tarifa genérica,
    igual que en el ``ORDER BY`` SQL. Sin este primer criterio el ``min`` de
    Python podía elegir la tarifa genérica aunque existiera una exacta.
    """
    uom_missing = not (requested_uom and price.uom == requested_uom)
    min_qty_missing = price.min_qty is None
    min_qty = -Decimal(str(price.min_qty or 0))
    valid_from_missing = price.valid_from is None
    valid_from = -(price.valid_from.toordinal() if price.valid_from else 0)
    return (uom_missing, min_qty_missing, min_qty, valid_from_missing, valid_from, str(price.id or ""))
