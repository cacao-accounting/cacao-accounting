# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#761: la guía de reversión usa períodos contables reales."""

from __future__ import annotations

import json
import subprocess
from datetime import date

from cacao_accounting.contabilidad.journal_service import create_journal_draft, submit_journal
from cacao_accounting.database import AccountingPeriod, User, database


def _rendered_guidance(page: str) -> tuple[str, str]:
    """Run the rendered reversal guidance and return its same/other-period messages."""
    node_script = r"""
const vm = require('node:vm');
let inputHandler;
const input = {
  value: '2026-05-10',
  addEventListener: (event, handler) => {
    if (event === 'input') inputHandler = handler;
  },
};
const guidance = { textContent: '' };
const document = {
  querySelectorAll: () => [],
  getElementById: (id) => id === 'reversal_date' ? input : id === 'reversal-period-guidance' ? guidance : null,
};
const html = require('node:fs').readFileSync(0, 'utf8');
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)]
  .map((match) => match[1])
  .find((candidate) => candidate.includes("reversal_date"));
if (!script) throw new Error('Rendered reversal guidance script is missing');
vm.runInNewContext(script, { document });
const samePeriod = guidance.textContent;
input.value = '2026-05-20';
inputHandler();
process.stdout.write(JSON.stringify({ samePeriod, otherPeriod: guidance.textContent }));
"""
    result = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, input=page, check=False)
    assert result.returncode == 0, result.stderr
    messages = json.loads(result.stdout)
    return messages["samePeriod"], messages["otherPeriod"]


def test_guia_de_reversion_distingue_periodos_personalizados_en_el_mismo_mes(entorno_contable_aislado):
    """Un corte fiscal dentro del mes se representa como dos períodos distintos en la vista."""
    app = entorno_contable_aislado.app
    with app.app_context():
        original_period = database.session.execute(
            database.select(AccountingPeriod).where(
                AccountingPeriod.entity == "cacao",
                AccountingPeriod.start <= date(2026, 5, 10),
                AccountingPeriod.end >= date(2026, 5, 10),
            )
        ).scalar_one()
        original_period.end = date(2026, 5, 15)
        next_period = AccountingPeriod(
            entity="cacao",
            fiscal_year_id=original_period.fiscal_year_id,
            name="Mayo 16-31 2026",
            status="open",
            enabled=True,
            is_closed=False,
            start=date(2026, 5, 16),
            end=date(2026, 5, 31),
        )
        database.session.add(next_period)
        database.session.flush()
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        actor_id = str(actor.id)
        auth_version = actor.auth_version
        journal = create_journal_draft(
            {
                "company": "cacao",
                "posting_date": "2026-05-10",
                "reference": "REVERSAL-PERIOD-GUIDANCE",
                "transaction_currency": "NIO",
                "base_currency": "NIO",
                "exchange_rate": "1",
                "lines": [
                    {"order": 1, "account": "1101", "debit": "100", "credit": ""},
                    {"order": 2, "account": "4101", "debit": "", "credit": "100"},
                ],
            },
            user_id=actor_id,
            assign_identifier=False,
        )
        submit_journal(journal.id, user_id=actor_id)
        journal_id = str(journal.id)

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = actor_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    response = client.get(f"/accounting/journal/{journal_id}")

    assert response.status_code == 200
    same_period, other_period = _rendered_guidance(response.get_data(as_text=True))
    assert "mismo período" in same_period
    assert "período distinto" in other_period
