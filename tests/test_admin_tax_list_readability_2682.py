# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2682: tax list renders a readable percentage and account label."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import Accounts, Tax, database


def test_tax_list_formats_percentage_and_resolves_account_name(app, authenticated_client):
    """Show the configured rate and account identity without exposing the account ULID."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        account = Accounts(
            entity="cacao",
            code=f"21.05.{suffix}",
            name=f"Impuesto por Pagar {suffix}",
            classification="liability",
            account_type="tax",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
        tax = Tax(
            name=f"IVA Venta 15% {suffix}",
            rate=Decimal("15.000000000"),
            tax_type="percentage",
            applies_to="sales",
            account_id=account.id,
            is_active=True,
        )
        database.session.add(tax)
        database.session.commit()
        tax_id = tax.id
        account_id = account.id
        tax_name = tax.name
        account_label = f"{account.code} - {account.name}"

    response = authenticated_client("admin").get("/settings/taxes")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    table = body.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    assert tax_name in table
    assert "15.00%" in table
    assert account_label in table
    assert account_id not in table
    assert tax_id not in table
