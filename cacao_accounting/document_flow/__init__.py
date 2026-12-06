# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Motor de relaciones documentales entre modulos."""

from cacao_accounting.document_flow.service import (
    DocumentFlowError,
    assert_relation_same_party,
    close_document_balances,
    close_line_balance,
    create_target_document,
    create_document_relation,
    get_document_flow_items,
    get_pending_lines,
    get_target_line_source,
    list_source_documents,
    lock_document_flow_document,
    refresh_source_caches_for_target,
    revert_relations_for_target,
)
from cacao_accounting.document_flow.payment import (
    apply_advance_to_invoice,
    apply_payment_reconciliation,
    compute_outstanding_amount,
    compute_payment_unallocated_amount,
    payment_reference_candidates,
    payment_reconciliation_candidates,
    refresh_outstanding_amount_cache,
)
from cacao_accounting.document_flow.status import calculate_document_status
from cacao_accounting.document_flow.context import ensure_company
from cacao_accounting.document_flow.hydration import (
    hydration_spec_matrix,
    prepare_append_source_lines,
    prepare_derived_document,
    prepare_source_context,
    project_source_line,
)
from cacao_accounting.document_flow.tracing import get_create_actions
from cacao_accounting.document_flow.validation import (
    assert_currency_contract_or_raise,
    require_line_relations,
    validate_currency_contract,
    validate_submit_prerequisites,
)

__all__ = [
    "DocumentFlowError",
    "apply_advance_to_invoice",
    "apply_payment_reconciliation",
    "assert_currency_contract_or_raise",
    "assert_relation_same_party",
    "calculate_document_status",
    "close_document_balances",
    "close_line_balance",
    "compute_outstanding_amount",
    "compute_payment_unallocated_amount",
    "create_target_document",
    "create_document_relation",
    "ensure_company",
    "get_create_actions",
    "get_document_flow_items",
    "get_pending_lines",
    "get_target_line_source",
    "hydration_spec_matrix",
    "list_source_documents",
    "lock_document_flow_document",
    "payment_reference_candidates",
    "payment_reconciliation_candidates",
    "prepare_append_source_lines",
    "prepare_derived_document",
    "prepare_source_context",
    "project_source_line",
    "refresh_outstanding_amount_cache",
    "refresh_source_caches_for_target",
    "require_line_relations",
    "revert_relations_for_target",
    "validate_currency_contract",
    "validate_submit_prerequisites",
]
