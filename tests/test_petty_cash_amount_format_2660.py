# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2660: los importes de caja chica se muestran formateados, no como Decimal crudo."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.database import (
    Accounts,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashReconciliation,
    PettyCashReplenishment,
    PettyCashVoucher,
    User,
    database,
)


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
        voucher = PettyCashVoucher(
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
        delivered_voucher = PettyCashVoucher(
            company="cacao",
            petty_cash_id=fund.id,
            posting_date=date(2026, 5, 14),
            delivered_to="Luis Cajero",
            concept="Transporte",
            amount=Decimal("50.00000000"),
            transaction_currency="NIO",
            voucher_status="entregado",
            docstatus=1,
        )
        expense = PettyCashExpense(
            company="cacao",
            petty_cash_id=fund.id,
            posting_date=date(2026, 5, 13),
            concept="Gasto formateado",
            expense_account_code="5201",
            amount=Decimal("250.00000000"),
            transaction_currency="NIO",
            docstatus=1,
        )
        expenses_for_pagination = [
            PettyCashExpense(
                company="cacao",
                petty_cash_id=fund.id,
                posting_date=date(2026, 5, 1),
                concept=f"Gasto paginado {number}",
                expense_account_code=f"51{number:02d}",
                amount=Decimal("1.00000000"),
                transaction_currency="NIO",
                docstatus=1,
            )
            for number in range(1, 11)
        ]
        replenishment = PettyCashReplenishment(
            company="cacao",
            petty_cash_id=fund.id,
            request_date=date(2026, 5, 12),
            amount=Decimal("300.00000000"),
            transaction_currency="NIO",
            status="borrador",
            docstatus=0,
        )
        reconciliation = PettyCashReconciliation(
            company="cacao",
            petty_cash_id=fund.id,
            reconciliation_date=date(2026, 5, 11),
            ledger_balance=Decimal("1340.00000000"),
            expected_cash=Decimal("1340.00000000"),
            counted_cash=Decimal("1300.00000000"),
            difference=Decimal("-40.00000000"),
            transaction_currency="NIO",
            status="borrador",
            docstatus=0,
        )
        database.session.add_all(
            [voucher, delivered_voucher, expense, *expenses_for_pagination, replenishment, reconciliation]
        )
        database.session.commit()
        admin_id = str(admin.id)
        fund_id = str(fund.id)
        voucher_id = str(voucher.id)
        delivered_voucher_id = str(delivered_voucher.id)
        reconciliation_id = str(reconciliation.id)

    client = _authenticated_client(app, admin_id)
    listado = client.get("/cash_management/petty-cash/list").get_data(as_text=True)
    detalle = client.get(f"/cash_management/petty-cash/{fund_id}").get_data(as_text=True)
    vales = client.get("/cash_management/petty-cash-voucher/list").get_data(as_text=True)
    edicion = client.get(f"/cash_management/petty-cash/{fund_id}/edit").get_data(as_text=True)
    vale_edicion = client.get(f"/cash_management/petty-cash-voucher/{voucher_id}/edit").get_data(as_text=True)
    gastos = client.get("/cash_management/petty-cash-expense/list").get_data(as_text=True)
    gastos_pagina_dos = client.get("/cash_management/petty-cash-expense/list?page=2").get_data(as_text=True)
    gastos_filtrados = client.get("/cash_management/petty-cash-expense/list?search=5201").get_data(as_text=True)
    gastos_sin_resultados = client.get("/cash_management/petty-cash-expense/list?search=sin-coincidencias").get_data(
        as_text=True
    )
    reposiciones = client.get("/cash_management/petty-cash-replenishment/list").get_data(as_text=True)
    conciliaciones = client.get("/cash_management/petty-cash-reconciliation/list").get_data(as_text=True)
    conciliacion_edicion = client.get(f"/cash_management/petty-cash-reconciliation/{reconciliation_id}/edit").get_data(
        as_text=True
    )
    apertura = client.get(
        f"/cash_management/petty-cash-replenishment/new?petty_cash_id={fund_id}&transaction_type=opening"
    ).get_data(as_text=True)
    reposicion_nueva = client.get(
        f"/cash_management/petty-cash-replenishment/new?petty_cash_id={fund_id}&transaction_type=replenishment"
    ).get_data(as_text=True)
    gasto_desde_vale = client.get(f"/cash_management/petty-cash-expense/new?voucher_id={delivered_voucher_id}").get_data(
        as_text=True
    )

    assert "1,340.00" in listado
    assert "1,340.00" in detalle
    assert "100.00" in vales
    assert 'value="100.00"' in vale_edicion
    assert "250.00" in gastos
    assert 'name="search"' in gastos
    assert "250.00" in gastos_filtrados
    assert "No se encontraron gastos para los filtros seleccionados." in gastos_sin_resultados
    assert "Página 1 de 2" in gastos
    assert "Página 2 de 2" in gastos_pagina_dos
    assert "Gasto paginado" in gastos_pagina_dos
    assert "300.00" in reposiciones
    assert "1,340.00" in conciliaciones
    assert "1,300.00" in conciliaciones
    assert "-40.00" in conciliaciones
    assert 'value="1300.00"' in conciliacion_edicion
    assert "NIO 1,340.00" in apertura
    assert "NIO 250.00" in reposicion_nueva
    assert 'value="50.00"' in gasto_desde_vale
    assert re.search(r'id="beneficiary"[^>]*readonly', gasto_desde_vale)
    for html in (
        listado,
        detalle,
        vales,
        edicion,
        vale_edicion,
        gastos,
        reposiciones,
        conciliaciones,
        conciliacion_edicion,
        apertura,
        reposicion_nueva,
        gasto_desde_vale,
    ):
        assert "1340.00000000" not in html
        assert "100.00000000" not in html
        assert "250.00000000" not in html
        assert "300.00000000" not in html
        assert "1300.00000000" not in html
        assert "0E-8" not in html
    assert 'value="1340.00"' in edicion
    assert 'value="0.00"' in edicion
