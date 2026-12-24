# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Fiscal Engine implementation."""

from __future__ import annotations
from decimal import Decimal
from heapq import heappop, heappush
from typing import Any, Dict, Optional

from cacao_accounting.accounting_engine.common.context import (
    AuditStep,
    CalculationContext,
    FiscalLine,
    FiscalResult,
    ItemContext,
    TaxRuleContext,
)
from cacao_accounting.accounting_engine.common.rounding import RoundingManager
from cacao_accounting.accounting_engine.common.fiscal import (
    affects_inventory_from_treatment,
    calculate_accumulated_tax_base,
    find_duplicate_rule_id,
)
from cacao_accounting.i18n import _


def _restricted_rule_errors(rules: list[TaxRuleContext]) -> list[str]:
    """Rechaza configuraciones restringidas por categoría que fragmentarían la base.

    El pool de conceptos del motor es por documento; una regla con categorías
    permitidas solo puede calcularse sobre el subconjunto de líneas que
    coinciden. Por eso no puede descomponer impuestos incluidos, participar en
    la base siguiente ni calcular sobre conceptos acumulados (#1353).
    """
    errors: list[str] = []
    for rule in rules:
        if not rule.allowed_item_categories:
            continue
        if rule.included_in_price or rule.participates_in_next_base:
            errors.append(
                _(
                    "La regla fiscal '%(rule)s' con categorías de artículo permitidas no puede "
                    "participar en la base siguiente ni descomponer impuestos incluidos."
                )
                % {"rule": rule.name}
            )
            continue
        if rule.base_mode != "goods" or rule.include_concepts:
            errors.append(
                _(
                    "La regla fiscal '%(rule)s' con categorías de artículo permitidas debe calcular "
                    "su base sobre la mercadería de las líneas que coinciden."
                )
                % {"rule": rule.name}
            )
    return errors


def _allowed_categories(rule: TaxRuleContext) -> set[str]:
    """Normaliza las categorías permitidas de una regla restringida."""
    return {str(category) for category in rule.allowed_item_categories if str(category)}


def _matching_item_ids(rule: TaxRuleContext, items: list[ItemContext]) -> list[str]:
    """Devuelve las líneas a las que aplica la regla, sin categoría no coincide."""
    if not rule.allowed_item_categories:
        return [item.line_id for item in items]
    allowed = _allowed_categories(rule)
    return [item.line_id for item in items if item.item_category and str(item.item_category) in allowed]


def _restricted_goods_total(rule: TaxRuleContext, items: list[ItemContext], goods_total: Decimal) -> Decimal:
    """Calcula la base de mercadería restringida al subconjunto que coincide."""
    if not rule.allowed_item_categories:
        return goods_total
    allowed = _allowed_categories(rule)
    matching = (item for item in items if item.item_category and str(item.item_category) in allowed)
    return sum((item.net_amount for item in matching), Decimal("0"))


def _normalized_country(value: Any) -> str | None:
    """Normaliza un código de país para comparar reglas fiscales."""
    normalized = str(value or "").strip().upper()
    return normalized or None


def _rule_matches_country(rule: Any, country: str | None) -> bool:
    """Una regla sin país aplica siempre; una con país exige coincidencia."""
    rule_country = _normalized_country(getattr(rule, "country", None))
    if rule_country is None:
        return True
    return country is not None and rule_country == country


_LEVEL_RANK = {"item": 4, "party": 3, "transaction": 2, "company": 1}


def _rule_priority(rule: TaxRuleContext) -> tuple[int, int]:
    """Ordena por especificidad: compañía y nivel documental.

    Una regla propia de la compañía es más específica que una global. Dentro
    del mismo alcance, ``item`` > ``party`` > ``transaction`` > ``company``,
    conforme a la jerarquía documentada del motor fiscal.
    """
    own_company = 1 if getattr(rule, "company", None) else 0
    level = str(getattr(rule, "level", "") or "transaction").strip().lower()
    return own_company, _LEVEL_RANK.get(level, 0)


def _rule_scope_key(rule: TaxRuleContext) -> tuple[Any, ...]:
    """Identifica reglas equivalentes por concepto y ámbito fiscal aplicable.

    El tipo fiscal, evento, país y restricciones de categoría forman parte del
    ámbito: dos reglas independientes que solo comparten un concepto genérico
    no deben descartarse entre sí.
    """
    return (
        str(getattr(rule, "concept", "") or "").strip().casefold(),
        str(getattr(rule, "tax_type", "") or "").strip().casefold(),
        str(getattr(rule, "recognition_event", "") or "").strip().casefold(),
        _normalized_country(getattr(rule, "country", None)),
        tuple(sorted(str(category) for category in getattr(rule, "allowed_item_categories", []) or [])),
    )


def _rule_sort_key(rule: TaxRuleContext) -> tuple[int, int, int, str]:
    """Clave ascendente donde la primera regla es la de mayor prioridad."""
    own_company, level_rank = _rule_priority(rule)
    return (-own_company, -level_rank, int(getattr(rule, "order", 0) or 0), str(rule.rule_id))


def _is_manual_rule(rule: TaxRuleContext) -> bool:
    """Identifica líneas manuales explícitas que no participan de la precedencia."""
    return bool(getattr(rule, "is_manual", False)) or str(rule.rule_id).startswith("MANUAL-")


def resolve_tax_rules(rules: list[TaxRuleContext]) -> list[TaxRuleContext]:
    """Resuelve precedencia y acumulación antes de calcular impuestos.

    ``override`` y ``exclude`` conservan únicamente la regla más específica de
    cada ámbito; ``append`` mantiene todas las reglas del ámbito; y una regla
    ``replace_group`` de máxima prioridad descarta las de menor prioridad. Las
    líneas manuales del documento son evidencia explícita y siempre se
    conservan, una por línea capturada (#2811).
    """
    if not rules:
        return []
    ordered = sorted(rules, key=_rule_sort_key)
    manual_rules = [rule for rule in ordered if _is_manual_rule(rule)]
    configured = [rule for rule in ordered if not _is_manual_rule(rule)]
    if configured:
        top_priority = _rule_priority(configured[0])
        top_rules = [rule for rule in configured if _rule_priority(rule) == top_priority]
        if any(str(getattr(rule, "merge_strategy", "override")).lower() == "replace_group" for rule in top_rules):
            configured = top_rules

    grouped: dict[tuple[Any, ...], list[TaxRuleContext]] = {}
    for rule in configured:
        grouped.setdefault(_rule_scope_key(rule), []).append(rule)

    survivors: list[TaxRuleContext] = list(manual_rules)
    for group in grouped.values():
        top = group[0]
        strategy = str(getattr(top, "merge_strategy", "override")).lower()
        if strategy == "append":
            survivors.extend(group)
        else:
            survivors.append(top)
    return sorted(survivors, key=lambda rule: (int(getattr(rule, "order", 0) or 0), str(rule.rule_id)))


class FiscalEngine:
    """Deterministic fiscal calculation engine."""

    def calculate(self, context: CalculationContext) -> FiscalResult:
        """Calculate taxes based on the provided context."""
        tax_lines: list[FiscalLine] = []
        audit_trail: list[AuditStep] = []
        rounding_manager = RoundingManager(context.rounding_policy)
        warnings: list[str] = []
        errors: list[str] = []

        transaction_country = _normalized_country(getattr(context.references, "country", None))
        tax_rules = [rule for rule in context.tax_rules if _rule_matches_country(rule, transaction_country)]
        duplicate_rule_id = find_duplicate_rule_id(rule.rule_id for rule in tax_rules)
        if duplicate_rule_id is not None:
            return FiscalResult(
                errors=[_("Las líneas fiscales no pueden repetir el identificador '%(rule)s'.") % {"rule": duplicate_rule_id}]
            )
        tax_rules = resolve_tax_rules(tax_rules)

        restricted_errors = _restricted_rule_errors(tax_rules)
        if restricted_errors:
            return FiscalResult(errors=restricted_errors)

        sorted_rules = self._order_rules(tax_rules)
        if sorted_rules is None:
            return FiscalResult(errors=["Circular dependency detected in tax rules."])

        # Basic goods total
        goods_total = sum((item.net_amount for item in context.items), Decimal("0"))
        try:
            sequential_included = self._sequential_included_amounts(sorted_rules, goods_total)
            template_net_bases = self._template_net_document_bases(sorted_rules, goods_total)
        except ValueError as exc:
            return FiscalResult(errors=[str(exc)])

        # Concept amounts for cascading
        concept_amounts: Dict[str, Decimal] = {"goods": goods_total}
        included_bases: dict[tuple[Any, ...], Decimal] = {}

        step_counter = 1

        for rule in sorted_rules:
            try:
                rule_goods_total = _restricted_goods_total(rule, context.items, goods_total)
                base_amount = self._calculate_base(
                    rule,
                    concept_amounts,
                    rule_goods_total,
                    template_net_bases=template_net_bases,
                )
                if rule.included_in_price:
                    base_key = self._included_base_key(rule)
                    base_amount = included_bases.setdefault(base_key, base_amount)
                amount = self._calculate_amount(rule, base_amount, sorted_rules, sequential_included)

                # Use rounding manager
                amount = rounding_manager.round(amount, context_key="fiscal")

                line = self._build_fiscal_line(
                    rule,
                    concept_amounts,
                    goods_total,
                    base_amount,
                    amount,
                    step_counter,
                    context,
                    applies_to_items=_matching_item_ids(rule, context.items),
                )
                tax_lines.append(line)

                formula = self._get_formula(rule, base_amount)
                audit_trail.append(
                    AuditStep(
                        step=step_counter,
                        concept=rule.concept,
                        formula=formula,
                        base_amount=base_amount,
                        rate=rule.rate,
                        result=amount,
                        reason=f"{rule.concept} calculated using {rule.calculation_method} on {rule.base_mode} base.",
                    )
                )

                step_counter += 1
            except (ArithmeticError, ValueError) as exc:
                errors.append(f"Error calculating rule {rule.name}: {str(exc)}")

        return self._consolidate_fiscal_result(tax_lines, goods_total, audit_trail, warnings, errors)

    def _build_fiscal_line(
        self,
        rule: TaxRuleContext,
        concept_amounts: Dict[str, Decimal],
        goods_total: Decimal,
        base_amount: Decimal,
        amount: Decimal,
        step_counter: int,
        context: CalculationContext,
        applies_to_items: list[str] | None = None,
    ) -> FiscalLine:
        """Construyo la línea fiscal y sincronizo los conceptos acumulados."""
        if not (base_amount.is_finite() and amount.is_finite() and rule.rate.is_finite()):
            raise ValueError(_("La regla fiscal %(rule)s produjo valores no finitos.") % {"rule": rule.name})
        # Update concept amounts for next rules
        if rule.included_in_price:
            # ``goods`` represents the net merchandise amount once an
            # included tax has been decomposed.  Keep the accumulated
            # concept in sync so later rules cannot count that tax twice.
            concept_amounts["goods"] = concept_amounts.get("goods", goods_total) - amount
        if rule.participates_in_next_base:
            if rule.concept not in concept_amounts:
                concept_amounts[rule.concept] = Decimal("0")
            concept_amounts[rule.concept] += amount

        return FiscalLine(
            line_id=f"TAX-{step_counter:03}",
            concept=rule.concept,
            type=rule.tax_type,
            rate=rule.rate,
            calculation_method=rule.calculation_method,
            base_amount=base_amount,
            amount=amount,
            recognition_event=rule.recognition_event,
            accounting_treatment=rule.accounting_treatment,
            affects_inventory=bool(rule.affects_inventory) or affects_inventory_from_treatment(rule.accounting_treatment),
            affects_document_total=rule.affects_document_total,
            affects_settlement=bool(rule.affects_settlement),
            included_in_price=rule.included_in_price,
            source_rule_id=rule.rule_id,
            applies_to_items=(
                list(applies_to_items) if applies_to_items is not None else [item.line_id for item in context.items]
            ),
            depends_on=rule.include_concepts,
            participates_in_next_base=rule.participates_in_next_base,
            allocation_method=rule.allocation_method,
            account_id=rule.account_id,
        )

    def _consolidate_fiscal_result(
        self,
        tax_lines: list[FiscalLine],
        goods_total: Decimal,
        audit_trail: list[AuditStep],
        warnings: list[str],
        errors: list[str],
    ) -> FiscalResult:
        """Consolidate totals from the calculated fiscal lines."""
        # Consolidate totals
        doc_tax_total = sum(
            (
                -line_item.amount if line_item.type == "deduction" else line_item.amount
                for line_item in tax_lines
                if line_item.affects_document_total and line_item.type != "withholding"
            ),
            Decimal("0"),
        )
        capitalizable_total = sum(
            (line_item.amount for line_item in tax_lines if line_item.affects_inventory),
            Decimal("0"),
        )
        separate_tax_total = sum(
            (
                line_item.amount
                for line_item in tax_lines
                if line_item.accounting_treatment == "separate_tax_account" and not line_item.affects_inventory
            ),
            Decimal("0"),
        )
        withholding_total = sum((line_item.amount for line_item in tax_lines if line_item.type == "withholding"), Decimal("0"))
        net_goods_total = goods_total - sum(
            (line_item.amount for line_item in tax_lines if line_item.included_in_price),
            Decimal("0"),
        )

        return FiscalResult(
            net_goods_total=net_goods_total,
            document_tax_total=doc_tax_total,
            capitalizable_tax_total=capitalizable_total,
            separate_tax_total=separate_tax_total,
            withholding_total=withholding_total,
            tax_lines=tax_lines,
            audit_trail=audit_trail,
            warnings=warnings,
            errors=errors,
        )

    def _order_rules(self, rules: list[TaxRuleContext]) -> list[TaxRuleContext] | None:
        """Return rules ordered by dependency graph and configured order."""
        if not rules:
            return []
        concept_to_rule_ids = self._dependency_map(rules)
        indegree = {rule.rule_id: len(concept_to_rule_ids[rule.rule_id]) for rule in rules}
        reverse_graph: dict[str, list[str]] = {rule.rule_id: [] for rule in rules}
        rule_map = {rule.rule_id: rule for rule in rules}
        for rule_id, dependencies in concept_to_rule_ids.items():
            for dependency in dependencies:
                reverse_graph.setdefault(dependency, []).append(rule_id)
        queue: list[tuple[int, str, str]] = []
        for rule in rules:
            if indegree[rule.rule_id] == 0:
                heappush(queue, (rule.order, rule.concept, rule.rule_id))
        ordered: list[TaxRuleContext] = []
        while queue:
            _, _, rule_id = heappop(queue)
            ordered.append(rule_map[rule_id])
            for dependent_id in reverse_graph.get(rule_id, []):
                indegree[dependent_id] -= 1
                if indegree[dependent_id] == 0:
                    dependent = rule_map[dependent_id]
                    heappush(queue, (dependent.order, dependent.concept, dependent_id))
        if len(ordered) != len(rules):
            return None
        return ordered

    def _dependency_map(self, rules: list[TaxRuleContext]) -> Dict[str, set[str]]:
        """Map each rule id to the ids of the rules it depends on."""
        return {
            rule.rule_id: {
                candidate.rule_id
                for candidate in rules
                if candidate.concept in set(rule.include_concepts + rule.exclude_concepts)
                and candidate.rule_id != rule.rule_id
            }
            for rule in rules
        }

    def _template_net_document_bases(
        self, rules: list[TaxRuleContext], displayed_total: Decimal
    ) -> dict[tuple[Any, ...], Decimal]:
        """Calcula la base neta de grupos inclusivos net_document/net_line.

        La base neta se prepara antes de recorrer reglas para que un cargo
        aditivo use el mismo neto aunque la fila inclusiva aparezca después.
        """
        groups: dict[tuple[Any, ...], list[TaxRuleContext]] = {}
        for rule in rules:
            if (
                rule.included_in_price
                and rule.base_mode == "goods"
                and rule.template_calculation_base in {"net_document", "net_line"}
            ):
                groups.setdefault(self._included_base_key(rule), []).append(rule)
        bases: dict[tuple[Any, ...], Decimal] = {}
        for key, group in groups.items():
            rates = sum(
                (candidate.rate for candidate in group if candidate.calculation_method == "percentage"),
                Decimal("0"),
            )
            fixed = sum(
                (candidate.amount for candidate in group if candidate.calculation_method in {"fixed", "manual"}),
                Decimal("0"),
            )
            net = (displayed_total - fixed) / (Decimal("1") + rates / Decimal("100"))
            if not net.is_finite() or net < 0:
                raise ValueError(_("La tasa inclusiva configurada produce una base nula o negativa."))
            bases[key] = net
        return bases

    def _calculate_base(
        self,
        rule: TaxRuleContext,
        concept_amounts: Dict[str, Decimal],
        goods_total: Decimal,
        *,
        template_net_bases: Optional[dict[tuple[Any, ...], Decimal]] = None,
    ) -> Decimal:
        if rule.base_mode == "manual":
            return rule.base_amount
        if rule.allowed_item_categories:
            return goods_total
        if (
            not rule.included_in_price
            and rule.template_calculation_base in {"net_document", "net_line"}
            and template_net_bases
        ):
            net_base = template_net_bases.get(self._included_base_key(rule))
            if net_base is not None:
                return net_base
        if rule.base_mode == "goods":
            return concept_amounts.get("goods", goods_total)
        if rule.base_mode == "accumulated":
            return calculate_accumulated_tax_base(
                goods_total,
                concept_amounts,
                rule.include_concepts,
                rule.exclude_concepts,
            )
        return goods_total

    @staticmethod
    def _included_base_key(rule: TaxRuleContext) -> tuple[Any, ...]:
        """Identify included rules that decompose the same configured base."""
        return (
            rule.base_mode,
            tuple(rule.include_concepts),
            tuple(rule.exclude_concepts),
            tuple(rule.allowed_item_categories),
        )

    def _sequential_included_amounts(self, rules: list[TaxRuleContext], displayed_total: Decimal) -> dict[str, Decimal]:
        """Descompone impuestos inclusivos de base ``previous_total`` en orden inverso.

        Reproduce la semántica de las plantillas heredadas sin un calculador
        paralelo: el total mostrado se reduce de atrás hacia adelante y el
        importe de cada fila queda asociado a su ``rule_id``.
        """
        included = [rule for rule in rules if rule.included_in_price and rule.template_calculation_base == "previous_total"]
        remaining = displayed_total
        amounts: dict[str, Decimal] = {}
        for rule in reversed(included):
            if rule.calculation_method in {"fixed", "manual"}:
                amount = rule.amount
                remaining -= amount
            elif rule.calculation_method == "percentage":
                factor = Decimal("1") + rule.rate / Decimal("100")
                if factor <= 0:
                    raise ValueError(_("La tasa inclusiva configurada produce una base nula o negativa."))
                previous_total = remaining / factor
                amount = previous_total * rule.rate / Decimal("100")
                remaining = previous_total
            else:
                raise ValueError(
                    _("El método de cálculo fiscal no está soportado: %(method)s.") % {"method": rule.calculation_method}
                )
            amounts[rule.rule_id] = amount
        return amounts

    def _calculate_amount(
        self,
        rule: TaxRuleContext,
        base_amount: Decimal,
        all_rules: Optional[list[TaxRuleContext]] = None,
        sequential_included: Optional[dict[str, Decimal]] = None,
    ) -> Decimal:
        if sequential_included and rule.rule_id in sequential_included:
            return sequential_included[rule.rule_id]
        if rule.calculation_method == "percentage":
            if rule.included_in_price:
                # Tax Decomposition for multiple included taxes
                # Total = Net * (1 + sum(rates_included)) + fixed_included
                # Tax_i = Net * rate_i
                # Tax_i = ((Total - fixed_included) / (1 + sum(rates_included))) * rate_i
                included_rules = self._included_rules_with_same_base(rule, all_rules or [])
                sum_included_rates = sum(
                    (candidate.rate for candidate in included_rules if candidate.calculation_method == "percentage"),
                    Decimal("0"),
                )
                fixed_included = sum(
                    (candidate.amount for candidate in included_rules if candidate.calculation_method in {"fixed", "manual"}),
                    Decimal("0"),
                )
                if not all_rules:  # Fallback for single rule
                    sum_included_rates = rule.rate
                    fixed_included = Decimal("0")

                net_amount = (base_amount - fixed_included) / (Decimal("1") + (sum_included_rates / Decimal("100")))
                return net_amount * rule.rate / Decimal("100")
            return base_amount * rule.rate / Decimal("100")
        if rule.calculation_method == "fixed":
            return rule.amount
        if rule.calculation_method == "manual":
            return rule.amount
        raise ValueError(_("El método de cálculo fiscal no está soportado: %(method)s.") % {"method": rule.calculation_method})

    @staticmethod
    def _included_rules_with_same_base(rule: TaxRuleContext, rules: list[TaxRuleContext]) -> list[TaxRuleContext]:
        """Return included taxes calculated from the same unmodified base.

        The configured sequence determines processing order, not the tax base.
        Using it as a grouping key makes two included rates with different
        sequences extract themselves independently.  The base definition is
        the combination of ``base_mode`` and its included/excluded concepts.
        """
        return [
            candidate
            for candidate in rules
            if candidate.included_in_price
            and candidate.base_mode == rule.base_mode
            and candidate.include_concepts == rule.include_concepts
            and candidate.exclude_concepts == rule.exclude_concepts
        ]

    def _get_formula(self, rule: TaxRuleContext, base_amount: Decimal) -> str:
        if rule.calculation_method == "percentage":
            return f"{base_amount} * {rule.rate}%"
        if rule.calculation_method == "fixed":
            return f"{rule.amount} (fixed)"
        return "manual"
