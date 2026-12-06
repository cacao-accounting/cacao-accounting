# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1837: la conciliación expone evidencia GL sin tercero o sin libro.

El join interno con ``Book`` y el filtro ``party_id IS NOT NULL`` ocultaban las
partidas irregulares de cuentas de control: la matriz se presentaba balanceada
aunque existiera evidencia huérfana. Ahora esas filas producen una dimensión
propia con la diferencia visible.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl
from cacao_accounting.database import Accounts, GLEntry, Party, database

FECHA = date(2026, 5, 20)


def _cuenta_payable(app) -> Accounts:
    with app.app_context():
        return database.session.execute(
            select(Accounts).where(Accounts.entity == "cacao", Accounts.code == "2101")
        ).scalar_one()


def test_la_conciliacion_expone_gl_sin_tercero_ni_libro(entorno_contable):
    """Una partida huérfana en cuenta de control deja la matriz en desbalance."""
    app = entorno_contable.app
    cuenta = _cuenta_payable(app)
    with app.app_context():
        database.session.add(
            GLEntry(
                company="cacao",
                account_id=cuenta.id,
                account_code=cuenta.code,
                voucher_type="journal_entry",
                voucher_id="JE-HUERFANO-1837",
                posting_date=FECHA,
                debit=Decimal("0"),
                credit=Decimal("50"),
                party_id=None,
                ledger_id=None,
                is_cancelled=False,
            )
        )
        database.session.commit()

        resultado = reconcile_arap_to_gl(company="cacao", as_of_date=FECHA, mode="log")

        assert resultado.is_balanced is False
        huerfanas = [line for line in resultado.lines if line.key.party_id == "" and line.key.ledger_id == ""]
        assert len(huerfanas) == 1
        assert huerfanas[0].key.ledger_type == "AP"
        assert huerfanas[0].subledger_amount == Decimal("0")
        assert huerfanas[0].gl_amount == Decimal("50")
        assert huerfanas[0].difference == Decimal("-50")


def test_la_conciliacion_por_tercero_ignora_evidencia_huerfana(entorno_contable):
    """La vista filtrada por tercero no arrastra filas sin tercero."""
    app = entorno_contable.app
    cuenta = _cuenta_payable(app)
    with app.app_context():
        proveedor = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        database.session.add(
            GLEntry(
                company="cacao",
                account_id=cuenta.id,
                account_code=cuenta.code,
                voucher_type="journal_entry",
                voucher_id="JE-HUERFANO-1837-F",
                posting_date=FECHA,
                debit=Decimal("0"),
                credit=Decimal("50"),
                party_id=None,
                ledger_id=None,
                is_cancelled=False,
            )
        )
        database.session.commit()

        resultado = reconcile_arap_to_gl(
            company="cacao",
            as_of_date=FECHA,
            mode="log",
            party_id=str(proveedor.id),
        )

        assert resultado.is_balanced
        assert all(line.key.party_id == str(proveedor.id) for line in resultado.lines)


def test_el_filtro_de_moneda_conserva_gl_sin_libro(entorno_contable):
    """Un GL sin libro usa company_currency para pasar el filtro monetario."""
    app = entorno_contable.app
    cuenta = _cuenta_payable(app)
    with app.app_context():
        database.session.add(
            GLEntry(
                company="cacao",
                account_id=cuenta.id,
                account_code=cuenta.code,
                voucher_type="journal_entry",
                voucher_id="JE-HUERFANO-1837-CURRENCY",
                posting_date=FECHA,
                debit=Decimal("0"),
                credit=Decimal("50"),
                party_id=None,
                ledger_id=None,
                company_currency="NIO",
                is_cancelled=False,
            )
        )
        database.session.commit()

        resultado = reconcile_arap_to_gl(
            company="cacao",
            as_of_date=FECHA,
            mode="log",
            currencies=("NIO",),
        )

        assert resultado.is_balanced is False
        huérfana = next(line for line in resultado.lines if line.key.party_id == "" and line.key.ledger_id == "")
        assert huérfana.key.ledger_type == "AP"
        assert huérfana.key.currency == "NIO"
        assert huérfana.subledger_amount == Decimal("0")
        assert huérfana.gl_amount == Decimal("50")
        assert huérfana.difference == Decimal("-50")
