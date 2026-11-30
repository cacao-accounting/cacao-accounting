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

function pendingItem(referenceId, partyId) {
  return {
    items: [
      {
        flow_source_type: 'purchase_invoice',
        reference_type: 'purchase_invoice',
        reference_id: referenceId,
        document_no: referenceId,
        document_date: '2026-05-15',
        currency: 'NIO',
        grand_total: 100,
        pending_amount: 100,
        source_label: partyId,
      },
    ],
  };
}

describe('pago destino limpia referencias al cambiar el tercero', function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.bootstrap;
    delete globalThis.paymentEntryForm;
    delete globalThis.fetch;
  });

  it('descarta las asignaciones del tercero anterior al cambiarlo', async function () {
    const create = loadPaymentEntryForm();
    globalThis.fetch = async () => ({ ok: true, json: async () => pendingItem('INV-B', 'SUP-B') });
    const component = create({ initial: { payment_type: 'pay', party_type: 'supplier', party_id: 'SUP-A', company: 'cacao' } });

    component.lines = [{ flow_source_type: 'purchase_invoice', reference_type: 'purchase_invoice', reference_id: 'INV-A', allocated_amount: 25, payment_amount: 25 }];
    component.header.company = 'cacao';
    component.header.party_id = 'SUP-B';
    component.resetReferenceSelection('SUP-B', 'cacao');
    await component.fetchPendingReferences();
    component.resetReferenceSelection('SUP-B', 'cacao');

    const references = component.lines.map((line) => line.reference_id);
    assert.ok(!references.includes('INV-A'), `INV-A no debe sobrevivir al cambio de tercero: ${references}`);
    assert.ok(references.includes('INV-B'), `INV-B debe agregarse tras cargar candidatos: ${references}`);
  });

  it('descarta una respuesta obsoleta de un tercero ya reemplazado', async function () {
    const create = loadPaymentEntryForm();
    let resolveFirst;
    const firstResponse = new Promise((resolve) => {
      resolveFirst = resolve;
    });
    const pending = [];
    globalThis.fetch = async (url) => {
      if (url.includes('party_id=SUP-A')) return firstResponse;
      return { ok: true, json: async () => pendingItem('INV-B', 'SUP-B') };
    };
    const component = create({ initial: { payment_type: 'pay', party_type: 'supplier', party_id: 'SUP-A', company: 'cacao' } });
    component.header.company = 'cacao';

    component.header.party_id = 'SUP-A';
    const firstRequest = component.fetchPendingReferences();

    component.header.party_id = 'SUP-B';
    component.resetReferenceSelection('SUP-B', 'cacao');
    pending.push(component.fetchPendingReferences());
    await Promise.all(pending);

    resolveFirst({ ok: true, json: async () => pendingItem('INV-A', 'SUP-A') });
    await firstRequest;

    const references = component.lines.map((line) => line.reference_id);
    assert.ok(!references.includes('INV-A'), `La respuesta de SUP-A no debe aplicarse: ${references}`);
    assert.ok(references.includes('INV-B'), `INV-B vigente debe conservarse: ${references}`);
  });

  it('invalida tasas de referencia al cambiar la moneda de la cuenta', function () {
    const create = loadPaymentEntryForm();
    const component = create({ initial: { payment_type: 'pay', party_type: 'supplier', company: 'cacao' } });
    component.fetchTaxPreview = () => {};
    component.header.currency = 'NIO';
    component.lines = [
      {
        currency: 'USD',
        allocated_amount: '100',
        outstanding_amount: '100',
        payment_exchange_rate: '36.5',
        payment_amount: '3650',
      },
    ];

    component.applyBankAccount({ value: 'BANK-EUR', currency: 'EUR' });

    assert.strictEqual(component.header.currency, 'EUR');
    assert.strictEqual(component.lines[0].payment_exchange_rate, '0');
    assert.strictEqual(component.lines[0].payment_amount, '0');

    component.header.currency = 'NIO';
    component.lines = [
      {
        currency: 'EUR',
        allocated_amount: '100',
        outstanding_amount: '100',
        payment_exchange_rate: '40',
        payment_amount: '4000',
      },
    ];
    component.applyBankAccount({ value: 'BANK-EUR', currency: 'EUR' });

    assert.strictEqual(component.lines[0].payment_exchange_rate, '1');
    assert.strictEqual(component.lines[0].payment_amount, '100');
  });

  it('conserva las lineas iniciales cuando el tercero no cambia', function () {
    const create = loadPaymentEntryForm();
    const component = create({
      initial: {
        payment_type: 'pay',
        party_type: 'supplier',
        party_id: 'SUP-A',
        company: 'cacao',
        lines: [{ flow_source_type: 'purchase_invoice', reference_type: 'purchase_invoice', reference_id: 'INV-A', allocated_amount: 25 }],
      },
    });
    component.header.company = 'cacao';
    component.header.party_id = 'SUP-A';
    component.resetReferenceSelection('SUP-A', 'cacao');

    assert.deepStrictEqual(component.lines.map((line) => line.reference_id), ['INV-A']);
  });
});
