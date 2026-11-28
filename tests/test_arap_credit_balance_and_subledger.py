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

from cacao_accounting.contabilidad.balance_confirmation import _invoice_open_items
from cacao_accounting.database import (
    ARAPLedgerEntry,
    DocumentRelation,
    Party,
    PurchaseInvoice,
    SalesInvoice,
    database,
)
from cacao_accounting.reportes.services import _subledger_document_amounts

CORTE = date(2026, 6, 1)


def _customer_id() -> str:
    """Devuelve el cliente del escenario contable."""
    return str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())


def _supplier_id() -> str:
    """Devuelve el proveedor del escenario contable."""
    return str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())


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
        posting_date=date(2026, 5, 15),
        event_type=event_type,
        currency="NIO",
        document_amount=amount,
    )
    database.session.add(row)
    database.session.flush()
    return row


def test_confirmacion_no_descuenta_dos_veces_la_nota_aplicada(entorno_contable_aislado):
    """Una nota de 500 con 200 aplicados conserva un saldo de 300 (#1113)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        note = _credit_note(party_id, Decimal("500"), "sales_credit_note", is_return=False)
        _ledger_row(note, party_id, Decimal("-500"), "opening")
        _ledger_row(note, party_id, Decimal("200"), "allocation")
        database.session.commit()

        items = _invoice_open_items("cacao", party_id, "customer", CORTE)

        assert len(items) == 1
        assert Decimal(items[0]["outstanding_amount"]) == Decimal("-300")


def test_confirmacion_conserva_la_rama_legacy_sin_ledger_canonico(entorno_contable_aislado):
    """Sin apertura canónica se mantiene la deducción legacy de aplicaciones."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        _credit_note(party_id, Decimal("500"), "sales_credit_note", is_return=False)
        database.session.commit()

        items = _invoice_open_items("cacao", party_id, "customer", CORTE)

        assert len(items) == 1
        assert Decimal(items[0]["outstanding_amount"]) == Decimal("-500")


def _legacy_application(note: SalesInvoice, party_id: str, amount: Decimal) -> None:
    """Registra una aplicación legacy de la nota a una factura de venta."""
    invoice = SalesInvoice(
        company="cacao",
        customer_id=party_id,
        document_type="sales_invoice",
        posting_date=date(2026, 5, 10),
        docstatus=1,
        total=Decimal("1000"),
        grand_total=Decimal("1000"),
        base_total=Decimal("1000"),
        base_grand_total=Decimal("1000"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(invoice)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type="sales_invoice",
            source_id=str(invoice.id),
            target_type=str(note.document_type),
            target_id=str(note.id),
            company="cacao",
            amount=amount,
            qty=amount,
            relation_type="invoice_reversal",
            status="active",
        )
    )
    database.session.flush()


def test_confirmacion_nota_canonica_totalmente_aplicada_no_queda_abierta(entorno_contable_aislado):
    """Una nota canónica de 500 con 500 aplicados no expone saldo abierto (#1113)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        note = _credit_note(party_id, Decimal("500"), "sales_credit_note", is_return=False)
        _ledger_row(note, party_id, Decimal("-500"), "opening")
        _ledger_row(note, party_id, Decimal("500"), "allocation")
        database.session.commit()

        assert _invoice_open_items("cacao", party_id, "customer", CORTE) == []


def test_confirmacion_nota_legacy_parcialmente_aplicada_descuenta_una_vez(entorno_contable_aislado):
    """Una nota legacy de 500 con 200 aplicados expone 300, sin doble descuento."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        note = _credit_note(party_id, Decimal("500"), "sales_credit_note", is_return=False)
        _legacy_application(note, party_id, Decimal("200"))
        database.session.commit()

        items = _invoice_open_items("cacao", party_id, "customer", CORTE)

        nota = next((item for item in items if item["document_id"] == note.id), None)
        assert nota is not None
        assert Decimal(nota["outstanding_amount"]) == Decimal("-300")


def test_confirmacion_nota_legacy_totalmente_aplicada_no_queda_abierta(entorno_contable_aislado):
    """Una nota legacy de 500 con 500 aplicados no expone saldo abierto."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        note = _credit_note(party_id, Decimal("500"), "sales_credit_note", is_return=False)
        _legacy_application(note, party_id, Decimal("500"))
        database.session.commit()

        notes_open = [
            item for item in _invoice_open_items("cacao", party_id, "customer", CORTE) if item["document_id"] == note.id
        ]

        assert notes_open == []


def test_subledger_devolucion_sin_aplicaciones_no_reporta_pago(entorno_contable_aislado):
    """Una devolución de 20 sin aplicaciones tiene paid cero y saldo 20 (#1116)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        document = _credit_note(party_id, Decimal("20"), "sales_invoice", is_return=True)
        _ledger_row(document, party_id, Decimal("-20"), "opening")
        database.session.commit()

        paid, outstanding = _subledger_document_amounts(document, "sales_invoice", "cacao", CORTE)

        assert paid == Decimal("0")
        assert outstanding == Decimal("20")


def test_subledger_devolucion_parcialmente_aplicada_reporta_solo_lo_aplicado(entorno_contable_aislado):
    """Una devolución de 20 con 5 aplicados reporta paid 5 y saldo 15 (#1116)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        document = _credit_note(party_id, Decimal("20"), "sales_invoice", is_return=True)
        _ledger_row(document, party_id, Decimal("-20"), "opening")
        _ledger_row(document, party_id, Decimal("5"), "allocation")
        database.session.commit()

        paid, outstanding = _subledger_document_amounts(document, "sales_invoice", "cacao", CORTE)

        assert paid == Decimal("5")
        assert outstanding == Decimal("15")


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

        paid, outstanding = _subledger_document_amounts(document, "purchase_invoice", "cacao", CORTE)

        assert paid == Decimal("0")
        assert outstanding == Decimal("20")


def test_subledger_devolucion_compra_parcialmente_aplicada_reporta_solo_lo_aplicado(entorno_contable_aislado):
    """El espejo AP de una devolución con 5 aplicados reporta paid 5 y saldo 15."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _supplier_id()
        document = _purchase_return(party_id, Decimal("20"))
        _ap_ledger_row(document, party_id, Decimal("-20"), "opening")
        _ap_ledger_row(document, party_id, Decimal("5"), "allocation")
        database.session.commit()

        paid, outstanding = _subledger_document_amounts(document, "purchase_invoice", "cacao", CORTE)

        assert paid == Decimal("5")
        assert outstanding == Decimal("15")
