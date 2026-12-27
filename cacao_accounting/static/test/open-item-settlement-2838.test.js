// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William José Moreno Reyes

'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');

function component() {
  const file = path.join(__dirname, '..', '..', 'templates', 'contabilidad', 'open_item_settlement.html');
  const template = fs.readFileSync(file, 'utf8');
  const script = template.slice(template.indexOf('function openItemSettlement()'), template.indexOf('</script>'))
    .replace(/\{\{[\s\S]*?\}\}/g, '"test"');
  return new Function(`${script}; return openItemSettlement();`)();
}

test('descarta respuesta antigua después de cambiar el contexto', async () => {
  const state = component();
  const pending = [];
  globalThis.fetch = (_url, options) => new Promise(resolve => pending.push({ resolve, payload: JSON.parse(options.body) }));
  state.partyId = 'cliente-anterior';
  state.currency = 'USD';
  const first = state.loadCandidates();
  state.partyId = 'cliente-nuevo';
  state.currency = 'NIO';
  state.postingDate = '2026-05-21';
  state.clearCandidates();
  const second = state.loadCandidates();
  const row = { id: 'nueva', direction: 'debit', eligible: true, outstanding_application_amount: '10.00' };
  pending[1].resolve({ ok: true, json: async () => ({ rows: { debit: [row], credit: [] } }) });
  await second;
  pending[0].resolve({ ok: true, json: async () => ({ rows: { debit: [{ ...row, id: 'antigua' }], credit: [] } }) });
  await first;
  assert.equal(pending[0].payload.application_currency, 'USD');
  assert.equal(pending[1].payload.party_id, 'cliente-nuevo');
  assert.equal(pending[1].payload.posting_date, '2026-05-21');
  assert.deepEqual(state.rows.debit.map(item => item.id), ['nueva']);
  assert.equal(state.loaded, true);
  assert.equal(state.balanced(), false);
});

test('selección y totales se invalidan al cambiar parámetros', () => {
  const state = component();
  state.currency = 'NIO';
  const debit = { id: 'd', direction: 'debit', eligible: true, outstanding_application_amount: '100.00' };
  const credit = { id: 'c', direction: 'credit', eligible: true, outstanding_application_amount: '80.00' };
  state.loaded = true;
  state.add(debit);
  state.add(credit);
  assert.equal(state.balanced(), false);
  state.amounts.d = '80.00';
  assert.equal(state.balanced(), true);
  state.clearCandidates();
  assert.equal(state.loaded, false);
  assert.equal(state.balanced(), false);
  assert.deepEqual(state.selected, { debit: [], credit: [] });
});
