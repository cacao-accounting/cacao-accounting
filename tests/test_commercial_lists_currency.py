# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Moneda transaccional visible en los listados comerciales.

Escenario de negocio: una compañía tiene dos documentos con el mismo total
nominal pero distinta moneda. Los listados deben distinguir ``USD 100.00`` de
``EUR 100.00``; imprimir solo ``100`` induce a comparar importes no
comparables.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from html.parser import HTMLParser

import pytest

from cacao_accounting import create_app
from cacao_accounting.auth import proteger_passwd
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    DeliveryNote,
    Entity,
    ImportLandedCost,
    Modules,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseReceipt,
    SalesInvoice,
    SalesOrder,
    SalesQuotation,
    SupplierQuotation,
    User,
    UserCompanyAccess,
    database,
)

CONTRASENA = "listas-moneda-2026"
FECHA = date(2026, 10, 20)


class FilasTabla(HTMLParser):
    """Collect rendered table rows so each amount is matched to its document."""

    def __init__(self) -> None:
        """Initialize an empty collection of rows."""
        super().__init__()
        self.rows: list[str] = []
        self._current_row: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Start collecting visible text when a table row begins."""
        del attrs
        if tag == "tr":
            self._current_row = []

    def handle_data(self, data: str) -> None:
        """Append text belonging to the current table row."""
        if self._current_row is not None and data.strip():
            self._current_row.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        """Save a completed table row."""
        if tag == "tr" and self._current_row is not None:
            self.rows.append(" ".join(self._current_row))
            self._current_row = None


@pytest.fixture
def listas_multimoneda():
    """Documentos con total 100 en USD y EUR para cada listado."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Modules(module="sales", default=False, enabled=True),
                Modules(module="purchases", default=False, enabled=True),
                Modules(module="inventory", default=False, enabled=True),
                Modules(module="accounting", default=False, enabled=True),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Currency(code="USD", name="Dólar", decimals=2, active=True),
                Currency(code="EUR", name="Euro", decimals=2, active=True),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                User(
                    id="admin",
                    user="admin",
                    name="Administrador",
                    password=proteger_passwd(CONTRASENA),
                    active=True,
                    classification="admin",
                ),
                UserCompanyAccess(user_id="admin", company_code="cacao"),
            ]
        )
        database.session.flush()
        for currency in ("USD", "EUR"):
            sufijo = currency.lower()
            for model, numero in (
                (PurchaseOrder, f"PO-{sufijo}"),
                (SupplierQuotation, f"SQ-{sufijo}"),
                (PurchaseReceipt, f"PR-{sufijo}"),
                (SalesQuotation, f"SQV-{sufijo}"),
                (SalesOrder, f"SO-{sufijo}"),
                (DeliveryNote, f"DN-{sufijo}"),
            ):
                database.session.add(
                    model(
                        company="cacao",
                        posting_date=FECHA,
                        docstatus=1,
                        document_no=numero,
                        transaction_currency=currency,
                        grand_total=Decimal("100"),
                    )
                )
        database.session.flush()
        for currency in ("USD", "EUR"):
            sufijo = currency.lower()
            factura_compra = PurchaseInvoice(
                company="cacao",
                posting_date=FECHA,
                docstatus=1,
                document_no=f"PI-{sufijo}",
                document_type="purchase_invoice",
                transaction_currency=currency,
                grand_total=Decimal("100"),
            )
            nota_compra = PurchaseInvoice(
                company="cacao",
                posting_date=FECHA,
                docstatus=1,
                document_no=f"PCN-{sufijo}",
                document_type="purchase_credit_note",
                transaction_currency=currency,
                grand_total=Decimal("100"),
            )
            factura_venta = SalesInvoice(
                company="cacao",
                posting_date=FECHA,
                docstatus=1,
                document_no=f"INV-{sufijo}",
                document_type="sales_invoice",
                transaction_currency=currency,
                grand_total=Decimal("100"),
            )
            nota_venta = SalesInvoice(
                company="cacao",
                posting_date=FECHA,
                docstatus=1,
                document_no=f"SCN-{sufijo}",
                document_type="sales_credit_note",
                transaction_currency=currency,
                grand_total=Decimal("100"),
            )
            database.session.add_all([factura_compra, nota_compra, factura_venta, nota_venta])
            database.session.flush()
            database.session.add(
                ImportLandedCost(
                    company="cacao",
                    posting_date=FECHA,
                    docstatus=1,
                    document_no=f"ILC-{sufijo}",
                    purchase_invoice_id=factura_compra.id,
                    transaction_currency=currency,
                    grand_total=Decimal("100"),
                )
            )
        database.session.commit()
    yield application
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def _iniciar(client) -> None:
    response = client.post("/login", data={"usuario": "admin", "acceso": CONTRASENA}, follow_redirects=True)
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("ruta", "documentos"),
    [
        ("/buying/purchase-order/list", (("PO-usd", "USD 100.00"), ("PO-eur", "EUR 100.00"))),
        ("/buying/supplier-quotation/list", (("SQ-usd", "USD 100.00"), ("SQ-eur", "EUR 100.00"))),
        ("/buying/purchase-receipt/list", (("PR-usd", "USD 100.00"), ("PR-eur", "EUR 100.00"))),
        ("/buying/purchase-invoice/list", (("PI-usd", "USD 100.00"), ("PI-eur", "EUR 100.00"))),
        ("/buying/purchase-invoice/credit-note/list", (("PCN-usd", "USD 100.00"), ("PCN-eur", "EUR 100.00"))),
        ("/buying/import-landed-cost/list", (("ILC-usd", "USD 100.00"), ("ILC-eur", "EUR 100.00"))),
        ("/sales/quotation/list", (("SQV-usd", "USD 100.00"), ("SQV-eur", "EUR 100.00"))),
        ("/sales/sales-order/list", (("SO-usd", "USD 100.00"), ("SO-eur", "EUR 100.00"))),
        ("/sales/delivery-note/list", (("DN-usd", "USD 100.00"), ("DN-eur", "EUR 100.00"))),
        ("/sales/sales-invoice/list", (("INV-usd", "USD 100.00"), ("INV-eur", "EUR 100.00"))),
        ("/sales/sales-invoice/return/list", (("SCN-usd", "USD 100.00"), ("SCN-eur", "EUR 100.00"))),
    ],
)
def test_listado_distingue_la_moneda_transaccional(listas_multimoneda, ruta, documentos):
    """Each listed document shows its own transaction currency with its amount."""
    client = listas_multimoneda.test_client()
    _iniciar(client)

    response = client.get(ruta)

    assert response.status_code == 200
    tabla = FilasTabla()
    tabla.feed(response.get_data(as_text=True))
    for numero, importe in documentos:
        fila = next((contenido for contenido in tabla.rows if numero in contenido), None)
        assert fila is not None
        assert importe in fila
