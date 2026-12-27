# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Alta y edición de catálogos fiscales y contables administrativos."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cacao_accounting.audit_trail_service import log_create, log_update
from cacao_accounting.contabilidad.ledger_mapping_service import (
    create_ledger_mapping_rule as _create_ledger_mapping_rule,
    deactivate_ledger_mapping_rule as _deactivate_ledger_mapping_rule,
)
from cacao_accounting.database import (
    Accounts,
    Currency,
    Entity,
    LedgerMappingRule,
    TAX_TYPES,
    Tax,
    TaxTemplate,
    TaxTemplateItem,
    database,
)
from cacao_accounting.i18n import _
from cacao_accounting.master_data_authorization import require_master_action
from cacao_accounting.numbers import MAX_CURRENCY_DECIMALS, coerce_decimal
from cacao_accounting.tax_pricing_service import TaxPricingError, validate_tax_template_applicability
from cacao_accounting.tax_rule_service import (
    create_tax_rule as _create_tax_rule,
    deactivate_tax_rule as _deactivate_tax_rule,
    update_tax_rule as _update_tax_rule,
)


def _snapshot(document: Any) -> dict[str, Any]:
    """Captura las columnas persistentes de un registro para auditoría."""
    return {column.name: getattr(document, column.name) for column in document.__table__.columns}


def _require_admin_master() -> None:
    """Exige un administrador con permiso de configuración del módulo admin."""
    require_master_action("admin", "configurar")


def _flag(values: Mapping[str, Any], field: str) -> bool:
    """Interpreta booleanos explícitos y la convención de checkbox del formulario."""
    value = values.get(field)
    return value if isinstance(value, bool) else value is not None


def create_tax(values: Mapping[str, Any]) -> Tax:
    """Crea un impuesto o cargo con las validaciones de la vista administrativa."""
    _require_admin_master()
    rate_raw = values.get("rate")
    decimal_text = rate_raw if rate_raw not in (None, "") else "0"
    rate = coerce_decimal(decimal_text, "rate", max_fractional_digits=MAX_CURRENCY_DECIMALS)
    if not rate.is_finite():
        raise ValueError(_("La tasa debe ser finita."))
    tax_type = values.get("tax_type") or "percentage"
    if tax_type not in TAX_TYPES:
        raise ValueError(_("El tipo de impuesto seleccionado no es válido."))
    account_id = str(values.get("account_id") or "").strip() or None
    if account_id:
        account = database.session.get(Accounts, account_id)
        if not account or not account.active:
            raise ValueError(_("La cuenta contable seleccionada no es válida."))
    tax = Tax(
        name=values.get("name") or "",
        rate=rate,
        tax_type=tax_type,
        applies_to=values.get("applies_to") or "both",
        account_id=account_id,
        is_charge=_flag(values, "is_charge"),
        is_capitalizable=_flag(values, "is_capitalizable"),
        is_active=_flag(values, "is_active"),
    )
    database.session.add(tax)
    database.session.flush()
    log_create(tax)
    return tax


def create_tax_template(values: Mapping[str, Any]) -> TaxTemplate:
    """Crea una plantilla de impuestos validando compañía y moneda activas."""
    _require_admin_master()
    company = str(values.get("company") or "").strip() or None
    currency = str(values.get("currency") or "").strip() or None
    if company:
        entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
        if not entity or not bool(getattr(entity, "enabled", False)):
            raise ValueError(_("La compañía seleccionada no es válida."))
    if currency:
        currency_ok = database.session.execute(
            database.select(Currency.id).filter_by(code=currency, active=True)
        ).scalar_one_or_none()
        if currency_ok is None:
            raise ValueError(_("La moneda seleccionada no es válida."))
    template = TaxTemplate(
        name=values.get("name") or "",
        company=company,
        template_type=values.get("template_type") or "selling",
        currency=currency,
        is_active=_flag(values, "is_active"),
    )
    database.session.add(template)
    database.session.flush()
    log_create(template)
    return template


def create_tax_template_item(template_id: str, values: Mapping[str, Any]) -> TaxTemplateItem:
    """Agrega una línea aplicable a una plantilla fiscal existente."""
    _require_admin_master()
    template = database.session.get(TaxTemplate, template_id)
    if template is None:
        raise LookupError("Tax template not found")
    try:
        sequence = int(values.get("sequence") or 10)
    except (TypeError, ValueError) as exc:
        raise ValueError(_("La secuencia debe ser un número entero.")) from exc
    tax_id = str(values.get("tax_id") or "").strip()
    tax = database.session.get(Tax, tax_id) if tax_id else None
    if not tax or not tax.is_active:
        raise ValueError(_("Selecciona un impuesto activo."))
    try:
        validate_tax_template_applicability(template.template_type, tax.applies_to)
    except TaxPricingError as exc:
        raise ValueError(str(exc)) from exc
    calculation_base = values.get("calculation_base") or "net_document"
    behavior = values.get("behavior") or "additive"
    if calculation_base not in {"net_document", "previous_total"}:
        raise ValueError(_("La base de cálculo del impuesto no es válida."))
    if behavior not in {"additive", "deductive"}:
        raise ValueError(_("El comportamiento del impuesto no es válido."))
    item = TaxTemplateItem(
        tax_template_id=template.id,
        tax_id=tax.id,
        sequence=sequence,
        calculation_base=calculation_base,
        behavior=behavior,
        is_inclusive=_flag(values, "is_inclusive"),
    )
    database.session.add(item)
    database.session.flush()
    log_create(item)
    return item


_TAX_RULE_BOOLEAN_FIELDS = (
    "affects_inventory",
    "affects_cost",
    "affects_document_total",
    "affects_settlement",
    "participates_in_next_base",
    "is_active",
)


def _tax_rule_payload(values: Mapping[str, Any]) -> dict[str, Any]:
    """Normaliza booleanos explícitos del API a la convención de checkbox."""
    payload = dict(values)
    for field in _TAX_RULE_BOOLEAN_FIELDS:
        if field in payload and isinstance(payload[field], bool):
            if payload[field]:
                payload[field] = "on"
            else:
                payload.pop(field)
    return payload


def _tax_rule_current_values(rule: Any) -> dict[str, Any]:
    """Reconstruye los valores editables actuales para una edición parcial."""
    fields = (
        "name",
        "concept",
        "company",
        "account_id",
        "currency",
        "applies_to",
        "level",
        "merge_strategy",
        "tax_type",
        "calculation_method",
        "base_mode",
        "accounting_treatment",
        "recognition_event",
        "rate",
        "amount",
        "include_concepts",
        "exclude_concepts",
        "allowed_item_categories",
        "sequence",
        "allocation_method",
        "country",
        "valid_from",
        "valid_to",
    )
    payload = {field: getattr(rule, field) for field in fields}
    for field in ("valid_from", "valid_to"):
        value = payload[field]
        payload[field] = value.isoformat() if value is not None else None
    for field in _TAX_RULE_BOOLEAN_FIELDS:
        if bool(getattr(rule, field)):
            payload[field] = "on"
    return payload


def save_tax_rule(values: Mapping[str, Any], *, rule: Any | None = None, partial: bool = False) -> Any:
    """Crea o actualiza una regla fiscal con autorización y auditoría."""
    _require_admin_master()
    before = _snapshot(rule) if rule is not None else None
    payload = _tax_rule_payload(values)
    if rule is None:
        result = _create_tax_rule(payload)
        database.session.flush()
        log_create(result)
        return result
    if partial:
        merged = _tax_rule_current_values(rule)
        merged.update(payload)
        payload = merged
    result = _update_tax_rule(rule, payload)
    database.session.flush()
    log_update(result, before=before, after=_snapshot(result))
    return result


def deactivate_tax_rule_authorized(rule: Any) -> Any:
    """Desactiva una regla fiscal conservando su evidencia y auditoría."""
    _require_admin_master()
    before = _snapshot(rule)
    _deactivate_tax_rule(rule)
    log_update(rule, before=before, after=_snapshot(rule))
    return rule


def save_ledger_mapping_rule(values: Mapping[str, Any]) -> LedgerMappingRule:
    """Crea una regla de mapeo autorizada sin confirmar la transacción."""
    _require_admin_master()
    rule = _create_ledger_mapping_rule(
        source_book=str(values.get("source_book") or ""),
        target_book=str(values.get("target_book") or ""),
        source_account_id=str(values.get("source_account_id") or ""),
        target_account_id=str(values.get("target_account_id") or ""),
        description=str(values.get("description") or "") or None,
        commit=False,
    )
    log_create(rule)
    return rule


def deactivate_ledger_mapping_rule_authorized(rule_id: str) -> LedgerMappingRule:
    """Desactiva una regla de mapeo autorizada sin confirmar la transacción."""
    _require_admin_master()
    rule = database.session.get(LedgerMappingRule, rule_id)
    if rule is None:
        raise LookupError("Ledger mapping rule not found")
    before = _snapshot(rule)
    result = _deactivate_ledger_mapping_rule(rule_id, commit=False)
    log_update(result, before=before, after=_snapshot(result))
    return result
