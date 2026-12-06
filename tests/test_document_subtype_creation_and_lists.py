# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2254/#2255: el subtipo lógico se conserva al crear, listar y colaborar.

Los alias de nota comparten modelo con la factura; la creación debe guardar
`document_type` y las superficies de lista/colaboración deben rechazar el
subtipo que no coincide.
"""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest
from flask_login import login_user

from cacao_accounting import create_app
from cacao_accounting.collaboration_service import CollaborationError, create_document_task
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    DocumentRelation,
    Entity,
    Item,
    Modules,
    SalesInvoice,
    SalesInvoiceItem,
    UOM,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.document_flow import service as flow_service


@pytest.fixture
def document_subtype_scenario(monkeypatch):
    """Create a company, an admin and two invoices with different subtypes."""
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
    suffix = uuid4().hex[:6]

    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                UOM(code="UND", name="Unidad", is_active=True),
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
                User(
                    id=f"admin-{suffix}",
                    user=f"admin-{suffix}",
                    name="Administrador",
                    password=b"unused",
                    active=True,
                    classification="admin",
                ),
            ]
        )
        database.session.flush()
        item = Item(
            code=f"ITM-{suffix}",
            name="Artículo de prueba",
            item_type="goods",
            is_stock_item=False,
            is_purchase_item=True,
            is_sale_item=True,
            default_uom="UND",
        )
        database.session.add(item)
        database.session.flush()
        # #1828: en Cloud la clasificación admin no concede compañías por sí sola.
        database.session.add(UserCompanyAccess(user_id=f"admin-{suffix}", company_code="alpha"))
        invoice = SalesInvoice(
            company="alpha",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"INV-{suffix}",
            document_type="sales_invoice",
            customer_name="Cliente",
            grand_total=100,
        )
        credit_note = SalesInvoice(
            company="alpha",
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"CN-{suffix}",
            document_type="sales_credit_note",
            customer_name="Cliente",
            grand_total=100,
        )
        database.session.add_all([invoice, credit_note])
        database.session.flush()
        invoice_line = SalesInvoiceItem(
            sales_invoice_id=invoice.id,
            item_code=item.code,
            item_name=item.name,
            qty=1,
            qty_in_base_uom=1,
            uom="UND",
            rate=100,
            amount=100,
        )
        database.session.add(invoice_line)
        database.session.commit()
        ids = {
            "admin": f"admin-{suffix}",
            "invoice": invoice.id,
            "invoice_line": invoice_line.id,
            "credit_note": credit_note.id,
        }

    monkeypatch.setattr(flow_service, "assign_document_identifier", lambda **kwargs: None)
    monkeypatch.setattr(flow_service, "log_create", lambda document: None)

    yield app, ids

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


@pytest.mark.parametrize("target_type", ["sales_credit_note", "sales_return"])
def test_target_header_persists_the_requested_subtype(document_subtype_scenario, target_type):
    """A target created from an invoice keeps its requested logical subtype."""
    app, ids = document_subtype_scenario

    with app.app_context():
        target_id = _crear_documento_derivado(ids, target_type)
        persisted = database.session.get(SalesInvoice, target_id)
        assert persisted is not None
        assert persisted.document_type == target_type
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="sales_invoice",
                source_id=ids["invoice"],
                target_type=target_type,
                target_id=target_id,
            )
        ).scalar_one()
        assert relation.status == "active"


def _crear_documento_derivado(ids: dict[str, str], target_type: str) -> str:
    """Creates a requested subtype through the public document-flow service."""
    result = flow_service.create_target_document(
        {
            "source_document_type": "sales_invoice",
            "source_document_id": ids["invoice"],
            "target_document_type": target_type,
            "company": "alpha",
            "posting_date": "2026-05-10",
            "customer_name": "Cliente",
            "lines": [
                {
                    "source_document_type": "sales_invoice",
                    "source_document_id": ids["invoice"],
                    "source_row_id": ids["invoice_line"],
                    "qty": "1",
                }
            ],
        }
    )
    return str(result["target_id"])


def test_related_list_filters_by_logical_subtype(document_subtype_scenario):
    """The public related-document list excludes rows with a mismatched subtype."""
    app, ids = document_subtype_scenario

    with app.app_context():
        return_id = _crear_documento_derivado(ids, "sales_return")
        database.session.add(
            DocumentRelation(
                company="alpha",
                source_type="sales_invoice",
                source_id=ids["invoice"],
                source_item_id=ids["invoice_line"],
                target_type="sales_return",
                target_id=ids["invoice"],
                target_item_id=ids["invoice_line"],
                qty=1,
                qty_in_base_uom=1,
                uom="UND",
                relation_type="return",
                status="active",
            )
        )
        database.session.commit()

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = ids["admin"]
        session["_fresh"] = True
    response = client.get(f"/document-flow/list/sales_return?related_doctype=sales_invoice&related_id={ids['invoice']}")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert return_id in body
    assert ids["invoice"] not in body


def test_collaboration_rejects_a_mismatched_subtype(document_subtype_scenario):
    """A task cannot resolve a plain invoice as a return."""
    app, ids = document_subtype_scenario

    with app.test_request_context("/"):
        login_user(database.session.get(User, ids["admin"]), remember=False, force=True)
        with pytest.raises(CollaborationError) as rejected:
            create_document_task(
                "sales_return",
                ids["invoice"],
                {"title": "Revisar devolución", "assigned_to": ids["admin"]},
                ids["admin"],
            )
        assert rejected.value.status_code == 404

        task = create_document_task(
            "sales_credit_note",
            ids["credit_note"],
            {"title": "Revisar nota de crédito", "assigned_to": ids["admin"]},
            ids["admin"],
        )
        assert task.document_type == "sales_credit_note"
        assert task.document_id == ids["credit_note"]
        assert task.status == "open"
