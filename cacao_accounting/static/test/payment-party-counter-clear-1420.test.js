// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

'use strict';

const assert = require('assert');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const TEMPLATE = path.join(__dirname, '..', '..', 'bancos', 'templates', 'bancos', 'pago_nuevo.html');

function loadSmartSelectConfigs(header) {
  const source = fs.readFileSync(TEMPLATE, 'utf8');
  const expressions = [...source.matchAll(/x-data='(smartSelect\(\{[\s\S]*?\}\))'/g)]
    .map((match) => match[1])
    .filter((expression) => /name:\s*"(party_id|external_counter_id)"/.test(expression));
  const configs = [];
  globalThis.header = header;
  globalThis.smartSelect = (config) => {
    configs.push(config);
    return config;
  };
  for (const expression of expressions) {
    const sanitized = expression.replace(/"\{\{[\s\S]*?\}\}"/g, '""')
      .replace(/\{\{[\s\S]*?\}\}/g, '""').replace(/\{%[\s\S]*?%\}/g, '');
    // eslint-disable-next-line no-eval
    (0, eval)(sanitized);
  }
  return configs;
}

function loadPaymentEntryForm() {
  const source = fs.readFileSync(TEMPLATE, 'utf8');
  const script = source.replace(/^[\s\S]*?<script>/, '').replace(/<\/script>[\s\S]*$/, '');
  const dom = new JSDOM('<!doctype html><html><body></body></html>');
  globalThis.document = dom.window.document;
  globalThis.bootstrap = { Modal: { getOrCreateInstance: () => ({ show() {}, hide() {} }) } };
  globalThis.cacaoLocalIsoDate = () => '2026-05-15';
  // eslint-disable-next-line no-eval
  (0, eval)(script);
  return globalThis.paymentEntryForm;
}

describe('payment party and counter clear (#1420)', function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.bootstrap;
    delete globalThis.header;
    delete globalThis.paymentEntryForm;
    delete globalThis.smartSelect;
  });

  it('clears party and external counter from the template callbacks', function () {
    const header = {
      party_id: 'SUP-A',
      party_name: 'Proveedor A',
      external_counter_id: 'CHK-1',
      external_number: '0001',
    };
    const configs = loadSmartSelectConfigs(header);
    const party = configs.find((config) => config.name === 'party_id');
    const counter = configs.find((config) => config.name === 'external_counter_id');

    assert.ok(party, 'el template debe declarar el smartSelect de tercero');
    assert.ok(counter, 'el template debe declarar el smartSelect de contador externo');
    assert.strictEqual(counter.preserveSelectionOnFilterChange, true);
    party.onClear();
    counter.onClear();

    assert.strictEqual(header.party_id, '');
    assert.strictEqual(header.party_name, '');
    assert.strictEqual(header.external_counter_id, '');
    assert.strictEqual(header.external_number, '');
  });

  it('does not resend cleared party or counter in the payment payload', function () {
    const create = loadPaymentEntryForm();
    const component = create({ initial: { payment_type: 'pay', party_type: 'supplier', company: 'cacao' } });
    component.header.company = 'cacao';
    component.header.currency = 'NIO';
    component.header.bank_account_id = 'BANK-1';
    component.header.party_id = '';
    component.header.party_name = '';
    component.header.external_counter_id = '';
    component.header.external_number = '';

    let prevented = false;
    component.prepareSubmit({ preventDefault: () => (prevented = true) });

    assert.strictEqual(prevented, false);
    const payload = JSON.parse(component.payload);
    assert.strictEqual(payload.party_id, '');
    assert.strictEqual(payload.external_counter_id, '');
  });
});
