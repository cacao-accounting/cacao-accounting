# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1513: solo la preview fiscal vigente puede actualizar y serializarse en pagos."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


def _run_node(script: str) -> dict:
    """Ejecuta el script real del template en Node y devuelve su resultado JSON."""
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip())


def test_late_tax_preview_is_ignored_and_stale_lines_are_not_submitted():
    """Una respuesta tardía no sobrescribe la preview vigente ni llega al payload."""
    html = Path("cacao_accounting/bancos/templates/bancos/pago_nuevo.html").read_text(encoding="utf-8")
    match = re.search(r"globalThis\.paymentEntryForm = function \(config\) \{.*?\n  \};", html, re.DOTALL)
    assert match, "paymentEntryForm not found"
    source = re.sub(r"\{\{.*?\}\}", "x", match.group(0), flags=re.DOTALL)
    script = (
        "globalThis.cacaoLocalIsoDate=()=> '2026-11-01';"
        "function cloneModalLine(line){return line ? {...line} : null;}"
        "global.document={querySelector:()=>null};" + source + r"""
const sent = [];
const pending = [];
global.fetch = async (url, options) => {
  sent.push(JSON.parse(options.body).lines[0].amount);
  return await new Promise((resolve) => pending.push(resolve));
};
const answer = (amount) => ({
  ok: true,
  json: async () => ({
    summary: { withholding_total: String(amount) },
    tax_lines: [{ type: 'withholding', base_amount: '100', rate: '1', amount: String(amount) }],
  }),
});
void (async () => {
  const form = globalThis.paymentEntryForm({initial: {
    company: 'cacao', currency: 'NIO', posting_date: '2026-11-01', paid_amount: '300',
    lines: [{allocated_amount: '100', payment_amount: '100', outstanding_amount: '100', discount_amount: '0',
      gain_loss_amount: '0', payment_exchange_rate: '1', currency: 'NIO'}]
  }});
  form.header.bank_account_id = 'BA-1';
  const first = form.fetchTaxPreview();
  form.lines[0].payment_amount = '200';
  const second = form.fetchTaxPreview();
  pending[1](answer(2));
  await second;
  pending[0](answer(1));
  await first;
  const displayed = form.taxCharges.summary.withholding_total;
  const submitted = form.taxCharges.lines[0].amount;

  form.lines[0].payment_amount = '300';
  let prevented = false;
  form.prepareSubmit({preventDefault(){prevented = true;}});
  const blockedPayload = form.payload;

  const third = form.fetchTaxPreview();
  pending[2](answer(3));
  await third;
  form.prepareSubmit({preventDefault(){prevented = true;}});
  const accepted = JSON.parse(form.payload);
  console.log(JSON.stringify({sent, displayed, submitted, prevented, blockedPayload,
    finalWithholding: accepted.tax_lines[0].amount, finalSummary: accepted.tax_summary.withholding_total}));
})();
"""
    )
    result = _run_node(script)
    assert result["sent"] == ["100", "200", "300"]
    assert result["displayed"] == "2"
    assert result["submitted"] == "2"
    assert result["prevented"] is True
    assert result["blockedPayload"] == ""
    assert result["finalWithholding"] == "3"
    assert result["finalSummary"] == "3"
