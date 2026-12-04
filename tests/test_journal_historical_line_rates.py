# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William Jos\u00e9 Moreno Reyes

"""Manual journal balance validation uses historical line exchange rates."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.journal_service import (
    JournalValidationError,
    create_journal_draft,
    submit_journal,
)
from cacao_accounting.database import (
    ComprobanteContable,
    ComprobanteContableDetalle,
    Currency,
    ExchangeRate,
    GLEntry,
    User,
    database,
)


def _payload(credit_currency: str = "NIO") -> dict[str, object]:
    """Build a mixed-currency journal dated after the seeded historical rate."""
    return {
        "company": "cacao",
        "posting_date": "2026-05-15",
        "books": ["DEFAULT_BOOK"],
        "reference": f"HISTORICAL-LINE-RATE-{uuid4().hex[:8]}",
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "lines": [
            {"order": 1, "account": "1101", "debit": "100", "credit": "", "currency": "USD"},
            {"order": 2, "account": "4101", "debit": "", "credit": "3650", "currency": credit_currency},
        ],
    }


def _admin_id() -> str:
    """Return the seeded administrator identity."""
    return str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())


def test_manual_journal_balances_with_historical_rate_for_line(app, entorno_contable):
    """A missing line rate is resolved from the historical exchange-rate table."""
    del entorno_contable
    with app.app_context():
        # Una tasa posterior distinta demuestra que no se usa la más reciente
        # sin respetar la fecha del comprobante.
        database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("40"), date=date(2026, 5, 20)))
        database.session.flush()
        historical_rate = (
            database.session.execute(
                select(ExchangeRate)
                .where(
                    ExchangeRate.origin == "USD",
                    ExchangeRate.destination == "NIO",
                    ExchangeRate.date <= date(2026, 5, 15),
                )
                .order_by(ExchangeRate.date.desc())
            )
            .scalars()
            .first()
        )
        assert historical_rate is not None
        assert historical_rate.rate == Decimal("36.50")
        actor_id = _admin_id()
        journal = create_journal_draft(_payload(), user_id=actor_id, assign_identifier=False)
        assert journal.status == "draft"

        submit_journal(journal.id, user_id=actor_id)
        entries = database.session.execute(select(GLEntry).where(GLEntry.voucher_id == journal.id)).scalars().all()

        entries_by_account = {entry.account_code: entry for entry in entries}
        assert set(entries_by_account) == {"1101", "4101"}

        debit = entries_by_account["1101"]
        assert debit.debit == Decimal("3650")
        assert debit.credit == Decimal("0")
        assert debit.debit_in_account_currency == Decimal("100")
        assert debit.account_currency == "USD"
        assert debit.company_currency == "NIO"
        assert debit.exchange_rate == Decimal("36.5")

        credit = entries_by_account["4101"]
        assert credit.debit == Decimal("0")
        assert credit.credit == Decimal("3650")
        assert credit.credit_in_account_currency == Decimal("3650")
        assert credit.account_currency == "NIO"
        assert credit.company_currency == "NIO"


def test_manual_journal_rejects_missing_historical_conversion(app, entorno_contable):
    """An unavailable conversion blocks the draft instead of assuming rate one."""
    del entorno_contable
    with app.app_context():
        database.session.add(Currency(code="EUT", name="Test euro", decimals=2, active=True))
        database.session.flush()
        payload = _payload("EUT")
        payload["reference"] = "MISSING-HISTORICAL-RATE"
        persisted_before = {
            ComprobanteContable: set(database.session.execute(select(ComprobanteContable.id)).scalars()),
            ComprobanteContableDetalle: set(database.session.execute(select(ComprobanteContableDetalle.id)).scalars()),
            GLEntry: set(database.session.execute(select(GLEntry.id)).scalars()),
        }
        try:
            with pytest.raises(JournalValidationError, match="tipo de cambio registrado"):
                create_journal_draft(payload, user_id=_admin_id(), assign_identifier=False)
            assert (
                database.session.execute(
                    select(ComprobanteContable).where(ComprobanteContable.reference == payload["reference"])
                ).scalar_one_or_none()
                is None
            )
            for model, ids_before in persisted_before.items():
                ids_after = set(database.session.execute(select(model.id)).scalars())
                assert ids_after == ids_before
        finally:
            database.session.rollback()


def test_line_import_endpoint_uses_the_journal_posting_date(app, authenticated_client, entorno_contable):
    """The public API validation resolves line rates with the draft date too."""
    del entorno_contable
    with app.app_context():
        database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("40"), date=date(2026, 5, 20)))
        database.session.commit()

    respuesta = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "journal_entry",
            "context": {
                "company_id": "cacao",
                "posting_date": "2026-05-15",
                "books": ["DEFAULT_BOOK"],
                "transaction_currency": "NIO",
                "exchange_rate": "",
                "existing_lines": [],
            },
            "rows": [
                {"account": "1101", "debit": "100", "credit": "", "currency": "USD"},
                {"account": "4101", "debit": "", "credit": "3650", "currency": "NIO"},
            ],
        },
    )

    assert respuesta.status_code == 200
    result = respuesta.get_json()
    assert result["valid"] is True, result["errors"]
    assert result["errors"] == []
    assert len(result["rows"]) == 2
