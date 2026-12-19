# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1751: el evento de creación del costo de importación se persiste."""

from datetime import date
from urllib.parse import urlparse

import pytest

from cacao_accounting.database import (
    AccountingPeriod,
    AuditTrail,
    FiscalYear,
    ImportLandedCost,
    Party,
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
