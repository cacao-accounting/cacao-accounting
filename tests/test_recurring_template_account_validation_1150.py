# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1150: recurring journal lines need an account before persistence or use."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

from cacao_accounting.contabilidad.recurring_journal_service import (
    RecurringJournalError,
    apply_recurring_template,
    approve_recurring_template,
    create_recurring_template,
)
from cacao_accounting.database import (
    Accounts,
    RecurringJournalApplication,
    RecurringJournalItem,
    RecurringJournalTemplate,
    User,
    database,
)


def _template_header(code: str) -> dict:
    """Return the minimum valid monthly template header."""
    return {
        "code": code,
        "name": "Plantilla de regresión",
        "company": "cacao",
        "books": ["DEFAULT_BOOK"],
        "start_date": date(2026, 1, 1),
        "end_date": date(2026, 12, 31),
        "frequency": "monthly",
    }


def _template_lines(account_code: str) -> list[dict]:
    """Return a balanced pair of recurring lines using the supplied account."""
    other_account = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
    return [
        {"account_code": account_code, "debit": 50, "credit": 0},
        {"account_code": str(other_account.code), "debit": 0, "credit": 50},
    ]


def _create_valid_template(code: str, user_id: str) -> RecurringJournalTemplate:
    """Create a committed valid template for approval and application checks."""
    account = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
    return create_recurring_template(
        _template_header(code),
        _template_lines(str(account.code)),
        user_id,
    )


@pytest.mark.parametrize("account_code", [None, "", "   "])
def test_create_rejects_missing_line_account_before_persisting(entorno_contable_aislado, account_code):
    """A missing account is rejected before a template header is flushed or committed."""
    with entorno_contable_aislado.app.app_context():
        code = f"AC{uuid4().hex[:8].upper()}"
        user_id = str(database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one())
        lines = _template_lines(
            str(database.session.execute(database.select(Accounts.code).filter_by(entity="cacao", code="1101")).scalar_one())
        )
        lines[0]["account_code"] = account_code

        with pytest.raises(RecurringJournalError, match="cuenta contable"):
            create_recurring_template(_template_header(code), lines, user_id)

        assert database.session.is_active
        assert (
            database.session.execute(database.select(RecurringJournalTemplate).filter_by(code=code)).scalar_one_or_none()
            is None
        )


@pytest.mark.parametrize("action", ["approve", "apply"])
def test_legacy_template_without_line_account_cannot_advance(entorno_contable_aislado, action):
    """Persisted blank account codes block approval and application before state or evidence changes."""
    with entorno_contable_aislado.app.app_context():
        suffix = uuid4().hex[:8].upper()
        code = f"LG{suffix}"
        user_id = str(database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one())
        template = _create_valid_template(code, user_id)
        if action == "apply":
            approve_recurring_template(template.id, user_id)

        first_line = (
            database.session.execute(database.select(RecurringJournalItem).filter_by(template_id=template.id))
            .scalars()
            .first()
        )
        assert first_line is not None
        first_line.account_code = ""
        database.session.commit()

        with pytest.raises(RecurringJournalError, match="cuenta contable"):
            if action == "approve":
                approve_recurring_template(template.id, user_id)
            else:
                apply_recurring_template(
                    template.id,
                    "FY2026",
                    "Mayo 2026",
                    date(2026, 5, 31),
                    user_id,
                    company="cacao",
                )

        database.session.refresh(template)
        assert template.status == ("approved" if action == "apply" else "draft")
        assert (
            database.session.execute(
                database.select(RecurringJournalApplication).filter_by(template_id=template.id)
            ).scalar_one_or_none()
            is None
        )
