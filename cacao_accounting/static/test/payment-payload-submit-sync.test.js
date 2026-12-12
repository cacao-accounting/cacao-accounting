// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose MORENO Reyes

'use strict';

const assert = require('assert');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const TEMPLATE = path.join(__dirname, '..', '..', 'bancos', 'templates', 'bancos', 'pago_nuevo.html');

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

function buildForm() {
  const form = globalThis.document.createElement('form');
  const payload = globalThis.document.createElement('input');
  payload.type = 'hidden';
  payload.name = 'payment_payload';
  form.appendChild(payload);
  return { form, payload };
}

describe('payload del pago', function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.bootstrap;
    delete globalThis.paymentEntryForm;
    delete globalThis.cacaoLocalIsoDate;
  });

  it('escribe el payload en el input oculto dentro del evento submit', function () {
    const create = loadPaymentEntryForm();
    const component = create({ initial: { company: 'cacao', currency: 'NIO', party_type: 'supplier', party_id: 'SUP-A' } });
    const { form, payload } = buildForm();
    component.header.paid_amount = '25';
    component.header.posting_date = '2026-05-15';
    component.header.bank_account_id = 'BANK-A';
    component.lines = [
      {
        flow_source_type: 'purchase_invoice',
        reference_type: 'purchase_invoice',
        reference_id: 'INV-A',
        allocated_amount: '25',
        outstanding_amount: '25',
        currency: 'NIO',
      },
    ];

    component.prepareSubmit({ preventDefault() {}, target: form });

    assert.ok(payload.value, 'el input oculto debe contener el payload antes de serializar el formulario');
    const submitted = JSON.parse(payload.value);
    assert.strictEqual(submitted.paid_amount, '25');
    assert.strictEqual(submitted.posting_date, '2026-05-15');
    assert.strictEqual(submitted.lines.length, 1);
    assert.strictEqual(submitted.lines[0].reference_id, 'INV-A');
    assert.strictEqual(submitted.lines[0].payment_amount, '25');
  });

  it('no falla si el evento no trae el formulario', function () {
    const create = loadPaymentEntryForm();
    const component = create({ initial: { company: 'cacao', currency: 'NIO', party_type: 'supplier', party_id: 'SUP-A' } });
    component.header.paid_amount = '10';
    component.header.posting_date = '2026-05-15';
    component.header.bank_account_id = 'BANK-A';

    assert.doesNotThrow(function () {
      component.prepareSubmit({ preventDefault() {} });
    });
    assert.ok(component.payload);
  });
});
