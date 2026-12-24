# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2747: un ILC aprobado sin asientos GL puede anularse."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select

from cacao_accounting.contabilidad.posting_service import cancel_document
from cacao_accounting.database import ImportLandedCost, User, database

FECHA = date(2026, 5, 15)


def test_expediente_sin_gl_se_anula(entorno_contable_aislado):
    """La ausencia de asientos no bloquea la anulación del expediente."""
    del entorno_contable_aislado
    landed = ImportLandedCost(
        company="cacao",
        posting_date=FECHA,
        document_date=FECHA,
        allocation_method="by_value",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=1,
        docstatus=1,
    )
    database.session.add(landed)
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())

    cancel_document(
        landed,
        reason="Sin movimientos contables",
        actor_user_id=admin_id,
        cancellation_date=FECHA,
    )
    database.session.commit()

    persisted = database.session.get(ImportLandedCost, landed.id)
    assert persisted is not None and persisted.docstatus == 2
