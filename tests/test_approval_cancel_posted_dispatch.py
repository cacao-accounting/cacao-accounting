# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1642: aprobar la anulación de una nota de débito revierte su evidencia."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from flask_login import login_user

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    ApprovalAction,
    ApprovalMatrix,
    ApprovalRequest,
    Book,
    CacaoConfig,
    GLEntry,
    Item,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    UOM,
    User,
    database,
)

FECHA = date(2026, 5, 20)


def _create_debit_note_through_approval(app) -> tuple[str, str]:
    """Create and post a debit note through the real approval submission flow."""
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        product = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        uom = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one()
        income = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        suffix = uuid4().hex[:10].upper()
        note = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_no=f"ND-CANCEL-{suffix}",
            document_type="sales_debit_note",
            customer_id=customer.id,
            customer_name=customer.name,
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
            SalesInvoiceItem(
                sales_invoice_id=note.id,
                item_code=product.code,
                item_name=product.name,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom=uom.code,
                rate=Decimal("100"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
                income_account_id=income.id,
            )
        )
        database.session.add_all(
            [
                CacaoConfig(key="approval_engine_enabled_cacao", value="true"),
                ApprovalMatrix(
                    company_id="cacao",
                    document_type="sales_debit_note",
                    user_id=admin.id,
                    min_amount=Decimal("0"),
                    approval_level=1,
                    enabled=True,
                ),
            ]
        )
        database.session.flush()
        with app.test_request_context("/"):
            login_user(admin, force=True)
            assert ApprovalEngine.handle_submission(note, admin, "Nota de débito") is True
        request = database.session.execute(
            database.select(ApprovalRequest).where(
                ApprovalRequest.document_type == "sales_debit_note",
                ApprovalRequest.document_id == note.id,
            )
        ).scalar_one()
        assert request.status == "Approved"
        assert note.docstatus == 1
        database.session.commit()
        return str(note.id), str(admin.id)


def test_aprobar_cancelacion_revierte_una_nota_de_debito_publicada(entorno_contable_aislado, monkeypatch):
    """Approval creates reversal rows and closes AR evidence without deleting history."""
    app = entorno_contable_aislado.app
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    note_id, actor_id = _create_debit_note_through_approval(app)

    with app.app_context():
        note = database.session.get(SalesInvoice, note_id)
        actor = database.session.get(User, actor_id)
        assert note is not None and actor is not None
        request = ApprovalEngine.request_cancellation(
            note,
            reason="Anulación aprobada",
            cancellation_date=FECHA,
            actor=actor,
        )
        assert request is not None and request.status == "Pending Cancellation"
        database.session.commit()

        assert ApprovalEngine.approve(note, actor) is True
        database.session.commit()

        note = database.session.get(SalesInvoice, note_id)
        assert note is not None and note.docstatus == 2
        request = database.session.execute(
            database.select(ApprovalRequest).where(
                ApprovalRequest.document_type == "cancel_sales_debit_note",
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
                database.select(GLEntry).where(GLEntry.voucher_type == "sales_invoice", GLEntry.voucher_id == note_id)
            )
            .scalars()
            .all()
        )
        originals = [entry for entry in entries if not entry.is_reversal]
        reversals = [entry for entry in entries if entry.is_reversal]
        active_books = (
            database.session.execute(database.select(Book.id).where(Book.entity == "cacao", Book.status == "activo"))
            .scalars()
            .all()
        )
        assert len(originals) == len(reversals) == 2 * len(active_books)
        receivable = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1105")).scalar_one()
        income = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        for book_id in active_books:
            book_originals = [entry for entry in originals if entry.ledger_id == book_id]
            assert {(entry.account_id, entry.debit, entry.credit) for entry in book_originals} == {
                (receivable.id, Decimal("100"), Decimal("0")),
                (income.id, Decimal("0"), Decimal("100")),
            }
        assert all(entry.is_cancelled for entry in originals)
        assert all(not entry.is_cancelled for entry in reversals)
        original_by_id = {entry.id: entry for entry in originals}
        assert {entry.reversal_of for entry in reversals} == set(original_by_id)
        for reversal in reversals:
            original = original_by_id[reversal.reversal_of]
            assert (reversal.ledger_id, reversal.account_id) == (original.ledger_id, original.account_id)
            assert (reversal.debit, reversal.credit) == (original.credit, original.debit)

        arap_entries = (
            database.session.execute(database.select(ARAPLedgerEntry).where(ARAPLedgerEntry.document_id == note_id))
            .scalars()
            .all()
        )
        assert len(arap_entries) == 2
        assert {entry.document_amount for entry in arap_entries} == {Decimal("100"), Decimal("-100")}
        assert sum((entry.document_amount for entry in arap_entries), Decimal("0")) == Decimal("0")
        original_arap = next(entry for entry in arap_entries if not entry.is_reversal)
        reversal_arap = next(entry for entry in arap_entries if entry.is_reversal)
        assert reversal_arap.reversal_of == original_arap.id
