// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

'use strict';

const assert = require('assert');
const fs = require('node:fs');
const path = require('node:path');

const TEMPLATE = path.join(
  __dirname,
  '..',
  '..',
  'bancos',
  'templates',
  'bancos',
  'conciliacion_facturas_pagos.html'
);

function loadComponent(initialCompany = '') {
  const source = fs.readFileSync(TEMPLATE, 'utf8');
  const start = source.indexOf('<script>') + '<script>'.length;
  const end = source.indexOf('</script>', start);
  const script = source
    .slice(start, end)
    .replace(/\{\{\s*_\("No se pudieron cargar candidatos\."\)\s*\}\}/g, 'No se pudieron cargar candidatos.')
    .replace(/\{\{[\s\S]*?\}\}/g, '')
    .replace(/\{%[\s\S]*?%\}/g, '');
  globalThis.cacaoLocalIsoDate = () => '2026-05-15';
  // eslint-disable-next-line no-new-func
  const factory = new Function(`${script}; return paymentReconciliation;`)();
  return factory(initialCompany);
}

function attachWatchers(component) {
  const watchers = {};
  component.$watch = (field, callback) => {
    watchers[field] = callback;
  };
  component.init();
  return watchers;
}

describe('payment reconciliation filters (#1402)', function () {
  it('starts with the selected company and reports network failures', async function () {
    const component = loadComponent('alpha');
    globalThis.fetch = async () => {
      throw new Error('network unavailable');
    };

    assert.strictEqual(component.criteria.company, 'alpha');
    await component.loadCandidates();

    assert.strictEqual(component.error, 'No se pudieron cargar candidatos.');
    assert.strictEqual(component.loadingCandidates, false);
  });

  it('uses the selected company, party and currency in requests and payloads', async function () {
    const component = loadComponent('alpha');
    component.criteria.party_id = 'PARTY-1';
    component.criteria.currency = 'NIO';
    let requestUrl = '';
    globalThis.fetch = async (url) => {
      requestUrl = url;
      return { ok: true, json: async () => ({ payments: [], documents: [] }) };
    };

    await component.loadCandidates();

    const parameters = new URL(requestUrl, 'http://localhost').searchParams;
    assert.strictEqual(parameters.get('company'), 'alpha');
    assert.strictEqual(parameters.get('party_id'), 'PARTY-1');
    assert.strictEqual(parameters.get('currency'), 'NIO');

    component.lines = [{ payment_id: 'PAY-1', reference_id: 'INV-1', allocated_amount: 5 }];
    const payload = component.buildPayload();
    assert.strictEqual(payload.party_id, 'PARTY-1');
    assert.strictEqual(payload.company, 'alpha');
  });

  it('clears candidates and lines when company, party or currency changes', function () {
    const component = loadComponent();
    const watchers = attachWatchers(component);
    for (const field of ['criteria.company', 'criteria.party_id', 'criteria.currency']) {
      component.payments = [{ id: 'OLD' }];
      component.documents = [{ reference_id: 'OLD' }];
      component.lines = [{ reference_id: 'OLD' }];

      watchers[field]();

      assert.deepStrictEqual(component.payments, [], field);
      assert.deepStrictEqual(component.documents, [], field);
      assert.deepStrictEqual(component.lines, [], field);
    }
  });

  it('ignores a response from an older filter request', async function () {
    const component = loadComponent();
    const watchers = attachWatchers(component);
    let resolveFetch;
    globalThis.fetch = () =>
      new Promise((resolve) => {
        resolveFetch = resolve;
      });

    const staleRequest = component.loadCandidates();
    component.criteria.company = 'beta';
    watchers['criteria.company']();
    resolveFetch({ ok: true, json: async () => ({ payments: [{ id: 'STALE' }], documents: [{ id: 'STALE' }] }) });
    await staleRequest;

    assert.deepStrictEqual(component.payments, []);
    assert.deepStrictEqual(component.documents, []);
  });

  it('applies only the newest request after filters change', async function () {
    const component = loadComponent();
    const watchers = attachWatchers(component);
    const resolvers = [];
    globalThis.fetch = () =>
      new Promise((resolve) => {
        resolvers.push(resolve);
      });

    const first = component.loadCandidates();
    component.criteria.party_id = 'PARTY-2';
    watchers['criteria.party_id']();
    const second = component.loadCandidates();

    resolvers[1]({ ok: true, json: async () => ({ payments: [{ id: 'NEW' }], documents: [{ id: 'NEW' }] }) });
    await second;
    resolvers[0]({ ok: true, json: async () => ({ payments: [{ id: 'OLD' }], documents: [{ id: 'OLD' }] }) });
    await first;

    assert.deepStrictEqual(component.payments, [{ id: 'NEW' }]);
    assert.deepStrictEqual(component.documents, [{ id: 'NEW' }]);
  });
});

describe('payment reconciliation XLSX import (#1455)', function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.fetch;
  });

  it('does not replace lines edited while the workbook is being validated', async function () {
    const component = loadComponent();
    globalThis.document = { querySelector: () => ({ value: 'csrf' }) };
    let resolveValidation;
    let notifyValidationStarted;
    const validationStarted = new Promise((resolve) => {
      notifyValidationStarted = resolve;
    });
    const validationResponse = new Promise((resolve) => {
      resolveValidation = resolve;
    });
    globalThis.fetch = (url) => {
      if (url.includes('parse-xlsx')) {
        return Promise.resolve({ ok: true, json: async () => ({ valid: true, rows: [{ item_code: 'IMPORTED' }] }) });
      }
      notifyValidationStarted();
      return validationResponse;
    };
    component.lines = [{ uid: 'EXISTING', payment_id: 'PAY-1', reference_id: 'INV-1', allocated_amount: 10 }];

    const pendingImport = component.importExcel({ target: { files: [{}], value: '' } });
    await validationStarted;
    component.lines.push({ uid: 'MANUAL', payment_id: '', reference_id: 'INV-2', allocated_amount: 5 });
    resolveValidation({
      ok: true,
      json: async () => ({
        valid: true,
        rows: [{ payment_id: 'PAY-IMPORTED', reference_type: 'purchase_invoice', reference_id: 'INV-IMPORTED' }],
      }),
    });
    await pendingImport;

    assert.deepStrictEqual(
      component.lines.map((line) => line.uid),
      ['EXISTING', 'MANUAL'],
    );
    assert.strictEqual(component.importing, false);
  });
});
