# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Autoridad unica de hidratacion documental.

Este modulo resuelve y valida documentos fuente, construye cabeceras y lineas
derivadas a partir de reglas declarativas y ofrece dos contratos:

- ``prepare_derived_document``: prepara un documento nuevo desde uno o varios
  origenes, sin persistirlo ni contabilizarlo.
- ``prepare_append_source_lines``: prepara la incorporacion de lineas a un
  destino ya abierto, preservando cabecera y lineas existentes.

No implementa posting, valoracion, impuestos, settlement, aprobacion ni
persistencia financiera. Los servicios de negocio conservan esa autoridad.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Callable, Iterable, Sequence

from cacao_accounting.document_flow.registry import (
    ALLOWED_FLOWS,
    get_flow,
    is_allowed_flow,
    normalize_doctype,
)
from cacao_accounting.document_flow.repository import (
    consumed_qty_for_source,
    decimal_or_zero,
    document_matches_type,
    get_document,
    get_document_items,
    get_line_flow_state,
)
from cacao_accounting.i18n import _


@dataclass(frozen=True)
class HeaderRule:
    """Regla de proyeccion de un campo de cabecera."""

    target: str
    source_attr: str | None = None
    required: bool = False
    editable: bool = False
    recalculate: bool = False
    never_copy: bool = False


@dataclass(frozen=True)
class LineRule:
    """Regla de proyeccion de un campo de linea."""

    target: str
    source_key: str
    editable: bool = False
    recalculate: bool = False


@dataclass(frozen=True)
class HydrationSpec:
    """Contrato declarativo para transformar un origen en un destino."""

    source_types: tuple[str, ...]
    target_type: str
    purpose: str
    party_field: str | None = None
    party_label_field: str | None = None
    header_rules: tuple[HeaderRule, ...] = ()
    line_rules: tuple[LineRule, ...] = ()
    required_header: tuple[str, ...] = ()
    preserve_header: tuple[str, ...] = ()
    recalculate_header: tuple[str, ...] = ()
    forbidden_header: tuple[str, ...] = ()
    logistics_provider: Callable[[Any], dict[str, Any]] | None = None
    include_lines: bool = True
    line_mode: str = "source"
    allow_multiple_sources: bool = True


def _document_flow_error(message: str, status_code: int = 400) -> ValueError:
    """Construye DocumentFlowError sin importar el paquete en el arranque."""
    from cacao_accounting.document_flow.service import DocumentFlowError

    return DocumentFlowError(message, status_code)


def _effective_currency(document: Any) -> str | None:
    """Lee la moneda transaccional explicita sin inferirla."""
    value = getattr(document, "transaction_currency", None)
    return str(value) if value else None


def _allows_parallel_purchase_quotations(source_type: str, target_type: str | None) -> bool:
    """Indica si un origen permite cotizaciones paralelas sin consumir cantidad."""
    if target_type is None:
        return False
    return (normalize_doctype(source_type), normalize_doctype(target_type)) in {
        ("purchase_request", "purchase_quotation"),
        ("purchase_request", "supplier_quotation"),
        ("purchase_quotation", "supplier_quotation"),
    }


def _to_json_number(value: Any) -> str:
    """Serializa importes exactos sin convertirlos a float."""
    return str(decimal_or_zero(value))


def source_qty_in_base_uom(item: Any) -> Decimal:
    """Devuelve la cantidad base canonica de una linea origen."""
    base_qty = getattr(item, "qty_in_base_uom", None)
    if base_qty is None:
        base_qty = _converted_source_qty(item)
    if base_qty is None:
        raise _document_flow_error(
            _("La línea %(item)s no tiene cantidad en la UOM base del artículo.") % {"item": getattr(item, "id", "")},
            409,
        )
    quantity = decimal_or_zero(base_qty)
    if not quantity.is_finite():
        raise _document_flow_error(_("La cantidad en la UOM base debe ser finita."), 409)
    return quantity


def _converted_source_qty(item: Any) -> Decimal | None:
    """Convierte a UOM base las líneas que solo guardan cantidad y unidad.

    Las líneas de costo de importación no almacenan una cantidad base propia;
    su cantidad se expresa en la UOM adquirida y se convierte contra la UOM
    predeterminada del artículo.
    """
    qty = getattr(item, "qty", None)
    uom = getattr(item, "uom", None)
    item_code = getattr(item, "item_code", None)
    if qty is None or not uom or not item_code:
        return None
    from cacao_accounting.database import Item, database
    from cacao_accounting.inventario.service import InventoryServiceError, convert_item_qty

    record = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if record is None:
        return None
    try:
        return convert_item_qty(item_code, decimal_or_zero(qty), uom, record.default_uom)
    except InventoryServiceError:
        return None


def _quantity_in_source_uom(item: Any, base_quantity: Decimal) -> Decimal:
    """Convierte una cantidad base usando la proporcion almacenada en la linea."""
    source_qty = decimal_or_zero(getattr(item, "qty", 0))
    source_qty_in_base = source_qty_in_base_uom(item)
    if source_qty_in_base == 0:
        return base_quantity
    return base_quantity * source_qty / source_qty_in_base


def _state_quantities(
    source_type: str,
    source_id: str,
    source_item_id: str | None,
    target_type: str | None,
) -> tuple[Decimal, Decimal]:
    """Obtiene cantidades canceladas/cerradas cacheadas para una linea."""
    if not target_type:
        return Decimal("0"), Decimal("0")
    state = get_line_flow_state(source_type, source_id, source_item_id, target_type)
    if not state:
        return Decimal("0"), Decimal("0")
    return decimal_or_zero(state.cancelled_qty), decimal_or_zero(state.closed_qty)


def project_source_line(
    source_type: str,
    source_id: str,
    item: Any,
    target_type: str | None = None,
) -> dict[str, Any]:
    """Proyecta una linea origen al contrato canonico de hidratacion."""
    source_qty_base = source_qty_in_base_uom(item)
    parallel_quotations = _allows_parallel_purchase_quotations(source_type, target_type)
    consumed = (
        Decimal("0")
        if not target_type or parallel_quotations
        else consumed_qty_for_source(
            source_type,
            source_id,
            item.id,
            target_type,
            exclude_draft_targets=True,
        )
    )
    cancelled, closed = (
        _state_quantities(source_type, source_id, item.id, target_type) if target_type else (Decimal("0"), Decimal("0"))
    )
    pending_base = source_qty_base - consumed - cancelled - closed
    if pending_base < Decimal("0"):
        pending_base = Decimal("0")
    source_qty = _quantity_in_source_uom(item, source_qty_base)
    consumed_qty = _quantity_in_source_uom(item, consumed)
    cancelled_qty = _quantity_in_source_uom(item, cancelled)
    closed_qty = _quantity_in_source_uom(item, closed)
    pending = _quantity_in_source_uom(item, pending_base)
    rate = decimal_or_zero(getattr(item, "rate", 0))
    amount = pending * rate
    state = (
        get_line_flow_state(source_type, source_id, item.id, target_type) if target_type and not parallel_quotations else None
    )
    source_qty_value = decimal_or_zero(source_qty)
    conversion_factor = (source_qty_base / source_qty_value) if source_qty_value else Decimal("1")
    discount_percentage = decimal_or_zero(getattr(item, "discount_percentage", None))
    source_discount_amount = decimal_or_zero(getattr(item, "discount_amount", None))
    if discount_percentage:
        discount_amount = Decimal("0")
    elif source_discount_amount:
        discount_amount = source_discount_amount * pending / source_qty_value if source_qty_value else source_discount_amount
    else:
        discount_amount = Decimal("0")
    return {
        "source_type": normalize_doctype(source_type),
        "source_id": source_id,
        "source_item_id": item.id,
        "item_code": getattr(item, "item_code", ""),
        "item_name": getattr(item, "item_name", "") or "",
        "description": getattr(item, "description", None) or "",
        "source_qty": _to_json_number(source_qty),
        "source_qty_in_base_uom": _to_json_number(source_qty_base),
        "consumed_qty": _to_json_number(consumed_qty),
        "consumed_qty_in_base_uom": _to_json_number(consumed),
        "processed_qty": _to_json_number(consumed_qty),
        "processed_qty_in_base_uom": _to_json_number(consumed),
        "cancelled_qty": _to_json_number(cancelled_qty),
        "cancelled_qty_in_base_uom": _to_json_number(cancelled),
        "closed_qty": _to_json_number(closed_qty),
        "closed_qty_in_base_uom": _to_json_number(closed),
        "pending_qty": _to_json_number(pending),
        "pending_qty_in_base_uom": _to_json_number(pending_base),
        "line_status": state.line_status if state else "open",
        "qty": _to_json_number(pending),
        "uom": getattr(item, "uom", "") or "",
        "conversion_factor": _to_json_number(conversion_factor),
        "rate": _to_json_number(rate),
        "amount": _to_json_number(amount),
        "discount_percentage": _to_json_number(discount_percentage),
        "discount_amount": _to_json_number(discount_amount),
        "warehouse": getattr(item, "warehouse", None),
        "source_warehouse": getattr(item, "source_warehouse", None) or getattr(item, "from_warehouse", None),
        "target_warehouse": getattr(item, "target_warehouse", None) or getattr(item, "to_warehouse", None),
        "cost_center_code": getattr(item, "cost_center_code", None),
        "unit_code": getattr(item, "unit_code", None),
        "project_code": getattr(item, "project_code", None),
        "batch_id": getattr(item, "batch_id", None),
        "serial_no": getattr(item, "serial_no", None),
        "expiry_date": item.expiry_date.isoformat() if getattr(item, "expiry_date", None) else None,
    }


def _source_items(source_type: str, source_id: str, target_type: str) -> list[Any]:
    """Carga las lineas de un origen ya validado."""
    del target_type
    return list(get_document_items(normalize_doctype(source_type), source_id))


def resolve_source_document(
    source_type: str,
    source_id: str,
    *,
    company: str | None = None,
    allow_draft: bool = False,
    company_mismatch_status: int = 400,
) -> Any:
    """Carga y valida un documento fuente aprobado y autorizado."""
    source_key = normalize_doctype(source_type)
    if not source_key or not source_id:
        raise _document_flow_error(_("El documento origen es obligatorio."), 400)
    document = get_document(source_key, str(source_id))
    if document is None or not document_matches_type(source_key, document):
        raise _document_flow_error(_("Documento origen no encontrado."), 404)
    docstatus = getattr(document, "docstatus", 0)
    if docstatus == 2:
        raise _document_flow_error(_("El documento origen está anulado y no puede derivar un destino."), 409)
    if not allow_draft and docstatus != 1:
        raise _document_flow_error(_("El documento origen debe estar aprobado antes de derivar un destino."), 409)
    source_company = getattr(document, "company", None)
    if company and source_company and str(source_company) != str(company):
        raise _document_flow_error(_("La compañía destino debe coincidir con el documento origen."), company_mismatch_status)
    return document


def _target_header_rules(target_type: str, purpose: str) -> tuple[HeaderRule, ...]:
    """Reglas comunes de cabecera segun el tipo fisico y el proposito destino."""
    rules: list[HeaderRule] = [
        HeaderRule("company", "company", required=True),
        HeaderRule("transaction_currency", recalculate=True),
        HeaderRule("base_currency", recalculate=True),
        HeaderRule("exchange_rate", recalculate=True),
        HeaderRule("posting_date", recalculate=True),
        HeaderRule("currency", recalculate=True),
    ]
    purchase_targets = {
        "purchase_order",
        "purchase_receipt",
        "purchase_invoice",
        "purchase_credit_note",
        "purchase_debit_note",
        "import_landed_cost",
    }
    sales_targets = {
        "sales_order",
        "delivery_note",
        "sales_invoice",
        "sales_credit_note",
        "sales_debit_note",
        "sales_return",
    }
    if target_type in purchase_targets:
        rules.extend(
            [
                HeaderRule("supplier_id", "supplier_id", required=purpose not in {"quotation", "order"}),
                HeaderRule("supplier_name", "supplier_name"),
                HeaderRule("party", "supplier_id", required=purpose not in {"quotation", "order"}),
                HeaderRule("party_label", "supplier_name"),
            ]
        )
    if target_type in sales_targets:
        rules.extend(
            [
                HeaderRule("customer_id", "customer_id", required=purpose not in {"quotation", "order"}),
                HeaderRule("customer_name", "customer_name"),
                HeaderRule("party", "customer_id", required=purpose not in {"quotation", "order"}),
                HeaderRule("party_label", "customer_name"),
            ]
        )
    if target_type in {"purchase_invoice", "purchase_credit_note", "purchase_debit_note"}:
        rules.append(HeaderRule("tax_template_id", "tax_template_id"))
    if target_type in {"sales_invoice", "sales_credit_note", "sales_debit_note", "sales_return"}:
        rules.append(HeaderRule("warehouse", "warehouse"))
    if target_type == "payment_entry":
        rules.extend(
            [
                HeaderRule("party_id", "supplier_id", required=True),
                HeaderRule("party_name", "supplier_name"),
                HeaderRule("party_type", recalculate=True, required=True),
                HeaderRule("payment_type", recalculate=True, required=True),
            ]
        )
    return tuple(rules)


def _target_line_rules(target_type: str) -> tuple[LineRule, ...]:
    """Reglas de linea comunes; el payload ya usa nombres canonicos."""
    del target_type
    return (
        LineRule("item_code", "item_code"),
        LineRule("item_name", "item_name"),
        LineRule("description", "description"),
        LineRule("qty", "qty", editable=True),
        LineRule("qty_in_base_uom", "pending_qty_in_base_uom", recalculate=True),
        LineRule("uom", "uom"),
        LineRule("rate", "rate"),
        LineRule("amount", "amount", recalculate=True),
        LineRule("warehouse", "warehouse", editable=True),
        LineRule("cost_center_code", "cost_center_code", editable=True),
        LineRule("unit_code", "unit_code", editable=True),
        LineRule("project_code", "project_code", editable=True),
        LineRule("batch_id", "batch_id", editable=True),
        LineRule("serial_no", "serial_no", editable=True),
        LineRule("expiry_date", "expiry_date", editable=True),
    )


def _logistics_provider(target_type: str) -> Callable[[Any], dict[str, Any]] | None:
    """Resuelve el proveedor de campos logisticos del modulo destino."""
    if target_type in {
        "purchase_order",
        "purchase_receipt",
        "purchase_invoice",
        "purchase_credit_note",
        "purchase_debit_note",
        "import_landed_cost",
    }:
        from cacao_accounting.compras.services import _logistics_values

        return _logistics_values
    if target_type in {
        "sales_order",
        "delivery_note",
        "sales_invoice",
        "sales_credit_note",
        "sales_debit_note",
        "sales_return",
    }:
        from cacao_accounting.ventas.services import _sales_logistics_values

        return _sales_logistics_values
    return None


def get_hydration_spec(
    source_type: str,
    target_type: str,
    *,
    purpose: str | None = None,
) -> HydrationSpec:
    """Devuelve el contrato declarativo de una transformacion soportada."""
    source_key = normalize_doctype(source_type)
    target_key = normalize_doctype(target_type)
    if not is_allowed_flow(source_key, target_key):
        raise _document_flow_error(
            _("Relación no permitida: %(source_key)s -> %(target_key)s")
            % {"source_key": source_key, "target_key": target_key},
            400,
        )
    flow = get_flow(source_key, target_key)
    resolved_purpose = purpose or flow.relation_type
    party_field = "supplier_id" if target_key.startswith("purchase_") else "customer_id"
    party_label_field = "supplier_name" if target_key.startswith("purchase_") else "customer_name"
    if target_key == "import_landed_cost":
        party_field = "supplier_id"
        party_label_field = "supplier_name"
    if target_key == "payment_entry":
        party_field = "supplier_id" if source_key.startswith("purchase_") else "customer_id"
        party_label_field = "supplier_name" if source_key.startswith("purchase_") else "customer_name"
    header_rules = _target_header_rules(target_key, resolved_purpose)
    required_header = {
        "company",
        "transaction_currency",
        *(rule.target for rule in header_rules if rule.required),
    }
    return HydrationSpec(
        source_types=(source_key,),
        target_type=target_key,
        purpose=resolved_purpose,
        party_field=party_field,
        party_label_field=party_label_field,
        header_rules=header_rules,
        line_rules=_target_line_rules(target_key),
        required_header=tuple(sorted(required_header)),
        preserve_header=("company",),
        recalculate_header=("posting_date", "exchange_rate", "base_currency"),
        forbidden_header=("docstatus", "id", "created", "modified"),
        logistics_provider=_logistics_provider(target_key),
        include_lines=True,
        line_mode="payment" if target_key == "payment_entry" else "source",
    )


def _party_from_source(document: Any, spec: HydrationSpec) -> tuple[str | None, str | None]:
    """Devuelve identificador y etiqueta visible del tercero del origen."""
    party_id = getattr(document, spec.party_field or "", None)
    label = getattr(document, spec.party_label_field or "", None)
    if not party_id:
        party_id = getattr(document, "supplier_id", None) or getattr(document, "customer_id", None)
    if not label:
        label = getattr(document, "supplier_name", None) or getattr(document, "customer_name", None)
    return (str(party_id) if party_id else None, str(label) if label else None)


def _resolve_party_label(party_id: str | None, label: str | None) -> str | None:
    """Completa la etiqueta visible desde el catalogo cuando falta."""
    if label or not party_id:
        return label
    from cacao_accounting.database import Party, database

    party = database.session.get(Party, party_id)
    return str(party.name) if party is not None else None


def _payment_profile(source_type: str) -> tuple[str, str]:
    """Resuelve el perfil de pago para un origen documental."""
    match source_type:
        case "purchase_invoice" | "purchase_order" | "purchase_debit_note":
            return "supplier", "pay"
        case "purchase_credit_note":
            return "supplier", "receive"
        case "sales_invoice" | "sales_order" | "sales_debit_note":
            return "customer", "receive"
        case "sales_credit_note" | "sales_return":
            return "customer", "pay"
        case _:
            raise _document_flow_error(_("Tipo de referencia de pago no soportado."), 400)


def _target_currency_and_rate(
    transaction_currency: str | None,
    base_currency: str | None,
    posting_date: Any,
) -> tuple[str | None, str | None, Decimal | None]:
    """Resuelve la moneda y la tasa del destino en su propia fecha."""
    if not transaction_currency:
        return None, base_currency, None
    if not base_currency:
        return transaction_currency, None, None
    if transaction_currency == base_currency:
        return transaction_currency, base_currency, Decimal("1")
    from cacao_accounting.document_flow.currency_resolver import MissingConversionRateError, resolve_conversion_rate

    try:
        rate = resolve_conversion_rate(transaction_currency, base_currency, posting_date)
    except MissingConversionRateError:
        # La ausencia de tasa es una cortesía informativa en la propuesta; el
        # posting sigue bloqueando si falta. Otros fallos no se ocultan.
        return transaction_currency, base_currency, None
    return transaction_currency, base_currency, rate


def _resolve_header_currency(
    documents: Sequence[Any],
    company: str,
    posting_date: date,
    *,
    allow_mixed: bool,
) -> tuple[str | None, str | None, Decimal | None]:
    """Valida las monedas de origen y resuelve la moneda/tasa del destino."""
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency

    currencies = [_effective_currency(document) for document in documents]
    explicit = [currency for currency in currencies if currency]
    if explicit and len(explicit) != len(currencies):
        raise _document_flow_error(
            _("Los documentos origen deben declarar moneda transaccional explícita cuando alguno la declara."),
            409,
        )
    if not allow_mixed and len(set(explicit)) > 1:
        raise _document_flow_error(_("Los documentos origen usan monedas distintas."), 409)
    first_currency = explicit[0] if explicit else _effective_currency(documents[0])
    return _target_currency_and_rate(
        first_currency,
        company_functional_currency(company),
        posting_date,
    )


def _party_header(documents: Sequence[Any], spec: HydrationSpec) -> dict[str, Any]:
    """Resuelve y valida el tercero comun de los documentos origen."""
    party_id, party_label = _party_from_source(documents[0], spec)
    for document in documents[1:]:
        other_id, _other_label = _party_from_source(document, spec)
        if party_id and other_id and str(other_id) != str(party_id):
            raise _document_flow_error(_("No se pueden mezclar terceros distintos en un mismo destino."), 409)
    is_supplier = spec.party_field == "supplier_id"
    return {
        "supplier_id": party_id if is_supplier else None,
        "supplier_name": party_label if is_supplier else None,
        "customer_id": party_id if not is_supplier else None,
        "customer_name": party_label if not is_supplier else None,
        "party": party_id or "",
        "party_label": party_label or "",
    }


def _payment_header(spec: HydrationSpec, party_header: dict[str, Any]) -> dict[str, Any]:
    """Completa los campos propios del pago/cobro."""
    from cacao_accounting.database import Party, database

    party_type, payment_type = _payment_profile(spec.source_types[0])
    party_id = party_header.get("party")
    party = database.session.get(Party, party_id) if party_id else None
    return {
        "party_id": party_id,
        "party_name": (
            str(party.fiscal_name or party.name) if party else _resolve_party_label(party_id, party_header.get("party_label"))
        ),
        "party_type": party_type,
        "payment_type": payment_type,
    }


def _source_header_warehouse(documents: Sequence[Any]) -> str | None:
    """Resuelve la bodega de la cabecera desde el documento o sus líneas.

    Los documentos derivados conservan la bodega de las líneas origen para que
    el formulario destino no exija capturarla de nuevo al facturar una remisión
    o una orden.
    """
    for document in documents:
        warehouse = getattr(document, "warehouse", None)
        if warehouse:
            return str(warehouse)
        source_key = normalize_doctype(type(document).__tablename__)
        try:
            items = get_document_items(source_key, str(document.id))
        except (KeyError, ValueError):
            continue
        for item in items:
            warehouse = getattr(item, "warehouse", None)
            if warehouse:
                return str(warehouse)
    return None


def _build_header(
    documents: Sequence[Any],
    spec: HydrationSpec,
    *,
    company: str,
    posting_date: date,
) -> dict[str, Any]:
    """Construye la cabecera de la propuesta documental."""
    transaction_currency, base_currency, exchange_rate = _resolve_header_currency(
        documents,
        company,
        posting_date,
        allow_mixed=spec.target_type == "payment_entry",
    )
    party_header = _party_header(documents, spec)
    # Sin moneda transaccional en el origen se hereda la funcional de la
    # compañía: el formulario no debe quedar bloqueado por un campo vacío
    # cuando no hay conversión que resolver (#2732, #2738).
    inherited_currency = transaction_currency or base_currency or ""
    header: dict[str, Any] = {
        "company": company,
        "posting_date": posting_date,
        "transaction_currency": inherited_currency,
        "currency": inherited_currency,
        "base_currency": base_currency or "",
        "exchange_rate": exchange_rate,
        **party_header,
    }
    if spec.target_type == "payment_entry":
        header.update(_payment_header(spec, party_header))
    if spec.logistics_provider is not None:
        header.update(spec.logistics_provider(documents[0]))
    for rule in spec.header_rules:
        if rule.source_attr and rule.source_attr not in header:
            value = getattr(documents[0], rule.source_attr, None)
            if value is not None:
                header[rule.target] = value
    if (
        any(rule.target == "warehouse" for rule in spec.header_rules)
        and not header.get("warehouse")
        and (warehouse := _source_header_warehouse(documents))
    ):
        header["warehouse"] = warehouse
    return header


def _validate_payload_header(header: dict[str, Any], payload: dict[str, Any] | None, required: Iterable[str]) -> None:
    """Rechaza manipulaciones del contexto obligatorio enviado por el cliente."""
    if not payload:
        return
    for required_field in required:
        supplied = payload.get(required_field)
        if supplied in (None, ""):
            continue
        current = header.get(required_field)
        if current in (None, "") or str(supplied) != str(current):
            raise _document_flow_error(
                _("El campo %(field)s no puede diferir del contexto obligatorio del documento origen.")
                % {"field": required_field},
                400,
            )


def _validate_payment_profiles(
    specs: Sequence[HydrationSpec],
    target_type: str,
    target_profile: tuple[str, str] | None = None,
) -> None:
    """Rechaza orígenes que impliquen direcciones de pago incompatibles."""
    if target_type != "payment_entry" or not specs:
        return
    profiles = {_payment_profile(spec.source_types[0]) for spec in specs}
    if target_profile is not None:
        profiles.add(target_profile)
    if len(profiles) > 1:
        raise _document_flow_error(_("No se pueden mezclar orígenes de pago y cobro en el mismo documento."), 409)


def _target_payment_profile(target_context: dict[str, Any]) -> tuple[str, str] | None:
    """Extrae el perfil ya elegido en el destino, si existe."""
    party_type = str(target_context.get("party_type") or "").strip().lower()
    payment_type = str(target_context.get("payment_type") or "").strip().lower()
    if party_type in {"supplier", "customer"} and payment_type in {"pay", "receive"}:
        return party_type, payment_type
    return None


def prepare_source_context(
    target_type: str,
    sources: Sequence[dict[str, Any]],
    *,
    purpose: str | None = None,
    company: str | None = None,
    posting_date: date | None = None,
    allow_draft: bool = False,
) -> dict[str, Any]:
    """Resuelve la cabecera comun de una coleccion de origenes compatibles."""
    target_key = normalize_doctype(target_type)
    documents: list[Any] = []
    specs: list[HydrationSpec] = []
    for source in sources:
        source_key = normalize_doctype(str(source.get("source_type") or ""))
        source_id = str(source.get("source_id") or "")
        documents.append(resolve_source_document(source_key, source_id, company=company, allow_draft=allow_draft))
        specs.append(get_hydration_spec(source_key, target_key, purpose=purpose))
    if not documents:
        raise _document_flow_error(_("Debe seleccionar al menos un documento origen."), 400)
    _validate_payment_profiles(specs, target_key)
    if not specs[0].allow_multiple_sources and len(documents) > 1:
        raise _document_flow_error(_("Este flujo solo admite un documento origen."), 409)
    resolved_company = str(company or getattr(documents[0], "company", "") or "")
    return _build_header(
        documents,
        specs[0],
        company=resolved_company,
        posting_date=posting_date or date.today(),
    )


def prepare_derived_document(
    source_type: str,
    source_id: str,
    target_type: str,
    *,
    purpose: str | None = None,
    payload: dict[str, Any] | None = None,
    company: str | None = None,
    posting_date: date | None = None,
    include_lines: bool = True,
    allow_draft: bool = False,
    payment_projector: Callable[[Any, str, str, str, str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Prepara un documento destino sin persistirlo ni contabilizarlo.

    Devuelve una propuesta con ``header``, ``lines``, ``sources``, ``spec`` y
    advertencias. La persistencia y el posting siguen correspondiendo al
    servicio de negocio del modulo destino.
    """
    source_key = normalize_doctype(source_type)
    target_key = normalize_doctype(target_type)
    source = resolve_source_document(source_key, source_id, company=company, allow_draft=allow_draft)
    resolved_company = str(company or getattr(source, "company", "") or "")
    spec = get_hydration_spec(source_key, target_key, purpose=purpose)
    resolved_date = posting_date or date.today()
    header = _build_header([source], spec, company=resolved_company, posting_date=resolved_date)
    if target_key == "payment_entry" and payload:
        _apply_payment_currency(header, payload, resolved_date)
    _validate_payload_header(
        header,
        payload,
        ("company", "transaction_currency", "supplier_id", "customer_id", "party_id"),
    )
    if payload:
        supplied_currency = payload.get("currency")
        inherited_currency = header.get("transaction_currency")
        if (
            target_key != "payment_entry"
            and supplied_currency
            and inherited_currency
            and str(supplied_currency) != str(inherited_currency)
        ):
            raise _document_flow_error(
                _("El campo %(field)s no puede diferir del contexto obligatorio del documento origen.")
                % {"field": "currency"},
                400,
            )
        for field in (
            "warehouse",
            "tax_template_id",
            "remarks",
            "cost_center_code",
            "unit_code",
            "project_code",
            "mode_of_payment",
        ):
            if payload.get(field) not in (None, ""):
                header[field] = payload[field]
    lines: list[dict[str, Any]] = []
    if include_lines and spec.include_lines:
        if target_key == "payment_entry":
            lines = _project_payment_documents(
                [source], [{"source_type": source_key, "source_id": source_id}], header, payment_projector
            )
        else:
            lines = _project_source_documents([source], target_key)
    return {
        "source": source,
        "sources": [source],
        "spec": spec,
        "header": header,
        "lines": lines,
        "missing": [field for field in spec.required_header if header.get(field) in (None, "")],
    }


def _apply_payment_currency(header: dict[str, Any], context: dict[str, Any], posting_date: date) -> None:
    """Resuelve la moneda seleccionada para el pago en la fecha del destino."""
    currency = context.get("currency") or context.get("transaction_currency")
    if not currency:
        return
    transaction, base, rate = _target_currency_and_rate(str(currency), header.get("base_currency"), posting_date)
    header.update(currency=transaction, transaction_currency=transaction, base_currency=base, exchange_rate=rate)


def _project_source_documents(documents: Sequence[Any], target_type: str) -> list[dict[str, Any]]:
    """Proyecta las lineas pendientes de los documentos origen seleccionados."""
    lines: list[dict[str, Any]] = []
    for document in documents:
        source_key = normalize_doctype(str(getattr(document, "document_type", None) or type(document).__tablename__))
        document_no = getattr(document, "document_no", None) or document.id
        for item in _source_items(source_key, str(document.id), target_type):
            payload = project_source_line(source_key, str(document.id), item, target_type)
            if decimal_or_zero(payload["pending_qty_in_base_uom"]) <= 0:
                continue
            payload["source_document_no"] = document_no
            lines.append(payload)
    return lines


def _project_payment_documents(
    documents: Sequence[Any],
    sources: Sequence[dict[str, Any]],
    header: dict[str, Any],
    payment_projector: Callable[[Any, str, str, str, str], dict[str, Any] | None] | None,
) -> list[dict[str, Any]]:
    """Proyecta referencias monetarias usando el saldo efectivo de AR/AP."""
    from cacao_accounting.document_flow.currency_resolver import MissingConversionRateError, resolve_conversion_rate

    if payment_projector is None:
        raise ValueError(_("La hidratación de pagos requiere el proyector de referencias autorizado."))

    seen: set[tuple[str, str]] = set()
    projected: list[dict[str, Any]] = []
    for document, source in zip(documents, sources):
        source_type = normalize_doctype(str(source.get("source_type") or ""))
        key = (source_type, str(document.id))
        if key in seen:
            continue
        seen.add(key)
        row = payment_projector(
            document,
            source_type,
            str(header.get("party_type") or ""),
            str(header.get("party_id") or ""),
            str(header.get("company") or ""),
        )
        if row is not None:
            document_currency = str(row.get("currency") or "")
            payment_currency = str(header.get("currency") or "")
            if document_currency and payment_currency:
                try:
                    row["payment_exchange_rate"] = str(
                        resolve_conversion_rate(document_currency, payment_currency, header["posting_date"])
                    )
                except MissingConversionRateError:
                    row["payment_exchange_rate"] = "0"
            projected.append(row)
    return projected


def _line_key(line: dict[str, Any]) -> tuple[str, str, str]:
    """Identidad documental de una linea origen."""
    return (
        normalize_doctype(str(line.get("source_type") or "")),
        str(line.get("source_id") or ""),
        str(line.get("source_item_id") or ""),
    )


def _selected_line_keys(selected_lines: Sequence[dict[str, Any]] | None) -> set[tuple[str, str, str]] | None:
    """Normaliza la seleccion explicita de lineas, si existe."""
    if selected_lines is None:
        return None
    keys: set[tuple[str, str, str]] = set()
    for line in selected_lines:
        keys.add(
            (
                normalize_doctype(str(line.get("source_type") or line.get("source_document_type") or "")),
                str(line.get("source_id") or line.get("source_document_id") or ""),
                str(line.get("source_item_id") or line.get("source_row_id") or ""),
            )
        )
    return keys


def _append_documents(
    target_type: str,
    sources: Sequence[dict[str, Any]],
    *,
    purpose: str | None,
    company: str,
    target_profile: tuple[str, str] | None = None,
) -> tuple[list[Any], HydrationSpec | None]:
    """Resuelve documentos y especificacion para incorporar lineas.

    Los borradores se admiten para previsualizar el formulario destino. La
    persistencia y el posting vuelven a validar el estado con los servicios
    del flujo, por lo que un documento anulado nunca se hidrata.
    """
    target_key = normalize_doctype(target_type)
    documents: list[Any] = []
    specs: list[HydrationSpec] = []
    for source in sources:
        source_key = normalize_doctype(str(source.get("source_type") or ""))
        source_id = str(source.get("source_id") or "")
        documents.append(
            resolve_source_document(
                source_key,
                source_id,
                company=company or None,
                allow_draft=True,
                company_mismatch_status=409 if target_key == "payment_entry" else 400,
            )
        )
        specs.append(get_hydration_spec(source_key, target_key, purpose=purpose))
    if not documents:
        return [], None
    if not specs[0].allow_multiple_sources and len(documents) > 1:
        raise _document_flow_error(_("Este flujo solo admite un documento origen."), 409)
    _validate_payment_profiles(specs, target_key, target_profile)
    return documents, specs[0]


def _merge_append_header(
    target_context: dict[str, Any],
    header: dict[str, Any],
    spec: HydrationSpec,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Completa campos vacios y reporta conflictos de campos obligatorios."""
    updates: dict[str, Any] = {}
    conflicts: list[dict[str, Any]] = []
    for key, value in header.items():
        if value in (None, ""):
            continue
        current = target_context.get(key)
        if current in (None, ""):
            updates[key] = value
        elif key in spec.required_header and str(current) != str(value):
            conflicts.append({"field": key, "current": current, "source": value})
    return updates, conflicts


def _existing_line_quantities(target_context: dict[str, Any]) -> dict[tuple[str, str, str], Decimal]:
    """Acumula las cantidades ya incorporadas por linea de origen."""
    existing: dict[tuple[str, str, str], Decimal] = {}
    for line in target_context.get("lines", []):
        if not isinstance(line, dict):
            continue
        line_key = _line_key(line)
        existing[line_key] = existing.get(line_key, Decimal("0")) + decimal_or_zero(line.get("qty") or line.get("pending_qty"))
    return existing


def _append_candidate_lines(
    documents: Sequence[Any],
    target_key: str,
    *,
    selected_lines: Sequence[dict[str, Any]] | None,
    existing_qty: dict[tuple[str, str, str], Decimal],
) -> list[dict[str, Any]]:
    """Proyecta solo el remanente elegible de cada linea seleccionada."""
    selected = _selected_line_keys(selected_lines)
    projected: list[dict[str, Any]] = []
    for line in _project_source_documents(documents, target_key):
        line_key = _line_key(line)
        if selected is not None and line_key not in selected:
            continue
        remaining = decimal_or_zero(line.get("pending_qty")) - existing_qty.get(line_key, Decimal("0"))
        if remaining <= 0:
            continue
        line = dict(line)
        line["eligible_qty"] = _to_json_number(remaining)
        line["qty"] = _to_json_number(remaining)
        projected.append(line)
    return projected


def _target_posting_date(target_context: dict[str, Any]) -> date:
    """Respeta la fecha ya elegida en el destino para resolver la tasa."""
    raw = target_context.get("posting_date")
    if isinstance(raw, date):
        return raw
    if raw:
        try:
            return date.fromisoformat(str(raw))
        except ValueError:
            pass
    return date.today()


def prepare_append_source_lines(
    target_type: str,
    target_context: dict[str, Any],
    sources: Sequence[dict[str, Any]],
    *,
    purpose: str | None = None,
    selected_lines: Sequence[dict[str, Any]] | None = None,
    company: str | None = None,
    payment_projector: Callable[[Any, str, str, str, str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Prepara lineas a incorporar en un destino abierto o borrador.

    ``sources`` contiene pares ``{"source_type": ..., "source_id": ...}``.
    ``target_context`` contiene la cabecera y lineas ya capturadas. La funcion
    no persiste nada: devuelve la cabecera completada, las lineas elegibles y
    los conflictos que requieren resolucion explicita.
    """
    target_key = normalize_doctype(target_type)
    resolved_company = str(company or target_context.get("company") or "")
    target_profile = _target_payment_profile(target_context)
    documents, spec = _append_documents(
        target_type,
        sources,
        purpose=purpose,
        company=resolved_company,
        target_profile=target_profile,
    )
    if spec is None:
        return {"header": {}, "lines": [], "conflicts": [], "sources": []}
    posting_date = _target_posting_date(target_context)
    header = _build_header(documents, spec, company=resolved_company, posting_date=posting_date)
    if target_key == "payment_entry":
        _apply_payment_currency(header, target_context, posting_date)
    header_updates, conflicts = _merge_append_header(target_context, header, spec)
    if target_key == "payment_entry":
        projected = _project_payment_documents(documents, sources, header, payment_projector)
        existing = {
            (
                normalize_doctype(str(line.get("flow_source_type") or line.get("reference_type") or "")),
                str(line.get("reference_id") or ""),
            )
            for line in target_context.get("lines", [])
            if isinstance(line, dict)
        }
        projected = [line for line in projected if (line["flow_source_type"], str(line["reference_id"])) not in existing]
    else:
        existing_qty = _existing_line_quantities(target_context)
        projected = _append_candidate_lines(
            documents,
            target_key,
            selected_lines=selected_lines,
            existing_qty=existing_qty,
        )
    result = {
        "header": {**{key: value for key, value in target_context.items() if key != "lines"}, **header_updates},
        "lines": projected,
        "conflicts": conflicts,
        "sources": documents,
        "spec": spec,
    }
    return result


def hydration_spec_matrix() -> list[dict[str, Any]]:
    """Devuelve la matriz declarativa de transformaciones soportadas."""
    rows: list[dict[str, Any]] = []
    for source_key, target_key in sorted(ALLOWED_FLOWS):
        spec = get_hydration_spec(source_key, target_key)
        rows.append(
            {
                "source": source_key,
                "target": target_key,
                "purpose": spec.purpose,
                "required_header": list(spec.required_header),
                "recalculate_header": list(spec.recalculate_header),
                "line_mode": spec.line_mode,
                "multiple_sources": spec.allow_multiple_sources,
            }
        )
    return rows
