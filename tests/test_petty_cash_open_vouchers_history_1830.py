# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1830: el saldo histórico de vales usa la entrega efectiva.

El total de vales abiertos a un corte dependía del estado actual del vale.
Un borrador entregado después del corte se contaba retroactivamente, y un
vale cancelado después del corte desaparecía del saldo histórico. La entrega
y la cancelación quedan auditadas para reconstruir el saldo a la fecha.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.bancos.services import (
    create_petty_cash_reconciliation,
    petty_cash_open_vouchers_total,
    set_petty_cash_voucher_status,
)
from cacao_accounting.database import (
    Accounts,
    Book,
    GLEntry,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashReconciliation,
    PettyCashReplenishment,
    PettyCashVoucher,
    database,
)

ENTREGA = date(2000, 1, 1)
CORTE = date(2000, 1, 15)
LIQUIDACION = date(2000, 1, 20)
_FONDOS: list[tuple[str, str]] = []


@pytest.fixture(autouse=True)
def _limpia_fondos(app):
    """Elimina los fondos de prueba para no contaminar la base compartida."""
    yield
    with app.app_context():
        for fondo_id, cuenta_id in _FONDOS:
            voucher_ids = database.session.execute(select(GLEntry.voucher_id).filter_by(account_id=cuenta_id)).scalars().all()
            database.session.execute(database.delete(PettyCashVoucher).where(PettyCashVoucher.petty_cash_id == fondo_id))
            database.session.execute(database.delete(PettyCashExpense).where(PettyCashExpense.petty_cash_id == fondo_id))
            database.session.execute(
                database.delete(PettyCashReconciliation).where(PettyCashReconciliation.petty_cash_id == fondo_id)
            )
            if voucher_ids:
                database.session.execute(database.delete(GLEntry).where(GLEntry.voucher_id.in_(voucher_ids)))
            fondo = database.session.get(PettyCashAccount, fondo_id)
            if fondo is not None:
                database.session.delete(fondo)
                database.session.flush()
            database.session.execute(database.delete(Accounts).where(Accounts.id == cuenta_id))
            database.session.commit()
        _FONDOS.clear()


def _fondo() -> PettyCashAccount:
    """Crea un fondo de caja chica en la moneda del libro primario."""
    sufijo = uuid4().hex[:6]
    cuenta = Accounts(
        entity="cacao",
        code=f"PC{sufijo}",
        name=f"Caja chica {sufijo}",
        classification="asset",
        account_type="cash",
    )
    database.session.add(cuenta)
    database.session.flush()
    fondo = PettyCashAccount(
        company="cacao",
        account_id=cuenta.id,
        name=f"Fondo {sufijo}",
        currency="NIO",
        float_amount=Decimal("100"),
    )
    database.session.add(fondo)
    database.session.flush()
    _FONDOS.append((fondo.id, cuenta.id))
    return fondo


def _asiento_en_libro(fondo: PettyCashAccount, amount: Decimal, posting_date: date = ENTREGA) -> None:
    """Registra en el GL una reposición balanceada del fondo desde el banco."""
    libro = database.session.execute(select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
    cuenta_fondo = database.session.get(Accounts, fondo.account_id)
    cuenta_banco = database.session.execute(select(Accounts).filter_by(entity=fondo.company, code="1102")).scalar_one()
    voucher_id = f"v-{uuid4().hex[:8]}"
    database.session.add_all(
        [
            GLEntry(
                company=fondo.company,
                account_id=fondo.account_id,
                account_code=cuenta_fondo.code,
                ledger_id=libro.id,
                posting_date=posting_date,
                debit=amount,
                credit=Decimal("0"),
                voucher_type="journal_entry",
                voucher_id=voucher_id,
            ),
            GLEntry(
                company=fondo.company,
                account_id=cuenta_banco.id,
                account_code=cuenta_banco.code,
                ledger_id=libro.id,
                posting_date=posting_date,
                debit=Decimal("0"),
                credit=amount,
                voucher_type="journal_entry",
                voucher_id=voucher_id,
            ),
        ]
    )


def _vale(fondo: PettyCashAccount, amount: Decimal = Decimal("100")) -> PettyCashVoucher:
    """Crea un vale entregado al inicio del período de prueba."""
    vale = PettyCashVoucher(
        company=fondo.company,
        petty_cash_id=fondo.id,
        voucher_no=f"VALE-{uuid4().hex[:8]}",
        voucher_status="entregado",
        docstatus=1,
        concept="Compra para rendir",
        amount=amount,
        posting_date=ENTREGA,
        delivered_on=ENTREGA,
    )
    database.session.add(vale)
    database.session.flush()
    return vale


def test_entrega_posterior_al_corte_no_cuenta_antes(app, entorno_contable):
    """Un vale entregado después del corte no aparece retroactivamente."""
    del entorno_contable
    with app.app_context():
        fondo = _fondo()
        vale = PettyCashVoucher(
            company=fondo.company,
            petty_cash_id=fondo.id,
            voucher_no=f"VALE-{uuid4().hex[:8]}",
            voucher_status="borrador",
            docstatus=0,
            concept="Compra para rendir",
            amount=Decimal("100"),
            posting_date=ENTREGA,
        )
        database.session.add(vale)
        database.session.commit()

        assert petty_cash_open_vouchers_total(fondo, CORTE) == Decimal("0")

        set_petty_cash_voucher_status(vale, "entregado")

        assert vale.delivered_on is not None
        assert petty_cash_open_vouchers_total(fondo, CORTE) == Decimal("0")
        assert petty_cash_open_vouchers_total(fondo, vale.delivered_on) == Decimal("100")


def test_liquidacion_posterior_conserva_el_saldo_del_corte(app, entorno_contable):
    """El corte previo a la liquidación mantiene el vale y su efectivo esperado."""
    del entorno_contable
    with app.app_context():
        fondo = _fondo()
        _asiento_en_libro(fondo, Decimal("100"))
        vale = _vale(fondo)
        database.session.commit()

        conciliacion = create_petty_cash_reconciliation(
            company=fondo.company,
            petty_cash_id=fondo.id,
            reconciliation_date=CORTE,
            counted_cash=Decimal("0"),
        )
        assert conciliacion.ledger_balance == Decimal("100")
        assert conciliacion.open_vouchers == Decimal("100")
        assert conciliacion.expected_cash == Decimal("0")

        gasto = PettyCashExpense(
            company=fondo.company,
            petty_cash_id=fondo.id,
            voucher_id=vale.id,
            posting_date=LIQUIDACION,
            amount=Decimal("100"),
            concept="Compra para rendir",
            expense_account_code="EXP-TEST",
        )
        database.session.add(gasto)
        database.session.flush()
        vale.expense_id = gasto.id
        vale.voucher_status = "liquidado"
        database.session.commit()

        assert petty_cash_open_vouchers_total(fondo, CORTE) == Decimal("100")
        assert petty_cash_open_vouchers_total(fondo, LIQUIDACION) == Decimal("0")



@pytest.mark.parametrize("desktop", [False, True])
def test_cancelar_vale_entregado_sin_gasto_reintegra_efectivo_bajo_icfr_2666(app, entorno_contable, desktop):
    """Anular un vale no liquidado libera el efectivo sin tocar GL ni crear gasto."""
    del entorno_contable
    modo_original = app.config.get("MODO_ESCRITORIO")
    icfr_original = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    try:
        app.config["MODO_ESCRITORIO"] = desktop
        app.config["INTERNAL_CONTROLS_ENFORCE"] = True
        with app.app_context():
            fondo = _fondo()
            _asiento_en_libro(fondo, Decimal("150"))
            vale = _vale(fondo, Decimal("150"))
            database.session.commit()

            antes = create_petty_cash_reconciliation(
                company=fondo.company,
                petty_cash_id=fondo.id,
                reconciliation_date=ENTREGA,
                counted_cash=Decimal("0"),
            )
            assert antes.ledger_balance == Decimal("150")
            assert antes.open_vouchers == Decimal("150")
            assert antes.expected_cash == Decimal("0")
            gl_ids_antes = set(database.session.execute(select(GLEntry.id)).scalars())

            vale = set_petty_cash_voucher_status(vale, "cancelado")

            assert vale.voucher_status == "cancelado"
            assert vale.docstatus == 2
            assert vale.cancelled_at is not None
            assert petty_cash_open_vouchers_total(fondo) == Decimal("0")
            despues = create_petty_cash_reconciliation(
                company=fondo.company,
                petty_cash_id=fondo.id,
                reconciliation_date=vale.cancelled_at.date(),
                counted_cash=Decimal("150"),
            )
            assert despues.ledger_balance == Decimal("150")
            assert despues.open_vouchers == Decimal("0")
            assert despues.expected_cash == Decimal("150")
            assert set(database.session.execute(select(GLEntry.id)).scalars()) == gl_ids_antes
            assert database.session.execute(select(PettyCashExpense).where(PettyCashExpense.petty_cash_id == fondo.id)).scalars().all() == []
            assert database.session.execute(
                select(PettyCashReplenishment).where(PettyCashReplenishment.petty_cash_id == fondo.id)
            ).scalars().all() == []
            vale.voucher_status = "entregado"
            with pytest.raises(ValueError, match="inmutables"):
                database.session.flush()
            database.session.rollback()
            database.session.refresh(vale)
            assert vale.voucher_status == "cancelado"
    finally:
        app.config["MODO_ESCRITORIO"] = modo_original
        app.config["INTERNAL_CONTROLS_ENFORCE"] = icfr_original


def test_cancelacion_posterior_conserva_el_saldo_del_corte(app, entorno_contable):
    """Un vale cancelado después del corte seguía abierto en la fecha consultada."""
    del entorno_contable
    with app.app_context():
        fondo = _fondo()
        vale = _vale(fondo)
        database.session.commit()

        set_petty_cash_voucher_status(vale, "cancelado")

        assert vale.cancelled_at is not None
        assert petty_cash_open_vouchers_total(fondo, CORTE) == Decimal("100")
        assert petty_cash_open_vouchers_total(fondo, vale.cancelled_at.date()) == Decimal("0")


def test_cancelacion_de_borrador_no_inventa_fecha_de_entrega(app, entorno_contable):
    """Un borrador nunca entregado no forma parte del efectivo comprometido histórico."""
    del entorno_contable
    with app.app_context():
        fondo = _fondo()
        vale = PettyCashVoucher(
            company=fondo.company,
            petty_cash_id=fondo.id,
            voucher_no=f"VALE-{uuid4().hex[:8]}",
            voucher_status="borrador",
            docstatus=0,
            concept="Vale nunca entregado",
            amount=Decimal("100"),
            posting_date=ENTREGA,
        )
        database.session.add(vale)
        database.session.commit()

        set_petty_cash_voucher_status(vale, "cancelado")

        assert vale.cancelled_at is not None
        assert vale.delivered_on is None
        assert petty_cash_open_vouchers_total(fondo, CORTE) == Decimal("0")


def test_cancelar_vale_legacy_entregado_guarda_evidencia_de_entrega(app, entorno_contable):
    """Al cancelar un vale legacy entregado, posting_date fija su entrega histórica."""
    del entorno_contable
    with app.app_context():
        fondo = _fondo()
        vale = _vale(fondo)
        vale.delivered_on = None
        database.session.commit()

        set_petty_cash_voucher_status(vale, "cancelado")

        assert vale.delivered_on == ENTREGA
        assert petty_cash_open_vouchers_total(fondo, CORTE) == Decimal("100")
