# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2665: una nota de crédito no consume más AP que el saldo abierto de su factura.

Una factura de compra parcialmente pagada conserva un saldo abierto menor a su
valor comercial. La nota de crédito puede emitirse por el valor comercial
completo (por ejemplo, una devolución total), pero la aplicación documental
solo puede consumir lo que sigue pendiente en la factura. El excedente debe
permanecer como crédito abierto de la nota para que aging y subledger sigan
conciliando con el ledger AR/AP.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from cacao_accounting.compras.services import _persist_purchase_reversal_relation
from cacao_accounting.database import ARAPLedgerEntry, DocumentRelation, Party, PurchaseInvoice, database
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.reportes.services import AgingFilters, SubledgerFilters, get_aging_report, get_ar_ap_subledger

FECHA = date(2026, 5, 15)
AS_OF = date(2099, 12, 31)
PAYMENT_ID = "01PAYMENT2665000000000001"


def _supplier_id() -> str:
    """Devuelve el proveedor sembrado por el entorno aislado."""
    return str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())


def _purchase_document(
    supplier_id: str,
    amount: Decimal,
    document_type: str,
    document_no: str,
    *,
    reversal_of: str | None = None,
) -> PurchaseInvoice:
    """Crea una factura o nota de compra aprobada en moneda funcional."""
    document = PurchaseInvoice(
        company="cacao",
        supplier_id=supplier_id,
        supplier_name="Proveedor Principal SA",
        document_type=document_type,
        credit_note_type="commercial_adjustment" if document_type == "purchase_credit_note" else None,
        is_return=document_type == "purchase_credit_note",
        reversal_of=reversal_of,
        document_no=document_no,
        posting_date=FECHA,
        docstatus=1,
        total=amount,
        grand_total=amount,
        base_total=amount,
        base_grand_total=amount,
        outstanding_amount=amount,
        base_outstanding_amount=amount,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(document)
    database.session.flush()
    return document


def _ledger_row(
    document: PurchaseInvoice,
    amount: Decimal,
    event_type: str,
    *,
    reference_id: str | None = None,
) -> ARAPLedgerEntry:
    """Registra un movimiento AP canónico del documento indicado."""
    row = ARAPLedgerEntry(
        company="cacao",
        ledger_type="AP",
        party_type="supplier",
        party_id=str(document.supplier_id),
        document_type=str(document.document_type),
        document_id=str(document.id),
        document_no=document.document_no or str(document.id),
        posting_date=FECHA,
        event_type=event_type,
        currency="NIO",
        document_amount=amount,
        reference_type="payment_entry" if reference_id else None,
        reference_id=reference_id,
    )
    database.session.add(row)
    database.session.flush()
    return row


def _active_relation(note: PurchaseInvoice) -> DocumentRelation:
    """Lee la relación de reversión vigente entre la nota y su factura."""
    return database.session.execute(
        select(DocumentRelation).filter_by(
            source_type="purchase_invoice",
            source_id=note.reversal_of,
            target_type="purchase_credit_note",
            target_id=note.id,
            relation_type="invoice_reversal",
            status="active",
        )
    ).scalar_one()


def _party_ledger_balance(supplier_id: str) -> Decimal:
    """Suma el ledger AP del proveedor, equivalente al saldo del mayor de CxP."""
    return Decimal(
        str(
            database.session.execute(
                select(func.coalesce(func.sum(ARAPLedgerEntry.document_amount), 0)).where(
                    ARAPLedgerEntry.party_id == supplier_id
                )
            ).scalar_one()
        )
    )


def _assert_reports_reconcile(supplier_id: str) -> None:
    """Exige que aging y subledger concilien contra el ledger AP del tercero."""
    expected = _party_ledger_balance(supplier_id)
    assert expected == Decimal("-500")
    filters = dict(company="cacao", party_type="supplier", party_id=supplier_id, as_of_date=AS_OF)
    subledger = get_ar_ap_subledger(SubledgerFilters(**filters))
    aging = get_aging_report(AgingFilters(**filters))
    assert subledger.totals["outstanding_amount"] == expected
    assert aging.totals["total"] == expected


def test_nota_credito_no_consume_el_saldo_de_un_pago_parcial(entorno_contable_aislado):
    """La nota de 900 sobre una factura de 1000 con pago de 600 deja 500 a favor."""
    with entorno_contable_aislado.app.app_context():
        supplier_id = _supplier_id()
        invoice = _purchase_document(supplier_id, Decimal("1000"), "purchase_invoice", "PI-2665-0001")
        _ledger_row(invoice, Decimal("1000"), "opening")
        _ledger_row(invoice, Decimal("-600"), "allocation", reference_id=PAYMENT_ID)
        note = _purchase_document(
            supplier_id,
            Decimal("900"),
            "purchase_credit_note",
            "CN-2665-0001",
            reversal_of=str(invoice.id),
        )
        _ledger_row(note, Decimal("-900"), "opening")

        _persist_purchase_reversal_relation(note)

        relation = _active_relation(note)
        assert relation.amount == Decimal("400")
        # El excedente no desaparece: queda como crédito abierto de la nota.
        assert compute_outstanding_amount(note, signed=True) == Decimal("-500")
        assert compute_outstanding_amount(invoice, as_of_date=AS_OF) == Decimal("0")
        _assert_reports_reconcile(supplier_id)


def test_revision_de_la_nota_recalcula_el_saldo_tras_el_pago(entorno_contable_aislado):
    """Una relación previa al pago se reemplaza por otra acotada al aprobar de nuevo."""
    with entorno_contable_aislado.app.app_context():
        supplier_id = _supplier_id()
        invoice = _purchase_document(supplier_id, Decimal("1000"), "purchase_invoice", "PI-2665-0002")
        _ledger_row(invoice, Decimal("1000"), "opening")
        note = _purchase_document(
            supplier_id,
            Decimal("900"),
            "purchase_credit_note",
            "CN-2665-0002",
            reversal_of=str(invoice.id),
        )
        _ledger_row(note, Decimal("-900"), "opening")
        _persist_purchase_reversal_relation(note)
        original = _active_relation(note)
        assert original.amount == Decimal("900")

        _ledger_row(invoice, Decimal("-600"), "allocation", reference_id=PAYMENT_ID)
        _persist_purchase_reversal_relation(note)

        database.session.expire_all()
        assert database.session.get(DocumentRelation, original.id).status == "reverted"
        replacement = _active_relation(note)
        assert replacement.id != original.id
        assert replacement.amount == Decimal("400")
        assert compute_outstanding_amount(note, signed=True) == Decimal("-500")
        _assert_reports_reconcile(supplier_id)


def test_nota_dentro_del_saldo_abierto_se_aplica_completa(entorno_contable_aislado):
    """Una nota menor al saldo pendiente no se recorta y cierra la factura en cero."""
    with entorno_contable_aislado.app.app_context():
        supplier_id = _supplier_id()
        invoice = _purchase_document(supplier_id, Decimal("1000"), "purchase_invoice", "PI-2665-0003")
        _ledger_row(invoice, Decimal("1000"), "opening")
        _ledger_row(invoice, Decimal("-600"), "allocation", reference_id=PAYMENT_ID)
        note = _purchase_document(
            supplier_id,
            Decimal("300"),
            "purchase_credit_note",
            "CN-2665-0003",
            reversal_of=str(invoice.id),
        )
        _ledger_row(note, Decimal("-300"), "opening")

        _persist_purchase_reversal_relation(note)

        assert _active_relation(note).amount == Decimal("300")
        assert compute_outstanding_amount(note, signed=True) == Decimal("0")
        assert compute_outstanding_amount(invoice, as_of_date=AS_OF) == Decimal("100")
        assert _party_ledger_balance(supplier_id) == Decimal("100")


def test_subledger_y_aging_conservan_nota_debito_y_saldos_ledger(entorno_contable_aislado):
    """El reporte concilia documentos aunque una relacion historica exceda el saldo."""
    with entorno_contable_aislado.app.app_context():
        supplier_id = _supplier_id()
        invoice = _purchase_document(supplier_id, Decimal("1000"), "purchase_invoice", "PI-2665-0004")
        _ledger_row(invoice, Decimal("1000"), "opening")
        _ledger_row(invoice, Decimal("-600"), "allocation", reference_id=PAYMENT_ID)

        credit_note = _purchase_document(
            supplier_id,
            Decimal("900"),
            "purchase_credit_note",
            "CN-2665-0004",
            reversal_of=str(invoice.id),
        )
        _ledger_row(credit_note, Decimal("-900"), "opening")
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="purchase_invoice",
                source_id=str(invoice.id),
                target_type="purchase_credit_note",
                target_id=str(credit_note.id),
                relation_type="invoice_reversal",
                qty=Decimal("1"),
                amount=Decimal("900"),
                revision=1,
                status="active",
            )
        )

        other_invoice = _purchase_document(supplier_id, Decimal("1150"), "purchase_invoice", "PI-2665-0005")
        _ledger_row(other_invoice, Decimal("1150"), "opening")
        debit_note = _purchase_document(
            supplier_id,
            Decimal("100"),
            "purchase_debit_note",
            "DN-2665-0001",
            reversal_of=str(other_invoice.id),
        )
        _ledger_row(debit_note, Decimal("100"), "opening")
        database.session.flush()

        filters = dict(company="cacao", party_type="supplier", party_id=supplier_id, as_of_date=AS_OF)
        subledger = get_ar_ap_subledger(SubledgerFilters(**filters))
        aging = get_aging_report(AgingFilters(**filters))
        subledger_by_id = {row.source_id: row for row in subledger.rows}
        aging_by_id = {row.source_id: row for row in aging.rows}

        expected = {
            str(invoice.id): Decimal("400"),
            str(credit_note.id): Decimal("-900"),
            str(other_invoice.id): Decimal("1150"),
            str(debit_note.id): Decimal("100"),
        }
        assert {key: subledger_by_id[key].values["outstanding_amount"] for key in expected} == expected
        assert {key: aging_by_id[key].values["outstanding_amount"] for key in expected} == expected
        assert subledger.totals["outstanding_amount"] == Decimal("750")
        assert aging.totals["total"] == Decimal("750")
