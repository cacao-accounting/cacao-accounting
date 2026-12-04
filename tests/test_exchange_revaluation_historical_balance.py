# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""La revalorización histórica ignora corridas posteriores a su corte.

En el escenario de #2120, el valor al 31 de octubre debe contener la factura
por 3.600 NIO y el ajuste de septiembre por 100 NIO. La corrida de noviembre
no existía todavía a esa fecha y no debe contaminar el saldo histórico.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from cacao_accounting.contabilidad.exchange_revaluation_service import ExchangeRevaluationService
from cacao_accounting.database import (
    Accounts,
    Book,
    ExchangeRevaluation,
    ExchangeRevaluationItem,
    GLEntry,
    database,
)


def _sembrar(application, run_date: date, document_no: str, account_id: str | None = None):
    """Registra una revaluación balanceada y vinculada a la factura."""
    with application.app_context():
        libro = (
            database.session.execute(
                database.select(Book).filter_by(entity="cacao").order_by(Book.is_primary.desc(), Book.code.asc())
            )
            .scalars()
            .first()
        )
        assert libro is not None
        if account_id is None:
            cuenta = Accounts(
                code=f"1101-{document_no}",
                name="Cuenta por cobrar",
                entity="cacao",
                group=False,
                active=True,
                enabled=True,
                account_type="receivable",
            )
            database.session.add(cuenta)
            database.session.flush()
        else:
            cuenta = database.session.execute(database.select(Accounts).filter_by(id=account_id)).scalar_one()
        contra = Accounts(
            code=f"4199-{document_no}",
            name="Ganancia cambiaria no realizada",
            entity="cacao",
            group=False,
            active=True,
            enabled=True,
            account_type="income",
        )
        database.session.add(contra)
        database.session.flush()
        run = ExchangeRevaluation(
            company="cacao",
            status="posted",
            docstatus=1,
            run_date=run_date,
            month=run_date.month,
            year=run_date.year,
            currency="NIO",
            document_no=document_no,
        )
        database.session.add(run)
        database.session.flush()
        entry = GLEntry(
            posting_date=run_date,
            company="cacao",
            ledger_id=libro.id,
            account_id=cuenta.id,
            debit=Decimal("100"),
            credit=Decimal("0"),
            voucher_type="exchange_revaluation",
            voucher_id=run.id,
            is_cancelled=False,
        )
        counterpart = GLEntry(
            posting_date=run_date,
            company="cacao",
            ledger_id=libro.id,
            account_id=contra.id,
            debit=Decimal("0"),
            credit=Decimal("100"),
            voucher_type="exchange_revaluation",
            voucher_id=run.id,
            is_cancelled=False,
        )
        database.session.add_all([entry, counterpart])
        database.session.flush()
        database.session.add(
            ExchangeRevaluationItem(
                revaluation_id=run.id,
                reference_type="sales_invoice",
                reference_id="INV-1",
                source_document_type="sales_invoice",
                source_document_id="INV-1",
                difference_amount=Decimal("100"),
                exchange_difference=Decimal("100"),
                previous_ledger_balance=Decimal("3600"),
                revalued_balance=Decimal("3700"),
                account_id=cuenta.id,
                ledger_id=libro.id,
                open_amount_original=Decimal("100"),
                journal_line_id=entry.id,
            )
        )
        database.session.commit()
        return libro.id, cuenta.id


def _sembrar_factura(application, libro_id: str, account_id: str) -> None:
    """Registra factura de 100 USD a 36 NIO/USD con partida doble."""
    with application.app_context():
        contra = Accounts(
            code="4199-INV-1",
            name="Ingresos por ventas",
            entity="cacao",
            group=False,
            active=True,
            enabled=True,
            account_type="income",
        )
        database.session.add(contra)
        database.session.flush()
        database.session.add_all(
            [
                GLEntry(
                    posting_date=date(2026, 5, 15),
                    company="cacao",
                    ledger_id=libro_id,
                    account_id=account_id,
                    debit=Decimal("3600"),
                    credit=Decimal("0"),
                    voucher_type="sales_invoice",
                    voucher_id="INV-1",
                    is_cancelled=False,
                ),
                GLEntry(
                    posting_date=date(2026, 5, 15),
                    company="cacao",
                    ledger_id=libro_id,
                    account_id=contra.id,
                    debit=Decimal("0"),
                    credit=Decimal("3600"),
                    voucher_type="sales_invoice",
                    voucher_id="INV-1",
                    is_cancelled=False,
                ),
            ]
        )
        database.session.commit()


def test_el_saldo_solo_suma_corridas_hasta_el_corte(app):
    """El saldo al corte suma factura y revaluación anterior, no la futura."""
    libro_id, cuenta_id = _sembrar(app, date(2026, 9, 30), "REV-SEP")
    _sembrar(app, date(2026, 11, 30), "REV-NOV", account_id=cuenta_id)
    _sembrar_factura(app, libro_id, cuenta_id)

    with app.app_context():
        libro = database.session.get(Book, libro_id)
        candidato = SimpleNamespace(
            source_document_type="sales_invoice",
            source_document_id="INV-1",
            account_id=cuenta_id,
            normal_balance="debit",
            open_amount_original=Decimal("100"),
            total_amount_original=Decimal("100"),
            as_of_date=date(2026, 10, 31),
        )
        # Este cálculo no tiene una API pública; se comprueba el saldo observable
        # del servicio para aislar la regla del corte histórico.
        saldo = ExchangeRevaluationService()._current_ledger_balance(candidato, libro)  # pylint: disable=protected-access

        # 100 USD × 36 NIO/USD + 100 NIO de ajuste de septiembre.
        assert saldo == Decimal("3700.0000")
