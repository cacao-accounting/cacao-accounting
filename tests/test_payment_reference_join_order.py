# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2403: un ON canónico no puede referenciar una tabla enlazada después.

SQLite tolera que ``JOIN document_relation`` declare un predicado que menciona
``payment_entry`` aunque ese ``JOIN`` aparezca antes del enlace de
``payment_entry``; PostgreSQL y MySQL rechazan la sentencia con
``missing FROM-clause entry`` y ``Unknown column ... in 'on clause'``. Como la
suite desktop corre en SQLite, ese error escapa a la corrida local. Aquí se
captura la sentencia que SQLAlchemy envía al motor y se verifica el orden de
los enlaces, a la vez que se comprueba que las dos consultas siguen resolviendo
la relación canónica de ``#1304``.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from typing import Iterator

from sqlalchemy import event

from cacao_accounting.database import (
    DocumentRelation,
    Party,
    PaymentEntry,
    PaymentReference,
    SalesInvoice,
    database,
)
from cacao_accounting.document_flow.payment import _document_payment_references, list_active_payment_references

FECHA = date(2026, 5, 15)


@contextmanager
def sentencias_del_motor() -> Iterator[list[str]]:
    """Recolecta las sentencias que SQLAlchemy envía a la conexión del motor."""
    capturadas: list[str] = []

    def _registrar(dbapi_connection, cursor, statement, parameters, context, executemany) -> None:
        capturadas.append(statement)

    event.listen(database.engine, "before_cursor_execute", _registrar)
    try:
        yield capturadas
    finally:
        event.remove(database.engine, "before_cursor_execute", _registrar)


def _aplicacion_de_pago() -> tuple[SalesInvoice, PaymentEntry, PaymentReference]:
    """Crea factura, pago, referencia y su relación canónica activa."""
    customer_id = str(database.session.execute(database.select(Party.id).filter_by(code="CLI001")).scalar_one())
    invoice = SalesInvoice(
        company="cacao",
        customer_id=customer_id,
        document_type="sales_invoice",
        document_no="FAC-2403",
        posting_date=FECHA,
        docstatus=1,
        total=Decimal("100"),
        grand_total=Decimal("100"),
        base_total=Decimal("100"),
        base_grand_total=Decimal("100"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(invoice)
    database.session.flush()
    payment = PaymentEntry(
        company="cacao",
        payment_type="receive",
        party_type="customer",
        party_id=customer_id,
        posting_date=FECHA,
        received_amount=Decimal("40"),
        paid_amount=Decimal("40"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
        document_no="PAY-2403",
    )
    database.session.add(payment)
    database.session.flush()
    reference = PaymentReference(
        payment_id=payment.id,
        reference_type="sales_invoice",
        reference_id=invoice.id,
        reference_document_no="FAC-2403",
        reference_date=FECHA,
        allocated_amount=Decimal("40"),
        payment_amount=Decimal("40"),
        party_type="customer",
        party_id=customer_id,
        company="cacao",
        currency="NIO",
    )
    database.session.add(reference)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type="sales_invoice",
            source_id=invoice.id,
            target_type="payment_entry",
            target_id=payment.id,
            target_item_id=reference.id,
            company="cacao",
            qty=Decimal("40"),
            amount=Decimal("40"),
            relation_type="payment_allocation",
            status="active",
        )
    )
    database.session.commit()
    return invoice, payment, reference


def _sentencia_de_enlace(capturadas: list[str]) -> str:
    """Aísla la sentencia que enlaza la referencia de pago con su relación."""
    candidatas = [s for s in capturadas if "FROM payment_reference" in s and "JOIN document_relation" in s]
    assert len(candidatas) == 1, f"se esperaba una consulta de enlace, se capturaron {len(candidatas)}"
    return candidatas[0]


def test_referencias_del_documento_enlazan_el_pago_antes_que_la_relacion(entorno_contable_aislado):
    """El enlace de `_document_payment_references` debe ser válido en motores de servidor."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice, _payment, reference = _aplicacion_de_pago()
        with sentencias_del_motor() as capturadas:
            referencias = _document_payment_references(invoice, as_of_date=FECHA)

    sentencia = _sentencia_de_enlace(capturadas)
    assert "JOIN payment_entry" in sentencia, sentencia
    assert sentencia.index("JOIN payment_entry") < sentencia.index("JOIN document_relation"), sentencia
    assert [item.id for item in referencias] == [reference.id]


def test_referencias_activas_del_pago_enlazan_el_pago_antes_que_la_relacion(entorno_contable_aislado):
    """El enlace de `list_active_payment_references` debe ser válido en motores de servidor."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _invoice, payment, reference = _aplicacion_de_pago()
        with sentencias_del_motor() as capturadas:
            activas = list_active_payment_references(payment)

    sentencia = _sentencia_de_enlace(capturadas)
    assert "JOIN payment_entry" in sentencia, sentencia
    assert sentencia.index("JOIN payment_entry") < sentencia.index("JOIN document_relation"), sentencia
    assert [item.id for item in activas] == [reference.id]


def test_relacion_de_otro_pago_no_aparece_en_las_consultas(entorno_contable_aislado):
    """Reordenar los enlaces no puede relajar el endpoint validado en #1304."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice, payment, reference = _aplicacion_de_pago()
        database.session.add(
            DocumentRelation(
                source_type="sales_invoice",
                source_id=invoice.id,
                target_type="payment_entry",
                target_id="OTRO-PAGO-2403",
                target_item_id=reference.id,
                company="cacao",
                qty=Decimal("40"),
                amount=Decimal("40"),
                relation_type="payment_allocation",
                status="active",
            )
        )
        database.session.commit()

        assert [item.id for item in _document_payment_references(invoice, as_of_date=FECHA)] == [reference.id]
        assert [item.id for item in list_active_payment_references(payment)] == [reference.id]
