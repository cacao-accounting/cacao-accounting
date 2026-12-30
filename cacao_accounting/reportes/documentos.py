# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Proyecciones controladas de documentos para drill-down de solo lectura."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from cacao_accounting.database import (
    BankAccount,
    PaymentEntry,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    SalesInvoice,
    SalesInvoiceItem,
    database,
)
from cacao_accounting.document_flow.payment import compute_payment_unallocated_amount
from cacao_accounting.i18n import _

_DOCUMENTS = {
    "sales_invoice": (SalesInvoice, SalesInvoiceItem, "sales_invoice_id", "customer_id"),
    "purchase_invoice": (PurchaseInvoice, PurchaseInvoiceItem, "purchase_invoice_id", "supplier_id"),
    "payment_entry": (PaymentEntry, None, None, "party_id"),
}


def _decimal(value: Any) -> str:
    return str(Decimal(str(value or 0)))


def _nullable_decimal(value: Any) -> str | None:
    """Serialize an optional amount without treating a missing value as zero."""
    return None if value is None else _decimal(value)


def _payment_bank_currency(payment: PaymentEntry, account_id: str | None) -> str | None:
    """Read a linked bank-account currency only inside the payment company."""
    if not account_id:
        return None
    return database.session.execute(
        database.select(BankAccount.currency).where(
            BankAccount.id == account_id,
            BankAccount.company == payment.company,
        )
    ).scalar_one_or_none()


def _status(docstatus: int | None) -> str:
    return {0: "draft", 1: "submitted", 2: "cancelled"}.get(docstatus or 0, "unknown")


def _resolve(document_type: str, document_id: str, company: str) -> tuple[Any, Any, str | None, str] | None:
    definition = _DOCUMENTS.get(document_type)
    if definition is None:
        raise ValueError(_("Tipo de documento no permitido: %(document_type)s") % {"document_type": document_type})
    model, line_model, foreign_key, party_field = definition
    document = database.session.get(model, document_id)
    if document is None or document.company != company:
        return None
    return document, line_model, foreign_key, party_field


def _payment_amounts(payment: PaymentEntry) -> dict[str, Any]:
    """Return payment amounts with their source, functional, and open-balance meaning."""
    payment_type = str(payment.payment_type or "").lower()
    paid = Decimal(str(payment.paid_amount or 0))
    received = Decimal(str(payment.received_amount or 0))
    result: dict[str, Any] = {
        "paid_amount": _decimal(payment.paid_amount),
        "received_amount": _decimal(payment.received_amount),
        "base_paid_amount": _nullable_decimal(payment.base_paid_amount),
        "base_received_amount": _nullable_decimal(payment.base_received_amount),
        "base_currency": payment.base_currency,
        "exchange_rate": _nullable_decimal(payment.exchange_rate),
    }
    if payment_type == "internal_transfer":
        result.update(
            {
                "grand_total": None,
                "outstanding_amount": None,
                "unallocated_amount": None,
                "applied_amount": None,
                "source_amount": _decimal(payment.paid_amount),
                "source_currency": _payment_bank_currency(payment, payment.bank_account_id) or payment.currency,
                "target_amount": _decimal(payment.received_amount),
                "target_currency": _payment_bank_currency(payment, payment.target_bank_account_id),
            }
        )
        return result

    is_receipt = payment_type in {"receive", "credit_note"}
    amount = received if is_receipt else paid
    base_amount = payment.base_received_amount if is_receipt else payment.base_paid_amount
    unallocated = compute_payment_unallocated_amount(payment)
    applied = max(Decimal("0"), amount - unallocated) if payment.docstatus == 1 else Decimal("0")
    result.update(
        {
            "grand_total": _decimal(amount),
            "outstanding_amount": _decimal(unallocated),
            "unallocated_amount": _decimal(unallocated),
            "applied_amount": _decimal(applied),
            "base_amount": _nullable_decimal(base_amount),
        }
    )
    return result


def get_document_details(company: str, document_type: str, document_id: str) -> dict[str, Any] | None:
    """Return a controlled read-only document projection."""
    resolved = _resolve(document_type, document_id, company)
    if resolved is None:
        return None
    document, _line_model, _foreign_key, party_field = resolved
    details = {
        "id": document.id,
        "document_type": document_type,
        "company_id": document.company,
        "document_no": document.document_no,
        "posting_date": document.posting_date,
        "document_date": document.document_date,
        "status": _status(document.docstatus),
        "docstatus": document.docstatus,
        "party_id": getattr(document, party_field, None),
        "currency": getattr(document, "currency", None) or getattr(document, "transaction_currency", None),
        "transaction_currency": getattr(document, "transaction_currency", None) or getattr(document, "currency", None),
        "base_currency": getattr(document, "base_currency", None),
        "payment_type": getattr(document, "payment_type", None),
        "is_reversal": bool(getattr(document, "is_reversal", False)),
    }
    if isinstance(document, PaymentEntry):
        details.update(_payment_amounts(document))
    else:
        details.update(
            {
                "grand_total": _decimal(getattr(document, "grand_total", None)),
                "outstanding_amount": _decimal(getattr(document, "outstanding_amount", None)),
                "base_grand_total": _nullable_decimal(getattr(document, "base_grand_total", None)),
                "base_outstanding_amount": _base_outstanding_amount(document),
                "exchange_rate": _nullable_decimal(getattr(document, "exchange_rate", None)),
            }
        )
    return details


def get_document_lines(company: str, document_type: str, document_id: str) -> list[dict[str, Any]] | None:
    """Return controlled line projections for a document."""
    resolved = _resolve(document_type, document_id, company)
    if resolved is None:
        return None
    _document, line_model, foreign_key, _party_field = resolved
    if line_model is None or foreign_key is None:
        return []
    line_query = database.select(line_model).where(getattr(line_model, foreign_key) == document_id)
    if hasattr(line_model, "is_superseded"):
        line_query = line_query.where(line_model.is_superseded.is_(False))
    rows = database.session.execute(line_query.order_by(line_model.id)).scalars()
    transaction_currency = getattr(_document, "transaction_currency", None)
    base_currency = getattr(_document, "base_currency", None)
    return [
        {
            "id": row.id,
            "item_code": getattr(row, "item_code", None),
            "item_name": getattr(row, "item_name", None),
            "qty": _decimal(getattr(row, "qty", None)),
            "uom": getattr(row, "uom", None),
            "rate": _decimal(getattr(row, "rate", None)),
            "amount": _decimal(getattr(row, "amount", None)),
            "currency": transaction_currency,
            "base_amount": _nullable_decimal(getattr(row, "base_amount", None)),
            "base_currency": base_currency,
        }
        for row in rows
    ]


def _base_outstanding_amount(document: Any) -> str | None:
    """Convert the stored transaction-currency outstanding amount by its persisted rate."""
    base_currency = getattr(document, "base_currency", None)
    exchange_rate = getattr(document, "exchange_rate", None)
    outstanding = getattr(document, "outstanding_amount", None)
    if not base_currency or exchange_rate is None or outstanding is None:
        return None
    rate = Decimal(str(exchange_rate))
    if rate <= 0:
        return None
    return _decimal(Decimal(str(outstanding)) * rate)


def get_document_status(company: str, document_type: str, document_id: str) -> dict[str, Any] | None:
    """Return the controlled status projection for a document."""
    details = get_document_details(company, document_type, document_id)
    if details is None:
        return None
    return {
        "id": details["id"],
        "document_type": details["document_type"],
        "company_id": details["company_id"],
        "document_no": details["document_no"],
        "status": details["status"],
        "docstatus": details["docstatus"],
        "posting_date": details["posting_date"],
        "is_reversal": details["is_reversal"],
    }
