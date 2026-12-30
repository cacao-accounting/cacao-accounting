// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

function loadFactory(file, name) {
  const source = fs.readFileSync(path.join(__dirname, '..', '..', 'contabilidad', 'templates', 'contabilidad', file), 'utf8');
  const script = (source.match(/<script>([\s\S]*?)<\/script>/g) || []).find((item) => item.includes(`globalThis.${name}`));
  assert.ok(script);
  const executable = script.replace(/<script>|<\/script>/g, '').replace(/\{\{[\s\S]*?\}\}/g, '');
  (0, eval)(executable);
  return globalThis[name];
}

describe('journal line detail', function () {
  const globals = ['document', 'bootstrap', 'cacaoLocalIsoDate', 'journalEntryForm', 'recurringJournalForm', 'fetch', 'FormData'];
  const originals = Object.fromEntries(globals.map((name) => [name, globalThis[name]]));
  let hidden;
  beforeEach(function () {
    const modal = { addEventListener(name, handler) { if (name === 'hidden.bs.modal') hidden = handler; } };
    globalThis.document = { getElementById(id) { return id === 'lineDetailModal' ? modal : null; } };
    globalThis.bootstrap = { Modal: { getOrCreateInstance() { return { show() {}, hide() { hidden(); } }; } } };
    globalThis.cacaoLocalIsoDate = () => '2026-05-15';
  });
  afterEach(function () {
    for (const name of globals) {
      if (originals[name] === undefined) delete globalThis[name];
      else globalThis[name] = originals[name];
    }
  });

  for (const [file, name, account] of [
    ['journal_nuevo.html', 'journalEntryForm', 'account'],
    ['recurring_journal_nuevo.html', 'recurringJournalForm', 'account_code'],
  ]) {
    it(`${name} opens the selected line, cancels safely, and saves its changes`, function () {
      const form = loadFactory(file, name)({ initialJournal: {}, messages: {} });
      form.init();
      form.lines[0] = new Proxy({ ...form.newLine(), [account]: 'expense', cost_center: 'FIRST' }, {});
      form.lines[1] = new Proxy({ ...form.newLine(), [account]: 'asset', cost_center: 'SECOND' }, {});
      form.openDetails(0);
      assert.equal(form.modalLine.cost_center, 'FIRST');
      form.modalLine.cost_center = 'CANCELLED';
      hidden();
      assert.equal(form.lines[0].cost_center, 'FIRST');
      form.openDetails(1);
      assert.equal(form.modalLine[account], 'asset');
      assert.equal(form.modalLine.cost_center, 'SECOND');
      form.modalLine.cost_center = 'UPDATED';
      form.saveModalLine();
      assert.equal(form.lines[0].cost_center, 'FIRST');
      assert.equal(form.lines[1].cost_center, 'UPDATED');
      assert.equal(form.modalLine, null);
    });
  }

  it('refreshes the validation key when nested header or line fields change', function () {
    for (const [file, name, accountField, headerField] of [
      ['journal_nuevo.html', 'journalEntryForm', 'account', 'posting_date'],
      ['recurring_journal_nuevo.html', 'recurringJournalForm', 'account_code', 'description'],
    ]) {
      const form = loadFactory(file, name)({ initialJournal: {}, messages: {} });
      const watched = [];
      form.$watch = (path) => watched.push(path);
      form.init();
      assert.deepEqual(watched, ['previewKey']);
      form.header.company = 'cacao';
      const headerKey = form.previewKey;
      form.header[headerField] = 'CHANGED';
      assert.notEqual(form.previewKey, headerKey);
      form.lines[0][accountField] = '5201';
      const lineKey = form.previewKey;
      form.lines[0].cost_center = 'MAIN';
      assert.notEqual(form.previewKey, lineKey);
    }
  });

  it('requires a cost center for a selected expense before enabling save', function () {
    const form = loadFactory('journal_nuevo.html', 'journalEntryForm')({ initialJournal: {}, messages: {
      fieldCompany: 'company', fieldSeries: 'series', fieldDate: 'date', fieldLines: 'lines',
      fieldCostCenter: 'center'
    } });
    form.header.company = 'cacao'; form.header.naming_series_id = 'series'; form.header.posting_date = '2026-05-15';
    form.lines = [
      { account: 'expense', account_type: 'expense', debit: '10', credit: '', cost_center: '' },
      { account: 'cash', debit: '', credit: '10' },
    ];
    assert.deepEqual(form.validationErrors, ['center']);
    form.lines[0].cost_center = 'MAIN';
    assert.deepEqual(form.validationErrors, []);
  });

  it('keeps all detail fields on the same line in the submitted payload', function () {
    const form = loadFactory('journal_nuevo.html', 'journalEntryForm')({ initialJournal: {}, messages: {} });
    form.init();
    form.header.company = 'cacao';
    form.header.posting_date = '2026-05-15';
    form.lines[0].account = '5201';
    form.lines[0].debit = '100';
    form.lines[1].account = '1101';
    form.lines[1].credit = '100';
    form.openDetails(0);
    const details = {
      cost_center: 'MAIN', unit: 'UNIT', project: 'PROJECT', party_type: 'supplier', party: 'PARTY',
      reference_type: 'invoice', reference_name: 'INV-1', reference_open_item_id: 'ITEM-1',
      reference_exchange_rate: '1.25', reference1: 'ONE', reference2: 'TWO', remarks: 'detail', is_advance: true,
    };
    Object.assign(form.modalLine, details);
    form.saveModalLine();
    form.openDetails(0);
    for (const [key, value] of Object.entries(details)) assert.equal(form.modalLine[key], value);
    hidden();
    const payloadInput = { value: '' };
    const modal = globalThis.document.getElementById('lineDetailModal');
    globalThis.document.getElementById = (id) => id === 'naming_series_id' ? { value: 'SERIES' } : modal;
    globalThis.document.querySelector = () => null;
    form.prepareSubmit({ preventDefault() {}, target: { querySelector: () => payloadInput } });
    const payload = JSON.parse(payloadInput.value);
    for (const [key, value] of Object.entries(details)) assert.equal(payload.lines[0][key], value);
    assert.equal(payload.lines[1].account, '1101');
  });

  it('preserves recurring dimensions and party on the selected line', function () {
    const form = loadFactory('recurring_journal_nuevo.html', 'recurringJournalForm')({ initialJournal: {} });
    form.init();
    form.lines[0].account_code = '5201';
    form.lines[0].debit = 25;
    form.lines[1].account_code = '1101';
    form.lines[1].credit = 25;
    form.selectedBooks = ['LOCAL'];
    form.openDetails(0);
    const details = { cost_center: 'MAIN', unit: 'UNIT', project: 'PROJECT', party_type: 'supplier', party_id: 'PARTY' };
    Object.assign(form.modalLine, details);
    form.saveModalLine();
    form.openDetails(0);
    for (const [key, value] of Object.entries(details)) assert.equal(form.modalLine[key], value);
    hidden();
    const payloadInput = { value: '' };
    form.prepareSubmit({ preventDefault() {}, target: { querySelector: () => payloadInput } });
    const payload = JSON.parse(payloadInput.value);
    for (const [key, value] of Object.entries(details)) assert.equal(payload[0][key], value);
    assert.equal(payload[1].account_code, '1101');
  });

  it('keeps the captured journal and blocks duplicates after an uncertain network failure', async function () {
    const form = loadFactory('journal_nuevo.html', 'journalEntryForm')({ initialJournal: {}, messages: {
      submitUnknown: 'verify before retrying'
    } });
    form.header.company = 'cacao';
    form.header.naming_series_id = 'SERIES';
    form.header.posting_date = '2026-05-15';
    form.lines = [
      { account: '5201', account_type: 'expense', cost_center: 'MAIN', debit: '100', credit: '', remarks: 'keep' },
      { account: '1101', debit: '', credit: '100' },
    ];
    form.previewValid = true;
    globalThis.document.querySelector = () => null;
    globalThis.FormData = class { constructor() {} };
    globalThis.fetch = async () => { throw new Error('network'); };
    const input = { value: '' };
    await form.submitForm({ target: { action: '/save', querySelector: () => input }, preventDefault() {} });
    assert.equal(form.lines[0].remarks, 'keep');
    assert.equal(JSON.parse(input.value).lines[0].cost_center, 'MAIN');
    assert.equal(form.submitUnknown, true);
    assert.equal(form.submitError, 'verify before retrying');
  });

  it('ignores an outdated server validation after a line changes', async function () {
    const form = loadFactory('journal_nuevo.html', 'journalEntryForm')({ initialJournal: {}, messages: {} });
    form.header.company = 'cacao';
    form.lines = [{ account: '5201', debit: '10', credit: '' }];
    globalThis.document.querySelector = () => null;
    const pending = [];
    globalThis.fetch = () => new Promise((resolve) => pending.push(resolve));
    form.previewSequence = 1;
    const first = form.validatePreview(1);
    form.lines[0].debit = '20';
    form.previewSequence = 2;
    const second = form.validatePreview(2);
    pending[1]({ ok: true, json: async () => ({ valid: false, error: 'unbalanced' }) });
    await second;
    pending[0]({ ok: true, json: async () => ({ valid: true }) });
    await first;
    assert.equal(form.previewValid, false);
    assert.equal(form.previewError, 'unbalanced');
  });
});
