# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Shared payment external-reference contract for bank payment flows."""

from __future__ import annotations

from cacao_accounting.bancos.services import set_initial_payment_external_reference
from cacao_accounting.database import PaymentEntry
from cacao_accounting.database import PaymentExternalReference


def record_initial_payment_external_reference(
    *,
    payment: PaymentEntry,
    external_reference: str,
    actor_id: str | None,
) -> PaymentExternalReference | None:
    """Persist an initial external reference during draft payment creation.

    This is the contract entry point shared by #2573 and #2574. It delegates to
    the append-only versioned service and intentionally writes no second store.
    """
    return set_initial_payment_external_reference(payment, external_reference, actor_id)
