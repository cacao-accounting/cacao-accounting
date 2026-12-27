# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios compartidos para configuracion de terceros por compania."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from sqlalchemy import or_, select

from cacao_accounting.contabilidad.default_accounts import account_label
from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    CompanyParty,
    Party,
    PartyAccount,
    PaymentTerms,
    PriceList,
    TaxRule,
    TaxTemplate,
    database,
)


from cacao_accounting.i18n import _
from cacao_accounting.party_control_accounts import validate_party_control_account


def _request_values(form: Mapping[str, Any], key: str) -> list[str]:
    """Devuelve los valores repetibles de un formulario o mapping explícito."""
    getter = getattr(form, "getlist", None)
    if callable(getter):
        return [str(value or "") for value in getter(key)]
    value = form.get(key)
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item or "") for item in value]
    return [str(value or "")]


@dataclass(frozen=True)
class PartyCompanySettings:
    """Valores de configuracion por compania para un tercero."""

    company: str
    company_label: str
    is_active: bool
    receivable_account_id: str | None
    receivable_account_label: str
    payable_account_id: str | None
    payable_account_label: str
    tax_template_id: str | None
    tax_template_label: str
    default_tax_rule_id: str | None
    default_tax_rule_label: str
    default_price_list_id: str | None
    default_price_list_label: str
    payment_terms_id: str | None
    payment_terms_label: str
    allow_purchase_invoice_without_order: bool
    allow_purchase_invoice_without_receipt: bool
    default_cost_center: str | None = None
    default_business_unit: str | None = None
    block_overdue: bool = False


@dataclass(frozen=True)
class PartyCompanySettingsParams:
    """Parametros para crear o actualizar configuracion de tercero por compania."""

    is_active: bool
    receivable_account_id: str | None
    payable_account_id: str | None
    tax_template_id: str | None
    default_tax_rule_id: str | None
    default_price_list_id: str | None
    allow_purchase_invoice_without_order: bool
    allow_purchase_invoice_without_receipt: bool
    payment_terms_id: str | None = None
    default_cost_center: str | None = None
    default_business_unit: str | None = None
    block_overdue: bool = False


def _account_by_id(account_id: str | None) -> Accounts | None:
    if not account_id:
        return None
    return database.session.get(Accounts, account_id)


def _account_for_company(company: str, account_id: str | None) -> Accounts | None:
    account = _account_by_id(account_id)
    if not account or account.entity != company:
        return None
    return account


def _tax_template_by_id(template_id: str | None) -> TaxTemplate | None:
    if not template_id:
        return None
    return database.session.get(TaxTemplate, template_id)


def _tax_template_label(template_id: str | None) -> str:
    template = _tax_template_by_id(template_id)
    return template.name if template else ""


def _tax_rule_by_id(rule_id: str | None) -> TaxRule | None:
    if not rule_id:
        return None
    return database.session.get(TaxRule, rule_id)


def _tax_rule_label(rule_id: str | None) -> str:
    rule = _tax_rule_by_id(rule_id)
    return rule.name if rule else ""


def _price_list_by_id(price_list_id: str | None) -> PriceList | None:
    if not price_list_id:
        return None
    return database.session.get(PriceList, price_list_id)


def _price_list_label(price_list_id: str | None) -> str:
    price_list = _price_list_by_id(price_list_id)
    return price_list.name if price_list else ""


def _payment_terms_by_id(payment_terms_id: str | None) -> PaymentTerms | None:
    if not payment_terms_id:
        return None
    return database.session.get(PaymentTerms, payment_terms_id)


def _payment_terms_label(payment_terms_id: str | None) -> str:
    terms = _payment_terms_by_id(payment_terms_id)
    return terms.name if terms else ""


def _company_label(company: str) -> str:
    return company


def _default_company_account(company: str, role: str) -> Accounts | None:
    config = database.session.execute(select(CompanyDefaultAccount).filter_by(company=company)).scalar_one_or_none()
    if not config:
        return None
    default_field = "default_receivable" if role == "customer" else "default_payable"
    return _account_for_company(company, getattr(config, default_field))


def _party_company_record(party_id: str, company: str) -> CompanyParty | None:
    return database.session.execute(select(CompanyParty).filter_by(party_id=party_id, company=company)).scalar_one_or_none()


def _party_account_record(party_id: str, company: str) -> PartyAccount | None:
    return database.session.execute(select(PartyAccount).filter_by(party_id=party_id, company=company)).scalar_one_or_none()


def _default_company_price_list(company: str, role: str) -> PriceList | None:
    query = select(PriceList).where(PriceList.is_active.is_(True), PriceList.is_default.is_(True))
    if role == "customer":
        query = query.where(PriceList.is_selling.is_(True))
    else:
        query = query.where(PriceList.is_buying.is_(True))
    query = query.where(or_(PriceList.company == company, PriceList.company.is_(None)))
    query = query.order_by(PriceList.company.is_(None), PriceList.name)
    return database.session.execute(query).scalars().first()


def _settings_for_account_labels(company: str, account_id: str | None) -> tuple[str | None, str]:
    account = _account_for_company(company, account_id) if account_id else None
    return (account.id if account else None, account_label(account))


def _build_settings(
    company: str,
    company_party: CompanyParty | None,
    receivable_account: Accounts | None,
    payable_account: Accounts | None,
    price_list: PriceList | None,
) -> PartyCompanySettings:
    """Construye la configuración completa por compañía."""
    values = _party_company_values(company_party)
    return PartyCompanySettings(
        company=company,
        company_label=_company_label(company),
        is_active=values["is_active"],
        receivable_account_id=receivable_account.id if receivable_account else None,
        receivable_account_label=account_label(receivable_account),
        payable_account_id=payable_account.id if payable_account else None,
        payable_account_label=account_label(payable_account),
        tax_template_id=values["tax_template_id"],
        tax_template_label=_tax_template_label(values["tax_template_id"]),
        default_tax_rule_id=values["default_tax_rule_id"],
        default_tax_rule_label=_tax_rule_label(values["default_tax_rule_id"]),
        default_price_list_id=price_list.id if price_list else None,
        default_price_list_label=price_list.name if price_list else "",
        payment_terms_id=values["payment_terms_id"],
        payment_terms_label=_payment_terms_label(values["payment_terms_id"]),
        allow_purchase_invoice_without_order=values["allow_purchase_invoice_without_order"],
        allow_purchase_invoice_without_receipt=values["allow_purchase_invoice_without_receipt"],
        default_cost_center=values["default_cost_center"],
        default_business_unit=values["default_business_unit"],
        block_overdue=values["block_overdue"],
    )


def _party_company_values(company_party: CompanyParty | None) -> dict[str, Any]:
    """Extrae valores escalares de la configuración por compañía."""
    fields = (
        "tax_template_id",
        "default_tax_rule_id",
        "payment_terms_id",
        "default_cost_center",
        "default_business_unit",
    )
    values = {field: getattr(company_party, field, None) if company_party else None for field in fields}
    values.update(
        {
            "is_active": bool(company_party.is_active) if company_party else True,
            "allow_purchase_invoice_without_order": (
                bool(company_party.allow_purchase_invoice_without_order) if company_party else False
            ),
            "allow_purchase_invoice_without_receipt": (
                bool(company_party.allow_purchase_invoice_without_receipt) if company_party else False
            ),
            "block_overdue": bool(company_party.block_overdue) if company_party else False,
        }
    )
    return values


def build_party_company_settings(
    party_id: str,
    company: str,
    *,
    role: str | None = None,
) -> PartyCompanySettings:
    """Construye los valores a prellenar en la tabla de configuracion por compania."""
    company_party = _party_company_record(party_id, company)
    resolved_role = _resolve_party_role(party_id, role)
    receivable_account, payable_account = _resolve_party_accounts(party_id, company, company_party, resolved_role)
    # #1298: solo el rol cliente tiene consumidor de catálogo de precios.
    if resolved_role == "customer":
        default_price_list = _default_company_price_list(company, resolved_role)
        configured_price_list = _configured_party_price_list(company, company_party)
        price_list = configured_price_list or default_price_list
    else:
        price_list = None
    return _build_settings(company, company_party, receivable_account, payable_account, price_list)


def _resolve_party_role(party_id: str, role: str | None) -> str:
    """Resuelve el rol del tercero para una compañía."""
    if role in ("customer", "supplier"):
        return role
    from cacao_accounting.database import Party

    party = database.session.get(Party, party_id)
    return "customer" if party is None or party.is_customer else "supplier"


def _resolve_party_accounts(party_id: str, company: str, company_party: CompanyParty | None, role: str):
    """Resuelve las cuentas AR/AP efectivas del tercero."""
    del company_party
    party_account = _party_account_record(party_id, company) if party_id else None
    default_account = _default_company_account(company, role)
    if role == "customer":
        account_id = party_account.receivable_account_id if party_account else None
        return _account_for_company(company, account_id) or default_account, None
    account_id = party_account.payable_account_id if party_account else None
    return None, _account_for_company(company, account_id) or default_account


def _configured_party_price_list(company: str, company_party: CompanyParty | None) -> PriceList | None:
    """Obtiene la lista de precios configurada para una compañía."""
    if not company_party or not company_party.default_price_list_id:
        return None
    return _price_list_for_company(company, company_party.default_price_list_id)


def party_company_settings_rows(
    party_id: str | None,
    selected_company: str | None,
    *,
    role: str,
    authorized_companies: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Devuelve filas editables de configuracion por compania para Cliente/Proveedor."""
    company_scope = (
        None if authorized_companies is None else {str(company) for company in authorized_companies if str(company).strip()}
    )
    companies: list[str] = []
    if party_id:
        query = select(CompanyParty.company).filter_by(party_id=party_id).order_by(CompanyParty.company)
        if company_scope is not None:
            query = query.where(CompanyParty.company.in_(company_scope)) if company_scope else query.where(database.false())
        companies = [str(company) for company in database.session.execute(query).scalars()]
    if not companies and selected_company and (company_scope is None or selected_company in company_scope):
        companies = [selected_company]
    return [
        _party_company_settings_row(build_party_company_settings(party_id or "", company, role=role)) for company in companies
    ]


def _party_company_settings_row(settings: PartyCompanySettings) -> dict[str, Any]:
    """Convierte una configuracion por compania en payload JSON para Alpine."""
    return {
        "company": settings.company or "",
        "company_label": settings.company_label or settings.company or "",
        "is_active": bool(settings.is_active),
        "receivable_account_id": settings.receivable_account_id or "",
        "receivable_account_label": settings.receivable_account_label or "",
        "payable_account_id": settings.payable_account_id or "",
        "payable_account_label": settings.payable_account_label or "",
        "default_price_list_id": settings.default_price_list_id or "",
        "default_price_list_label": settings.default_price_list_label or "",
        "payment_terms_id": settings.payment_terms_id or "",
        "payment_terms_label": settings.payment_terms_label or "",
        "default_tax_rule_id": settings.default_tax_rule_id or "",
        "default_tax_rule_label": settings.default_tax_rule_label or "",
        "tax_template_id": settings.tax_template_id or "",
        "tax_template_label": settings.tax_template_label or "",
        "allow_purchase_invoice_without_order": bool(settings.allow_purchase_invoice_without_order),
        "allow_purchase_invoice_without_receipt": bool(settings.allow_purchase_invoice_without_receipt),
    }


def draft_party_company_settings_rows(role: str, values: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Reconstruye filas de configuracion por compania desde un POST fallido."""
    companies = _request_values(values, "company")
    rows: list[dict[str, Any]] = []
    field_names = (
        "receivable_account_id",
        "payable_account_id",
        "default_price_list_id",
        "payment_terms_id",
        "default_tax_rule_id",
        "tax_template_id",
        "company_is_active",
        "allow_purchase_invoice_without_order",
        "allow_purchase_invoice_without_receipt",
    )
    fields = {field: _request_values(values, field) for field in field_names}
    for index, company in enumerate(companies):
        if not str(company or "").strip():
            continue
        rows.append(
            {
                "company": company,
                "company_label": company,
                "is_active": _truthy_row_value(fields["company_is_active"], index, default=True),
                "receivable_account_id": _row_value(fields["receivable_account_id"], index) if role == "customer" else "",
                "receivable_account_label": _row_value(fields["receivable_account_id"], index) if role == "customer" else "",
                "payable_account_id": _row_value(fields["payable_account_id"], index) if role == "supplier" else "",
                "payable_account_label": _row_value(fields["payable_account_id"], index) if role == "supplier" else "",
                "default_price_list_id": _row_value(fields["default_price_list_id"], index) if role == "customer" else "",
                "default_price_list_label": _row_value(fields["default_price_list_id"], index) if role == "customer" else "",
                "payment_terms_id": _row_value(fields["payment_terms_id"], index),
                "payment_terms_label": _payment_terms_label(_row_value(fields["payment_terms_id"], index)),
                "default_tax_rule_id": _row_value(fields["default_tax_rule_id"], index),
                "default_tax_rule_label": _row_value(fields["default_tax_rule_id"], index),
                "tax_template_id": _row_value(fields["tax_template_id"], index),
                "tax_template_label": _row_value(fields["tax_template_id"], index),
                "allow_purchase_invoice_without_order": _truthy_row_value(
                    fields["allow_purchase_invoice_without_order"], index
                ),
                "allow_purchase_invoice_without_receipt": _truthy_row_value(
                    fields["allow_purchase_invoice_without_receipt"], index
                ),
            }
        )
    return rows or [
        {
            "company": "",
            "company_label": "",
            "is_active": True,
            "receivable_account_id": "",
            "receivable_account_label": "",
            "payable_account_id": "",
            "payable_account_label": "",
            "default_price_list_id": "",
            "default_price_list_label": "",
            "payment_terms_id": "",
            "payment_terms_label": "",
            "default_tax_rule_id": "",
            "default_tax_rule_label": "",
            "tax_template_id": "",
            "tax_template_label": "",
            "allow_purchase_invoice_without_order": False,
            "allow_purchase_invoice_without_receipt": False,
        }
    ]


def _row_value(values: list[str], index: int) -> str:
    return values[index].strip() if index < len(values) else ""


def _submitted_row_value(form: Mapping[str, Any], field: str, index: int) -> str | None:
    """Valor fiscal de la fila: ``None`` si el formulario no envía el campo.

    La diferencia entre no enviar y enviar vacío es lo que permite borrar una
    configuración compartida decidida por la persona usuaria (#1725).
    """
    valores = _request_values(form, field)
    if index >= len(valores):
        return None
    return valores[index].strip()


def _truthy_row_value(values: list[str], index: int, *, default: bool = False) -> bool:
    if index >= len(values):
        return default
    return values[index].strip().lower() in {"1", "true", "yes", "on"}


def _party_company_settings_fields(values: Mapping[str, Any]) -> dict[str, list[str]]:
    """Extrae las listas de valores por campo de la configuración por compañía."""
    return {
        "company_is_active": _request_values(values, "company_is_active"),
        "receivable_account_id": _request_values(values, "receivable_account_id"),
        "payable_account_id": _request_values(values, "payable_account_id"),
        "default_price_list_id": _request_values(values, "default_price_list_id"),
        "payment_terms_id": _request_values(values, "payment_terms_id"),
        "allow_purchase_invoice_without_order": _request_values(values, "allow_purchase_invoice_without_order"),
        "allow_purchase_invoice_without_receipt": _request_values(values, "allow_purchase_invoice_without_receipt"),
    }


def _party_settings_purchase_flags(
    role: str,
    fields: dict[str, list[str]],
    index: int,
    existing: Any,
    *,
    partial: bool,
) -> tuple[bool, bool]:
    """Resuelve las banderas de factura de compra de una fila."""
    if role == "supplier":
        default_order = bool(existing and existing.allow_purchase_invoice_without_order) if partial else False
        default_receipt = bool(existing and existing.allow_purchase_invoice_without_receipt) if partial else False
        return (
            _truthy_row_value(fields["allow_purchase_invoice_without_order"], index, default=default_order),
            _truthy_row_value(fields["allow_purchase_invoice_without_receipt"], index, default=default_receipt),
        )
    # Las preferencias de factura de compra pertenecen al rol proveedor; el
    # formulario de cliente no las envía y no debe reiniciarlas.
    if existing is None:
        return False, False
    return (
        bool(existing.allow_purchase_invoice_without_order),
        bool(existing.allow_purchase_invoice_without_receipt),
    )


def _party_company_settings_row_params(
    values: Mapping[str, Any],
    fields: dict[str, list[str]],
    index: int,
    existing: Any,
    account: Any,
    *,
    role: str,
    partial: bool,
) -> PartyCompanySettingsParams:
    """Construye los parámetros validados de una fila de compañía."""
    allow_without_order, allow_without_receipt = _party_settings_purchase_flags(role, fields, index, existing, partial=partial)
    default_active = bool(existing.is_active) if partial and existing else True
    return PartyCompanySettingsParams(
        is_active=_truthy_row_value(fields["company_is_active"], index, default=default_active),
        receivable_account_id=_partial_row_value(fields["receivable_account_id"], index, account, "receivable_account_id"),
        payable_account_id=_partial_row_value(fields["payable_account_id"], index, account, "payable_account_id"),
        tax_template_id=_submitted_row_value(values, "tax_template_id", index),
        default_tax_rule_id=_submitted_row_value(values, "default_tax_rule_id", index),
        default_price_list_id=_partial_row_value(
            fields["default_price_list_id"], index, existing if partial else None, "default_price_list_id"
        ),
        payment_terms_id=_submitted_row_value(values, "payment_terms_id", index),
        allow_purchase_invoice_without_order=allow_without_order,
        allow_purchase_invoice_without_receipt=allow_without_receipt,
    )


def upsert_party_company_settings_rows(party_id: str, role: str, values: Mapping[str, Any], *, partial: bool = False) -> None:
    """Guarda filas por compañía; una edición parcial conserva las omitidas."""
    companies = _request_values(values, "company")
    fields = _party_company_settings_fields(values)
    seen: set[str] = set()
    for index, raw_company in enumerate(companies):
        company = str(raw_company or "").strip()
        if not company:
            continue
        if company in seen:
            raise ValueError(_("No se puede repetir la misma compañía en la configuración."))
        seen.add(company)
        existing = _party_company_record(party_id, company)
        account = _party_account_record(party_id, company) if partial else None
        params = _party_company_settings_row_params(values, fields, index, existing, account, role=role, partial=partial)
        upsert_party_company_settings(party_id, role, company, params)
    if not partial:
        _delete_removed_company_settings(party_id, role, seen)


def _partial_row_value(values: list[str], index: int, existing: Any, attribute: str) -> str | None:
    """Conserva un campo omitido o aplica el valor explícito, incluso vacío."""
    if index >= len(values):
        return getattr(existing, attribute, None)
    return _row_value(values, index) or None


def _delete_removed_company_settings(party_id: str, role: str, submitted_companies: set[str]) -> None:
    """Elimina configuraciones por compania removidas de la tabla editable.

    ``CompanyParty`` y ``PartyAccount`` son compartidos por los roles cliente y
    proveedor. Si el tercero conserva el otro rol, quitar la fila de un rol no
    debe desvincularlo ni borrar las cuentas del otro.
    """
    party = database.session.get(Party, party_id)
    keeps_other_role = bool(party and (party.is_supplier if role == "customer" else party.is_customer))
    if keeps_other_role:
        return
    existing = database.session.execute(select(CompanyParty).filter_by(party_id=party_id)).scalars().all()
    for company_party in existing:
        if company_party.company in submitted_companies:
            continue
        party_account = _party_account_record(party_id, company_party.company)
        if party_account is not None:
            database.session.delete(party_account)
        database.session.delete(company_party)


def _validate_account(company: str, account_id: str | None, expected_type: str) -> None:
    """Validate the configured AR/AP account with the posting contract."""
    validate_party_control_account(company, account_id, expected_type)


def _validate_tax_template(company: str, tax_template_id: str | None, role: str) -> None:
    """Valida existencia, compañía, vigencia y tipo de la plantilla fiscal."""
    if not tax_template_id:
        return
    template = _tax_template_by_id(tax_template_id)
    if template is None:
        raise ValueError(_("La plantilla de impuestos seleccionada no existe."))
    if template.company not in (None, company):
        raise ValueError(_("La plantilla de impuestos debe pertenecer a la misma compañía."))
    if not template.is_active:
        raise ValueError(_("La plantilla de impuestos seleccionada no esta activa."))
    expected_type = "selling" if role == "customer" else "buying"
    if template.template_type != expected_type:
        raise ValueError(_("La plantilla de impuestos no corresponde al tipo de tercero seleccionado."))


def _validate_tax_rule(company: str, rule_id: str | None, role: str) -> None:
    if not rule_id:
        return
    rule = _tax_rule_by_id(rule_id)
    if rule is None:
        raise ValueError(_("La regla fiscal seleccionada no existe."))
    if rule.company not in (None, company):
        raise ValueError(_("La regla fiscal debe pertenecer a la misma compañía."))
    expected_applies_to = "sales" if role == "customer" else "purchase"
    if rule.applies_to not in ("both", expected_applies_to):
        raise ValueError(_("La regla fiscal no corresponde al tipo de tercero seleccionado."))
    if not rule.is_active:
        raise ValueError(_("La regla fiscal seleccionada no esta activa."))
    if role == "supplier":
        # El consumidor solo aplica retenciones reconocidas al pagar; aceptar
        # otra regla deja una configuración que nunca se ejecuta.
        if rule.tax_type != "withholding":
            raise ValueError(_("La regla fiscal de proveedor debe ser una retención."))
        if rule.recognition_event not in ("payment", "payment_confirmed"):
            raise ValueError(_("La regla fiscal de proveedor debe reconocerse al pagar."))


def _price_list_for_company(company: str, price_list_id: str | None) -> PriceList | None:
    price_list = _price_list_by_id(price_list_id)
    if not price_list:
        return None
    if price_list.company not in (None, company):
        return None
    return price_list


def _validate_payment_terms(payment_terms_id: str | None) -> None:
    """Valida existencia y vigencia antes de asignar condiciones de pago."""
    if not payment_terms_id:
        return
    terms = _payment_terms_by_id(payment_terms_id)
    if terms is None:
        raise ValueError(_("Las condiciones de pago seleccionadas no existen."))
    if not terms.is_active:
        raise ValueError(_("Las condiciones de pago seleccionadas no están activas."))


def _validate_price_list(company: str, price_list_id: str | None, role: str) -> None:
    if not price_list_id:
        return
    price_list = _price_list_for_company(company, price_list_id)
    if price_list is None:
        raise ValueError(_("La lista de precio seleccionada no pertenece a la compañía."))
    if not price_list.is_active:
        raise ValueError(_("La lista de precio seleccionada no esta activa."))
    if role == "customer" and not price_list.is_selling:
        raise ValueError(_("La lista de precio debe ser de ventas para clientes."))
    if role == "supplier" and not price_list.is_buying:
        raise ValueError(_("La lista de precio debe ser de compras para proveedores."))


def _resolved_party_account_ids(
    party_id: str,
    company: str,
    role: str,
    params: PartyCompanySettingsParams,
) -> tuple[str | None, str | None]:
    """Valida y resuelve las cuentas AR/AP que pertenecen a cada rol."""
    receivable_account_id = params.receivable_account_id
    payable_account_id = params.payable_account_id
    existing_account = _party_account_record(party_id, company)
    if role == "customer":
        _validate_account(company, receivable_account_id, "receivable")
        # La cuenta por pagar pertenece al rol proveedor del mismo tercero.
        payable_account_id = existing_account.payable_account_id if existing_account else None
    else:
        _validate_account(company, payable_account_id, "payable")
        # La cuenta por cobrar pertenece al rol cliente del mismo tercero.
        receivable_account_id = existing_account.receivable_account_id if existing_account else None
    return receivable_account_id, payable_account_id


def _validate_party_company_references(company: str, role: str, params: PartyCompanySettingsParams) -> str | None:
    """Valida referencias fiscales y comerciales y devuelve la lista de precio."""
    _validate_tax_template(company, params.tax_template_id, role)
    _validate_tax_rule(company, params.default_tax_rule_id, role)
    _validate_payment_terms(params.payment_terms_id)
    # #1298: Compras no consume catálogo de precios por proveedor; la lista
    # configurada solo tiene consumidor en el flujo de ventas (cliente).
    default_price_list_id = params.default_price_list_id if role == "customer" else None
    if default_price_list_id:
        _validate_price_list(company, default_price_list_id, role)
    return default_price_list_id


def _apply_party_company_preferences(
    company_party: CompanyParty,
    params: PartyCompanySettingsParams,
    *,
    role: str,
    is_new: bool,
    update_extended: bool,
    default_price_list_id: str | None,
) -> None:
    """Actualiza la fila compartida respetando el rol dueño de cada campo."""
    company_party.is_active = params.is_active
    # #1725: ``CompanyParty`` es una fila compartida por ambos roles. Un formulario
    # que no envía el campo fiscal no puede borrar la configuración del otro rol,
    # pero uno que lo envía vacío sí expresa la decisión de limpiarla.
    if params.tax_template_id is not None or is_new:
        company_party.tax_template_id = params.tax_template_id or None
    if params.default_tax_rule_id is not None or is_new:
        company_party.default_tax_rule_id = params.default_tax_rule_id or None
    # #1725: el formulario de proveedor no edita la lista de ventas del rol
    # cliente; en un tercero dual la configuración de proveedor debe conservarla.
    if role == "customer":
        company_party.default_price_list_id = default_price_list_id
    # La condición de pago pertenece a la fila compartida del tercero; solo se
    # toca cuando el formulario la envía (vacío = decisión explícita de limpiar).
    if params.payment_terms_id is not None or is_new:
        company_party.payment_terms_id = params.payment_terms_id or None
    company_party.allow_purchase_invoice_without_order = params.allow_purchase_invoice_without_order
    company_party.allow_purchase_invoice_without_receipt = params.allow_purchase_invoice_without_receipt
    if is_new or update_extended:
        company_party.default_cost_center = params.default_cost_center
        company_party.default_business_unit = params.default_business_unit
        company_party.block_overdue = params.block_overdue


def _upsert_party_account(
    party_id: str,
    company: str,
    receivable_account_id: str | None,
    payable_account_id: str | None,
) -> None:
    """Crea o actualiza las cuentas de control del tercero por compañía."""
    party_account = _party_account_record(party_id, company)
    if party_account is None:
        party_account = PartyAccount(party_id=party_id, company=company)
        database.session.add(party_account)
    party_account.receivable_account_id = receivable_account_id
    party_account.payable_account_id = payable_account_id


def upsert_party_company_settings(
    party_id: str,
    role: str,
    company: str,
    params: PartyCompanySettingsParams,
    *,
    update_extended: bool = False,
) -> None:
    """Crea o actualiza la configuracion de activacion del tercero por compania.

    El centro de costo, la unidad de negocio y el bloqueo por mora no forman
    parte del formulario básico; se conservan al actualizar salvo que el
    llamador pida explícitamente ``update_extended=True``.
    """
    receivable_account_id, payable_account_id = _resolved_party_account_ids(party_id, company, role, params)
    default_price_list_id = _validate_party_company_references(company, role, params)
    company_party = _party_company_record(party_id, company)
    is_new = company_party is None
    if is_new:
        company_party = CompanyParty(company=company, party_id=party_id)
        database.session.add(company_party)
    assert company_party is not None
    _apply_party_company_preferences(
        company_party,
        params,
        role=role,
        is_new=is_new,
        update_extended=update_extended,
        default_price_list_id=default_price_list_id,
    )
    _upsert_party_account(party_id, company, receivable_account_id, payable_account_id)
