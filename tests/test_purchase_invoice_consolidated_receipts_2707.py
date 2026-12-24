# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2707: consolidar varias recepciones en una factura de compra.

La decisión de producto permite que una factura de proveedor cubra varias
recepciones del mismo proveedor. El puente GRNI debe liquidarse por cada
recepción y el gasto no debe reconocerse dos veces.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    GLEntry,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseInvoiceReceiptAllocation,
    PurchaseReconciliation,
    PurchaseReconciliationItem,
    database,
)
from test_purchase_invoice_approval_from_receipt_2616 import _approved_receipt_flow


def _authenticated_client(app, user_id: str, auth_version: int):
    """Create an authenticated client for the seeded admin user."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [("entorno_contable_sqlite_persistente", True)],
    ids=["desktop-sqlite"],
)
def test_factura_consolida_dos_recepciones_y_liquida_el_puente(request, environment_fixture, desktop_mode):
    """Una factura de 100 cubre dos recepciones de 50 y deja el puente en cero."""
    environment = request.getfixturevalue(environment_fixture)
    app = environment.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    suffix = uuid4().hex[:8].upper()
    first = _approved_receipt_flow(environment, suffix=f"A{suffix}")
    second = _approved_receipt_flow(environment, suffix=f"B{suffix}")
    company = first["company"]
    client = _authenticated_client(app, first["user_id"], first["auth_version"])

    for receipt_id in (first["receipt_id"], second["receipt_id"]):
        received = client.post(f"/buying/purchase-receipt/{receipt_id}/submit", follow_redirects=True)
        assert "Recepción de compra aprobada." in received.get_data(as_text=True)

    invoice_form: dict[str, str] = {
        "from_receipt": first["receipt_id"],
        "company": company,
        "supplier_id": first["supplier_id"],
        "supplier_invoice_no": f"FAC-2707-{suffix}",
        "posting_date": "2026-05-12",
        "transaction_currency": "NIO",
        "document_type": "purchase_invoice",
    }
    for index, source in enumerate((first, second)):
        invoice_form.update(
            {
                f"item_code_{index}": source["item_code"],
                f"item_name_{index}": source["item_name"],
                f"qty_{index}": "5",
                f"uom_{index}": source["item_uom"],
                f"rate_{index}": "10",
                f"amount_{index}": "50",
                f"source_type_{index}": "purchase_receipt",
                f"source_id_{index}": source["receipt_id"],
                f"source_item_id_{index}": source["receipt_line_id"],
            }
        )
    created = client.post(
        f"/buying/purchase-invoice/new?from_receipt={first['receipt_id']}",
        data=invoice_form,
        follow_redirects=True,
    )
    assert created.status_code == 200
    assert "Factura de compra creada correctamente." in created.get_data(as_text=True)

    with app.app_context():
        invoice = database.session.execute(
            database.select(PurchaseInvoice).filter_by(supplier_invoice_no=f"FAC-2707-{suffix}")
        ).scalar_one()
        invoice_id = invoice.id
        assert invoice.purchase_receipt_id == first["receipt_id"]
        assert invoice.purchase_order_id == first["order_id"]
        invoice_lines = (
            database.session.execute(
                database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id, is_superseded=False)
            )
            .scalars()
            .all()
        )
        assert len(invoice_lines) == 2

    submitted = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    body = submitted.get_data(as_text=True)
    assert "Factura de compra aprobada y contabilizada." in body, body[-2000:]

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("100.0000")

        invoice_lines = (
            database.session.execute(
                database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id, is_superseded=False)
            )
            .scalars()
            .all()
        )
        allocations = (
            database.session.execute(
                database.select(PurchaseInvoiceReceiptAllocation).where(
                    PurchaseInvoiceReceiptAllocation.invoice_item_id.in_([line.id for line in invoice_lines]),
                    PurchaseInvoiceReceiptAllocation.status == "active",
                )
            )
            .scalars()
            .all()
        )
        assert {row.receipt_item_id for row in allocations} == {first["receipt_line_id"], second["receipt_line_id"]}

        reconciliations = (
            database.session.execute(database.select(PurchaseReconciliation).filter_by(purchase_invoice_id=invoice_id))
            .scalars()
            .all()
        )
        assert len(reconciliations) == 1
        reconciliation = reconciliations[0]
        assert reconciliation.matching_type == "3-way"
        assert reconciliation.purchase_receipt_id is None
        match_items = (
            database.session.execute(
                database.select(PurchaseReconciliationItem).filter_by(purchase_reconciliation_id=reconciliation.id)
            )
            .scalars()
            .all()
        )
        assert {item.purchase_receipt_item_id for item in match_items} == {
            first["receipt_line_id"],
            second["receipt_line_id"],
        }

        bridge = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="2103")).scalar_one()
        bridge_entries = (
            database.session.execute(
                database.select(GLEntry).where(
                    GLEntry.account_code == bridge.code,
                    GLEntry.voucher_id.in_([first["receipt_id"], second["receipt_id"], invoice_id]),
                )
            )
            .scalars()
            .all()
        )
        bridge_by_ledger: dict[str, list[GLEntry]] = {}
        for entry in bridge_entries:
            bridge_by_ledger.setdefault(str(entry.ledger_id), []).append(entry)
        assert bridge_by_ledger
        for ledger_entries in bridge_by_ledger.values():
            assert sum((entry.debit - entry.credit for entry in ledger_entries), Decimal("0")) == Decimal("0")
            invoice_bridge = [entry for entry in ledger_entries if entry.voucher_id == invoice_id]
            assert sum((entry.debit for entry in invoice_bridge), Decimal("0")) == Decimal("100")

        invoice_gl = database.session.execute(database.select(GLEntry).filter_by(voucher_id=invoice_id)).scalars().all()
        gl_by_ledger: dict[str, list[GLEntry]] = {}
        for entry in invoice_gl:
            gl_by_ledger.setdefault(str(entry.ledger_id), []).append(entry)
        assert gl_by_ledger
        for ledger_entries in gl_by_ledger.values():
            bridge_lines = [entry for entry in ledger_entries if entry.account_code == bridge.code]
            other_lines = [entry for entry in ledger_entries if entry.account_code != bridge.code]
            assert sum((entry.debit for entry in bridge_lines), Decimal("0")) == Decimal("100")
            assert sum((entry.credit for entry in other_lines), Decimal("0")) == Decimal("100")
            assert sum((entry.debit for entry in other_lines), Decimal("0")) == Decimal("0")


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [("entorno_contable_sqlite_persistente", True)],
    ids=["desktop-sqlite"],
)
def test_factura_parcial_no_consume_la_recepcion_completa(request, environment_fixture, desktop_mode):
    """Una factura por 4 deja 1 pendiente y la segunda factura consume solo ese saldo."""
    environment = request.getfixturevalue(environment_fixture)
    app = environment.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    suffix = uuid4().hex[:8].upper()
    first = _approved_receipt_flow(environment, suffix=f"A{suffix}")
    second = _approved_receipt_flow(environment, suffix=f"B{suffix}")
    company = first["company"]
    client = _authenticated_client(app, first["user_id"], first["auth_version"])

    for receipt_id in (first["receipt_id"], second["receipt_id"]):
        received = client.post(f"/buying/purchase-receipt/{receipt_id}/submit", follow_redirects=True)
        assert "Recepción de compra aprobada." in received.get_data(as_text=True)

    def _create_invoice(marker: str, qty: str, receipt: dict[str, str]) -> str:
        created = client.post(
            f"/buying/purchase-invoice/new?from_receipt={receipt['receipt_id']}",
            data={
                "from_receipt": receipt["receipt_id"],
                "company": company,
                "supplier_id": receipt["supplier_id"],
                "supplier_invoice_no": marker,
                "posting_date": "2026-05-12",
                "transaction_currency": "NIO",
                "document_type": "purchase_invoice",
                "item_code_0": receipt["item_code"],
                "item_name_0": receipt["item_name"],
                "qty_0": qty,
                "uom_0": receipt["item_uom"],
                "rate_0": "10",
                "amount_0": str(Decimal(qty) * Decimal("10")),
                "source_type_0": "purchase_receipt",
                "source_id_0": receipt["receipt_id"],
                "source_item_id_0": receipt["receipt_line_id"],
            },
            follow_redirects=True,
        )
        assert "Factura de compra creada correctamente." in created.get_data(as_text=True)
        with app.app_context():
            return database.session.execute(
                database.select(PurchaseInvoice.id).filter_by(supplier_invoice_no=marker)
            ).scalar_one()

    first_invoice_id = _create_invoice(f"PARCIAL-2707-A-{suffix}", "4", first)
    first_submit = client.post(f"/buying/purchase-invoice/{first_invoice_id}/submit", follow_redirects=True)
    assert "Factura de compra aprobada y contabilizada." in first_submit.get_data(as_text=True)

    second_invoice_id = _create_invoice(f"PARCIAL-2707-B-{suffix}", "1", first)
    second_submit = client.post(f"/buying/purchase-invoice/{second_invoice_id}/submit", follow_redirects=True)
    assert "Factura de compra aprobada y contabilizada." in second_submit.get_data(as_text=True)

    with app.app_context():
        allocations = (
            database.session.execute(
                database.select(PurchaseInvoiceReceiptAllocation).where(
                    PurchaseInvoiceReceiptAllocation.receipt_item_id == first["receipt_line_id"],
                    PurchaseInvoiceReceiptAllocation.status == "active",
                )
            )
            .scalars()
            .all()
        )
        assert [row.qty_in_base_uom for row in allocations] == [Decimal("4.000000000"), Decimal("1.000000000")]
        assert database.session.get(PurchaseInvoice, first_invoice_id).docstatus == 1
        assert database.session.get(PurchaseInvoice, second_invoice_id).docstatus == 1
