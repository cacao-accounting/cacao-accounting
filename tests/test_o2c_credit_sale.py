"""Caso O2C de venta a crédito, abono parcial y anulación del cobro."""

from datetime import date
from dataclasses import dataclass
from decimal import Decimal
from importlib import import_module
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import PostingError, cancel_document, submit_document
from cacao_accounting.contabilidad.journal_service import (
    create_journal_draft,
    duplicate_journal_as_reversal_draft,
    submit_journal,
)
from cacao_accounting.database import (
    ARAPLedgerEntry,
    ARAPOpenItem,
    AccountingPeriod,
    CompanyParty,
    DocumentRelation,
    DocumentTransition,
    DeliveryNote,
    GLEntry,
    Accounts,
    Book,
    FiscalYear,
    Item,
    PaymentEntry,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseMatchingConfig,
    SalesInvoice,
    SalesInvoiceItem,
    User,
    UOM,
    database,
)
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.document_flow.service import create_target_document
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.reportes.services import AgingFilters, SubledgerFilters, get_aging_report, get_ar_ap_subledger
from cacao_accounting.ventas.services import _cancel_linked_delivery_note


@dataclass(frozen=True)
class _CreditSaleScenario:
    """Identidades del caso publicado de factura y abono parcial."""

    invoice_id: str
    payment_id: str
    actor_id: str
    actor_name: str


@dataclass(frozen=True)
class _CancellationEvidence:
    """Conteos de ledger y transición que deben permanecer append-only."""

    invoice_gl: int
    payment_gl: int
    invoice_arap: int
    payment_arap: int
    payment_cancellations: int


def _post_credit_invoice(app) -> tuple[str, str, str, str]:
    """Publica una factura NIO de 100 para un cliente existente."""
    with app.app_context():
        customer = database.session.execute(select(Party).where(Party.code == "CLI001")).scalar_one()
        actor = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        item = database.session.execute(select(Item).where(Item.code == "ART01")).scalar_one()
        uom = database.session.execute(select(UOM).where(UOM.code == "UND")).scalar_one()
        income_account = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "4101")
        ).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_date=date(2026, 5, 15),
            document_no=f"V-{uuid4().hex[:10]}",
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
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom=uom.code,
                rate=Decimal("50"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
                income_account_id=income_account.id,
            )
        )
        database.session.flush()
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()
        return str(invoice.id), str(customer.id), str(actor.id), actor.name


def _post_credit_purchase_invoice(app) -> tuple[str, str, str, str]:
    """Post a supplier service invoice to seed the symmetric AP report scenario."""
    with app.app_context():
        supplier = database.session.execute(select(Party).where(Party.code == "PRV001")).scalar_one()
        supplier_company = database.session.execute(
            select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)
        ).scalar_one()
        supplier_company.allow_purchase_invoice_without_order = True
        supplier_company.allow_purchase_invoice_without_receipt = True
        matching = database.session.execute(select(PurchaseMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
        if matching is None:
            matching = PurchaseMatchingConfig(
                company="cacao",
                matching_type="2-way",
                require_purchase_order=False,
                bridge_account_required=False,
                auto_reconcile=False,
            )
            database.session.add(matching)
        matching.require_purchase_order = False
        matching.bridge_account_required = False
        matching.auto_reconcile = False
        actor = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        item = Item(
            code=f"AP-REV-SVC-{uuid4().hex[:8]}",
            name="Servicio para corte AP",
            item_type="service",
            is_stock_item=False,
            is_purchase_item=True,
            default_uom="UND",
        )
        database.session.add(item)
        database.session.flush()
        expense = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "5201")
        ).scalar_one()
        invoice = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_date=date(2026, 5, 15),
            document_no=f"AP-REV-{uuid4().hex[:8]}",
            supplier_invoice_no=f"AP-REV-{uuid4().hex[:8]}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_type="purchase_invoice",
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
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
                expense_account_id=expense.id,
            )
        )
        database.session.flush()
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()
        return str(invoice.id), str(supplier.id), str(actor.id), actor.name


def _post_partial_customer_payment(app, invoice_id: str, customer_id: str, actor_id: str) -> str:
    """Aplica y publica un cobro parcial de 40 a la factura indicada."""
    with app.app_context():
        payment_result = create_target_document(
            {
                "target_document_type": "payment_entry",
                "company": "cacao",
                "posting_date": "2026-05-20",
                "payment_type": "receive",
                "party_type": "customer",
                "party_id": customer_id,
                "currency": "NIO",
                "base_currency": "NIO",
                "exchange_rate": "1",
                "lines": [
                    {
                        "source_document_type": "sales_invoice",
                        "source_document_id": invoice_id,
                        "allocated_amount": "40",
                    }
                ],
            }
        )
        payment = database.session.get(PaymentEntry, payment_result["target_id"])
        assert payment is not None
        actor = database.session.get(User, actor_id)
        assert actor is not None
        with audit_actor(actor.id, actor.name), approved_execution(payment, actor.id):
            submit_document(payment)
        database.session.commit()
        return str(payment.id)


def _prepare_credit_sale_scenario(app) -> _CreditSaleScenario:
    """Prepara una factura publicada con un abono parcial publicado."""
    invoice_id, customer_id, actor_id, actor_name = _post_credit_invoice(app)
    payment_id = _post_partial_customer_payment(app, invoice_id, customer_id, actor_id)
    return _CreditSaleScenario(invoice_id, payment_id, actor_id, actor_name)


def _capture_cancellation_evidence(scenario: _CreditSaleScenario) -> _CancellationEvidence:
    """Captura el GL y subledger existentes antes del intento de anulación."""
    invoice_gl = database.session.execute(
        select(func.count(GLEntry.id)).where(
            GLEntry.voucher_id == scenario.invoice_id,
            GLEntry.is_cancelled.is_(False),
        )
    ).scalar_one()
    payment_gl = database.session.execute(
        select(func.count(GLEntry.id)).where(GLEntry.voucher_id == scenario.payment_id)
    ).scalar_one()
    invoice_arap = database.session.execute(
        select(func.count(ARAPLedgerEntry.id)).where(ARAPLedgerEntry.document_id == scenario.invoice_id)
    ).scalar_one()
    payment_arap = database.session.execute(
        select(func.count(ARAPLedgerEntry.id)).where(ARAPLedgerEntry.document_id == scenario.payment_id)
    ).scalar_one()
    payment_cancellations = database.session.execute(
        select(func.count(DocumentTransition.id)).where(
            DocumentTransition.source_id == scenario.payment_id,
            DocumentTransition.transition_type == "cancellation",
        )
    ).scalar_one()
    return _CancellationEvidence(invoice_gl, payment_gl, invoice_arap, payment_arap, payment_cancellations)


def _assert_rejected_cancellation_has_no_effects(scenario: _CreditSaleScenario, evidence: _CancellationEvidence) -> None:
    """Confirma que una fecha inválida no altera estado, saldos ni evidencia."""
    database.session.expire_all()
    payment = database.session.get(PaymentEntry, scenario.payment_id)
    open_item = database.session.execute(
        select(ARAPOpenItem).where(
            ARAPOpenItem.document_type == "sales_invoice",
            ARAPOpenItem.document_id == scenario.invoice_id,
        )
    ).scalar_one()
    assert payment is not None and payment.docstatus == 1
    assert Decimal(str(open_item.unallocated_amount)) == Decimal("60")
    assert _capture_cancellation_evidence(scenario) == evidence


def _assert_cancelled_payment_reopens_invoice(scenario: _CreditSaleScenario, evidence: _CancellationEvidence) -> GLEntry:
    """Comprueba que el contraasiento reabre AR y conserva la evidencia original."""
    invoice = database.session.get(SalesInvoice, scenario.invoice_id)
    payment = database.session.get(PaymentEntry, scenario.payment_id)
    open_item = database.session.execute(
        select(ARAPOpenItem).where(
            ARAPOpenItem.document_type == "sales_invoice",
            ARAPOpenItem.document_id == scenario.invoice_id,
        )
    ).scalar_one()
    assert invoice is not None and payment is not None
    assert invoice.docstatus == 1 and payment.docstatus == 2
    assert Decimal(str(invoice.outstanding_amount)) == Decimal("100")
    assert Decimal(str(invoice.base_outstanding_amount)) == Decimal("100")
    assert Decimal(str(open_item.unallocated_amount)) == Decimal("100")
    assert database.session.execute(
        select(func.sum(ARAPLedgerEntry.document_amount)).where(
            ARAPLedgerEntry.document_type == "sales_invoice",
            ARAPLedgerEntry.document_id == scenario.invoice_id,
        )
    ).scalar_one() == Decimal("100.0000")
    evidence_after = _capture_cancellation_evidence(scenario)
    assert evidence_after.invoice_gl == evidence.invoice_gl
    assert evidence_after.payment_gl > evidence.payment_gl
    assert (
        database.session.execute(
            select(func.count(GLEntry.id)).where(
                GLEntry.voucher_id == scenario.payment_id,
                GLEntry.is_reversal.is_(True),
                GLEntry.reversal_of.is_not(None),
            )
        ).scalar_one()
        == evidence.payment_gl
    )
    assert (
        database.session.execute(
            select(func.count(ARAPLedgerEntry.id)).where(ARAPLedgerEntry.document_id == scenario.invoice_id)
        ).scalar_one()
        > evidence.invoice_arap
    )
    transition = database.session.execute(
        select(DocumentTransition).where(
            DocumentTransition.source_id == scenario.payment_id,
            DocumentTransition.transition_type == "cancellation",
        )
    ).scalar_one()
    assert transition.actor_user_id == scenario.actor_id
    assert transition.reason == "Abono registrado por error"
    assert evidence_after.payment_cancellations == evidence.payment_cancellations + 1
    return (
        database.session.execute(
            select(GLEntry).where(
                GLEntry.voucher_id == scenario.payment_id,
                GLEntry.is_reversal.is_(False),
                GLEntry.is_cancelled.is_(True),
            )
        )
        .scalars()
        .first()
    )


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_venta_credito_abono_parcial_y_anulacion_conservan_evidencia(request, environment_fixture):
    """Anular un abono restaura cartera sin borrar ni reactivar evidencia."""
    app = request.getfixturevalue(environment_fixture).app
    scenario = _prepare_credit_sale_scenario(app)
    with app.app_context():
        evidence = _capture_cancellation_evidence(scenario)
        payment = database.session.get(PaymentEntry, scenario.payment_id)
        assert payment is not None
        with audit_actor(scenario.actor_id, scenario.actor_name), approved_execution(payment, scenario.actor_id):
            with pytest.raises(PostingError, match="debe coincidir con la fecha de contabilización del documento"):
                cancel_document(
                    payment,
                    reason="Abono registrado por error",
                    actor_user_id=scenario.actor_id,
                    cancellation_date=date(2026, 5, 21),
                )
        _assert_rejected_cancellation_has_no_effects(scenario, evidence)

        payment = database.session.get(PaymentEntry, scenario.payment_id)
        assert payment is not None
        with audit_actor(scenario.actor_id, scenario.actor_name), approved_execution(payment, scenario.actor_id):
            cancel_document(
                payment,
                reason="Abono registrado por error",
                actor_user_id=scenario.actor_id,
                cancellation_date=date(2026, 5, 20),
            )
        database.session.commit()
        database.session.expire_all()

        cancelled_gl = _assert_cancelled_payment_reopens_invoice(scenario, evidence)
        assert cancelled_gl is not None
        cancelled_gl.is_cancelled = False
        with pytest.raises(ValueError, match="no se reactiva"):
            database.session.commit()
        database.session.rollback()
        assert database.session.get(GLEntry, cancelled_gl.id).is_cancelled is True


@pytest.mark.parametrize(
    ("environment_fixture", "party_type"),
    [
        ("entorno_contable_aislado", "customer"),
        ("entorno_contable_aislado", "supplier"),
        ("entorno_contable_postgresql", "customer"),
        ("entorno_contable_postgresql", "supplier"),
    ],
    ids=["sqlite-ar", "sqlite-ap", "postgresql-ar", "postgresql-ap"],
)
def test_reversion_interperiodo_conserva_corte_aging_y_subledger(request, environment_fixture, party_type):
    """Real AP/AR invoices stay consistent in Aging/subledger after later journal reversal."""
    app = request.getfixturevalue(environment_fixture).app
    if party_type == "customer":
        invoice_id, party_id, actor_id, _actor_name = _post_credit_invoice(app)
        invoice_model = SalesInvoice
        document_type = "sales_invoice"
        party_line_side = {"debit": "0", "credit": "40"}
        offset_line = {"account": "4101", "debit": "40", "credit": "0", "currency": "NIO"}
    else:
        invoice_id, party_id, actor_id, _actor_name = _post_credit_purchase_invoice(app)
        invoice_model = PurchaseInvoice
        document_type = "purchase_invoice"
        party_line_side = {"debit": "40", "credit": "0"}
        offset_line = {"account": "1101", "debit": "0", "credit": "40", "currency": "NIO"}
    with app.app_context():
        invoice = database.session.get(invoice_model, invoice_id)
        assert invoice is not None
        open_item = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type=document_type, document_id=invoice_id)
        ).scalar_one()
        book_codes = database.session.scalars(select(Book.code).where(Book.entity == "cacao", Book.status == "activo")).all()

        def report_total(cutoff: date) -> Decimal:
            """Read both public report services and require identical document totals."""
            aging = get_aging_report(
                AgingFilters(company="cacao", party_type=party_type, party_id=party_id, as_of_date=cutoff)
            )
            subledger = get_ar_ap_subledger(
                SubledgerFilters(company="cacao", party_type=party_type, party_id=party_id, as_of_date=cutoff)
            )
            assert aging.totals["total"] == subledger.totals["outstanding_amount"]
            return aging.totals["total"]

        opening_cutoff = date(2026, 5, 19)
        assert report_total(opening_cutoff) == Decimal("100")
        assert ARAPLedgerEntry.document_balance(document_type, invoice_id, as_of_date=opening_cutoff) == Decimal("100.0000")

        adjustment = create_journal_draft(
            {
                "company": "cacao",
                "posting_date": "2026-05-20",
                "books": book_codes,
                "transaction_currency": "NIO",
                "base_currency": "NIO",
                "exchange_rate": "1",
                "reference": "Aplicación parcial para corte histórico",
                "lines": [
                    offset_line,
                    {
                        "account": str(open_item.account_id),
                        **party_line_side,
                        "currency": "NIO",
                        "party_type": party_type,
                        "party": party_id,
                        "reference_type": "invoice",
                        "reference_open_item_id": str(open_item.id),
                    },
                ],
            },
            user_id=actor_id,
        )
        submit_journal(adjustment.id, user_id=actor_id)
        adjustment_id = str(adjustment.id)
        database.session.commit()
        application_cutoff = date(2026, 5, 20)
        assert report_total(application_cutoff) == Decimal("60.0000")
        assert ARAPLedgerEntry.document_balance(document_type, invoice_id, as_of_date=application_cutoff) == Decimal("60.0000")
        original_gl = {
            row.id: (row.ledger_id, row.account_id, row.debit, row.credit)
            for row in database.session.scalars(select(GLEntry).filter_by(voucher_id=adjustment_id)).all()
        }
        assert original_gl

        fiscal_year = FiscalYear(
            entity="cacao",
            name=f"FY-AR-REV-{uuid4().hex[:8]}",
            year_start_date=date(2027, 1, 1),
            year_end_date=date(2027, 12, 31),
            is_closed=False,
            financial_closed=False,
        )
        database.session.add(fiscal_year)
        database.session.flush()
        database.session.add(
            AccountingPeriod(
                entity="cacao",
                fiscal_year_id=fiscal_year.id,
                name=f"Periodo reversa AR {uuid4().hex[:8]}",
                status="open",
                enabled=True,
                is_closed=False,
                start=date(2027, 1, 1),
                end=date(2027, 12, 31),
            )
        )
        database.session.commit()
        reversal = duplicate_journal_as_reversal_draft(
            adjustment_id,
            user_id=actor_id,
            reversal_date_raw=date(2027, 1, 15),
            reason="Reversión interperíodo de aplicación",
        )
        reversal_id = str(reversal.id)
        submit_journal(reversal_id, user_id=actor_id)
        database.session.commit()

        before_reversal_cutoff = date(2027, 1, 14)
        after_reversal_cutoff = date(2027, 1, 15)
        assert report_total(before_reversal_cutoff) == Decimal("60.0000")
        assert report_total(after_reversal_cutoff) == Decimal("100.0000")
        assert ARAPLedgerEntry.document_balance(document_type, invoice_id, as_of_date=before_reversal_cutoff) == Decimal(
            "60.0000"
        )
        assert ARAPLedgerEntry.document_balance(document_type, invoice_id, as_of_date=after_reversal_cutoff) == Decimal(
            "100.0000"
        )
        database.session.refresh(invoice)
        database.session.refresh(open_item)
        assert invoice.outstanding_amount == Decimal("100.0000")
        assert open_item.unallocated_amount == Decimal("100.0000")
        final_original_gl = {
            row.id: (row.ledger_id, row.account_id, row.debit, row.credit)
            for row in database.session.scalars(select(GLEntry).filter_by(voucher_id=adjustment_id)).all()
        }
        assert final_original_gl == original_gl
        reversal_gl = database.session.scalars(select(GLEntry).filter_by(voucher_id=reversal_id)).all()
        assert len(reversal_gl) == len(original_gl)
        assert all(
            sum((row.debit - row.credit for row in reversal_gl if row.ledger_id == ledger_id), Decimal("0")) == 0
            for ledger_id in {row.ledger_id for row in reversal_gl}
        )


@pytest.mark.parametrize("party_type", ["customer", "supplier"])
def test_anulacion_factura_sin_aplicaciones_conserva_ledger(entorno_contable_aislado, monkeypatch, party_type):
    """Una factura sin operaciones posteriores puede anularse con controles activos."""
    app = entorno_contable_aislado.app
    create_invoice = _post_credit_invoice if party_type == "customer" else _post_credit_purchase_invoice
    model = SalesInvoice if party_type == "customer" else PurchaseInvoice
    document_type = "sales_invoice" if party_type == "customer" else "purchase_invoice"
    invoice_id, _, actor_id, actor_name = create_invoice(app)
    with app.app_context():
        invoice = database.session.get(model, invoice_id)
        original = database.session.scalars(select(GLEntry).filter_by(voucher_id=invoice_id, is_reversal=False)).all()
        assert original
        monkeypatch.setitem(app.config, "INTERNAL_CONTROLS_ENFORCE", True)
        with audit_actor(actor_id, actor_name), approved_execution(invoice, actor_id):
            cancel_document(invoice, reason="Factura registrada por error", actor_user_id=actor_id)
        database.session.commit()
        assert invoice.docstatus == 2
        assert ARAPLedgerEntry.document_balance(document_type, invoice_id) == 0
        assert database.session.scalars(select(GLEntry).filter_by(voucher_id=invoice_id, is_reversal=True)).all()


def test_anular_factura_usa_fecha_de_contabilizacion_de_nota_vinculada(entorno_contable, monkeypatch):
    """La nota de entrega vinculada conserva su propia fecha de anulación."""
    with entorno_contable.app.app_context():
        delivery_date = date(2026, 5, 10)
        invoice_date = date(2026, 5, 15)
        delivery_note = DeliveryNote(company="cacao", posting_date=delivery_date, docstatus=1)
        database.session.add(delivery_note)
        database.session.flush()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=invoice_date,
            delivery_note_id=delivery_note.id,
            update_inventory=True,
            docstatus=1,
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="delivery_note",
                source_id=delivery_note.id,
                target_type="sales_invoice",
                target_id=invoice.id,
                company="cacao",
                qty=Decimal("1"),
                amount=Decimal("0"),
                relation_type="invoice_delivery_note",
                status="active",
            )
        )
        database.session.commit()
        actor_id = database.session.execute(select(User.id).where(User.user == "admin")).scalar_one()

        cancellation_calls = []
        sales_services = import_module("cacao_accounting.ventas.services")
        monkeypatch.setattr(
            sales_services,
            "cancel_document",
            lambda document, **kwargs: cancellation_calls.append((document, kwargs)),
        )
        monkeypatch.setattr(sales_services, "_restore_reservation_for_delivery_note", lambda document: None)
        monkeypatch.setattr(sales_services, "log_cancel", lambda document: None)
        monkeypatch.setitem(entorno_contable.app.config, "INTERNAL_CONTROLS_ENFORCE", True)

        with entorno_contable.app.test_request_context():
            _cancel_linked_delivery_note(
                invoice,
                reason="Factura cancelada",
                actor_user_id=actor_id,
            )

        assert invoice.posting_date != delivery_note.posting_date
        assert len(cancellation_calls) == 1
        cancelled_document, cancellation_kwargs = cancellation_calls[0]
        assert cancelled_document.id == delivery_note.id
        assert cancellation_kwargs["cancellation_date"] == delivery_date
        relation = database.session.execute(
            select(DocumentRelation).filter_by(target_id=invoice.id, relation_type="invoice_delivery_note")
        ).scalar_one()
        assert relation.status == "reverted"


def test_reembolso_de_nota_credito_anulado_restaura_saldo_abierto(entorno_contable):
    """Anular un reembolso vuelve a abrir una nota de crédito no aplicada."""
    source_invoice_id, _, _, _ = _post_credit_invoice(entorno_contable.app)
    with entorno_contable.app.app_context():
        customer = database.session.execute(select(Party).where(Party.code == "CLI001")).scalar_one()
        actor = database.session.execute(select(User).where(User.user == "admin")).scalar_one()
        item = database.session.execute(select(Item).where(Item.code == "ART01")).scalar_one()
        uom = database.session.execute(select(UOM).where(UOM.code == "UND")).scalar_one()
        income_account = database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "4101")
        ).scalar_one()
        credit_note = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_date=date(2026, 5, 15),
            document_no=f"NC-{uuid4().hex[:10]}",
            document_type="sales_credit_note",
            is_return=True,
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("40"),
            base_total=Decimal("40"),
            grand_total=Decimal("40"),
            base_grand_total=Decimal("40"),
            outstanding_amount=Decimal("40"),
            base_outstanding_amount=Decimal("40"),
        )
        database.session.add(credit_note)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=credit_note.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom=uom.code,
                rate=Decimal("40"),
                amount=Decimal("40"),
                base_amount=Decimal("40"),
                income_account_id=income_account.id,
            )
        )
        database.session.flush()
        with audit_actor(actor.id, actor.name), approved_execution(credit_note, actor.id):
            submit_document(credit_note)
        database.session.commit()
        assert compute_outstanding_amount(credit_note) == Decimal("40")
        assert Decimal(str(credit_note.outstanding_amount)) == Decimal("40")
        assert ARAPLedgerEntry.document_balance("sales_credit_note", credit_note.id) == Decimal("-40.0000")
        aging = get_aging_report(
            AgingFilters(company="cacao", party_type="customer", party_id=customer.id, as_of_date=date(2026, 5, 20))
        )
        aging_balances = {row.source_id: row.values["outstanding_amount"] for row in aging.rows}
        assert aging_balances == {
            source_invoice_id: Decimal("100.0000"),
            credit_note.id: Decimal("-40.0000"),
        }
        subledger = get_ar_ap_subledger(
            SubledgerFilters(company="cacao", party_type="customer", party_id=customer.id, as_of_date=date(2026, 5, 20))
        )
        subledger_balances = {row.source_id: row.values["outstanding_amount"] for row in subledger.rows}
        assert subledger_balances == aging_balances

        refund_result = create_target_document(
            {
                "target_document_type": "payment_entry",
                "company": "cacao",
                "posting_date": "2026-05-20",
                "payment_type": "pay",
                "party_type": "customer",
                "party_id": customer.id,
                "currency": "NIO",
                "base_currency": "NIO",
                "exchange_rate": "1",
                "lines": [
                    {
                        "source_document_type": "sales_credit_note",
                        "source_document_id": credit_note.id,
                        "allocated_amount": "20",
                    }
                ],
            }
        )
        refund = database.session.get(PaymentEntry, refund_result["target_id"])
        assert refund is not None
        with audit_actor(actor.id, actor.name), approved_execution(refund, actor.id):
            submit_document(refund)
        database.session.commit()

        open_item = database.session.execute(
            select(ARAPOpenItem).where(
                ARAPOpenItem.document_type == "sales_credit_note",
                ARAPOpenItem.document_id == credit_note.id,
            )
        ).scalar_one()
        assert Decimal(str(open_item.unallocated_amount)) == Decimal("20")
        with audit_actor(actor.id, actor.name), approved_execution(refund, actor.id):
            cancel_document(
                refund,
                reason="Reembolso registrado por error",
                actor_user_id=actor.id,
                cancellation_date=date(2026, 5, 20),
            )
        database.session.commit()
        database.session.expire_all()

        credit_note = database.session.get(SalesInvoice, credit_note.id)
        refund = database.session.get(PaymentEntry, refund.id)
        open_item = database.session.execute(
            select(ARAPOpenItem).where(
                ARAPOpenItem.document_type == "sales_credit_note",
                ARAPOpenItem.document_id == credit_note.id,
            )
        ).scalar_one()
        assert refund is not None and refund.docstatus == 2
        assert Decimal(str(credit_note.outstanding_amount)) == Decimal("40")
        assert Decimal(str(credit_note.base_outstanding_amount)) == Decimal("40")
        assert Decimal(str(open_item.unallocated_amount)) == Decimal("40")
