# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2746: un costo de importación sin líneas de mercancía no se aprueba."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.database import ImportLandedCost, ImportLandedCostCharge, User, database

FECHA = date(2026, 5, 15)


def test_expediente_sin_lineas_no_se_aprueba(entorno_contable_aislado):
    """El cargo inatribuible se rechaza antes de aprobar el documento."""
    app = entorno_contable_aislado.app
    landed = ImportLandedCost(
        company="cacao",
        posting_date=FECHA,
        document_date=FECHA,
        allocation_method="by_value",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
    )
    database.session.add(landed)
    database.session.flush()
    database.session.add(
        ImportLandedCostCharge(
            import_landed_cost_id=landed.id,
            concept="Flete sin mercancía",
            charge_type="charge",
            amount=Decimal("100"),
            accounting_treatment="capitalizable_inventory_cost",
        )
    )
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True

    response = client.post(f"/buying/import-landed-cost/{landed.id}/submit", follow_redirects=True)

    assert response.status_code == 200
    assert "al menos una línea de mercancía" in response.get_data(as_text=True)
    persisted = database.session.get(ImportLandedCost, landed.id)
    assert persisted is not None and persisted.docstatus == 0
