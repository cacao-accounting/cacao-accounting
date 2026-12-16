"""MCP boundary for creating source-linked operational drafts."""

from __future__ import annotations

import json
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Any

from flask import abort
from flask_login import current_user

from cacao_accounting.audit_trail_service import log_task_event
from cacao_accounting.config_values import get_or_create_config_value, set_config_value
from cacao_accounting.database import database
from cacao_accounting.document_flow.registry import DOCUMENT_TYPES, get_document_type, normalize_doctype
from cacao_accounting.document_flow.service import DocumentFlowError, create_target_document
from cacao_accounting.decorators import exige_acceso_compania
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.i18n import _

_PURCHASE_TARGETS = frozenset(
    {"purchase_quotation", "supplier_quotation", "purchase_order", "purchase_credit_note", "purchase_debit_note"}
)
_SALES_TARGETS = frozenset({"sales_quotation", "sales_order", "sales_credit_note", "sales_debit_note", "sales_return"})


def create_flow_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create a source-linked S2P or O2C draft through Cacao's flow service.

    This boundary deliberately excludes payments, journal entries, and direct
    inventory adjustments. Source types and line capacities remain validated
    by the central document-flow service.
    """
    try:
        return _create_flow_draft_via_mcp(payload, idempotency_key=idempotency_key)
    except Exception:
        database.session.rollback()
        raise


def _create_flow_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Authorize, fingerprint, create and audit one linked draft atomically."""
    user_id, company, target_type, safe_payload = _prepare_flow_request(payload, idempotency_key)
    fingerprint = _payload_fingerprint(safe_payload)
    key_digest = sha256(f"{user_id}\0{company}\0{idempotency_key}".encode()).hexdigest()[:40]
    reservation = _reserve_flow_draft(key_digest, fingerprint)
    if reservation.startswith("created|"):
        return _existing_flow_draft(reservation, fingerprint, target_type)
    if reservation != f"pending|{fingerprint}":
        raise ValueError(_("La clave de idempotencia ya se usó con datos distintos."))
    return _create_and_audit_flow_draft(user_id, target_type, safe_payload, key_digest, fingerprint)


def _prepare_flow_request(payload: Mapping[str, Any], idempotency_key: str) -> tuple[str, str, str, dict[str, Any]]:
    """Validate identity, module permissions, source lines and target payload."""
    if not isinstance(payload, Mapping):
        raise ValueError(_("Los datos del borrador deben ser un objeto."))
    user_id = str(getattr(current_user, "id", "") or "")
    if not user_id or not getattr(current_user, "is_authenticated", False):
        abort(403)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError(_("La clave de idempotencia debe contener entre 1 y 128 caracteres."))

    company = _required_mcp_text(payload.get("company_id"), "company_id", 10)
    target_type = normalize_doctype(str(payload.get("target_document_type") or ""))
    module = _target_module(target_type)
    allowed_fields = {
        "company_id",
        "target_document_type",
        "posting_date",
        "remarks",
        "supplier_id",
        "customer_id",
        "transaction_currency",
        "lines",
    }
    if set(payload) - allowed_fields:
        raise ValueError(_("El payload contiene campos no permitidos para el borrador MCP."))
    lines = _normalize_source_lines(payload.get("lines"))
    _validate_source_modules(lines, module, company)
    _validate_target_policy(target_type)
    exige_acceso_compania(module, company, "crear")
    safe_payload = _build_safe_payload(payload, company, target_type, lines)
    return user_id, company, target_type, safe_payload


def _validate_target_policy(target_type: str) -> None:
    """Apply target-specific controls before creating the linked draft."""
    if target_type != "purchase_order":
        return
    from cacao_accounting.compras.purchase_sourcing_service import get_purchase_sourcing_config

    if get_purchase_sourcing_config().require_comparison:
        raise ValueError(_("La política de Compras exige completar el comparativo antes de crear la orden."))


def _build_safe_payload(
    payload: Mapping[str, Any], company: str, target_type: str, lines: list[dict[str, Any]]
) -> dict[str, Any]:
    """Copy only supported fields into the central flow-service payload."""
    safe_payload: dict[str, Any] = {
        "company": company,
        "target_document_type": target_type,
        "posting_date": _required_mcp_text(payload.get("posting_date"), "posting_date", 10),
        "lines": lines,
    }
    optional_fields = (("remarks", 1000), ("supplier_id", 26), ("customer_id", 26))
    for field, maximum in optional_fields:
        value = payload.get(field)
        if value not in (None, ""):
            safe_payload[field] = _required_mcp_text(value, field, maximum)
    currency = payload.get("transaction_currency")
    if currency not in (None, ""):
        safe_payload["transaction_currency"] = _required_mcp_text(currency, "transaction_currency", 3)
    return safe_payload


def _payload_fingerprint(payload: Mapping[str, Any]) -> str:
    """Return a stable digest of normalized operation arguments."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return sha256(encoded).hexdigest()


def _reserve_flow_draft(key_digest: str, fingerprint: str) -> str:
    """Atomically reserve the idempotency key for the normalized operation."""
    config_key = f"mcp_flow_{key_digest}"
    return get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")


def _create_and_audit_flow_draft(
    user_id: str, target_type: str, payload: dict[str, Any], key_digest: str, fingerprint: str
) -> dict[str, Any]:
    """Create through Cacao, log the MCP channel and commit one transaction."""
    config_key = f"mcp_flow_{key_digest}"
    actor_name = str(getattr(current_user, "name", None) or user_id)
    with audit_actor(user_id, actor_name):
        result = create_target_document(payload, commit=False)
        document_id = str(result["target_id"])
        document = database.session.get(get_document_type(target_type).header_model, document_id)
        if document is None:
            raise DocumentFlowError(_("Cacao no devolvió el documento destino creado."))
        document.created_by = user_id
        document.modified_by = user_id
        event_comment = (
            f"source=mcp; operation=create_linked_draft; target_type={target_type}; idempotency_sha256={key_digest}"
        )
        log_task_event(document, "commented", event_comment)
        set_config_value(config_key, f"created|{document_id}|{fingerprint}")
        database.session.commit()
    return _flow_draft_result(result, document)


def _target_module(target_type: str) -> str:
    """Return the allowed business module for a linked-draft target."""
    if target_type in _PURCHASE_TARGETS:
        return "purchases"
    if target_type in _SALES_TARGETS:
        return "sales"
    raise ValueError(_("El tipo de documento destino no está habilitado para MCP."))


def _validate_source_modules(lines: list[Any], target_module: str, company: str) -> None:
    """Require every source line to belong to the target company and domain."""
    for line in lines:
        if not isinstance(line, Mapping):
            raise ValueError(_("Cada línea fuente debe ser un objeto."))
        source_type = normalize_doctype(str(line.get("source_document_type") or line.get("source_type") or ""))
        if source_type not in DOCUMENT_TYPES:
            raise ValueError(_("El tipo de documento fuente no está habilitado para MCP."))
        source = get_document_type(source_type)
        source_module = source.permission_module or source.module
        if source_module not in {target_module, "inventory"}:
            raise ValueError(_("La línea fuente no pertenece al dominio operativo del documento destino."))
        exige_acceso_compania(source_module, company, "consultar")


def _normalize_source_lines(value: Any) -> list[dict[str, Any]]:
    """Validate and copy the deliberately small MCP source-line contract."""
    if not isinstance(value, list) or not value or len(value) > 500:
        raise ValueError(_("El documento debe tener entre 1 y 500 líneas fuente."))
    normalized = []
    allowed_fields = {"source_document_type", "source_document_id", "source_item_id", "qty"}
    for line in value:
        if not isinstance(line, Mapping) or set(line) - allowed_fields:
            raise ValueError(_("Cada línea fuente debe usar el esquema permitido."))
        source_type = _required_mcp_text(line.get("source_document_type"), "source_document_type", 40)
        source_id = _required_mcp_text(line.get("source_document_id"), "source_document_id", 26)
        source_item_id = _required_mcp_text(line.get("source_item_id"), "source_item_id", 26)
        try:
            quantity = Decimal(str(line.get("qty")))
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ValueError(_("La cantidad de la línea debe ser numérica.")) from error
        if not quantity.is_finite() or quantity <= 0:
            raise ValueError(_("La cantidad de la línea debe ser mayor que cero."))
        normalized.append(
            {
                "source_document_type": normalize_doctype(source_type),
                "source_document_id": source_id,
                "source_row_id": source_item_id,
                "qty": str(quantity),
            }
        )
    return normalized


def _required_mcp_text(value: Any, field: str, maximum: int) -> str:
    """Return one bounded non-empty text value for the core MCP boundary."""
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ValueError(
            _("El campo %(field)s es obligatorio y tiene un límite de %(maximum)s caracteres.")
            % {"field": field, "maximum": maximum}
        )
    return value.strip()


def _existing_flow_draft(reservation: str, fingerprint: str, target_type: str) -> dict[str, Any]:
    """Return a prior linked draft only when its payload fingerprint matches."""
    parts = reservation.split("|", 2)
    if len(parts) != 3 or parts[2] != fingerprint:
        raise ValueError(_("La clave de idempotencia ya se usó con datos distintos."))
    document = database.session.get(get_document_type(target_type).header_model, parts[1])
    if document is None:
        raise ValueError(_("El borrador asociado a la clave de idempotencia ya no existe."))
    return _flow_draft_result(
        {"target_type": target_type, "target_id": document.id, "document_no": document.document_no, "lines": []},
        document,
    )


def _flow_draft_result(result: dict[str, Any], document: Any) -> dict[str, Any]:
    """Return a stable JSON-safe summary for a source-linked draft."""
    return {
        "id": str(document.id),
        "document_no": getattr(document, "document_no", None),
        "company_id": str(getattr(document, "company", "") or ""),
        "document_type": result["target_type"],
        "docstatus": int(getattr(document, "docstatus", 0) or 0),
        "status": "draft" if int(getattr(document, "docstatus", 0) or 0) == 0 else str(getattr(document, "status", "")),
        "source_lines": result.get("lines", []),
    }
