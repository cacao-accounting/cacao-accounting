# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de flujo documental y parcialidades.

Convencion de naming para referencias de pago:
- ``flow_source_type``: tipo logico del documento fuente (e.g. ``purchase_credit_note``).
- ``model_type``: tipo fisico del modelo SQLAlchemy (e.g. ``purchase_invoice``).
- ``document_id``: identificador del documento referenciado.
"""

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Sequence

from flask_login import current_user
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from cacao_accounting.database import (
    AuditLog,
    DocumentFlowLock,
    DocumentRelation,
    database,
)
from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.document_flow.registry import (
    ALLOWED_FLOWS,
    DOCUMENT_TYPES,
    get_document_type,
    get_flow,
    is_allowed_flow,
    normalize_doctype,
)
from cacao_accounting.document_flow.repository import (
    consumed_qty_for_source,
    decimal_or_zero,
    get_document,
    get_document_company,
    get_document_fresh,
    get_document_item,
    get_document_items,
    get_item_parent_id,
    get_line_flow_state,
    iter_active_relations_for_source,
    recompute_line_flow_state,
    save_relation,
)
from cacao_accounting.audit_trail_service import log_create
from cacao_accounting.document_identifiers import (
    IdentifierConfigurationError,
    assign_document_identifier,
    parse_posting_date,
)
from cacao_accounting.i18n import _

_MSG_LINEA_ORIGEN = "Línea origen no encontrada."


def _allows_parallel_purchase_quotations(source_type: str, target_type: str | None) -> bool:
    """Indica si un origen permite cotizaciones paralelas sin consumir su cantidad."""
    if target_type is None:
        return False
    source_key = normalize_doctype(source_type)
    target_key = normalize_doctype(target_type)
    return (source_key, target_key) in {
        ("purchase_request", "purchase_quotation"),
        ("purchase_request", "supplier_quotation"),
        ("purchase_quotation", "supplier_quotation"),
    }


class DocumentFlowError(ValueError):
    """Error controlado del motor de flujo documental."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        """Initialize DocumentFlowError with a message and HTTP status code."""
        super().__init__(message)
        self.status_code = status_code


def _to_json_number(value: Any) -> str:
    """Serializa montos exactos sin convertirlos a ``float``.

    Los consumidores web ya aceptan cadenas numéricas y las convierten solo
    para operaciones visuales. Mantener la representación decimal en el
    límite HTTP evita perder centavos por redondeos binarios.
    """
    return str(decimal_or_zero(value))


def _current_user_id() -> str | None:
    """Devuelve el usuario actual cuando existe un request autenticado."""
    try:
        if current_user and current_user.is_authenticated:
            return str(current_user.id)
    except RuntimeError:
        return None
    return None


def _audit(entity_type: str, entity_id: str, action: str, before: dict[str, Any] | None, after: dict[str, Any] | None) -> None:
    """Registra auditoria generica del flujo documental."""
    database.session.add(
        AuditLog(
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            before_data=json.dumps(before, default=str) if before is not None else None,
            after_data=json.dumps(after, default=str) if after is not None else None,
            user_id=_current_user_id(),
        )
    )


def _state_quantities(
    source_type: str,
    source_id: str,
    source_item_id: str | None,
    target_type: str | None,
) -> tuple[Decimal, Decimal]:
    """Obtiene cantidades canceladas/cerradas para una línea si existe estado cacheado."""
    if not target_type:
        return Decimal("0"), Decimal("0")
    state = get_line_flow_state(source_type, source_id, source_item_id, target_type)
    if not state:
        return Decimal("0"), Decimal("0")
    return decimal_or_zero(state.cancelled_qty), decimal_or_zero(state.closed_qty)


def source_qty_in_base_uom(item: Any) -> Decimal:
    """Devuelve la cantidad base canonica de una línea origen.

    El motor de flujo solo admite líneas con ``qty_in_base_uom``. No existe una
    segunda representación en UOM comercial: una línea sin cantidad base es un
    dato inválido y se rechaza para evitar mezclar unidades.

    Args:
        item: Línea origen del flujo documental.

    Returns:
        Cantidad de la línea expresada en la UOM base del artículo.

    Raises:
        DocumentFlowError: Si la línea no tiene cantidad en UOM base.
    """
    base_qty = getattr(item, "qty_in_base_uom", None)
    if base_qty is None:
        raise DocumentFlowError(
            _("La línea %(item)s no tiene cantidad en la UOM base del artículo.") % {"item": getattr(item, "id", "")},
            409,
        )
    quantity = decimal_or_zero(base_qty)
    if not quantity.is_finite():
        raise DocumentFlowError(_("La cantidad en la UOM base debe ser finita."), 409)
    return quantity


def _quantity_in_source_uom(item: Any, base_quantity: Decimal) -> Decimal:
    """Convierte una cantidad base usando la proporción almacenada en la línea."""
    source_qty = decimal_or_zero(getattr(item, "qty", 0))
    source_qty_in_base = source_qty_in_base_uom(item)
    if source_qty_in_base == 0:
        return base_quantity
    return base_quantity * source_qty / source_qty_in_base


def _line_payload(source_type: str, source_id: str, item: Any, target_type: str | None = None) -> dict[str, Any]:
    """Construye la respuesta estandar para una línea origen."""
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
        # #2535: los flujos de inventario y recepción necesitan la bodega y
        # las dimensiones que ya definió el documento origen.
        "warehouse": getattr(item, "warehouse", None),
        "source_warehouse": getattr(item, "source_warehouse", None) or getattr(item, "from_warehouse", None),
        "target_warehouse": getattr(item, "target_warehouse", None) or getattr(item, "to_warehouse", None),
        "cost_center_code": getattr(item, "cost_center_code", None),
        "unit_code": getattr(item, "unit_code", None),
        "project_code": getattr(item, "project_code", None),
        # #1895: preserve traceability identity when reusing stock entry lines.
        "batch_id": getattr(item, "batch_id", None),
        "serial_no": getattr(item, "serial_no", None),
        "expiry_date": item.expiry_date.isoformat() if getattr(item, "expiry_date", None) else None,
    }


def get_source_items(source_type: str, source_id: str, target_type: str | None = None) -> list[dict[str, Any]]:
    """Devuelve líneas disponibles desde un documento origen."""
    source_key = normalize_doctype(source_type)
    target_key = normalize_doctype(target_type) if target_type else None
    if target_key and not is_allowed_flow(source_key, target_key):
        raise DocumentFlowError(
            _(RELACION_NO_PERMITIDA_SOURCE_KEY_S_TARGET_KEY_S) % {"source_key": source_key, "target_key": target_key},
            400,
        )
    source = get_document(source_key, source_id)
    if not source:
        raise DocumentFlowError(_(DOCUMENTO_ORIGEN_NO_ENCONTRADO), 404)
    if getattr(source, "docstatus", 0) != 1:
        return []
    if getattr(source, "status", None) == "closed":
        return []
    source_items = get_document_items(source_key, source_id)
    return [
        payload
        for payload in (_line_payload(source_key, source_id, item, target_key) for item in source_items)
        if decimal_or_zero(payload["pending_qty_in_base_uom"]) > 0
    ]


def get_pending_delivery_logistics(company: str) -> list[dict[str, Any]]:
    """Proyecta entregas pendientes desde órdenes de venta aprobadas.

    Devuelve solo información logística (artículo, cantidad pendiente y UOM)
    para que Inventario pueda completar una entrega sin recibir precios,
    importes ni datos comerciales ni requerir permisos de Ventas (#1332/#1515).
    El backend resuelve la orden origen y conserva la trazabilidad documental.
    """
    from cacao_accounting.database import SalesOrder

    order_ids = database.session.execute(
        select(SalesOrder.id)
        .where(SalesOrder.company == company, SalesOrder.docstatus == 1)
        .order_by(SalesOrder.posting_date, SalesOrder.document_no)
    ).scalars()
    lines: list[dict[str, Any]] = []
    for order_id in order_ids:
        document = get_document("sales_order", order_id)
        document_no = getattr(document, "document_no", None) or order_id
        for line in get_source_items("sales_order", order_id, "delivery_note"):
            line["source_document_no"] = document_no
            lines.append(_logistics_line_projection(line))
    return lines


LOGISTICS_LINE_FIELDS = (
    "source_type",
    "source_id",
    "source_item_id",
    "source_document_no",
    "item_code",
    "item_name",
    "description",
    "uom",
    "conversion_factor",
    "qty",
    "pending_qty",
    "pending_qty_in_base_uom",
    "line_status",
    "warehouse",
    "source_warehouse",
    "target_warehouse",
    "cost_center_code",
    "unit_code",
    "project_code",
    "batch_id",
    "serial_no",
    "expiry_date",
)


def _logistics_line_projection(line: dict[str, Any]) -> dict[str, Any]:
    """Recorta una línea origen a los campos estrictamente logísticos."""
    return {field: line.get(field) for field in LOGISTICS_LINE_FIELDS}


def get_document_flow_items(target_type: str, source_values: list[str]) -> list[dict[str, Any]]:
    """Devuelve líneas pendientes para uno o mas documentos origen."""
    target_key = normalize_doctype(target_type)
    items: list[dict[str, Any]] = []
    for value in source_values:
        if ":" not in value:
            raise DocumentFlowError(_("El parametro source debe usar formato doctype:id."), 400)
        source_type, source_id = value.split(":", 1)
        items.extend(get_source_items(source_type, source_id, target_key))
    return items


def pending_qty(
    source_type: str,
    source_id: str,
    source_item_id: str | None,
    target_type: str,
    *,
    exclude_draft_targets: bool = False,
    include_target_id: str | None = None,
) -> Decimal:
    """Calcula la cantidad pendiente para una línea origen hacia un target.

    La cantidad y el consumo se expresan en la UOM base del articulo para que
    la parcialidad sea dimensionalmente consistente con flujos que utilizan
    unidades comerciales distintas.
    """
    source_item = get_document_item(source_type, source_item_id)
    if not source_item:
        raise DocumentFlowError(_(_MSG_LINEA_ORIGEN), 404)
    qty = source_qty_in_base_uom(source_item)
    if _allows_parallel_purchase_quotations(source_type, target_type):
        return qty if qty > 0 else Decimal("0")
    consumed = consumed_qty_for_source(
        source_type,
        source_id,
        source_item_id,
        target_type,
        exclude_draft_targets=exclude_draft_targets,
        include_target_id=include_target_id,
    )
    cancelled, closed = _state_quantities(source_type, source_id, source_item_id, target_type)
    pending = qty - consumed - cancelled - closed
    return pending if pending > 0 else Decimal("0")


_SALES_PARTY_TYPES = frozenset(
    {
        "sales_request",
        "sales_quotation",
        "sales_order",
        "delivery_note",
        "sales_invoice",
        "sales_return",
        "sales_credit_note",
        "sales_debit_note",
    }
)


def _document_party_id(document_type: str, document_id: str) -> str | None:
    """Devuelve el tercero del documento según su spec, si lo declara."""
    spec = DOCUMENT_TYPES.get(document_type)
    if spec is None or not spec.party_field:
        return None
    document = get_document(document_type, document_id)
    if document is None:
        return None
    return str(getattr(document, spec.party_field, None) or "") or None


def _assert_same_sales_party(source_type: str, source_id: str, target_type: str, target_id: str) -> None:
    """Rechaza relaciones O2C entre documentos de clientes distintos (#1388).

    Aplica a la creación manual por línea y al endpoint genérico porque ambos
    pasan por `create_document_relation`. Si alguno de los documentos no expone
    cliente, la validación se omite para no bloquear datos históricos.
    """
    if source_type not in _SALES_PARTY_TYPES or target_type not in _SALES_PARTY_TYPES:
        return
    source_party = _document_party_id(source_type, source_id)
    target_party = _document_party_id(target_type, target_id)
    if source_party and target_party and source_party != target_party:
        raise DocumentFlowError(_("El documento destino pertenece a otro cliente."), 409)


def assert_relation_same_party(source_type: str, source_id: str, target_type: str, target_id: str) -> None:
    """Rechaza relaciones entre documentos de terceros distintos.

    Las rutas que construyen ``DocumentRelation`` directamente (reverso de
    factura y copia de borrador) deben usar esta guarda para no saltarse la
    validación que aplica ``create_document_relation`` (#N8). Solo compara
    documentos cuyo campo de tercero es el mismo (cliente con cliente o
    proveedor con proveedor); una diferencia de tipo de tercero no se juzga
    aquí para no bloquear flujos históricos.
    """
    source_spec = DOCUMENT_TYPES.get(normalize_doctype(source_type))
    target_spec = DOCUMENT_TYPES.get(normalize_doctype(target_type))
    if source_spec is None or target_spec is None:
        return
    if not source_spec.party_field or source_spec.party_field != target_spec.party_field:
        return
    source_party = _document_party_id(normalize_doctype(source_type), source_id)
    target_party = _document_party_id(normalize_doctype(target_type), target_id)
    if source_party and target_party and source_party != target_party:
        raise DocumentFlowError(_("El documento destino pertenece a otro tercero."), 409)


def _assert_same_company(source_type: str, source_id: str, target_type: str, target_id: str) -> None:
    """Valida aislamiento por compania."""
    source_company = get_document_company(source_type, source_id)
    target_company = get_document_company(target_type, target_id)
    if source_company and target_company and source_company != target_company:
        raise DocumentFlowError(_("El documento origen y destino pertenecen a companias distintas."), 409)


def _update_source_cache(source_type: str, source_id: str, source_item_id: str | None, target_type: str) -> None:
    """Actualiza campos cache de consumo cuando existen en la línea origen."""
    source_key = normalize_doctype(source_type)
    target_key = normalize_doctype(target_type)
    source_item = get_document_item(source_key, source_item_id)
    if not source_item:
        return
    consumed = consumed_qty_for_source(
        source_key,
        source_id,
        source_item_id,
        target_key,
        exclude_draft_targets=True,
    )
    if source_key == "purchase_order" and target_key == "purchase_receipt":
        source_item.received_qty = consumed
    elif source_key == "purchase_order" and target_key == "purchase_invoice":
        source_item.billed_qty = consumed
    elif source_key == "sales_order" and target_key == "delivery_note":
        source_item.delivered_qty = consumed
    elif source_key == "sales_order" and target_key == "sales_invoice":
        source_item.billed_qty = consumed

    _update_transitive_source_cache(source_key, source_id, source_item_id, target_key)


def _update_transitive_source_cache(source_key: str, source_id: str, source_item_id: str | None, target_key: str) -> None:
    """Propaga la actualizacion de cache a documentos padre (p.ej de Nota Entrega a Orden de Venta)."""
    if source_key == "delivery_note" and target_key == "sales_invoice":
        _propagate_billed_qty(source_key, source_id, source_item_id, "sales_order")
    elif source_key == "purchase_receipt" and target_key == "purchase_invoice":
        _propagate_billed_qty(source_key, source_id, source_item_id, "purchase_order")


def _relation_quantities_by_target_line(relations: Sequence[DocumentRelation]) -> dict[tuple[str, str], Decimal]:
    """Suma cantidades base por línea destino para evitar contar rutas duplicadas."""
    quantities: dict[tuple[str, str], Decimal] = {}
    for relation in relations:
        if relation.qty_in_base_uom is None:
            raise DocumentFlowError(
                _("La relación %(relation_id)s no tiene cantidad en la UOM base.") % {"relation_id": relation.id},
                409,
            )
        key = (str(relation.target_id), str(relation.target_item_id or ""))
        quantities[key] = quantities.get(key, Decimal("0")) + decimal_or_zero(relation.qty_in_base_uom)
    return quantities


def _relation_quantities_for_source_flow(
    source_type: str,
    source_id: str,
    source_item_id: str | None,
    target_type: str,
) -> dict[tuple[str, str], Decimal]:
    """Devuelve cantidades por línea destino en una rama activa del flujo."""
    relations = iter_active_relations_for_source(
        source_type,
        source_id,
        source_item_id,
        target_type,
        exclude_draft_targets=True,
    )
    return _relation_quantities_by_target_line(relations)


def _indirect_invoice_quantities(
    parent_type: str,
    parent_id: str,
    parent_item_id: str,
    invoice_type: str,
) -> dict[tuple[str, str], Decimal]:
    """Suma las líneas facturadas desde entregas o recepciones del documento padre."""
    intermediary_type = "delivery_note" if parent_type == "sales_order" else "purchase_receipt"
    intermediaries = database.session.execute(
        select(DocumentRelation).where(
            DocumentRelation.source_type == parent_type,
            DocumentRelation.source_id == parent_id,
            DocumentRelation.source_item_id == parent_item_id,
            DocumentRelation.target_type == intermediary_type,
            DocumentRelation.status == "active",
        )
    ).scalars()
    quantities: dict[tuple[str, str], Decimal] = {}
    for intermediary in intermediaries:
        invoice_quantities = _relation_quantities_for_source_flow(
            intermediary_type,
            intermediary.target_id,
            intermediary.target_item_id,
            invoice_type,
        )
        for key, quantity in invoice_quantities.items():
            quantities[key] = quantities.get(key, Decimal("0")) + quantity
    return quantities


def _unique_billed_quantity(direct: dict[tuple[str, str], Decimal], indirect: dict[tuple[str, str], Decimal]) -> Decimal:
    """Cuenta cada línea facturada una vez aunque exista ruta directa e intermedia."""
    target_lines = direct.keys() | indirect.keys()
    return sum(
        (max(direct.get(key, Decimal("0")), indirect.get(key, Decimal("0"))) for key in target_lines),
        Decimal("0"),
    )


def _propagate_billed_qty(source_type: str, source_id: str, source_item_id: str | None, parent_type: str) -> None:
    """Suma facturacion de documentos intermedios y la asigna al campo billed_qty del padre."""
    relations = database.session.execute(
        select(DocumentRelation).where(
            DocumentRelation.target_type == source_type,
            DocumentRelation.target_id == source_id,
            DocumentRelation.target_item_id == source_item_id,
            DocumentRelation.source_type == parent_type,
            DocumentRelation.status == "active",
        )
    ).scalars()
    for rel in relations:
        if not rel.source_item_id:
            continue
        parent_item = get_document_item(parent_type, rel.source_item_id)
        if parent_item and hasattr(parent_item, "billed_qty"):
            invoice_type = "sales_invoice" if parent_type == "sales_order" else "purchase_invoice"
            direct = _relation_quantities_for_source_flow(
                parent_type,
                rel.source_id,
                rel.source_item_id,
                invoice_type,
            )
            indirect = _indirect_invoice_quantities(parent_type, rel.source_id, rel.source_item_id, invoice_type)
            parent_item.billed_qty = _unique_billed_quantity(
                direct,
                indirect,
            )


def refresh_source_caches_for_target(target_type: str, target_id: str) -> None:
    """Recalcula caches de origen afectados por un documento destino."""
    target_key = normalize_doctype(target_type)
    relations = list(
        database.session.execute(
            database.select(DocumentRelation).filter_by(target_type=target_key, target_id=target_id)
        ).scalars()
    )

    # Returns have no negative PO relation.  Refresh the original receipt's
    # PO relations because consumed_qty_for_source now derives their net
    # quantity from active return allocations.
    if target_key == "purchase_receipt":
        target = get_document(target_key, target_id)
        original_id = getattr(target, "reversal_of", None) if target and getattr(target, "is_return", False) else None
        if original_id:
            relations.extend(
                database.session.execute(
                    database.select(DocumentRelation).filter_by(
                        target_type=target_key,
                        target_id=original_id,
                        source_type="purchase_order",
                    )
                ).scalars()
            )
    for relation in relations:
        _update_source_cache(relation.source_type, relation.source_id, relation.source_item_id, target_key)
        if target_key == "purchase_receipt" and relation.source_type == "purchase_order":
            recompute_line_flow_state(
                relation.source_type,
                relation.source_id,
                relation.source_item_id,
                target_key,
                relation.company,
            )


def qty_in_base_uom(item_code: str | None, qty: Any, uom: str | None) -> Decimal:
    """Convierte una cantidad a la UOM base del artículo por su código.

    Es la única vía de normalización dimensional para líneas y relaciones. Si
    falta la conversión necesaria rechaza el cálculo: conservar la cantidad
    cruda permitiría eludir los límites de recepción o facturación parcial.

    Args:
        item_code: Código del artículo.
        qty: Cantidad en la UOM de presentación.
        uom: UOM en que se expresa la cantidad.

    Returns:
        Cantidad equivalente en la UOM base del artículo.
    """
    from cacao_accounting.inventario.service import InventoryServiceError, item_qty_in_base_uom

    try:
        return item_qty_in_base_uom(item_code, qty, uom)
    except InventoryServiceError as exc:
        raise DocumentFlowError(str(exc), 409) from exc


def _relation_qty_in_base_uom(source_item: Any, qty: Decimal, presentation_uom: str | None) -> Decimal:
    """Convierte una cantidad de relación a la UOM base del artículo origen.

    Args:
        source_item: Línea origen del flujo documental.
        qty: Cantidad de la relación en la UOM de presentación.
        presentation_uom: UOM en que se expresa la cantidad relacionada.

    Returns:
        Cantidad equivalente en la UOM base del artículo.
    """
    if source_item is None:
        return decimal_or_zero(qty)
    item_code = getattr(source_item, "item_code", None) or getattr(source_item, "code", None)
    return qty_in_base_uom(
        item_code,
        qty,
        presentation_uom or getattr(source_item, "uom", None),
    )


def _document_flow_lock_key(source_key: str, source_id: str, source_item_id: str, target_key: str) -> str:
    """Devuelve la clave estable de bloqueo para una línea y familia de destino."""
    raw = "\x1f".join((source_key, source_id, source_item_id, target_key))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _document_flow_lock_statement(dialect: str, lock_table: Any, lock_key: str) -> Any:
    """Construye la escritura que serializa el consumo de una línea origen."""
    statement: Any
    if dialect == "sqlite":
        statement = sqlite_insert(lock_table).values(lock_key=lock_key)
        statement = statement.on_conflict_do_update(index_elements=[lock_table.c.lock_key], set_={"lock_key": lock_key})
    elif dialect == "postgresql":
        statement = postgresql_insert(lock_table).values(lock_key=lock_key)
        statement = statement.on_conflict_do_update(index_elements=[lock_table.c.lock_key], set_={"lock_key": lock_key})
    elif dialect in {"mysql", "mariadb"}:
        statement = mysql_insert(lock_table).values(lock_key=lock_key)
        statement = statement.on_duplicate_key_update(lock_key=lock_key)
    else:
        raise DocumentFlowError(_("El bloqueo del flujo documental no está soportado por este motor de base de datos."), 500)
    return statement


def _lock_document_flow_source(source_key: str, source_id: str, source_item_id: str, target_key: str) -> None:
    """Serializa el consumo de una línea origen hasta el fin de la transacción.

    La escritura condicional sobre la fila de bloqueo se ejecuta antes de leer
    ``pending_qty``; en SQLite toma el turno de escritura y en PostgreSQL/MySQL
    bloquea la fila, de modo que otra transacción espera y recalcula el
    pendiente ya consumido (P6).

    Los llamadores que creen varias relaciones en una misma transacción deben
    recorrer las líneas en un orden estable para no bloquear dos claves en
    orden inverso entre transacciones (N24a).
    """
    lock_table = DocumentFlowLock.__table__
    lock_key = _document_flow_lock_key(source_key, source_id, source_item_id, target_key)
    dialect = database.session.get_bind().dialect.name
    database.session.execute(_document_flow_lock_statement(dialect, lock_table, lock_key))


def lock_document_flow_document(document_type: str, document_id: str) -> None:
    """Serializa la creación de relaciones con la cancelación del documento."""
    key = normalize_doctype(document_type)
    lock_key = _document_flow_lock_key(key, str(document_id), "", "")
    dialect = database.session.get_bind().dialect.name
    database.session.execute(_document_flow_lock_statement(dialect, DocumentFlowLock.__table__, lock_key))


def create_document_relation(
    *,
    source_type: str,
    source_id: str,
    source_item_id: str | None,
    target_type: str,
    target_id: str,
    target_item_id: str | None,
    qty: Any,
    uom: str | None = None,
    qty_in_base_uom: Any | None = None,
    rate: Any = None,
    amount: Any = None,
    relation_type: str | None = None,
) -> DocumentRelation:
    """Crea una relacion entre líneas validando parcialidad y compania.

    La cantidad se normaliza a la UOM base del articulo origen para que la
    comparacion contra ``pending_qty`` y el consumo acumulado sean
    dimensionalmente consistentes cuando la línea destino usa una unidad
    comercial distinta (p.ej. 1 BOX contra un origen en EA).
    """
    source_key = normalize_doctype(source_type)
    target_key = normalize_doctype(target_type)
    source_item, target_item = _validate_relation_documents(
        source_key, source_id, source_item_id, target_key, target_id, target_item_id
    )
    for key, identifier in sorted(((source_key, source_id), (target_key, target_id))):
        lock_document_flow_document(key, identifier)
    get_document_fresh(source_key, source_id)
    get_document_fresh(target_key, target_id)
    _assert_same_company(source_key, source_id, target_key, target_id)
    _assert_same_sales_party(source_key, source_id, target_key, target_id)
    assert_relation_same_party(source_key, source_id, target_key, target_id)
    _validate_relation_status(source_key, source_id, target_key, target_id)
    qty_decimal = decimal_or_zero(qty)
    if qty_decimal <= 0:
        raise DocumentFlowError(_("La cantidad relacionada debe ser mayor que cero."), 409)

    presentation_uom = uom or getattr(target_item, "uom", None) or getattr(source_item, "uom", None)
    base_qty = (
        decimal_or_zero(qty_in_base_uom)
        if qty_in_base_uom is not None
        else _relation_qty_in_base_uom(source_item, qty_decimal, presentation_uom)
    )
    if base_qty <= 0:
        raise DocumentFlowError(_("La cantidad en UOM base debe ser mayor que cero."), 409)

    if source_item_id:
        _lock_document_flow_source(source_key, source_id, source_item_id, target_key)
        available = pending_qty(
            source_key,
            source_id,
            source_item_id,
            target_key,
            exclude_draft_targets=True,
            include_target_id=target_id,
        )
        if base_qty.quantize(Decimal("0.000000001")) > available.quantize(Decimal("0.000000001")):
            raise DocumentFlowError(_("La cantidad relacionada excede el pendiente disponible."), 409)

    flow = get_flow(source_key, target_key)
    relation = DocumentRelation(
        source_type=source_key,
        source_id=source_id,
        source_item_id=source_item_id,
        target_type=target_key,
        target_id=target_id,
        target_item_id=target_item_id,
        company=get_document_company(source_key, source_id) or get_document_company(target_key, target_id),
        qty=qty_decimal,
        qty_in_base_uom=base_qty,
        uom=presentation_uom,
        rate=decimal_or_zero(rate),
        amount=decimal_or_zero(amount),
        relation_type=relation_type or flow.relation_type,
        status="active",
    )
    save_relation(relation)
    database.session.flush()
    _audit(
        "document_relation",
        relation.id,
        "create",
        None,
        {"status": relation.status, "qty": str(relation.qty), "qty_in_base_uom": str(relation.qty_in_base_uom)},
    )
    if source_item_id:
        recompute_line_flow_state(source_key, source_id, source_item_id, target_key, relation.company)
        _update_source_cache(source_key, source_id, source_item_id, target_key)
    return relation


def _validate_relation_documents(source_key, source_id, source_item_id, target_key, target_id, target_item_id):
    """Valida el flujo y las líneas asociadas a una relación.

    Verifica que ambas líneas existan y pertenezcan a sus documentos, y que
    una relación línea a línea no cruce artículos o UOMs incompatibles que
    harían inconsistente la trazabilidad de cantidades del flujo documental.
    """
    if not is_allowed_flow(source_key, target_key):
        raise DocumentFlowError(
            _(RELACION_NO_PERMITIDA_SOURCE_KEY_S_TARGET_KEY_S) % {"source_key": source_key, "target_key": target_key},
            400,
        )
    source_item = get_document_item(source_key, source_item_id) if source_item_id else None
    target_item = get_document_item(target_key, target_item_id) if target_item_id else None
    if source_item_id and not source_item:
        raise DocumentFlowError(_(_MSG_LINEA_ORIGEN), 404)
    if target_item_id and not target_item:
        raise DocumentFlowError(_("Línea destino no encontrada."), 404)
    if source_item and get_item_parent_id(get_document_type(source_key), source_item) != source_id:
        raise DocumentFlowError(_("La línea origen no pertenece al documento indicado."), 409)
    if target_item and get_item_parent_id(get_document_type(target_key), target_item) != target_id:
        raise DocumentFlowError(_("La línea destino no pertenece al documento indicado."), 409)
    source_item_code = getattr(source_item, "item_code", None) if source_item else None
    target_item_code = getattr(target_item, "item_code", None) if target_item else None
    if source_item_code and target_item_code and source_item_code != target_item_code:
        raise DocumentFlowError(_("La línea destino usa un artículo distinto al de la línea origen de la relación."), 409)
    return source_item, target_item


def _validate_relation_status(source_key: str, source_id: str, target_key: str, target_id: str) -> None:
    """Valida estados de documentos en una relación."""
    source_doc = get_document_fresh(source_key, source_id)
    target_doc = get_document_fresh(target_key, target_id)
    if source_doc is None:
        raise DocumentFlowError(_(DOCUMENTO_ORIGEN_NO_ENCONTRADO), 404)
    if target_doc is None:
        raise DocumentFlowError(_("Documento destino no encontrado."), 404)
    if getattr(source_doc, "docstatus", None) != 1:
        raise DocumentFlowError(_("El documento origen debe estar aprobado (docstatus=1) para crear la relación."), 409)
    if getattr(target_doc, "docstatus", None) == 2:
        raise DocumentFlowError(_("No se puede crear una relación hacia un documento cancelado (docstatus=2)."), 409)


def get_target_line_source(target_type: str, target_item_id: str) -> dict[str, str]:
    """Devuelve el origen activo que debe conservar una línea editada."""
    relation = (
        database.session.execute(
            database.select(DocumentRelation)
            .filter_by(
                target_type=normalize_doctype(target_type),
                target_item_id=target_item_id,
                status="active",
            )
            .order_by(DocumentRelation.created.asc(), DocumentRelation.id.asc())
        )
        .scalars()
        .first()
    )
    if not relation:
        return {}
    return {
        "source_type": relation.source_type,
        "source_id": relation.source_id,
        "source_item_id": relation.source_item_id or "",
    }


def revert_relations_for_target(target_type: str, target_id: str, reason: str = "target_cancelled") -> int:
    """Revert linked documents through the authorized flow transition."""
    target_key = normalize_doctype(target_type)
    target_rows = (
        database.session.execute(
            database.select(DocumentRelation).filter_by(target_type=target_key, target_id=target_id, status="active")
        )
        .scalars()
        .all()
    )
    source_rows: Sequence[DocumentRelation] = []
    if reason != "draft_edited":
        source_rows = (
            database.session.execute(
                database.select(DocumentRelation).filter_by(source_type=target_key, source_id=target_id, status="active")
            )
            .scalars()
            .all()
        )
    from cacao_accounting.internal_control_service import flow_evidence_transition

    with flow_evidence_transition(*target_rows, *source_rows):
        result = _revert_relations_for_target(target_type, target_id, reason)
        database.session.flush()
        return result


def _revert_relations_for_target(target_type: str, target_id: str, reason: str) -> int:
    """Revierte relaciones activas de un documento destino y libera saldos.

    Tambien revierte relaciones donde el documento cancelado es SOURCE
    (relaciones downstream), propagando la invalidez de caches.
    """
    target_key = normalize_doctype(target_type)
    relations = (
        database.session.execute(
            database.select(DocumentRelation).filter_by(target_type=target_key, target_id=target_id, status="active")
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    for relation in relations:
        before = {"status": relation.status, "qty": str(relation.qty)}
        relation.status = "reverted"
        relation.reversed_at = now
        relation.reversed_by = _current_user_id()
        relation.reversal_reason = reason
        if relation.source_item_id:
            recompute_line_flow_state(
                relation.source_type,
                relation.source_id,
                relation.source_item_id,
                relation.target_type,
                relation.company,
            )
            _update_source_cache(relation.source_type, relation.source_id, relation.source_item_id, relation.target_type)
        _audit(
            "document_relation",
            relation.id,
            "revert",
            before,
            {"status": relation.status, "reason": reason},
        )
    downstream: Sequence[DocumentRelation] = []
    if reason != "draft_edited":
        downstream = (
            database.session.execute(
                database.select(DocumentRelation).filter_by(source_type=target_key, source_id=target_id, status="active")
            )
            .scalars()
            .all()
        )
    for relation in downstream:
        before = {"status": relation.status, "qty": str(relation.qty)}
        relation.status = "reverted"
        relation.reversed_at = now
        relation.reversed_by = _current_user_id()
        relation.reversal_reason = reason
        if relation.source_item_id:
            recompute_line_flow_state(
                relation.source_type,
                relation.source_id,
                relation.source_item_id,
                relation.target_type,
                relation.company,
            )
            _update_source_cache(relation.source_type, relation.source_id, relation.source_item_id, relation.target_type)
        _audit(
            "document_relation",
            relation.id,
            "revert",
            before,
            {"status": relation.status, "reason": reason},
        )
    return len(relations) + len(downstream)


def _known_target_key(target_type: str) -> str:
    """Normaliza y valida el tipo documental destino del cierre.

    Un tipo ausente es un error de cliente; uno desconocido propaga el
    ``ValueError`` del registro para que la ruta lo traduzca a 400 (#1465).
    """
    target_key = normalize_doctype(str(target_type or ""))
    if not target_key:
        raise DocumentFlowError(_("Debe indicar el tipo de documento destino."), 400)
    get_document_type(target_key)
    return target_key


def close_line_balance(
    *,
    source_type: str,
    source_id: str,
    source_item_id: str | None,
    target_type: str,
    qty: Any | None = None,
    uom: str | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Cierra manualmente saldo pendiente de una línea fuente.

    ``qty`` se interpreta en ``uom`` (o en la UOM de la línea si se omite) y se
    convierte a la UOM base antes de acumularse en ``closed_qty``. Si ``qty``
    no se indica se cierra todo el pendiente, que ya está expresado en base.

    Contrato transaccional: el servicio solo hace ``flush``. El llamador debe
    confirmar la transacción antes de responder éxito; la ruta API lo hace
    antes del ``jsonify`` para no publicar un cierre no persistido (#1466).
    """
    source_key = normalize_doctype(source_type)
    target_key = _known_target_key(target_type)
    if not reason.strip():
        raise DocumentFlowError(_("Debe indicar el motivo del cierre de saldo."), 409)
    if not is_allowed_flow(source_key, target_key):
        raise DocumentFlowError(
            _(RELACION_NO_PERMITIDA_SOURCE_KEY_S_TARGET_KEY_S) % {"source_key": source_key, "target_key": target_key},
            400,
        )
    source_document = get_document(source_key, source_id)
    if source_document is None:
        raise DocumentFlowError(_(DOCUMENTO_ORIGEN_NO_ENCONTRADO), 404)
    if getattr(source_document, "docstatus", None) != 1:
        raise DocumentFlowError(_("El documento origen debe estar aprobado para cerrar saldos."), 409)
    source_item = get_document_item(source_key, source_item_id)
    if source_item is None:
        raise DocumentFlowError(_(_MSG_LINEA_ORIGEN), 404)
    # #1019: el cierre se autoriza por la cabecera; la línea debe pertenecer a
    # ese mismo documento y no a otro de la compañía o de otra compañía.
    if get_item_parent_id(get_document_type(source_key), source_item) != str(source_id):
        raise DocumentFlowError(_("La línea origen no pertenece al documento indicado."), 400)
    available = pending_qty(
        source_key,
        source_id,
        source_item_id,
        target_key,
        exclude_draft_targets=True,
    )
    if qty in (None, ""):
        close_qty = available
    else:
        close_qty = _relation_qty_in_base_uom(source_item, decimal_or_zero(qty), uom or getattr(source_item, "uom", None))
    if close_qty <= 0:
        raise DocumentFlowError(_("La cantidad a cerrar debe ser mayor que cero."), 409)
    if close_qty.quantize(Decimal("0.000000001")) > available.quantize(Decimal("0.000000001")):
        raise DocumentFlowError(_("La cantidad a cerrar excede el pendiente disponible."), 409)
    company = get_document_company(source_key, source_id)
    state = recompute_line_flow_state(source_key, source_id, source_item_id, target_key, company)
    before = {
        "closed_qty": str(state.closed_qty),
        "pending_qty": str(state.pending_qty),
        "line_status": state.line_status,
    }
    state.closed_qty = decimal_or_zero(state.closed_qty) + close_qty
    state.closed_at = datetime.now(UTC)
    state.closed_by = _current_user_id()
    state.close_reason = reason.strip()
    state = recompute_line_flow_state(source_key, source_id, source_item_id, target_key, company)
    _audit(
        "document_line_flow_state",
        state.id,
        "close",
        before,
        {"closed_qty": str(state.closed_qty), "pending_qty": str(state.pending_qty), "reason": reason.strip()},
    )
    return _state_payload(state)


def close_document_balances(
    *,
    source_type: str,
    source_id: str,
    target_type: str,
    reason: str,
) -> list[dict[str, Any]]:
    """Cierra todo el saldo pendiente de un documento fuente hacia un target.

    Al igual que :func:`close_line_balance`, el llamador conserva el control
    del commit para que la evidencia quede confirmada antes de responder.
    """
    closed: list[dict[str, Any]] = []
    _known_target_key(target_type)
    for item in get_document_items(source_type, source_id):
        available = pending_qty(source_type, source_id, item.id, target_type, exclude_draft_targets=True)
        if available > 0:
            closed.append(
                close_line_balance(
                    source_type=source_type,
                    source_id=source_id,
                    source_item_id=item.id,
                    target_type=target_type,
                    reason=reason,
                )
            )
    return closed


def _state_payload(state: Any) -> dict[str, Any]:
    """Serializa estado de línea para API."""
    return {
        "source_type": state.source_type,
        "source_id": state.source_id,
        "source_item_id": state.source_item_id,
        "target_type": state.target_type,
        "source_qty": _to_json_number(state.source_qty),
        "processed_qty": _to_json_number(state.processed_qty),
        "cancelled_qty": _to_json_number(state.cancelled_qty),
        "closed_qty": _to_json_number(state.closed_qty),
        "pending_qty": _to_json_number(state.pending_qty),
        "line_status": state.line_status,
    }


def _build_source_query(spec: Any, company: str | None, party_id: str | None, party_type: str | None) -> Any:
    """Construye la consulta base para documentos fuente."""
    query = database.select(spec.header_model).filter_by(docstatus=1)
    if company and hasattr(spec.header_model, "company"):
        query = query.filter_by(company=company)
    if party_id:
        if hasattr(spec.header_model, "customer_id") and party_type == "customer":
            query = query.filter_by(customer_id=party_id)
        elif hasattr(spec.header_model, "supplier_id") and party_type == "supplier":
            query = query.filter_by(supplier_id=party_id)
    return query


def _collect_source_document_row(
    source_key: str,
    document: Any,
    target_key: str,
) -> dict[str, Any] | None:
    """Recolecta informacion de un documento fuente si tiene líneas pendientes."""
    items = get_source_items(source_key, document.id, target_key)
    if not items:
        return None
    return {
        "source_type": source_key,
        "source_id": document.id,
        "document_no": getattr(document, "document_no", None) or document.id,
        "company": getattr(document, "company", None),
        "posting_date": str(getattr(document, "posting_date", "") or ""),
        "pending_lines": len(items),
    }


def list_source_documents(
    target_type: str,
    company: str | None = None,
    party_type: str | None = None,
    party_id: str | None = None,
) -> list[dict[str, Any]]:
    """Lista documentos fuente aprobados con saldo para un destino."""
    target_key = normalize_doctype(target_type)
    sources = sorted(source for source, _target in ALLOWED_FLOWS if _target == target_key)
    rows: list[dict[str, Any]] = []
    for source_key in sources:
        spec = get_document_type(source_key)
        query = _build_source_query(spec, company, party_id, party_type)
        for document in database.session.execute(query).scalars().all():
            row = _collect_source_document_row(source_key, document, target_key)
            if row:
                rows.append(row)
    return rows


def get_pending_lines(
    *,
    source_document_type: str,
    source_document_ids: list[str],
    target_document_type: str,
    company: str | None = None,
) -> list[dict[str, Any]]:
    """Obtiene líneas pendientes desde uno o varios documentos fuente."""
    lines: list[dict[str, Any]] = []
    for source_id in source_document_ids:
        source_company = get_document_company(source_document_type, source_id)
        if company and source_company and source_company != company:
            raise DocumentFlowError(_("No se pueden mezclar companias incompatibles."), 409)
        document = get_document(source_document_type, source_id)
        document_no = getattr(document, "document_no", None) or source_id
        for line in get_source_items(source_document_type, source_id, target_document_type):
            line["source_document_no"] = document_no
            lines.append(line)
    return lines


O2C_CUSTOMER_TARGETS = {
    "sales_request",
    "sales_quotation",
    "sales_order",
    "delivery_note",
    "sales_invoice",
    "sales_credit_note",
    "sales_debit_note",
    "sales_return",
}


def _validate_target_customer(target_type: str, company: str, payload: dict[str, Any]) -> None:
    """Rechaza un cliente sin rol, inactivo o ajeno antes de persistir el destino."""
    customer_id = payload.get("customer_id")
    if target_type not in O2C_CUSTOMER_TARGETS or not customer_id:
        return
    from cacao_accounting.ventas.services import _validated_customer

    try:
        _validated_customer(str(customer_id), company)
    except ValueError as exc:
        raise DocumentFlowError(str(exc), 400) from exc


def _target_source_documents(lines: list[dict[str, Any]]) -> list[Any]:
    """Carga y valida los documentos origen de un alta genérica."""
    documents: list[Any] = []
    for selected in lines:
        source_type = normalize_doctype(str(selected.get("source_document_type") or selected.get("source_type") or ""))
        source_id = str(selected.get("source_document_id") or selected.get("source_id") or "")
        if not source_type or not source_id:
            raise DocumentFlowError(_("Cada línea debe indicar su documento y fila de origen."), 400)
        document = get_document(source_type, source_id)
        if document is None:
            raise DocumentFlowError(_("Documento origen no encontrado."), 404)
        if getattr(document, "docstatus", 0) != 1:
            raise DocumentFlowError(_("El documento origen debe estar aprobado antes de derivar un destino."), 409)
        documents.append(document)
    return documents


def _single_source_value(values: list[Any], message: str) -> Any:
    """Devuelve un valor común o rechaza una combinación incompatible."""
    present = {value for value in values if value not in (None, "")}
    if len(present) > 1:
        raise DocumentFlowError(message, 409)
    return next(iter(present), None)


def _target_source_context(
    lines: list[dict[str, Any]],
    company: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Deriva el contexto común que comparten las líneas de origen."""
    from cacao_accounting.document_flow.context import effective_currency

    documents = _target_source_documents(lines)
    source_company = _single_source_value(
        [getattr(document, "company", None) for document in documents],
        _("No se pueden mezclar documentos de compañías distintas."),
    )
    if source_company and source_company != company:
        raise DocumentFlowError(_("La compañía destino debe coincidir con el documento origen."), 400)

    source_currency = _single_source_value(
        [effective_currency(document) for document in documents],
        _("No se pueden mezclar monedas transaccionales en un mismo destino."),
    )
    requested_currency = payload.get("transaction_currency") or payload.get("currency")
    if requested_currency and source_currency and str(requested_currency) != str(source_currency):
        raise DocumentFlowError(_("La moneda destino debe coincidir con la moneda del documento origen."), 400)

    source_base_currency = _single_source_value(
        [getattr(document, "base_currency", None) for document in documents],
        _("No se pueden mezclar monedas base en un mismo destino."),
    )
    source_exchange_rate = _single_source_value(
        [getattr(document, "exchange_rate", None) for document in documents],
        _("No se pueden mezclar tasas de cambio en un mismo destino."),
    )
    supplier_id = _single_source_value(
        [getattr(document, "supplier_id", None) for document in documents],
        _("No se pueden mezclar proveedores en un mismo destino."),
    )
    supplier_name = _single_source_value(
        [getattr(document, "supplier_name", None) for document in documents],
        _("No se pueden mezclar proveedores en un mismo destino."),
    )
    customer_id = _single_source_value(
        [getattr(document, "customer_id", None) for document in documents],
        _("No se pueden mezclar clientes en un mismo destino."),
    )
    customer_name = _single_source_value(
        [getattr(document, "customer_name", None) for document in documents],
        _("No se pueden mezclar clientes en un mismo destino."),
    )
    from_warehouse = _single_source_value(
        [getattr(document, "from_warehouse", None) for document in documents],
        _("No se pueden mezclar bodegas de origen en un mismo destino."),
    )
    to_warehouse = _single_source_value(
        [getattr(document, "to_warehouse", None) for document in documents],
        _("No se pueden mezclar bodegas de destino en un mismo destino."),
    )
    return {
        "transaction_currency": requested_currency or source_currency,
        "base_currency": payload.get("base_currency") or source_base_currency,
        "exchange_rate": payload.get("exchange_rate") or source_exchange_rate,
        "supplier_id": payload.get("supplier_id") or supplier_id,
        "supplier_name": payload.get("supplier_name") or supplier_name,
        "customer_id": payload.get("customer_id") or customer_id,
        "customer_name": payload.get("customer_name") or customer_name,
        "from_warehouse": payload.get("from_warehouse") or from_warehouse,
        "to_warehouse": payload.get("to_warehouse") or to_warehouse,
    }


def _create_target_header(
    target_spec: Any,
    target_type: str,
    company: str,
    posting_date: Any,
    payload: dict[str, Any],
    source_context: dict[str, Any] | None = None,
) -> Any:
    """Crea y persiste el header del documento destino."""
    _validate_target_customer(target_type, company, payload)
    context = source_context or {}
    header_values = {
        "company": company,
        "posting_date": posting_date,
        "docstatus": 0,
        # #2254: los alias de nota/devolución comparten modelo con la factura;
        # el registro debe conservar el subtipo lógico solicitado.
        "document_type": target_type,
        "purpose": payload.get("purpose") or "receipt",
        "supplier_id": payload.get("supplier_id") or context.get("supplier_id"),
        "supplier_name": payload.get("supplier_name") or context.get("supplier_name"),
        "customer_id": payload.get("customer_id") or context.get("customer_id"),
        "customer_name": payload.get("customer_name") or context.get("customer_name"),
        "transaction_currency": context.get("transaction_currency"),
        "base_currency": context.get("base_currency"),
        "exchange_rate": context.get("exchange_rate"),
        "from_warehouse": context.get("from_warehouse"),
        "to_warehouse": context.get("to_warehouse"),
        "remarks": payload.get("remarks"),
    }
    target = target_spec.header_model(
        **{
            field: value
            for field, value in header_values.items()
            if value is not None and hasattr(target_spec.header_model, field)
        }
    )
    database.session.add(target)
    database.session.flush()
    assign_document_identifier(
        document=target,
        entity_type=target_type,
        posting_date_raw=posting_date,
        naming_series_id=payload.get("naming_series_id"),
        external_counter_id=payload.get("external_counter_id"),
        external_number=payload.get("external_number"),
    )
    log_create(target)
    return target


def _process_target_line(
    index: int,
    selected: dict[str, Any],
    target: Any,
    target_spec: Any,
    target_type: str,
) -> dict[str, Any]:
    """Procesa una línea individual del documento destino."""
    source_type = normalize_doctype(str(selected.get("source_document_type") or selected.get("source_type") or ""))
    source_id = str(selected.get("source_document_id") or selected.get("source_id") or "")
    source_item_id = str(selected.get("source_row_id") or selected.get("source_item_id") or "")
    source_item = get_document_item(source_type, source_item_id)
    if not source_item:
        raise DocumentFlowError(_(_MSG_LINEA_ORIGEN), 404)
    qty = decimal_or_zero(selected.get("qty"))
    if qty <= 0:
        raise DocumentFlowError(_("La cantidad de la línea debe ser mayor que cero."), 400)
    rate = decimal_or_zero(getattr(source_item, "rate", 0))
    amount = qty * rate
    target_currency = getattr(target, "transaction_currency", None)
    if target_currency:
        amount = quantize_currency_amount(amount, str(target_currency))
    item_values = {
        target_spec.parent_field: target.id,
        "item_code": getattr(source_item, "item_code", ""),
        "item_name": getattr(source_item, "item_name", None),
        "description": getattr(source_item, "description", None),
        "qty": qty,
        "qty_in_base_uom": _relation_qty_in_base_uom(source_item, qty, getattr(source_item, "uom", None)),
        "uom": getattr(source_item, "uom", None),
        "rate": rate,
        "amount": amount,
    }
    # #2535: conserva los atributos de línea que el destino realmente admite,
    # sin reflexión indiscriminada sobre todas las columnas del modelo.
    for field in (
        "warehouse",
        "batch_id",
        "serial_no",
        "expiry_date",
        "cost_center_code",
        "unit_code",
        "project_code",
    ):
        if not hasattr(target_spec.item_model, field):
            continue
        value = getattr(source_item, field, None)
        if value is not None:
            item_values[field] = value
    item = target_spec.item_model(
        **{field: value for field, value in item_values.items() if hasattr(target_spec.item_model, field)}
    )
    database.session.add(item)
    database.session.flush()
    create_document_relation(
        source_type=source_type,
        source_id=source_id,
        source_item_id=source_item_id,
        target_type=target_type,
        target_id=target.id,
        target_item_id=item.id,
        qty=qty,
        uom=getattr(item, "uom", None),
        rate=rate,
        amount=amount,
    )
    return {"index": index, "target_item_id": item.id}


def create_target_document(payload: dict[str, Any], *, commit: bool = True) -> dict[str, Any]:
    """Crea un documento destino generico a partir de líneas fuente.

    ``commit=False`` permite que un servicio de negocio agregue relaciones
    complementarias y confirme el documento de forma atómica.
    """
    target_type = normalize_doctype(str(payload.get("target_document_type", "")))
    # #1516: el constructor genérico solo cubre documentos operativos. Un
    # comprobante contable exige el servicio contable canónico; aceptarlo aquí
    # dejaría un header sin compañía y terminaría en HTTP 500 al numerarlo.
    if target_type == "journal_entry":
        raise DocumentFlowError(_("Doctype no soportado."), 400)
    company = payload.get("company") or payload.get("company_id")
    try:
        posting_date = parse_posting_date(payload.get("posting_date"))
    except IdentifierConfigurationError as exc:
        raise DocumentFlowError(str(exc), 400) from exc
    lines = payload.get("lines") or []
    if not target_type or not company or not posting_date or not lines:
        raise DocumentFlowError(_("Debe indicar destino, compañía, fecha y líneas."), 400)
    if target_type == "payment_entry":
        from cacao_accounting.document_flow.payment import _create_payment_target

        return _create_payment_target(payload, commit=commit)

    target_spec = get_document_type(target_type)
    source_context = _target_source_context(lines, company, payload)
    target = _create_target_header(target_spec, target_type, company, posting_date, payload, source_context)

    created_lines = []
    for index, selected in enumerate(lines):
        created_lines.append(_process_target_line(index, selected, target, target_spec, target_type))
    if commit:
        database.session.commit()
    return {
        "target_type": target_type,
        "target_id": target.id,
        "document_no": getattr(target, "document_no", None),
        "lines": created_lines,
    }


# Re-exportir funciones de pago desde el modulo dedicado para compatibilidad.
from cacao_accounting.document_flow.payment import (  # noqa: E402
    PaymentAllocationContext,
    apply_advance_to_invoice,
    apply_payment_reconciliation,
    compute_outstanding_amount,
    compute_payment_unallocated_amount,
    payment_reference_candidates,
    payment_reconciliation_candidates,
    refresh_outstanding_amount_cache,
)

DOCUMENTO_ORIGEN_NO_ENCONTRADO = "Documento origen no encontrado."
RELACION_NO_PERMITIDA_SOURCE_KEY_S_TARGET_KEY_S = "Relación no permitida: %(source_key)s -> %(target_key)s"

__all__ = [
    "DocumentFlowError",
    "PaymentAllocationContext",
    "apply_advance_to_invoice",
    "apply_payment_reconciliation",
    "close_document_balances",
    "close_line_balance",
    "compute_outstanding_amount",
    "compute_payment_unallocated_amount",
    "create_document_relation",
    "create_target_document",
    "get_document_flow_items",
    "get_pending_lines",
    "get_source_items",
    "list_source_documents",
    "payment_reference_candidates",
    "payment_reconciliation_candidates",
    "pending_qty",
    "refresh_outstanding_amount_cache",
    "refresh_source_caches_for_target",
    "revert_relations_for_target",
]
