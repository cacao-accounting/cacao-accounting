# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""The manual journal form hydrates its active company into the selector."""

from __future__ import annotations


def test_new_journal_renders_the_active_company_in_the_hidden_selector(app, entorno_contable, authenticated_client):
    """The active company is available to dependent controls on the first render."""
    del entorno_contable
    response = authenticated_client("admin").get("/accounting/journal/new")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert '"company": "cacao"' in body
    assert '"company_label": "cacao - Cacao Accounting SA"' in body
    assert 'id="company_filter_value" value="cacao"' in body
