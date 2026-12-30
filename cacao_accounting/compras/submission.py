# SPDX-License-Identifier: Apache-2.0
"""Reglas compartidas de validación y confirmación de borradores operativos."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.compras.purchase_reconciliation_service import ensure_physical_return_is_approved
from cacao_accounting.compras.services import (
    _lock_receipt_purchase_orders,
    _persist_purchase_reversal_relation,
    _validate_duplicate_supplier_invoice,
    _validate_invoice_quantities_against_receipt,
    _validate_invoice_requires_supplier_link,
    _validate_purchase_order_source_capacity,
    _validate_purchase_reversal_of,
    _validate_receipt_quantities_against_po,
    _validate_supplier_invoice_flags,
    _validated_purchase_supplier,
    check_budget_control,
)
from cacao_accounting.contabilidad.posting import submit_document
from cacao_accounting.database import (
    Item,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseRequest,
    PurchaseRequestItem,
    database,
)
from cacao_accounting.document_flow import validate_submit_prerequisites
from cacao_accounting.i18n import _


def validate_purchase_request_submission(registro: PurchaseRequest):
    """Valida el borrador antes de solicitar revisión o confirmar."""
    items = (
        database.session.execute(database.select(PurchaseRequestItem).filter_by(purchase_request_id=registro.id))
        .scalars()
        .all()
    )
    validate_submit_prerequisites(registro, items=items, require_party=False, require_rate_positive=False)
    check_budget_control(
        company=registro.company,
        posting_date=registro.posting_date,
        supplier_id=None,
        document_id=registro.id,
        document_type="purchase_request",
        items=items,
    )


def apply_purchase_request_submission(registro: PurchaseRequest, record_submission):
    """Aplica la transición validada dentro de la transacción del llamador."""
    registro.docstatus = 1
    record_submission(registro)


def validate_purchase_order_submission(registro: PurchaseOrder):
    """Valida el borrador antes de solicitar revisión o confirmar."""
    items = (
        database.session.execute(database.select(PurchaseOrderItem).filter_by(purchase_order_id=registro.id)).scalars().all()
    )
    for item in items:
        item_obj = database.session.execute(database.select(Item).filter_by(code=item.item_code)).scalar_one_or_none()
        if not item_obj or not item_obj.is_active or not item_obj.is_purchase_item:
            raise ValueError(_("El item %(item)s no está habilitado para compra.") % {"item": item.item_code})
    _validated_purchase_supplier(registro.supplier_id, registro.company)
    validate_submit_prerequisites(registro, items=items, require_party=True, require_rate_positive=True)
    _validate_purchase_order_source_capacity(registro.id)
    check_budget_control(
        company=registro.company,
        posting_date=registro.posting_date,
        supplier_id=registro.supplier_id,
        document_id=registro.id,
        document_type="purchase_order",
        items=items,
    )


def apply_purchase_order_submission(registro: PurchaseOrder, record_submission):
    """Aplica la transición validada dentro de la transacción del llamador."""
    registro.docstatus = 1
    record_submission(registro)


def validate_purchase_receipt_submission(registro: PurchaseReceipt):
    """Valida el borrador antes de solicitar revisión o confirmar."""
    receipt_id = registro.id
    items = (
        database.session.execute(
            database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=registro.id, is_superseded=False)
        )
        .scalars()
        .all()
    )
    _lock_receipt_purchase_orders(receipt_id, registro.purchase_order_id, registro.is_return)
    validate_submit_prerequisites(registro, items=items, require_party=True, require_rate_positive=True)
    from cacao_accounting.inventario.service import validate_batch_serial_draft

    validate_batch_serial_draft(items)
    if not registro.is_return:
        _validate_receipt_quantities_against_po(receipt_id)
    check_budget_control(
        company=registro.company,
        posting_date=registro.posting_date,
        supplier_id=registro.supplier_id,
        document_id=registro.id,
        document_type="purchase_receipt",
        items=items,
    )


def apply_purchase_receipt_submission(registro: PurchaseReceipt, record_submission):
    """Aplica la transición validada dentro de la transacción del llamador."""
    submit_document(registro)  # type: ignore[misc]
    record_submission(registro)


def validate_purchase_invoice_submission(registro: PurchaseInvoice):
    """Valida el borrador antes de solicitar revisión o confirmar."""
    invoice_id = registro.id
    _validated_purchase_supplier(registro.supplier_id, registro.company)
    # #2421: el guard de la devolución física debe tomar su lock antes de
    # las validaciones genéricas del enlace documental; así una
    # cancelación concurrente se observa con el rechazo canónico.
    ensure_physical_return_is_approved(registro)
    items = (
        database.session.execute(
            database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=registro.id, is_superseded=False)
        )
        .scalars()
        .all()
    )
    validate_submit_prerequisites(registro, items=items, require_party=True, require_rate_positive=True)
    _validate_invoice_quantities_against_receipt(invoice_id)
    _validate_invoice_requires_supplier_link(invoice_id)
    _validate_supplier_invoice_flags(
        getattr(registro, "supplier_id", None),
        getattr(registro, "company", None),
        getattr(registro, "purchase_order_id", None),
        getattr(registro, "purchase_receipt_id", None),
        getattr(registro, "document_type", None),
        import_landed_cost_id=getattr(registro, "import_landed_cost_id", None),
    )
    _validate_duplicate_supplier_invoice(
        getattr(registro, "supplier_id", None),
        getattr(registro, "supplier_invoice_no", None),
        exclude_id=registro.id,
    )
    if registro.document_type in {"purchase_credit_note", "purchase_debit_note"}:
        _validate_purchase_reversal_of(
            registro.reversal_of or "",
            registro.supplier_id,
            registro.company,
            note_amount=Decimal(str(registro.grand_total or "0")),
            document_type=registro.document_type,
            posting_date=registro.posting_date,
            lock_source=True,
            transaction_currency=registro.transaction_currency,
            order_id=registro.purchase_order_id,
            receipt_id=registro.purchase_receipt_id,
        )


def apply_purchase_invoice_submission(registro: PurchaseInvoice, record_submission):
    """Aplica la transición validada dentro de la transacción del llamador."""
    submit_document(registro)  # type: ignore[misc]
    _persist_purchase_reversal_relation(registro)
    record_submission(registro)
