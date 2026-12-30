# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Currency completeness helpers for read-only report responses."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any


def has_unresolved_currency(totals: Mapping[str, Any]) -> bool:
    """Return whether report totals contain nonzero amounts without a currency."""
    return _contains_unresolved_currency(totals)


def currency_fields_resolved(items: Sequence[Mapping[str, Any]], amount_currency_pairs: Sequence[tuple[str, str]]) -> bool:
    """Return whether each nonzero amount in the rows has a currency field."""
    for item in items:
        for amount_field, currency_field in amount_currency_pairs:
            if _has_amount(item.get(amount_field)) and not item.get(currency_field):
                return False
    return True


def currency_completeness(
    items: Sequence[Mapping[str, Any]],
    amount_currency_pairs: Sequence[tuple[str, str]],
    *,
    truncated: bool = False,
) -> dict[str, bool]:
    """Describe whether a monetary page has resolved currencies and full coverage."""
    currency_resolved = currency_fields_resolved(items, amount_currency_pairs)
    return {
        "truncated": truncated,
        "currency_resolved": currency_resolved,
        "complete": not truncated and currency_resolved,
    }


def _has_amount(value: Any) -> bool:
    """Check nested unresolved totals without treating zero as missing evidence."""
    if isinstance(value, Mapping):
        return any(_has_amount(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_amount(item) for item in value)
    if value is None:
        return False
    try:
        return Decimal(str(value)) != 0
    except (InvalidOperation, TypeError, ValueError):
        return bool(value)


def _contains_unresolved_currency(value: Any) -> bool:
    """Find unresolved monetary subtotals even when a report nests them by field."""
    if isinstance(value, Mapping):
        for key, nested in value.items():
            if isinstance(key, str) and (key == "unresolved_currency" or key.endswith("_unresolved_currency")):
                if _has_amount(nested):
                    return True
            if _contains_unresolved_currency(nested):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_contains_unresolved_currency(item) for item in value)
    return False
