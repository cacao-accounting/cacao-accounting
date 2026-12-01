# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1502: la conciliación bancaria acepta reversas de otro período.

Una reversa contabilizada en un período posterior afecta la cuenta bancaria y
debe poder empatarse con el extracto. La contrapartida técnica de una anulación
del mismo período no es conciliable.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

import pytest

from cacao_accounting.bancos.reconciliation_service import (
    BankReconciliationError,
    _validate_gl_entry_eligibility,
    find_bank_reconciliation_candidates,
)
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Bank,
    BankAccount,
    BankTransaction,
    Book,
    GLEntry,
    Party,
    database,
)


def _periodo(period_id: str, start: date, end: date) -> None:
    """Crea un período contable mensual o quincenal."""
    if database.session.get(AccountingPeriod, period_id) is None:
        database.session.add(
            AccountingPeriod(
                id=period_id,
                entity="cacao",
                fiscal_year_id="FY2026",
                name=period_id,
                start=start,
                end=end,
                enabled=True,
                is_closed=False,
            )
        )
        database.session.flush()


def _escenario() -> tuple[str, str, str, str]:
    """Devuelve IDs de transacción, reversa interperíodo y reversa del mismo período."""
    suffix = uuid4().hex[:6]
    _periodo("P2026-10A", date(2026, 10, 1), date(2026, 10, 15))
    _periodo("P2026-10B", date(2026, 10, 16), date(2026, 10, 31))
    book = database.session.execute(select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
    account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
    bank = Bank(name=f"Banco {suffix}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    bank_account = BankAccount(
        company="cacao",
        bank_id=bank.id,
        account_name=f"Cuenta {suffix}",
        account_no=f"CTA-{suffix}",
        currency="NIO",
        gl_account_id=account.id,
        is_active=True,
    )
    database.session.add(bank_account)
    database.session.flush()
    transaction = BankTransaction(
        identity_key=f"identity-{suffix}",
        bank_account_id=bank_account.id,
        posting_date=date(2026, 10, 20),
        deposit=Decimal("0"),
        withdrawal=Decimal("100"),
        description="Retiro con reversa interperíodo",
        is_reconciled=False,
    )
    database.session.add(transaction)
    database.session.flush()

    def gl_entry(**kwargs) -> GLEntry:
        values = {
            "company": "cacao",
            "ledger_id": book.id,
            "account_id": account.id,
            "account_code": account.code,
            "party_type": "customer",
            "party_id": customer.id,
            "account_currency": "NIO",
            "company_currency": "NIO",
            "exchange_rate": Decimal("1"),
            "voucher_type": "journal_entry",
        }
        values.update(kwargs)
        entry = GLEntry(**values)
        database.session.add(entry)
        database.session.flush()
        return entry

    original = gl_entry(
        posting_date=date(2026, 10, 5),
        debit=Decimal("100"),
        credit=Decimal("0"),
        accounting_period_id="P2026-10A",
        voucher_id=f"ORIG-{suffix}",
    )
    interperiod = gl_entry(
        posting_date=date(2026, 10, 20),
        debit=Decimal("0"),
        credit=Decimal("100"),
        accounting_period_id="P2026-10B",
        is_reversal=True,
        reversal_of=original.id,
        voucher_id=f"REV-B-{suffix}",
    )
    same_original = gl_entry(
        posting_date=date(2026, 10, 6),
        debit=Decimal("100"),
        credit=Decimal("0"),
        accounting_period_id="P2026-10A",
        voucher_id=f"ORIG2-{suffix}",
    )
    same_period = gl_entry(
        posting_date=date(2026, 10, 7),
        debit=Decimal("0"),
        credit=Decimal("100"),
        accounting_period_id="P2026-10A",
        is_reversal=True,
        reversal_of=same_original.id,
        voucher_id=f"REV-A-{suffix}",
    )
    database.session.commit()
    return transaction.id, interperiod.id, same_period.id, original.id


def test_candidatos_incluyen_reversa_interperiodo_y_excluyen_la_del_mismo_periodo(entorno_contable_aislado):
    """La reversa vigente de otro período es candidata; la anulación técnica no."""
    app = entorno_contable_aislado.app
    with app.app_context():
        transaction_id, interperiod_id, same_period_id, original_id = _escenario()

        candidates = find_bank_reconciliation_candidates(transaction_id, days_tolerance=0, amount_tolerance=Decimal("0"))
        _validate_gl_entry_eligibility(database.session.get(GLEntry, interperiod_id))
        with pytest.raises(BankReconciliationError):
            _validate_gl_entry_eligibility(database.session.get(GLEntry, same_period_id))

    gl_candidates = {candidate.reference_id for candidate in candidates if candidate.reference_type == "gl_entry"}
    assert interperiod_id in gl_candidates
    assert same_period_id not in gl_candidates
    assert original_id not in gl_candidates
