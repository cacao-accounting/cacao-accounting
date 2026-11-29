# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Una plantilla explícita de cheque debe respetar su cuenta bancaria (#1342)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting.database import Bank, BankAccount, database
from cacao_accounting.printing.exceptions import PrintTemplateNotFoundError
from cacao_accounting.printing.models import PrintTemplate
from cacao_accounting.printing.service import PrintService


def _bank_account(suffix: str) -> BankAccount:
    """Create a real bank account for the fixture company."""
    bank = Bank(name=f"Bank {suffix}")
    database.session.add(bank)
    database.session.flush()
    account = BankAccount(company="cacao", bank_id=bank.id, account_name=f"Account {suffix}")
    database.session.add(account)
    database.session.flush()
    return account


def _check_template(account_id: str | None) -> PrintTemplate:
    """Create a published check template scoped to an account or company."""
    suffix = uuid4().hex[:10]
    return PrintTemplate(
        company_code="cacao",
        bank_account_id=account_id,
        document_type="check",
        code=f"check-scope-{suffix}",
        name="Check format",
        template_body="<p>Check</p>",
        status="published",
        is_default=False,
    )


def test_explicit_check_template_rejects_another_bank_account(app):
    """An account-specific check format cannot be selected for a different account."""
    with app.app_context():
        account_a = _bank_account("A")
        account_b = _bank_account("B")
        template = _check_template(str(account_a.id))
        database.session.add(template)
        database.session.commit()

        with pytest.raises(PrintTemplateNotFoundError):
            PrintService().resolve_template("check", "cacao", template.id, bank_account_id=str(account_b.id))


def test_explicit_check_template_allows_its_account_and_generic_template(app):
    """The selected account format and a generic company format remain selectable."""
    with app.app_context():
        account = _bank_account("MATCH")
        specific_template = _check_template(str(account.id))
        generic_template = _check_template(None)
        database.session.add_all([specific_template, generic_template])
        database.session.commit()

        service = PrintService()
        resolved_specific = service.resolve_template("check", "cacao", specific_template.id, bank_account_id=str(account.id))
        resolved_generic = service.resolve_template("check", "cacao", generic_template.id, bank_account_id=str(account.id))

        assert resolved_specific.id == specific_template.id
        assert resolved_generic.id == generic_template.id
