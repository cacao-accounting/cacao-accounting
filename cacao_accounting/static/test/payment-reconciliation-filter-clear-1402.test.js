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

function loadComponent() {
  const source = fs.readFileSync(TEMPLATE, 'utf8');
  const start = source.indexOf('<script>') + '<script>'.length;
  const end = source.indexOf('</script>', start);
  const script = source
    .slice(start, end)
    .replace(/\{\{[\s\S]*?\}\}/g, '')
    .replace(/\{%[\s\S]*?%\}/g, '');
  globalThis.cacaoLocalIsoDate = () => '2026-05-15';
  // eslint-disable-next-line no-new-func
  const factory = new Function(`${script}; return paymentReconciliation;`)();
  return factory();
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
  it('clears candidates and lines when company, party or currency changes', function () {
    const component = loadComponent();
    const watchers = attachWatchers(component);
    for (const field of ['filters.company', 'filters.party_id', 'filters.currency']) {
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
    component.filters.company = 'beta';
    watchers['filters.company']();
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
    component.filters.party_id = 'PARTY-2';
    watchers['filters.party_id']();
    const second = component.loadCandidates();

    resolvers[1]({ ok: true, json: async () => ({ payments: [{ id: 'NEW' }], documents: [{ id: 'NEW' }] }) });
    await second;
    resolvers[0]({ ok: true, json: async () => ({ payments: [{ id: 'OLD' }], documents: [{ id: 'OLD' }] }) });
    await first;

    assert.deepStrictEqual(component.payments, [{ id: 'NEW' }]);
    assert.deepStrictEqual(component.documents, [{ id: 'NEW' }]);
  });
});
