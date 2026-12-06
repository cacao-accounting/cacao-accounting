# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1859: translations remain valid in JavaScript embedded in HTML."""

from __future__ import annotations

import os
from datetime import date
from html.parser import HTMLParser
import json
import re
from uuid import uuid4

import pytest

from cacao_accounting.database import BalanceConfirmation, Party, database

TRADUCCION = 'O\'Brien "confirmación"'
DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


class _EventAttributes(HTMLParser):
    """Collect observable event and placeholder attributes from rendered HTML."""

    def __init__(self):
        super().__init__()
        self.event_handlers: dict[str, list[str]] = {"onsubmit": [], "onclick": []}
        self.placeholders: list[str] = []

    def handle_starttag(self, tag, attrs):
        del tag
        for name, value in attrs:
            if value is None:
                continue
            if name in self.event_handlers:
                self.event_handlers[name].append(value)
            elif name == ":placeholder":
                self.placeholders.append(value)


def _parse_json_argument(handler: str, function_name: str) -> str:
    """Read a serialized JS string argument from an event handler."""
    match = re.search(rf"{function_name}\((\"(?:\\.|[^\"\\])*\")\)", handler)
    assert match is not None, handler
    return json.loads(match.group(1))


def _translate(_message: str) -> str:
    """Supply a translation containing both quote types to the real templates."""
    return TRADUCCION


def test_workflow_button_serializes_translated_prompt_and_confirmation(app):
    """The real workflow macro keeps apostrophes inside valid JS strings."""
    template = app.jinja_env.from_string(
        '{% from "macros.html" import workflow_buttons with context %}'
        '{{ workflow_buttons(1, "/submit", "/cancel", "Submit", "Cancel") }}'
    )
    markup = template.render(_=_translate, csrf_token=lambda: "csrf")
    parsed = _EventAttributes()
    parsed.feed(markup)

    assert _parse_json_argument(parsed.event_handlers["onsubmit"][0], "prompt") == TRADUCCION
    assert _parse_json_argument(parsed.event_handlers["onclick"][0], "confirm") == TRADUCCION


def test_transaction_grid_keeps_translated_placeholders_as_strings(app):
    """The real transaction grid serializes translated Alpine placeholders."""
    template = app.jinja_env.from_string(
        '{% from "transaction_form_macros.html" import transaction_grid with context %}' + "{{ transaction_grid() }}"
    )
    markup = template.render(_=_translate)
    parsed = _EventAttributes()
    parsed.feed(markup)
    serialized_placeholders = [value for value in parsed.placeholders if value.startswith('"')]

    assert len(serialized_placeholders) == 2
    assert [json.loads(value) for value in serialized_placeholders] == [TRADUCCION, TRADUCCION]


@pytest.mark.skipif(DESKTOP, reason="Las confirmaciones de saldos están deshabilitadas en modo Desktop.")
def test_balance_confirmation_detail_preserves_translated_confirm_text(
    app, entorno_contable, authenticated_client, monkeypatch
):
    """The rendered detail page keeps translations intact in its confirm handlers."""
    del entorno_contable
    monkeypatch.setitem(app.jinja_env.globals, "_", _translate)
    suffix = uuid4().hex[:8]
    confirmation_id = None

    try:
        with app.app_context():
            party = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
            confirmation = BalanceConfirmation(
                company="cacao",
                document_no=f"BC-I18N-{suffix}",
                party_type="customer",
                party_id=party.id,
                cutoff_date=date(2026, 5, 15),
                status="sent",
            )
            database.session.add(confirmation)
            database.session.commit()
            confirmation_id = confirmation.id

        response = authenticated_client("admin").get(f"/accounting/balance-confirmations/{confirmation_id}")

        assert response.status_code == 200
        parsed = _EventAttributes()
        parsed.feed(response.get_data(as_text=True))
        assert len(parsed.event_handlers["onsubmit"]) == 2
        assert all(_parse_json_argument(handler, "confirm") == TRADUCCION for handler in parsed.event_handlers["onsubmit"])
    finally:
        if confirmation_id:
            with app.app_context():
                database.session.execute(database.delete(BalanceConfirmation).where(BalanceConfirmation.id == confirmation_id))
                database.session.commit()
