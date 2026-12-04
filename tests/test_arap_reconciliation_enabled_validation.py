# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2070: la política AR/AP exige `enabled` booleano."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from cacao_accounting.database import ArApReconciliationPolicy, User, database


def _admin_client(entorno_contable_aislado):
    """Devuelve un cliente autenticado dentro de la app aislada del caso."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin_id = database.session.execute(select(User.id).where(User.user == "admin")).scalar_one()
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True
    return app, client


@pytest.mark.parametrize("enabled", ["false", "true", 1, 0, None])
def test_enabled_no_booleano_responde_400(entorno_contable_aislado, enabled):
    """Cadenas y números no se coercionan ni dejan una política parcial."""
    app, client = _admin_client(entorno_contable_aislado)
    response = client.post("/api/accounting/arap-reconciliation", json={"company": "cacao", "enabled": enabled})

    assert response.status_code == 400
    assert response.get_json()["error"] == "El campo enabled debe ser booleano."
    database.session.remove()
    with app.app_context():
        assert (
            database.session.execute(
                select(ArApReconciliationPolicy).where(ArApReconciliationPolicy.company == "cacao")
            ).scalar_one_or_none()
            is None
        )


def test_enabled_false_se_conserva(entorno_contable_aislado):
    """El booleano JSON false deshabilita y persiste la política."""
    app, client = _admin_client(entorno_contable_aislado)
    response = client.post("/api/accounting/arap-reconciliation", json={"company": "cacao", "enabled": False})

    assert response.status_code == 200
    assert response.get_json()["enabled"] is False
    with app.app_context():
        policy = database.session.execute(
            select(ArApReconciliationPolicy).where(ArApReconciliationPolicy.company == "cacao")
        ).scalar_one()
        assert policy.enabled is False
