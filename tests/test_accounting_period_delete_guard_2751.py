# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2751: eliminar un período contable no responde 500."""

from __future__ import annotations

from sqlalchemy import select

from cacao_accounting.database import AccountingPeriod, User, database


def test_periodo_protegido_se_rechaza_sin_borrar(entorno_contable_aislado):
    """El guard ICFR se presenta como aviso y el período permanece."""
    app = entorno_contable_aislado.app
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True

    response = client.post("/accounting/accounting_period/P2026-05/delete", follow_redirects=True)

    assert response.status_code == 200
    assert "maestro protegido" in response.get_data(as_text=True)
    assert database.session.get(AccountingPeriod, "P2026-05") is not None
