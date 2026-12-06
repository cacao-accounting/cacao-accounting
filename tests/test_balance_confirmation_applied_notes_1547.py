# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1547: la confirmación refleja notas aplicadas por relación documental.

La aplicación de una nota puede vivir solo en ``DocumentRelation`` y no generar
una asignación en el ledger de la nota. El saldo de la factura debe quedar neto
y la nota aplicada no debe presentarse como abierta, sin descontar dos veces las
aplicaciones que el ledger ya refleja.
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.balance_confirmation import get_open_documents_at_cutoff
from cacao_accounting.database import (
    ARAPLedgerEntry,
    DocumentRelation,
    Party,
    PurchaseInvoice,
    SalesInvoice,
    database,
)

CORTE = date(2026, 6, 1)


def _customer_id() -> str:
    """Devuelve el cliente del escenario contable."""
    return str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())


def _supplier_id() -> str:
    """Devuelve el proveedor del escenario contable."""
    return str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())


def _sales_document(party_id: str, amount: Decimal, document_type: str = "sales_invoice") -> SalesInvoice:
    """Crea una factura o nota de venta publicada."""
    document = SalesInvoice(
        company="cacao",
        customer_id=party_id,
        document_type=document_type,
        is_return=document_type in {"sales_credit_note", "sales_return"},
        posting_date=date(2026, 5, 10),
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


def _purchase_document(party_id: str, amount: Decimal, document_type: str = "purchase_invoice") -> PurchaseInvoice:
    """Crea una factura o nota de compra publicada."""
    document = PurchaseInvoice(
        company="cacao",
        supplier_id=party_id,
        supplier_name="Proveedor Principal SA",
        document_type=document_type,
        is_return=document_type == "purchase_credit_note",
        posting_date=date(2026, 5, 10),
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


def _ledger_row(document: object, party_id: str, ledger_type: str, amount: Decimal, event_type: str) -> None:
    """Registra un movimiento canónico AR/AP para el documento."""
    database.session.add(
        ARAPLedgerEntry(
            company="cacao",
            ledger_type=ledger_type,
            party_type="customer" if ledger_type == "ar" else "supplier",
            party_id=party_id,
            document_type=str(document.document_type),
            document_id=str(document.id),
            document_no=document.document_no or str(document.id),
            posting_date=date(2026, 5, 10),
            event_type=event_type,
            currency="NIO",
            document_amount=amount,
        )
    )
    database.session.flush()


def _relation(
    invoice: object,
    note: object,
    amount: Decimal,
    *,
    status: str = "active",
    ended_at: datetime | None = None,
) -> DocumentRelation:
    """Vincula una nota con la factura que revierte."""
    relation = DocumentRelation(
        source_type=str(invoice.document_type),
        source_id=str(invoice.id),
        target_type=str(note.document_type),
        target_id=str(note.id),
        company="cacao",
        qty=Decimal("1"),
        amount=amount,
        relation_type="invoice_reversal",
        status=status,
        created=datetime(2026, 5, 1, tzinfo=UTC),
        cancelled_at=ended_at if status == "cancelled" else None,
        reversed_at=ended_at if status == "reverted" else None,
    )
    database.session.add(relation)
    database.session.flush()
    return relation


def _items_by_id(items: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    """Indexa las partidas abiertas por identificador documental."""
    return {str(item["document_id"]): item for item in items}


def test_confirmacion_neta_factura_y_oculta_nota_aplicada(entorno_contable_aislado):
    """Factura de 100 con nota de 30 aplicada: factura 70 y nota cerrada."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        invoice = _sales_document(party_id, Decimal("100"))
        _ledger_row(invoice, party_id, "ar", Decimal("100"), "opening")
        note = _sales_document(party_id, Decimal("30"), "sales_credit_note")
        _ledger_row(note, party_id, "ar", Decimal("-30"), "opening")
        _relation(invoice, note, Decimal("30"))
        database.session.commit()

        items = _items_by_id(get_open_documents_at_cutoff("cacao", party_id, "customer", CORTE))

        assert Decimal(items[invoice.id]["outstanding_amount"]) == Decimal("70")
        assert note.id not in items


def test_confirmacion_nota_parcialmente_aplicada_conserva_su_saldo(entorno_contable_aislado):
    """Una nota de 30 con 10 aplicados deja la factura en 90 y la nota en -20."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        invoice = _sales_document(party_id, Decimal("100"))
        _ledger_row(invoice, party_id, "ar", Decimal("100"), "opening")
        note = _sales_document(party_id, Decimal("30"), "sales_credit_note")
        _ledger_row(note, party_id, "ar", Decimal("-30"), "opening")
        _relation(invoice, note, Decimal("10"))
        database.session.commit()

        items = _items_by_id(get_open_documents_at_cutoff("cacao", party_id, "customer", CORTE))

        assert Decimal(items[invoice.id]["outstanding_amount"]) == Decimal("90")
        assert Decimal(items[note.id]["outstanding_amount"]) == Decimal("-20")


def test_confirmacion_relacion_cancelada_antes_del_corte_no_descuenta(entorno_contable_aislado):
    """Una aplicación cancelada antes del corte no altera factura ni nota."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        invoice = _sales_document(party_id, Decimal("100"))
        _ledger_row(invoice, party_id, "ar", Decimal("100"), "opening")
        note = _sales_document(party_id, Decimal("30"), "sales_credit_note")
        _ledger_row(note, party_id, "ar", Decimal("-30"), "opening")
        _relation(
            invoice,
            note,
            Decimal("30"),
            status="cancelled",
            ended_at=datetime(2026, 5, 20, 12, tzinfo=UTC),
        )
        database.session.commit()

        items = _items_by_id(get_open_documents_at_cutoff("cacao", party_id, "customer", CORTE))

        assert Decimal(items[invoice.id]["outstanding_amount"]) == Decimal("100")
        assert Decimal(items[note.id]["outstanding_amount"]) == Decimal("-30")


def test_confirmacion_relacion_revertida_despues_del_corte_sigue_aplicada(entorno_contable_aislado):
    """Una reversión posterior al corte conserva la aplicación histórica."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        invoice = _sales_document(party_id, Decimal("100"))
        _ledger_row(invoice, party_id, "ar", Decimal("100"), "opening")
        note = _sales_document(party_id, Decimal("30"), "sales_credit_note")
        _ledger_row(note, party_id, "ar", Decimal("-30"), "opening")
        _relation(
            invoice,
            note,
            Decimal("30"),
            status="reverted",
            ended_at=datetime(2026, 7, 1, 12, tzinfo=UTC),
        )
        database.session.commit()

        items = _items_by_id(get_open_documents_at_cutoff("cacao", party_id, "customer", CORTE))

        assert Decimal(items[invoice.id]["outstanding_amount"]) == Decimal("70")
        assert note.id not in items


@pytest.mark.parametrize("status", ["cancelled", "reverted"])
def test_confirmacion_relacion_termina_en_la_fecha_de_corte(entorno_contable_aislado, status: str):
    """Una relación terminada el mismo día del corte ya no se aplica."""
    app = entorno_contable_aislado.app
    ended_at = datetime(2026, 6, 1, 23, 59, tzinfo=UTC)
    with app.app_context():
        party_id = _customer_id()
        invoice = _sales_document(party_id, Decimal("100"))
        _ledger_row(invoice, party_id, "ar", Decimal("100"), "opening")
        note = _sales_document(party_id, Decimal("30"), "sales_credit_note")
        _ledger_row(note, party_id, "ar", Decimal("-30"), "opening")
        _relation(
            invoice,
            note,
            Decimal("30"),
            status=status,
            ended_at=ended_at,
        )
        database.session.commit()

        items = _items_by_id(get_open_documents_at_cutoff("cacao", party_id, "customer", CORTE))

        assert Decimal(items[invoice.id]["outstanding_amount"]) == Decimal("100")
        assert Decimal(items[note.id]["outstanding_amount"]) == Decimal("-30")


def test_confirmacion_no_descuenta_dos_veces_la_aplicacion_del_ledger(entorno_contable_aislado):
    """Una asignación ya registrada en el ledger no se resta de nuevo (#1113)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        note = _sales_document(party_id, Decimal("500"), "sales_credit_note")
        _ledger_row(note, party_id, "ar", Decimal("-500"), "opening")
        _ledger_row(note, party_id, "ar", Decimal("200"), "allocation")
        database.session.commit()

        items = _items_by_id(get_open_documents_at_cutoff("cacao", party_id, "customer", CORTE))

        assert Decimal(items[note.id]["outstanding_amount"]) == Decimal("-300")


def test_confirmacion_legacy_descuenta_la_relacion_una_sola_vez(entorno_contable_aislado):
    """Sin ledger canónico la relación descuenta la nota una sola vez."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _customer_id()
        invoice = _sales_document(party_id, Decimal("1000"))
        note = _sales_document(party_id, Decimal("500"), "sales_credit_note")
        _relation(invoice, note, Decimal("200"))
        database.session.commit()

        items = _items_by_id(get_open_documents_at_cutoff("cacao", party_id, "customer", CORTE))

        assert Decimal(items[invoice.id]["outstanding_amount"]) == Decimal("800")
        assert Decimal(items[note.id]["outstanding_amount"]) == Decimal("-300")


def test_confirmacion_nota_compra_aplicada_cierra_su_saldo(entorno_contable_aislado):
    """El espejo AP deja la factura de compra neta y la nota aplicada cerrada."""
    app = entorno_contable_aislado.app
    with app.app_context():
        party_id = _supplier_id()
        invoice = _purchase_document(party_id, Decimal("100"))
        _ledger_row(invoice, party_id, "ap", Decimal("100"), "opening")
        note = _purchase_document(party_id, Decimal("30"), "purchase_credit_note")
        _ledger_row(note, party_id, "ap", Decimal("-30"), "opening")
        _relation(invoice, note, Decimal("30"))
        database.session.commit()

        items = _items_by_id(get_open_documents_at_cutoff("cacao", party_id, "supplier", CORTE))

        assert Decimal(items[invoice.id]["outstanding_amount"]) == Decimal("70")
        assert note.id not in items
