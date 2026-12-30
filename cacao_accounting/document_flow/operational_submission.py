# SPDX-License-Identifier: Apache-2.0
"""Confirmación delegada de borradores operativos con la política vigente."""

from collections.abc import Callable
from typing import Any

from flask_login import current_user

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.approval_policy import mcp_autoapproval_eligibility
from cacao_accounting.audit_trail_service import log_submit, mcp_autoapproval_scope, mcp_operation_scope
from cacao_accounting.database import User, database
from cacao_accounting.decorators import exige_acceso_compania
from cacao_accounting.document_flow.registry import get_document_type
from cacao_accounting.document_flow.repository import document_matches_type
from cacao_accounting.document_flow.service import lock_document_flow_document
from cacao_accounting.i18n import _
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.modulos import validar_modulo_activo

SUBMISSION_MODULES = {
    "purchase_request": "purchases",
    "purchase_order": "purchases",
    "purchase_invoice": "purchases",
    "sales_request": "sales",
    "sales_order": "sales",
    "sales_invoice": "sales",
    "purchase_receipt": "inventory",
    "delivery_note": "inventory",
    "stock_entry": "inventory",
}


def _authorize(company: str, module: str, recheck: Callable[[], None]) -> None:
    """Relee el actor incluso si la sesión ya tenía una identidad cargada."""
    recheck()
    actor = database.session.get(User, current_user.id, populate_existing=True)
    if not validar_modulo_activo(module) or not mcp_autoapproval_eligibility(actor, company):
        raise PermissionError(_("La confirmación delegada no está autorizada."))
    exige_acceso_compania(module, company, "autorizar")


def _locked_draft(kind: str, identifier: str, company: str) -> Any:
    """Serializa el envío y respeta el orden de bloqueos de la orden de compra."""
    lock_document_flow_document(kind, identifier)
    if kind == "purchase_order":
        from cacao_accounting.compras.services import (
            purchase_order_has_closed_source_request,
            purchase_order_source_request_ids,
        )

        sources = purchase_order_source_request_ids(identifier)
        for source in sources:
            lock_document_flow_document("purchase_request", source)
        if sources and purchase_order_has_closed_source_request(identifier):
            raise ValueError(_("La solicitud de compra está cerrada."))
    model = get_document_type(kind).header_model
    doc = database.session.get(model, identifier, populate_existing=True, with_for_update=True)
    if not doc or doc.company != company or not document_matches_type(kind, doc):
        raise LookupError(_("Documento no disponible."))
    if doc.docstatus != 0 or getattr(doc, "is_return", False) or getattr(doc, "is_monetary_adjustment", False):
        raise ValueError(_("Se requiere un borrador operativo ordinario."))
    if kind == "stock_entry" and doc.purpose not in {"material_receipt", "material_issue", "material_transfer"}:
        raise ValueError(_("Movimiento de inventario no autorizado."))
    if ApprovalEngine._pending_request(doc, lock=True):
        raise ValueError(_("El documento tiene una solicitud pendiente."))
    return doc


def _record_confirmation(doc: Any) -> None:
    """Marca únicamente el evento de confirmación efectiva."""
    if doc.docstatus != 1:
        raise ValueError(_("No se confirmó el documento."))
    with mcp_autoapproval_scope():
        log_submit(doc)


def submit_operational_draft(kind: str, identifier: str, company: str, *, recheck: Callable[[], None]) -> dict[str, Any]:
    """Valida y confirma sin commit; el consumidor confirma junto con su clave de reintento."""
    from cacao_accounting.compras import submission as purchases
    from cacao_accounting.inventario import submission as inventory
    from cacao_accounting.ventas import submission as sales

    module = SUBMISSION_MODULES.get(kind)
    if not module or not current_user.is_authenticated:
        raise PermissionError(_("Operación no autorizada."))
    _authorize(company, module, recheck)
    doc = _locked_draft(kind, identifier, company)
    owner = {"purchases": purchases, "sales": sales, "inventory": inventory}[module]
    if kind == "purchase_receipt":
        owner = purchases
    elif kind == "delivery_note":
        owner = sales
    validate = getattr(owner, f"validate_{kind}_submission")
    apply_submission = getattr(owner, f"apply_{kind}_submission")
    messages: list[str] = []
    with audit_actor(str(current_user.id), str(current_user.name)), mcp_operation_scope():
        if kind == "sales_invoice":
            for group in validate(doc, bool(doc.defer_delivery)):
                messages.extend(map(str, group))
        else:
            validate(doc)
        _authorize(company, module, recheck)
        if kind == "sales_invoice":
            apply_submission(doc, _record_confirmation, lambda message, category: messages.append(str(message)))
        else:
            apply_submission(doc, _record_confirmation)
        database.session.flush()
    return {"record_type": kind, "id": identifier, "company_id": company, "docstatus": 1, "warnings": messages}
