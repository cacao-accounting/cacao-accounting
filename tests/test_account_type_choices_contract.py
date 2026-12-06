# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1914: el formulario de cuenta conserva tipos incluidos en el catálogo."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting.database import Accounts, database


@pytest.fixture
def cuenta_variacion(app):
    """Crea una cuenta editable con el tipo de variación ya almacenado."""
    code = f"SV{uuid4().hex[:8].upper()}"
    with app.app_context():
        cuenta = Accounts(
            entity="cacao",
            code=code,
            name="Variación de liquidación",
            group=False,
            classification="expense",
            account_type="purchase_settlement_variance",
            active=True,
            enabled=True,
        )
        database.session.add(cuenta)
        database.session.commit()
        account_id = cuenta.id

    yield code, account_id

    with app.app_context():
        cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code=code)).scalar_one_or_none()
        if cuenta is not None:
            database.session.delete(cuenta)
            database.session.commit()


def test_variance_de_liquidacion_de_compra_se_conserva_al_editar(app, authenticated_client, cuenta_variacion):
    """La edición acepta y persiste el tipo de cuenta usado por el catálogo."""
    code, account_id = cuenta_variacion
    response = authenticated_client().post(
        f"/accounting/account/{account_id}/edit",
        data={
            "code": code,
            "name": "Variación revisada",
            "entidad": "cacao",
            "clasificacion": "expense",
            "account_type": "purchase_settlement_variance",
            "activo": "y",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code=code)).scalar_one()
        assert cuenta.name == "Variación revisada"
        assert cuenta.account_type == "purchase_settlement_variance"
