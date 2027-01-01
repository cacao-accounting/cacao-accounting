# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Currency provenance for read-only document-relation amounts."""

from __future__ import annotations

from collections.abc import Sequence

from cacao_accounting.database import (
    DeliveryNote,
    DocumentRelation,
    PaymentEntry,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseQuotation,
    PurchaseReceipt,
    PurchaseRequest,
    SalesInvoice,
    SalesOrder,
    SalesQuotation,
    SalesRequest,
    SupplierQuotation,
    database,
)


def relation_currency_map(rows: Sequence[DocumentRelation], company_id: str) -> dict[tuple[str, str], str | None]:
    """Resolve currencies for relation documents in bounded queries per type."""
    models = {
        "purchase_order": (PurchaseOrder, PurchaseOrder.transaction_currency),
        "purchase_receipt": (PurchaseReceipt, PurchaseReceipt.transaction_currency),
        "sales_order": (SalesOrder, SalesOrder.transaction_currency),
        "delivery_note": (DeliveryNote, DeliveryNote.transaction_currency),
        "purchase_request": (PurchaseRequest, PurchaseRequest.transaction_currency),
        "sales_request": (SalesRequest, SalesRequest.transaction_currency),
        "sales_quotation": (SalesQuotation, SalesQuotation.transaction_currency),
        "supplier_quotation": (SupplierQuotation, SupplierQuotation.transaction_currency),
        "purchase_quotation": (PurchaseQuotation, PurchaseQuotation.transaction_currency),
        "sales_debit_note": (SalesInvoice, SalesInvoice.transaction_currency),
        "sales_return": (SalesInvoice, SalesInvoice.transaction_currency),
        "purchase_debit_note": (PurchaseInvoice, PurchaseInvoice.transaction_currency),
        "sales_invoice": (SalesInvoice, SalesInvoice.transaction_currency),
        "sales_credit_note": (SalesInvoice, SalesInvoice.transaction_currency),
        "purchase_invoice": (PurchaseInvoice, PurchaseInvoice.transaction_currency),
        "purchase_credit_note": (PurchaseInvoice, PurchaseInvoice.transaction_currency),
        "payment_entry": (PaymentEntry, PaymentEntry.currency),
    }
    ids_by_type: dict[str, set[str]] = {}
    for row in rows:
        for document_type, document_id in (
            (row.source_type, row.source_id),
            (row.target_type, row.target_id),
        ):
            if document_type in models:
                ids_by_type.setdefault(document_type, set()).add(str(document_id))
    currencies: dict[tuple[str, str], str | None] = {}
    for document_type, document_ids in ids_by_type.items():
        model, currency_field = models[document_type]
        records = database.session.execute(
            database.select(model.id, currency_field).where(model.id.in_(document_ids), model.company == company_id)
        ).all()
        for document_id, currency in records:
            currencies[(document_type, str(document_id))] = str(currency) if currency else None
    return currencies


def relation_amount_currencies(
    row: DocumentRelation,
    currency_map: dict[tuple[str, str], str | None],
    *,
    can_read_amount: bool,
) -> dict[str, str | None]:
    """Expose a currency only when both visible relation sides agree."""
    if not can_read_amount:
        return {
            "source_currency": None,
            "target_currency": None,
            "amount_currency": None,
            "amount_currency_status": "redacted",
        }
    source_currency = currency_map.get((row.source_type, str(row.source_id)))
    target_currency = currency_map.get((row.target_type, str(row.target_id)))
    if source_currency and source_currency == target_currency:
        amount_currency = str(source_currency)
        status = "resolved"
    elif source_currency and target_currency:
        amount_currency = None
        status = "ambiguous"
    else:
        amount_currency = None
        status = "unresolved"
    return {
        "source_currency": str(source_currency) if source_currency else None,
        "target_currency": str(target_currency) if target_currency else None,
        "amount_currency": amount_currency,
        "amount_currency_status": status,
    }
