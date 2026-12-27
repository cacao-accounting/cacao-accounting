# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios para notas de crédito y débito monetarias.

Las notas monetarias representan únicamente un ajuste de importe contra la
cuenta por cobrar o por pagar. No utilizan líneas de artículos ni generan
movimientos de inventario; esas operaciones corresponden a las devoluciones
físicas.
"""

from __future__ import annotations

import json

from datetime import date
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Any, Mapping

from sqlalchemy import select

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.audit_trail_service import log_create
from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.database import (
    Accounts,
    CompanyParty,
    Currency,
    DocumentRelation,
    DocumentTaxLine,
    DocumentTaxSummary,
    Entity,
    Party,
    PurchaseInvoice,
    SalesInvoice,
    database,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.document_flow.currency_resolver import company_functional_currency
from cacao_accounting.document_flow.validation import validate_currency_contract
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.document_flow.service import create_document_relation
from cacao_accounting.document_identifiers import assign_document_identifier
from cacao_accounting.fiscal_persistence_service import load_document_fiscal_lines
from cacao_accounting.i18n import _
from cacao_accounting.numbers import quantize_exchange_rate, quantize_scale
from cacao_accounting.contabilidad.default_accounts import get_company_default_accounts

SALES_MONETARY_TYPES = frozenset({"sales_credit_note", "sales_debit_note"})
PURCHASE_MONETARY_TYPES = frozenset({"purchase_credit_note", "purchase_debit_note"})
MONETARY_NOTE_TYPES = SALES_MONETARY_TYPES | PURCHASE_MONETARY_TYPES
CREDIT_NOTE_TYPES = frozenset({"sales_credit_note", "purchase_credit_note"})
DEBIT_NOTE_TYPES = frozenset({"sales_debit_note", "purchase_debit_note"})
INVOICE_TYPES = frozenset({"sales_invoice", "purchase_invoice"})

DOCUMENT_TYPE_LABELS = {
    "sales_credit_note": "Nota de Crédito de Venta",
    "sales_debit_note": "Nota de Débito de Venta",
    "purchase_credit_note": "Nota de Crédito de Compra",
    "purchase_debit_note": "Nota de Débito de Compra",
}


def is_monetary_note(document: Any) -> bool:
    """Indica si el documento es una nota monetaria sin líneas de artículo."""
    return bool(getattr(document, "is_monetary_adjustment", False))


def is_sales_note(document_type: str | None) -> bool:
    """Indica si un tipo documental pertenece a Ventas."""
    return str(document_type or "").startswith("sales_")


def is_credit_note(document_type: str | None) -> bool:
    """Indica si el tipo documental es una nota de crédito."""
    return str(document_type or "") in CREDIT_NOTE_TYPES


def invoice_model_for(document_type: str | None) -> type[SalesInvoice] | type[PurchaseInvoice]:
    """Devuelve el modelo físico de factura/nota para el módulo indicado."""
    return SalesInvoice if is_sales_note(document_type) else PurchaseInvoice


def _party_identifier(document: Any) -> str | None:
    """Devuelve el identificador del cliente o proveedor del documento."""
    return getattr(document, "customer_id", None) or getattr(document, "supplier_id", None)


def _note_total(document: Any) -> Decimal:
    """Devuelve el importe total firmado de una nota o factura."""
    return abs(Decimal(str(getattr(document, "grand_total", None) or "0")))


def _quantize_amount(value: Decimal, currency: str | None) -> Decimal:
    """Cuantiza un importe a la precisión de la moneda indicada."""
    if not currency:
        return value
    return quantize_currency_amount(value, currency)


def _conversion_rate(origin: str, destination: str, at_date: date) -> Decimal:
    """Resuelve la conversión histórica exigida para una aplicación monetaria."""
    if origin == destination:
        return Decimal("1")
    from cacao_accounting.document_flow.currency_resolver import CurrencyResolverError, resolve_conversion_rate

    try:
        rate = resolve_conversion_rate(origin, destination, at_date)
    except CurrencyResolverError as exc:
        raise ValueError(str(exc)) from exc
    if rate <= 0:
        raise ValueError(_("El tipo de cambio debe ser mayor que cero."))
    return rate


def _decimal_from_form(values: Mapping[str, Any], key: str) -> Decimal:
    """Convierte un valor de formulario a Decimal controlando errores."""
    raw = str(values.get(key) or "").strip().replace(",", "")
    if not raw:
        raise ValueError(_("Debe indicar un monto mayor que cero."))
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(_("El monto indicado no es válido.")) from exc
    if not value.is_finite() or value <= 0:
        raise ValueError(_("Debe indicar un monto mayor que cero."))
    return value


def _parse_posting_date(raw: str | None) -> date:
    """Valida la fecha contable de la nota."""
    if not raw:
        raise ValueError(_("Debe indicar la fecha de contabilización."))
    try:
        return date.fromisoformat(str(raw))
    except ValueError as exc:
        raise ValueError(_("La fecha de contabilización es inválida.")) from exc


def discount_account_field(document_type: str | None) -> str:
    """Devuelve el campo de cuenta predeterminada de descuento."""
    return "sales_discount_account_id" if is_sales_note(document_type) else "purchase_discount_account_id"


def default_discount_account_id(company: str | None, document_type: str | None) -> str | None:
    """Obtiene la cuenta predeterminada de descuento de la compañía."""
    if not company:
        return None
    defaults = get_company_default_accounts(company)
    if defaults is None:
        return None
    return getattr(defaults, discount_account_field(document_type), None)


def can_edit_note_account(user_id: str | None) -> bool:
    """Indica si el usuario tiene permiso de Contabilidad para editar cuentas."""
    if not user_id:
        return False
    module_id = obtener_id_modulo_por_nombre("accounting")
    if not module_id:
        return False
    try:
        permissions = Permisos(modulo=module_id, usuario=user_id)
    except Exception:  # pragma: no cover - permisos defectuosos se rechazan cerrando
        return False
    return bool(permissions.administrador or permissions.editar)


def _validated_account(company: str, account_id: str | None) -> Accounts:
    """Valida que la cuenta sea una cuenta hoja activa de la compañía."""
    if not account_id:
        raise ValueError(_("No hay una cuenta de descuento configurada para la compañía."))
    account = database.session.get(Accounts, account_id)
    if account is None or str(account.entity) != str(company):
        raise ValueError(_("La cuenta de descuento no pertenece a la compañía."))
    if not account.active or not account.enabled or account.group:
        raise ValueError(_("La cuenta de descuento debe estar activa, habilitada y ser una cuenta hoja."))
    return account


def resolve_discount_account(
    company: str,
    document_type: str,
    requested_account_id: str | None,
    user_id: str | None,
) -> Accounts:
    """Resuelve la cuenta de descuento respetando el permiso de Contabilidad."""
    default_id = default_discount_account_id(company, document_type)
    requested = (requested_account_id or "").strip() or None
    if requested and requested != default_id:
        if not can_edit_note_account(user_id):
            raise ValueError(_("Solo un usuario con acceso a Contabilidad puede cambiar la cuenta de descuento."))
        return _validated_account(company, requested)
    return _validated_account(company, requested or default_id)


def _normalize_party_id(party_type: str, values: Mapping[str, Any]) -> str | None:
    """Obtiene el tercero del formulario según el tipo de operación."""
    keys = (
        ("customer_id", "party_id", "supplier_id") if party_type == "customer" else ("supplier_id", "party_id", "customer_id")
    )
    for key in keys:
        value = values.get(key)
        if value:
            return str(value).strip()
    return None


def _validate_party(party_type: str, party_id: str | None, company: str) -> Party:
    """Valida el cliente o proveedor mediante los servicios canónicos."""
    if party_type == "customer":
        from cacao_accounting.ventas.services import _validated_customer

        party = _validated_customer(party_id, company)
    else:
        from cacao_accounting.compras.services import _validated_purchase_supplier

        party = _validated_purchase_supplier(party_id, company)
    if not party:
        raise ValueError(_("Debe indicar el tercero de la nota."))
    return party


def _validate_currency(currency: str | None) -> str:
    """Exige una moneda activa configurada."""
    code = str(currency or "").strip()
    if not code:
        raise ValueError(_("La nota requiere una moneda transaccional explícita."))
    row = database.session.execute(select(Currency).filter_by(code=code)).scalar_one_or_none()
    if row is None or getattr(row, "active", True) is False:
        raise ValueError(_("La moneda seleccionada no existe o está inactiva."))
    return code


def _exchange_rate(document_type: str, company: str, posting_date: date, currency: str) -> Decimal:
    """Resuelve la tasa de cambio de la nota con los helpers del módulo."""
    base_currency = company_functional_currency(company)
    if not base_currency:
        raise ValueError(_("La compañía requiere una moneda funcional configurada."))
    if currency == base_currency:
        return Decimal("1")
    if is_sales_note(document_type):
        from cacao_accounting.ventas.services import _sales_exchange_rate

        rate = _sales_exchange_rate(company, posting_date, currency)
    else:
        from cacao_accounting.compras.services import _purchase_exchange_rate

        rate = _purchase_exchange_rate(company, posting_date, currency)
    return quantize_exchange_rate(rate)


def get_open_invoices(
    company: str,
    party_type: str,
    party_id: str | None,
    currency: str | None = None,
) -> list[dict[str, Any]]:
    """Devuelve las facturas abiertas del tercero para aplicar una nota."""
    if not company or not party_id:
        return []
    model = SalesInvoice if party_type == "customer" else PurchaseInvoice
    party_field = model.customer_id if party_type == "customer" else model.supplier_id
    invoice_type = "sales_invoice" if party_type == "customer" else "purchase_invoice"
    query = (
        select(model)
        .where(model.company == company)
        .where(model.document_type == invoice_type)
        .where(model.docstatus == 1)
        .where(party_field == party_id)
        .order_by(model.posting_date, model.id)
    )
    rows: list[dict[str, Any]] = []
    for invoice in database.session.execute(query).scalars():
        document_currency = str(invoice.transaction_currency or "")
        outstanding = compute_outstanding_amount(invoice)
        if outstanding <= 0:
            continue
        rows.append(
            {
                "id": str(invoice.id),
                "document_no": invoice.document_no or str(invoice.id),
                "posting_date": invoice.posting_date.isoformat() if invoice.posting_date else "",
                "currency": document_currency,
                "grand_total": _quantize_amount(_note_total(invoice), document_currency),
                "outstanding_amount": _quantize_amount(outstanding, document_currency),
                "document_type": invoice.document_type,
            }
        )
    return rows


def _invoice_tax_components(invoice: Any, document_type: str) -> list[dict[str, Any]]:
    """Extrae las líneas fiscales de la factura origen para prorratear la nota."""
    invoice_type = str(invoice.document_type or "")
    if invoice_type not in INVOICE_TYPES:
        invoice_type = "sales_invoice" if is_sales_note(document_type) else "purchase_invoice"
    lines = load_document_fiscal_lines(invoice_type, str(invoice.id))
    components: list[dict[str, Any]] = []
    for line in lines:
        amount = abs(Decimal(str(line.amount or "0")))
        if not bool(getattr(line, "affects_document_total", True)):
            continue
        if amount > 0 and not line.account_id:
            raise ValueError(_("La factura no conserva el detalle fiscal necesario para heredar sus impuestos."))
        components.append(
            {
                "rule_id": line.rule_id,
                "concept": line.concept,
                "tax_type": line.tax_type,
                "calculation_method": line.calculation_method,
                "base_amount": abs(Decimal(str(line.base_amount or "0"))),
                "rate": Decimal(str(line.rate or "0")),
                "amount": amount,
                "accounting_treatment": line.accounting_treatment or "separate_tax_account",
                "account_id": line.account_id,
                "included_in_price": line.included_in_price,
                "notes": line.notes,
                "metadata_json": line.metadata_json,
                "rule_snapshot_json": line.rule_snapshot_json,
                "source_payload_json": line.source_payload_json,
            }
        )
    if components:
        return components
    tax_total = abs(Decimal(str(getattr(invoice, "tax_total", None) or "0")))
    if tax_total <= 0:
        return []
    raise ValueError(_("La factura no conserva el detalle fiscal necesario para heredar sus impuestos."))


def _allocation_tax_components(
    invoice: Any,
    invoice_amount: Decimal,
    note_currency: str,
    invoice_to_note_rate: Decimal,
    document_type: str,
) -> tuple[list[dict[str, Any]], Decimal]:
    """Prorratea los impuestos de la factura según el monto aplicado."""
    invoice_grand_total = abs(Decimal(str(getattr(invoice, "grand_total", None) or "0")))
    components = _invoice_tax_components(invoice, document_type)
    if invoice_grand_total <= 0 or not components:
        return [], Decimal("0")
    if invoice_amount > invoice_grand_total:
        raise ValueError(_("El monto de la nota no puede exceder el total de la factura origen."))
    ratio = invoice_amount / invoice_grand_total
    scaled: list[dict[str, Any]] = []
    tax_total = Decimal("0")
    for component in components:
        amount = _quantize_amount(component["amount"] * ratio * invoice_to_note_rate, note_currency)
        item = dict(component)
        item["amount"] = amount
        item["base_amount"] = _quantize_amount(component["base_amount"] * ratio * invoice_to_note_rate, note_currency)
        scaled.append(item)
        tax_total += -amount if item.get("tax_type") in {"withholding", "deduction"} else amount
    note_amount = _quantize_amount(invoice_amount * invoice_to_note_rate, note_currency)
    if tax_total > note_amount:
        raise ValueError(_("Los impuestos de la nota no pueden exceder el monto total."))
    return scaled, _quantize_amount(tax_total, note_currency)


def _aggregate_tax_components(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Agrupa líneas fiscales equivalentes de varias facturas."""
    aggregated: dict[tuple[Any, ...], dict[str, Any]] = {}
    for component in components:
        key = (
            component.get("concept"),
            component.get("tax_type"),
            component.get("calculation_method"),
            str(component.get("account_id") or ""),
            str(component.get("rate") or "0"),
            component.get("accounting_treatment"),
            bool(component.get("included_in_price", False)),
            component.get("rule_snapshot_json"),
        )
        current = aggregated.get(key)
        if current is None:
            aggregated[key] = dict(component)
            continue
        current["amount"] = current["amount"] + component["amount"]
        current["base_amount"] = current["base_amount"] + component["base_amount"]
    return list(aggregated.values())


def _persist_note_tax_snapshot(
    note: Any,
    document_type: str,
    company: str,
    currency: str,
    amount: Decimal,
    tax_components: list[dict[str, Any]],
    tax_total: Decimal,
) -> None:
    """Persist the prorated tax snapshot of the monetary note."""
    if not tax_components:
        return
    summary = DocumentTaxSummary(
        company=company,
        document_type=document_type,
        document_id=str(note.id),
        currency=currency,
        subtotal=_quantize_amount(amount - tax_total, currency),
        document_tax_total=sum(
            (row["amount"] for row in tax_components if row.get("tax_type") not in {"withholding", "deduction"}), Decimal("0")
        ),
        capitalizable_tax_total=Decimal("0"),
        separate_tax_total=sum(
            (row["amount"] for row in tax_components if row.get("tax_type") not in {"withholding", "deduction"}), Decimal("0")
        ),
        withholding_total=sum(
            (row["amount"] for row in tax_components if row.get("tax_type") in {"withholding", "deduction"}), Decimal("0")
        ),
        grand_total=amount,
    )
    database.session.add(summary)
    database.session.flush()
    for index, component in enumerate(_aggregate_tax_components(tax_components)):
        database.session.add(
            DocumentTaxLine(
                document_tax_summary_id=summary.id,
                line_index=index,
                rule_id=component.get("rule_id"),
                concept=component.get("concept") or "Impuesto",
                tax_type=component.get("tax_type") or "percentage",
                calculation_method=component.get("calculation_method") or "manual",
                base_amount=quantize_scale(component.get("base_amount") or Decimal("0"), 9),
                rate=quantize_scale(component.get("rate") or Decimal("0"), 9),
                amount=_quantize_amount(component["amount"], currency),
                accounting_treatment=component.get("accounting_treatment") or "separate_tax_account",
                account_id=component.get("account_id"),
                affects_inventory=False,
                affects_document_total=True,
                affects_settlement=False,
                included_in_price=bool(component.get("included_in_price", False)),
                notes=component.get("notes"),
                metadata_json=component.get("metadata_json"),
                rule_snapshot_json=component.get("rule_snapshot_json"),
                source_payload_json=component.get("source_payload_json"),
            )
        )


def _allocation_rows_from_form(
    values: Mapping[str, Any],
) -> list[tuple[str, Decimal]]:
    """Lee los montos a aplicar por factura desde los campos del formulario."""
    allocations: list[tuple[str, Decimal]] = []
    for key in values.keys():
        if not key.startswith("allocation_"):
            continue
        invoice_id = str(key[len("allocation_") :]).strip()
        if not invoice_id:
            continue
        raw = str(values.get(key) or "").strip().replace(",", "")
        if not raw:
            continue
        try:
            amount = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError(_("El monto aplicado a la factura no es válido.")) from exc
        if not amount.is_finite() or amount < 0:
            raise ValueError(_("El monto aplicado a la factura no es válido."))
        if amount > 0:
            allocations.append((invoice_id, amount))
    return allocations


def _form_source_and_company(
    document_type: str,
    company_codes: set[str],
    values: Mapping[str, Any],
    from_invoice_id: str | None,
) -> tuple[Any, str]:
    """Resuelve la factura origen y la compañía autorizada del formulario."""
    source_invoice = None
    if from_invoice_id:
        source_invoice = database.session.get(invoice_model_for(document_type), str(from_invoice_id))
    if source_invoice is not None and str(source_invoice.company) not in company_codes:
        source_invoice = None
    company = str(values.get("company") or (source_invoice.company if source_invoice else "") or "").strip()
    if company_codes:
        if company not in company_codes:
            company = str(source_invoice.company) if source_invoice is not None else sorted(company_codes)[0]
    else:
        company = ""
    return source_invoice, company


def _form_company_choices(company_codes: set[str]) -> list[tuple[str, str]]:
    """Carga las compañías disponibles del formulario."""
    rows = database.session.execute(
        select(Entity).where(Entity.code.in_(sorted(company_codes))).order_by(Entity.code)
    ).scalars()
    return [(entity.code, entity.name or entity.company_name) for entity in rows]


def _form_party_choices(company: str, party_type: str) -> list[tuple[str, str]]:
    """Carga los terceros activos del tipo indicado para la compañía."""
    if not company:
        return []
    role_field = Party.is_customer if party_type == "customer" else Party.is_supplier
    query = (
        select(Party)
        .join(CompanyParty, CompanyParty.party_id == Party.id)
        .where(CompanyParty.company == company)
        .where(CompanyParty.is_active.is_(True))
        .where(role_field.is_(True))
        .where(Party.is_active.is_(True))
        .order_by(Party.name)
    )
    return [
        (str(party.id), f"{party.code or ''} - {party.name}".strip(" -"))
        for party in database.session.execute(query).scalars()
    ]


def _form_currency_choices() -> list[tuple[str, str]]:
    """Carga las monedas activas disponibles."""
    rows = database.session.execute(select(Currency).where(Currency.active.is_(True)).order_by(Currency.code)).scalars()
    return [(row.code, f"{row.code} - {row.name}") for row in rows]


def _form_account_context(
    company: str,
    document_type: str,
    values: Mapping[str, Any],
    user_id: str | None,
) -> dict[str, Any]:
    """Resuelve la cuenta de descuento y sus opciones editables."""
    can_edit_account = can_edit_note_account(user_id)
    default_account_id = default_discount_account_id(company, document_type)
    account_rows: list[Accounts] = []
    if company and can_edit_account:
        account_rows = list(
            database.session.execute(
                select(Accounts)
                .where(Accounts.entity == company)
                .where(Accounts.active.is_(True))
                .where(Accounts.enabled.is_(True))
                .where(Accounts.group.is_(False))
                .order_by(Accounts.code)
            ).scalars()
        )
    selected_account = str(values.get("adjustment_account_id") or default_account_id or "").strip()
    default_account = database.session.get(Accounts, default_account_id) if default_account_id else None
    return {
        "can_edit_account": can_edit_account,
        "default_account_id": default_account_id or "",
        "selected_account": selected_account,
        "account_choices": [(str(account.id), f"{account.code} - {account.name}") for account in account_rows],
        "default_account_label": f"{default_account.code} - {default_account.name}" if default_account else "",
    }


def _form_invoice_choices(
    company: str,
    party_type: str,
    party_id: str | None,
    currency: str | None,
    source_invoice: Any,
) -> list[dict[str, Any]]:
    """Devuelve facturas abiertas incluyendo la factura origen si aplica."""
    invoices = get_open_invoices(company, party_type, party_id, currency)
    if source_invoice is None or any(row["id"] == str(source_invoice.id) for row in invoices):
        return invoices
    source_outstanding = compute_outstanding_amount(source_invoice)
    invoices.insert(
        0,
        {
            "id": str(source_invoice.id),
            "document_no": source_invoice.document_no or str(source_invoice.id),
            "posting_date": source_invoice.posting_date.isoformat() if source_invoice.posting_date else "",
            "currency": str(source_invoice.transaction_currency or ""),
            "grand_total": _note_total(source_invoice),
            "outstanding_amount": source_outstanding,
            "document_type": source_invoice.document_type,
        },
    )
    return invoices


def _choice_label(choices: list[tuple[str, str]], selected: str) -> str:
    """Devuelve la etiqueta visible de la opción seleccionada."""
    for value, label in choices:
        if value == selected:
            return label
    return ""


def _resolve_note_party_id(values: Mapping[str, Any], party_field: str, source_invoice: Any) -> str:
    """Resuelve el tercero preservando el campo visible y compatibilidad."""
    source_party = getattr(source_invoice, party_field, None) if source_invoice else ""
    return str(values.get("party_id") or values.get(party_field) or source_party or "").strip()


def _resolve_note_currency(values: Mapping[str, Any], source_invoice: Any, company: str) -> str:
    """Resuelve la moneda de la nota con respaldo al origen y moneda funcional."""
    source_currency = getattr(source_invoice, "transaction_currency", None) if source_invoice else None
    return str(values.get("currency") or source_currency or company_functional_currency(company) or "").strip()


def prepare_form_context(
    *,
    document_type: str,
    company_codes: set[str],
    party_type: str,
    values: Mapping[str, Any],
    from_invoice_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Prepara el contexto del formulario de nota monetaria."""
    source_invoice, company = _form_source_and_company(document_type, company_codes, values, from_invoice_id)
    party_field = "customer_id" if party_type == "customer" else "supplier_id"
    party_id = _resolve_note_party_id(values, party_field, source_invoice)
    currency = _resolve_note_currency(values, source_invoice, company)
    account_context = _form_account_context(company, document_type, values, user_id)
    invoices = _form_invoice_choices(company, party_type, party_id or None, currency or None, source_invoice)
    parties = _form_party_choices(company, party_type)
    currencies = _form_currency_choices()
    selected_party_label = _choice_label(parties, party_id)
    selected_currency_label = _choice_label(currencies, currency)
    from cacao_accounting.document_identifiers import get_active_naming_series

    series_entity_type = "sales_invoice" if is_sales_note(document_type) else "purchase_invoice"
    naming_series_choices = [
        (str(series.id), f"{series.name} ({series.prefix_template})")
        for series in get_active_naming_series(entity_type=series_entity_type, company=company)
    ]
    return {
        "document_type": document_type,
        "document_label": DOCUMENT_TYPE_LABELS.get(document_type, document_type),
        "is_credit": is_credit_note(document_type),
        "is_sales": is_sales_note(document_type),
        "party_type": party_type,
        "party_field": party_field,
        "companies": _form_company_choices(company_codes),
        "parties": parties,
        "currencies": currencies,
        "selected_company": company,
        "selected_party": party_id,
        "selected_party_label": selected_party_label,
        "selected_currency": currency,
        "selected_currency_label": selected_currency_label,
        "naming_series_choices": naming_series_choices,
        "selected_naming_series": str(values.get("naming_series") or ""),
        "posting_date": str(values.get("posting_date") or date.today().isoformat()),
        "amount": str(values.get("amount") or "").strip(),
        "remarks": str(values.get("remarks") or ""),
        "invoices": invoices,
        "allocations": {row["id"]: str(values.get(f"allocation_{row['id']}") or "") for row in invoices},
        "from_invoice_id": str(from_invoice_id or ""),
        "independent_taxes": str(values.get("independent_taxes") or "[]"),
        "tax_accounts": list(
            database.session.execute(
                select(Accounts)
                .where(
                    Accounts.entity == company,
                    Accounts.active.is_(True),
                    Accounts.enabled.is_(True),
                    Accounts.group.is_(False),
                )
                .order_by(Accounts.code)
            ).scalars()
        ),
        **account_context,
    }


def _validated_note_company(values: Mapping[str, Any]) -> str:
    """Valida la compañía activa de la nota monetaria."""
    company = str(values.get("company") or "").strip()
    if not company:
        raise ValueError(_("Debe indicar la compañía de la nota."))
    entity = database.session.execute(select(Entity).filter_by(code=company)).scalar_one_or_none()
    if entity is None or not entity.enabled:
        raise ValueError(_("La compañía indicada no existe o está inactiva."))
    return company


def _resolve_note_header(
    document_type: str,
    values: Mapping[str, Any],
    user_id: str | None,
) -> dict[str, Any]:
    """Valida la cabecera de una nota monetaria."""
    company = _validated_note_company(values)
    party_type = "customer" if is_sales_note(document_type) else "supplier"
    party_id = _normalize_party_id(party_type, values)
    party = _validate_party(party_type, party_id, company)
    posting_date = _parse_posting_date(values.get("posting_date"))
    currency = _validate_currency(
        values.get("currency") or values.get("transaction_currency") or company_functional_currency(company)
    )
    base_currency = company_functional_currency(company)
    if not base_currency:
        raise ValueError(_("La compañía requiere una moneda funcional configurada."))
    amount = _quantize_amount(_decimal_from_form(values, "amount"), currency)
    if amount <= 0:
        raise ValueError(_("Debe indicar un monto mayor que cero."))
    account = resolve_discount_account(company, document_type, values.get("adjustment_account_id"), user_id)
    return {
        "company": company,
        "party_type": party_type,
        "party_id": party_id,
        "party": party,
        "posting_date": posting_date,
        "currency": currency,
        "base_currency": base_currency,
        "exchange_rate": _exchange_rate(document_type, company, posting_date, currency),
        "amount": amount,
        "account": account,
    }


def _validated_allocation_invoice(
    document_type: str,
    invoice: Any,
    *,
    company: str,
    party_id: str | None,
    allocation_amount: Decimal,
) -> Decimal:
    """Valida una factura destino y devuelve el monto cuantizado."""
    invoice_type = "sales_invoice" if is_sales_note(document_type) else "purchase_invoice"
    if invoice is None:
        raise ValueError(_("La factura seleccionada no existe."))
    if str(invoice.company) != company:
        raise ValueError(_("La factura seleccionada pertenece a otra compañía."))
    if str(invoice.document_type or "") != invoice_type or getattr(invoice, "docstatus", 0) != 1:
        raise ValueError(_("Solo se pueden aplicar notas monetarias a facturas aprobadas."))
    if str(_party_identifier(invoice) or "") != str(party_id):
        raise ValueError(_("La factura seleccionada no pertenece al tercero de la nota."))
    invoice_currency = str(invoice.transaction_currency or "")
    if not invoice_currency:
        raise ValueError(_("La factura requiere una moneda transaccional explícita."))
    amount = _quantize_amount(allocation_amount, invoice_currency)
    if is_credit_note(document_type) and amount > compute_outstanding_amount(invoice):
        raise ValueError(_("El monto aplicado excede el saldo pendiente de la factura."))
    return amount


def _collect_note_allocations(
    document_type: str,
    values: Mapping[str, Any],
    header: dict[str, Any],
) -> tuple[list[tuple[Any, Decimal, Decimal, Decimal]], list[dict[str, Any]], Decimal]:
    """Valida las aplicaciones de la nota y prorratea sus impuestos."""
    invoice_model = invoice_model_for(document_type)
    validated: list[tuple[Any, Decimal, Decimal, Decimal]] = []
    tax_components: list[dict[str, Any]] = []
    tax_total = Decimal("0")
    total_allocated = Decimal("0")
    for invoice_id, raw_amount in _allocation_rows_from_form(values):
        if not is_credit_note(document_type):
            raise ValueError(_("Solo se pueden compensar documentos de saldo contrario."))
        invoice = database.session.get(invoice_model, invoice_id)
        allocation_amount = _validated_allocation_invoice(
            document_type,
            invoice,
            company=header["company"],
            party_id=header["party_id"],
            allocation_amount=raw_amount,
        )
        invoice_currency = str(invoice.transaction_currency or "")
        invoice_to_note_rate = _conversion_rate(invoice_currency, header["currency"], header["posting_date"])
        note_amount = _quantize_amount(allocation_amount * invoice_to_note_rate, header["currency"])
        total_allocated += note_amount
        if total_allocated > header["amount"]:
            raise ValueError(_("El monto aplicado no puede exceder el monto total de la nota."))
        components, component_tax_total = _allocation_tax_components(
            invoice, allocation_amount, header["currency"], invoice_to_note_rate, document_type
        )
        tax_components.extend(components)
        tax_total += component_tax_total
        validated.append((invoice, allocation_amount, note_amount, invoice_to_note_rate))
    tax_total = _quantize_amount(tax_total, header["currency"])
    if tax_total > header["amount"]:
        raise ValueError(_("Los impuestos de la nota no pueden exceder el monto total."))
    return validated, tax_components, tax_total


def _independent_note_taxes(
    document_type: str, values: Mapping[str, Any], header: dict[str, Any]
) -> tuple[list[dict[str, Any]], Decimal]:
    """Calculate explicitly captured taxes without selecting company tax rules."""
    from cacao_accounting.fiscal_resolution_service import calculate_document_fiscal_result, manual_tax_rules_from_payload

    raw = values.get("independent_taxes") or "[]"
    try:
        payload = json.loads(str(raw))
    except (TypeError, ValueError) as exc:
        raise ValueError(_("La configuración fiscal de la nota es inválida.")) from exc
    if not isinstance(payload, list):
        raise ValueError(_("La configuración fiscal de la nota es inválida."))
    components = []
    for index, line in enumerate(payload):
        if not isinstance(line, dict):
            raise ValueError(_("La configuración fiscal de la nota es inválida."))
        account = _validated_account(header["company"], line.get("account_id"))
        rule_payload = {
            "manual": True,
            "concept": str(line.get("concept") or "Impuesto"),
            "base_amount": line.get("base_amount"),
            "rate": line.get("rate"),
            "calculation_method": str(line.get("calculation_method") or "percentage"),
            "tax_type": str(line.get("tax_type") or "tax"),
            "amount": line.get("amount"),
            "account_id": account.id,
        }
        event = "sales_invoice_confirmed" if is_sales_note(document_type) else "purchase_invoice_confirmed"
        result = calculate_document_fiscal_result(
            SimpleNamespace(
                document_type=document_type,
                company=header["company"],
                posting_date=header["posting_date"],
                transaction_currency=header["currency"],
                base_currency=header["base_currency"],
            ),
            [],
            company=header["company"],
            rules=[],
            extra_rules=manual_tax_rules_from_payload([rule_payload], event, start_order=index + 1),
            base_amount=header["amount"],
        )
        if result.errors:
            raise ValueError("; ".join(result.errors))
        for fiscal_line in result.tax_lines:
            components.append(
                {
                    "concept": fiscal_line.concept,
                    "base_amount": fiscal_line.base_amount,
                    "rate": fiscal_line.rate,
                    "amount": fiscal_line.amount,
                    "account_id": account.id,
                    "calculation_method": fiscal_line.calculation_method,
                    "tax_type": fiscal_line.type,
                    "accounting_treatment": "separate_tax_account",
                }
            )
    total = _quantize_amount(
        sum(
            (-line["amount"] if line["tax_type"] in {"withholding", "deduction"} else line["amount"] for line in components),
            Decimal("0"),
        ),
        header["currency"],
    )
    if total > header["amount"]:
        raise ValueError(_("Los impuestos de la nota no pueden exceder el monto total."))
    return components, total


def _build_monetary_note(
    document_type: str,
    header: dict[str, Any],
    values: Mapping[str, Any],
    tax_total: Decimal,
) -> SalesInvoice | PurchaseInvoice:
    """Instancia el encabezado de la nota monetaria."""
    amount = header["amount"]
    base_amount = _quantize_amount(amount - tax_total, header["currency"])
    base_total_base = _quantize_amount(base_amount * header["exchange_rate"], header["base_currency"])
    base_grand_total = _quantize_amount(amount * header["exchange_rate"], header["base_currency"])
    common = {
        "company": header["company"],
        "posting_date": header["posting_date"],
        "document_type": document_type,
        "is_return": is_credit_note(document_type),
        "is_monetary_adjustment": True,
        "adjustment_account_id": header["account"].id,
        "remarks": str(values.get("remarks") or "").strip() or None,
        "transaction_currency": header["currency"],
        "base_currency": header["base_currency"],
        "exchange_rate": header["exchange_rate"],
        "total": base_amount,
        "base_total": base_total_base,
        "tax_total": tax_total,
        "grand_total": amount,
        "base_grand_total": base_grand_total,
        "outstanding_amount": amount,
        "base_outstanding_amount": base_grand_total,
        "docstatus": 0,
    }
    if is_sales_note(document_type):
        return SalesInvoice(
            **common,
            customer_id=header["party"].id,
            customer_name=header["party"].name,
            update_inventory=False,
            defer_delivery=False,
        )
    return PurchaseInvoice(
        **common,
        supplier_id=header["party"].id,
        supplier_name=header["party"].name,
        credit_note_type="monetary_adjustment" if is_credit_note(document_type) else None,
    )


def _create_note_allocation_relations(
    note: SalesInvoice | PurchaseInvoice,
    document_type: str,
    allocations: list[tuple[Any, Decimal, Decimal, Decimal]],
) -> None:
    """Registra las relaciones de aplicación de la nota a sus facturas."""
    invoice_type = "sales_invoice" if is_sales_note(document_type) else "purchase_invoice"
    relation_type = "monetary_credit_allocation" if is_credit_note(document_type) else "monetary_note_origin"
    for invoice, invoice_amount, note_amount, invoice_to_note_rate in allocations:
        create_document_relation(
            source_type=str(invoice.document_type or invoice_type),
            source_id=str(invoice.id),
            source_item_id=None,
            target_type=document_type,
            target_id=str(note.id),
            target_item_id=None,
            qty=Decimal("1"),
            rate=invoice_to_note_rate,
            amount=invoice_amount if is_credit_note(document_type) else Decimal("0"),
            relation_type=relation_type,
            metadata_json=_note_allocation_metadata(
                note,
                invoice,
                invoice_amount=invoice_amount,
                note_amount=note_amount,
                invoice_to_note_rate=invoice_to_note_rate,
                application_date=note.posting_date,
            ),
        )


def _note_allocation_metadata(
    note: SalesInvoice | PurchaseInvoice,
    invoice: SalesInvoice | PurchaseInvoice,
    *,
    invoice_amount: Decimal,
    note_amount: Decimal,
    invoice_to_note_rate: Decimal,
    application_date: date,
    application_key: str | None = None,
    reconciliation_id: str | None = None,
) -> str:
    """Serializa evidencia completa de una aplicación de nota monetaria."""
    return json.dumps(
        {
            "monetary_note_allocation": True,
            "application_key": application_key,
            "application_date": application_date.isoformat(),
            "invoice_currency": str(invoice.transaction_currency or ""),
            "invoice_amount": str(invoice_amount),
            "note_currency": str(note.transaction_currency or ""),
            "note_amount": str(note_amount),
            "invoice_to_note_rate": str(invoice_to_note_rate),
            "reconciliation_id": reconciliation_id,
        },
        sort_keys=True,
    )


def create_monetary_note(
    document_type: str,
    values: Mapping[str, Any],
    user_id: str | None,
) -> SalesInvoice | PurchaseInvoice:
    """Crea una nota monetaria con sus aplicaciones y snapshot fiscal."""
    if document_type not in MONETARY_NOTE_TYPES:
        raise ValueError(_("El tipo de documento no corresponde a una nota monetaria."))
    header = _resolve_note_header(document_type, values, user_id)
    allocations, tax_components, tax_total = _collect_note_allocations(document_type, values, header)
    source_id = str(values.get("from_invoice") or "").strip()
    source_invoice = None
    if source_id:
        source_invoice = database.session.get(invoice_model_for(document_type), source_id)
        _validated_allocation_invoice(
            document_type,
            source_invoice,
            company=header["company"],
            party_id=header["party_id"],
            allocation_amount=Decimal("0"),
        )
        rate = _conversion_rate(str(source_invoice.transaction_currency), header["currency"], header["posting_date"])
        tax_components, tax_total = _allocation_tax_components(
            source_invoice, header["amount"] / rate, header["currency"], rate, document_type
        )
    elif not allocations:
        tax_components, tax_total = _independent_note_taxes(document_type, values, header)
    note = _build_monetary_note(document_type, header, values, tax_total)
    database.session.add(note)
    database.session.flush()
    assign_document_identifier(
        document=note,
        entity_type="sales_invoice" if is_sales_note(document_type) else "purchase_invoice",
        posting_date_raw=header["posting_date"],
        naming_series_id=values.get("naming_series") or None,
    )
    _persist_note_tax_snapshot(
        note,
        document_type,
        header["company"],
        header["currency"],
        header["amount"],
        tax_components,
        tax_total,
    )
    _create_note_allocation_relations(note, document_type, allocations)
    if source_invoice is not None:
        create_document_relation(
            source_type=str(source_invoice.document_type),
            source_id=str(source_invoice.id),
            source_item_id=None,
            target_type=document_type,
            target_id=str(note.id),
            target_item_id=None,
            qty=Decimal("1"),
            rate=Decimal("1"),
            amount=Decimal("0"),
            relation_type="monetary_note_origin",
        )
    note = _refresh_note_amounts(note)
    log_create(note)
    database.session.flush()
    return note


def _refresh_note_amounts(note: SalesInvoice | PurchaseInvoice) -> SalesInvoice | PurchaseInvoice:
    """Actualiza los saldos cacheados de la nota luego de sus relaciones."""
    from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

    refresh_outstanding_amount_cache(note)
    return note


def _validate_note_relation_identity(
    note: SalesInvoice | PurchaseInvoice,
    invoice: SalesInvoice | PurchaseInvoice,
) -> str:
    """Valida que nota y factura sean compatibles para aplicar el ajuste."""
    if not is_monetary_note(note):
        raise ValueError(_("El documento no es una nota monetaria."))
    if getattr(note, "docstatus", 0) != 1:
        raise ValueError(_("La nota monetaria debe estar aprobada para aplicarse."))
    if not is_credit_note(str(note.document_type or "")):
        raise ValueError(_("Solo se pueden compensar documentos de saldo contrario."))
    target_types = INVOICE_TYPES | DEBIT_NOTE_TYPES
    if str(getattr(invoice, "document_type", "") or "") not in target_types:
        raise ValueError(_("La nota monetaria solo puede aplicarse a facturas."))
    if getattr(invoice, "docstatus", 0) != 1 or is_sales_note(note.document_type) != is_sales_note(invoice.document_type):
        raise ValueError(_("Solo se pueden compensar documentos aprobados del mismo módulo."))
    if str(note.company) != str(invoice.company):
        raise ValueError(_("La nota y la factura deben pertenecer a la misma compañía."))
    if str(_party_identifier(note) or "") != str(_party_identifier(invoice) or ""):
        raise ValueError(_("La nota y la factura deben pertenecer al mismo tercero."))
    return str(note.document_type or "")


def _validate_note_application_amounts(
    note: SalesInvoice | PurchaseInvoice,
    invoice: SalesInvoice | PurchaseInvoice,
    amount: Decimal,
    document_type: str,
    allocation_date: date | None,
) -> tuple[Decimal, Decimal, Decimal, date]:
    """Valida montos en ambas monedas y resuelve la tasa de la aplicación."""
    invoice_currency = str(invoice.transaction_currency or "")
    note_currency = str(note.transaction_currency or "")
    application_date = allocation_date or date.today()
    if application_date < max(note.posting_date, invoice.posting_date):
        raise ValueError(_("La fecha de aplicación no puede ser anterior a los documentos."))
    raw_amount = Decimal(str(amount))
    if not raw_amount.is_finite() or raw_amount <= 0:
        raise ValueError(_("El monto aplicado debe ser mayor que cero."))
    invoice_amount = _quantize_amount(raw_amount, invoice_currency)
    invoice_to_note_rate = _conversion_rate(invoice_currency, note_currency, application_date)
    note_amount = _quantize_amount(invoice_amount * invoice_to_note_rate, note_currency)
    if note_amount <= 0:
        raise ValueError(_("El monto convertido debe ser mayor que cero."))
    if note_amount > compute_outstanding_amount(note, as_of_date=application_date):
        raise ValueError(_("El monto aplicado excede el saldo disponible de la nota."))
    if is_credit_note(document_type):
        if invoice_amount > compute_outstanding_amount(invoice, as_of_date=application_date):
            raise ValueError(_("El monto aplicado excede el saldo pendiente de la factura."))
    return invoice_amount, note_amount, invoice_to_note_rate, application_date


def apply_monetary_note_to_invoice(
    note: SalesInvoice | PurchaseInvoice,
    invoice: SalesInvoice | PurchaseInvoice,
    amount: Decimal,
    *,
    allocation_date: date | None = None,
    application_key: str | None = None,
    reconciliation_id: str | None = None,
) -> DocumentRelation:
    """Aplica una nota monetaria abierta contra una factura del mismo tercero."""
    from cacao_accounting.document_flow.service import get_document_fresh, lock_document_flow_document
    from cacao_accounting.document_identifiers import validate_accounting_period

    for document in sorted((note, invoice), key=lambda row: (str(row.document_type), str(row.id))):
        lock_document_flow_document(str(document.document_type), str(document.id))
        get_document_fresh(str(document.document_type), str(document.id))
    document_type = _validate_note_relation_identity(note, invoice)
    if application_key:
        prior = database.session.scalars(
            select(DocumentRelation).where(
                DocumentRelation.target_type == document_type,
                DocumentRelation.target_id == str(note.id),
                DocumentRelation.relation_type == "monetary_credit_allocation",
            )
        ).all()
        if any(json.loads(row.metadata_json or "{}").get("application_key") == application_key for row in prior):
            raise ValueError(_("La aplicación ya fue registrada."))
    invoice_amount, note_amount, invoice_to_note_rate, application_date = _validate_note_application_amounts(
        note, invoice, amount, document_type, allocation_date
    )
    validate_accounting_period(str(note.company), application_date)
    relation_type = "monetary_credit_allocation"
    relation = create_document_relation(
        source_type=str(invoice.document_type or ""),
        source_id=str(invoice.id),
        source_item_id=None,
        target_type=document_type,
        target_id=str(note.id),
        target_item_id=None,
        qty=Decimal("1"),
        rate=invoice_to_note_rate,
        amount=invoice_amount,
        relation_type=relation_type,
        metadata_json=_note_allocation_metadata(
            note,
            invoice,
            invoice_amount=invoice_amount,
            note_amount=note_amount,
            invoice_to_note_rate=invoice_to_note_rate,
            application_date=application_date,
            application_key=application_key,
            reconciliation_id=reconciliation_id,
        ),
    )
    from cacao_accounting.contabilidad.arap_ledger_service import post_monetary_note_application

    post_monetary_note_application(note, invoice, relation, note_amount=note_amount, at_date=application_date)
    from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

    refresh_outstanding_amount_cache(note)
    refresh_outstanding_amount_cache(invoice)
    return relation


def post_initial_monetary_allocations(note: Any) -> None:
    """Record creation-time credit applications after opening the note ledger."""
    if not is_monetary_note(note) or not is_credit_note(note.document_type):
        return
    from cacao_accounting.contabilidad.arap_ledger_service import post_monetary_note_application

    relations = database.session.scalars(
        select(DocumentRelation).where(
            DocumentRelation.target_type == str(note.document_type),
            DocumentRelation.target_id == str(note.id),
            DocumentRelation.relation_type == "monetary_credit_allocation",
            DocumentRelation.status == "active",
        )
    ).all()
    for relation in relations:
        invoice = database.session.get(invoice_model_for(relation.source_type), relation.source_id)
        metadata = json.loads(relation.metadata_json)
        post_monetary_note_application(
            note,
            invoice,
            relation,
            note_amount=Decimal(metadata["note_amount"]),
            at_date=note.posting_date,
        )
    _refresh_note_amounts(note)
    refresh_monetary_note_invoices(note)


def refresh_monetary_note_invoices(note: SalesInvoice | PurchaseInvoice) -> None:
    """Refresca los saldos de las facturas relacionadas con una nota monetaria."""
    from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

    document_type = str(getattr(note, "document_type", None) or "")
    invoice_model = invoice_model_for(document_type)
    invoice_ids = set(
        database.session.execute(
            select(DocumentRelation.source_id).where(
                DocumentRelation.target_type == document_type,
                DocumentRelation.target_id == str(note.id),
            )
        ).scalars()
    )
    for invoice_id in invoice_ids:
        invoice = database.session.get(invoice_model, str(invoice_id))
        if invoice is not None and str(invoice.company) == str(note.company):
            refresh_outstanding_amount_cache(invoice)


def validate_monetary_note_for_submission(document: SalesInvoice | PurchaseInvoice) -> None:
    """Valida los datos mínimos de una nota monetaria al aprobarla."""
    if not is_monetary_note(document):
        return
    if not _party_identifier(document):
        raise ValueError(_("La nota monetaria requiere un tercero."))
    amount = _note_total(document)
    if amount <= 0:
        raise ValueError(_("El monto de la nota monetaria debe ser mayor que cero."))
    validate_currency_contract(document, context=getattr(document, "document_type", "documento"))
    account = database.session.get(Accounts, getattr(document, "adjustment_account_id", None))
    if account is None:
        raise ValueError(_("La nota monetaria requiere una cuenta de descuento configurada."))
    if account.entity != document.company or not account.active or not account.enabled or account.group:
        raise ValueError(_("La cuenta de descuento de la nota no es válida para la compañía."))
