# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2661: editar una caja chica precarga compañía, cuenta, moneda y custodio."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.database import Accounts, PettyCashAccount, User, database


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_edicion_precarga_los_valores_actuales_y_guarda_sin_reseleccionar(entorno_contable_aislado):
    """Los selectores inicializan con los datos persistidos y el POST los conserva."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        account = Accounts(
            entity="cacao",
            code="PC-2661",
            name="Caja 2661",
            account_type="petty_cash",
            classification="asset",
            currency="NIO",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
        fund = PettyCashAccount(
            company="cacao",
            account_id=account.id,
            name="Caja precargada",
            currency="NIO",
            custodian_id=admin.id,
            float_amount=Decimal("2000.00000000"),
            is_active=True,
        )
        database.session.add(fund)
        database.session.commit()
        admin_id = str(admin.id)
        fund_id = str(fund.id)
        account_id = str(account.id)

    client = _authenticated_client(app, admin_id)
    html = client.get(f"/cash_management/petty-cash/{fund_id}/edit").get_data(as_text=True)

    for expected in (
        "initialValue: &#34;cacao&#34;",
        f"initialValue: &#34;{account_id}&#34;",
        "initialValue: &#34;NIO&#34;",
        f"initialValue: &#34;{admin_id}&#34;",
    ):
        assert expected in html
    assert 'name="company" x-model="selectedValue" value="cacao"' in html
    assert f'name="account_id" x-model="selectedValue" value="{account_id}"' in html
    assert 'name="currency" x-model="selectedValue" value="NIO"' in html

    response = client.post(
        f"/cash_management/petty-cash/{fund_id}/edit",
        data={
            "company": "cacao",
            "name": "Caja precargada",
            "account_id": account_id,
            "currency": "NIO",
            "custodian_id": admin_id,
            "float_amount": "2000",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        persisted = database.session.get(PettyCashAccount, fund_id)
        assert persisted is not None
        assert persisted.company == "cacao"
        assert persisted.account_id == account_id
        assert persisted.currency == "NIO"
        assert persisted.custodian_id == admin_id
