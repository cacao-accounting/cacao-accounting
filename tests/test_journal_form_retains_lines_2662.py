# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2662: un rechazo de validación conserva las líneas digitadas del comprobante."""

from __future__ import annotations

import json
import re

from sqlalchemy import select

from cacao_accounting.database import User, database


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _initial_journal(html: str) -> dict[str, object]:
    """Extrae el estado inicial que consume el formulario Alpine."""
    match = re.search(r"journalEntryForm\((\{.*?\})\)'", html, re.S)
    assert match is not None
    return json.loads(match.group(1))["initialJournal"]


def test_rechazo_conserva_lineas_y_montos(entorno_contable_aislado):
    """La línea incompleta se rechaza, pero las demás siguen en el formulario."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())

    payload = {
        "company": "cacao",
        "posting_date": "2026-05-15",
        "books": [],
        "naming_series_id": "",
        "reference": "RETOMA-2662",
        "memo": "Comprobante con error",
        "transaction_currency": "NIO",
        "is_closing": False,
        "lines": [
            {"order": 1, "account": "1101", "debit": "2000", "credit": "", "currency": "NIO"},
            {"order": 2, "account": "", "debit": "", "credit": "2000", "currency": "NIO"},
        ],
    }

    response = _authenticated_client(app, admin_id).post(
        "/accounting/journal/new",
        data={"journal_payload": json.dumps(payload)},
    )

    assert response.status_code == 200
    state = _initial_journal(response.get_data(as_text=True))
    assert state["reference"] == "RETOMA-2662"
    assert state["company"] == "cacao"
    assert [line["account"] for line in state["lines"]] == ["1101", ""]
    assert [line["debit"] for line in state["lines"]] == ["2000", ""]
    assert [line["credit"] for line in state["lines"]] == ["", "2000"]
