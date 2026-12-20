# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Cobertura de detalles de documentos en los portales de clientes y proveedores."""

# pylint: disable=redefined-outer-name

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    CompanyParty,
    Currency,
    DeliveryNote,
    Entity,
    Party,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseQuotation,
    SalesOrder,
    SalesQuotation,
    User,
    database,
)


@pytest.fixture
def portal_documentos():
    """Portal cloud con documentos aprobados propios y usuarios de ambos roles."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:7]
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(code="cacao", name="Cacao", company_name="Cacao SA", tax_id="J-PORTAL", currency="NIO", enabled=True),
            ]
        )
        database.session.flush()
        customer = Party(code=f"C-{suffix}", name="Cliente Portal", is_customer=True, is_active=True)
        supplier = Party(code=f"S-{suffix}", name="Proveedor Portal", is_supplier=True, is_active=True)
        database.session.add_all([customer, supplier])
        database.session.flush()
        customer_id = f"customer-{suffix}"
        supplier_id = f"supplier-{suffix}"
        database.session.add_all(
            [
                CompanyParty(company="cacao", party_id=customer.id, is_active=True),
                CompanyParty(company="cacao", party_id=supplier.id, is_active=True),
                User(
                    id=customer_id,
                    user=customer_id,
                    name="Cliente Portal",
                    password=b"unused",
                    active=True,
                    classification="customer",
                    party_id=customer.id,
                    company="cacao",
                ),
                User(
                    id=supplier_id,
                    user=supplier_id,
                    name="Proveedor Portal",
                    password=b"unused",
                    active=True,
                    classification="supplier",
                    party_id=supplier.id,
                    company="cacao",
                ),
            ]
        )
        docs = {
            "customer_order": SalesOrder(
                company="cacao",
                posting_date=date(2026, 1, 5),
                docstatus=1,
                document_no=f"SO-{suffix}",
                customer_id=customer.id,
                customer_name=customer.name,
            ),
            "customer_quotation": SalesQuotation(
                company="cacao",
                posting_date=date(2026, 1, 6),
                docstatus=1,
                document_no=f"SQ-{suffix}",
                customer_id=customer.id,
                customer_name=customer.name,
            ),
            "customer_delivery": DeliveryNote(
                company="cacao",
                posting_date=date(2026, 1, 7),
                docstatus=1,
                document_no=f"DN-{suffix}",
                customer_id=customer.id,
                customer_name=customer.name,
            ),
            "supplier_invoice": PurchaseInvoice(
                company="cacao",
                posting_date=date(2026, 1, 8),
                docstatus=1,
                document_no=f"PI-{suffix}",
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                document_type="purchase_invoice",
            ),
            "supplier_order": PurchaseOrder(
                company="cacao",
                posting_date=date(2026, 1, 9),
                docstatus=1,
                document_no=f"PO-{suffix}",
                supplier_id=supplier.id,
                supplier_name=supplier.name,
            ),
            "supplier_quotation": PurchaseQuotation(
                company="cacao",
                posting_date=date(2026, 1, 10),
                docstatus=1,
                document_no=f"PQ-{suffix}",
                supplier_id=supplier.id,
                supplier_name=supplier.name,
            ),
        }
        database.session.add_all(docs.values())
        database.session.commit()
        values = {
            "customer_user": customer_id,
            "supplier_user": supplier_id,
            **{key: document.id for key, document in docs.items()},
        }
    yield app, values
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _portal_client(app, user_id: str):
    """Crea una sesión autenticada para el tercero del portal."""
    client = app.test_client()
    with app.app_context():
        auth_version = database.session.get(User, user_id).auth_version
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


@pytest.mark.parametrize(
    ("role", "route", "document_key", "document_no"),
    [
        ("customer", "customer_order", "customer_order", "SO-"),
        ("customer", "customer_quotation", "customer_quotation", "SQ-"),
        ("customer", "customer_delivery", "customer_delivery", "DN-"),
        ("supplier", "supplier_invoice", "supplier_invoice", "PI-"),
        ("supplier", "supplier_order", "supplier_order", "PO-"),
        ("supplier", "supplier_quotation", "supplier_quotation", "PQ-"),
    ],
)
def test_detalle_portal_muestra_documento_aprobado_del_tercero(portal_documentos, role, route, document_key, document_no):
    """Cada ruta de detalle carga su documento aprobado y lo presenta al tercero dueño."""
    app, ids = portal_documentos
    client = _portal_client(app, ids[f"{role}_user"])
    paths = {
        "customer_order": f"/portal/customer/order/{ids[document_key]}",
        "customer_quotation": f"/portal/customer/quotation/{ids[document_key]}",
        "customer_delivery": f"/portal/customer/delivery/{ids[document_key]}",
        "supplier_invoice": f"/portal/supplier/invoice/{ids[document_key]}",
        "supplier_order": f"/portal/supplier/order/{ids[document_key]}",
        "supplier_quotation": f"/portal/supplier/quotation/{ids[document_key]}",
    }

    response = client.get(paths[route])

    assert response.status_code == 200
    assert document_no in response.get_data(as_text=True)


@pytest.mark.parametrize(
    ("role", "route", "document_key"),
    [
        ("customer", "customer_order", "customer_order"),
        ("customer", "customer_quotation", "customer_quotation"),
        ("customer", "customer_delivery", "customer_delivery"),
        ("supplier", "supplier_invoice", "supplier_invoice"),
        ("supplier", "supplier_order", "supplier_order"),
        ("supplier", "supplier_quotation", "supplier_quotation"),
    ],
)
def test_detalle_portal_rechaza_documento_del_otro_rol(portal_documentos, role, route, document_key):
    """Un cliente no accede a rutas de proveedor ni un proveedor a rutas de cliente."""
    app, ids = portal_documentos
    other_role = "supplier" if role == "customer" else "customer"
    client = _portal_client(app, ids[f"{other_role}_user"])
    path = {
        "customer_order": f"/portal/customer/order/{ids[document_key]}",
        "customer_quotation": f"/portal/customer/quotation/{ids[document_key]}",
        "customer_delivery": f"/portal/customer/delivery/{ids[document_key]}",
        "supplier_invoice": f"/portal/supplier/invoice/{ids[document_key]}",
        "supplier_order": f"/portal/supplier/order/{ids[document_key]}",
        "supplier_quotation": f"/portal/supplier/quotation/{ids[document_key]}",
    }[route]

    assert client.get(path).status_code == 403
