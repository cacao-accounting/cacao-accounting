# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1933: invalid journal line order is rejected by the document workflow."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import ComprobanteContable, User, database


@pytest.mark.parametrize("invalid_order", ["not-an-integer", True, False, 1.9, 2.0, [], {}])
def test_journal_endpoint_rejects_noninteger_order_and_accepts_html_integer(entorno_contable_aislado, invalid_order):
    """Invalid JSON values fail without persistence; an HTML integer string works."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True

    reference = f"ORDER-VALIDATION-{uuid4().hex[:10]}"
    payload = {
        "company": "cacao",
        "posting_date": "2026-05-15",
        "books": ["DEFAULT_BOOK"],
        "reference": reference,
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "exchange_rate": "1",
        "lines": [
            {"order": invalid_order, "account": "1101", "debit": "100", "credit": ""},
            {"order": 2, "account": "4101", "debit": "", "credit": "100"},
        ],
    }

    invalid_response = client.post("/accounting/journal/new", data={"journal_payload": json.dumps(payload)})

    assert invalid_response.status_code == 200
    assert "orden" in invalid_response.get_data(as_text=True).lower()
    with app.app_context():
        journal = database.session.execute(
            select(ComprobanteContable).where(ComprobanteContable.reference == reference)
        ).scalar_one_or_none()
        assert journal is None

    payload["lines"][0]["order"] = "1"
    valid_response = client.post("/accounting/journal/new", data={"journal_payload": json.dumps(payload)})

    assert valid_response.status_code == 302
    with app.app_context():
        journal = database.session.execute(
            select(ComprobanteContable).where(ComprobanteContable.reference == reference)
        ).scalar_one()
        assert journal.status == "draft"
