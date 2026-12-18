# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2659: el listado de cajas chicas muestra el usuario del custodio, no su ULID."""

from __future__ import annotations

from sqlalchemy import select

from cacao_accounting.database import Accounts, PettyCashAccount, User, database


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_listado_muestra_usuario_cuando_el_custodio_no_tiene_nombre(entorno_contable_aislado):
    """Sin nombre visible se usa el login y nunca se expone el ULID."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin.name = None
        account = Accounts(
            entity="cacao",
            code="PC-2659",
            name="Caja 2659",
            account_type="petty_cash",
            classification="asset",
            currency="NIO",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
        database.session.add(
            PettyCashAccount(
                company="cacao",
                account_id=account.id,
                name="Caja con custodio",
                currency="NIO",
                custodian_id=admin.id,
                is_active=True,
            )
        )
        database.session.commit()
        admin_id = str(admin.id)

    response = _authenticated_client(app, admin_id).get("/cash_management/petty-cash/list")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Caja con custodio" in html
    assert "admin" in html
    assert admin_id not in html
