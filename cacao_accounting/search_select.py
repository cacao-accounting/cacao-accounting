# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio generico para campos de seleccion asistida."""

from __future__ import annotations

import json

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Iterable, Sequence

from sqlalchemy import ColumnElement, Select, and_, case, cast, false, func, literal, or_, select, true
from sqlalchemy.orm.attributes import InstrumentedAttribute

from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Bank,
    BankAccount,
    BankAccountNumberingConfig,
    Batch,
    Book,
    Budget,
    BusinessUnit,
    CompanyParty,
    CostCenter,
    Currency,
    DimensionType,
    Entity,
    ExternalCounter,
    FiscalYear,
    Item,
    ItemCategory,
    ItemUOMConversion,
    NamingSeries,
    Party,
    PartyGroup,
    PettyCashAccount,
    PaymentTerms,
    PurchaseOrder,
    PriceList,
    Project,
    SeriesExternalCounterMap,
    TaxRule,
    TaxTemplate,
    Unit,
    UOM,
    User,
    UserCompanyAccess,
    Warehouse,
    StockLedgerEntry,
    StockValuationLayer,
    GLEntry,
    database,
)

from cacao_accounting.dimension_service import dimension_values_statement
from cacao_accounting.i18n import LazyText, _, _l

FILTROS_NO_PERMITIDOS = "Filtros no permitidos: "

_DEDUP_QUERY_LIMIT_MULTIPLIER = 5
_DEDUP_QUERY_LIMIT_MIN = 25
_STATIC_SEARCH_SELECT_OPTIONS: dict[str, tuple[tuple[str, LazyText], ...]] = {
    "report_status": (("submitted", _l("Contabilizado")), ("cancelled", _l("Cancelado"))),
    "party_type": (("customer", _l("Cliente")), ("supplier", _l("Proveedor"))),
    "mode_of_payment": (
        ("transfer", _l("Transferencia")),
        ("check", _l("Cheque")),
        ("cash", _l("Efectivo")),
    ),
}


class SearchSelectError(ValueError):
    """Error validado para busquedas de campos seleccionables."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        """Initialize SearchSelectError with a message and HTTP status code."""
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class SearchSelectSpec:
    """Contrato de busqueda para un doctype permitido."""

    doctype: str
    model: type[Any]
    search_fields: tuple[str, ...]
    value_field: str
    label_builder: Callable[[Any], str]
    allowed_filters: dict[str, str]
    default_filters: dict[str, str | bool]
    limit: int = 20
    deduplicate_by_value: bool = False
    value_builder: Callable[[Any], str] | None = None


def _account_label(account: Accounts) -> str:
    return f"{account.code} - {account.name}"


def _company_label(company: Entity) -> str:
    return f"{company.code} - {company.company_name}"


def _currency_label(currency: Currency) -> str:
    return f"{currency.code} - {currency.name}"


def _uom_label(uom: UOM) -> str:
    return f"{uom.code} - {uom.name}"


def _book_label(book: Book) -> str:
    return f"{book.code} - {book.name}"


def _accounting_period_label(period: AccountingPeriod) -> str:
    return period.name


def _cost_center_label(cost_center: CostCenter) -> str:
    return f"{cost_center.code} - {cost_center.name}"


def _business_unit_label(unit: BusinessUnit) -> str:
    return f"{unit.code} - {unit.name}"


def _unit_label(unit: Unit) -> str:
    return f"{unit.code} - {unit.name}"


def _project_label(project: Project) -> str:
    return f"{project.code} - {project.name}"


def _party_label(party: Party) -> str:
    tax_suffix = f" ({party.tax_id})" if party.tax_id else ""
    return f"{party.code} - {party.name}{tax_suffix}"


def _party_group_label(group: PartyGroup) -> str:
    return group.name


def _item_label(item: Item) -> str:
    return f"{item.code} - {item.name}"


def _item_category_label(category: ItemCategory) -> str:
    return category.name


def _batch_label(batch: Batch) -> str:
    label = batch.batch_no
    if batch.expiry_date:
        label += f" (vence: {batch.expiry_date})"
    return label


def _warehouse_label(warehouse: Warehouse) -> str:
    return f"{warehouse.code} - {warehouse.name}"


def _bank_account_label(bank_account: BankAccount) -> str:
    account_no = f" {bank_account.account_no}" if bank_account.account_no else ""
    return f"{bank_account.account_name}{account_no}"


def _bank_label(bank: Bank) -> str:
    swift_suffix = f" ({bank.swift_code})" if bank.swift_code else ""
    return f"{bank.name}{swift_suffix}"


def _petty_cash_label(petty_cash: PettyCashAccount) -> str:
    return f"{petty_cash.company} - {petty_cash.name}"


def _user_label(user: User) -> str:
    name = user.name or user.user or ""
    return name if name else str(user.id)


def _naming_series_label(naming_series: NamingSeries) -> str:
    return f"{naming_series.name} ({naming_series.entity_type})"


def _external_counter_label(counter: ExternalCounter) -> str:
    return f"{counter.name} (siguiente: {counter.next_suggested_formatted})"


def _tax_template_label(template: TaxTemplate) -> str:
    """Etiqueta legible de una plantilla de impuestos."""
    return template.name


def _purchase_order_label(order: PurchaseOrder) -> str:
    """Build a stable selector label from the order number and supplier."""
    document_number = str(order.document_no or order.id)
    return f"{document_number} - {order.supplier_name}" if order.supplier_name else document_number


def _price_list_label(price_list: PriceList) -> str:
    kinds: list[str] = []
    if price_list.is_selling:
        kinds.append(_("Venta"))
    if price_list.is_buying:
        kinds.append(_("Compra"))
    kind_label = "/".join(kinds) if kinds else _("General")
    return f"{price_list.name} ({kind_label})"


def _tax_rule_label(rule: TaxRule) -> str:
    applies_to = {"sales": _("Ventas"), "purchase": _("Compras"), "both": _("Ambos")}.get(rule.applies_to or "", _("General"))
    return f"{rule.name} ({applies_to})"


def _voucher_type_label(entry: GLEntry) -> str:
    return str(getattr(entry, "voucher_type", "") or "")


def _document_no_label(entry: GLEntry) -> str:
    return str(getattr(entry, "document_no", "") or getattr(entry, "voucher_id", "") or "")


def _document_no_value(entry: GLEntry) -> str:
    """Identidad estable del documento aunque ``document_no`` sea nulo (#1464).

    ``GLEntry.document_no`` es opcional. Cuando falta, la etiqueta ya usa
    ``voucher_id``; el valor/id debe seguir la misma regla para no emitir una
    opción ``"None"`` que colapse filas distintas.
    """
    return str(getattr(entry, "document_no", "") or getattr(entry, "voucher_id", "") or "")


def _voucher_type_catalog(query: str, filters: dict[str, list[str]], limit: int | None) -> dict[str, Any]:
    """Publica únicamente tipos documentales que pueden generar entradas GL."""
    allowed_filters = {"company", "ledger"}
    rejected = sorted(set(filters) - allowed_filters)
    if rejected:
        raise SearchSelectError(_(FILTROS_NO_PERMITIDOS) + ", ".join(rejected))

    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES

    automatic_project_capitalization = _("Capitalización Automática de Proyecto")
    ledger_types = {
        "sales_invoice",
        "purchase_invoice",
        "purchase_receipt",
        "delivery_note",
        "payment_entry",
        "stock_entry",
        "bank_transaction",
        "journal_entry",
        "import_landed_cost",
        "exchange_revaluation",
        automatic_project_capitalization,
    }
    catalog = {key: str(DOCUMENT_TYPES[key].label or key) for key in ledger_types if key in DOCUMENT_TYPES}
    catalog.update(
        {
            "exchange_revaluation": _("Revalorización cambiaria"),
            automatic_project_capitalization: automatic_project_capitalization,
            "bank_transaction": _("Transacción bancaria"),
        }
    )

    normalized_query = query.strip().lower()
    options = [
        {"id": value, "value": value, "label": label, "display_name": label}
        for value, label in sorted(catalog.items(), key=lambda item: item[1].lower())
        if not normalized_query or normalized_query in value.lower() or normalized_query in label.lower()
    ]
    max_results = _normalize_limit(limit, default_limit=20)
    return {
        "doctype": "voucher_type",
        "query": query.strip(),
        "results": options[:max_results],
        "has_more": len(options) > max_results,
    }


def _dimension_value_catalog(
    query: str,
    filters: dict[str, list[str]],
    limit: int | None,
    company_scope: set[str] | None,
) -> dict[str, Any]:
    """Resuelve valores dimensionales con la misma precedencia que discovery."""
    allowed_filters = {"company", "dimension_type_id"}
    rejected = sorted(set(filters) - allowed_filters)
    if rejected:
        raise SearchSelectError(_(FILTROS_NO_PERMITIDOS) + ", ".join(rejected))
    normalized_filters = _normalize_company_filter_values(dict(filters))
    companies = [value.strip() for value in normalized_filters.get("company", []) if value.strip()]
    dimension_types = [value.strip() for value in normalized_filters.get("dimension_type_id", []) if value.strip()]
    if len(companies) != 1 or len(dimension_types) != 1:
        raise SearchSelectError(_("Debe seleccionar una compañía y un tipo de dimensión."))
    company = companies[0]
    if company_scope is None or company not in company_scope:
        raise SearchSelectError(_("No se encuentra autorizado para consultar los valores de esta compañía."), 403)
    dimension_type = database.session.get(DimensionType, dimension_types[0])
    if dimension_type is None or not dimension_type.is_active:
        raise SearchSelectError(_("El tipo de dimensión seleccionado no es válido."), 404)
    max_results = _normalize_limit(limit, default_limit=20)
    statement = dimension_values_statement(
        company_id=company,
        dimension_type_id=dimension_types[0],
        query=query,
    )
    rows = database.session.execute(statement.limit(max_results + 1)).scalars().all()
    results = [
        {
            "id": row.id,
            "value": row.id,
            "label": row.value,
            "display_name": row.value,
            "dimension_type_id": row.dimension_type_id,
        }
        for row in rows[:max_results]
    ]
    return {
        "doctype": "dimension_value",
        "query": query.strip(),
        "results": results,
        "has_more": len(rows) > max_results,
    }


_SEARCH_SELECT_REGISTRY: dict[str, SearchSelectSpec] = {
    "company": SearchSelectSpec(
        doctype="company",
        model=Entity,
        search_fields=("code", "company_name", "name", "tax_id"),
        value_field="code",
        label_builder=_company_label,
        allowed_filters={"is_active": "enabled", "company": "code"},
        default_filters={"enabled": True},
    ),
    "currency": SearchSelectSpec(
        doctype="currency",
        model=Currency,
        search_fields=("code", "name"),
        value_field="code",
        label_builder=_currency_label,
        allowed_filters={"is_active": "active"},
        default_filters={"active": True},
    ),
    "uom": SearchSelectSpec(
        doctype="uom",
        model=UOM,
        search_fields=("code", "name"),
        value_field="code",
        label_builder=_uom_label,
        allowed_filters={"code": "code", "is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "account": SearchSelectSpec(
        doctype="account",
        model=Accounts,
        search_fields=("code", "name"),
        value_field="id",
        label_builder=_account_label,
        allowed_filters={
            "company": "entity",
            "account_type": "account_type",
            "currency": "currency",
            "is_active": "active",
            "is_group": "group",
        },
        default_filters={"group": False, "active": True, "enabled": True},
    ),
    "account_id": SearchSelectSpec(
        doctype="account_id",
        model=Accounts,
        search_fields=("code", "name"),
        value_field="id",
        label_builder=_account_label,
        allowed_filters={
            "company": "entity",
            "account_type": "account_type",
            "is_active": "active",
            "is_group": "group",
            "classification": "classification",
        },
        default_filters={"active": True, "enabled": True},
    ),
    "account_code": SearchSelectSpec(
        doctype="account_code",
        model=Accounts,
        search_fields=("code", "name"),
        value_field="code",
        label_builder=_account_label,
        allowed_filters={
            "company": "entity",
            "account_type": "account_type",
            "is_active": "active",
            "is_group": "group",
        },
        default_filters={"active": True, "enabled": True},
    ),
    "book": SearchSelectSpec(
        doctype="book",
        model=Book,
        search_fields=("code", "name"),
        value_field="code",
        label_builder=_book_label,
        allowed_filters={"company": "entity", "is_primary": "is_primary"},
        default_filters={},
    ),
    "book_id": SearchSelectSpec(
        doctype="book_id",
        model=Book,
        search_fields=("code", "name"),
        value_field="id",
        label_builder=_book_label,
        allowed_filters={"company": "entity", "is_primary": "is_primary"},
        default_filters={},
    ),
    "accounting_period": SearchSelectSpec(
        doctype="accounting_period",
        model=AccountingPeriod,
        search_fields=("name",),
        value_field="name",
        label_builder=_accounting_period_label,
        allowed_filters={
            "company": "entity",
            "is_closed": "is_closed",
            "fiscal_year_id": "fiscal_year_id",
            "is_active": "enabled",
        },
        default_filters={"enabled": True},
    ),
    "accounting_period_id": SearchSelectSpec(
        doctype="accounting_period_id",
        model=AccountingPeriod,
        search_fields=("name",),
        value_field="id",
        label_builder=_accounting_period_label,
        allowed_filters={
            "company": "entity",
            "is_closed": "is_closed",
            "fiscal_year_id": "fiscal_year_id",
            "is_active": "enabled",
        },
        default_filters={"enabled": True},
    ),
    "fiscal_year_id": SearchSelectSpec(
        doctype="fiscal_year_id",
        model=FiscalYear,
        search_fields=("name",),
        value_field="id",
        label_builder=lambda fy: fy.name,
        allowed_filters={"company": "entity", "is_closed": "is_closed"},
        default_filters={"is_closed": False},
    ),
    "cost_center": SearchSelectSpec(
        doctype="cost_center",
        model=CostCenter,
        search_fields=("code", "name"),
        value_field="code",
        label_builder=_cost_center_label,
        allowed_filters={"company": "entity", "is_active": "active", "is_group": "group"},
        default_filters={"group": False, "active": True, "enabled": True},
    ),
    "cost_center_id": SearchSelectSpec(
        doctype="cost_center_id",
        model=CostCenter,
        search_fields=("code", "name"),
        value_field="id",
        label_builder=_cost_center_label,
        allowed_filters={"company": "entity", "is_active": "active", "is_group": "group"},
        default_filters={"group": False, "active": True, "enabled": True},
    ),
    "business_unit": SearchSelectSpec(
        doctype="business_unit",
        model=BusinessUnit,
        search_fields=("code", "name"),
        value_field="code",
        label_builder=_business_unit_label,
        allowed_filters={"company": "entity", "is_active": "active"},
        default_filters={"active": True},
    ),
    "business_unit_id": SearchSelectSpec(
        doctype="business_unit_id",
        model=BusinessUnit,
        search_fields=("code", "name"),
        value_field="id",
        label_builder=_business_unit_label,
        allowed_filters={"company": "entity", "is_active": "active"},
        default_filters={"active": True},
    ),
    "unit": SearchSelectSpec(
        doctype="unit",
        model=Unit,
        search_fields=("code", "name"),
        value_field="code",
        label_builder=_unit_label,
        allowed_filters={"company": "entity", "is_active": "enabled"},
        default_filters={},
    ),
    "unit_id": SearchSelectSpec(
        doctype="unit_id",
        model=Unit,
        search_fields=("code", "name"),
        value_field="id",
        label_builder=_unit_label,
        allowed_filters={"company": "entity", "is_active": "enabled"},
        default_filters={},
    ),
    "project": SearchSelectSpec(
        doctype="project",
        model=Project,
        search_fields=("code", "name"),
        value_field="code",
        label_builder=_project_label,
        allowed_filters={"company": "entity", "is_active": "enabled", "status": "status"},
        default_filters={"enabled": True},
    ),
    "project_id": SearchSelectSpec(
        doctype="project_id",
        model=Project,
        search_fields=("code", "name"),
        value_field="id",
        label_builder=_project_label,
        allowed_filters={"company": "entity", "is_active": "enabled", "status": "status"},
        default_filters={"enabled": True},
    ),
    "party": SearchSelectSpec(
        doctype="party",
        model=Party,
        search_fields=("code", "name", "comercial_name", "tax_id"),
        value_field="id",
        label_builder=_party_label,
        allowed_filters={"company": "company", "role": "role", "party_type": "role", "is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "party_group": SearchSelectSpec(
        doctype="party_group",
        model=PartyGroup,
        search_fields=("name", "description"),
        value_field="id",
        label_builder=_party_group_label,
        allowed_filters={"group_type": "group_type", "is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "customer_group": SearchSelectSpec(
        doctype="customer_group",
        model=PartyGroup,
        search_fields=("name", "description"),
        value_field="id",
        label_builder=_party_group_label,
        allowed_filters={"group_type": "group_type", "is_active": "is_active"},
        default_filters={"group_type": "customer", "is_active": True},
    ),
    "supplier_group": SearchSelectSpec(
        doctype="supplier_group",
        model=PartyGroup,
        search_fields=("name", "description"),
        value_field="id",
        label_builder=_party_group_label,
        allowed_filters={"group_type": "group_type", "is_active": "is_active"},
        default_filters={"group_type": "supplier", "is_active": True},
    ),
    "customer": SearchSelectSpec(
        doctype="customer",
        model=Party,
        search_fields=("code", "name", "comercial_name", "tax_id"),
        value_field="id",
        label_builder=_party_label,
        allowed_filters={"company": "company", "role": "role", "party_type": "role", "is_active": "is_active"},
        default_filters={"role": "customer", "is_active": True},
    ),
    "supplier": SearchSelectSpec(
        doctype="supplier",
        model=Party,
        search_fields=("code", "name", "comercial_name", "tax_id"),
        value_field="id",
        label_builder=_party_label,
        allowed_filters={"company": "company", "role": "role", "party_type": "role", "is_active": "is_active"},
        default_filters={"role": "supplier", "is_active": True},
    ),
    "purchase_order": SearchSelectSpec(
        doctype="purchase_order",
        model=PurchaseOrder,
        search_fields=("document_no", "supplier_name", "remarks"),
        value_field="id",
        label_builder=_purchase_order_label,
        allowed_filters={"company": "company"},
        default_filters={},
    ),
    "item": SearchSelectSpec(
        doctype="item",
        model=Item,
        search_fields=("code", "name", "description"),
        value_field="code",
        label_builder=_item_label,
        allowed_filters={
            "company": "company",
            "is_active": "is_active",
            "item_type": "item_type",
            "is_stock_item": "is_stock_item",
        },
        default_filters={"is_active": True},
    ),
    "batch": SearchSelectSpec(
        doctype="batch",
        model=Batch,
        search_fields=("batch_no", "item_code"),
        value_field="id",
        label_builder=_batch_label,
        allowed_filters={"item_code": "item_code", "is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "item_category": SearchSelectSpec(
        doctype="item_category",
        model=ItemCategory,
        search_fields=("name", "description"),
        value_field="id",
        label_builder=_item_category_label,
        allowed_filters={"is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "budget": SearchSelectSpec(
        doctype="budget",
        model=Budget,
        search_fields=("name", "budget_code"),
        value_field="id",
        label_builder=lambda b: f"{b.budget_code} - {b.name}",
        allowed_filters={
            "company": "company",
            "fiscal_year_id": "fiscal_year_id",
            "ledger_id": "ledger_id",
            "status": "status",
        },
        default_filters={},
    ),
    "warehouse": SearchSelectSpec(
        doctype="warehouse",
        model=Warehouse,
        search_fields=("code", "name"),
        value_field="code",
        label_builder=_warehouse_label,
        allowed_filters={"company": "company", "is_active": "is_active"},
        default_filters={"is_group": False, "is_active": True},
    ),
    "bank_account": SearchSelectSpec(
        doctype="bank_account",
        model=BankAccount,
        search_fields=("account_name", "account_no", "iban"),
        value_field="id",
        label_builder=_bank_account_label,
        allowed_filters={
            "company": "company",
            "currency": "currency",
            "is_active": "is_active",
            "payment_type": "is_active",
            "mode_of_payment": "account_kind",
            "account_kind": "account_kind",
        },
        default_filters={"is_active": True},
    ),
    "bank": SearchSelectSpec(
        doctype="bank",
        model=Bank,
        search_fields=("name", "swift_code"),
        value_field="id",
        label_builder=_bank_label,
        allowed_filters={"is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "tax_template": SearchSelectSpec(
        doctype="tax_template",
        model=TaxTemplate,
        search_fields=("name",),
        value_field="id",
        label_builder=_tax_template_label,
        allowed_filters={"company": "company", "template_type": "template_type", "is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "tax_rule": SearchSelectSpec(
        doctype="tax_rule",
        model=TaxRule,
        search_fields=("name", "concept"),
        value_field="id",
        label_builder=_tax_rule_label,
        allowed_filters={
            "company": "company",
            "applies_to": "applies_to",
            "tax_type": "tax_type",
            "recognition_event": "recognition_event",
            "is_active": "is_active",
        },
        default_filters={"is_active": True},
    ),
    "payment_terms": SearchSelectSpec(
        doctype="payment_terms",
        model=PaymentTerms,
        search_fields=("name", "description"),
        value_field="id",
        label_builder=lambda terms: terms.name,
        allowed_filters={"is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "price_list": SearchSelectSpec(
        doctype="price_list",
        model=PriceList,
        search_fields=("name",),
        value_field="id",
        label_builder=_price_list_label,
        allowed_filters={
            "company": "company",
            "is_selling": "is_selling",
            "is_buying": "is_buying",
            "is_active": "is_active",
            "is_default": "is_default",
        },
        default_filters={"is_active": True},
    ),
    "naming_series": SearchSelectSpec(
        doctype="naming_series",
        model=NamingSeries,
        search_fields=("name", "entity_type", "prefix_template"),
        value_field="id",
        label_builder=_naming_series_label,
        allowed_filters={"company": "company", "entity_type": "entity_type", "is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "petty_cash": SearchSelectSpec(
        doctype="petty_cash",
        model=PettyCashAccount,
        search_fields=("name",),
        value_field="id",
        label_builder=_petty_cash_label,
        allowed_filters={"company": "company", "is_active": "is_active"},
        default_filters={"is_active": True},
    ),
    "user": SearchSelectSpec(
        doctype="user",
        model=User,
        search_fields=("user", "name", "last_name"),
        value_field="id",
        label_builder=_user_label,
        allowed_filters={"active": "active", "company": "company"},
        default_filters={"active": True},
    ),
    "external_counter": SearchSelectSpec(
        doctype="external_counter",
        model=ExternalCounter,
        search_fields=("name", "counter_type", "prefix", "description"),
        value_field="id",
        label_builder=_external_counter_label,
        allowed_filters={
            "company": "company",
            "counter_type": "counter_type",
            "is_active": "is_active",
            "naming_series_id": "naming_series_id",
            "bank_account_id": "naming_series_id",
            "mode_of_payment": "counter_type",
            "payment_method": "counter_type",
            "payment_type": "counter_type",
            "party_type": "counter_type",
        },
        default_filters={"is_active": True},
    ),
    "voucher_type": SearchSelectSpec(
        doctype="voucher_type",
        model=GLEntry,
        search_fields=("voucher_type",),
        value_field="voucher_type",
        label_builder=_voucher_type_label,
        allowed_filters={"company": "company", "ledger": "ledger_id"},
        default_filters={},
        deduplicate_by_value=True,
    ),
    "document_no": SearchSelectSpec(
        doctype="document_no",
        model=GLEntry,
        search_fields=("document_no", "voucher_id"),
        value_field="document_no",
        label_builder=_document_no_label,
        allowed_filters={"company": "company", "ledger": "ledger_id"},
        default_filters={},
        deduplicate_by_value=True,
        value_builder=_document_no_value,
    ),
}
SEARCH_SELECT_REGISTRY = MappingProxyType(_SEARCH_SELECT_REGISTRY)


def _normalize_active_filters(filters: dict[str, list[str]]) -> tuple[dict[str, Any], bool]:
    """Normalize active/inactive filter flags, return (remaining_filters, active_only)."""
    normalized = dict(filters)
    include_inactive = _extract_filter_flag(normalized, "include_inactive")
    active_only = _extract_filter_flag(normalized, "active_only", default=True)
    if include_inactive:
        active_only = False
    return normalized, active_only


def _build_base_query(spec: SearchSelectSpec, normalized_filters: dict[str, Any], company_scope: set[str] | None) -> Any:
    """Build the initial query with company and party scoping."""
    statement = select(spec.model)
    if spec.model is Entity and company_scope is not None:
        return statement.where(Entity.code.in_(sorted(company_scope)))
    if spec.model is User and company_scope is not None:
        return _apply_user_catalog_scope(statement, normalized_filters, company_scope)
    if spec.model is Party and (normalized_filters.get("company") or company_scope is not None):
        return _apply_party_scope(statement, normalized_filters, company_scope)
    if spec.model is Batch and company_scope is not None:
        return _apply_batch_scope(statement, company_scope)
    if company_scope is not None and spec.model is not Item and "company" in spec.allowed_filters:
        return statement.where(_column_for(spec.model, spec.allowed_filters["company"]).in_(sorted(company_scope)))
    return statement


def _apply_batch_scope(statement: Any, company_scope: set[str]) -> Any:
    """Limita los lotes a los que tienen evidencia de inventario autorizada.

    `Batch` no guarda compañía: su pertenencia se deriva del libro de stock y
    de las capas de valoración. Un lote sin evidencia en las compañías
    autorizadas no debe ser enumerable por el selector (#N6).
    """
    companies = sorted(company_scope)
    valuation_batches = select(StockValuationLayer.batch_id).where(
        StockValuationLayer.company.in_(companies),
        StockValuationLayer.batch_id.is_not(None),
    )
    ledger_batches = select(StockLedgerEntry.batch_id).where(
        StockLedgerEntry.company.in_(companies),
        StockLedgerEntry.batch_id.is_not(None),
    )
    return statement.where(or_(Batch.id.in_(valuation_batches), Batch.id.in_(ledger_batches)))


def _apply_user_catalog_scope(statement: Any, normalized_filters: dict[str, Any], company_scope: set[str]) -> Any:
    """Limita el directorio de usuarios a las compañías autorizadas (#1321).

    El filtro explícito `company` se intersecta con el alcance; una compañía
    fuera de alcance queda descartada aunque el ACL ya la haya rechazado.
    """
    scopes = sorted(company_scope)
    requested_companies = {str(value) for value in normalized_filters.get("company") or [] if str(value).strip()}
    if requested_companies:
        scopes = sorted(set(scopes) & requested_companies)
    if not scopes:
        return statement.where(false())
    scoped_user_ids = select(UserCompanyAccess.user_id).where(UserCompanyAccess.company_code.in_(scopes))
    return statement.where(or_(User.company.in_(scopes), User.id.in_(scoped_user_ids)))


def _apply_party_scope(statement: Any, normalized_filters: dict[str, Any], company_scope: set[str] | None) -> Any:
    """Filtra terceros por sus vínculos de compañía vigentes."""
    target_companies: set[str] | None
    if normalized_filters.get("company"):
        target_companies = set(normalized_filters["company"])
        if company_scope is not None:
            target_companies = target_companies & company_scope
    else:
        target_companies = company_scope

    cp_scope = select(CompanyParty.party_id).where(CompanyParty.is_active.is_(True))
    if target_companies is not None:
        cp_scope = cp_scope.where(CompanyParty.company.in_(sorted(target_companies)))
    # La pertenencia por IN (subconsulta) garantiza una fila por tercero.
    # Con EXISTS y una lista IN multi-valor SQLite devuelve una fila del
    # tercero por cada compania coincidente; DISTINCT no es opcion porque
    # invalida el ORDER BY por relevancia en PostgreSQL.
    return statement.where(Party.id.in_(cp_scope))


def _apply_active_only_filters(statement: Any, spec: SearchSelectSpec, active_only: bool) -> Any:
    """Apply active-only filters for specific models."""
    if not active_only:
        return statement
    if spec.model is Book:
        statement = statement.where(Book.status == "activo")
    if spec.model is Unit:
        statement = statement.where(or_(Unit.enabled.is_(True), Unit.enabled.is_(None)))
    return statement


def _compute_query_limit(max_results: int, spec: SearchSelectSpec) -> int:
    """Compute the query limit with dedup multiplier."""
    query_limit = max_results + 1
    if spec.deduplicate_by_value:
        query_limit = max(query_limit * _DEDUP_QUERY_LIMIT_MULTIPLIER, _DEDUP_QUERY_LIMIT_MIN)
    return query_limit


def search_select(
    doctype: str,
    query: str,
    filters: dict[str, list[str]],
    limit: int | None = None,
    company_scope: set[str] | None = None,
) -> dict[str, Any]:
    """Busca opciones para un doctype registrado y devuelve un payload uniforme."""
    if doctype == "voucher_type":
        return _voucher_type_catalog(query, filters, limit)
    if doctype == "dimension_value":
        return _dimension_value_catalog(query, filters, limit, company_scope)
    if doctype in _STATIC_SEARCH_SELECT_OPTIONS:
        if filters:
            raise SearchSelectError(_("Filtros no permitidos para este tipo de seleccion."))
        return _search_static_options(doctype=doctype, query=query, limit=limit)

    spec = SEARCH_SELECT_REGISTRY.get(doctype)
    if spec is None:
        raise SearchSelectError(_("Tipo de seleccion no registrado."), 404)

    normalized_filters, active_only = _normalize_active_filters(filters)
    normalized_filters = _normalize_company_filter_values(normalized_filters)

    rejected_filters = sorted(set(normalized_filters) - set(spec.allowed_filters))
    if rejected_filters:
        raise SearchSelectError(_(FILTROS_NO_PERMITIDOS) + ", ".join(rejected_filters))

    max_results = _normalize_limit(limit, spec.limit)
    normalized_query = query.strip()

    statement = _build_base_query(spec, normalized_filters, company_scope)
    statement = _apply_default_filters(statement, spec, normalized_filters, active_only=active_only)
    statement = _apply_active_only_filters(statement, spec, active_only)
    statement = _apply_request_filters(statement, spec, normalized_filters)
    statement = _apply_search(statement, spec, normalized_query)

    if spec.deduplicate_by_value:
        serialized_results = _collect_unique_values(statement, spec, max_results + 1)
    else:
        rows = database.session.execute(statement.limit(max_results + 1)).scalars().all()
        serialized_results = _serialize_results(spec, rows)
    if spec.model is BankAccount:
        _attach_payment_numbering_defaults(serialized_results, normalized_filters)
    if spec.model is ExternalCounter:
        _mark_configured_payment_checkbook(serialized_results, normalized_filters)
    visible_rows = serialized_results[:max_results]
    return {
        "doctype": doctype,
        "query": normalized_query,
        "results": visible_rows,
        "has_more": len(serialized_results) > max_results,
    }


def _collect_unique_values(statement: Any, spec: SearchSelectSpec, wanted: int) -> list[dict[str, Any]]:
    """Pagina la consulta hasta reunir suficientes valores distintos (#1464).

    Un documento puede repetir su ``document_no`` en cada línea GL; limitar las
    filas antes de deduplicar ocultaba documentos posteriores. Se recorre por
    páginas con orden determinista hasta juntar ``wanted`` valores o agotar la
    consulta, descartando filas sin valor (``NULL``) que producirían una opción
    vacía o ``"None"``.
    """
    page_size = max(_compute_query_limit(wanted, spec), wanted)
    ordered = statement.order_by(spec.model.id)
    collected: list[dict[str, Any]] = []
    seen: set[str] = set()
    offset = 0
    while len(collected) < wanted:
        page = database.session.execute(ordered.offset(offset).limit(page_size)).scalars().all()
        for row in page:
            payload = _serialize_result(spec, row)
            value = str(payload.get("value", ""))
            if not value or value in seen:
                continue
            seen.add(value)
            collected.append(payload)
            if len(collected) >= wanted:
                break
        if len(page) < page_size:
            break
        offset += page_size
    return collected


def _search_static_options(doctype: str, query: str, limit: int | None) -> dict[str, Any]:
    normalized_query = query.strip().lower()
    max_results = _normalize_limit(limit, default_limit=20)
    options = _STATIC_SEARCH_SELECT_OPTIONS.get(doctype, ())
    filtered = [
        {
            "id": value,
            "value": value,
            "label": str(label),
            "display_name": str(label),
        }
        for value, label in options
        if not normalized_query or normalized_query in value.lower() or normalized_query in str(label).lower()
    ]
    visible_rows = filtered[:max_results]
    return {
        "doctype": doctype,
        "query": query.strip(),
        "results": visible_rows,
        "has_more": len(filtered) > max_results,
    }


def _serialize_results(spec: SearchSelectSpec, rows: Sequence[Any]) -> list[dict[str, Any]]:
    if not spec.deduplicate_by_value:
        return [_serialize_result(spec, row) for row in rows]

    values: list[dict[str, Any]] = []
    seen_values: set[str] = set()
    for row in rows:
        payload = _serialize_result(spec, row)
        value = str(payload.get("value", ""))
        if not value or value in seen_values:
            continue
        seen_values.add(value)
        values.append(payload)
    return values


def _payment_numbering_defaults_for_option(
    option: dict[str, Any],
    account: BankAccount | None,
    config: BankAccountNumberingConfig | None,
    expected_entity_type: str,
    counter_ids: set[str],
) -> None:
    """Adjunta la serie y el contador del mapeo de una cuenta a su opción."""
    if config is not None:
        series_id = config.naming_series_id
        counter_id = config.external_counter_id if config.use_external_counter else None
    else:
        series_id = account.default_naming_series_id if account else None
        counter_id = account.default_external_counter_id if account else None
    series = database.session.get(NamingSeries, series_id) if series_id else None
    if series and series.entity_type == expected_entity_type:
        option["payment_naming_series_id"] = series.id
        option["payment_naming_series_label"] = _naming_series_label(series)
    if counter_id:
        option["payment_external_counter_id"] = counter_id
        counter_ids.add(str(counter_id))


def _attach_payment_counter_labels(results: list[dict[str, Any]], counter_ids: set[str]) -> None:
    """Completa etiqueta y próximo número de las chequeras mapeadas."""
    counters = database.session.execute(select(ExternalCounter).where(ExternalCounter.id.in_(counter_ids))).scalars()
    counter_by_id = {str(counter.id): counter for counter in counters}
    for option in results:
        counter = counter_by_id.get(str(option.get("payment_external_counter_id") or ""))
        if counter and counter.is_active and counter.counter_type == "checkbook":
            option["payment_external_counter_label"] = _external_counter_label(counter)
            option["payment_external_number"] = counter.next_suggested_formatted


def _attach_payment_numbering_defaults(
    results: list[dict[str, Any]],
    filters: dict[str, list[str]],
) -> None:
    """Expose the matching account/type series to the payment form."""
    payment_type = next(iter(filters.get("payment_type", [])), "")
    if payment_type not in {"pay", "receive"}:
        return
    account_ids = [str(option["value"]) for option in results if option.get("value")]
    if not account_ids:
        return
    configs = database.session.execute(
        select(BankAccountNumberingConfig).where(
            BankAccountNumberingConfig.bank_account_id.in_(account_ids),
            BankAccountNumberingConfig.payment_type == payment_type,
        )
    ).scalars()
    config_by_account = {str(config.bank_account_id): config for config in configs}
    accounts = database.session.execute(select(BankAccount).where(BankAccount.id.in_(account_ids))).scalars()
    account_by_id = {str(account.id): account for account in accounts}
    expected_entity_type = "bank_payment" if payment_type == "pay" else "bank_receipt"
    counter_ids: set[str] = set()
    for option in results:
        account_id = str(option.get("value") or "")
        _payment_numbering_defaults_for_option(
            option,
            account_by_id.get(account_id),
            config_by_account.get(account_id),
            expected_entity_type,
            counter_ids,
        )
    _attach_payment_counter_labels(results, counter_ids)


def _mark_configured_payment_checkbook(
    results: list[dict[str, Any]],
    filters: dict[str, list[str]],
) -> None:
    """Mark the account's checkbook as the selectable default without consuming it."""
    payment_type = next(iter(filters.get("payment_type", [])), "")
    bank_account_id = next(iter(filters.get("bank_account_id", [])), "")
    if payment_type != "pay" or not bank_account_id:
        return
    config = database.session.execute(
        select(BankAccountNumberingConfig).where(
            BankAccountNumberingConfig.bank_account_id == bank_account_id,
            BankAccountNumberingConfig.payment_type == payment_type,
        )
    ).scalar_one_or_none()
    account = database.session.get(BankAccount, bank_account_id)
    default_counter_id = (config.external_counter_id if config and config.use_external_counter else None) or (
        account.default_external_counter_id if account else None
    )
    if not default_counter_id:
        return
    for option in results:
        if str(option.get("value") or "") == str(default_counter_id):
            option["is_default"] = True


def _normalize_limit(limit: int | None, default_limit: int) -> int:
    if limit is None:
        return default_limit
    if limit < 1:
        raise SearchSelectError(_("El limite debe ser mayor que cero."))
    return min(limit, 50)


def _apply_default_filters(
    statement: Select[tuple[Any]],
    spec: SearchSelectSpec,
    filters: dict[str, list[str]],
    *,
    active_only: bool = True,
) -> Select[tuple[Any]]:
    requested_fields = {spec.allowed_filters[name] for name in filters if name in spec.allowed_filters}
    for field, value in spec.default_filters.items():
        if field in requested_fields:
            continue
        if not active_only and _is_activity_default(field, value):
            continue
        if spec.model is Party and field == "role":
            statement = _apply_role_filter(statement, [str(value)] if isinstance(value, str) else [value])
            continue
        if spec.model is User and field == "company":
            # #1321: la compañía del directorio incluye vínculos explícitos,
            # no solo la compañía principal; ya se aplicó en _build_base_query.
            continue
        column = _column_for(spec.model, field)
        statement = statement.where(_condition_for(column, [str(value)] if isinstance(value, str) else [value]))
    return statement


def _normalize_company_filter_values(filters: dict[str, list[str]]) -> dict[str, list[str]]:
    """Convierte ULID de compañía a código antes de filtrar (#1327).

    La capa de ACL acepta código o ID; los modelos de negocio guardan el
    código. Normalizar aquí evita un catálogo vacío al usar el identificador.
    """
    values = filters.get("company")
    if not values:
        return filters
    resolved: list[str] = []
    for value in values:
        entity = database.session.execute(
            select(Entity.code).where((Entity.code == value) | (Entity.id == value))
        ).scalar_one_or_none()
        resolved.append(str(entity) if entity else value)
    normalized = dict(filters)
    normalized["company"] = resolved
    return normalized


def _is_activity_default(field: str, value: str | bool) -> bool:
    if field in {"active", "enabled", "is_active"}:
        return True
    if field == "status" and isinstance(value, str):
        return value.strip().lower() in {"activo", "active"}
    return False


def _extract_filter_flag(filters: dict[str, list[str]], key: str, *, default: bool = False) -> bool:
    values = filters.pop(key, None)
    if not values:
        return default
    return bool(_normalize_filter_value(values[0]))


def _apply_single_request_filter(
    statement: Select[tuple[Any]],
    spec: SearchSelectSpec,
    filter_name: str,
    clean_values: list[str],
    filters: dict[str, list[str]],
) -> Select[tuple[Any]]:
    if spec.model is Item and filter_name == "company":
        return statement
    if spec.model is Party and filter_name == "company":
        return statement
    if spec.model is User and filter_name == "company":
        return statement
    if spec.model is Party and filter_name in ("role", "party_type"):
        return _apply_role_filter(statement, clean_values)
    if spec.model is BankAccount and filter_name == "payment_type":
        return statement
    if spec.model is BankAccount and filter_name == "mode_of_payment":
        return _apply_bank_account_mode_filter(statement, clean_values)
    if spec.model is ExternalCounter and filter_name == "naming_series_id":
        return _filter_counters_for_payment_series(statement, filters)
    if spec.model is ExternalCounter and filter_name in {
        "bank_account_id",
        "mode_of_payment",
        "payment_method",
        "payment_type",
        "party_type",
    }:
        return statement
    if filter_name not in spec.allowed_filters:
        return statement

    column = _column_for(spec.model, spec.allowed_filters[filter_name])
    if spec.model is Accounts and filter_name in {"classification", "account_type"}:
        # Historical catalogs contain both Spanish labels (e.g. ``Activo``)
        # and canonical lowercase values (e.g. ``asset``).  The account
        # form sends the canonical value, so these semantic filters must
        # not be case-sensitive.
        conditions = [func.lower(column) == str(value).strip().lower() for value in clean_values]
        return statement.where(or_(*conditions))
    return statement.where(_condition_for(column, clean_values))


def _apply_bank_account_mode_filter(statement: Select[tuple[Any]], values: list[str]) -> Select[tuple[Any]]:
    """Map payment modes to bank-account kinds and reject unknown modes."""
    mode_to_kind = {"cash": "cash", "check": "bank", "transfer": "bank"}
    kinds = {mode_to_kind.get(str(value).strip().lower()) for value in values}
    if None in kinds or not kinds:
        return statement.where(false())
    return statement.where(BankAccount.account_kind.in_(kinds))


def _apply_request_filters(
    statement: Select[tuple[Any]], spec: SearchSelectSpec, filters: dict[str, list[str]]
) -> Select[tuple[Any]]:
    for filter_name, values in filters.items():
        clean_values = [value for value in values if value != ""]
        if clean_values:
            statement = _apply_single_request_filter(statement, spec, filter_name, clean_values, filters)
    if spec.model is BankAccount and (filters.get("account_kind") or filters.get("mode_of_payment")):
        statement = statement.join(Accounts, BankAccount.gl_account_id == Accounts.id)
        statement = statement.where(
            Accounts.active.is_(True),
            Accounts.enabled.is_(True),
            Accounts.group.is_(False),
        )
        account_kind_values = filters.get("account_kind", [])
        if account_kind_values:
            expected_gl_types = [
                "cash" if str(value).lower() == "cash" else "bank"
                for value in account_kind_values
                if str(value).lower() in {"bank", "cash"}
            ]
            if expected_gl_types:
                statement = statement.where(Accounts.account_type.in_(expected_gl_types))
        company_values = filters.get("company", [])
        if company_values:
            statement = statement.where(Accounts.entity.in_(company_values))
        currency_values = filters.get("currency", [])
        if currency_values:
            statement = statement.where(or_(Accounts.currency.is_(None), Accounts.currency.in_(currency_values)))
    return statement


def _filter_counters_for_payment_series(
    statement: Select[tuple[Any]],
    filters: dict[str, list[str]],
) -> Select[tuple[Any]]:
    """Include legacy direct counters and active series mappings matching context."""
    series_ids = filters.get("naming_series_id", [])
    context = {
        key: values[0]
        for key, values in filters.items()
        if key in {"bank_account_id", "mode_of_payment", "payment_method", "payment_type", "party_type"} and values
    }
    counter_ids = _counter_ids_for_series_mapping(series_ids, context)
    counter_ids.update(_counter_ids_for_numbering_config(context))
    if not counter_ids:
        return statement.where(false())
    return statement.where(ExternalCounter.id.in_(sorted(counter_ids)))


def _counter_ids_for_series_mapping(
    series_ids: Sequence[str],
    context: dict[str, str],
) -> set[str]:
    """Resolve counters linked directly or through series mappings."""
    counter_ids: set[str] = set()
    if not series_ids:
        return counter_ids
    counter_ids.update(
        database.session.execute(select(ExternalCounter.id).where(ExternalCounter.naming_series_id.in_(series_ids))).scalars()
    )
    mappings: Iterable[SeriesExternalCounterMap] = database.session.execute(
        select(SeriesExternalCounterMap).where(SeriesExternalCounterMap.naming_series_id.in_(series_ids))
    ).scalars()
    for mapping in mappings:
        if not mapping.external_counter_id:
            continue
        try:
            conditions = json.loads(mapping.condition_json) if mapping.condition_json else {}
        except ValueError:
            continue
        if not isinstance(conditions, dict):
            continue
        if all(context.get(key) == value for key, value in conditions.items()):
            counter_ids.add(mapping.external_counter_id)
    return counter_ids


def _counter_ids_for_numbering_config(context: dict[str, str]) -> set[str]:
    """Resolve counters configured directly for the payment account and type."""
    bank_account_id = context.get("bank_account_id")
    payment_type = context.get("payment_type")
    if not bank_account_id or not payment_type:
        return set()
    configs = database.session.execute(
        select(BankAccountNumberingConfig).where(
            BankAccountNumberingConfig.bank_account_id == bank_account_id,
            BankAccountNumberingConfig.payment_type == payment_type,
        )
    ).scalars()
    return {config.external_counter_id for config in configs if config.use_external_counter and config.external_counter_id}


def _apply_role_filter(statement: Select[tuple[Any]], values: Sequence[str | bool]) -> Select[tuple[Any]]:
    conditions = []
    for v in values:
        sv = str(v)
        if sv == "customer":
            conditions.append(Party.is_customer.is_(True))
        elif sv == "supplier":
            conditions.append(Party.is_supplier.is_(True))
        else:
            raise SearchSelectError(_("Tipo de tercero o rol no soportado: %(value)s") % {"value": sv})
    if conditions:
        statement = statement.where(or_(*conditions))
    return statement


def _apply_search(statement: Select[tuple[Any]], spec: SearchSelectSpec, query: str) -> Select[tuple[Any]]:
    if not query:
        searchable_columns = [_column_for(spec.model, field) for field in spec.search_fields]
        first_sort = searchable_columns[0]
        return statement.order_by(first_sort)
    normalized = query.strip().lower()
    searchable_columns = [_column_for(spec.model, field) for field in spec.search_fields]
    first_sort = searchable_columns[0]
    lowered = [func.lower(cast(column, database.String)) for column in searchable_columns]
    terms = [term for term in normalized.split() if term]
    if not terms:
        return statement.order_by(first_sort)
    # Cada término debe aparecer en al menos uno de los campos buscables. Una
    # consulta con varios términos refina el resultado en lugar de devolver la
    # unión de patrones sueltos (búsqueda por palabras múltiples).
    term_conditions = [or_(*[col.like(f"%{term}%") for col in lowered]) for term in terms]
    # Relevancia portable (SQLite/PostgreSQL): exacto tiene el menor puntaje,
    # seguido de prefijo y, por último, coincidencia por substring. Se suman los
    # puntajes por término para ordenar primero los registros más relevantes.
    score_terms: list[ColumnElement[Any]] = [
        case(
            (column_value == term, 0),
            (column_value.like(f"{term}%"), 1),
            (column_value.like(f"%{term}%"), 2),
            else_=3,
        )
        for term in terms
        for column_value in lowered
    ]
    relevance: ColumnElement[Any]
    if score_terms:
        relevance = score_terms[0]
        for score in score_terms[1:]:
            relevance = relevance + score
    else:
        relevance = literal(0)
    return statement.where(and_(*term_conditions)).order_by(relevance, first_sort)


def _condition_for(column: InstrumentedAttribute[Any], values: Sequence[str | bool]) -> Any:
    if not values:
        return true()
    if all(isinstance(value, bool) for value in values):
        return column.is_(values[0])
    normalized_values = [_normalize_filter_value(value) for value in values]
    if len(normalized_values) == 1:
        value = normalized_values[0]
        if isinstance(value, bool):
            return column.is_(value)
        return column == value
    return column.in_(normalized_values)


def _normalize_filter_value(value: str | bool) -> str | bool:
    if isinstance(value, bool):
        return value
    match value.strip().lower():
        case "true" | "1" | "yes" | "si" | "sí":
            return True
        case "false" | "0" | "no":
            return False
        case "__empty__":
            return ""
        case other:
            return other if other == value else value


def _column_for(model: type[Any], field: str) -> InstrumentedAttribute[Any]:
    column = getattr(model, field, None)
    if column is None:
        raise SearchSelectError(_("Filtro no disponible para este tipo de seleccion."))
    return column


def _serialize_result(spec: SearchSelectSpec, row: Any) -> dict[str, Any]:
    if spec.value_builder is not None:
        value = spec.value_builder(row)
    else:
        value = str(getattr(row, spec.value_field))
    label = spec.label_builder(row)
    payload: dict[str, Any] = {"id": value, "value": value, "label": label, "display_name": label}
    for field in (
        "code",
        "name",
        "company_name",
        "fiscal_name",
        "comercial_name",
        "group_type",
        "account_type",
        "item_type",
        "account_name",
        "account_no",
        "account_kind",
        "currency",
        "entity_type",
        "is_default",
        "default_uom",
        "default_naming_series_id",
        "default_external_counter_id",
        "weight",
        "weight_uom",
        "volume",
        "volume_uom",
        "has_batch",
        "has_serial_no",
        "has_expiry_date",
        "is_stock_item",
        "batch_no",
        "expiry_date",
    ):
        if hasattr(row, field):
            payload[field] = getattr(row, field)
    if isinstance(row, BankAccount) and row.default_external_counter_id:
        counter = database.session.get(ExternalCounter, row.default_external_counter_id)
        if counter:
            payload["default_external_number"] = counter.next_suggested_formatted
    if isinstance(row, ExternalCounter):
        payload["next_suggested"] = row.next_suggested
        payload["next_suggested_formatted"] = row.next_suggested_formatted
    if isinstance(row, Item):
        payload["allowed_uoms"] = _allowed_uoms_for_item(row)
    if isinstance(row, Batch):
        payload["expiry_date"] = str(row.expiry_date) if row.expiry_date else ""
    return payload


def _allowed_uoms_for_item(item: Item) -> list[str]:
    values = [item.default_uom] if item.default_uom else []
    conversions = database.session.execute(
        select(ItemUOMConversion.from_uom, ItemUOMConversion.to_uom).filter_by(item_code=item.code)
    ).all()
    for from_uom, to_uom in conversions:
        values.extend([from_uom, to_uom])
    seen: set[str] = set()
    allowed_uoms: list[str] = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        allowed_uoms.append(value)
    return allowed_uoms
