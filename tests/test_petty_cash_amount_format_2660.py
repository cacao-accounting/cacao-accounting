# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2660: los importes de caja chica se muestran formateados, no como Decimal crudo."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.database import Accounts, PettyCashAccount, PettyCashVoucher, User, database


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_pantallas_de_caja_chica_no_muestran_decimal_crudo(entorno_contable_aislado):
    """Listado, detalle, vales y edición aplican formato legible a los importes."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        account = Accounts(
            entity="cacao",
            code="PC-2660",
            name="Caja 2660",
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
            name="Caja formato",
            currency="NIO",
            float_amount=Decimal("1340.00000000"),
            overdraft_limit=Decimal("0E-8"),
            custodian_id=admin.id,
            is_active=True,
        )
        database.session.add(fund)
        database.session.flush()
        database.session.add(
            PettyCashVoucher(
                company="cacao",
                petty_cash_id=fund.id,
                posting_date=date(2026, 5, 15),
                delivered_to="María Pérez",
                concept="Compra de útiles",
                amount=Decimal("100.00000000"),
                transaction_currency="NIO",
                voucher_status="borrador",
                docstatus=0,
            )
        )
        database.session.commit()
        admin_id = str(admin.id)
        fund_id = str(fund.id)

    client = _authenticated_client(app, admin_id)
    listado = client.get("/cash_management/petty-cash/list").get_data(as_text=True)
    detalle = client.get(f"/cash_management/petty-cash/{fund_id}").get_data(as_text=True)
    vales = client.get("/cash_management/petty-cash-voucher/list").get_data(as_text=True)
    edicion = client.get(f"/cash_management/petty-cash/{fund_id}/edit").get_data(as_text=True)

    assert "1,340.00" in listado
    assert "1,340.00" in detalle
    assert "100.00" in vales
    for html in (listado, detalle, vales, edicion):
        assert "1340.00000000" not in html
        assert "100.00000000" not in html
        assert "0E-8" not in html
    assert 'value="1340.00"' in edicion
    assert 'value="0.00"' in edicion
