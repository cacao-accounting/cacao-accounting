# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1252: el reporte de conciliacion bancaria excluye conciliaciones AR/AP."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, Reconciliation, ReconciliationItem, database
from cacao_accounting.reportes.services import get_reconciliation_report


def test_reporte_bancario_excluye_conciliaciones_ar_ap():
    """Solo las filas recon_type=bank forman el total bancario conciliado."""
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
        bank_reconciliation = Reconciliation(company="alpha", recon_date=date(2026, 5, 10), recon_type="bank")
        ar_reconciliation = Reconciliation(company="alpha", recon_date=date(2026, 5, 10), recon_type="AR")
        database.session.add_all([bank_reconciliation, ar_reconciliation])
        database.session.flush()
        database.session.add_all(
            [
                ReconciliationItem(
                    reconciliation_id=bank_reconciliation.id,
                    reference_type="bank_transaction",
                    reference_id="BANK-1",
                    source_type="bank_transaction",
                    source_id="BANK-1",
                    target_type="payment_entry",
                    target_id="PAY-1",
                    reconciliation_date=date(2026, 5, 10),
                    amount=Decimal("100"),
                    allocated_amount=Decimal("100"),
                    status="reconciled",
                    currency="NIO",
                ),
                ReconciliationItem(
                    reconciliation_id=ar_reconciliation.id,
                    reference_type="payment_entry",
                    reference_id="PAY-2",
                    source_type="payment_entry",
                    source_id="PAY-2",
                    target_type="sales_invoice",
                    target_id="INV-2",
                    reconciliation_date=date(2026, 5, 10),
                    amount=Decimal("40"),
                    allocated_amount=Decimal("40"),
                    status="reconciled",
                    currency="NIO",
                ),
            ]
        )
        database.session.commit()

        reporte = get_reconciliation_report("alpha")

    filas = [row for row in reporte.rows if row.values["recon_type"] != "bank_diagnostic"]
    assert [row.values["recon_type"] for row in filas] == ["bank"]
    assert filas[0].values["amount"] == Decimal("100")
    assert reporte.totals["bank_reconciled_amount"] == Decimal("100")
