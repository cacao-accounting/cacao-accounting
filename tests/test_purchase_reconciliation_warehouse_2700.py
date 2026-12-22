# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William JosÃ© Moreno Reyes

"""#2700: a missing order warehouse is compatible only when the match is unique."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cacao_accounting import internal_control_service
from cacao_accounting.compras import purchase_reconciliation_service
from cacao_accounting.database import PurchaseInvoice, PurchaseReceipt

# pylint: disable=protected-access


def test_unassigned_order_warehouse_matches_invoice_warehouse_only_when_unique(monkeypatch):
    """A null PO warehouse is a wildcard only for one item/UOM candidate."""
    monkeypatch.setattr(purchase_reconciliation_service, "_normalized_line_uom", lambda line: line.uom)
    invoice_line = SimpleNamespace(item_code="ITEM-A", uom="EA", warehouse="WH-RECEIPT")
    unassigned = SimpleNamespace(key=("ITEM-A", "EA", None))
    exact = SimpleNamespace(key=("ITEM-A", "EA", "WH-RECEIPT"))
    assigned_elsewhere = SimpleNamespace(key=("ITEM-A", "EA", "WH-OTHER"))

    unique_match = purchase_reconciliation_service._compatible_group({unassigned.key: unassigned}, invoice_line)
    exact_match = purchase_reconciliation_service._compatible_group(
        {unassigned.key: unassigned, exact.key: exact}, invoice_line
    )
    ambiguous_match = purchase_reconciliation_service._compatible_group(
        {unassigned.key: unassigned, assigned_elsewhere.key: assigned_elsewhere}, invoice_line
    )
    mismatched_match = purchase_reconciliation_service._compatible_group(
        {assigned_elsewhere.key: assigned_elsewhere}, invoice_line
    )

    assert unique_match is unassigned
    assert exact_match is exact
    assert ambiguous_match is None
    assert mismatched_match is None


@pytest.mark.parametrize(
    ("invoice_company", "invoice_order", "receipt_company", "receipt_order", "expected"),
    [
        ("cacao", "po-1", "cacao", "po-1", True),
        ("cacao", "po-1", "other", "po-1", False),
        ("cacao", "po-1", "cacao", "po-2", False),
        ("cacao", None, "cacao", "po-1", True),
    ],
)
def test_two_way_reconciliation_validates_linked_receipt_scope(
    invoice_company, invoice_order, receipt_company, receipt_order, expected
):
    """A linked source receipt must share company and purchase order with a 2-way invoice."""
    receipt = SimpleNamespace(company=receipt_company, purchase_order_id=receipt_order)
    session = SimpleNamespace(get=lambda model, _receipt_id: receipt if model is PurchaseReceipt else None)
    invoice = SimpleNamespace(company=invoice_company, purchase_order_id=invoice_order)
    target = SimpleNamespace(purchase_receipt_id=None, matching_type="2-way")

    valid, resolved_receipt = internal_control_service._reconciliation_receipt(session, invoice, target, "receipt-1")

    assert valid is expected
    assert resolved_receipt is (receipt if expected else None)


def test_two_way_reconciliation_without_source_receipt_stays_valid():
    """The established 2-way path without a source receipt remains authorized."""
    session = SimpleNamespace(get=lambda _model, _receipt_id: None)
    invoice = SimpleNamespace(company="cacao", purchase_order_id="po-1")
    target = SimpleNamespace(purchase_receipt_id=None, matching_type="2-way")

    valid, receipt = internal_control_service._reconciliation_receipt(session, invoice, target, "")

    assert valid is True
    assert receipt is None


def test_two_way_reconciliation_rejects_missing_source_receipt():
    """A dangling source receipt cannot authorize a 2-way reconciliation."""
    session = SimpleNamespace(get=lambda _model, _receipt_id: None)
    invoice = SimpleNamespace(company="cacao", purchase_order_id="po-1")
    target = SimpleNamespace(purchase_receipt_id=None, matching_type="2-way")

    valid, receipt = internal_control_service._reconciliation_receipt(session, invoice, target, "missing")

    assert valid is False
    assert receipt is None


def test_two_way_reconciliation_does_not_accept_a_receipt_target():
    """A 2-way row cannot name a receipt as its reconciliation target."""
    receipt = SimpleNamespace(company="cacao", purchase_order_id="po-1")
    session = SimpleNamespace(get=lambda model, _receipt_id: receipt if model is PurchaseReceipt else None)
    invoice = SimpleNamespace(company="cacao", purchase_order_id="po-1")
    target = SimpleNamespace(purchase_receipt_id="receipt-1", matching_type="2-way")

    valid, resolved_receipt = internal_control_service._reconciliation_receipt(session, invoice, target, "receipt-1")

    assert valid is False
    assert resolved_receipt is None


def test_reconciliation_rejects_unknown_matching_type_without_receipt():
    """Only configured 2-way matching can omit a receipt target."""
    session = SimpleNamespace(get=lambda _model, _receipt_id: None)
    invoice = SimpleNamespace(company="cacao", purchase_order_id="po-1")
    target = SimpleNamespace(purchase_receipt_id=None, matching_type="unknown")

    valid, receipt = internal_control_service._reconciliation_receipt(session, invoice, target, "")

    assert valid is False
    assert receipt is None


def test_three_way_reconciliation_keeps_its_exact_receipt_requirement():
    """A 3-way row remains valid only for its linked receipt and company."""

    class _NoRelations:
        def scalars(self):
            return self

        def __iter__(self):
            return iter(())

    receipt = SimpleNamespace(company="cacao", purchase_order_id="po-1")
    session = SimpleNamespace(
        get=lambda model, _receipt_id: receipt if model is PurchaseReceipt else None,
        execute=lambda *_args, **_kwargs: _NoRelations(),
    )
    invoice = SimpleNamespace(id="invoice-1", company="cacao", purchase_order_id="po-1")
    target = SimpleNamespace(purchase_receipt_id="receipt-1", matching_type="3-way")

    valid, resolved_receipt = internal_control_service._reconciliation_receipt(session, invoice, target, "receipt-1")
    wrong_source, _ = internal_control_service._reconciliation_receipt(session, invoice, target, "receipt-2")

    assert valid is True
    assert resolved_receipt is receipt
    assert wrong_source is False


def test_two_way_match_does_not_authorize_new_lines_under_its_source_receipt(monkeypatch):
    """A receipt source is validated but remains outside the 2-way match target."""
    invoice = PurchaseInvoice(id="invoice-1", company="cacao", purchase_order_id="po-1", purchase_receipt_id="receipt-1")
    receipt = PurchaseReceipt(id="receipt-1", company="cacao", purchase_order_id="po-1")
    target = SimpleNamespace(purchase_receipt_id=None, purchase_order_id="po-1")
    monkeypatch.setattr(
        internal_control_service,
        "_reconciliation_posting_documents",
        lambda _session, _target: (invoice, receipt),
    )

    allowed = internal_control_service._is_reconciliation_for_current_invoice_posting(object(), target, receipt)

    assert allowed is False
