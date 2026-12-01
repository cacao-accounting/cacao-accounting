# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Estados informativos calculados para documentos operativos."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable

from cacao_accounting.i18n import _

from cacao_accounting.document_flow.registry import ALLOWED_FLOWS, normalize_doctype
from cacao_accounting.document_flow.repository import (
    consumed_qty_for_source,
    decimal_or_zero,
    get_document,
    get_document_items,
    get_line_flow_state,
)
from cacao_accounting.document_flow.service import compute_outstanding_amount, source_qty_in_base_uom


@dataclass(frozen=True)
class DocumentStatusInfo:
    """Estado unico calculado para UI y reportes."""

    code: str
    label: str
    full_label: str
    tone: str
    badge_class: str
    icon: str


@dataclass(frozen=True)
class FlowProgress:
    """Avance agregado de un documento fuente hacia un tipo destino."""

    target_type: str
    relation_type: str
    total_qty: Decimal
    processed_qty: Decimal
    closed_qty: Decimal
    pending_qty: Decimal


BADGE_CLASSES = {
    "gray": "text-bg-secondary",
    "green": "text-bg-success",
    "blue": "text-bg-primary",
    "red": "text-bg-danger",
    "orange": "text-bg-warning",
}

BADGE_ICONS = {
    "gray": "bi-circle-fill",
    "green": "bi-check-circle-fill",
    "blue": "bi-arrow-repeat",
    "red": "bi-exclamation-triangle-fill",
    "orange": "bi-hourglass-split",
}


def _status(code: str, label: str, tone: str, full_label: str | None = None) -> DocumentStatusInfo:
    """Construye un estado de documento consistente para templates y API."""
    return DocumentStatusInfo(
        code=code,
        label=label,
        full_label=full_label or label,
        tone=tone,
        badge_class=BADGE_CLASSES[tone],
        icon=BADGE_ICONS[tone],
    )


def calculate_document_status(document_type: str, document_or_id: Any) -> DocumentStatusInfo:
    """Calcula el estado principal visible de un documento."""
    doctype = normalize_doctype(document_type)
    document = document_or_id if not isinstance(document_or_id, str) else get_document(doctype, document_or_id)
    if document is None:
        return _status("requires_attention", _("Requiere Atención"), "red")

    from cacao_accounting.database import ApprovalRequest, database

    pending_requests = (
        database.session.execute(
            database.select(ApprovalRequest)
            .where(
                ApprovalRequest.document_type.in_((doctype, f"cancel_{doctype}")),
                ApprovalRequest.document_id == document.id,
                ApprovalRequest.status.startswith("Pending"),
            )
            .order_by(ApprovalRequest.created_at.desc())
        )
        .scalars()
        .all()
    )
    if pending_requests:
        # La solicitud de anulación usa el tipo ``cancel_<doctype>``; si
        # convive con una aprobación, la anulación gobierna el badge.
        req = next(
            (item for item in pending_requests if item.status.startswith("Pending Cancel")),
            pending_requests[0],
        )
        if req.status == "Pending Approval":
            return _status("pending_approval", _("Pendiente de Aprobación"), "orange")
        elif req.status == "Pending Cancellation" or req.status.startswith("Pending Cancel"):
            return _status("pending_cancellation", _("Anulación Pendiente"), "orange")
        else:
            return _status("pending_approval", _(req.status), "orange")

    docstatus = getattr(document, "docstatus", None)
    journal_status = _journal_entry_status(doctype=doctype, document=document, docstatus=docstatus)
    if journal_status:
        return journal_status

    status_by_docstatus = _status_from_docstatus(docstatus)
    if status_by_docstatus:
        return status_by_docstatus

    payment_status = _payment_status(doctype, document)
    if payment_status:
        return payment_status

    progress = _primary_flow_progress(doctype, document)
    if progress:
        return _status_from_progress(progress)

    if docstatus == 1:
        return _status("open", _("Abierto"), "blue")
    return _status("requires_attention", _("Requiere Atención"), "red")


def _journal_entry_status(doctype: str, document: Any, docstatus: Any) -> DocumentStatusInfo | None:
    if doctype != "journal_entry" or docstatus is not None:
        return None
    status = str(getattr(document, "status", "") or "").lower()
    if status == "pending approval":
        return _status("pending_approval", _("Pendiente de Aprobación"), "orange")
    if status in {"draft", "rejected"}:
        return _status("draft", _("Borrador"), "gray")
    if status == "submitted":
        return _status("open", _("Contabilizado"), "blue")
    if status == "cancelled":
        return _status("cancelled", _("Cancelado"), "gray")
    return None


def _status_from_docstatus(docstatus: Any) -> DocumentStatusInfo | None:
    match docstatus:
        case 0:
            return _status("draft", _("Borrador"), "gray")
        case 2:
            return _status("cancelled", _("Cancelado"), "gray")
        case _:
            return None


def _payment_status(doctype: str, document: Any) -> DocumentStatusInfo | None:
    """Calcula estados de pago para facturas y pagos."""
    if doctype == "payment_entry":
        return _status("paid", _("Pagado"), "green")

    if doctype not in {
        "purchase_invoice",
        "purchase_credit_note",
        "purchase_debit_note",
        "sales_invoice",
        "sales_credit_note",
        "sales_debit_note",
        "sales_return",
    }:
        return None

    grand_total = decimal_or_zero(getattr(document, "grand_total", 0))
    outstanding = compute_outstanding_amount(document)
    if grand_total <= 0:
        return None
    if outstanding <= 0:
        return _status("paid", _("Pagado"), "green")
    paid = grand_total - outstanding
    if paid > 0:
        return _status("partially_paid", _("Pagado Parcialmente"), "blue")
    if doctype in {"purchase_invoice", "purchase_credit_note", "purchase_debit_note"}:
        return _status("pending_payment", _("Pendiente Pagar"), "blue")
    return _status("pending_collection", _("Pendiente Cobrar"), "blue")


def _primary_flow_progress(doctype: str, document: Any) -> FlowProgress | None:
    """Devuelve el flujo operativo que debe gobernar el estado principal."""
    target_types = _flow_targets_for_document(doctype, document)
    if doctype == "sales_request":
        return _combined_flow_progress(doctype, document.id, target_types)
    physical_target = {"purchase_order": "purchase_receipt", "sales_order": "delivery_note"}.get(doctype)
    billing_target = {"purchase_order": "purchase_invoice", "sales_order": "sales_invoice"}.get(doctype)
    if physical_target in target_types and billing_target in target_types:
        physical = _flow_progress(doctype, document.id, physical_target)
        billing = _flow_progress(doctype, document.id, billing_target)
        if physical and billing:
            if physical.pending_qty > 0:
                return physical
            if billing.pending_qty > 0:
                return billing
            return billing
    progress = _find_flow_progress_with_activity(doctype, document.id, target_types)
    if progress:
        return progress
    return _find_flow_progress_with_total(doctype, document.id, target_types)


def _flow_targets_for_document(doctype: str, document: Any) -> list[str]:
    """Ajusta los destinos primarios según la naturaleza de las líneas."""
    targets = _primary_flow_targets(doctype)
    physical_target = {"purchase_order": "purchase_receipt", "sales_order": "delivery_note"}.get(doctype)
    if physical_target is None or physical_target not in targets:
        return targets
    from cacao_accounting.database import Item, database

    item_codes = {str(item.item_code) for item in get_document_items(doctype, document.id) if getattr(item, "item_code", None)}
    if not item_codes:
        return targets
    requires_receipt = (
        database.session.query(Item).filter(Item.code.in_(item_codes), Item.is_stock_item.is_(True)).first() is not None
    )
    if requires_receipt:
        return targets
    return [target for target in targets if target != physical_target]


def _primary_flow_targets(doctype: str) -> list[str]:
    return {
        "purchase_order": ["purchase_receipt", "purchase_invoice"],
        "purchase_receipt": ["purchase_invoice"],
        "purchase_invoice": ["import_landed_cost"],
        "purchase_credit_note": [],
        "purchase_debit_note": [],
        "purchase_request": ["purchase_order", "purchase_quotation"],
        "purchase_quotation": ["supplier_quotation"],
        "supplier_quotation": ["purchase_order"],
        "sales_order": ["delivery_note", "sales_invoice"],
        "delivery_note": ["sales_invoice"],
        "sales_request": ["sales_quotation", "sales_order"],
        "sales_quotation": ["sales_order"],
    }.get(doctype, [])


def _find_flow_progress_with_activity(doctype: str, source_id: str, target_types: list[str]) -> FlowProgress | None:
    return _first_matching_flow_progress(doctype, source_id, target_types, _flow_progress_has_activity)


def _find_flow_progress_with_total(doctype: str, source_id: str, target_types: list[str]) -> FlowProgress | None:
    return _first_matching_flow_progress(doctype, source_id, target_types, _flow_progress_has_total)


def _first_matching_flow_progress(
    doctype: str,
    source_id: str,
    target_types: list[str],
    predicate: Callable[[FlowProgress], bool],
) -> FlowProgress | None:
    for target_type in target_types:
        if (doctype, target_type) not in ALLOWED_FLOWS:
            continue
        progress = _flow_progress(doctype, source_id, target_type)
        if progress and predicate(progress):
            return progress
    return None


def _flow_progress_has_activity(progress: FlowProgress) -> bool:
    """Indica si el flujo ya tiene consumo o cierre efectivo."""
    return progress.processed_qty > 0 or progress.closed_qty > 0


def _flow_progress_has_total(progress: FlowProgress) -> bool:
    return progress.total_qty > 0


def _physical_flow_items(items: list[Any]) -> list[Any]:
    """Limita el avance físico a las líneas que sí son inventariables."""
    from cacao_accounting.database import Item, database

    item_codes = {str(item.item_code) for item in items if getattr(item, "item_code", None)}
    if not item_codes:
        return []
    stock_codes = set(
        database.session.execute(
            database.select(Item.code).where(Item.code.in_(item_codes), Item.is_stock_item.is_(True))
        ).scalars()
    )
    return [item for item in items if str(getattr(item, "item_code", None)) in stock_codes]


def _flow_progress(source_type: str, source_id: str, target_type: str) -> FlowProgress | None:
    """Calcula avance por cantidades para un flujo fuente -> destino."""
    items = get_document_items(source_type, source_id)
    if (source_type, target_type) in {
        ("purchase_order", "purchase_receipt"),
        ("sales_order", "delivery_note"),
    }:
        items = _physical_flow_items(items)
    if not items:
        return None
    total = Decimal("0")
    processed = Decimal("0")
    closed = Decimal("0")
    for item in items:
        total += source_qty_in_base_uom(item)
        state = get_line_flow_state(source_type, source_id, item.id, target_type)
        processed += consumed_qty_for_source(
            source_type,
            source_id,
            item.id,
            target_type,
            # La solicitud queda consumida al convertirse en orden, aunque la
            # orden siga en borrador (#1621).
            exclude_draft_targets=not (source_type == "sales_request" and target_type == "sales_order"),
        )
        closed += decimal_or_zero(getattr(state, "closed_qty", 0)) if state else Decimal("0")
    pending = total - processed - closed
    if pending < 0:
        pending = Decimal("0")
    relation_type = ALLOWED_FLOWS[(source_type, target_type)].relation_type
    return FlowProgress(
        target_type=target_type,
        relation_type=relation_type,
        total_qty=total,
        processed_qty=processed,
        closed_qty=closed,
        pending_qty=pending,
    )


def _combined_flow_progress(doctype: str, source_id: str, target_types: list[str]) -> FlowProgress | None:
    """Suma el avance de todos los destinos permitidos de una solicitud.

    Una ``sales_request`` puede convertirse directamente en orden o pasar por
    cotización; ambos destinos consumen porciones distintas de la misma línea.
    El estado debe reflejar el consumo conjunto, no el primer destino con
    actividad (#1621).
    """
    progresses: list[FlowProgress] = []
    total = Decimal("0")
    for target_type in target_types:
        if (doctype, target_type) not in ALLOWED_FLOWS:
            continue
        progress = _flow_progress(doctype, source_id, target_type)
        if progress is not None:
            progresses.append(progress)
            total = max(total, progress.total_qty)
    if not progresses or total <= 0:
        return None
    processed = sum((progress.processed_qty for progress in progresses), Decimal("0"))
    closed = sum((progress.closed_qty for progress in progresses), Decimal("0"))
    pending = total - processed - closed
    if pending < 0:
        pending = Decimal("0")
    if pending == 0:
        selected = next((progress for progress in progresses if progress.pending_qty == 0), progresses[0])
    else:
        selected = max(progresses, key=lambda progress: progress.processed_qty + progress.closed_qty)
    return FlowProgress(
        target_type=selected.target_type,
        relation_type=selected.relation_type,
        total_qty=total,
        processed_qty=processed,
        closed_qty=closed,
        pending_qty=pending,
    )


def _status_from_progress(progress: FlowProgress) -> DocumentStatusInfo:
    """Mapea avance operativo a un estado visible unico."""
    if progress.pending_qty == 0:
        return _status("completed", _("Completado"), "green")

    partial = progress.processed_qty > 0 or progress.closed_qty > 0
    match progress.relation_type:
        case "receipt":
            return (
                _status("partially_received", _("Recibido Parcialmente"), "blue")
                if partial
                else _status("pending_receipt", _("Pendiente Recibir"), "blue")
            )
        case "delivery":
            return (
                _status("partially_delivered", _("Entregado Parcialmente"), "blue")
                if partial
                else _status("pending_delivery", _("Pendiente Entregar"), "blue")
            )
        case "billing":
            return (
                _status("partially_billed", _("Facturado Parcialmente"), "blue")
                if partial
                else _status("pending_billing", _("Pendiente Facturar"), "blue")
            )
        case "payment":
            return (
                _status("partially_paid", _("Pagado Parcialmente"), "blue")
                if partial
                else _status("pending_payment", _("Pendiente Pagar"), "blue")
            )
        case _:
            label = _("Completado") if not progress.pending_qty else _("Abierto")
            return _status("completed" if not progress.pending_qty else "open", label, "blue")


def document_status_payload(document_type: str, document_or_id: Any) -> dict[str, str]:
    """Serializa el estado calculado para API JSON."""
    status = calculate_document_status(document_type, document_or_id)
    return {
        "code": status.code,
        "label": str(status.label),
        "full_label": str(status.full_label),
        "tone": status.tone,
        "badge_class": status.badge_class,
        "icon": status.icon,
    }
