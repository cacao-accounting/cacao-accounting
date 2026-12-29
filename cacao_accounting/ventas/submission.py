# SPDX-License-Identifier: Apache-2.0
"""Reglas compartidas de validación y confirmación de borradores operativos."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.contabilidad.posting import submit_document
from cacao_accounting.database import (
    DeliveryNote,
    DeliveryNoteItem,
    SalesInvoice,
    SalesInvoiceItem,
    SalesOrder,
    SalesOrderItem,
    SalesRequest,
    SalesRequestItem,
    database,
)
from cacao_accounting.document_flow import refresh_source_caches_for_target, validate_submit_prerequisites
from cacao_accounting.document_flow.validation import validate_sales_invoice_document_type
from cacao_accounting.i18n import _
from cacao_accounting.ventas.services import (
    _create_delivery_note_from_invoice,
    _item_by_code,
    _persist_sales_reversal_relation,
    _release_reservation_for_delivery_note,
    _validate_and_reserve_stock_for_sales_order,
    _validate_credit_limit_and_overdue,
    _validate_delivery_customer_source,
    _validate_delivery_note_submit_source,
    _validate_delivery_quantities_against_so,
    _validate_invoice_prices_against_source,
    _validate_sales_invoice_line_amounts,
    _validate_sales_invoice_quantities,
    _validate_sales_items_eligible,
    _validate_sales_order_requirement,
    _validate_sales_order_source_capacities,
    _validate_sales_reversal_submission,
    _validate_sales_source_link,
    sales_invoice_pending_delivery_lines,
    sales_invoice_stock_warning_messages,
    validate_sales_invoice_stock_policy,
)


def validate_sales_request_submission(registro: SalesRequest):
    """Valida el borrador antes de solicitar revisión o confirmar."""
    items = database.session.execute(database.select(SalesRequestItem).filter_by(sales_request_id=registro.id)).scalars().all()
    validate_submit_prerequisites(registro, items=items, require_party=False, require_rate_positive=True)


def apply_sales_request_submission(registro: SalesRequest, record_submission):
    """Aplica la transición validada dentro de la transacción del llamador."""
    registro.docstatus = 1
    record_submission(registro)


def validate_sales_order_submission(registro: SalesOrder):
    """Valida el borrador antes de solicitar revisión o confirmar."""
    items = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=registro.id)).scalars().all()
    for item in items:
        item_obj = _item_by_code(item.item_code)
        if not item_obj or not item_obj.is_active or not item_obj.is_sale_item:
            raise ValueError(_("El item %(item)s no está habilitado para venta.") % {"item": item.item_code})
    validate_submit_prerequisites(
        registro, items=items, require_party=True, require_rate_positive=True, require_amount_nonzero=True
    )
    if registro.sales_quotation_id:
        _validate_sales_source_link(registro, "sales_quotation", registro.sales_quotation_id, items)
    _validate_sales_order_source_capacities(registro, items)
    if not getattr(registro, "is_return", False):
        _validate_credit_limit_and_overdue(
            registro.company, registro.customer_id, registro.grand_total or Decimal("0"), current_document=registro
        )


def apply_sales_order_submission(registro: SalesOrder, record_submission):
    """Aplica la transición validada dentro de la transacción del llamador."""
    # Atomic transaction: stock reservation must succeed or entire submission rolls back
    with database.session.begin_nested():
        registro = _validate_and_reserve_stock_for_sales_order(registro)
        registro.docstatus = 1
        record_submission(registro)


def validate_delivery_note_submission(registro: DeliveryNote):
    """Valida el borrador antes de solicitar revisión o confirmar."""
    note_id = registro.id
    items = database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=registro.id)).scalars().all()
    _validate_sales_items_eligible(registro, items)
    _validate_delivery_customer_source(registro, registro.customer_id)
    validate_submit_prerequisites(
        registro,
        items=items,
        require_party=True,
        require_warehouse=True,
        require_rate_positive=True,
        require_amount_nonzero=True,
    )
    _validate_delivery_note_submit_source(registro, items)
    _validate_sales_invoice_line_amounts(registro, items)
    _validate_delivery_quantities_against_so(note_id)
    from cacao_accounting.inventario.service import validate_batch_serial_draft

    validate_batch_serial_draft(items)


def apply_delivery_note_submission(registro: DeliveryNote, record_submission):
    """Aplica la transición validada dentro de la transacción del llamador."""
    submit_document(registro)  # type: ignore[misc]
    refresh_source_caches_for_target("delivery_note", registro.id)
    _release_reservation_for_delivery_note(registro)
    record_submission(registro)


def validate_sales_invoice_submission(registro: SalesInvoice, defer_delivery: bool):
    """Valida el borrador antes de solicitar revisión o confirmar."""
    invoice_id = registro.id
    validate_sales_invoice_document_type(registro.document_type)
    items = database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=registro.id)).scalars().all()
    _validate_sales_items_eligible(registro, items)
    registro.defer_delivery = defer_delivery
    validate_submit_prerequisites(
        registro,
        items=items,
        require_party=True,
        require_warehouse=bool(registro.update_inventory) and registro.document_type != "sales_debit_note",
        require_rate_positive=True,
        require_amount_nonzero=True,
    )
    if not getattr(registro, "is_return", False):
        _validate_credit_limit_and_overdue(
            registro.company, registro.customer_id, registro.grand_total or Decimal("0"), current_document=registro
        )
    _validate_sales_order_requirement(registro, items)
    _validate_sales_invoice_quantities(invoice_id)
    _validate_sales_invoice_line_amounts(registro, items)
    warnings = _validate_invoice_prices_against_source(registro)
    if registro.document_type in ("sales_credit_note", "sales_return", "sales_debit_note") and registro.reversal_of:
        _validate_sales_reversal_submission(registro, lock_source=True)
    from cacao_accounting.inventario.service import validate_batch_serial_draft

    validate_batch_serial_draft(items)
    stock_warnings = sales_invoice_stock_warning_messages(registro, items)
    validate_sales_invoice_stock_policy(registro, items)
    return warnings, stock_warnings


def apply_sales_invoice_submission(registro: SalesInvoice, record_submission, notify):
    """Aplica la transición validada dentro de la transacción del llamador."""
    submit_document(registro)  # type: ignore[misc]
    _persist_sales_reversal_relation(registro)
    refresh_source_caches_for_target(registro.document_type or "sales_invoice", registro.id)
    _complete_invoice_delivery(registro, notify)
    record_submission(registro)


def _complete_invoice_delivery(registro: SalesInvoice, notify) -> None:
    """Completa la entrega automática o deja constancia de la pendiente."""
    if not registro.update_inventory or registro.is_return or registro.document_type == "sales_debit_note":
        return
    if not sales_invoice_pending_delivery_lines(registro):
        return
    if registro.defer_delivery:
        notify(
            _("Pendiente de entrega: la factura se contabilizó y puede generar la Nota de Entrega desde el detalle."),
            "warning",
        )
        return
    dn = _create_delivery_note_from_invoice(registro)
    if dn is not None:
        notify(
            _("Se ha creado y aprobado la Nota de Entrega %(document)s asociada a esta factura.")
            % {"document": dn.document_no or dn.id},
            "info",
        )
