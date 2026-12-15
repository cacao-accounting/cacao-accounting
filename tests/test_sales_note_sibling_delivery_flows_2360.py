# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2360: una nota contra la factura A no puede usar la entrega hermana B.

El escenario persiste dos entregas parciales de la misma orden, cada una
facturada por separado, con sus líneas, relaciones documentales y saldo AR.
La nota contra A que referencia la entrega B debe rechazarse en alta, edición
y envío sin mutar líneas, relaciones, saldo ni evidencia contable.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    GLEntry,
    Item,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    SalesOrder,
    SalesOrderItem,
    User,
    database,
)
from cacao_accounting.document_flow import create_document_relation
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company

FECHA_ORDEN = date(2026, 5, 1)
FECHA_ENTREGA = date(2026, 5, 5)
FECHA_FACTURA = date(2026, 5, 10)
FECHA_NOTA = date(2026, 5, 20)
RUTA_NUEVA = "/sales/sales-invoice/new"
RUTA_EDICION = "/sales/sales-invoice/{invoice_id}/edit"
RUTA_ENVIO = "/sales/sales-invoice/{invoice_id}/submit"


def _cliente(app):
    """Autentica al administrador de la aplicación aislada."""
    client = app.test_client()
    with app.app_context():
        admin_id = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one().id
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True
    return client


def _mensajes_flash(client) -> list[str]:
    """Devuelve los mensajes pendientes en la sesión del cliente."""
    with client.session_transaction() as session:
        return [str(message) for _category, message in session.get("_flashes", [])]


def _formulario_nota(sources: dict[str, str], entrega: str, *, rate: str = "25") -> dict[str, str]:
    """Formulario mínimo de una nota de crédito contra la factura A."""
    if entrega == sources["delivery_a_id"]:
        source_item = sources["delivery_a_line_id"]
    else:
        source_item = sources["delivery_b_line_id"]
    return {
        "company": "cacao",
        "customer_id": sources["customer_id"],
        "posting_date": FECHA_NOTA.isoformat(),
        "document_type": "sales_credit_note",
        "from_invoice": sources["invoice_a_id"],
        "from_note": entrega,
        "transaction_currency": "USD",
        "remarks": "",
        "item_code_0": "ART01",
        "item_name_0": "Articulo Comercial",
        "qty_0": "1",
        "uom_0": "UND",
        "rate_0": rate,
        "discount_percentage_0": "0",
        "source_type_0": "delivery_note",
        "source_id_0": entrega,
        "source_item_id_0": source_item,
    }


@pytest.fixture
def flujo_entregas_hermanas(entorno_contable_aislado):
    """Dos entregas parciales, dos facturas y saldo AR persistido por factura."""
    env = entorno_contable_aislado
    app = env.app
    sufijo = uuid4().hex[:8]
    with app.app_context():
        ensure_default_naming_series_for_company("cacao", ["sales_invoice"])
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        ventas_account = database.session.execute(
            database.select(Accounts).filter_by(entity="cacao", code="4101")
        ).scalar_one()
        item.is_active = True
        item.is_sale_item = True
        order = SalesOrder(
            company="cacao",
            posting_date=FECHA_ORDEN,
            docstatus=1,
            document_no=f"SO-2360-{sufijo}",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.5"),
            total=Decimal("200"),
            grand_total=Decimal("200"),
            base_total=Decimal("7300"),
            status="open",
        )
        database.session.add(order)
        database.session.flush()
        order_line = SalesOrderItem(
            sales_order_id=order.id,
            item_code="ART01",
            item_name=item.name,
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("200"),
            base_amount=Decimal("7300"),
        )
        database.session.add(order_line)
        database.session.flush()

        delivery_a = DeliveryNote(
            company="cacao",
            posting_date=FECHA_ENTREGA,
            docstatus=1,
            document_no=f"DN-A-2360-{sufijo}",
            customer_id=customer.id,
            customer_name=customer.name,
            sales_order_id=order.id,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.5"),
        )
        delivery_b = DeliveryNote(
            company="cacao",
            posting_date=FECHA_ENTREGA,
            docstatus=1,
            document_no=f"DN-B-2360-{sufijo}",
            customer_id=customer.id,
            customer_name=customer.name,
            sales_order_id=order.id,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.5"),
        )
        database.session.add_all([delivery_a, delivery_b])
        database.session.flush()
        delivery_a_line = DeliveryNoteItem(
            delivery_note_id=delivery_a.id,
            item_code="ART01",
            item_name=item.name,
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="UND",
            rate=Decimal("25"),
            amount=Decimal("50"),
        )
        delivery_b_line = DeliveryNoteItem(
            delivery_note_id=delivery_b.id,
            item_code="ART01",
            item_name=item.name,
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="UND",
            rate=Decimal("25"),
            amount=Decimal("50"),
        )
        database.session.add_all([delivery_a_line, delivery_b_line])
        database.session.flush()

        invoice_a = SalesInvoice(
            company="cacao",
            posting_date=FECHA_FACTURA,
            docstatus=1,
            document_no=f"SI-A-2360-{sufijo}",
            document_type="sales_invoice",
            customer_id=customer.id,
            customer_name=customer.name,
            sales_order_id=order.id,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.5"),
            total=Decimal("100"),
            grand_total=Decimal("100"),
            base_total=Decimal("3650"),
            outstanding_amount=Decimal("100"),
            base_outstanding_amount=Decimal("3650"),
        )
        invoice_b = SalesInvoice(
            company="cacao",
            posting_date=FECHA_FACTURA,
            docstatus=1,
            document_no=f"SI-B-2360-{sufijo}",
            document_type="sales_invoice",
            customer_id=customer.id,
            customer_name=customer.name,
            sales_order_id=order.id,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.5"),
            total=Decimal("100"),
            grand_total=Decimal("100"),
            base_total=Decimal("3650"),
            outstanding_amount=Decimal("100"),
            base_outstanding_amount=Decimal("3650"),
        )
        database.session.add_all([invoice_a, invoice_b])
        database.session.flush()
        invoice_a_line = SalesInvoiceItem(
            sales_invoice_id=invoice_a.id,
            item_code="ART01",
            item_name=item.name,
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
            base_amount=Decimal("3650"),
            income_account_id=ventas_account.id,
        )
        invoice_b_line = SalesInvoiceItem(
            sales_invoice_id=invoice_b.id,
            item_code="ART01",
            item_name=item.name,
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
            base_amount=Decimal("3650"),
            income_account_id=ventas_account.id,
        )
        database.session.add_all([invoice_a_line, invoice_b_line])
        database.session.flush()

        for delivery, delivery_line, invoice, invoice_line in (
            (delivery_a, delivery_a_line, invoice_a, invoice_a_line),
            (delivery_b, delivery_b_line, invoice_b, invoice_b_line),
        ):
            create_document_relation(
                source_type="delivery_note",
                source_id=delivery.id,
                source_item_id=delivery_line.id,
                target_type="sales_invoice",
                target_id=invoice.id,
                target_item_id=invoice_line.id,
                qty=Decimal("1"),
                uom="UND",
                rate=Decimal("25"),
                amount=Decimal("25"),
            )
            database.session.add(
                ARAPLedgerEntry(
                    company="cacao",
                    ledger_type="AR",
                    party_type="customer",
                    party_id=customer.id,
                    document_type="sales_invoice",
                    document_id=invoice.id,
                    document_no=invoice.document_no,
                    posting_date=FECHA_FACTURA,
                    event_type="opening",
                    currency="USD",
                    document_amount=Decimal("100"),
                )
            )
        database.session.commit()
        sources = {
            "app": app,
            "customer_id": str(customer.id),
            "order_id": str(order.id),
            "invoice_a_id": str(invoice_a.id),
            "invoice_b_id": str(invoice_b.id),
            "delivery_a_id": str(delivery_a.id),
            "delivery_b_id": str(delivery_b.id),
            "delivery_a_line_id": str(delivery_a_line.id),
            "delivery_b_line_id": str(delivery_b_line.id),
            "invoice_a_line_id": str(invoice_a_line.id),
            "invoice_b_line_id": str(invoice_b_line.id),
            "ventas_account_id": str(ventas_account.id),
        }
    yield sources


def _crear_nota_borrador(sources: dict[str, str]) -> str:
    """Persiste una nota borrador contra A que referencia la entrega B."""
    with database.session.begin_nested():
        note = SalesInvoice(
            company="cacao",
            posting_date=FECHA_NOTA,
            docstatus=0,
            document_no=f"NC-2360-{uuid4().hex[:8]}",
            document_type="sales_credit_note",
            is_return=True,
            customer_id=sources["customer_id"],
            customer_name="Cliente Principal SA",
            sales_order_id=sources["order_id"],
            delivery_note_id=sources["delivery_b_id"],
            reversal_of=sources["invoice_a_id"],
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.5"),
            total=Decimal("25"),
            grand_total=Decimal("25"),
            base_total=Decimal("912.5"),
            base_grand_total=Decimal("912.5"),
            outstanding_amount=Decimal("25"),
        )
        database.session.add(note)
        database.session.flush()
        line = SalesInvoiceItem(
            sales_invoice_id=note.id,
            item_code="ART01",
            item_name="Articulo Comercial",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("25"),
            amount=Decimal("25"),
            base_amount=Decimal("912.5"),
            income_account_id=sources["ventas_account_id"],
        )
        database.session.add(line)
        database.session.flush()
        relation = DocumentRelation(
            source_type="delivery_note",
            source_id=sources["delivery_b_id"],
            source_item_id=sources["delivery_b_line_id"],
            target_type="sales_invoice",
            target_id=note.id,
            target_item_id=line.id,
            company="cacao",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("25"),
            amount=Decimal("25"),
            relation_type="billing",
            status="active",
        )
        database.session.add(relation)
    return str(note.id)


def _saldo_ar(invoice_id: str) -> Decimal:
    """Reconstruye el saldo AR vivo de una factura, incluyendo notas aplicadas."""
    invoice = database.session.get(SalesInvoice, invoice_id)
    assert invoice is not None
    return compute_outstanding_amount(invoice)


def _evidencia_nota(note_id: str) -> dict[str, object]:
    """Captura la evidencia persistida de una nota borrador."""
    note = database.session.get(SalesInvoice, note_id)
    assert note is not None
    lineas = database.session.execute(
        database.select(SalesInvoiceItem.id, SalesInvoiceItem.rate, SalesInvoiceItem.amount).filter_by(
            sales_invoice_id=note_id
        )
    ).all()
    relaciones = database.session.execute(
        database.select(DocumentRelation.id, DocumentRelation.status).filter_by(target_type="sales_invoice", target_id=note_id)
    ).all()
    return {
        "docstatus": note.docstatus,
        "delivery_note_id": note.delivery_note_id,
        "reversal_of": note.reversal_of,
        "grand_total": note.grand_total,
        "lineas": [tuple(row) for row in lineas],
        "relaciones": [tuple(row) for row in relaciones],
    }


def test_creacion_rechaza_entrega_hermana_sin_mutar_evidencia(flujo_entregas_hermanas):
    """El alta con la entrega B se rechaza y el flujo persistido queda igual."""
    sources = flujo_entregas_hermanas
    app = sources["app"]
    client = _cliente(app)
    with app.app_context():
        antes = {
            "facturas": database.session.execute(database.select(SalesInvoice.id)).scalars().all(),
            "relaciones": database.session.execute(database.select(DocumentRelation.id, DocumentRelation.status)).all(),
            "saldo_a": _saldo_ar(sources["invoice_a_id"]),
            "arap": database.session.execute(database.select(ARAPLedgerEntry.id)).scalars().all(),
        }

    response = client.post(RUTA_NUEVA, data=_formulario_nota(sources, sources["delivery_b_id"]))

    # El alta rechazada re-renderiza el formulario y pinta el error en el cuerpo (#2631).
    assert response.status_code == 200
    assert "no pertenece al flujo de la factura origen" in response.get_data(as_text=True)
    with app.app_context():
        despues_facturas = database.session.execute(database.select(SalesInvoice.id)).scalars().all()
        assert despues_facturas == antes["facturas"]
        assert _saldo_ar(sources["invoice_a_id"]) == antes["saldo_a"] == Decimal("100")
        assert database.session.execute(database.select(DocumentRelation.id, DocumentRelation.status)).all() == [
            tuple(row) for row in antes["relaciones"]
        ]
        assert database.session.execute(database.select(ARAPLedgerEntry.id)).scalars().all() == antes["arap"]
        assert (
            database.session.execute(
                database.select(SalesInvoice.id).filter_by(
                    reversal_of=sources["invoice_a_id"], delivery_note_id=sources["delivery_b_id"]
                )
            )
            .scalars()
            .all()
            == []
        )


def test_edicion_rechaza_entrega_hermana_y_conserva_linea_y_vinculo(flujo_entregas_hermanas):
    """La edición no reescribe la línea, la relación ni el saldo de la nota."""
    sources = flujo_entregas_hermanas
    app = sources["app"]
    client = _cliente(app)
    with app.app_context():
        note_id = _crear_nota_borrador(sources)
        database.session.commit()
        antes = _evidencia_nota(note_id)
        saldo_antes = _saldo_ar(sources["invoice_a_id"])

    response = client.post(
        RUTA_EDICION.format(invoice_id=note_id),
        data={**_formulario_nota(sources, sources["delivery_b_id"]), "version": "1"},
    )

    assert response.status_code == 302
    assert any("no pertenece al flujo de la factura origen" in message for message in _mensajes_flash(client))
    with app.app_context():
        assert _evidencia_nota(note_id) == antes
        assert _saldo_ar(sources["invoice_a_id"]) == saldo_antes == Decimal("100")
        assert database.session.execute(database.select(GLEntry.id).filter_by(voucher_id=note_id)).scalars().all() == []


def test_envio_rechaza_entrega_hermana_sin_contabilizar(flujo_entregas_hermanas):
    """El envío de la nota inválida no cambia docstatus ni crea evidencia."""
    sources = flujo_entregas_hermanas
    app = sources["app"]
    client = _cliente(app)
    with app.app_context():
        note_id = _crear_nota_borrador(sources)
        database.session.commit()
        antes = _evidencia_nota(note_id)
        saldo_antes = _saldo_ar(sources["invoice_a_id"])

    response = client.post(RUTA_ENVIO.format(invoice_id=note_id))

    assert response.status_code == 302
    assert any("no pertenece al flujo de la factura origen" in message for message in _mensajes_flash(client))
    with app.app_context():
        assert _evidencia_nota(note_id) == antes
        assert antes["docstatus"] == 0
        assert _saldo_ar(sources["invoice_a_id"]) == saldo_antes == Decimal("100")
        assert database.session.execute(database.select(GLEntry.id).filter_by(voucher_id=note_id)).scalars().all() == []


def test_nota_valida_usa_entrega_vinculada_y_hereda_moneda_y_tasa(flujo_entregas_hermanas):
    """La entrega vinculada por relación es un origen válido y conserva moneda/tasa."""
    sources = flujo_entregas_hermanas
    app = sources["app"]
    client = _cliente(app)

    response = client.post(RUTA_NUEVA, data=_formulario_nota(sources, sources["delivery_a_id"]))

    assert response.status_code == 302
    with app.app_context():
        note = database.session.execute(
            database.select(SalesInvoice).filter_by(
                reversal_of=sources["invoice_a_id"], delivery_note_id=sources["delivery_a_id"]
            )
        ).scalar_one()
        assert note.transaction_currency == "USD"
        assert note.base_currency == "NIO"
        assert note.exchange_rate == Decimal("36.5")
        assert note.grand_total == Decimal("25")
        linea = database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=note.id)).scalar_one()
        assert linea.rate == Decimal("25")
        assert linea.amount == Decimal("25")
        assert _saldo_ar(sources["invoice_a_id"]) == Decimal("100")
        note_id = str(note.id)

    response = client.post(RUTA_ENVIO.format(invoice_id=note_id))

    assert response.status_code == 302
    with app.app_context():
        note = database.session.get(SalesInvoice, note_id)
        assert note is not None
        assert note.docstatus == 1
        assert _saldo_ar(sources["invoice_a_id"]) == Decimal("75")
        fuente = database.session.get(SalesInvoice, sources["invoice_a_id"])
        assert fuente is not None
        assert fuente.outstanding_amount == Decimal("75")
