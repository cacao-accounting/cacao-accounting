# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Los montos aplicados del pago se confirman y sobreviven a la selección de banco.

La hidratación entrega las referencias con ``allocated_amount`` pero el resumen
suma ``payment_amount``. Al cargar el formulario y al seleccionar la cuenta
bancaria se deben confirmar los montos; un cambio de moneda no puede
desaplicarlos ni perder la asignación.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

TEMPLATE = Path("cacao_accounting/bancos/templates/bancos/pago_nuevo.html")
DECIMAL_JS = Path("cacao_accounting/static/js/decimal.js")


def _run_node(script: str) -> str:
    """Ejecuta JavaScript real y conserva el error detallado si falla."""
    result = subprocess.run(
        ["node", "-e", script, str(TEMPLATE.resolve()), str(DECIMAL_JS.resolve())],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _form_script(body: str) -> str:
    """Extrae ``paymentEntryForm`` de la plantilla y monta el arnés de pruebas."""
    template = TEMPLATE.read_text(encoding="utf-8")
    match = re.search(r"globalThis\.paymentEntryForm = function \(config\) \{.*?\n  \};", template, re.DOTALL)
    assert match, "paymentEntryForm not found"
    source = re.sub(r"\{\{.*?\}\}", "x", match.group(0), flags=re.DOTALL)
    return (
        "globalThis.cacaoLocalIsoDate=()=> '2026-12-10';"
        "globalThis.cacaoDecimal=require(process.argv[2]);"
        "function cloneModalLine(line){return line ? {...line} : null;}"
        "global.document={addEventListener:()=>{},querySelector:()=>null};" + source + body
    )


def test_init_confirms_preloaded_allocations() -> None:
    """Al cargar, la asignación hidratada cuenta como aplicada sin abrir el modal."""
    output = _run_node(_form_script("""
const form = globalThis.paymentEntryForm({initial: {
  company: 'cacao', currency: 'NIO', posting_date: '2026-12-10', paid_amount: '7740',
  lines: [{reference_id: 'INV-1', flow_source_type: 'purchase_invoice', currency: 'NIO',
    allocated_amount: '7740', outstanding_amount: '7740', discount_amount: '0',
    gain_loss_amount: '0', payment_exchange_rate: '1'}]
}});
form.$watch = () => {};
form.fetchTaxPreview = () => {};
form.init();
process.stdout.write(JSON.stringify({applied: form.totalApplied(), unallocated: form.unallocatedAmount()}));
"""))
    assert json.loads(output) == {"applied": "7740", "unallocated": "0"}


def test_selecting_bank_confirms_applied_amounts() -> None:
    """Seleccionar el banco recalcula el equivalente bancario de cada referencia."""
    output = _run_node(_form_script("""
const form = globalThis.paymentEntryForm({initial: {
  company: 'cacao', currency: 'NIO', posting_date: '2026-12-10', paid_amount: '7740',
  lines: [{reference_id: 'INV-1', flow_source_type: 'purchase_invoice', currency: 'NIO',
    allocated_amount: '7740', outstanding_amount: '7740', discount_amount: '0',
    gain_loss_amount: '0', payment_exchange_rate: '1'}]
}});
form.fetchTaxPreview = () => {};
form.applyBankAccount({value: 'BA-1', currency: 'NIO'});
process.stdout.write(JSON.stringify({applied: form.totalApplied()}));
"""))
    assert json.loads(output) == {"applied": "7740"}


def test_currency_change_keeps_allocation_and_requests_rate_refresh() -> None:
    """Cambiar la moneda conserva lo asignado y refresca la tasa, no la pone a cero."""
    output = _run_node(_form_script("""
const watchers = {};
const form = globalThis.paymentEntryForm({initial: {
  company: 'cacao', party_id: 'PRV-1', party_type: 'supplier', currency: 'NIO',
  posting_date: '2026-12-10', paid_amount: '7740',
  lines: [{reference_id: 'INV-1', flow_source_type: 'purchase_invoice', currency: 'NIO',
    allocated_amount: '7740', outstanding_amount: '7740', discount_amount: '0',
    gain_loss_amount: '0', payment_exchange_rate: '1'}]
}});
let refreshedWith = null;
form.$watch = (expression, callback) => { watchers[expression] = callback; };
form.fetchTaxPreview = () => {};
form.fetchPendingReferences = (options) => { refreshedWith = options; return Promise.resolve(); };
form.init();
form.header.currency = 'USD';
watchers['header.currency']('USD', 'NIO');
process.stdout.write(JSON.stringify({
  allocated: form.lines[0].allocated_amount,
  refreshed: refreshedWith && refreshedWith.updateExisting === true,
}));
"""))
    assert json.loads(output) == {"allocated": "7740", "refreshed": True}


def test_reference_refresh_updates_rates_without_duplicating_lines() -> None:
    """El refresco de tasas actualiza las líneas existentes y no agrega duplicados."""
    output = _run_node(_form_script("""
globalThis.fetch = async () => ({ok: true, json: async () => ({items: [
  {flow_source_type: 'purchase_invoice', reference_id: 'INV-1', pending_amount: '7740',
   payment_exchange_rate: '0.5', currency: 'NIO', document_no: 'PI-1'},
  {flow_source_type: 'purchase_invoice', reference_id: 'INV-2', pending_amount: '100',
   payment_exchange_rate: '0.5', currency: 'NIO', document_no: 'PI-2'}
]})});
const form = globalThis.paymentEntryForm({initial: {
  company: 'cacao', party_id: 'PRV-1', party_type: 'supplier', currency: 'NIO',
  posting_date: '2026-12-10', paid_amount: '7740',
  lines: [{reference_id: 'INV-1', flow_source_type: 'purchase_invoice', currency: 'NIO',
    allocated_amount: '7740', outstanding_amount: '7740', discount_amount: '0',
    gain_loss_amount: '0', payment_exchange_rate: '1'}]
}});
form.fetchTaxPreview = () => {};
form.fetchPendingReferences({updateExisting: true}).then(() => {
  process.stdout.write(JSON.stringify({
    count: form.lines.length,
    allocated: form.lines[0].allocated_amount,
    rate: form.lines[0].payment_exchange_rate,
    payment: form.lines[0].payment_amount,
  }));
});
"""))
    assert json.loads(output) == {"count": 1, "allocated": "7740", "rate": "0.5", "payment": "3870"}
