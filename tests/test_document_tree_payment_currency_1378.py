# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1378: el árbol rotula el importe aplicado en la moneda del pago."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    Entity,
    Modules,
    PaymentEntry,
    PaymentReference,
    SalesInvoice,
    database,
)
from cacao_accounting.document_flow.tree import build_document_flow_tree


def test_arbol_pago_multimoneda_usa_importe_en_moneda_del_pago():
    """Una referencia NIO 370 dentro de un pago USD 3.70 muestra 3.70 USD."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6]
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Currency(code="USD", name="Dólar", decimals=2, active=True, default=False),
                Modules(module="sales", default=False, enabled=True),
                Entity(
                    code="alpha",
                    name="Alfa",
                    company_name=f"Compañía Alfa {suffix}",
                    tax_id=f"TAX-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
            ]
        )
        database.session.flush()
        invoice = SalesInvoice(
            company="alpha",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"FAC-{suffix}",
            document_type="sales_invoice",
            customer_name="Cliente",
            transaction_currency="NIO",
            base_currency="NIO",
            grand_total=Decimal("370"),
        )
        payment = PaymentEntry(
            company="alpha",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"PAG-{suffix}",
            payment_type="receive",
            party_type="customer",
            party_name="Cliente",
            currency="USD",
            paid_amount=Decimal("3.70"),
        )
        database.session.add_all([invoice, payment])
        database.session.flush()
        database.session.add(
            PaymentReference(
                payment_id=payment.id,
                reference_type="sales_invoice",
                reference_id=invoice.id,
                reference_document_no=invoice.document_no,
                company="alpha",
                currency="NIO",
                payment_currency="USD",
                total_amount=Decimal("370"),
                allocated_amount=Decimal("370"),
                payment_amount=Decimal("3.70"),
            )
        )
        database.session.commit()

        tree = build_document_flow_tree("sales_invoice", invoice.id, direction="downstream")
        nodo_pago = next(item for item in tree["downstream"] if item.get("document_id") == payment.id)

    assert nodo_pago["currency"] == "USD"
    assert Decimal(nodo_pago["applied_amount"]) == Decimal("3.70")


def test_arbol_cobro_usa_received_amount_como_total(entorno_contable_aislado):
    """#975: un cobro sin paid_amount muestra received_amount en el árbol."""
    application = entorno_contable_aislado.app
    suffix = uuid4().hex[:6]
    with application.app_context():
        payment = PaymentEntry(
            company="cacao",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"COB-{suffix}",
            payment_type="receive",
            party_type="customer",
            party_name="Cliente",
            currency="NIO",
            paid_amount=None,
            received_amount=Decimal("100"),
        )
        database.session.add(payment)
        database.session.commit()

        tree = build_document_flow_tree("payment_entry", payment.id, direction="downstream")
        current = tree["current"]

    assert Decimal(current["total"]) == Decimal("100")
    assert Decimal(current["unallocated_amount"]) == Decimal("100")
