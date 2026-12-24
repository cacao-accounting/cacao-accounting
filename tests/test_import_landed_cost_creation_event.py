# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1751: el evento de creación del costo de importación se persiste."""

from datetime import date
from urllib.parse import urlparse

import pytest

from cacao_accounting.database import (
    AccountingPeriod,
    AuditTrail,
    DocumentRelation,
    FiscalYear,
    ImportLandedCost,
    ImportLandedCostItem,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrder,
    User,
    database,
)


def test_create_import_landed_cost_persists_creation_event(entorno_contable_aislado):
    """El evento de creación queda persistido junto con el documento (#1751)."""
    app = entorno_contable_aislado.app
    with app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        invoice = PurchaseOrder(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no="PO-LC-1751",
            posting_date=date(2026, 10, 31),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=1,
        )
        fiscal_year = (
            database.session.execute(
                database.select(FiscalYear)
                .filter_by(entity="cacao")
                .where(FiscalYear.year_start_date <= date(2026, 10, 1))
                .where(FiscalYear.year_end_date >= date(2026, 10, 31))
            )
            .scalars()
            .first()
        )
        if fiscal_year is None:
            fiscal_year = FiscalYear(
                entity="cacao",
                name="AF-1751-2026",
                year_start_date=date(2026, 1, 1),
                year_end_date=date(2026, 12, 31),
                is_closed=False,
                financial_closed=False,
            )
            database.session.add(fiscal_year)
            database.session.flush()
        period = AccountingPeriod(
            entity="cacao",
            fiscal_year_id=fiscal_year.id,
            name="2026-10",
            enabled=True,
            is_closed=False,
            start=date(2026, 10, 1),
            end=date(2026, 10, 31),
        )
        database.session.add_all([invoice, period])
        database.session.commit()
        invoice_id = invoice.id
        admin_id = database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one()

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True

    response = client.post(
        "/buying/import-landed-cost/new",
        data={"company": "cacao", "posting_date": "2026-10-31", "from_order": invoice_id},
    )

    assert response.status_code == 302
    landed_cost_id = urlparse(response.headers["Location"]).path.rstrip("/").rsplit("/", 1)[-1]

    with app.app_context():
        landed_cost = database.session.get(ImportLandedCost, landed_cost_id)
        assert landed_cost is not None
        assert landed_cost.purchase_order_id == invoice_id
        assert landed_cost.company == "cacao"
        assert landed_cost.posting_date == date(2026, 10, 31)
        events = (
            database.session.execute(
                database.select(AuditTrail).where(
                    AuditTrail.document_type == "import_landed_cost",
                    AuditTrail.document_id == landed_cost_id,
                    AuditTrail.action == "created",
                )
            )
            .scalars()
            .all()
        )
        assert len(events) == 1
        event = events[0]
        assert event.document_type == "import_landed_cost"
        assert event.document_id == landed_cost.id
        assert event.document_no == landed_cost.document_no
        assert event.company == landed_cost.company
        assert event.action == "created"
        assert event.actor_user_id == admin_id


def test_create_import_landed_cost_from_invoice_without_order(entorno_contable_aislado):
    """El flujo histórico permite abrir un expediente desde una factura aprobada sin OC."""
    app = entorno_contable_aislado.app
    with app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no="PI-LC-NO-ORDER",
            document_type="purchase_invoice",
            posting_date=date(2026, 10, 31),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=1,
        )
        fiscal_year = (
            database.session.execute(
                database.select(FiscalYear).filter_by(entity="cacao").where(FiscalYear.year_start_date <= date(2026, 10, 1))
            )
            .scalars()
            .first()
        )
        if fiscal_year is None:
            fiscal_year = FiscalYear(
                entity="cacao",
                name="AF-LC-NO-ORDER-2026",
                year_start_date=date(2026, 1, 1),
                year_end_date=date(2026, 12, 31),
                is_closed=False,
                financial_closed=False,
            )
            database.session.add(fiscal_year)
            database.session.flush()
        database.session.add_all(
            [
                invoice,
                AccountingPeriod(
                    entity="cacao",
                    fiscal_year_id=fiscal_year.id,
                    name="2026-10-LC-NO-ORDER",
                    enabled=True,
                    is_closed=False,
                    start=date(2026, 10, 1),
                    end=date(2026, 10, 31),
                ),
            ]
        )
        database.session.flush()
        source_line = PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=item.code,
            item_name=item.name,
            qty=2,
            qty_in_base_uom=2,
            uom="UND",
            rate=100,
            amount=200,
            base_rate=100,
            base_amount=200,
        )
        database.session.add(source_line)
        database.session.commit()
        source_line_id = source_line.id
        invoice_id = invoice.id
        admin_id = database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one()

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True

    page = client.get(f"/buying/import-landed-cost/new?from_invoice={invoice_id}")
    assert page.status_code == 200
    assert "PI-LC-NO-ORDER" in page.get_data(as_text=True)
    assert "source_type=purchase_invoice" in page.get_data(as_text=True)

    response = client.post(
        "/buying/import-landed-cost/new",
        data={
            "company": "cacao",
            "posting_date": "2026-10-31",
            "from_invoice": invoice_id,
            "item_item_code_0": "ART01",
            "item_item_name_0": "Artículo de prueba",
            "item_qty_0": "2",
            "item_uom_0": "UND",
            "item_rate_0": "100",
            "item_source_type_0": "purchase_invoice",
            "item_source_id_0": invoice_id,
            "item_source_item_id_0": source_line_id,
        },
    )
    body = response.get_data(as_text=True)
    assert response.status_code == 302, body[body.find("alert-danger") : body.find("alert-danger") + 500]
    landed_cost_id = urlparse(response.headers["Location"]).path.rstrip("/").rsplit("/", 1)[-1]

    with app.app_context():
        landed_cost = database.session.get(ImportLandedCost, landed_cost_id)
        assert landed_cost is not None
        assert landed_cost.purchase_invoice_id == invoice_id
        assert landed_cost.purchase_order_id is None
        landed_item = database.session.execute(
            database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed_cost.id)
        ).scalar_one()
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="purchase_invoice",
                source_id=invoice_id,
                source_item_id=source_line_id,
                target_type="import_landed_cost",
                target_id=landed_cost.id,
                target_item_id=landed_item.id,
                status="active",
            )
        ).scalar_one()
        assert relation.qty == 2


def test_fallo_al_persistir_auditoria_revierte_el_documento(entorno_contable_aislado, monkeypatch):
    """Un fallo de auditoría no deja costo persistido desde una sesión nueva (#1751)."""
    import importlib

    escenario = entorno_contable_aislado
    app = escenario.app
    with app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        invoice = PurchaseOrder(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no="PO-LC-1751-AUDIT",
            posting_date=date(2026, 5, 20),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=1,
        )
        database.session.add(invoice)
        database.session.commit()
        invoice_id = invoice.id
        admin_id = database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one()

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True

    def fail_audit(_registro):
        raise RuntimeError("auditoría no disponible")

    services_module = importlib.import_module("cacao_accounting.compras.services")
    monkeypatch.setattr(services_module, "log_create", fail_audit)

    with pytest.raises(RuntimeError, match="auditoría no disponible"):
        client.post(
            "/buying/import-landed-cost/new",
            data={"company": "cacao", "posting_date": "2026-05-20", "from_order": invoice_id},
        )

    # La SQLite en memoria comparte una única conexión (StaticPool) y el writer
    # abre la transacción con BEGIN IMMEDIATE; se descarta la transacción cruda
    # antes de comprobar que nada quedó confirmado.
    database.session.remove()
    with database.engine.connect() as conn:
        conn.rollback()

    with app.app_context():
        assert (
            database.session.execute(database.select(ImportLandedCost).filter_by(purchase_order_id=invoice_id)).scalars().all()
            == []
        )
        assert (
            database.session.execute(database.select(AuditTrail).filter_by(document_type="import_landed_cost")).scalars().all()
            == []
        )
