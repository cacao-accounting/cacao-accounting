# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""The manual journal form hydrates its active company into the selector."""

from __future__ import annotations

import json


def test_new_journal_renders_the_active_company_in_the_hidden_selector(app, entorno_contable, authenticated_client):
    """The active company is available to dependent controls on the first render."""
    del entorno_contable
    response = authenticated_client("admin").get("/accounting/journal/new")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert '"company": "cacao"' in body
    assert '"company_label": "cacao - Cacao Accounting SA"' in body
    assert 'id="company_filter_value" value="cacao"' in body


def test_rejected_journal_keeps_the_company_in_the_hidden_selector(app, entorno_contable, authenticated_client):
    """A rejected POST re-renders the submitted company so dependent controls stay usable."""
    del entorno_contable
    payload = {
        "company": "cacao",
        "posting_date": "2026-05-15",
        "books": ["DEFAULT_BOOK"],
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "exchange_rate": "1",
        "lines": [
            {"order": "no-es-entero", "account": "1101", "debit": "100", "credit": ""},
            {"order": 2, "account": "4101", "debit": "", "credit": "100"},
        ],
    }
    response = authenticated_client("admin").post(
        "/accounting/journal/new",
        data={"company": "cacao", "journal_payload": json.dumps(payload)},
    )

    assert response.status_code == 200
    assert 'id="company_filter_value" value="cacao"' in response.get_data(as_text=True)
