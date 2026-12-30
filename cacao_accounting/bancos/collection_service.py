# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio público de creación y posteo de cobros independiente de HTTP.

El servicio reutiliza las validaciones, numeración, relaciones documentales,
auditoría y posting de Bancos, pero no depende de ``request``, sesión, CSRF,
``flash``, renderizado ni redirecciones. No confirma ni revierte la sesión:
el llamador conserva el control transaccional para poder crear la factura, el
cobro y sus asientos en una sola transacción.

Idempotencia y concurrencia:
- ``idempotency_key`` opcional se reserva atómicamente en ``CacaoConfig`` con
  una huella SHA-256 del payload normalizado y del actor/compañía. Un reintento
  con la misma clave y huella devuelve el pago ya creado; una huella distinta
  produce ``CollectionConflictError``.
- Las referencias a facturas se bloquean con ``SELECT ... FOR UPDATE`` en
  PostgreSQL y se serializan por escritura en SQLite; la numeración mantiene
  sus bloqueos canónicos.
- Si el llamador revierte la transacción, el pago, las referencias, el asiento
  GL, el subledger AR/AP y la reserva de idempotencia se revierten juntos.

Errores:
- ``PermissionError`` (``CollectionAuthorizationError``) para identidad,
  permiso de canal o alcance de compañía insuficientes.
- ``ValueError`` (``CollectionError``) para validaciones de negocio, incluida
  la factura inexistente, cerrada, ajena, sin saldo o moneda incompatible.
- ``CollectionConflictError`` (subclase de ``ValueError``) para conflictos de
  aplicación documental o de idempotencia.
El servicio no hace rollback por sí mismo; el llamador debe revertir la
transacción ante cualquier excepción.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.audit_trail_service import log_create, log_submit
from cacao_accounting.bancos import services as bank_services
from cacao_accounting.bancos.services import (
    _build_payment_from_payload,
    _payment_identifier_context,
    _payment_type_to_entity_type,
    _payment_withholding_total,
    _resolve_payment_numbering,
    _save_payment_references,
    _validate_payment_gl_accounts,
    _validate_payment_reference_totals,
    _warn_duplicate_payment,
)
from cacao_accounting.config_values import get_or_create_config_value, set_config_value
from cacao_accounting.database import BankAccount, Entity, PaymentEntry, SalesInvoice, User, database
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.document_flow.payment import (
    compute_payment_unallocated_amount,
    mark_payment_as_advance_if_unallocated,
)
from cacao_accounting.fiscal_persistence_service import persist_document_fiscal_snapshot
from cacao_accounting.i18n import _
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.auth.permisos import Permisos


class CollectionError(ValueError):
    """Error de validación de negocio al crear o aplicar un cobro."""


class CollectionConflictError(CollectionError):
    """Conflicto de idempotencia o de aplicación documental."""


class CollectionAuthorizationError(PermissionError):
    """El actor no tiene autorización para el canal o compañía del cobro."""


def _load_actor(actor_id: str | None, actor_name: str | None = None) -> tuple[User, str]:
    """Resuelve una identidad activa desde el usuario persistido."""
    if not actor_id:
        raise CollectionAuthorizationError(_("No se encuentra autorizado para ejecutar esta acción."))
    user = database.session.get(User, str(actor_id))
    if user is None or user.active is not True:
        raise CollectionAuthorizationError(_("No se encuentra autorizado para ejecutar esta acción."))
    name = str(actor_name or getattr(user, "name", "") or getattr(user, "user", "") or user.id).strip()
    if not name:
        name = str(user.id)
    return user, name


def _module_permissions(module_name: str, actor_id: str) -> Permisos | None:
    """Carga permisos del módulo si existe y está habilitado."""
    module_id = obtener_id_modulo_por_nombre(module_name)
    if module_id is None:
        return None
    return Permisos(modulo=module_id, usuario=str(actor_id))


def _authorize_collection(
    company: str,
    actor: User,
    *,
    authorization: str,
    post: bool,
) -> None:
    """Autoriza el canal explícito sin conceder roles generales."""
    entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
    if entity is None or not bool(entity.enabled):
        raise CollectionAuthorizationError(_("No se encuentra autorizado para ejecutar esta acción."))
    if authorization == "pos":
        pos_permissions = _module_permissions("pos", str(actor.id))
        sales_permissions = _module_permissions("sales", str(actor.id))
        if pos_permissions is None or sales_permissions is None:
            raise CollectionAuthorizationError(_("No se encuentra autorizado para ejecutar esta acción."))
        if not pos_permissions.autorizado or not getattr(pos_permissions, "crear", False):
            raise CollectionAuthorizationError(_("No se encuentra autorizado para ejecutar esta acción."))
        if not sales_permissions.tiene_acceso_compania(company):
            raise CollectionAuthorizationError(_("No se encuentra autorizado para ejecutar esta acción."))
        return
    if authorization != "cash":
        raise CollectionError(_("El canal de autorización del cobro no es válido."))
    cash_permissions = _module_permissions("cash", str(actor.id))
    if cash_permissions is None:
        raise CollectionAuthorizationError(_("No se encuentra autorizado para ejecutar esta acción."))
    if not getattr(cash_permissions, "crear", False) or not cash_permissions.tiene_acceso_compania(company):
        raise CollectionAuthorizationError(_("No se encuentra autorizado para ejecutar esta acción."))
    if post and not getattr(cash_permissions, "autorizar", False):
        raise CollectionAuthorizationError(_("No se encuentra autorizado para ejecutar esta acción."))


def _payload_fingerprint(
    payload: Mapping[str, Any],
    *,
    post: bool,
    destination_account_id: str | None = None,
    mode_of_payment_code: str | None = None,
) -> str:
    """Huella estable del contenido normalizado y las opciones explícitas del cobro."""
    canonical = json.dumps(
        {
            "payload": payload,
            "post": bool(post),
            "destination_account_id": destination_account_id,
            "mode_of_payment_code": mode_of_payment_code,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _reserve_idempotency(
    *,
    company: str,
    actor_id: str,
    idempotency_key: str | None,
    fingerprint: str,
) -> tuple[str | None, PaymentEntry | None]:
    """Reserva o recupera la operación idempotente en la transacción actual."""
    if idempotency_key is None:
        return None, None
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise CollectionError(_("La clave de idempotencia debe contener entre 1 y 128 caracteres."))
    digest = hashlib.sha256(f"{actor_id}\0{company}\0{idempotency_key.strip()}".encode()).hexdigest()[:35]
    config_key = f"bank_coll_idem_{digest}"
    stored = get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")
    if stored.startswith("created|"):
        parts = stored.split("|", 2)
        if len(parts) != 3 or parts[2] != fingerprint:
            raise CollectionConflictError(_("La clave de idempotencia ya se usó con datos distintos."))
        payment = database.session.get(PaymentEntry, parts[1])
        if payment is None or str(payment.company) != company:
            raise CollectionConflictError(_("El cobro asociado a la clave de idempotencia ya no existe."))
        return config_key, payment
    if stored.startswith("pending|"):
        if stored.split("|", 1)[1] != fingerprint:
            raise CollectionConflictError(_("La clave de idempotencia ya se usó con datos distintos."))
        # La reserva pertenece a esta misma transacción; las transacciones
        # concurrentes esperan el índice único y releen el estado confirmado.
        return config_key, None
    raise CollectionError(_("La reserva de idempotencia del cobro es inválida."))


def _finalize_payment(
    payment: PaymentEntry,
    payload: Mapping[str, Any],
    amount: Decimal,
    *,
    actor_id: str,
) -> None:
    """Persist references, fiscal snapshot and creation audit without commit."""
    from cacao_accounting.bancos.external_reference_service import record_initial_payment_external_reference

    record_initial_payment_external_reference(
        payment=payment,
        external_reference=str(payload.get("external_reference") or ""),
        actor_id=actor_id,
    )
    ref_totals = _save_payment_references(
        payment,
        list(payload.get("lines") or []),
        allow_order_references=bool(payload.get("advance_mode")),
    )
    payment.unallocated_amount = compute_payment_unallocated_amount(payment)
    mark_payment_as_advance_if_unallocated(payment, payment.unallocated_amount)
    persist_document_fiscal_snapshot(
        company=str(payment.company or ""),
        document_type="payment_entry",
        document_id=payment.id,
        currency=payment.currency,
        tax_lines=payload.get("tax_lines"),
        tax_summary=payload.get("tax_summary"),
        server_subtotal=ref_totals["payment_amount"],
        document=payment,
    )
    _validate_payment_reference_totals(amount, ref_totals, _payment_withholding_total(payment.id))
    _warn_duplicate_payment(payment)
    log_create(payment)


def _override_destination_account(payment: PaymentEntry, account_id: str | None) -> None:
    """Aplicar una cuenta contable explícita de destino/puente validada."""
    if not account_id:
        return
    from cacao_accounting.database import Accounts

    account = database.session.get(Accounts, str(account_id))
    if (
        account is None
        or str(account.entity or "") != str(payment.company or "")
        or not account.active
        or not account.enabled
        or account.group
    ):
        raise CollectionError(_("La cuenta contable de destino no es válida para la compañía."))
    if payment.payment_type == "pay":
        payment.paid_from_account_id = str(account.id)
    elif payment.payment_type == "receive":
        payment.paid_to_account_id = str(account.id)


def create_payment(
    payload: Mapping[str, Any],
    *,
    actor_id: str,
    actor_name: str | None = None,
    authorization: str = "cash",
    post: bool = False,
    idempotency_key: str | None = None,
    destination_account_id: str | None = None,
    mode_of_payment_code: str | None = None,
) -> PaymentEntry:
    """Crea un pago de Bancos sin confirmar la transacción del llamador.

    ``authorization="cash"`` exige permisos de Tesorería; ``authorization="pos"``
    permite la autorización POS explícita (módulo ``pos`` con creación y acceso
    a la compañía en Ventas) sin conceder roles generales de Bancos. Con
    ``post=True`` el pago se contabiliza mediante ``submit_document`` dentro de
    la misma transacción. ``destination_account_id`` permite una cuenta
    contable explícita validada (por ejemplo el puente de tarjetas del POS) y
    ``mode_of_payment_code`` conserva el código de medio POS en el documento.
    """
    from werkzeug.exceptions import HTTPException

    from cacao_accounting.bancos.services import _validate_payment_payload_structure

    if not isinstance(payload, Mapping):
        raise CollectionError(_("La estructura del pago no es válida."))
    data = _validate_payment_payload_structure(dict(payload))
    company = str(data.get("company") or "").strip()
    if not company:
        raise CollectionError(_("La compañía es obligatoria."))
    actor, resolved_actor_name = _load_actor(actor_id, actor_name)
    _authorize_collection(company, actor, authorization=authorization, post=post)
    fingerprint = _payload_fingerprint(
        data,
        post=post,
        destination_account_id=str(destination_account_id or "").strip() or None,
        mode_of_payment_code=str(mode_of_payment_code or "").strip() or None,
    )
    config_key, existing = _reserve_idempotency(
        company=company,
        actor_id=str(actor.id),
        idempotency_key=idempotency_key,
        fingerprint=fingerprint,
    )
    if existing is not None:
        return existing
    with audit_actor(str(actor.id), resolved_actor_name):
        try:
            payment, amount, mode_of_payment = _build_payment_from_payload(data)
            payment.payment_type = payment.payment_type or data.get("payment_type") or "pay"
            _override_destination_account(payment, destination_account_id)
            if mode_of_payment_code:
                code = str(mode_of_payment_code).strip()
                if not code or len(code) > 50:
                    raise CollectionError(_("El medio de pago seleccionado no es válido."))
                payment.mode_of_payment = code
            entity_type = _payment_type_to_entity_type(payment.payment_type)
            naming_series_id, external_counter_id = _resolve_payment_numbering(data, payment, mode_of_payment)
            bank_services.assign_document_identifier(
                document=payment,
                entity_type=entity_type,
                posting_date_raw=data.get("posting_date"),
                naming_series_id=naming_series_id,
                external_counter_id=external_counter_id,
                external_number=None,
                external_context=_payment_identifier_context(payment, mode_of_payment),
            )
            _finalize_payment(payment, data, amount, actor_id=str(actor.id))
            if post:
                submit_payment(
                    payment,
                    actor_id=str(actor.id),
                    actor_name=resolved_actor_name,
                    authorization=authorization,
                )
        except HTTPException as exc:
            if getattr(exc, "code", None) == 409:
                raise CollectionConflictError(str(exc.description or exc)) from exc
            raise
        if config_key is not None:
            set_config_value(config_key, f"created|{payment.id}|{fingerprint}")
    return payment


def submit_payment(
    payment: PaymentEntry,
    *,
    actor_id: str,
    actor_name: str | None = None,
    authorization: str = "cash",
) -> PaymentEntry:
    """Aprueba y contabiliza un pago existente sin confirmar la transacción.

    En ``authorization="pos"`` el permiso POS explícito autoriza el posting del
    cobro sin exigir permisos generales de aprobación en Bancos. El llamador
    sigue siendo responsable del commit o rollback.
    """
    actor, resolved_actor_name = _load_actor(actor_id, actor_name)
    company = str(payment.company or "")
    _authorize_collection(company, actor, authorization=authorization, post=True)
    if payment.docstatus != 0:
        raise CollectionError(_("Solo se puede aprobar un pago en borrador."))
    _validate_payment_gl_accounts(
        company=company,
        payment_type=str(payment.payment_type or ""),
        bank_account_id=payment.bank_account_id,
        target_bank_account_id=payment.target_bank_account_id,
        paid_from_account_id=payment.paid_from_account_id,
        paid_to_account_id=payment.paid_to_account_id,
    )
    from cacao_accounting.contabilidad.posting_service import submit_document

    with audit_actor(str(actor.id), resolved_actor_name):
        if authorization == "pos":
            with approved_execution(payment, str(actor.id)):
                submit_document(payment)
        else:
            submit_document(payment)
        log_submit(payment)
    return payment


def _decimal_amount(amount: Any) -> Decimal:
    """Convierte el importe del cobro a Decimal positivo finito."""
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise CollectionError(_("El monto del pago es inválido.")) from exc
    if not value.is_finite() or value <= 0:
        raise CollectionError(_("El monto del pago debe ser mayor que cero."))
    return value


def _collection_mode(bank_account: BankAccount, mode_of_payment: str | None) -> str:
    """Resuelve el modo de pago sin inferir cuentas GL desde el POS."""
    kind = (getattr(bank_account, "account_kind", None) or "bank").strip().lower()
    if mode_of_payment is None or not str(mode_of_payment).strip():
        return "cash" if kind == "cash" else "transfer"
    mode = str(mode_of_payment).strip().lower()
    if mode not in {"cash", "check", "transfer"}:
        raise CollectionError(_("La forma de pago no es válida."))
    return mode


def _load_collection_invoice(company: str, invoice_id: str) -> SalesInvoice:
    """Cargar y validar la factura de venta a cobrar."""
    invoice = database.session.execute(
        database.select(SalesInvoice).filter_by(id=invoice_id.strip()).with_for_update()
    ).scalar_one_or_none()
    if invoice is None:
        raise CollectionError(_("La factura a cobrar no existe."))
    if str(invoice.company or "") != company:
        raise CollectionError(_("La factura a cobrar no pertenece a la compañía del cobro."))
    if invoice.docstatus != 1:
        raise CollectionError(_("El documento referenciado debe estar aprobado."))
    document_type = str(getattr(invoice, "document_type", "") or "sales_invoice").strip().lower()
    if document_type != "sales_invoice":
        raise CollectionError(_("El documento referenciado no es una factura de venta."))
    if not invoice.customer_id:
        raise CollectionError(_("La factura a cobrar no tiene cliente."))
    return invoice


def _load_collection_account(company: str, bank_account_id: str) -> BankAccount:
    """Cargar y validar la cuenta Banco/Efectivo activa de la compañía."""
    bank_account = database.session.execute(
        database.select(BankAccount).where(BankAccount.id == bank_account_id.strip()).with_for_update()
    ).scalar_one_or_none()
    if bank_account is None:
        raise CollectionError(_("La cuenta seleccionada no existe."))
    if str(bank_account.company or "") != company:
        raise CollectionError(_("La cuenta seleccionada no pertenece a la misma compañía del pago."))
    if not bank_account.is_active:
        raise CollectionError(_("La cuenta seleccionada está inactiva."))
    return bank_account


def _validate_collection_currency(currency: str | None) -> str:
    """Validar que la moneda del cobro exista y está activa."""
    from cacao_accounting.database import Currency

    code = str(currency or "").strip()
    if not code:
        raise CollectionError(_("La moneda seleccionada no existe o está inactiva."))
    exists = database.session.execute(database.select(Currency.id).filter_by(code=code, active=True)).scalar_one_or_none()
    if exists is None:
        raise CollectionError(_("La moneda seleccionada no existe o está inactiva."))
    return code


def _collection_payload(
    *,
    company: str,
    invoice: SalesInvoice,
    bank_account: BankAccount,
    currency: str,
    amount: Decimal,
    allocated: Decimal,
    posting_date: date | str | None,
    mode_of_payment: str | None,
    reference_no: str | None,
    reference: str | None,
    external_reference: str | None,
    remarks: str | None,
) -> dict[str, Any]:
    """Construir el payload compatible con la creación estándar de Bancos."""
    posting_date_raw = posting_date
    if posting_date_raw is None:
        posting_date_raw = invoice.posting_date
    elif isinstance(posting_date_raw, date):
        posting_date_raw = posting_date_raw.isoformat()
    else:
        posting_date_raw = str(posting_date_raw)
    return {
        "payment_type": "receive",
        "company": company,
        "bank_account_id": str(bank_account.id),
        "posting_date": posting_date_raw,
        "paid_amount": str(amount),
        "currency": currency,
        "party_type": "customer",
        "party_id": str(invoice.customer_id),
        "mode_of_payment": _collection_mode(bank_account, mode_of_payment),
        "reference_no": reference_no if reference_no is not None else reference,
        "external_reference": external_reference,
        "remarks": remarks,
        "lines": [
            {
                "reference_type": "sales_invoice",
                "flow_source_type": "sales_invoice",
                "reference_id": str(invoice.id),
                "allocated_amount": str(allocated),
            }
        ],
    }


@dataclass(frozen=True)
class CollectionRequest:
    """Entrada completa de un cobro: identidad, instrumento y referencias."""

    company: str
    actor_id: str
    bank_account_id: str
    invoice_id: str
    currency: str
    amount: Decimal | str | int
    allocated_amount: Decimal | str | int | None = None
    posting_date: date | str | None = None
    reference_no: str | None = None
    reference: str | None = None
    external_reference: str | None = None
    mode_of_payment: str | None = None
    mode_of_payment_code: str | None = None
    destination_account_id: str | None = None
    remarks: str | None = None
    actor_name: str | None = None
    authorization: str = "cash"
    idempotency_key: str | None = None


def create_customer_collection(request: CollectionRequest) -> PaymentEntry:
    """Crear y contabilizar un cobro de factura sobre una cuenta Banco/Efectivo.

    ``CollectionRequest`` agrupa compañía, actor, cuenta, factura, moneda e
    importes, junto con las referencias y opciones de posteo. Acepta una
    ``BankAccount`` activa de la compañía y valida su identidad, tipo, moneda y
    cuenta GL mediante el mismo contrato de Bancos. La factura debe existir,
    estar contabilizada y corresponder al cliente. No confirma la transacción:
    la factura, el cobro, la referencia, el asiento y el subledger quedan en la
    transacción del llamador.
    """
    company = request.company
    actor_id = request.actor_id
    bank_account_id = request.bank_account_id
    invoice_id = request.invoice_id
    currency = request.currency
    amount = request.amount
    allocated_amount = request.allocated_amount
    posting_date = request.posting_date
    reference_no = request.reference_no
    reference = request.reference
    external_reference = request.external_reference
    mode_of_payment = request.mode_of_payment
    mode_of_payment_code = request.mode_of_payment_code
    destination_account_id = request.destination_account_id
    remarks = request.remarks
    actor_name = request.actor_name
    authorization = request.authorization
    idempotency_key = request.idempotency_key
    if not isinstance(invoice_id, str) or not invoice_id.strip():
        raise CollectionError(_("Debe indicar la factura a cobrar."))
    if not isinstance(bank_account_id, str) or not bank_account_id.strip():
        raise CollectionError(_("La cuenta es obligatoria."))
    actor, resolved_actor_name = _load_actor(actor_id, actor_name)
    _authorize_collection(company, actor, authorization=authorization, post=True)
    invoice = _load_collection_invoice(company, invoice_id)
    bank_account = _load_collection_account(company, bank_account_id)
    currency_code = _validate_collection_currency(currency)
    amount_value = _decimal_amount(amount)
    allocated_value = amount_value if allocated_amount is None else _decimal_amount(allocated_amount)
    if allocated_value > amount_value:
        raise CollectionError(_("El monto aplicado no puede ser mayor al monto total del pago."))
    payload = _collection_payload(
        company=company,
        invoice=invoice,
        bank_account=bank_account,
        currency=currency_code,
        amount=amount_value,
        allocated=allocated_value,
        posting_date=posting_date,
        mode_of_payment=mode_of_payment,
        reference_no=reference_no,
        reference=reference,
        external_reference=external_reference,
        remarks=remarks,
    )
    return create_payment(
        payload,
        actor_id=str(actor.id),
        actor_name=resolved_actor_name,
        authorization=authorization,
        post=True,
        idempotency_key=idempotency_key,
        destination_account_id=destination_account_id,
        mode_of_payment_code=mode_of_payment_code,
    )
