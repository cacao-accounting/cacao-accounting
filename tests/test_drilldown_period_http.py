# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1939: el drilldown conserva el rango de períodos al navegar.

La prueba renderiza un reporte padre con dos períodos, extrae el enlace real de
drilldown y abre el detalle: el movimiento debe filtrar por ese rango, no por el
período predeterminado de la compañía.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from html import unescape
from uuid import uuid4

import pytest

from cacao_accounting.database import Accounts, AccountingPeriod, Book, GLEntry, database


@pytest.fixture
def movimientos_en_dos_periodos(app, entorno_contable):
    """Tres movimientos: dos dentro del rango solicitado y uno fuera."""
    del entorno_contable
    sufijo = uuid4().hex[:5]
    with app.app_context():
        cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
        cuenta_contrapartida = database.session.execute(
            database.select(Accounts).filter_by(entity="cacao", code="4101")
        ).scalar_one()
        libro = database.session.execute(database.select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
        periodos = [
            AccountingPeriod(
                id=f"P{sufijo}A",
                entity="cacao",
                fiscal_year_id="FY2026",
                name=f"Enero {sufijo}",
                start=date(2026, 1, 1),
                end=date(2026, 1, 31),
                enabled=True,
                is_closed=False,
            ),
            AccountingPeriod(
                id=f"P{sufijo}B",
                entity="cacao",
                fiscal_year_id="FY2026",
                name=f"Febrero {sufijo}",
                start=date(2026, 2, 1),
                end=date(2026, 2, 28),
                enabled=True,
                is_closed=False,
            ),
        ]
        database.session.add_all(periodos)
        database.session.flush()
        vouchers = {
            "dentro": f"V-{sufijo}-DENTRO",
            "dentro_2": f"V-{sufijo}-DENTRO-2",
            "fuera": f"V-{sufijo}-FUERA",
        }
        movimientos = []
        for fecha, clave in (
            (date(2026, 1, 15), "dentro"),
            (date(2026, 2, 15), "dentro_2"),
            (date(2026, 3, 15), "fuera"),
        ):
            for account, debit, credit in (
                (cuenta, Decimal("10"), Decimal("0")),
                (cuenta_contrapartida, Decimal("0"), Decimal("10")),
            ):
                movimiento = GLEntry(
                    company="cacao",
                    ledger_id=libro.id,
                    account_id=account.id,
                    account_code=account.code,
                    account_currency="NIO",
                    company_currency="NIO",
                    exchange_rate=Decimal("1"),
                    posting_date=fecha,
                    debit=debit,
                    credit=credit,
                    voucher_type="journal_entry",
                    voucher_id=vouchers[clave],
                    document_no=vouchers[clave],
                )
                database.session.add(movimiento)
                movimientos.append(movimiento)
        database.session.commit()
        ids = {
            "desde": periodos[0].id,
            "hasta": periodos[1].id,
            "vouchers": vouchers,
            "movimientos": [movimiento.id for movimiento in movimientos],
        }
    return ids


def test_el_enlace_del_reporte_conserva_el_rango_y_el_destino_lo_aplica(
    app, authenticated_client, movimientos_en_dos_periodos
):
    """El href lleva los dos períodos y el detalle excluye el movimiento de marzo."""
    ids = movimientos_en_dos_periodos
    client = authenticated_client("admin")
    reporte = client.get(
        "/reports/account-summary",
        query_string={
            "company": "cacao",
            "accounting_period_from": ids["desde"],
            "accounting_period_to": ids["hasta"],
            "apply_filters": "1",
        },
    )

    assert reporte.status_code == 200
    cuerpo = unescape(reporte.get_data(as_text=True))
    enlaces = re.findall(r'href="([^"]*account-movement[^"]*)"', cuerpo)
    assert enlaces
    enlace = enlaces[0]
    assert f"accounting_period_from={ids['desde']}" in enlace
    assert f"accounting_period_to={ids['hasta']}" in enlace

    detalle = client.get(f"{enlace}&apply_filters=1")
    assert detalle.status_code == 200
    cuerpo_detalle = detalle.get_data(as_text=True)
    assert ids["vouchers"]["dentro"] in cuerpo_detalle
    assert ids["vouchers"]["dentro_2"] in cuerpo_detalle
    assert ids["vouchers"]["fuera"] not in cuerpo_detalle
