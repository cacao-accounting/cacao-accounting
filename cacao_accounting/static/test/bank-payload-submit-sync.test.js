// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose MORENO Reyes

'use strict';

const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const TEMPLATES = path.join(__dirname, '..', '..', 'bancos', 'templates', 'bancos');

function loadFactory(templateName, marker) {
  const source = fs.readFileSync(path.join(TEMPLATES, templateName), 'utf8');
  const scripts = source.match(/<script>([\s\S]*?)<\/script>/g) || [];
  const script = scripts.find((block) => block.includes(marker));
  assert.ok(script, `No se encontró ${marker} en ${templateName}`);
  const executable = script.replace(/<script>|<\/script>/g, '').replace(/\{\{[\s\S]*?\}\}/g, '');
  globalThis.cacaoLocalIsoDate = () => '2026-05-15';
  // eslint-disable-next-line no-eval
  (0, eval)(executable);
  return globalThis[marker];
}

function fakeForm() {
  const payloadInput = { value: '' };
  return {
    payloadInput,
    form: {
      querySelector(selector) {
        return selector === 'input[name="payment_payload"]' ? payloadInput : null;
      },
    },
  };
}

describe('bank payment payload submit sync', function () {
  afterEach(function () {
    delete globalThis.bankNoteForm;
    delete globalThis.bankTransferForm;
    delete globalThis.cacaoLocalIsoDate;
  });

  it('sincroniza el payload oculto de la nota dentro del evento submit', function () {
    const factory = loadFactory('nota_nueva.html', 'bankNoteForm');
    const component = factory({ paymentType: 'debit_note' });
    const { form, payloadInput } = fakeForm();
    component.header.company = 'cacao';
    component.header.bank_account_id = 'BANK-1';
    component.header.posting_date = '2026-05-15';
    component.header.paid_amount = 25;
    component.header.currency = 'NIO';

    component.prepareSubmit({ preventDefault() {}, target: form });

    assert.ok(payloadInput.value);
    const submitted = JSON.parse(payloadInput.value);
    assert.strictEqual(submitted.posting_date, '2026-05-15');
    assert.strictEqual(submitted.paid_amount, 25);
  });

  it('sincroniza el payload oculto de la transferencia dentro del evento submit', function () {
    const factory = loadFactory('transferencia_nueva.html', 'bankTransferForm');
    const component = factory({ paymentType: 'internal_transfer' });
    const { form, payloadInput } = fakeForm();
    component.header.company = 'cacao';
    component.header.bank_account_id = 'BANK-1';
    component.header.target_bank_account_id = 'BANK-2';
    component.header.posting_date = '2026-05-15';
    component.header.paid_amount = 125;
    component.header.currency = 'NIO';

    component.prepareSubmit({ preventDefault() {}, target: form });

    assert.ok(payloadInput.value);
    const submitted = JSON.parse(payloadInput.value);
    assert.strictEqual(submitted.posting_date, '2026-05-15');
    assert.strictEqual(submitted.paid_amount, 125);
    assert.strictEqual(submitted.target_bank_account_id, 'BANK-2');
  });
});
