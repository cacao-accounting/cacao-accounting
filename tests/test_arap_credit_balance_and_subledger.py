# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1113/#1116: saldos y pagos de notas de crédito y devoluciones.

El saldo canónico ya descuenta las aplicaciones; la confirmación no debe
restarlas otra vez. El subledger debe orientar el saldo negativo de una
devolución antes de calcular el importe pagado.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.contabilidad.balance_confirmation import get_open_documents_at_cutoff
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Party,
    PaymentEntry,
    PurchaseInvoice,
    SalesInvoice,
    database,
)
from cacao_accounting.reportes.services import SubledgerFilters, get_ar_ap_subledger

CORTE = date(2026, 6, 1)


def _subledger_document_row(party_type: str, party_id: str, document_id: str):
    """Return one document row from the public AR/AP subledger report."""
    report = get_ar_ap_subledger(SubledgerFilters(company="cacao", party_type=party_type, party_id=party_id, as_of_date=CORTE))
    return next(row for row in report.rows if row.source_id == str(document_id))


def _customer_id() -> str:
    """Devuelve el cliente del escenario contable."""
    return str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())


def _supplier_id() -> str:
    """Devuelve el proveedor del escenario contable."""
    return str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())


def test_subledger_solo_abiertos_respeta_fecha_y_totales(entorno_contable_aislado):
    """Una nota liquidada desaparece solo después de su aplicación."""
    with entorno_contable_aislado.app.app_context():
        party_id = _customer_id()
        closed_note = _credit_note(party_id, Decimal("500"), "sales_credit_note", is_return=False)
        open_note = _credit_note(party_id, Decimal("200"), "sales_credit_note", is_return=False)
        _ledger_row(closed_note, party_id, Decimal("-500"), "opening")
        _ledger_row(closed_note, party_id, Decimal("500"), "allocation", posting_date=date(2026, 5, 25))
        _ledger_row(open_note, party_id, Decimal("-200"), "opening")
        database.session.commit()

        def report(cutoff, open_only):
            return get_ar_ap_subledger(
                SubledgerFilters(
                    company="cacao", party_type="customer", party_id=party_id, as_of_date=cutoff, open_only=open_only
                )
            )

        before = report(date(2026, 5, 20), True)
        after = report(CORTE, True)
        complete = report(CORTE, False)
        assert {row.source_id for row in before.rows} == {closed_note.id, open_note.id}
        assert {row.source_id for row in after.rows} == {open_note.id}
        assert {row.source_id for row in complete.rows} == {closed_note.id, open_note.id}
        assert after.totals["outstanding_amount"] == Decimal("-200")
        assert after.totals["original_amount"] == Decimal("-200")


def test_subledger_solo_abiertos_incluye_anticipos_pendientes(entorno_contable_aislado):
    """Un cobro queda fuera únicamente después de aplicar todo su anticipo."""
    with entorno_contable_aislado.app.app_context():
        party_id = _customer_id()
        payment = PaymentEntry(
            company="cacao",
            party_type="customer",
            party_id=party_id,
            payment_type="receive",
            docstatus=1,
            posting_date=date(2026, 5, 15),
            currency="NIO",
            received_amount=Decimal("100"),
            base_received_amount=Decimal("100"),
        )
        database.session.add(payment)
        database.session.flush()
        for posting_date, event_type, amount in (
            (date(2026, 5, 15), "opening", Decimal("-100")),
            (date(2026, 5, 20), "allocation", Decimal("100")),
        ):
            database.session.add(
                ARAPLedgerEntry(
                    company="cacao",
                    ledger_type="ar",
                    party_type="customer",
                    party_id=party_id,
                    document_type="payment_entry",
                    document_id=str(payment.id),
                    document_no="COBRO-2840",
                    posting_date=posting_date,
                    event_type=event_type,
                    currency="NIO",
                    document_amount=amount,
                )
            )
        database.session.commit()

        def report(cutoff):
            return get_ar_ap_subledger(
                SubledgerFilters(company="cacao", party_type="customer", party_id=party_id, as_of_date=cutoff, open_only=True)
            )

        assert [row.source_id for row in report(date(2026, 5, 19)).rows] == [payment.id]
        assert report(date(2026, 5, 20)).rows == []


def _credit_note(party_id: str, amount: Decimal, document_type: str, is_return: bool) -> SalesInvoice:
    """Crea una nota de crédito/devolución publicada."""
    document = SalesInvoice(
        company="cacao",
        customer_id=party_id,
        document_type=document_type,
        is_return=is_return,
        posting_date=date(2026, 5, 15),
        docstatus=1,
        total=amount,
        grand_total=amount,
        base_total=amount,
        base_grand_total=amount,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(document)
    database.session.flush()
    return document


def _ledger_row(
    document: SalesInvoice,
    party_id: str,
    amount: Decimal,
    event_type: str,
    posting_date: date = date(2026, 5, 15),
) -> ARAPLedgerEntry:
    """Registra una fila AR canónica para el documento."""
    row = ARAPLedgerEntry(
        company="cacao",
        ledger_type="ar",
        party_type="customer",
        party_id=party_id,
        document_type=str(document.document_type),
        document_id=str(document.id),
        document_no=document.document_no or str(document.id),
        posting_date=posting_date,
        event_type=event_type,
        currency="NIO",
        document_amount=amount,
    )
    database.session.add(row)
    database.session.flush()
    return row


def test_confirmacion_conserva_la_rama_legacy_sin_ledger_canonico(entorno_contable_aislado):
    """Sin apertura canónica se mantiene la deducción legacy de aplicaciones."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        _credit_note(party_id, Decimal("500"), "sales_credit_note", is_return=False)
        database.session.commit()

        items = get_open_documents_at_cutoff("cacao", party_id, "customer", CORTE)

        assert len(items) == 1
        assert Decimal(items[0]["outstanding_amount"]) == Decimal("-500")


def test_confirmacion_nota_canonica_totalmente_aplicada_no_queda_abierta(entorno_contable_aislado):
    """Una nota canónica de 500 con 500 aplicados no expone saldo abierto (#1113)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        note = _credit_note(party_id, Decimal("500"), "sales_credit_note", is_return=False)
        _ledger_row(note, party_id, Decimal("-500"), "opening")
        _ledger_row(note, party_id, Decimal("500"), "allocation")
        database.session.commit()

        assert not get_open_documents_at_cutoff("cacao", party_id, "customer", CORTE)


def test_subledger_devolucion_sin_aplicaciones_no_reporta_pago(entorno_contable_aislado):
    """Una devolución de 20 sin aplicaciones tiene paid cero y saldo 20 (#1116)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        document = _credit_note(party_id, Decimal("20"), "sales_invoice", is_return=True)
        _ledger_row(document, party_id, Decimal("-20"), "opening")
        database.session.commit()

        row = _subledger_document_row("customer", party_id, document.id)

        assert row.values["paid_amount"] == Decimal("0")
        assert row.values["outstanding_amount"] == Decimal("-20")


def test_subledger_devolucion_parcialmente_aplicada_reporta_solo_lo_aplicado(entorno_contable_aislado):
    """Una devolución de 20 con 5 aplicados reporta paid 5 y saldo 15 (#1116)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        document = _credit_note(party_id, Decimal("20"), "sales_invoice", is_return=True)
        _ledger_row(document, party_id, Decimal("-20"), "opening")
        _ledger_row(document, party_id, Decimal("5"), "allocation")
        database.session.commit()

        row = _subledger_document_row("customer", party_id, document.id)

        assert row.values["paid_amount"] == Decimal("-5")
        assert row.values["outstanding_amount"] == Decimal("-15")


def _purchase_return(party_id: str, amount: Decimal) -> PurchaseInvoice:
    """Crea una devolución de compra publicada en la moneda funcional."""
    document = PurchaseInvoice(
        company="cacao",
        supplier_id=party_id,
        supplier_name="Proveedor Principal SA",
        document_type="purchase_invoice",
        is_return=True,
        posting_date=date(2026, 5, 15),
        docstatus=1,
        total=amount,
        grand_total=amount,
        base_total=amount,
        base_grand_total=amount,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(document)
    database.session.flush()
    return document


def _ap_ledger_row(
    document: PurchaseInvoice,
    party_id: str,
    amount: Decimal,
    event_type: str,
) -> ARAPLedgerEntry:
    """Registra una fila AP canónica para la devolución de compra."""
    row = ARAPLedgerEntry(
        company="cacao",
        ledger_type="ap",
        party_type="supplier",
        party_id=party_id,
        document_type=str(document.document_type),
        document_id=str(document.id),
        document_no=document.document_no or str(document.id),
        posting_date=date(2026, 5, 15),
        event_type=event_type,
        currency="NIO",
        document_amount=amount,
    )
    database.session.add(row)
    database.session.flush()
    return row


def test_subledger_devolucion_compra_sin_aplicaciones_no_reporta_pago(entorno_contable_aislado):
    """El espejo AP de una devolución sin aplicaciones deja paid 0 y saldo 20 (#1116)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _supplier_id()
        document = _purchase_return(party_id, Decimal("20"))
        _ap_ledger_row(document, party_id, Decimal("-20"), "opening")
        database.session.commit()

        row = _subledger_document_row("supplier", party_id, document.id)

        assert row.values["paid_amount"] == Decimal("0")
        assert row.values["outstanding_amount"] == Decimal("-20")


def test_subledger_devolucion_compra_parcialmente_aplicada_reporta_solo_lo_aplicado(entorno_contable_aislado):
    """El espejo AP de una devolución con 5 aplicados reporta paid 5 y saldo 15."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _supplier_id()
        document = _purchase_return(party_id, Decimal("20"))
        _ap_ledger_row(document, party_id, Decimal("-20"), "opening")
        _ap_ledger_row(document, party_id, Decimal("5"), "allocation")
        database.session.commit()

        row = _subledger_document_row("supplier", party_id, document.id)

        assert row.values["paid_amount"] == Decimal("-5")
        assert row.values["outstanding_amount"] == Decimal("-15")
