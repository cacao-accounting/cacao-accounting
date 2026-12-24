# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Servicio core para Confirmación de Saldos de Clientes y Proveedores."""

import hashlib
import hmac
import json
import secrets
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select

from cacao_accounting.database import (
    database,
    BalanceConfirmation,
    BalanceConfirmationInvitation,
    SalesInvoice,
    PurchaseInvoice,
    PaymentEntry,
    PaymentReference,
    DocumentRelation,
    Entity,
    Party,
    CompanyParty,
    AuditTrail,
    ARAPLedgerEntry,
)
from cacao_accounting.document_flow.payment import _relation_active_at_cutoff, compute_outstanding_amount
from cacao_accounting.contabilidad.arap_allocation import list_open_items
from cacao_accounting.audit_trail_service import log_balance_confirmation_event


from cacao_accounting.i18n import _
from cacao_accounting.database.utc import utcnow

# Helper functions for calculations


def build_cancellation_map(doc_types: tuple[str, ...]) -> dict[tuple[str, str], date]:
    """Agrupa la fecha de anulación más temprana por (tipo, id) de documento.

    Reemplaza una consulta por documento (N+1) por una única consulta para el
    conjunto de tipos de documento de la confirmación.
    """
    rows = database.session.execute(
        select(AuditTrail.document_type, AuditTrail.document_id, AuditTrail.timestamp)
        .where(AuditTrail.action == "cancelled", AuditTrail.document_type.in_(doc_types))
        .order_by(AuditTrail.timestamp.asc())
    ).all()
    cancelled: dict[tuple[str, str], date] = {}
    for doc_type, doc_id, timestamp in rows:
        key = (doc_type, doc_id)
        if key not in cancelled and timestamp is not None:
            cancelled[key] = timestamp.date()
    return cancelled


def is_cancelled_before_cutoff(doc_type: str, doc_id: str, cutoff_date: date) -> bool:
    """Retorna verdadero si el documento fue cancelado antes o en la fecha de corte."""
    stmt = (
        select(AuditTrail.timestamp)
        .where(AuditTrail.document_type == doc_type, AuditTrail.document_id == doc_id, AuditTrail.action == "cancelled")
        .order_by(AuditTrail.timestamp.asc())
        .limit(1)
    )
    res = database.session.execute(stmt).scalar()
    if res:
        return res.date() <= cutoff_date
    return False


def _payment_cancelled_at_cutoff(
    payment: PaymentEntry,
    as_of_date: date,
    cancelled_map: dict[tuple[str, str], date] | None,
) -> bool:
    """Return whether a payment cancellation is effective at the cutoff."""
    if getattr(payment, "docstatus", 0) != 2:
        return False
    cancel_date = (cancelled_map or {}).get(("payment_entry", payment.id))
    if cancel_date is not None:
        return cancel_date <= as_of_date
    return is_cancelled_before_cutoff("payment_entry", payment.id, as_of_date)


def _reference_active_at_cutoff(reference: PaymentReference, as_of_date: date) -> bool:
    """Return whether a payment allocation relation was active at the cutoff."""
    relation = (
        database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.target_item_id == reference.id,
                DocumentRelation.target_type == "payment_entry",
            )
        )
        .scalars()
        .first()
    )
    if relation is None:
        return True
    if relation.status == "cancelled" and relation.cancelled_at:
        return relation.cancelled_at.date() > as_of_date
    if relation.status == "reverted" and relation.reversed_at:
        return relation.reversed_at.date() > as_of_date
    return True


def compute_payment_unallocated_amount_at_date(
    payment: PaymentEntry, as_of_date: date, cancelled_map: dict[tuple[str, str], date] | None = None
) -> Decimal:
    """Calcula el saldo no aplicado de un pago a la fecha de corte."""
    if _payment_cancelled_at_cutoff(payment, as_of_date, cancelled_map):
        return Decimal("0")
    if payment.posting_date > as_of_date:
        return Decimal("0")
    payment_total = Decimal(str(payment.paid_amount or payment.received_amount or 0))
    if payment_total <= 0:
        return Decimal("0")

    # El ledger documental es la fuente canónica cuando el pago ya fue
    # contabilizado. El cálculo legacy se conserva para datos anteriores al
    # subledger y para borradores que aún no tienen movimiento AR/AP.
    party_type = getattr(payment, "party_type", None)
    party_id = getattr(payment, "party_id", None)
    if party_type and party_id:
        canonical = next(
            (
                item
                for item in list_open_items(
                    company=payment.company,
                    party_type=party_type,
                    party_id=party_id,
                    as_of_date=as_of_date,
                )
                if item.document_type == "payment_entry" and item.document_id == str(payment.id)
            ),
            None,
        )
        if canonical is not None:
            return abs(
                ARAPLedgerEntry.document_balance(
                    "payment_entry",
                    str(payment.id),
                    as_of_date=as_of_date,
                    currency=getattr(payment, "currency", None),
                )
            )

    # Obtener todas las aplicaciones del pago realizadas antes o en la fecha de corte
    stmt = select(PaymentReference).where(
        PaymentReference.payment_id == payment.id,
        or_(PaymentReference.allocation_date <= as_of_date, PaymentReference.allocation_date.is_(None)),
    )
    references = database.session.execute(stmt).scalars().all()
    consumed = Decimal("0")
    for ref in references:
        if _reference_active_at_cutoff(ref, as_of_date):
            consumed += Decimal(str(ref.allocated_amount or 0))

    remaining = payment_total - consumed
    return remaining if remaining > 0 else Decimal("0")


def compute_applied_credit_document_amount(document: Any, as_of_date: date) -> Decimal:
    """Suma el monto de una nota de crédito/débito ya aplicado a facturas al corte.

    La aplicación de una nota vive en ``DocumentRelation`` y puede no generar
    una asignación en el ledger de la propia nota. Se consulta primero esa
    relación; el saldo canónico solo se usa como fallback para datos legacy.
    """
    raw_document_type = getattr(document, "document_type", None) or getattr(document, "__tablename__", "")
    document_type = str(raw_document_type or "")
    if document_type not in {"sales_credit_note", "sales_debit_note", "purchase_credit_note", "purchase_debit_note"}:
        return Decimal("0")
    document_id = getattr(document, "id", "")

    def _sum_applied(source_types: tuple[str, ...], invoice_model: Any) -> Decimal:
        query = (
            select(func.sum(DocumentRelation.amount))
            .join(
                invoice_model,
                (DocumentRelation.source_id == invoice_model.id) & DocumentRelation.source_type.in_(source_types),
            )
            .where(
                DocumentRelation.relation_type == "invoice_reversal",
                DocumentRelation.target_type == document_type,
                DocumentRelation.target_id == document_id,
                _relation_active_at_cutoff(as_of_date),
                invoice_model.docstatus == 1,
                invoice_model.posting_date <= as_of_date,
            )
        )
        return Decimal(str(database.session.execute(query).scalar() or 0))

    applied = _sum_applied(("sales_invoice",), SalesInvoice) + _sum_applied(("purchase_invoice",), PurchaseInvoice)
    if applied > 0:
        return applied

    currency = getattr(document, "transaction_currency", None) or getattr(document, "currency", None)
    canonical_rows = database.session.execute(
        select(ARAPLedgerEntry.id)
        .where(
            ARAPLedgerEntry.document_type == document_type,
            ARAPLedgerEntry.document_id == str(document_id),
            ARAPLedgerEntry.posting_date <= as_of_date,
        )
        .limit(1)
    ).scalar_one_or_none()
    if canonical_rows is None:
        return Decimal("0")
    balance = ARAPLedgerEntry.document_balance(
        document_type,
        str(document_id),
        as_of_date=as_of_date,
        currency=currency,
    )
    original = abs(Decimal(str(getattr(document, "grand_total", 0) or 0)))
    return max(Decimal("0"), original - abs(balance))


def _document_type_label(document: Any, default_label: str) -> str:
    """Return the display label for an invoice or return document."""
    labels = {
        "sales_credit_note": _("Nota de Crédito"),
        "purchase_credit_note": _("Nota de Crédito"),
        "sales_debit_note": _("Nota de Débito"),
        "purchase_debit_note": _("Nota de Débito"),
        "sales_return": _("Devolución"),
    }
    return labels.get(document.document_type, default_label)


def _invoice_is_credit(document: Any) -> bool:
    """Return whether an invoice is represented with a credit sign."""
    return bool(document.is_return or document.document_type in {"sales_credit_note", "sales_return", "purchase_credit_note"})


def _invoice_item(document: Any, default_label: str, outstanding: Decimal) -> dict[str, Any]:
    """Build one open invoice item after its balance has been calculated."""
    sign = Decimal("-1") if _invoice_is_credit(document) else Decimal("1")
    due_date = document.due_date.isoformat() if getattr(document, "due_date", None) else None
    return {
        "document_id": document.id,
        "document_type": _document_type_label(document, default_label),
        "document_no": document.document_no or document.id,
        "document_date": document.posting_date.isoformat() if document.posting_date else None,
        "due_date": due_date,
        "currency": document.transaction_currency or document.base_currency,
        "original_amount": str(sign * Decimal(str(document.grand_total or 0))),
        "outstanding_amount": str(sign * outstanding),
    }


def _credit_outstanding_at_cutoff(document: Any, cutoff_date: date) -> Decimal:
    """Saldo de una nota descontando aplicaciones que el ledger no refleja.

    El saldo canónico ya descuenta las asignaciones registradas en el ledger
    de la nota. Las relaciones ``invoice_reversal`` que no generaron esa
    asignación deben descontarse una sola vez para no presentar como abierta
    una nota ya aplicada (#1547).
    """
    outstanding = compute_outstanding_amount(document, as_of_date=cutoff_date)
    applied = compute_applied_credit_document_amount(document, cutoff_date)
    if applied <= 0:
        return outstanding
    original = abs(Decimal(str(getattr(document, "grand_total", 0) or 0)))
    represented_in_ledger = max(Decimal("0"), original - outstanding)
    unrepresented = max(Decimal("0"), applied - represented_in_ledger)
    return max(Decimal("0"), outstanding - unrepresented)


def _invoice_open_items(
    company_id: str,
    party_id: str,
    party_type: str,
    cutoff_date: date,
) -> list[dict[str, Any]]:
    """Build open invoice items for a customer or supplier at the cutoff."""
    model_class: Any = SalesInvoice if party_type == "customer" else PurchaseInvoice
    party_filter = (
        SalesInvoice.customer_id == party_id if party_type == "customer" else PurchaseInvoice.supplier_id == party_id
    )
    default_label = "Factura" if party_type == "customer" else "Factura de Compra"
    stmt = select(model_class).where(
        model_class.company == company_id,
        party_filter,
        model_class.posting_date <= cutoff_date,
        model_class.docstatus.in_((1, 2)),
    )
    items: list[dict[str, Any]] = []
    for document in database.session.execute(stmt).scalars().all():
        if document.docstatus == 2 and is_cancelled_before_cutoff(
            document.document_type or model_class.__tablename__, document.id, cutoff_date
        ):
            continue
        is_credit = _invoice_is_credit(document)
        if is_credit:
            outstanding = _credit_outstanding_at_cutoff(document, cutoff_date)
        else:
            outstanding = compute_outstanding_amount(document, as_of_date=cutoff_date)
        if outstanding <= 0:
            continue
        items.append(_invoice_item(document, default_label, outstanding))
    return items


def _payment_open_items(
    company_id: str,
    party_id: str,
    party_type: str,
    cutoff_date: date,
    cancelled_map: dict[tuple[str, str], date],
) -> list[dict[str, Any]]:
    """Build open payment items for a customer or supplier at the cutoff."""
    payment_type = "receive" if party_type == "customer" else "pay"
    stmt = select(PaymentEntry).where(
        PaymentEntry.company == company_id,
        PaymentEntry.party_type == party_type,
        PaymentEntry.party_id == party_id,
        PaymentEntry.payment_type == payment_type,
        PaymentEntry.posting_date <= cutoff_date,
        PaymentEntry.docstatus.in_((1, 2)),
    )
    items: list[dict[str, Any]] = []
    canonical_items = {
        (item.document_type, item.document_id)
        for item in list_open_items(company=company_id, party_type=party_type, party_id=party_id, as_of_date=cutoff_date)
    }
    for payment in database.session.execute(stmt).scalars().all():
        if _payment_cancelled_at_cutoff(payment, cutoff_date, cancelled_map):
            continue
        payment_key = ("payment_entry", str(payment.id))
        if payment_key in canonical_items:
            unapplied = abs(
                ARAPLedgerEntry.document_balance(
                    payment_key[0],
                    payment_key[1],
                    as_of_date=cutoff_date,
                    currency=getattr(payment, "currency", None),
                )
            )
        else:
            unapplied = compute_payment_unallocated_amount_at_date(payment, cutoff_date, cancelled_map)
        if unapplied == 0:
            continue
        original_amount = Decimal(str(payment.paid_amount or payment.received_amount or 0))
        items.append(
            {
                "document_id": payment.id,
                "document_type": "Anticipo / Pago no aplicado" if payment.is_advance else "Pago no aplicado",
                "document_no": payment.document_no or payment.id,
                "document_date": payment.posting_date.isoformat() if payment.posting_date else None,
                "due_date": None,
                "currency": payment.currency,
                "original_amount": str(-original_amount),
                "outstanding_amount": str(-unapplied),
            }
        )
    return items


def get_open_documents_at_cutoff(
    company_id: str,
    party_id: str,
    party_type: str,
    cutoff_date: date,
) -> list[dict[str, Any]]:
    """Obtiene y calcula todas las partidas abiertas a una fecha de corte determinada."""
    items: list[dict[str, Any]] = []
    cancelled_map = build_cancellation_map(("sales_invoice", "purchase_invoice", "payment_entry"))

    if party_type in ("customer", "supplier"):
        items.extend(_invoice_open_items(company_id, party_id, party_type, cutoff_date))
        items.extend(_payment_open_items(company_id, party_id, party_type, cutoff_date, cancelled_map))

    return items


def generate_invitation_credentials() -> tuple[str, str, str, str]:
    """Generate raw invitation credentials and their persisted hashes."""
    raw_token = secrets.token_urlsafe(32)
    raw_code = "".join(secrets.choice("0123456789") for _ in range(6))
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    code_hash = hashlib.sha256(raw_code.encode("utf-8")).hexdigest()
    return raw_token, raw_code, token_hash, code_hash


def prepare_invitation_token(invitation: Any) -> tuple[str, str]:
    """Generate credentials and store their hashes on an invitation."""
    raw_token, raw_code, token_hash, code_hash = generate_invitation_credentials()

    invitation.token_hash = token_hash
    invitation.verification_code_hash = code_hash

    # Almacenar temporalmente los códigos para el envío (no se guardan en la bd en texto plano)
    invitation._raw_token = raw_token
    invitation._raw_code = raw_code
    return raw_token, raw_code


def compute_snapshot_hash(snapshot_data: dict[str, Any]) -> str:
    """Calcula el hash SHA-256 de forma inmutable y ordenada."""
    serialized = json.dumps(snapshot_data, sort_keys=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def verify_snapshot_hash(confirmation: BalanceConfirmation) -> bool:
    """Valida que el snapshot almacenado conserve el hash inmutable original."""
    if not confirmation.snapshot_json or not confirmation.snapshot_hash:
        return False
    try:
        snapshot_data = json.loads(confirmation.snapshot_json)
    except (TypeError, ValueError):
        return False
    if not isinstance(snapshot_data, dict):
        return False
    return hmac.compare_digest(compute_snapshot_hash(snapshot_data), confirmation.snapshot_hash)


def _balance_confirmation_document_no(confirmation_id: str) -> str:
    """Deriva el número visible del ULID completo para evitar colisiones."""
    return f"CONF-{confirmation_id.upper()}"


def create_balance_confirmation(
    company_id: str,
    party_id: str,
    party_type: str,
    cutoff_date: date,
    emails: list[str],
    created_by_user_id: str | None,
    expiration_days: int = 15,
) -> BalanceConfirmation:
    """Crea una nueva confirmación de saldo con su respectivo snapshot inmutable."""
    company = database.session.execute(select(Entity).where(Entity.code == company_id)).scalar_one_or_none()
    party = database.session.get(Party, party_id)
    if not company or not party:
        raise ValueError(_("Compañía o tercero no válido."))

    if party_type not in ("customer", "supplier"):
        raise ValueError(_("Tipo de tercero no válido, debe ser customer o supplier."))

    party_classified_as = party.is_customer if party_type == "customer" else party.is_supplier
    if not party_classified_as:
        raise ValueError(_("El tercero no está clasificado para el tipo de confirmación solicitado."))

    company_party = database.session.execute(
        select(CompanyParty).where(
            CompanyParty.company == company_id,
            CompanyParty.party_id == party_id,
        )
    ).scalar_one_or_none()
    if not company_party or not company_party.is_active:
        raise ValueError(_("El tercero no está activo en la compañía seleccionada."))

    # Obtener partidas abiertas
    items = get_open_documents_at_cutoff(company_id, party_id, party_type, cutoff_date)

    # Calcular totales por moneda
    totals: dict[str, Decimal] = {}
    for item in items:
        currency = item["currency"]
        totals[currency] = totals.get(currency, Decimal("0")) + Decimal(item["outstanding_amount"])

    snapshot_data = {
        "company_id": company.code,
        "company_name": company.company_name,
        "party_id": party.id,
        "party_name": party.name,
        "party_type": party_type,
        "cutoff_date": cutoff_date.isoformat(),
        "items": items,
        "totals": {currency: str(total) for currency, total in totals.items()},
        "emails": [email.strip().lower() for email in emails],
    }

    snapshot_json = json.dumps(snapshot_data, ensure_ascii=False)
    snapshot_hash = compute_snapshot_hash(snapshot_data)

    expires_at = utcnow() + timedelta(days=expiration_days)

    confirmation = BalanceConfirmation(
        company=company_id,
        party_type=party_type,
        party_id=party_id,
        cutoff_date=cutoff_date,
        status="draft",
        created_by=created_by_user_id,
        expires_at=expires_at,
        snapshot_json=snapshot_json,
        snapshot_hash=snapshot_hash,
    )
    database.session.add(confirmation)
    database.session.flush()

    # Generar document_no único: el ID completo evita la colisión del prefijo
    # temporal de los ULID generados consecutivamente (#1703).
    creation_ids = database.session.info.setdefault("icfr_balance_confirmation_creation_ids", set())
    creation_ids.add(str(confirmation.id))
    confirmation.document_no = _balance_confirmation_document_no(confirmation.id)

    # Log audit event
    log_balance_confirmation_event(
        confirmation,
        "balance_confirmation_created",
        after=snapshot_data,
        comment="Creado borrador de solicitud de confirmación de saldos.",
    )

    # Generar invitaciones para cada correo electrónico
    for email in emails:
        invitation = BalanceConfirmationInvitation(
            balance_confirmation_id=confirmation.id,
            email=email.strip().lower(),
            token_hash="",
            verification_code_hash="",
            status="pending",
            expires_at=expires_at,
        )
        prepare_invitation_token(invitation)
        database.session.add(invitation)

    return confirmation
