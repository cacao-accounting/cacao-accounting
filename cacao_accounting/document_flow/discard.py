# SPDX-License-Identifier: Apache-2.0
"""Descarte auditable de borradores operativos sin cancelar movimientos registrados."""

from typing import Any

from flask_login import current_user
from werkzeug.exceptions import Forbidden

from cacao_accounting.audit_trail_service import log_discard
from cacao_accounting.database import ApprovalRequest, DocumentRelation, database
from cacao_accounting.database.utc import utcnow
from cacao_accounting.decorators import exige_acceso_compania
from cacao_accounting.document_flow.registry import get_document_type
from cacao_accounting.document_flow.repository import document_matches_type
from cacao_accounting.document_flow.service import lock_document_flow_document
from cacao_accounting.i18n import _
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.modulos import validar_modulo_activo

KINDS = frozenset(
    "purchase_order purchase_request purchase_quotation supplier_quotation purchase_receipt purchase_invoice "
    "purchase_credit_note purchase_debit_note sales_order sales_request sales_quotation delivery_note "
    "sales_invoice sales_credit_note sales_debit_note sales_return stock_entry".split()
)


def can_discard(kind: str, company: str) -> bool:
    """Comprueba el permiso de anular en la compañía y el módulo del documento."""
    if kind not in KINDS or not company:
        return False
    module = get_document_type(kind).permission_module
    if not module or not validar_modulo_activo(module):
        return False
    try:
        exige_acceso_compania(module, company, "anular")
    except Forbidden:
        return False
    return True


def _check_links(company: str, identifier: str) -> None:
    """No modificar solicitudes de aprobación ni relaciones activas por efecto lateral."""
    approval = database.select(ApprovalRequest.id).filter_by(company_id=company, document_id=identifier)
    relations = (
        database.select(DocumentRelation.id)
        .filter_by(company=company, status="active")
        .where((DocumentRelation.source_id == identifier) | (DocumentRelation.target_id == identifier))
    )
    if database.session.scalar(approval.limit(1)) or database.session.scalar(relations.limit(1)):
        raise ValueError(_("El borrador tiene vínculos o solicitudes de aprobación. Revise el flujo antes de descartarlo."))


def discard_draft(kind: str, company: str, identifier: str, version: int, reason: str) -> dict[str, Any]:
    """Descarta solo la versión revisada. El llamador controla la transacción."""
    if not can_discard(kind, company):
        raise PermissionError(_("No tiene permiso para descartar este borrador."))
    if not 1 <= len(reason.strip()) <= 250 or type(version) is not int or version < 1:
        raise ValueError(_("Indique la versión y un motivo de hasta 250 caracteres."))
    model = get_document_type(kind).header_model
    lock_document_flow_document(kind, identifier)
    document = database.session.execute(
        database.select(model)
        .filter_by(id=identifier, company=company, docstatus=0, version=version)
        .execution_options(populate_existing=True)
        .with_for_update()
    ).scalar_one_or_none()
    if document is None or not document_matches_type(kind, document):
        raise ValueError(_("El borrador ya no está disponible en la versión revisada."))
    _check_links(company, identifier)
    actor = str(current_user.id)
    document.docstatus = 2
    document.cancelled_at = utcnow()
    document.cancelled_by = actor
    document.cancel_reason = reason.strip()
    with audit_actor(actor, str(current_user.name or actor)):
        log_discard(document)
        database.session.flush()
    return dict(company_id=company, document_id=identifier, document_no=document.document_no, kind=kind, docstatus=2)
