# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1642: la aprobación cancela notas de débito y crédito de compra."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from flask_login import login_user
import pytest

from cacao_accounting.approval_engine import ApprovalEngine, approved_execution
from cacao_accounting.contabilidad.posting_service import submit_document
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    ApprovalAction,
    ApprovalMatrix,
    ApprovalRequest,
    Book,
    CacaoConfig,
    CompanyParty,
    DocumentRelation,
    GLEntry,
    Item,
    Party,
    PurchaseCreditNoteAllocation,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    UOM,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

FECHA_ORIGEN = date(2026, 5, 10)
FECHA_NOTA = date(2026, 5, 20)


def _post_purchase_invoice(*, actor: User, supplier: Party, item: Item, uom: UOM, expense: Accounts, doc_no: str):
    """Post an ordinary supplier invoice through the accounting posting service."""
    invoice = PurchaseInvoice(
        company="cacao",
        document_no=doc_no,
        document_type="purchase_invoice",
        posting_date=FECHA_ORIGEN,
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        total=Decimal("100"),
        base_total=Decimal("100"),
        grand_total=Decimal("100"),
        base_grand_total=Decimal("100"),
        outstanding_amount=Decimal("100"),
        base_outstanding_amount=Decimal("100"),
    )
    database.session.add(invoice)
    database.session.flush()
    database.session.add(
        PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom=uom.code,
            rate=Decimal("100"),
            amount=Decimal("100"),
            base_amount=Decimal("100"),
            expense_account_id=expense.id,
        )
    )
    database.session.commit()
    with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
        submit_document(invoice)
    database.session.commit()
    return invoice


def _create_note_through_approval(app, document_type: str) -> tuple[str, str]:
    """Create a sourced purchase note and submit it through approval."""
    with app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        uom = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one()
        expense = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        supplier_settings = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)
        ).scalar_one()
        supplier_settings.allow_purchase_invoice_without_order = True
        supplier_settings.allow_purchase_invoice_without_receipt = True
        suffix = uuid4().hex[:10].upper()
        source = _post_purchase_invoice(
            actor=actor,
            supplier=supplier,
            item=item,
            uom=uom,
            expense=expense,
            doc_no=f"PI-SOURCE-{suffix}",
        )
        is_credit_note = document_type == "purchase_credit_note"
        note = PurchaseInvoice(
            company="cacao",
            document_no=f"NOTE-{suffix}",
            document_type=document_type,
            credit_note_type="commercial_adjustment" if is_credit_note else None,
            is_return=is_credit_note,
            reversal_of=source.id,
            posting_date=FECHA_NOTA,
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("100"),
            base_total=Decimal("100"),
            grand_total=Decimal("100"),
            base_grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
            base_outstanding_amount=Decimal("100"),
        )
        database.session.add(note)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=note.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom=uom.code,
                rate=Decimal("100"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
                expense_account_id=expense.id,
            )
        )
        database.session.add_all(
            [
                CacaoConfig(key="approval_engine_enabled_cacao", value="true"),
                ApprovalMatrix(
                    company_id="cacao",
                    document_type=document_type,
                    user_id=actor.id,
                    min_amount=Decimal("0"),
                    approval_level=1,
                    enabled=True,
                ),
            ]
        )
        database.session.flush()
        with app.test_request_context("/"):
            login_user(actor, force=True)
            assert ApprovalEngine.handle_submission(note, actor, "Nota de compra") is True
        request = database.session.execute(
            database.select(ApprovalRequest).where(
                ApprovalRequest.document_type == document_type,
                ApprovalRequest.document_id == note.id,
            )
        ).scalar_one()
        assert request.status == "Approved"
        assert note.docstatus == 1
        database.session.commit()
        return str(note.id), str(actor.id)


@pytest.mark.parametrize("document_type", ["purchase_credit_note", "purchase_debit_note"])
def test_aprobar_cancelacion_reversa_nota_de_compra(entorno_contable_aislado, monkeypatch, document_type):
    """Approved cancellation preserves posted GL/AP evidence and reverses it exactly."""
    app = entorno_contable_aislado.app
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    note_id, actor_id = _create_note_through_approval(app, document_type)

    with app.app_context():
        note = database.session.get(PurchaseInvoice, note_id)
        actor = database.session.get(User, actor_id)
        assert note is not None and actor is not None
        request = ApprovalEngine.request_cancellation(
            note,
            reason="Anulación aprobada",
            cancellation_date=FECHA_NOTA,
            actor=actor,
        )
        assert request is not None and request.status == "Pending Cancellation"
        database.session.commit()

        assert ApprovalEngine.approve(note, actor) is True
        database.session.commit()

        note = database.session.get(PurchaseInvoice, note_id)
        assert note is not None and note.docstatus == 2
        request = database.session.execute(
            database.select(ApprovalRequest).where(
                ApprovalRequest.document_type == f"cancel_{document_type}",
                ApprovalRequest.document_id == note_id,
            )
        ).scalar_one()
        assert request.status == "Approved"
        actions = (
            database.session.execute(database.select(ApprovalAction).filter_by(approval_request_id=request.id)).scalars().all()
        )
        assert len(actions) == 1 and actions[0].action == "approve"

        entries = (
            database.session.execute(
                database.select(GLEntry).where(GLEntry.voucher_type == "purchase_invoice", GLEntry.voucher_id == note_id)
            )
            .scalars()
            .all()
        )
        originals = [entry for entry in entries if not entry.is_reversal]
        reversals = [entry for entry in entries if entry.is_reversal]
        books = (
            database.session.execute(database.select(Book.id).where(Book.entity == "cacao", Book.status == "activo"))
            .scalars()
            .all()
        )
        assert len(originals) == len(reversals) == 2 * len(books)
        expense = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        payable = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="2101")).scalar_one()
        expected_originals = (
            {(expense.id, Decimal("0"), Decimal("100")), (payable.id, Decimal("100"), Decimal("0"))}
            if document_type == "purchase_credit_note"
            else {(expense.id, Decimal("100"), Decimal("0")), (payable.id, Decimal("0"), Decimal("100"))}
        )
        for book_id in books:
            book_originals = [entry for entry in originals if entry.ledger_id == book_id]
            assert {(entry.account_id, entry.debit, entry.credit) for entry in book_originals} == expected_originals
        assert all(entry.is_cancelled for entry in originals)
        assert all(not entry.is_cancelled for entry in reversals)
        original_by_id = {entry.id: entry for entry in originals}
        assert {entry.reversal_of for entry in reversals} == set(original_by_id)
        for reversal in reversals:
            original = original_by_id[reversal.reversal_of]
            assert (reversal.ledger_id, reversal.account_id) == (original.ledger_id, original.account_id)
            assert (reversal.debit, reversal.credit) == (original.credit, original.debit)

        ap_entries = (
            database.session.execute(database.select(ARAPLedgerEntry).where(ARAPLedgerEntry.document_id == note_id))
            .scalars()
            .all()
        )
        assert len(ap_entries) == 2
        assert sum((entry.document_amount for entry in ap_entries), Decimal("0")) == Decimal("0")
        original_ap = next(entry for entry in ap_entries if not entry.is_reversal)
        reversal_ap = next(entry for entry in ap_entries if entry.is_reversal)
        expected_ap_amount = Decimal("-100") if document_type == "purchase_credit_note" else Decimal("100")
        assert original_ap.document_amount == expected_ap_amount
        assert reversal_ap.document_amount == -expected_ap_amount
        assert reversal_ap.reversal_of == original_ap.id

        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="purchase_invoice",
                source_id=note.reversal_of,
                target_type=document_type,
                target_id=note_id,
                relation_type="invoice_reversal",
            )
        ).scalar_one()
        assert relation.status == "reverted"
        if document_type == "purchase_credit_note":
            allocations = (
                database.session.execute(
                    database.select(PurchaseCreditNoteAllocation)
                    .join(
                        PurchaseInvoiceItem,
                        PurchaseCreditNoteAllocation.credit_note_item_id == PurchaseInvoiceItem.id,
                    )
                    .where(PurchaseInvoiceItem.purchase_invoice_id == note_id)
                )
                .scalars()
                .all()
            )
            assert allocations
            assert all(allocation.status == "cancelled" for allocation in allocations)
