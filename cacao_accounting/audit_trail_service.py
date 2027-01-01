# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio centralizado y reusable de bitácora de auditoría (append-only)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Iterator, cast

from flask import has_request_context, request
from flask_login import current_user
from sqlalchemy import func

from cacao_accounting.database import AuditTrail, database

from cacao_accounting.i18n import _

DRAFT_DISCARD = "draft_discard"

ALLOWED_ACTIONS = {
    "created",
    "updated",
    "submitted",
    "approved",
    "cancelled",
    "rejected",
    "reversed",
    "reversal_draft_created",
    "imported",
    "reconciled",
    "partially_reconciled",
    "closed",
    "reopened",
    "commented",
    "uploaded",
    "downloaded",
    "deleted",
    "download_attempted",
    "delete_attempted",
    "update_attempted",
    "cleanup_failed",
    "cleanup_resolved",
    "task_created",
    "task_completed",
    "task_cancelled",
    "task_status_changed",
    "approval_requested",
    "approval_review_link_prepared",
    "cancellation_requested",
    "balance_confirmation_created",
    "balance_confirmation_sent",
    "balance_confirmation_resent",
    "balance_confirmation_viewed",
    "balance_confirmation_verified",
    "balance_confirmation_confirmed",
    "balance_confirmation_disputed",
    "balance_confirmation_cancelled",
    "balance_confirmation_expired",
    "email_sent",
    "login_failed",
    "login_unlocked",
}


class AuditTrailServiceError(ValueError):
    """Error de validación para bitácora de auditoría."""


_MCP_CHANNEL: ContextVar[tuple[bool, bool]] = ContextVar("audit_mcp_channel", default=(False, False))


def current_mcp_flags() -> tuple[bool, bool]:
    """Devuelve los indicadores confiables ``(transacción_mcp, autoaprobación)``.

    Se derivan únicamente del contexto de ejecución que fija el boundary MCP
    mediante los gestores de alcance; nunca del contenido enviado por el
    cliente. Fuera de un alcance MCP (petición web o aprobación humana de un
    borrador originado en MCP) el resultado es ``(False, False)``. La
    combinación ``(False, True)`` es imposible: una autoaprobación efectiva
    implica siempre una transacción MCP.
    """
    transaction, autoapprove = _MCP_CHANNEL.get()
    if autoapprove and not transaction:
        return True, True
    return bool(transaction), bool(autoapprove)


@contextmanager
def mcp_operation_scope() -> Iterator[None]:
    """Marca como transacción MCP un alta, edición, borrador o solicitud de revisión."""
    token = _MCP_CHANNEL.set((True, False))
    try:
        yield
    finally:
        _MCP_CHANNEL.reset(token)


@contextmanager
def mcp_autoapproval_scope() -> Iterator[None]:
    """Marca una aprobación automática efectivamente ejecutada por MCP (True, True).

    Debe rodear únicamente el evento de aprobación confirmado. Si la operación
    falla o hace rollback, la fila de auditoría de aprobación no se confirma y
    no queda evidencia de aprobación exitosa; el alcance se restaura incluso
    ante excepciones.
    """
    token = _MCP_CHANNEL.set((True, True))
    try:
        yield
    finally:
        _MCP_CHANNEL.reset(token)


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return str(value)


def _snapshot_model(document: Any, exclude_fields: set[str] | None = None) -> dict[str, Any]:
    exclude_fields = exclude_fields or set()
    table = getattr(document, "__table__", None)
    if table is None:
        return {}
    return {
        str(column.name): getattr(document, column.name) for column in table.columns if str(column.name) not in exclude_fields
    }


def _normalize_document(document: Any, exclude_fields: set[str] | None = None) -> dict[str, Any]:
    if is_dataclass(document):
        raw = asdict(cast(Any, document))
    elif isinstance(document, Mapping):
        raw = dict(document)
    elif hasattr(document, "__table__"):
        raw = _snapshot_model(document, exclude_fields=exclude_fields)
    else:
        raw = {}
    return raw


def _current_actor() -> tuple[str | None, str | None]:
    try:
        if current_user and current_user.is_authenticated:
            actor_id = str(current_user.id)
            actor_name = (getattr(current_user, "name", "") or "").strip() or str(
                getattr(current_user, "user", "") or actor_id
            )
            return actor_id, actor_name
    except (AttributeError, TypeError):
        return None, None
    return None, None


def _snake_case(name: str) -> str:
    """Convert a CamelCase class name to the snake_case document type."""
    stepped = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", stepped).lower()


def _document_type_aliases(document_type: str) -> set[str]:
    """Return canonical and legacy aliases for a document type lookup."""
    value = str(document_type or "").strip()
    if not value:
        return {value}
    snake = _snake_case(value)
    pascal = "".join(part.capitalize() for part in snake.split("_"))
    return {value, snake, pascal}


def _doc_info(document: Any) -> tuple[str, str, str | None, str | None]:
    doc = _normalize_document(document)
    document_id = str(doc.get("id") or "")
    if not document_id:
        raise AuditTrailServiceError(_("El documento debe incluir id para registrar auditoría."))
    document_type = str(
        doc.get("document_type")
        or doc.get("voucher_type")
        or doc.get("transaction")
        or _snake_case(document.__class__.__name__)
    )
    document_no = doc.get("document_no") or doc.get("serie") or doc.get("name")
    company = doc.get("company") or doc.get("entity") or doc.get("company_id") or doc.get("company_code")
    return document_type, document_id, str(document_no) if document_no else None, str(company) if company else None


def _compute_changes(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    for key in sorted(set(before.keys()) | set(after.keys())):
        if before.get(key) != after.get(key):
            changes[key] = {"before": before.get(key), "after": after.get(key)}
    return changes


def _log(
    action: str,
    document: Any,
    before: Any = None,
    after: Any = None,
    comment: str | None = None,
    exclude_fields: set[str] | None = None,
) -> AuditTrail:
    if action not in ALLOWED_ACTIONS:
        raise AuditTrailServiceError(_("Acción de auditoría no permitida: %(action)s") % {"action": action})
    document_type, document_id, document_no, company = _doc_info(document)
    from cacao_accounting.internal_control_service import current_audit_actor

    actor_user_id, actor_name = current_audit_actor()
    mcp_transaction, mcp_autoapprove = current_mcp_flags()
    before_map = _normalize_document(before, exclude_fields=exclude_fields) if before is not None else None
    after_map = _normalize_document(after, exclude_fields=exclude_fields) if after is not None else None
    changes = _compute_changes(before_map, after_map) if before_map is not None and after_map is not None else None

    entry = AuditTrail(
        document_type=document_type,
        document_id=document_id,
        document_no=document_no,
        company=company,
        action=action,
        actor_user_id=actor_user_id,
        actor_name=actor_name,
        before_json=json.dumps(before_map, default=_json_default, ensure_ascii=False) if before_map else None,
        after_json=json.dumps(after_map, default=_json_default, ensure_ascii=False) if after_map else None,
        changes_json=json.dumps(changes, default=_json_default, ensure_ascii=False) if changes else None,
        comment=comment,
        source_module=getattr(document, "__module__", None),
        ip_address=request.remote_addr if has_request_context() else None,
        user_agent=request.user_agent.string if has_request_context() and request.user_agent else None,
        mcp_transaction=mcp_transaction,
        mcp_autoapprove=mcp_autoapprove,
    )
    database.session.add(entry)
    return entry


def log_create(document: Any, comment: str | None = None) -> AuditTrail:
    """Log that a document was created, optionally recording its origin."""
    return _log("created", document, after=document, comment=comment)


def log_create_snapshot(document: Any, snapshot: Mapping[str, Any]) -> AuditTrail:
    """Log a creation with its associated data in the same audit event."""
    return _log("created", document, after=snapshot)


def log_update(document: Any, before: Any, after: Any, comment: str | None = None) -> AuditTrail:
    """Log that a document was updated with before and after snapshots."""
    return _log("updated", document, before=before, after=after, comment=comment)


def capture_lines_snapshot(registro: Any, item_cls: Any, fk_name: str) -> list[dict[str, Any]]:
    """Captura el snapshot de las líneas de un documento para auditoría."""
    items = database.session.execute(database.select(item_cls).filter_by(**{fk_name: registro.id})).scalars().all()
    return [
        {str(col.name): getattr(item, col.name) for col in item.__table__.columns if col.name not in ("id", fk_name)}
        for item in items
    ]


def log_submit(document: Any) -> AuditTrail:
    """Log that a document was submitted."""
    return _log("submitted", document, after=document)


def log_approval_requested(
    document: Any,
    snapshot: Mapping[str, Any],
    snapshot_hash: str,
    *,
    cancellation: bool = False,
) -> AuditTrail:
    """Persist the immutable payload used by a deferred approval decision."""
    action = "cancellation_requested" if cancellation else "approval_requested"
    return _log(action, document, after=snapshot, comment=f"snapshot_sha256:{snapshot_hash}")


def log_approve(document: Any) -> AuditTrail:
    """Log that a document was approved."""
    return _log("approved", document, after=document)


def log_discard(document: Any) -> AuditTrail:
    """Identify an unposted draft while preserving the cancellation audit action."""
    return _log("cancelled", document, before={"docstatus": 0}, after=document, comment=DRAFT_DISCARD)


def log_cancel(document: Any) -> AuditTrail:
    """Log that a document was cancelled."""
    return _log("cancelled", document, after=document)


def log_reject(document: Any) -> AuditTrail:
    """Log that a document was rejected."""
    return _log("rejected", document, after=document)


def log_reversal_draft_created(document: Any) -> AuditTrail:
    """Log that a reversal draft was created from a document."""
    return _log("reversal_draft_created", document, after=document)


def log_comment(document: Any, comment: str) -> AuditTrail:
    """Log a user comment on a document."""
    return _log("commented", document, after=document, comment=comment)


def log_line_closure(document: Any, comment: str) -> AuditTrail:
    """Log a per-line closure reason against a document."""
    return _log("closed", document, after=document, comment=comment)


def log_email_sent(
    document: Any,
    recipients: str,
    subject: str,
    comment: str | None = None,
) -> AuditTrail:
    """Log an audit trail entry when a transaction email is sent successfully."""
    msg = comment or f"correo enviado exitosamente a {recipients} (Asunto: {subject})"
    return _log("email_sent", document, after=document, comment=msg)


def log_task_event(document: Any, action: str, comment: str) -> AuditTrail:
    """Log a lightweight task event against a document."""
    return _log(action, document, after=document, comment=comment)


def log_attachment_event(
    document: Any,
    action: str,
    *,
    before: Any = None,
    after: Any = None,
    comment: str | None = None,
) -> AuditTrail:
    """Registra un evento append-only de adjuntos contra su documento.

    El payload ``before``/``after`` incluye archivo, hash, tamaño, referencia y
    resultado. El actor, la compañía y el timestamp los resuelve la bitácora
    central a partir del documento relacionado y del request autenticado.
    """
    return _log(action, document, before=before, after=after, comment=comment)


def _document_timeline_filters(document_type: str, document_id: str, company: str | None) -> list[Any]:
    """Build the shared document and company filters for timeline reads."""
    filters: list[Any] = [
        AuditTrail.document_type.in_(_document_type_aliases(document_type)),
        AuditTrail.document_id == document_id,
    ]
    if company is not None:
        filters.append(AuditTrail.company == company)
    return filters


def get_document_timeline(document_type: str, document_id: str, company: str | None = None) -> list[AuditTrail]:
    """Devuelve historial cronológico aceptando tipos legacy y snake_case."""
    query = database.select(AuditTrail).where(*_document_timeline_filters(document_type, document_id, company))
    ordered_query = query.order_by(AuditTrail.timestamp.asc(), AuditTrail.id.asc())
    return list(database.session.execute(ordered_query).scalars().all())


def get_document_timeline_page(
    document_type: str,
    document_id: str,
    company: str,
    *,
    offset: int,
    limit: int,
) -> tuple[list[AuditTrail], int]:
    """Return one bounded timeline page and the full matching event count."""
    filters = _document_timeline_filters(document_type, document_id, company)
    count_query = database.select(func.count(AuditTrail.id)).where(*filters)
    total = database.session.execute(count_query).scalar_one()
    page_query = (
        database.select(AuditTrail)
        .where(*filters)
        .order_by(AuditTrail.timestamp.asc(), AuditTrail.id.asc())
        .offset(offset)
        .limit(limit)
    )
    rows = database.session.execute(page_query).scalars().all()
    return list(rows), total


_NOISE_FIELDS: frozenset[str] = frozenset(
    {
        "updated_at",
        "modified_at",
        "last_seen",
        "last_modified",
        "last_updated",
        "modification_date",
    }
)


def _timeline_skip_fields(exclude_fields: set[str] | None = None) -> frozenset[str]:
    """Return the set of fields that should be hidden from the timeline diff."""
    return _NOISE_FIELDS.union(exclude_fields or ())


def _parse_timeline_changes(changes_json: str | None) -> dict[str, dict[str, Any]]:
    """Parse a timeline diff payload, falling back to an empty mapping."""
    if not changes_json:
        return {}
    try:
        parsed = json.loads(changes_json)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clean_decimal_value(v: Any) -> str:
    """Limpia un valor decimal para mostrar sin ceros triviales."""
    try:
        dec = Decimal(str(v)).normalize()
        s = f"{dec:f}"
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s
    except InvalidOperation:
        return str(v)


def _format_single_item(item: dict) -> str:
    """Formatea un solo item de diccionario para la linea de tiempo."""
    code = item.get("item_code") or item.get("item") or "?"
    qty = item.get("qty") or item.get("quantity") or "0"
    rate = item.get("rate") or item.get("basic_rate") or item.get("price") or ""
    amount = item.get("amount") or ""
    uom = item.get("uom") or ""

    qty_str = _clean_decimal_value(qty)
    if rate is not None and rate != "":
        rate = _clean_decimal_value(rate)
    if amount is not None and amount != "":
        amount = _clean_decimal_value(amount)

    parts = [qty_str]
    if uom:
        parts.append(f" {uom}")
    parts.append(_(" de %(code)s") % {"code": code})
    if rate:
        parts.append(_(" a %(rate)s") % {"rate": rate})
    if amount:
        parts.append(_(" (Total: %(amount)s)") % {"amount": amount})
    return "".join(parts)


def _format_timeline_value(value: Any) -> str:
    """Format a timeline value for display."""
    if value in (None, "", [], {}):
        return "-"
    if isinstance(value, list):
        formatted_items = []
        for item in value:
            if isinstance(item, dict):
                formatted_items.append(_format_single_item(item))
            else:
                formatted_items.append(str(item))
        return "; ".join(formatted_items)
    return str(value)


def _format_timeline_changes(
    changes_map: dict[str, dict[str, Any]],
    skip_fields: frozenset[str],
) -> list[dict[str, str]]:
    """Build the rendered change rows for one audit trail event."""
    return [
        {
            "field": field,
            "before": _format_timeline_value(change.get("before")),
            "after": _format_timeline_value(change.get("after")),
        }
        for field, change in changes_map.items()
        if field not in skip_fields
    ]


def _format_timeline_event(event: AuditTrail, skip_fields: frozenset[str]) -> dict[str, Any]:
    """Format one audit trail entry for template rendering."""
    changes_map = _parse_timeline_changes(event.changes_json)
    return {"event": event, "changes": _format_timeline_changes(changes_map, skip_fields)}


def format_document_timeline(
    document_type: str,
    document_id: str,
    exclude_fields: set[str] | None = None,
) -> list[dict]:
    """Devuelve historial formateado para render homogéneo en plantillas.

    Los campos en ``_NOISE_FIELDS`` se omiten siempre del diff.
    Campos adicionales se pueden excluir vía ``exclude_fields``.
    """
    skip = _timeline_skip_fields(exclude_fields)
    return [_format_timeline_event(event, skip) for event in get_document_timeline(document_type, document_id)]


def log_balance_confirmation_event(
    document: Any,
    action: str,
    before: Any = None,
    after: Any = None,
    comment: str | None = None,
) -> AuditTrail:
    """Log an audit trail event for a balance confirmation."""
    return _log(action, document, before=before, after=after, comment=comment)


def log_login_failed(user_id: str, username: str, attempt_count: int, ip_address: str | None = None) -> AuditTrail:
    """Log a failed login attempt for audit purposes."""
    del ip_address
    from cacao_accounting.database import User

    fake_doc = User(id=user_id, user=username)
    return _log(
        "login_failed",
        fake_doc,
        comment=f"intentos_fallidos:{attempt_count}",
    )


def log_account_unlocked(user_id: str, username: str, unlocked_by: str | None = None) -> AuditTrail:
    """Log when an account is manually unlocked by an admin."""
    from cacao_accounting.database import User

    fake_doc = User(id=user_id, user=username)
    comment = f"desbloqueado_por:{unlocked_by}" if unlocked_by else "desbloqueo_automatico"
    return _log("login_unlocked", fake_doc, comment=comment)


def log_consent_change(user: Any, *, previous: bool, current: bool) -> AuditTrail:
    """Audita el cambio de consentimiento de autoaprobación MCP del titular.

    La fila conserva el titular (``document_id`` y ``company`` del usuario), el
    actor resuelto por el contexto de auditoría (en la autogestión es el mismo
    titular), la fecha (``timestamp``) y los valores anterior y nuevo. El
    evento se escribe mediante el servicio central en todas las modalidades
    (Desktop y Cloud) y queda cubierto por la inmutabilidad de ``audit_trail``.
    """
    return _log(
        "updated",
        user,
        before={"mcp_autoapproval_consent": bool(previous)},
        after={"mcp_autoapproval_consent": bool(current)},
        comment="mcp_consent_change",
    )
