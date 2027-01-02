# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Transactional Cloud audit and application guards for financial evidence."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
from typing import Any, Iterator, cast

from flask import current_app, has_app_context
from sqlalchemy import and_, event, inspect, or_, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, object_session
from sqlalchemy.sql.elements import BinaryExpression
from sqlalchemy.sql.dml import Delete, Insert, Update
from sqlalchemy.sql import operators

from cacao_accounting.audit_trail_service import _current_actor, _json_default, current_mcp_flags
from cacao_accounting.database import (
    AuditTrail,
    DocBase,
    PettyCashReplenishment,
    PettyCashVoucher,
    UserCompanyAccess,
    database,
    obtiene_texto_unico,
)
from cacao_accounting.internal_control_sql import raw_sql_mutates_protected_table
from cacao_accounting.i18n import _
from cacao_accounting.runtime_mode import is_cloud_mode, is_desktop_mode

LA_EVIDENCIA_DE_AUDITORIA_ES_INMUTABLE = "La evidencia de auditoría es inmutable."
LAS_LINEAS_FINANCIERAS_DEBEN_REGISTRARSE_MEDIANT = "Las líneas financieras deben registrarse mediante el servicio auditado."
LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_ = "Los cambios sensibles deben realizarse mediante el servicio auditado."
LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U = (
    "Los datos financieros posteados son inmutables; use una reversión o ajuste."
)
VINCULOS_ABASTECIMIENTO_SOLO_SERVICIO_AUDITADO = (
    "Los vínculos de abastecimiento deben modificarse mediante el servicio auditado."
)
PARTIDAS_ABIERTAS_NO_SE_ELIMINAN = "Las partidas abiertas no se eliminan; registre un movimiento compensatorio."
IDENTIDAD_DE_PARTIDA_ABIERTA_INMUTABLE = "La identidad y el saldo original de una partida abierta son inmutables."

_ACTOR: ContextVar[tuple[str | None, str] | None] = ContextVar("icfr_actor", default=None)
_USER_COMPANY_ACCESS_TRANSITION: ContextVar[frozenset[int]] = ContextVar(
    "icfr_user_company_access_transition", default=frozenset()
)
_ROLE_ACCESS_TRANSITION: ContextVar[frozenset[int]] = ContextVar("icfr_role_access_transition", default=frozenset())
_APPROVAL_TRANSITION: ContextVar[frozenset[int]] = ContextVar("icfr_approval_transition", default=frozenset())
_FLOW_TRANSITION: ContextVar[frozenset[int]] = ContextVar("icfr_flow_transition", default=frozenset())
_PETTY_CASH_REPLENISHMENT_ASSOCIATION: ContextVar[frozenset[int]] = ContextVar(
    "icfr_petty_cash_replenishment_association", default=frozenset()
)
_PETTY_CASH_VOUCHER_LIQUIDATION: ContextVar[frozenset[int]] = ContextVar(
    "icfr_petty_cash_voucher_liquidation", default=frozenset()
)
_PETTY_CASH_VOUCHER_CANCELLATION: ContextVar[frozenset[int]] = ContextVar(
    "icfr_petty_cash_voucher_cancellation", default=frozenset()
)
_PETTY_CASH_REPLENISHMENT_TRANSITION: ContextVar[frozenset[int]] = ContextVar(
    "icfr_petty_cash_replenishment_transition", default=frozenset()
)
_PETTY_CASH_REPLENISHMENT_SETTLEMENT: ContextVar[frozenset[int]] = ContextVar(
    "icfr_petty_cash_replenishment_settlement", default=frozenset()
)
_PETTY_CASH_RECONCILIATION_ADJUSTMENT: ContextVar[tuple[str, str, str] | None] = ContextVar(
    "icfr_petty_cash_reconciliation_adjustment", default=None
)
_BANK_RECONCILIATION_TRANSITION: ContextVar[frozenset[int]] = ContextVar(
    "icfr_bank_reconciliation_transition", default=frozenset()
)
_PAYMENT_RECONCILIATION_TRANSITION: ContextVar[frozenset[str]] = ContextVar(
    "icfr_payment_reconciliation_transition", default=frozenset()
)
_PAYMENT_EXTERNAL_REFERENCE_INSERT: ContextVar[frozenset[tuple[int, str]]] = ContextVar(
    "icfr_payment_external_reference_insert", default=frozenset()
)
_LANDED_COST_ESTIMATE_DISCARD: ContextVar[frozenset[str]] = ContextVar(
    "icfr_landed_cost_estimate_discard", default=frozenset()
)
_SOURCING_LINK_TRANSITION: ContextVar[frozenset[str]] = ContextVar("icfr_sourcing_link_transition", default=frozenset())
_SOURCING_LINK_COMPANIES: ContextVar[frozenset[str]] = ContextVar("icfr_sourcing_link_companies", default=frozenset())
_SALES_DELIVERY_LINK_TRANSITION: ContextVar[frozenset[tuple[str, str]]] = ContextVar(
    "icfr_sales_delivery_link_transition", default=frozenset()
)
_CONFIG_VALUE_TRANSITION: ContextVar[frozenset[str]] = ContextVar("icfr_config_value_transition", default=frozenset())
_AUDIT_TRAIL_INSERT_ACTIVE: ContextVar[bool] = ContextVar("icfr_audit_trail_insert_active", default=False)
_SUPPRESSED_CREATED_EVENTS: ContextVar[frozenset[int]] = ContextVar("icfr_suppressed_created_events", default=frozenset())
_ORM_FLUSH_ACTIVE: ContextVar[bool] = ContextVar("icfr_orm_flush_active", default=False)
_LEDGER_CANCELLATION_ACTIVE: ContextVar[frozenset[tuple[str, str]]] = ContextVar(
    "icfr_ledger_cancellation_active", default=frozenset()
)
_BALANCE_CONFIRMATION_RESPONSE_TRANSITION: ContextVar[frozenset[str]] = ContextVar(
    "icfr_balance_confirmation_response_transition", default=frozenset()
)
_POSTING_AUTHORIZATION: ContextVar[bool] = ContextVar("icfr_posting_authorization", default=False)
_STOCK_VALUATION_BALANCE_TRANSITION: ContextVar[frozenset[str]] = ContextVar(
    "icfr_stock_valuation_balance_transition", default=frozenset()
)
_POSTED_DOCUMENTS_IN_TRANSACTION = "icfr_posted_documents"
BALANCE_CONFIRMATION_SNAPSHOT_FIELDS = frozenset(
    {
        "id",
        "created",
        "created_by",
        "company",
        "document_no",
        "document_type",
        "party_type",
        "party_id",
        "cutoff_date",
        "snapshot_json",
        "snapshot_hash",
    }
)
BALANCE_CONFIRMATION_RESPONSE_FIELDS = frozenset(
    {
        "responded_at",
        "response_type",
        "response_comment",
        "respondent_first_name",
        "respondent_last_name",
        "respondent_email",
        "respondent_ip",
        "respondent_user_agent",
    }
)
EVIDENCE_TABLES = frozenset({"audit_trail", "approval_action", "audit_log", "external_counter_audit_log"})
LEDGER_TABLES = frozenset(
    {
        "gl_entry",
        "stock_ledger_entry",
        "stock_ledger_book_entry",
        "ar_ap_ledger_entry",
        "ar_ap_ledger_book_entry",
        "purchase_economic_event",
        "document_transition",
        "exchange_revaluation_item",
    }
)
# Stock valuation layers combine immutable historical evidence (quantity, rate,
# cost, document and source-layer traceability) with derived running balances.
# The historical columns never change; only the running balances may be
# refreshed, and only inside an authorized valuation service scope.
STOCK_VALUATION_TABLES = frozenset({"stock_valuation_layer"})
STOCK_VALUATION_BALANCE_FIELDS = frozenset({"remaining_qty", "remaining_stock_value"})
# Inter-voucher flow evidence: the link, consumed quantities and matching
# results that downstream reports reconcile against the financial ledger.
FLOW_EVIDENCE_TABLES = frozenset(
    {
        "document_relation",
        "purchase_reconciliation",
        "purchase_reconciliation_item",
        "purchase_invoice_receipt_allocation",
        "purchase_receipt_return_allocation",
        "purchase_credit_note_allocation",
        "petty_cash_replenishment_expense",
    }
)
# Allocation rows are append-only evidence created by reconciliation services;
# they must not be inserted by arbitrary ORM code outside the audited scope.
ALLOCATION_EVIDENCE_TABLES = frozenset(
    {
        "purchase_invoice_receipt_allocation",
        "purchase_receipt_return_allocation",
        "purchase_credit_note_allocation",
    }
)
# Workflow transitions allowed on flow evidence rows; anything else is the
# historical figure of the document flow and stays immutable.
FLOW_EVIDENCE_TRANSITIONS = {
    "document_relation": frozenset(
        {"status", "reversed_at", "reversed_by", "reversal_reason", "cancelled_at", "cancelled_by", "metadata_json"}
    ),
    "purchase_reconciliation": frozenset({"status"}),
    "purchase_reconciliation_item": frozenset({"status"}),
    "purchase_invoice_receipt_allocation": frozenset({"status"}),
    "purchase_receipt_return_allocation": frozenset({"status"}),
    "purchase_credit_note_allocation": frozenset({"status"}),
    "petty_cash_replenishment_expense": frozenset(),
}
FLOW_PROVIDER_STAMPS = frozenset({"modified", "modified_by"})
# Structural, mode-agnostic evidence: audit writes, ledger lines and the
# documentary flow links that downstream reports reconcile against never
# accept UPDATE/DELETE from application code, whatever the runtime mode
# (Desktop assumes the same guarantees as Cloud).
SENSITIVE_MODELS = (
    "User",
    "Roles",
    "RolesAccess",
    "RolesUser",
    "UserCompanyAccess",
    "Entity",
    "ApprovalMatrix",
    "ExchangeRate",
    "AccountingPeriod",
    "FiscalYear",
    "Tax",
    "TaxTemplate",
    "TaxTemplateItem",
    "TaxRule",
    "LedgerMappingRule",
    "CompanyDefaultAccount",
    "ItemAccount",
    "PartyAccount",
    "Book",
    "Accounts",
    "PurchaseMatchingConfig",
    "SalesMatchingConfig",
)
# These fields are operational state, never a rewrite of financial evidence.
MUTABLE_STATE = frozenset(
    {
        "status",
        "docstatus",
        "modified",
        "modified_by",
        "version",
        "cancelled_at",
        "cancelled_by",
        "cancel_reason",
        "voided_at",
        "voided_by",
        "void_reason",
        "reversal_journal_id",
        "is_cancelled",
        "outstanding_amount",
        "base_outstanding_amount",
        "unallocated_amount",
        "base_unallocated_amount",
        "is_superseded",
        "supplier_invoice_key",
        "capitalized_by_id",
        "capitalization_origin_id",
        "stock_reservation_status",
        "reservation_released",
    }
)
DERIVED_FLOW_CACHE_FIELDS = {
    "purchase_order_item": frozenset({"received_qty", "billed_qty"}),
    "sales_order_item": frozenset({"delivered_qty", "billed_qty"}),
}
# Una partida abierta conserva su identidad y su saldo original; solo se
# actualizan los saldos derivados que el subledger mantiene como caché.
OPEN_ITEM_MUTABLE_FIELDS = frozenset({"unallocated_amount", "status", "version", "modified", "modified_by"})
# Operational link/selection rows that legitimately reference submitted
# sourcing documents by design. They are authorized only inside the audited
# sourcing services (sourcing_link_transition), never by direct ORM/Core writes.
SOURCING_LINK_TABLES = frozenset(
    {
        "purchase_request_comparison",
        "purchase_request_comparison_offer",
        "purchase_request_comparison_line",
        "purchase_quotation_award",
        "purchase_quotation_award_item",
        "purchase_negotiation_round",
    }
)


@contextmanager
def audit_actor(user_id: str | None, name: str) -> Iterator[None]:
    """Identify a service or automated job for all changes in its transaction."""
    if not name.strip():
        raise ValueError("An audit actor name is required")
    token = _ACTOR.set((user_id, name))
    try:
        yield
    finally:
        _ACTOR.reset(token)


@contextmanager
def landed_cost_estimate_discard_scope(order_id: str) -> Iterator[None]:
    """Authorize discarding an informational estimate on a posted purchase order.

    The scope allows only the estimates JSON column on the exact order, so the
    general immutability guard keeps protecting all posted financial fields
    (#2801).
    """
    token = _LANDED_COST_ESTIMATE_DISCARD.set(_LANDED_COST_ESTIMATE_DISCARD.get() | {str(order_id)})
    try:
        yield
    finally:
        _LANDED_COST_ESTIMATE_DISCARD.reset(token)


def _is_authorized_landed_cost_estimate_discard(target: Any, changed: set[str]) -> bool:
    """Check whether an estimate discard belongs to the audited service scope."""
    from cacao_accounting.database import PurchaseOrder

    return (
        isinstance(target, PurchaseOrder)
        and "landed_cost_estimates_json" in changed
        and changed.issubset({"landed_cost_estimates_json", "version", "modified", "modified_by"})
        and str(target.id) in _LANDED_COST_ESTIMATE_DISCARD.get()
    )


@contextmanager
def ledger_cancellation_scope(*voucher_keys: tuple[str, str]) -> Iterator[None]:
    """Authorize cancellation of the exact ledger vouchers in this audited scope.

    Composite documents may append inventory or GL counterlines under a related
    technical voucher type while cancelling the source document; the scope keeps
    the allow-list limited to those explicit ``(voucher_type, voucher_id)`` keys.
    """
    normalized = frozenset((str(voucher_type), str(voucher_id)) for voucher_type, voucher_id in voucher_keys)
    token = _LEDGER_CANCELLATION_ACTIVE.set(_LEDGER_CANCELLATION_ACTIVE.get() | normalized)
    try:
        yield
    finally:
        _LEDGER_CANCELLATION_ACTIVE.reset(token)


def _ledger_cancellation_is_authorized(target: Any) -> bool:
    """Check whether the private cancellation scope matches this exact ledger row."""
    return (
        str(getattr(target, "voucher_type", "")),
        str(getattr(target, "voucher_id", "")),
    ) in _LEDGER_CANCELLATION_ACTIVE.get()


@contextmanager
def user_company_access_transition(*assignments: UserCompanyAccess) -> Iterator[None]:
    """Authorize deletion of specific company-access rows during an audited replacement."""
    if not assignments or any(not isinstance(row, UserCompanyAccess) or not inspect(row).persistent for row in assignments):
        raise ValueError("A company-access transition requires persisted UserCompanyAccess rows")
    allowed = _USER_COMPANY_ACCESS_TRANSITION.get().union(id(row) for row in assignments)
    token = _USER_COMPANY_ACCESS_TRANSITION.set(frozenset(allowed))
    try:
        yield
    finally:
        _USER_COMPANY_ACCESS_TRANSITION.reset(token)


@contextmanager
def role_access_transition(*permissions: Any) -> Iterator[None]:
    """Authorize deletion of exact persisted role-permission rows during replacement."""
    from cacao_accounting.database import RolesAccess

    if any(not isinstance(row, RolesAccess) or not inspect(row).persistent for row in permissions):
        raise ValueError("A role-access transition requires persisted RolesAccess rows")
    allowed = _ROLE_ACCESS_TRANSITION.get().union(id(row) for row in permissions)
    token = _ROLE_ACCESS_TRANSITION.set(frozenset(allowed))
    try:
        yield
    finally:
        _ROLE_ACCESS_TRANSITION.reset(token)


@contextmanager
def petty_cash_voucher_liquidation(voucher: Any) -> Iterator[None]:
    """Authorize the exact link and state update that settles one delivered voucher."""
    if not isinstance(voucher, PettyCashVoucher) or not inspect(voucher).persistent:
        raise ValueError("A voucher liquidation transition requires a persisted voucher")
    if voucher.voucher_status != "entregado" or voucher.expense_id:
        raise ValueError("Only an unliquidated delivered voucher can be settled")
    allowed = _PETTY_CASH_VOUCHER_LIQUIDATION.get().union({id(voucher)})
    token = _PETTY_CASH_VOUCHER_LIQUIDATION.set(frozenset(allowed))
    try:
        yield
    finally:
        _PETTY_CASH_VOUCHER_LIQUIDATION.reset(token)


@contextmanager
def petty_cash_voucher_cancellation(voucher: Any) -> Iterator[None]:
    """Authorize only the cancellation state of one unliquidated voucher."""
    if not isinstance(voucher, PettyCashVoucher) or not inspect(voucher).persistent:
        raise ValueError("A voucher cancellation transition requires a persisted voucher")
    if voucher.voucher_status not in {"borrador", "entregado"} or voucher.expense_id:
        raise ValueError("Only an unliquidated voucher can be cancelled")
    allowed = _PETTY_CASH_VOUCHER_CANCELLATION.get().union({id(voucher)})
    token = _PETTY_CASH_VOUCHER_CANCELLATION.set(frozenset(allowed))
    try:
        yield
    finally:
        _PETTY_CASH_VOUCHER_CANCELLATION.reset(token)


@contextmanager
def petty_cash_replenishment_transition(replenishment: Any) -> Iterator[None]:
    """Authorize only the actor attribution of an approved/cancelled replenishment."""
    allowed = _PETTY_CASH_REPLENISHMENT_TRANSITION.get().union({id(replenishment)})
    token = _PETTY_CASH_REPLENISHMENT_TRANSITION.set(frozenset(allowed))
    try:
        yield
    finally:
        _PETTY_CASH_REPLENISHMENT_TRANSITION.reset(token)


_PETTY_CASH_REPLENISHMENT_SETTLEMENT_FIELDS = frozenset({"status", "bank_account_id", "bank_debit_note_id", "replenished_by"})
_PETTY_CASH_REPLENISHMENT_SETTLEMENT_STATUS = {
    "opening": "abierto",
    "replenishment": "reembolsado",
    "closing": "cerrado",
}


@contextmanager
def petty_cash_replenishment_settlement(replenishment: Any) -> Iterator[None]:
    """Authorize only the bank settlement stamp of one approved petty-cash movement."""
    allowed = _PETTY_CASH_REPLENISHMENT_SETTLEMENT.get().union({id(replenishment)})
    token = _PETTY_CASH_REPLENISHMENT_SETTLEMENT.set(frozenset(allowed))
    try:
        yield
    finally:
        _PETTY_CASH_REPLENISHMENT_SETTLEMENT.reset(token)


@contextmanager
def petty_cash_reconciliation_adjustment(reconciliation: Any, journal_id: str, account_id: str) -> Iterator[None]:
    """Authorize the one-time journal and account links for a posted reconciliation."""
    from cacao_accounting.database import PettyCashReconciliation

    if (
        not isinstance(reconciliation, PettyCashReconciliation)
        or not inspect(reconciliation).persistent
        or reconciliation.docstatus != 1
        or reconciliation.status != "conciliado"
        or reconciliation.adjustment_journal_id
        or not journal_id
        or not account_id
    ):
        raise ValueError("A petty cash adjustment transition requires an unadjusted posted reconciliation")
    if _PETTY_CASH_RECONCILIATION_ADJUSTMENT.get() is not None:
        raise ValueError("A petty cash adjustment transition is already active")
    token = _PETTY_CASH_RECONCILIATION_ADJUSTMENT.set((str(reconciliation.id), str(journal_id), str(account_id)))
    try:
        yield
    finally:
        _PETTY_CASH_RECONCILIATION_ADJUSTMENT.reset(token)


def _petty_cash_reconciliation_adjustment_statement_authorized(clause: Any, parameters: dict[str, Any]) -> bool:
    """Match one conditional Core update to the exact active adjustment scope."""
    scope = _PETTY_CASH_RECONCILIATION_ADJUSTMENT.get()
    if scope is None or getattr(getattr(clause, "table", None), "name", None) != "petty_cash_reconciliation":
        return False
    reconciliation_id, journal_id, account_id = scope
    values = _statement_values_for_parameters(clause, parameters, clause.table)
    if set(values) != {"adjustment_account_id", "adjustment_journal_id"}:
        return False
    if str(values.get("adjustment_journal_id") or "") != journal_id:
        return False
    if str(values.get("adjustment_account_id") or "") != account_id:
        return False
    if _equality_target_values(clause, "id", parameters) != {reconciliation_id}:
        return False
    return any(
        isinstance(criterion, BinaryExpression)
        and getattr(criterion.left, "key", None) == "adjustment_journal_id"
        and criterion.operator is operators.is_
        and (getattr(criterion.right, "__visit_name__", None) == "null" or _bound_value(criterion.right, parameters) is None)
        for criterion in getattr(clause, "_where_criteria", ())
    )


def _is_authorized_petty_cash_replenishment_settlement(target: Any, changed: set[str]) -> bool:
    """Allow the bank link and the matching settled state, never the financial figures."""
    if not isinstance(target, PettyCashReplenishment) or id(target) not in _PETTY_CASH_REPLENISHMENT_SETTLEMENT.get():
        return False
    if not changed or not changed.issubset(_PETTY_CASH_REPLENISHMENT_SETTLEMENT_FIELDS):
        return False
    expected_status = _PETTY_CASH_REPLENISHMENT_SETTLEMENT_STATUS.get(str(target.transaction_type or "replenishment"))
    if target.status == "aprobado" and not target.bank_debit_note_id:
        # Reapertura tras anular la nota bancaria del desembolso.
        return "status" in changed
    return bool(target.bank_account_id) and bool(target.bank_debit_note_id) and target.status == expected_status


def _is_authorized_petty_cash_voucher_liquidation(target: Any, changed: set[str]) -> bool:
    """Match only the state and expense link written by voucher settlement."""
    return (
        isinstance(target, PettyCashVoucher)
        and id(target) in _PETTY_CASH_VOUCHER_LIQUIDATION.get()
        and changed == {"voucher_status", "expense_id"}
        and target.voucher_status == "liquidado"
        and bool(target.expense_id)
    )


def _is_authorized_petty_cash_voucher_cancellation(target: Any, changed: set[str]) -> bool:
    """Allow only a complete cancellation of an unliquidated voucher."""
    required = {"voucher_status", "docstatus", "cancelled_at"}
    allowed = required.union({"delivered_on", "modified", "modified_by"})
    if not isinstance(target, PettyCashVoucher) or id(target) not in _PETTY_CASH_VOUCHER_CANCELLATION.get():
        return False
    if not required.issubset(changed) or changed.difference(allowed):
        return False
    if target.voucher_status != "cancelado" or target.docstatus != 2 or target.cancelled_at is None or target.expense_id:
        return False
    return "delivered_on" not in changed or target.delivered_on == target.posting_date


def _is_authorized_petty_cash_replenishment_transition(target: Any, changed: set[str]) -> bool:
    """Allow the actor field paired with the exact approval or cancellation state."""
    if not isinstance(target, PettyCashReplenishment) or id(target) not in _PETTY_CASH_REPLENISHMENT_TRANSITION.get():
        return False
    if not changed.issubset({"status", "approved_by", "cancelled_by"}):
        return False
    if "approved_by" in changed:
        return target.status == "aprobado" and bool(target.approved_by) and "cancelled_by" not in changed
    if "cancelled_by" in changed:
        return target.status == "cancelado" and bool(target.cancelled_by) and "approved_by" not in changed
    return False


def current_audit_actor() -> tuple[str | None, str | None]:
    """Resolve an explicit actor, authenticated user, or named system process."""
    explicit = _ACTOR.get()
    if explicit is not None:
        return explicit
    authenticated = _current_actor()
    return authenticated if authenticated[0] else (None, "system")


@contextmanager
def config_value_transition(*keys: str) -> Iterator[None]:
    """Authorize the audited key/value writer for the supplied configuration keys."""
    normalized = frozenset(str(key) for key in keys if str(key))
    token = _CONFIG_VALUE_TRANSITION.set(_CONFIG_VALUE_TRANSITION.get().union(normalized))
    try:
        yield
    finally:
        _CONFIG_VALUE_TRANSITION.reset(token)


@contextmanager
def approval_request_transition(*requests: Any) -> Iterator[None]:
    """Authorize approval state changes for the supplied request rows only."""
    allowed = _APPROVAL_TRANSITION.get().union(id(request) for request in requests)
    token = _APPROVAL_TRANSITION.set(frozenset(allowed))
    try:
        yield
    finally:
        _APPROVAL_TRANSITION.reset(token)


@contextmanager
def flow_evidence_transition(*rows: Any) -> Iterator[None]:
    """Authorize workflow changes for the supplied evidence rows only."""
    allowed = _FLOW_TRANSITION.get().union(id(row) for row in rows)
    token = _FLOW_TRANSITION.set(frozenset(allowed))
    try:
        yield
    finally:
        _FLOW_TRANSITION.reset(token)


@contextmanager
def petty_cash_replenishment_association(*rows: Any) -> Iterator[None]:
    """Authorize the service to append petty-cash expense association evidence."""
    allowed = _PETTY_CASH_REPLENISHMENT_ASSOCIATION.get().union(id(row) for row in rows)
    token = _PETTY_CASH_REPLENISHMENT_ASSOCIATION.set(frozenset(allowed))
    try:
        yield
    finally:
        _PETTY_CASH_REPLENISHMENT_ASSOCIATION.reset(token)


@contextmanager
def payment_reconciliation_transition(*payments: Any) -> Iterator[None]:
    """Authorize append-only payment references for the exact payments supplied."""
    payment_ids = {str(getattr(payment, "id", "") or "") for payment in payments}
    payment_ids.discard("")
    if not payment_ids:
        raise ValueError("A payment reconciliation transition requires payments")
    allowed = _PAYMENT_RECONCILIATION_TRANSITION.get().union(payment_ids)
    token = _PAYMENT_RECONCILIATION_TRANSITION.set(frozenset(allowed))
    try:
        yield
    finally:
        _PAYMENT_RECONCILIATION_TRANSITION.reset(token)


@contextmanager
def payment_external_reference_insert(reference: Any, payment: Any) -> Iterator[None]:
    """Authorize the service to insert this reference for this payment only."""
    identity = (id(reference), str(payment.id))
    token = _PAYMENT_EXTERNAL_REFERENCE_INSERT.set(_PAYMENT_EXTERNAL_REFERENCE_INSERT.get().union({identity}))
    try:
        yield
    finally:
        _PAYMENT_EXTERNAL_REFERENCE_INSERT.reset(token)


@contextmanager
def sourcing_link_transition(*rows: Any) -> Iterator[None]:
    """Authorize sourcing link rows tied to the exact root documents supplied."""
    identities = frozenset(str(getattr(row, "id", row)) for row in rows if getattr(row, "id", row) not in (None, ""))
    if not identities:
        raise ValueError("A sourcing transition requires at least one root document")
    companies = frozenset(str(getattr(row, "company")) for row in rows if getattr(row, "company", None) not in (None, ""))
    tokens = [
        _SOURCING_LINK_TRANSITION.set(_SOURCING_LINK_TRANSITION.get().union(identities)),
        _SOURCING_LINK_COMPANIES.set(_SOURCING_LINK_COMPANIES.get().union(companies)),
    ]
    try:
        yield
    finally:
        _SOURCING_LINK_COMPANIES.reset(tokens[1])
        _SOURCING_LINK_TRANSITION.reset(tokens[0])


_SOURCING_LINK_PARENT_FIELDS = (
    "comparison_id",
    "purchase_quotation_id",
    "purchase_request_id",
    "award_id",
    "supplier_quotation_id",
    "selected_supplier_quotation_id",
    "recommended_supplier_quotation_id",
)
_SOURCING_LINK_MUTABLE_FIELDS = {
    "purchase_request_comparison": frozenset(
        {
            "status",
            "used_at",
            "authorized_by",
            "authorized_at",
            "authorization_reason",
            "finalized_by",
            "finalized_at",
            "document_no",
            "naming_series_id",
            "external_counter_id",
            "external_number",
            "modified",
            "modified_by",
        }
    ),
    "purchase_request_comparison_offer": frozenset({"modified", "modified_by"}),
    "purchase_request_comparison_line": frozenset(
        {
            "manual_override",
            "override_reason",
            "recommended_supplier_quotation_id",
            "recommended_supplier_quotation_item_id",
            "selected_supplier_quotation_id",
            "selected_supplier_quotation_item_id",
            "qty",
            "rate",
            "amount",
            "authorized_by",
            "authorized_at",
            "modified",
            "modified_by",
        }
    ),
    "purchase_quotation_award": frozenset({"status", "authorized_by", "authorization_reason", "modified", "modified_by"}),
    "purchase_quotation_award_item": frozenset({"modified", "modified_by"}),
    "purchase_negotiation_round": frozenset({"status", "modified", "modified_by"}),
}
_SOURCING_LINK_DELETABLE_TABLES = frozenset({"purchase_request_comparison_offer", "purchase_request_comparison_line"})
_SOURCING_ROOT_MODELS = (
    "PurchaseRequestComparison",
    "PurchaseQuotationAward",
    "PurchaseQuotation",
    "PurchaseRequest",
    "PurchaseNegotiationRound",
)


def _sourcing_parent_object(session: Session, value: Any) -> Any | None:
    """Find an in-memory or persisted sourcing parent by identity."""
    identity = str(value or "")
    if not identity:
        return None
    candidates = list(session.new) + list(session.identity_map.values())
    for candidate in candidates:
        if str(getattr(candidate, "id", "") or "") == identity:
            return candidate
    for model_name in _SOURCING_ROOT_MODELS:
        model = getattr(database, model_name, None)
        if model is None:
            continue
        parent = session.get(model, identity)
        if parent is not None:
            return parent
    return None


def _sourcing_row_matches_roots(
    session: Session,
    target: Any,
    identities: frozenset[str],
    seen: frozenset[str] = frozenset(),
    depth: int = 3,
) -> bool:
    """Follow persisted or pending parents until an authorized root is reached."""
    target_id = str(getattr(target, "id", "") or "")
    if target_id and target_id in identities:
        return True
    if depth <= 0:
        return False
    for field in _SOURCING_LINK_PARENT_FIELDS:
        value = getattr(target, field, None)
        if value in (None, ""):
            continue
        if str(value) in identities:
            return True
        parent = _sourcing_parent_object(session, value)
        parent_id = str(getattr(parent, "id", "") or "") if parent is not None else ""
        if parent is None or parent_id in seen:
            continue
        if _sourcing_row_matches_roots(session, parent, identities, seen | {parent_id}, depth - 1):
            return True
    return False


def _sourcing_row_company_matches(target: Any) -> bool:
    """Reject cross-company link rows when the root company is known."""
    company = getattr(target, "company", None)
    companies = _SOURCING_LINK_COMPANIES.get()
    return not company or not companies or str(company) in companies


def _sourcing_link_is_authorized(table_name: str, target: Any | None = None) -> bool:
    """Authorize a sourcing row only when it belongs to the audited roots."""
    identities = _SOURCING_LINK_TRANSITION.get()
    if table_name not in SOURCING_LINK_TABLES or not identities or target is None:
        return False
    if not _sourcing_row_company_matches(target):
        return False
    session = object_session(target) or database.session
    if target in getattr(session, "deleted", ()):
        return table_name in _SOURCING_LINK_DELETABLE_TABLES and _sourcing_row_matches_roots(session, target, identities)
    state = inspect(target)
    if state.persistent:
        changed = {attribute.key for attribute in state.attrs if attribute.history.has_changes()}
        allowed = _SOURCING_LINK_MUTABLE_FIELDS.get(table_name, frozenset())
        if changed - allowed:
            return False
    return _sourcing_row_matches_roots(session, target, identities)


def _sourcing_authorized_row_expression(table: Any, identities: frozenset[str]) -> Any | None:
    """Build the predicate that identifies rows attached to the authorized roots."""
    columns = [table.c[field] for field in _SOURCING_LINK_PARENT_FIELDS if field in table.c]
    if not columns:
        return None
    return or_(table.c.id.in_(identities), *(column.in_(identities) for column in columns))


def _sourcing_insert_rows_are_authorized(rows: list[dict[str, Any]], identities: frozenset[str]) -> bool:
    """Require every insert row to reference an authorized root and company."""
    companies = _SOURCING_LINK_COMPANIES.get()
    for row in rows:
        if not any(str(row.get(field) or "") in identities for field in _SOURCING_LINK_PARENT_FIELDS):
            return False
        if companies and row.get("company") and str(row.get("company")) not in companies:
            return False
    return True


def _sourcing_update_is_authorized(clause: Any, parameter_set: dict[str, Any], table: Any) -> bool:
    """Allow only the mutable transition fields and the authorized company."""
    changed = _statement_values_for_parameters(clause, parameter_set, table)
    if changed.keys() - _SOURCING_LINK_MUTABLE_FIELDS.get(table.name, frozenset()):
        return False
    companies = _SOURCING_LINK_COMPANIES.get()
    return not (companies and changed.get("company") and str(changed.get("company")) not in companies)


def _sourcing_statement_is_authorized(connection: Any, clause: Any, multiparams: Any, params: Any) -> bool | None:
    """Scope Core/bulk sourcing statements to the exact authorized roots.

    Devuelve ``None`` cuando la tabla no participa del scope de abastecimiento,
    ``True`` si todas las filas afectadas pertenecen a las raíces auditadas y
    ``False`` si alguna fila queda fuera o el alcance no puede probarse.
    """
    table = getattr(clause, "table", None)
    identities = _SOURCING_LINK_TRANSITION.get()
    if table is None or table.name not in SOURCING_LINK_TABLES or not identities:
        return None
    if isinstance(clause, Insert):
        rows = _core_insert_rows(clause, multiparams, params)
        return bool(rows) and _sourcing_insert_rows_are_authorized(rows, identities)
    where = tuple(getattr(clause, "_where_criteria", ()) or ())
    authorized = _sourcing_authorized_row_expression(table, identities)
    if authorized is None or not where:
        return False
    query = select(1).select_from(table).where(*where, ~authorized).limit(1)
    for parameter_set in _parameter_sets(multiparams, params):
        if isinstance(clause, Update) and not _sourcing_update_is_authorized(clause, parameter_set, table):
            return False
        if connection.execute(query, parameter_set).first() is not None:
            return False
    return True


def _require_sourcing_scope(connection: Any, clause: Any, multiparams: Any, params: Any) -> bool:
    """Return whether the statement is authorized, raising when it escapes scope."""
    authorized = _sourcing_statement_is_authorized(connection, clause, multiparams, params)
    if authorized is False:
        raise ValueError(_(VINCULOS_ABASTECIMIENTO_SOLO_SERVICIO_AUDITADO))
    return bool(authorized)


@contextmanager
def bank_reconciliation_transition(*rows: Any) -> Iterator[None]:
    """Authorize reconciliation-link state changes for the supplied bank rows."""
    allowed = _BANK_RECONCILIATION_TRANSITION.get().union(id(row) for row in rows)
    token = _BANK_RECONCILIATION_TRANSITION.set(frozenset(allowed))
    try:
        yield
    finally:
        _BANK_RECONCILIATION_TRANSITION.reset(token)


@contextmanager
def sales_delivery_link_transition(invoice: Any, delivery_note_id: str) -> Iterator[None]:
    """Authorize the generated delivery link after its active flow relation exists."""
    if not delivery_note_id or not isinstance(invoice, DocBase):
        raise ValueError("A posted sales invoice and delivery note are required")
    link = (str(invoice.id), str(delivery_note_id))
    token = _SALES_DELIVERY_LINK_TRANSITION.set(_SALES_DELIVERY_LINK_TRANSITION.get().union({link}))
    try:
        yield
    finally:
        _SALES_DELIVERY_LINK_TRANSITION.reset(token)


def _is_authorized_sales_delivery_link(target: Any, changed: set[str]) -> bool:
    """Allow only the generated invoice pointer backed by active flow evidence."""
    if changed != {"delivery_note_id"} or not getattr(target, "delivery_note_id", None) or not _posted(target):
        return False
    if (str(target.id), str(target.delivery_note_id)) not in _SALES_DELIVERY_LINK_TRANSITION.get():
        return False
    from cacao_accounting.database import DocumentRelation, SalesInvoice

    if not isinstance(target, SalesInvoice):
        return False

    return (
        database.session.execute(
            select(DocumentRelation.id)
            .where(
                DocumentRelation.source_type == "delivery_note",
                DocumentRelation.source_id == str(target.delivery_note_id),
                DocumentRelation.target_type == "sales_invoice",
                DocumentRelation.target_id == str(target.id),
                DocumentRelation.status == "active",
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )


def _is_derived_flow_cache_change(target: Any, changed: set[str]) -> bool:
    """Identify cache-only updates on operational source lines."""
    fields = DERIVED_FLOW_CACHE_FIELDS.get(target.__table__.name)
    return bool(fields and changed and changed.issubset(fields))


@contextmanager
def stock_valuation_balance_transition(*layers: Any) -> Iterator[None]:
    """Authorize derived-balance updates for the supplied valuation layers only."""
    layer_ids = {str(getattr(layer, "id", "") or "") for layer in layers}
    layer_ids.discard("")
    if not layer_ids:
        raise ValueError(_("La transición de saldos de valoración requiere capas persistidas."))
    token = _STOCK_VALUATION_BALANCE_TRANSITION.set(_STOCK_VALUATION_BALANCE_TRANSITION.get().union(layer_ids))
    try:
        yield
    finally:
        _STOCK_VALUATION_BALANCE_TRANSITION.reset(token)


@contextmanager
def suppress_created_event(*documents: Any) -> Iterator[None]:
    """Suppress the automatic created audit event for the supplied new rows.

    Callers that emit a canonical ``log_create()`` event with additional context
    must wrap only the insert/flush of the row, so a single creation produces a
    single meaningful audit entry in both Desktop and Cloud.
    """
    suppressed = _SUPPRESSED_CREATED_EVENTS.get().union(id(document) for document in documents)
    token = _SUPPRESSED_CREATED_EVENTS.set(suppressed)
    try:
        yield
    finally:
        _SUPPRESSED_CREATED_EVENTS.reset(token)


@contextmanager
def balance_confirmation_response_transition(confirmation_id: str) -> Iterator[None]:
    """Authorize the first external response for one balance confirmation."""
    if not confirmation_id:
        raise ValueError("A balance confirmation response requires a document ID")
    allowed = _BALANCE_CONFIRMATION_RESPONSE_TRANSITION.get().union({str(confirmation_id)})
    token = _BALANCE_CONFIRMATION_RESPONSE_TRANSITION.set(frozenset(allowed))
    try:
        yield
    finally:
        _BALANCE_CONFIRMATION_RESPONSE_TRANSITION.reset(token)


def _enabled() -> bool:
    """Avoid Cloud checks for Desktop, test runs and engine work outside the app.

    The controls are active in production Cloud. Generic test runs operate with
    production services in process and would otherwise be blocked by the write
    guards during fixture setup or cleanup; the dedicated ICFR suite opts in
    explicitly through the ``INTERNAL_CONTROLS_ENFORCE`` configuration.
    """
    if not has_app_context() or is_desktop_mode():
        return False
    override = current_app.config.get("INTERNAL_CONTROLS_ENFORCE")
    if override is not None:
        return bool(override)
    return is_cloud_mode() and not current_app.config.get("TESTING", False)


def _structural_enabled() -> bool:
    """Return whether structural evidence guards are active for the app.

    La evidencia contable (ledgers, vínculos documentales y bitácoras de
    auditoría) es inmutable en ambos modos de operación: proteger solo Cloud
    dejaría expuesta la misma evidencia por la ruta Desktop. Se exceptúan las
    corridas fuera de la aplicación (sin contexto Flask) y las suites de
    prueba genéricas (``TESTING`` sin ``INTERNAL_CONTROLS_ENFORCE`` explícito),
    que necesitarían bloquear la siembra y limpieza de sus fixtures; las
    suites ICFR dedicadas optan explícitamente por esa configuración.
    """
    if not has_app_context():
        return False
    if current_app.config.get("TESTING", False) and current_app.config.get("INTERNAL_CONTROLS_ENFORCE") is None:
        return False
    return True


def _sensitive(target: Any) -> bool:
    """Select administrative/accounting configuration without collecting secrets."""
    if type(target).__name__ == "CacaoConfig":
        state = inspect(target)
        previous_key = _persisted_value(state, "key", target.key) if state.persistent else target.key
        return any(str(key or "").startswith(_SENSITIVE_CONFIG_PREFIXES) for key in (target.key, previous_key))
    return type(target).__name__ in SENSITIVE_MODELS


def _snapshot(target: Any, *, previous: bool = False) -> dict[str, Any]:
    """Capture mapped scalar values including old values for changed attributes."""
    state = inspect(target)
    result = {}
    for column in state.mapper.columns:
        if type(target).__name__ == "User" and column.key not in {"id", "user", "classification", "active", "company"}:
            continue
        history = state.attrs[column.key].history
        current = getattr(target, column.key)
        if previous and history.deleted:
            result[column.key] = history.deleted[0]
        elif previous and state.persistent and history.has_changes():
            result[column.key] = _persisted_value(state, column.key, current)
        else:
            result[column.key] = current
    return result


def _is_plain_bool(value: Any) -> bool:
    """Indica si el valor es un booleano real y no una expresión SQL."""
    return type(value) is bool


def _audit_values_equal(left: Any, right: Any) -> bool:
    """Compare snapshot values without evaluating SQL expressions as booleans."""
    comparison = left == right
    if _is_plain_bool(comparison):
        return comparison
    return json.dumps(left, default=_json_default, sort_keys=True, ensure_ascii=False) == json.dumps(
        right, default=_json_default, sort_keys=True, ensure_ascii=False
    )


def _audited_document(target: Any) -> bool:
    """Include operational documents and the legacy manual journal header."""
    return isinstance(target, DocBase) or target.__table__.name == "comprobante_contable"


def _flow_evidence(target: Any) -> bool:
    """Identify documentary flow rows so their transitions are audited."""
    return target.__table__.name in FLOW_EVIDENCE_TRANSITIONS


def _stamp_preparer(mapper: Any, connection: Any, target: Any) -> None:
    """Persist maker identity before insert or a financial draft modification."""
    del mapper, connection
    if not _enabled() or not _audited_document(target):
        return
    actor_id, _actor_name = current_audit_actor()
    if actor_id is None:
        return
    state = inspect(target)
    if not state.persistent:
        if not target.created_by:
            target.created_by = actor_id
        return
    changed = {attr.key for attr in state.attrs if attr.history.has_changes()}
    if changed.difference(MUTABLE_STATE):
        target.modified_by = actor_id


def _config_company(key: str, before: dict[str, Any] | None) -> str | None:
    """Keep the company scope when an approval configuration key is renamed."""
    for candidate in (key, (before or {}).get("key", "")):
        for prefix in ("approval_engine_enabled_", "approval_require_different_approver_"):
            if candidate.startswith(prefix):
                return candidate.removeprefix(prefix)
    return None


def _write_event(mapper: Any, connection: Any, target: Any, action: str) -> None:
    """Write through the flush connection so evidence shares the business commit."""
    del mapper
    if not _enabled() or not (_sensitive(target) or _audited_document(target) or _flow_evidence(target)):
        return
    before = _snapshot(target, previous=True) if action != "created" else None
    after = _snapshot(target) if action != "deleted" else None
    try:
        unchanged = before == after
    except TypeError:
        unchanged = json.dumps(before, default=_json_default, sort_keys=True, ensure_ascii=False) == json.dumps(
            after, default=_json_default, sort_keys=True, ensure_ascii=False
        )
    if unchanged:
        return
    actor_id, actor_name = current_audit_actor()
    company = getattr(target, "company", None) or getattr(target, "entity", None) or getattr(target, "company_code", None)
    if type(target).__name__ == "Entity":
        company = target.code
    company = company or getattr(target, "company_id", None)
    if type(target).__name__ == "CacaoConfig":
        company = _config_company(target.key, before)
    before_values = before or {}
    changes = {
        key: {"before": before_value, "after": after.get(key)}
        for key, before_value in before_values.items()
        if after is not None and not _audit_values_equal(before_value, after.get(key))
    }
    values: dict[str, Any] = {
        "id": obtiene_texto_unico(),
        "timestamp": None,
    }
    values.update(
        document_type=target.__table__.name,
        document_id=str(target.id),
        document_no=getattr(target, "document_no", None),
        company=company,
        action=action,
        actor_user_id=actor_id,
        actor_name=actor_name,
        source_module="internal_control",
        before_json=json.dumps(before, default=_json_default, ensure_ascii=False) if before else None,
        after_json=json.dumps(after, default=_json_default, ensure_ascii=False) if after else None,
        changes_json=json.dumps(changes, default=_json_default, ensure_ascii=False) if changes else None,
    )
    mcp_transaction, mcp_autoapprove = current_mcp_flags()
    values["mcp_transaction"] = mcp_transaction
    values["mcp_autoapprove"] = mcp_autoapprove
    from cacao_accounting.audit_chain import stamp_audit_values

    stamp_audit_values(connection, values)
    token = _AUDIT_TRAIL_INSERT_ACTIVE.set(True)
    try:
        connection.execute(AuditTrail.__table__.insert().values(**values))
    finally:
        _AUDIT_TRAIL_INSERT_ACTIVE.reset(token)


def _audit_insert(mapper: Any, connection: Any, target: Any) -> None:
    """Record a newly persisted sensitive object unless the caller logs it explicitly."""
    if id(target) in _SUPPRESSED_CREATED_EVENTS.get():
        return
    _write_event(mapper, connection, target, "created")


def _audit_update(mapper: Any, connection: Any, target: Any) -> None:
    """Record an updated sensitive object.

    Se emite en ``before_update`` para que el snapshot previo provenga del
    valor almacenado en la transacción (el UPDATE todavía no se ejecutó);
    ``after_update`` ya ve la fila nueva y el "antes" sería indistinguible.
    """
    _write_event(mapper, connection, target, "updated")


def _audit_delete(mapper: Any, connection: Any, target: Any) -> None:
    """Record a deleted assignment or configuration object."""
    _write_event(mapper, connection, target, "deleted")


def _persisted_value(state: Any, key: str, current: Any) -> Any:
    """Read the stored value, falling back to the database when history is unknown.

    After a commit the instance is expired and the default (non-active) history
    does not know the previous value. ``before_flush`` runs before the UPDATE is
    emitted, so the connection still holds the persisted value and the guard can
    tell a real change from an unknown baseline.
    """
    history = state.attrs[key].history
    if history.deleted:
        return history.deleted[0]
    session = state.session
    if session is None or not state.identity:
        return current
    table = state.mapper.local_table
    primary_key = state.mapper.primary_key[0]
    row = session.connection().execute(select(table.c[key]).where(primary_key == state.identity[0])).first()
    return row[0] if row is not None else current


def _posted(target: Any) -> bool:
    """Use persisted posting state, allowing initial document posting."""
    state = inspect(target)
    if not state.persistent:
        return False
    if isinstance(target, DocBase):
        return _persisted_value(state, "docstatus", target.docstatus) in (1, 2)
    if target.__table__.name == "comprobante_contable":
        status = _persisted_value(state, "status", target.status)
        applied_at = _persisted_value(state, "applied", target.applied)
        return bool(applied_at) or status in {"submitted", "cancelled"}
    return False


def _guard_lifecycle(target: Any) -> None:
    """Prevent restoring a posted document to draft to evade financial protection."""
    if not _posted(target):
        return
    if isinstance(target, DocBase) and target.docstatus == 0:
        raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))
    if target.__table__.name == "comprobante_contable" and target.status == "draft":
        raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))


def _guard_evidence_flush(session: Session) -> None:
    """Reject ORM rewrites and deletes of structural evidence in both modes.

    Los mapper-level guards ya protegen los modelos del ledger sin importar el
    modo; aquí se cubren las bitácoras de auditoría y los vínculos del flujo
    documental, que solo tenían la capa Cloud de ``_guard_flush``.
    """
    if not _structural_enabled():
        return
    for target in session.new:
        _guard_new_evidence(target)
    for target in set(session.dirty).union(session.deleted):
        table = target.__table__.name
        if table == "balance_confirmation":
            changed = {attr.key for attr in inspect(target).attrs if attr.history.has_changes()}
            _guard_balance_confirmation_flush(session, target, changed, target in session.deleted)
            continue
        if _enabled():
            continue
        if table not in EVIDENCE_TABLES and table not in FLOW_EVIDENCE_TABLES:
            continue
        changed = {attr.key for attr in inspect(target).attrs if attr.history.has_changes()}
        deleted = target in session.deleted
        if table in EVIDENCE_TABLES and (deleted or changed):
            raise ValueError(_(LA_EVIDENCIA_DE_AUDITORIA_ES_INMUTABLE))
        _guard_flow_evidence(target, table, changed, deleted)
        _guard_authorized_transition(target, table, changed)


def _guard_new_evidence(target: Any) -> None:
    """Require the corresponding service to authorize new evidence rows."""
    table = target.__table__.name
    if table == "payment_external_references" and (
        (id(target), str(target.payment_id)) not in _PAYMENT_EXTERNAL_REFERENCE_INSERT.get() or not target.created_by
    ):
        raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))
    if table == "petty_cash_replenishment_expense" and id(target) not in _PETTY_CASH_REPLENISHMENT_ASSOCIATION.get():
        raise ValueError(_("La relación de reposición requiere el servicio autorizado."))
    if table in ALLOCATION_EVIDENCE_TABLES and id(target) not in _FLOW_TRANSITION.get():
        raise ValueError(_("La evidencia de flujo requiere el servicio autorizado."))


def _guard_flush(session: Session, flush_context: Any, instances: Any) -> None:
    """Protect existing evidence and posted document financial values."""
    del flush_context, instances
    _guard_evidence_flush(session)
    if not _enabled():
        if _structural_enabled():
            _guard_desktop_financial_flush(session)
        return
    _guard_new_lines(session)
    for target in set(session.dirty).union(session.deleted):
        table = target.__table__.name
        changed = {attr.key for attr in inspect(target).attrs if attr.history.has_changes()}
        if table in EVIDENCE_TABLES and (target in session.deleted or changed):
            raise ValueError(_(LA_EVIDENCIA_DE_AUDITORIA_ES_INMUTABLE))
        _guard_sensitive_delete(target, target in session.deleted)
        _guard_flow_evidence(target, table, changed, target in session.deleted)
        _guard_approval_request(target, table, changed, target in session.deleted)
        _guard_authorized_transition(target, table, changed)
        _guard_lifecycle(target)
        if (
            _posted(target)
            and (target in session.deleted or changed.difference(MUTABLE_STATE))
            and not (target not in session.deleted and _is_authorized_sales_delivery_link(target, changed))
            and not (target not in session.deleted and _is_authorized_petty_cash_voucher_liquidation(target, changed))
            and not (target not in session.deleted and _is_authorized_petty_cash_voucher_cancellation(target, changed))
            and not (target not in session.deleted and _is_authorized_petty_cash_replenishment_transition(target, changed))
            and not (target not in session.deleted and _is_authorized_petty_cash_replenishment_settlement(target, changed))
            and not (target not in session.deleted and _is_authorized_landed_cost_estimate_discard(target, changed))
        ):
            raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))
        _guard_line(session, target, changed)


def _guard_desktop_financial_flush(session: Session) -> None:
    """Keep posted documents and their lines immutable in Desktop as in Cloud."""
    _guard_new_lines(session)
    for target in set(session.dirty).union(session.deleted):
        changed = {attr.key for attr in inspect(target).attrs if attr.history.has_changes()}
        deleted = target in session.deleted
        _guard_lifecycle(target)
        if (
            _posted(target)
            and (deleted or changed.difference(MUTABLE_STATE))
            and not (not deleted and _is_authorized_sales_delivery_link(target, changed))
            and not (not deleted and _is_authorized_petty_cash_voucher_liquidation(target, changed))
            and not (not deleted and _is_authorized_petty_cash_voucher_cancellation(target, changed))
            and not (not deleted and _is_authorized_petty_cash_replenishment_transition(target, changed))
            and not (not deleted and _is_authorized_petty_cash_replenishment_settlement(target, changed))
            and not (not deleted and _is_authorized_landed_cost_estimate_discard(target, changed))
        ):
            raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))
        _guard_line(session, target, changed)


def _is_currently_posted(target: Any) -> bool:
    """Return whether a document is currently in its posted state."""
    if isinstance(target, DocBase):
        return target.docstatus == 1
    return target.__table__.name == "comprobante_contable" and (bool(target.applied) or target.status == "submitted")


def _remember_posted_document(target: Any) -> None:
    """Allow child rows only while their parent is posted in this transaction."""
    session = object_session(target)
    if session is None or not _is_currently_posted(target):
        return
    posted = session.info.setdefault(_POSTED_DOCUMENTS_IN_TRANSACTION, set())
    posted.add((target.__table__.name, str(target.id)))


def _remember_inserted_posted_document(mapper: Any, connection: Any, target: Any) -> None:
    """Remember a document created already posted for its initial atomic write."""
    del mapper, connection
    _remember_posted_document(target)


@contextmanager
def authorized_posting() -> Iterator[None]:
    """Autoriza únicamente las escrituras internas del servicio de posting.

    El allowance de líneas de un documento posteado no se concede por una
    transición ORM arbitraria: solo mientras el servicio de posting ejecuta
    su unidad de trabajo. Fuera del alcance, cualquier draft→posted por ORM
    queda sin permiso y las líneas siguen protegidas (#1877).
    """
    token = _POSTING_AUTHORIZATION.set(True)
    try:
        yield
    finally:
        _POSTING_AUTHORIZATION.reset(token)
        # #1877: el permiso de líneas termina con el scope de posting, no con
        # la transacción exterior; así no sobrevive a un flush externo antes
        # del commit. Los scopes anidados no limpian el permiso del padre.
        if not _POSTING_AUTHORIZATION.get():
            database.session.info.pop(_POSTED_DOCUMENTS_IN_TRANSACTION, None)


def _remember_document_posting_transition(mapper: Any, connection: Any, target: Any) -> None:
    """Remember a draft-to-posted transition inside an authorized posting scope."""
    del mapper, connection
    if not _POSTING_AUTHORIZATION.get():
        return
    if _is_currently_posted(target) and not _posted(target):
        _remember_posted_document(target)


def _clear_transaction_posted_documents(session: Session, transaction: Any) -> None:
    """Clear posting allowances after the outer database transaction ends."""
    if transaction.parent is None:
        session.info.pop(_POSTED_DOCUMENTS_IN_TRANSACTION, None)
        session.info.pop("icfr_balance_confirmation_creation_ids", None)


def _posted_in_current_transaction(session: Session, target: Any) -> bool:
    """Return whether this header was created or posted in the active transaction."""
    if not _is_currently_posted(target):
        return False
    posted = session.info.get(_POSTED_DOCUMENTS_IN_TRANSACTION, set())
    return (target.__table__.name, str(target.id)) in posted


def _guard_approval_request(target: Any, table: str, changed: set[str], deleted: bool) -> None:
    """Protect immutable approval evidence fields from ORM changes."""
    del target
    if table == "approval_request" and (deleted or changed.intersection(PROTECTED_REQUEST_FIELDS)):
        raise ValueError(_(LA_EVIDENCIA_DE_AUDITORIA_ES_INMUTABLE))


def _guard_sensitive_delete(target: Any, deleted: bool) -> None:
    """Reject sensitive ORM deletion except for an explicit company-access change."""
    if not deleted or not _is_sensitive_table(target.__table__.name):
        return
    if isinstance(target, UserCompanyAccess) and id(target) in _USER_COMPANY_ACCESS_TRANSITION.get():
        return
    if target.__table__.name == "roles_access" and id(target) in _ROLE_ACCESS_TRANSITION.get():
        return
    raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))


def _guard_authorized_transition(target: Any, table: str, changed: set[str]) -> None:
    """Require service scopes for approval and document-flow transitions."""
    if table == "approval_request" and changed.intersection({"status", "current_level"}):
        if id(target) not in _APPROVAL_TRANSITION.get():
            raise ValueError(_("Las transiciones requieren el servicio autorizado."))
    if table in FLOW_EVIDENCE_TRANSITIONS and changed.intersection(FLOW_EVIDENCE_TRANSITIONS[table]):
        if id(target) not in _FLOW_TRANSITION.get():
            raise ValueError(_("Las transiciones documentales requieren el servicio autorizado."))


def _guard_balance_confirmation_flush(session: Session, target: Any, changed: set[str], deleted: bool) -> None:
    """Preserve confirmation snapshots and allow a single authorized response."""
    creation_ids = session.info.get("icfr_balance_confirmation_creation_ids", set())
    if not deleted and changed == {"document_no"} and str(target.id) in creation_ids:
        return
    if deleted or changed.intersection(BALANCE_CONFIRMATION_SNAPSHOT_FIELDS):
        raise ValueError(_("La evidencia de confirmación de saldos es inmutable."))
    response_fields_changed = bool(changed.intersection(BALANCE_CONFIRMATION_RESPONSE_FIELDS))
    terminal_response = "status" in changed and target.status in {"confirmed", "disputed"}
    if not response_fields_changed and not terminal_response:
        return
    if str(target.id) not in _BALANCE_CONFIRMATION_RESPONSE_TRANSITION.get():
        raise ValueError(_("La respuesta externa requiere el servicio autorizado."))
    if (
        target.response_type not in {"confirmed", "disputed"}
        or target.status != target.response_type
        or target.responded_at is None
    ):
        raise ValueError(_("La respuesta externa debe registrarse completa en una sola transición."))
    if not _balance_confirmation_response_is_new(session.connection(), str(target.id)):
        raise ValueError(_("La respuesta externa ya está registrada y no se puede reescribir."))


def _balance_confirmation_response_is_new(connection: Any, confirmation_id: str) -> bool:
    """Check that no response evidence has already been stored for this row."""
    from cacao_accounting.database import BalanceConfirmation

    previous = connection.execute(
        select(BalanceConfirmation.response_type, BalanceConfirmation.responded_at).where(
            BalanceConfirmation.id == confirmation_id
        )
    ).first()
    return previous is not None and previous.response_type is None and previous.responded_at is None


def _guard_flow_evidence(target: Any, table: str, changed: set[str], deleted: bool) -> None:
    """Reject Evidence-field rewrites and deletes of document flow links."""
    transitions = FLOW_EVIDENCE_TRANSITIONS.get(table)
    if transitions is None:
        return
    if deleted or (changed and changed - transitions - FLOW_PROVIDER_STAMPS):
        raise ValueError(_("Los vínculos documentales son inmutables; registre una relación nueva."))
    if table == "document_relation" and "status" in changed:
        previous = _persisted_value(inspect(target), "status", target.status)
        if previous != "active" and target.status == "active":
            raise ValueError(_("Una relación revertida no se reactiva; registre una relación nueva."))


def _allow_new_line_under_posted_parent(session: Session, target: Any, parent: Any) -> bool:
    """Allow only append-only references or same-transaction posted lines."""
    from cacao_accounting.database import PaymentEntry, PaymentExternalReference

    if isinstance(target, PaymentExternalReference) and isinstance(parent, PaymentEntry):
        return (
            parent.docstatus == 1
            and str(target.payment_id) == str(parent.id)
            and (id(target), str(parent.id)) in _PAYMENT_EXTERNAL_REFERENCE_INSERT.get()
        )
    if _is_posted_advance_reference(target, parent) or _is_authorized_payment_reconciliation_reference(target, parent):
        return True
    if _sourcing_link_is_authorized(target.__table__.name, target):
        return True
    if _is_reconciliation_for_current_invoice_posting(session, target, parent):
        return True
    if getattr(target, "is_reversal", False) and _is_valid_reversal_line(session, target, parent):
        # Un contraasiento nuevo no reescribe evidencia: revierte una línea
        # posteada del mismo documento y queda enlazado por `reversal_of`.
        return True
    return _posted_in_current_transaction(session, parent) and target.__table__.name != "payment_reference"


def _current_reconciliation_invoice(session: Session, target: Any) -> tuple[Any, str] | None:
    """Resolve the invoice being posted for an authorized match insert."""
    from cacao_accounting.database import PurchaseInvoice, PurchaseReconciliation

    if not _POSTING_AUTHORIZATION.get() or not isinstance(target, PurchaseReconciliation):
        return None
    invoice_id = str(getattr(target, "purchase_invoice_id", None) or "")
    if not invoice_id:
        return None
    invoice = session.get(PurchaseInvoice, invoice_id)
    if (
        invoice is None
        or str(invoice.company or "") != str(target.company or "")
        or not _posted_in_current_transaction(session, invoice)
    ):
        return None
    return invoice, str(invoice.purchase_receipt_id or "")


def _reconciliation_receipt(
    session: Session,
    invoice: Any,
    target: Any,
    invoice_receipt_id: str,
) -> tuple[bool, Any | None]:
    """Resolve and validate the receipt branch of the match row."""
    from cacao_accounting.database import DocumentRelation, PurchaseReceipt

    receipt_id = str(getattr(target, "purchase_receipt_id", None) or "")
    raw_matching_type = getattr(target, "matching_type", None)
    matching_type = str(getattr(raw_matching_type, "value", raw_matching_type) or "")
    if not receipt_id:
        if matching_type == "3-way":
            return (_invoice_has_linked_receipt(session, invoice), None)
        if matching_type != "2-way":
            return False, None
        if not invoice_receipt_id:
            return True, None
        receipt = _two_way_source_receipt(session, invoice, invoice_receipt_id)
        if receipt is None:
            return False, None
        return True, receipt
    if matching_type != "3-way":
        return False, None
    receipt = session.get(PurchaseReceipt, receipt_id)
    if receipt is None or str(receipt.company or "") != str(invoice.company or ""):
        return False, None
    linked_receipt_ids = {
        str(source_id)
        for source_id in session.execute(
            select(DocumentRelation.source_id).where(
                DocumentRelation.source_type == "purchase_receipt",
                DocumentRelation.target_type == "purchase_invoice",
                DocumentRelation.target_id == invoice.id,
                DocumentRelation.status == "active",
            )
        ).scalars()
        if source_id
    }
    if invoice_receipt_id:
        linked_receipt_ids.add(invoice_receipt_id)
    if str(receipt_id) not in linked_receipt_ids:
        return False, None
    return True, receipt


def _invoice_has_linked_receipt(session: Session, invoice: Any) -> bool:
    """Check that a 3-way invoice keeps at least one linked receipt."""
    from cacao_accounting.database import DocumentRelation, PurchaseReceipt

    if getattr(invoice, "purchase_receipt_id", None) and session.get(PurchaseReceipt, str(invoice.purchase_receipt_id)):
        return True
    return (
        session.execute(
            select(DocumentRelation.id).where(
                DocumentRelation.source_type == "purchase_receipt",
                DocumentRelation.target_type == "purchase_invoice",
                DocumentRelation.target_id == str(invoice.id),
                DocumentRelation.status == "active",
            )
        ).first()
        is not None
    )


def _two_way_source_receipt(session: Session, invoice: Any, receipt_id: str) -> Any | None:
    """Validate the optional source receipt retained by a 2-way invoice."""
    from cacao_accounting.database import PurchaseReceipt

    receipt = session.get(PurchaseReceipt, receipt_id)
    if receipt is None or str(receipt.company or "") != str(invoice.company or ""):
        return None
    receipt_order_id = str(getattr(receipt, "purchase_order_id", None) or "")
    invoice_order_id = str(getattr(invoice, "purchase_order_id", None) or "")
    if not receipt_order_id or (invoice_order_id and invoice_order_id != receipt_order_id):
        return None
    return receipt


def _reconciliation_posting_documents(session: Session, target: Any) -> tuple[Any, Any | None] | None:
    """Resolve the invoice (and optional receipt) authorized for a match insert."""
    resolved = _current_reconciliation_invoice(session, target)
    if resolved is None:
        return None
    invoice, invoice_receipt_id = resolved
    valid, receipt = _reconciliation_receipt(session, invoice, target, invoice_receipt_id)
    if not valid:
        return None
    return invoice, receipt


def _reconciliation_order_matches(invoice: Any, receipt: Any | None, target: Any, parent: Any) -> bool:
    """Check the match row against the exact order linked by its documents."""
    order_ids = {str(invoice.purchase_order_id or "")}
    if receipt is not None:
        order_ids.add(str(receipt.purchase_order_id or ""))
    order_ids.discard("")
    return bool(order_ids and str(target.purchase_order_id or "") == str(parent.id) and str(parent.id) in order_ids)


def _is_reconciliation_for_current_invoice_posting(session: Session, target: Any, parent: Any) -> bool:
    """Allow its append-only match row under the exact documents being posted.

    Cubre matching 3-way (factura + recepcion posteadas) y 2-way (factura contra
    una OC posteada). Si una factura 2-way conserva su recepcion de origen,
    esta debe pertenecer a la misma OC, pero no se usa como destino del match.
    La fila solo puede insertarse durante el posting de su propia factura y
    contra el documento exacto ya vinculado; fuera de ese scope los inserts
    bajo padres posteados siguen rechazados.
    """
    from cacao_accounting.database import PurchaseInvoice, PurchaseOrder, PurchaseReceipt

    documents = _reconciliation_posting_documents(session, target)
    if documents is None:
        return False
    invoice, receipt = documents
    if isinstance(parent, PurchaseInvoice):
        return str(parent.id) == str(invoice.id)
    if isinstance(parent, PurchaseReceipt):
        return bool(target.purchase_receipt_id) and receipt is not None and str(parent.id) == str(receipt.id)
    if not isinstance(parent, PurchaseOrder):
        return False
    return _reconciliation_order_matches(invoice, receipt, target, parent)


def _is_valid_reversal_line(session: Session, target: Any, parent: Any) -> bool:
    """Validate that a new reversal points to an unreversed line of this parent."""
    reversal_id = getattr(target, "reversal_of", None)
    if not reversal_id:
        return False
    original = session.get(type(target), reversal_id)
    if original is None:
        return False
    parent_id = str(getattr(parent, "id", ""))
    same_parent = any(
        parent_class is type(parent) and str(parent_pk) == parent_id for parent_class, parent_pk in _line_parents(original)
    )
    if not same_parent:
        return False
    for pending in session.new:
        if pending is target or type(pending) is not type(target):
            continue
        if str(getattr(pending, "reversal_of", "")) == str(reversal_id):
            return False
    existing = (
        session.connection().execute(select(type(target).id).where(type(target).reversal_of == reversal_id).limit(1)).first()
    )
    return existing is None


def _guard_new_sourcing_row(target: Any) -> bool:
    """Validate a new sourcing row against the exact audited roots."""
    if target.__table__.name not in SOURCING_LINK_TABLES or not _SOURCING_LINK_TRANSITION.get():
        return False
    if not _sourcing_link_is_authorized(target.__table__.name, target):
        raise ValueError(_(VINCULOS_ABASTECIMIENTO_SOLO_SERVICIO_AUDITADO))
    return True


def _skip_new_line_guard(target: Any) -> bool:
    """Return whether a new row is an authorized association or document header."""
    if target.__table__.name == "petty_cash_replenishment_expense":
        return id(target) in _PETTY_CASH_REPLENISHMENT_ASSOCIATION.get()
    return _guard_new_sourcing_row(target) or _audited_document(target)


def _guard_new_lines(session: Session) -> None:
    """Reject additional documentary lines after their header is posted."""
    for target in session.new:
        if _skip_new_line_guard(target):
            continue
        for parent_class, parent_id in _line_parents(target):
            parent = session.get(parent_class, parent_id)
            if parent is None:
                continue
            if not _posted(parent):
                _stamp_line_editor(parent)
                continue
            if _allow_new_line_under_posted_parent(session, target, parent):
                continue
            raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))


def _is_posted_advance_reference(target: Any, parent: Any) -> bool:
    """Allow the supported later allocation of a posted advance payment."""
    from cacao_accounting.database import PaymentEntry, PaymentReference

    return (
        isinstance(target, PaymentReference)
        and isinstance(parent, PaymentEntry)
        and parent.docstatus == 1
        and parent.is_advance
    )


def _is_authorized_payment_reconciliation_reference(target: Any, parent: Any) -> bool:
    """Allow a late reference only for the exact payment authorized by the service."""
    from cacao_accounting.database import PaymentEntry, PaymentReference

    return (
        isinstance(target, PaymentReference)
        and isinstance(parent, PaymentEntry)
        and str(parent.id) in _PAYMENT_RECONCILIATION_TRANSITION.get()
    )


def _guard_line(session: Session, target: Any, changed: set[str]) -> None:
    """Protect existing financial lines through their mapped parent foreign key."""
    if target.__table__.name in LEDGER_TABLES and "is_cancelled" in changed and not _ledger_cancellation_is_authorized(target):
        raise ValueError(_("La cancelación del ledger debe realizarse mediante el servicio auditado."))
    if target.__table__.name == "ar_ap_open_item":
        if target in session.deleted:
            raise ValueError(_(PARTIDAS_ABIERTAS_NO_SE_ELIMINAN))
        if changed - OPEN_ITEM_MUTABLE_FIELDS:
            raise ValueError(_(IDENTIDAD_DE_PARTIDA_ABIERTA_INMUTABLE))
    if _audited_document(target):
        return
    if changed.issubset(MUTABLE_STATE) and target not in session.deleted:
        return
    if (
        target.__table__.name == "bank_transaction"
        and changed
        and changed.issubset({"payment_entry_id", "is_reconciled"})
        and id(target) in _BANK_RECONCILIATION_TRANSITION.get()
    ):
        return
    if target.__table__.name == "bank_transaction":
        if changed.intersection({"payment_entry_id", "is_reconciled"}):
            raise ValueError(_("Los vínculos de conciliación bancaria requieren el servicio autorizado."))
        if target in session.deleted or _has_bank_reconciliation_evidence(session, target):
            raise ValueError(_("Los datos financieros conciliados son inmutables."))
    if target not in session.deleted and _is_derived_flow_cache_change(target, changed):
        return
    _guard_line_parents(session, target)


def _guard_line_parents(session: Session, target: Any) -> None:
    """Rechaza mutaciones de líneas cuyo padre ya está posteado (#1877).

    Las escrituras internas de la transacción de posting (p.ej. las
    actualizaciones de snapshots de conciliación de inventario) quedan
    permitidas mientras la transacción dura; al terminar, el permiso se
    desactiva y las líneas se protegen contra edición externa.
    """
    if target.__table__.name in SOURCING_LINK_TABLES:
        if _sourcing_link_is_authorized(target.__table__.name, target):
            return
        if _SOURCING_LINK_TRANSITION.get():
            raise ValueError(_(VINCULOS_ABASTECIMIENTO_SOLO_SERVICIO_AUDITADO))
    for parent_class, parent_id in _line_parents(target):
        parent = session.get(parent_class, parent_id)
        if parent is None:
            continue
        if not _posted(parent):
            _stamp_line_editor(parent)
            continue
        if _posted_in_current_transaction(session, parent):
            continue
        raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))


def _has_bank_reconciliation_evidence(session: Session, target: Any) -> bool:
    """Check whether an imported bank row has ever been reconciled."""
    if _persisted_value(inspect(target), "is_reconciled", target.is_reconciled):
        return True
    from cacao_accounting.database import ReconciliationItem

    return (
        session.execute(
            select(ReconciliationItem.id)
            .where(
                or_(
                    and_(
                        ReconciliationItem.source_type == "bank_transaction",
                        ReconciliationItem.source_id == target.id,
                    ),
                    and_(
                        ReconciliationItem.reference_type == "bank_transaction",
                        ReconciliationItem.reference_id == target.id,
                    ),
                )
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )


def _stamp_line_editor(parent: Any) -> None:
    """Treat draft financial line changes as edits by the current maker."""
    actor_id, _actor_name = current_audit_actor()
    if actor_id is not None:
        parent.modified_by = actor_id


POLYMORPHIC_EVIDENCE_TABLES = frozenset({"document_tax_summary", "document_tax_line", "landed_cost_allocation"})

# Structural, mode-agnostic evidence: audit writes, ledger lines and the
# documentary flow links that downstream reports reconcile against never
# accept UPDATE/DELETE from application code, whatever the runtime mode
# (Desktop assumes the same guarantees as Cloud; these structural guards
# are independent of the Cloud INTERNAL_CONTROLS process-wide workflow
# controls, which additionally demand audited service scopes).
STRUCTURAL_EVIDENCE_TABLES = frozenset(
    EVIDENCE_TABLES.union(
        LEDGER_TABLES,
        FLOW_EVIDENCE_TABLES,
        POLYMORPHIC_EVIDENCE_TABLES,
        STOCK_VALUATION_TABLES,
        {"balance_confirmation"},
    )
)


def _field_values(target: Any, key: str) -> tuple[Any, ...]:
    """Return current and persisted values for a mapped relationship field."""
    current = getattr(target, key, None)
    state = inspect(target)
    if not state.persistent:
        return (current,)
    persisted = _persisted_value(state, key, current)
    return (current,) if current == persisted else (current, persisted)


def _polymorphic_document_parent(document_type: Any, document_id: Any) -> tuple[Any, str] | None:
    """Resolve a registered polymorphic document identity to its header model."""
    if not document_type or not document_id:
        return None
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES

    document = DOCUMENT_TYPES.get(str(document_type))
    if document is None:
        return None
    return document.header_model, str(document_id)


def _polymorphic_parents(target: Any) -> Iterator[tuple[Any, str]]:
    """Resolve the document referenced by ``document_type``/``document_id`` without a foreign key."""
    table = target.__table__.name
    if table == "document_tax_line":
        from cacao_accounting.database import DocumentTaxSummary

        session = object_session(target)
        if session is None:
            return
        parents: set[tuple[Any, str]] = set()
        for summary_id in _field_values(target, "document_tax_summary_id"):
            summary = session.get(DocumentTaxSummary, summary_id) if summary_id else None
            if summary is not None:
                parents.update(_polymorphic_parents(summary))
        yield from parents
        return
    elif table not in POLYMORPHIC_EVIDENCE_TABLES:
        return
    document_types = _field_values(target, "document_type")
    document_ids = _field_values(target, "document_id")
    pairs = {(document_types[0], document_ids[0])}
    if len(document_types) > 1 or len(document_ids) > 1:
        pairs.add((document_types[-1], document_ids[-1]))
    for document_type, document_id in pairs:
        parent = _polymorphic_document_parent(document_type, document_id)
        if parent is not None:
            yield parent


def _line_parents(target: Any) -> Iterator[tuple[Any, str]]:
    """Resolve financial headers, including the legacy journal detail link."""
    yield from _polymorphic_parents(target)
    if target.__table__.name == "comprobante_contable_detalle" and target.transaction_id:
        from cacao_accounting.database import ComprobanteContable

        yield ComprobanteContable, target.transaction_id
    for foreign_key in target.__table__.foreign_keys:
        parent_table = cast(Any, foreign_key.column.table)
        parent_cls = next(
            (m.class_ for m in cast(Any, database.Model).registry.mappers if m.local_table is parent_table), None
        )
        if parent_cls is None or not (issubclass(parent_cls, DocBase) or parent_table.name == "comprobante_contable"):
            continue
        for parent_id in _field_values(target, foreign_key.parent.key):
            if parent_id is not None:
                yield parent_cls, parent_id


def _document_parent_tables() -> dict[str, Any]:
    """Return mapped document headers and the legacy accounting journal."""
    return {
        mapper.local_table.name: mapper.local_table
        for mapper in cast(Any, database.Model).registry.mappers
        if issubclass(mapper.class_, DocBase) or mapper.local_table.name == "comprobante_contable"
    }


def _financial_child_tables() -> set[str]:
    """Return mapped tables with a foreign key to a document header."""
    parents = _document_parent_tables()
    return {
        mapper.local_table.name
        for mapper in cast(Any, database.Model).registry.mappers
        if any(key.column.table.name in parents for key in mapper.local_table.foreign_keys)
    }


def _raw_sql_protected_tables() -> set[str]:
    """Collect tables that textual SQL cannot mutate directly."""
    protected = set(EVIDENCE_TABLES).union(
        LEDGER_TABLES,
        FLOW_EVIDENCE_TABLES,
        POLYMORPHIC_EVIDENCE_TABLES,
        STOCK_VALUATION_TABLES,
        _financial_child_tables(),
        {"approval_request", "cacao_config"},
    )
    protected.update(
        mapper.local_table.name
        for mapper in cast(Any, database.Model).registry.mappers
        if mapper.class_.__name__ in SENSITIVE_MODELS or issubclass(mapper.class_, DocBase)
    )
    return protected


def _guard_raw_sql(connection: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: Any) -> None:
    """Reject textual writes that cannot participate in mapped evidence controls."""
    del cursor, parameters, executemany
    if context.compiled is not None and isinstance(context.compiled.statement, (Insert, Update, Delete)):
        return
    if raw_sql_mutates_protected_table(statement, STRUCTURAL_EVIDENCE_TABLES, connection.dialect.name):
        raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))
    financial_runtime_tables = set(_document_parent_tables()).union(_financial_child_tables(), {"ar_ap_open_item"})
    if raw_sql_mutates_protected_table(statement, financial_runtime_tables, connection.dialect.name):
        raise ValueError(_("Los cambios financieros deben realizarse mediante el servicio autorizado."))
    if not _enabled():
        return
    if raw_sql_mutates_protected_table(statement, _raw_sql_protected_tables(), connection.dialect.name):
        raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))


def _guard_bulk(connection: Any, clause: Any, multiparams: Any, params: Any, execution_options: Any) -> None:
    """Reject evidence SQL mutations, including Core and ORM bulk statements."""
    if not _enabled() and not _structural_enabled():
        return
    table_name = getattr(getattr(clause, "table", None), "name", None)
    if _is_orm_unit_of_work(execution_options, table_name):
        return
    if table_name in SOURCING_LINK_TABLES and _require_sourcing_scope(connection, clause, multiparams, params):
        return
    if isinstance(clause, Insert):
        _guard_bulk_insert_statement(connection, clause, multiparams, params, table_name)
        return
    if not isinstance(clause, (Update, Delete)):
        return
    _guard_bulk_update_statement(connection, clause, multiparams, params, table_name)


def _guard_bulk_insert_statement(
    connection: Any, clause: Insert, multiparams: Any, params: Any, table_name: str | None
) -> None:
    """Route bulk inserts through the appropriate desktop or cloud controls."""
    if table_name == "audit_trail" and _AUDIT_TRAIL_INSERT_ACTIVE.get():
        return
    if table_name in STRUCTURAL_EVIDENCE_TABLES:
        raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))
    if _enabled() or _is_financial_runtime_table(table_name):
        _guard_bulk_insert(connection, clause, multiparams, params, table_name)


def _guard_bulk_update_statement(connection: Any, clause: Any, multiparams: Any, params: Any, table_name: str | None) -> None:
    """Protect evidence writes and posted documents for bulk update/delete."""
    if table_name == "ar_ap_open_item":
        _reject_open_item_original_amount(getattr(clause, "table", None), clause, multiparams, params)
    if table_name == "balance_confirmation":
        _guard_balance_confirmation_statement(connection, clause, multiparams, params)
        return
    if table_name in STOCK_VALUATION_TABLES:
        _guard_stock_valuation_statement(clause, multiparams, params)
        return
    if table_name in POLYMORPHIC_EVIDENCE_TABLES:
        raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))
    if table_name in LEDGER_TABLES:
        _guard_ledger_statement(clause, multiparams, params)
    if table_name in FLOW_EVIDENCE_TABLES:
        _guard_flow_evidence_statement(clause, multiparams, params)
    if table_name in EVIDENCE_TABLES:
        raise ValueError(_(LA_EVIDENCIA_DE_AUDITORIA_ES_INMUTABLE))
    if _enabled() or _is_financial_runtime_table(table_name):
        _guard_bulk_update(connection, clause, multiparams, params, table_name)


def _is_financial_runtime_table(table_name: str | None) -> bool:
    """Return whether a table is a document header or its financial detail."""
    return (
        table_name == "ar_ap_open_item" or table_name in _document_parent_tables() or table_name in _financial_child_tables()
    )


def _guard_balance_confirmation_statement(connection: Any, clause: Any, multiparams: Any, params: Any) -> None:
    """Reject bulk deletion and direct rewrites of balance confirmation evidence."""
    from cacao_accounting.database import BalanceConfirmation

    if isinstance(clause, Delete):
        raise ValueError(_("La evidencia de confirmación de saldos no se elimina."))
    changed = _statement_changed_values(clause, multiparams, params, BalanceConfirmation.__table__)
    if changed.keys() & BALANCE_CONFIRMATION_SNAPSHOT_FIELDS:
        raise ValueError(_("La instantánea de confirmación de saldos es inmutable."))
    response_fields_changed = bool(changed.keys() & BALANCE_CONFIRMATION_RESPONSE_FIELDS)
    terminal_response = changed.get("status") in {"confirmed", "disputed"}
    if not response_fields_changed and not terminal_response:
        return
    authorized_ids = _BALANCE_CONFIRMATION_RESPONSE_TRANSITION.get()
    authorized_id = next(
        (
            candidate
            for candidate in authorized_ids
            if _balance_confirmation_statement_targets(clause, candidate)
            and _balance_confirmation_response_is_new(connection, candidate)
        ),
        None,
    )
    if (
        authorized_id is None
        or not changed.keys() <= BALANCE_CONFIRMATION_RESPONSE_FIELDS.union({"status"})
        or changed.get("response_type") not in {"confirmed", "disputed"}
        or changed.get("responded_at") is None
        or changed.get("status") != changed.get("response_type")
        or not _balance_confirmation_statement_targets(clause, authorized_id)
        or not _balance_confirmation_response_is_new(connection, authorized_id)
    ):
        raise ValueError(_("La respuesta externa requiere una transición autorizada e inmutable."))


def _balance_confirmation_statement_targets(clause: Any, confirmation_id: str) -> bool:
    """Require the response UPDATE to target its authorized confirmation ID."""
    return any(
        isinstance(criterion, BinaryExpression)
        and getattr(criterion.left, "key", None) == "id"
        and criterion.operator is operators.eq
        and str(getattr(criterion.right, "value", "")) == confirmation_id
        for criterion in getattr(clause, "_where_criteria", ())
    )


def _guard_bulk_insert(connection: Any, clause: Insert, multiparams: Any, params: Any, table_name: str | None) -> None:
    """Protect direct Core inserts to audit, ledger and document tables."""
    if table_name == "audit_trail" and _AUDIT_TRAIL_INSERT_ACTIVE.get():
        return
    if table_name == "cacao_config" and _config_insert_is_authorized(clause, multiparams, params):
        return
    if table_name == "payment_reference" and _payment_reference_insert_is_authorized(clause, multiparams, params):
        return
    protected_tables = EVIDENCE_TABLES.union(
        LEDGER_TABLES,
        FLOW_EVIDENCE_TABLES,
        POLYMORPHIC_EVIDENCE_TABLES,
        {"payment_reference", "approval_request", "cacao_config"},
        _document_parent_tables(),
    )
    if table_name in protected_tables or _is_sensitive_table(table_name):
        raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))
    if table_name in _financial_child_tables():
        _guard_core_financial_insert(connection, clause, multiparams, params)
        return
    if table_name in _raw_sql_protected_tables():
        raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))


def _payment_reference_insert_is_authorized(clause: Any, multiparams: Any, params: Any) -> bool:
    """Allow the append-only reference created by the audited payment scope."""
    allowed_payments = _PAYMENT_RECONCILIATION_TRANSITION.get()
    if not allowed_payments:
        return False
    rows = _core_insert_rows(clause, multiparams, params)
    if not rows:
        return False
    return all(str(row.get("payment_id") or "") in allowed_payments for row in rows)


def _config_insert_is_authorized(clause: Any, multiparams: Any, params: Any) -> bool:
    """Allow only config keys explicitly authorized by the audited writer."""
    allowed = _CONFIG_VALUE_TRANSITION.get()
    if not allowed:
        return False
    table = getattr(clause, "table", None)
    if table is None or table.name != "cacao_config":
        return False
    keys: set[str] = set()
    for group in _parameter_sets(multiparams, params):
        values = _statement_values_for_parameters(clause, group, table)
        key = values.get("key")
        if key is not None:
            keys.add(str(key))
    return bool(keys) and keys.issubset(allowed)


def _guard_bulk_update(
    connection: Any, clause: Update | Delete, multiparams: Any, params: Any, table_name: str | None
) -> None:
    """Protect direct Core updates and deletes from rewriting evidence."""
    if table_name == "bank_transaction":
        _guard_bank_transaction_statement(connection, clause, multiparams, params)
    if table_name in POLYMORPHIC_EVIDENCE_TABLES:
        raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))
    if table_name in _financial_child_tables() or table_name in _document_parent_tables():
        _guard_core_financial_write(connection, clause, multiparams, params)
    if table_name in LEDGER_TABLES:
        _guard_ledger_statement(clause, multiparams, params)
    if table_name in FLOW_EVIDENCE_TABLES:
        _guard_flow_evidence_statement(clause, multiparams, params)
    if table_name in EVIDENCE_TABLES:
        raise ValueError(_(LA_EVIDENCIA_DE_AUDITORIA_ES_INMUTABLE))
    if table_name == "approval_request":
        _guard_approval_request_statement(clause, multiparams, params)
    if table_name == "cacao_config":
        _guard_cacao_config_statement(clause, multiparams, params)
    if _is_sensitive_table(table_name):
        raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))


def _guard_bank_transaction_statement(connection: Any, clause: Any, multiparams: Any, params: Any) -> None:
    """Protect reconciled bank evidence from direct Core or ORM bulk writes."""
    from cacao_accounting.database import ReconciliationItem

    table = clause.table
    if isinstance(clause, Update):
        changed = _statement_changed_values(clause, multiparams, params, table)
        if changed.keys() & {"payment_entry_id", "is_reconciled"}:
            raise ValueError(_("Los vínculos de conciliación bancaria requieren el servicio autorizado."))
    reconciliation_history = (
        select(ReconciliationItem.id)
        .where(
            or_(
                and_(
                    ReconciliationItem.source_type == "bank_transaction",
                    ReconciliationItem.source_id == table.c.id,
                ),
                and_(
                    ReconciliationItem.reference_type == "bank_transaction",
                    ReconciliationItem.reference_id == table.c.id,
                ),
            )
        )
        .exists()
    )
    protected = or_(table.c.is_reconciled.is_(True), reconciliation_history)
    query = select(1).select_from(table).where(*clause._where_criteria, protected).limit(1)
    for parameter_set in _parameter_sets(multiparams, params):
        if connection.execute(query, parameter_set).first() is not None:
            raise ValueError(_("Los datos financieros conciliados son inmutables."))


def _guard_flow_evidence_statement(clause: Any, multiparams: Any, params: Any) -> None:
    """Reject Core rewrites of documentary flow evidence fields."""
    if isinstance(clause, Delete):
        raise ValueError(_("La evidencia del flujo documental no se elimina; use una reversión documental."))
    changed = _statement_changed_values(clause, multiparams, params, clause.table)
    if changed:
        raise ValueError(_("Las transiciones documentales deben realizarse mediante el servicio auditado."))


_SENSITIVE_CONFIG_PREFIXES = ("approval_", "four_eyes_", "fiscal_", "accounting_", "site_logo")


def _guard_cacao_config_statement(clause: Any, multiparams: Any, params: Any) -> None:
    """Reject direct Core rewrites of key/value configuration.

    La identidad de la fila sensible vive en el WHERE, no en las columnas
    mutadas, así que el guard rechaza todo UPDATE Core directo: la
    configuración solo se edita por la ruta ORM auditada (el flush del
    unit-of-work queda exento por _is_orm_unit_of_work).
    """
    del clause, multiparams, params
    raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))


def _statement_changed_values(clause: Any, multiparams: Any, params: Any, table: Any) -> dict[str, Any]:
    """Map the mutated column keys of an Update to their bound values."""
    values = getattr(clause, "_values", None)
    ordered_values = getattr(clause, "_ordered_values", None)
    if ordered_values is not None:
        values = dict(ordered_values)
    if values is not None:
        bound_parameters = {key: value for group in _parameter_sets(multiparams, params) for key, value in group.items()}
        return {getattr(key, "key", key): _bound_value(value, bound_parameters) for key, value in values.items()}
    parameter_sets = _parameter_sets(multiparams, params)
    changed: dict[str, Any] = {}
    for group in parameter_sets:
        if group:
            changed.update({key: value for key, value in group.items() if key in table.c})
    return changed


def _bound_value(value: Any, parameters: dict[str, Any]) -> Any:
    """Resolve a SQLAlchemy bind parameter when its execution value is known."""
    bind_key = getattr(value, "key", None)
    if bind_key in parameters:
        return parameters[bind_key]
    return getattr(value, "value", value)


def _statement_values_for_parameters(clause: Any, parameters: dict[str, Any], table: Any) -> dict[str, Any]:
    """Resolve the changed fields for one Core execution parameter set."""
    values = getattr(clause, "_values", None)
    ordered_values = getattr(clause, "_ordered_values", None)
    if ordered_values is not None:
        values = dict(ordered_values)
    if values is not None:
        return {getattr(key, "key", key): _bound_value(value, parameters) for key, value in values.items()}
    return {key: value for key, value in parameters.items() if key in table.c}


def _parameter_sets(multiparams: Any, params: Any) -> list[dict[str, Any]]:
    """Normalize SQLAlchemy Core parameter forms for guard queries."""
    if isinstance(multiparams, dict):
        return [multiparams]
    if multiparams:
        if not all(isinstance(group, dict) for group in multiparams):
            raise ValueError(_("Los cambios financieros requieren parámetros nombrados."))
        return list(multiparams)
    return [params] if isinstance(params, dict) and params else [{}]


def _guard_core_financial_write(connection: Any, clause: Any, multiparams: Any, params: Any) -> None:
    """Apply posted-parent checks to direct Core updates and deletes."""
    table = clause.table
    if isinstance(clause, Update) and table.name == "petty_cash_reconciliation":
        parameter_sets = _parameter_sets(multiparams, params)
        if parameter_sets and all(
            _petty_cash_reconciliation_adjustment_statement_authorized(clause, row) for row in parameter_sets
        ):
            return
    if _require_sourcing_scope(connection, clause, multiparams, params):
        return
    _reject_open_item_original_amount(table, clause, multiparams, params)
    parents = _document_parent_tables()
    criterion = _bulk_posted_predicate(table, parents)
    if criterion is None:
        return
    query = select(1).select_from(table).where(*clause._where_criteria, criterion).limit(1)
    foreign_keys = {key.parent.key for key in table.foreign_keys if key.column.table.name in parents}
    for row in _parameter_sets(multiparams, params):
        if isinstance(clause, Update):
            changed = _statement_values_for_parameters(clause, row, table)
            if changed.keys() & foreign_keys:
                raise ValueError(_("Los vínculos financieros deben modificarse mediante el servicio auditado."))
            restores_draft = changed.get("docstatus") == 0 or changed.get("status") == "draft"
            if changed and changed.keys() <= MUTABLE_STATE and not restores_draft:
                continue
        if connection.execute(query, row).first() is not None:
            raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))


def _reject_open_item_original_amount(table: Any, clause: Any, multiparams: Any, params: Any) -> None:
    """Impide eliminar o reescribir la identidad de una partida abierta por Core/bulk."""
    if table.name != "ar_ap_open_item":
        return
    if isinstance(clause, Delete):
        raise ValueError(_(PARTIDAS_ABIERTAS_NO_SE_ELIMINAN))
    if not isinstance(clause, Update):
        return
    for row in _parameter_sets(multiparams, params):
        changed = _statement_values_for_parameters(clause, row, table)
        if changed.keys() - OPEN_ITEM_MUTABLE_FIELDS:
            raise ValueError(_(IDENTIDAD_DE_PARTIDA_ABIERTA_INMUTABLE))


def _normalized_values(values: Any, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
    """Convert Core insert keys and bind parameters to plain column values."""
    supplied = parameters or {}
    return {getattr(key, "key", key): _bound_value(value, supplied) for key, value in (values or {}).items()}


def _core_insert_rows(clause: Any, multiparams: Any, params: Any) -> list[dict[str, Any]]:
    """Extract literal INSERT rows needed to check their document parents."""
    inline_values = getattr(clause, "_values", None)
    parameter_sets = _parameter_sets(multiparams, params)
    rows = _multi_value_insert_rows(clause, inline_values, parameter_sets)
    if rows:
        return rows
    return _single_value_insert_rows(clause, inline_values, parameter_sets)


def _multi_value_insert_rows(clause: Any, inline_values: Any, parameter_sets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resolve SQLAlchemy INSERT statements with multiple inline rows."""
    rows: list[dict[str, Any]] = []
    for group in getattr(clause, "_multi_values", ()) or ():
        entries = group if isinstance(group, (list, tuple)) else (group,)
        for entry in entries:
            rows.extend(
                _merge_insert_values(inline_values, entry, parameter_set, clause.table) for parameter_set in parameter_sets
            )
    return rows


def _single_value_insert_rows(clause: Any, inline_values: Any, parameter_sets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resolve SQLAlchemy INSERT statements with execution-time row values."""
    rows = []
    for parameter_set in parameter_sets:
        values = _merge_insert_values(inline_values, None, parameter_set, clause.table)
        if values:
            rows.append(values)
    return rows


def _merge_insert_values(inline_values: Any, row_values: Any, parameters: dict[str, Any], table: Any) -> dict[str, Any]:
    """Merge inline and execution-time values for one inserted row."""
    values = _normalized_values(inline_values, parameters)
    values.update(_normalized_values(row_values, parameters))
    values.update({key: value for key, value in parameters.items() if key in table.c})
    return values


def _parent_is_posted(connection: Any, table: Any, parent_id: str) -> bool:
    """Check persisted document lifecycle state for a Core INSERT parent."""
    if "docstatus" in table.c:
        row = connection.execute(select(table.c.docstatus).where(table.c.id == parent_id)).first()
        return row is not None and row[0] in (1, 2)
    row = connection.execute(select(table.c.status, table.c.applied).where(table.c.id == parent_id)).first()
    return row is not None and (bool(row.applied) or row.status in {"submitted", "cancelled"})


def _guard_core_financial_insert(connection: Any, clause: Any, multiparams: Any, params: Any) -> None:
    """Reject Core inserts that append children to posted documents."""
    parents = _document_parent_tables()
    rows = _core_insert_rows(clause, multiparams, params)
    if not rows:
        raise ValueError(_(LAS_LINEAS_FINANCIERAS_DEBEN_REGISTRARSE_MEDIANT))
    for row in rows:
        _guard_core_insert_row(connection, clause.table, row, parents)


def _guard_core_insert_row(connection: Any, table: Any, row: dict[str, Any], parents: dict[str, Any]) -> None:
    """Reject a single Core INSERT row linked to posted financial evidence."""
    if table.name in SOURCING_LINK_TABLES and _SOURCING_LINK_TRANSITION.get():
        identities = _SOURCING_LINK_TRANSITION.get()
        if not any(str(row.get(field) or "") in identities for field in _SOURCING_LINK_PARENT_FIELDS):
            raise ValueError(_(VINCULOS_ABASTECIMIENTO_SOLO_SERVICIO_AUDITADO))
        return
    for foreign_key in table.foreign_keys:
        parent_table = foreign_key.column.table
        if parent_table.name not in parents:
            continue
        parent_id = row.get(foreign_key.parent.key)
        if parent_id is None:
            if not foreign_key.parent.nullable:
                raise ValueError(_(LAS_LINEAS_FINANCIERAS_DEBEN_REGISTRARSE_MEDIANT))
            continue
        if not isinstance(parent_id, str):
            raise ValueError(_(LAS_LINEAS_FINANCIERAS_DEBEN_REGISTRARSE_MEDIANT))
        if not _parent_is_posted(connection, parent_table, parent_id):
            continue
        raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))


def stock_valuation_layer_balance_is_authorized(layer: Any) -> bool:
    """Return whether the active valuation scope authorizes this layer's balance."""
    return str(getattr(layer, "id", "") or "") in _STOCK_VALUATION_BALANCE_TRANSITION.get()


def guard_stock_valuation_layer_update(target: Any) -> None:
    """Protect historical valuation evidence and scope derived balances."""
    changed = {attribute.key for attribute in inspect(target).attrs if attribute.history.has_changes()}
    if changed - STOCK_VALUATION_BALANCE_FIELDS:
        raise ValueError(
            _("La evidencia histórica de la capa de valoración es inmutable; registre un movimiento compensatorio.")
        )
    if changed and not stock_valuation_layer_balance_is_authorized(target):
        raise ValueError(
            _("Los saldos derivados de la capa de valoración solo se actualizan mediante el servicio autorizado.")
        )


def guard_stock_valuation_layer_delete(target: Any) -> None:
    """Reject physical deletion of valuation evidence in both runtime modes."""
    del target
    raise ValueError(_("Las capas de valoración no se eliminan; registre un movimiento compensatorio."))


def _guard_stock_valuation_statement(clause: Any, multiparams: Any, params: Any) -> None:
    """Reject bulk rewrites and deletes that bypass the valuation service scope."""
    if isinstance(clause, Delete):
        raise ValueError(_("Las capas de valoración no se eliminan; registre un movimiento compensatorio."))
    changed = _statement_changed_values(clause, multiparams, params, clause.table)
    if not changed or changed.keys() - STOCK_VALUATION_BALANCE_FIELDS:
        raise ValueError(
            _("La evidencia histórica de la capa de valoración es inmutable; registre un movimiento compensatorio.")
        )
    if not _stock_valuation_statement_targets_authorized_layer(clause, multiparams, params):
        raise ValueError(
            _("Los saldos derivados de la capa de valoración solo se actualizan mediante el servicio autorizado.")
        )


def _stock_valuation_statement_targets_authorized_layer(clause: Any, multiparams: Any, params: Any) -> bool:
    """Require every bulk UPDATE parameter set to target an authorized layer."""
    authorized = _STOCK_VALUATION_BALANCE_TRANSITION.get()
    if not authorized:
        return False
    parameter_sets = _parameter_sets(multiparams, params)
    if not parameter_sets:
        return False
    for parameter_set in parameter_sets:
        targets = _equality_target_values(clause, "id", parameter_set)
        if not targets or not targets.issubset(authorized):
            return False
    return True


def _equality_target_values(clause: Any, key: str, parameters: dict[str, Any]) -> set[str]:
    """Resolve the values compared with equality against ``key`` in one execution."""
    values: set[str] = set()
    for criterion in getattr(clause, "_where_criteria", ()):
        if (
            isinstance(criterion, BinaryExpression)
            and getattr(criterion.left, "key", None) == key
            and criterion.operator is operators.eq
        ):
            resolved = _bound_value(criterion.right, parameters)
            if resolved is not None:
                values.add(str(resolved))
    return values


def _guard_ledger_statement(clause: Any, multiparams: Any, params: Any) -> None:
    """Mirror the existing ledger mapper rule for Core and ORM SQL statements."""
    if isinstance(clause, Delete):
        raise ValueError(_("Las líneas del ledger no se pueden eliminar; use una reversa."))
    changed = _statement_changed_values(clause, multiparams, params, clause.table)
    if not changed:
        raise ValueError(_("Las líneas del ledger son inmutables; use una reversa append-only."))
    if {key for key in changed if key != "is_cancelled"}:
        raise ValueError(_("Las líneas del ledger son inmutables; use una reversa append-only."))
    # #925: la cancelación Core/bulk no ejecuta la auditoría del mapper ni
    # exige actor/motivo; debe pasar por el servicio auditado.
    raise ValueError(_("La cancelación del ledger debe realizarse mediante el servicio auditado."))


PROTECTED_REQUEST_FIELDS = frozenset(
    {
        "policy_snapshot",
        "review_payload",
        "requested_by",
        "company_id",
        "document_id",
        "document_type",
        "required_level",
        "created_at",
        "cancellation_date",
        "cancellation_reason",
    }
)


def _guard_approval_request_statement(clause: Any, multiparams: Any, params: Any) -> None:
    """Reject Core rewrites of approval provenance while allowing lifecycle moves."""
    if isinstance(clause, Delete):
        raise ValueError(_(LA_EVIDENCIA_DE_AUDITORIA_ES_INMUTABLE))
    changed = _statement_changed_values(clause, multiparams, params, clause.table)
    if changed and changed.keys() & PROTECTED_REQUEST_FIELDS:
        raise ValueError(_(LA_EVIDENCIA_DE_AUDITORIA_ES_INMUTABLE))
    if changed:
        raise ValueError(_("Las transiciones de aprobación deben realizarse mediante el servicio autorizado."))


def _is_sensitive_table(table_name: Any) -> bool:
    """Return whether a table belongs to a sensitive mapped model."""
    if not isinstance(table_name, str):
        return False
    return any(
        mapper.local_table.name == table_name and mapper.class_.__name__ in SENSITIVE_MODELS
        for mapper in cast(Any, database.Model).registry.mappers
    )


def _is_orm_unit_of_work(execution_options: Any, table_name: Any) -> bool:
    """Allow only flush SQL carrying the mapped table's internal statement cache."""
    if not _ORM_FLUSH_ACTIVE.get() or not isinstance(table_name, str):
        return False
    compiled_cache = execution_options.get("compiled_cache")
    if compiled_cache is None:
        return False
    return any(
        mapper.local_table.name == table_name and mapper.base_mapper._compiled_cache is compiled_cache
        for mapper in cast(Any, database.Model).registry.mappers
    )


def _posting_predicate(table: Any) -> Any:
    """Use lifecycle state for modern documents and application for legacy journals."""
    if "docstatus" in table.c:
        return table.c.docstatus.in_([1, 2])
    return or_(table.c.applied.is_not(None), table.c.status.in_(["submitted", "cancelled"]))


def _bulk_posted_predicate(table: Any, parents: dict[str, Any]) -> Any:
    """Build a posted-parent predicate for document headers or linked evidence."""
    parent = parents.get(table.name)
    if parent is not None:
        return _posting_predicate(parent)
    predicates = []
    if table.name == "comprobante_contable_detalle":
        parent = parents.get("comprobante_contable")
        if parent is not None:
            predicates.append(table.c.transaction_id.in_(select(parent.c.id).where(_posting_predicate(parent))))
    for key in table.foreign_keys:
        if key.column.table.name in parents:
            predicates.append(key.parent.in_(select(key.column).where(_posting_predicate(key.column.table))))
    return or_(*predicates) if predicates else None


def _is_authorized_petty_cash_adjustment_bulk_update(state: Any) -> bool:
    """Check whether a bulk update matches the active one-time adjustment scope."""
    statement = state.statement
    table = getattr(statement, "table", None)
    return bool(
        state.is_update
        and table is not None
        and table.name == "petty_cash_reconciliation"
        and _petty_cash_reconciliation_adjustment_statement_authorized(statement, state.parameters or {})
    )


def _guard_financial_bulk(state: Any) -> None:
    """Check persisted parents before allowing a bulk financial document write."""
    statement = state.statement
    table = getattr(statement, "table", None)
    if table is None:
        return
    if _is_authorized_petty_cash_adjustment_bulk_update(state):
        return
    if table.name in SOURCING_LINK_TABLES and _require_sourcing_scope(
        state.session.connection(), statement, None, state.parameters or {}
    ):
        return
    values = getattr(statement, "_values", None) or {}
    changed = {getattr(key, "key", key) for key in values}
    if table.name == "ar_ap_open_item":
        if state.is_delete:
            raise ValueError(_(PARTIDAS_ABIERTAS_NO_SE_ELIMINAN))
        if state.is_update and changed - OPEN_ITEM_MUTABLE_FIELDS:
            raise ValueError(_(IDENTIDAD_DE_PARTIDA_ABIERTA_INMUTABLE))
    payload = {getattr(key, "key", key): getattr(value, "value", None) for key, value in values.items()}
    restores_draft = payload.get("docstatus") == 0 or payload.get("status") == "draft"
    if state.is_update and changed and changed.issubset(MUTABLE_STATE) and not restores_draft:
        return
    parents = {
        mapper.local_table.name: mapper.local_table
        for mapper in cast(Any, database.Model).registry.mappers
        if issubclass(mapper.class_, DocBase) or mapper.local_table.name == "comprobante_contable"
    }
    criterion = _bulk_posted_predicate(table, parents)
    if criterion is None:
        return
    query = select(table).where(*statement._where_criteria, criterion).limit(1)
    if state.session.connection().execute(query, state.parameters or {}).first() is not None:
        raise ValueError(_(LOS_DATOS_FINANCIEROS_POSTEADOS_SON_INMUTABLES_U))


def _guard_sensitive_bulk(state: Any) -> None:
    """Require ORM objects for configuration changes so snapshots cannot be skipped."""
    if not _enabled() or not (state.is_update or state.is_delete):
        return
    table = getattr(state.statement, "table", None)
    sensitive_tables = {
        mapper.local_table.name
        for mapper in cast(Any, database.Model).registry.mappers
        if mapper.class_.__name__ in SENSITIVE_MODELS
    }
    if table is not None and table.name == "approval_request":
        raise ValueError(_(LA_EVIDENCIA_DE_AUDITORIA_ES_INMUTABLE))
    if table is not None and table.name in sensitive_tables:
        raise ValueError(_(LOS_CAMBIOS_SENSIBLES_DEBEN_REALIZARSE_MEDIANTE_))
    _guard_financial_bulk(state)


def _stamp_audit_chain(mapper: Any, connection: Any, target: Any) -> None:
    """Attach the audit hash chain to ORM rows in both desktop and cloud."""
    del mapper
    from cacao_accounting.audit_chain import stamp_audit_entry

    stamp_audit_entry(connection, target)


def _chain_audit_flush(session: Session, flush_context: Any, instances: Any) -> None:
    """Chain pending audit rows at flush start, in both desktop and cloud."""
    del flush_context, instances
    from cacao_accounting.audit_chain import chain_pending_rows

    chain_pending_rows(session)


def _start_orm_flush(session: Session, flush_context: Any, instances: Any) -> None:
    """Mark ORM unit-of-work SQL so Core guards can distinguish it from direct writes."""
    del session, flush_context, instances
    _ORM_FLUSH_ACTIVE.set(True)


def _end_orm_flush(session: Session, flush_context: Any) -> None:
    """Clear the ORM unit-of-work marker after successful or failed flushes."""
    del session, flush_context
    _ORM_FLUSH_ACTIVE.set(False)


def register_internal_controls() -> None:
    """Install idempotent shared listeners once, independent of app instances."""
    if event.contains(Session, "before_flush", _guard_flush):
        return
    event.listen(Session, "before_flush", _guard_flush)
    event.listen(Session, "before_flush", _chain_audit_flush)
    event.listen(Session, "before_flush", _start_orm_flush)
    event.listen(Session, "after_flush_postexec", _end_orm_flush)
    event.listen(Session, "after_soft_rollback", _end_orm_flush)
    event.listen(Session, "after_transaction_end", _clear_transaction_posted_documents)
    event.listen(Session, "do_orm_execute", _guard_sensitive_bulk)
    event.listen(Engine, "before_execute", _guard_bulk)
    event.listen(Engine, "before_cursor_execute", _guard_raw_sql)
    event.listen(AuditTrail, "before_insert", _stamp_audit_chain)
    for mapper in cast(Any, database.Model).registry.mappers:
        model = mapper.class_
        if issubclass(model, DocBase) or mapper.local_table.name == "comprobante_contable":
            event.listen(model, "after_insert", _remember_inserted_posted_document)
            event.listen(model, "before_update", _remember_document_posting_transition)
        event.listen(model, "before_insert", _stamp_preparer)
        event.listen(model, "before_update", _stamp_preparer)
        event.listen(model, "before_update", _audit_update)
        event.listen(model, "after_insert", _audit_insert)
        event.listen(model, "after_delete", _audit_delete)
