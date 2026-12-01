# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Validation shared by configuration and posting of party control accounts."""

from __future__ import annotations

from cacao_accounting.database import Accounts, database
from cacao_accounting.i18n import _


def validate_party_control_account(company: str, account_id: str | None, expected_type: str) -> Accounts | None:
    """Require a configured AR/AP account to be a usable leaf of the company."""
    if not account_id:
        return None

    account = database.session.get(Accounts, account_id)
    if account is None or account.entity != company:
        raise ValueError(_("La cuenta seleccionada no pertenece a la compañía."))
    if not account.active or not account.enabled or account.group:
        raise ValueError(_("La cuenta contable debe estar activa, habilitada y ser una cuenta hoja."))

    actual_type = (account.account_type or "").strip().lower()
    normalized_expected_type = expected_type.strip().lower()
    if actual_type != normalized_expected_type:
        raise ValueError(
            _("La cuenta %(account)s debe ser de tipo %(type)s.") % {"account": account.code, "type": normalized_expected_type}
        )
    return account
