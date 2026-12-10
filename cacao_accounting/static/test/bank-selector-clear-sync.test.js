// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose MORENO Reyes

'use strict';

const assert = require('assert');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const nativeEvent = globalThis.Event;
const nativeCustomEvent = globalThis.CustomEvent;
const TEMPLATES = path.join(__dirname, '..', '..', 'bancos', 'templates', 'bancos');

function readTemplate(name) {
  return fs.readFileSync(path.join(TEMPLATES, name), 'utf8');
}

function extractFunction(source, attribute, marker) {
  const matches = [...source.matchAll(new RegExp(`${attribute}="(function\\([^)]*\\)\\{[\\s\\S]*?\\})"`, 'g'))];
  const match = matches.find((candidate) => candidate[1].includes(marker));
  assert.ok(match, `No se encontró ${attribute} con ${marker}`);
  return match[1];
}

function extractScript(source, marker) {
  const scripts = source.match(/<script>([\s\S]*?)<\/script>/g) || [];
  const script = scripts.find((block) => block.includes(marker));
  assert.ok(script, `No se encontró el script con ${marker}`);
  return script.replace(/<script>|<\/script>/g, '');
}

function extractSmartSelectConfig(source, marker) {
  const matches = [...source.matchAll(/x-data='smartSelect\((\{[\s\S]*?\})\)'/g)];
  const match = matches.find((candidate) => candidate[1].includes(marker));
  assert.ok(match, `No se encontró smartSelect con ${marker}`);
  // eslint-disable-next-line no-eval
  const config = match[1].replace(/"\{\{[\s\S]*?\}\}"/g, '""').replace(/\{\{[\s\S]*?\}\}/g, '""');
  return (0, eval)(`(${config})`);
}

function loadSmartSelect(dom) {
  let factory = null;
  globalThis.document = dom.window.document;
  globalThis.Alpine = {
    data: (name, create) => {
      if (name === 'smartSelect') factory = create;
    },
  };
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ results: [] }) });
  const modulePath = require.resolve('../js/smart-select.js');
  delete require.cache[modulePath];
  require(modulePath);
  dom.window.document.dispatchEvent(new dom.window.Event('alpine:init'));
  return factory;
}

function loadPaymentEntryForm(dom, initial = {}) {
  globalThis.document = dom.window.document;
  globalThis.cacaoLocalIsoDate = () => '2026-05-15';
  const script = extractScript(readTemplate('pago_nuevo.html'), 'paymentEntryForm')
    .replace(/\{\{[\s\S]*?\}\}/g, '');
  // eslint-disable-next-line no-eval
  (0, eval)(script);
  return globalThis.paymentEntryForm({ initial });
}

function dispatchFilterChange(dom, element, value) {
  element.value = value;
  element.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  element.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
}

describe('bank selector clear synchronization', function () {
  afterEach(function () {
    delete globalThis.document;
    if (nativeEvent === undefined) delete globalThis.Event;
    else globalThis.Event = nativeEvent;
    if (nativeCustomEvent === undefined) delete globalThis.CustomEvent;
    else globalThis.CustomEvent = nativeCustomEvent;
    delete globalThis.pettyCashFundSteps;
    delete globalThis.bankNoteForm;
    delete globalThis.paymentEntryForm;
    delete globalThis.cacaoLocalIsoDate;
    delete globalThis.Alpine;
    delete globalThis.fetch;
    delete globalThis.header;
    delete globalThis.alert;
    delete globalThis.$dispatch;
  });

  it('clears and restores the petty cash currency and amount step', function () {
    const source = readTemplate('caja_chica_gasto_nuevo.html');
    const onSelectSource = extractFunction(source, 'on_select', 'opt.currency');
    const onClearSource = extractFunction(source, 'on_clear', 'pc_currency');
    const fundScript = extractScript(source, 'fund-selected').replace(
      '{{ fund_amount_steps|tojson }}',
      '{"F-USD":"0.0001"}'
    );
    const dom = new JSDOM('<!doctype html><html><body><input id="pc_currency"><input id="amount" step="0.01"></body></html>');
    globalThis.document = dom.window.document;
    globalThis.CustomEvent = dom.window.CustomEvent;
    // eslint-disable-next-line no-eval
    (0, eval)(fundScript);
    // eslint-disable-next-line no-eval
    const onSelect = (0, eval)(`(${onSelectSource})`);
    // eslint-disable-next-line no-eval
    const onClear = (0, eval)(`(${onClearSource})`);

    const currency = document.getElementById('pc_currency');
    const amount = document.getElementById('amount');
    currency.value = 'NIO';
    amount.step = '0.0001';

    onClear();
    assert.strictEqual(currency.value, '');
    assert.strictEqual(amount.step, '0.01');

    onSelect({ currency: 'USD', value: 'F-USD' });
    assert.strictEqual(currency.value, 'USD');
    assert.strictEqual(amount.step, '0.0001');
  });

  it('clears the dependent bank note selector when the company changes', function () {
    const dom = new JSDOM('<!doctype html><html><body><input id="company" value="OLD"></body></html>');
    const factory = loadSmartSelect(dom);
    const header = { bank_account_id: 'BANK-OLD', currency: 'NIO' };
    globalThis.header = header;
    const config = extractSmartSelectConfig(readTemplate('nota_nueva.html'), 'name: "bank_account_id"');
    const component = factory(config);
    component.selectedValue = 'BANK-OLD';
    component.selectedLabel = 'Cuenta anterior';
    component.search = 'Cuenta anterior';
    component.options = [{ value: 'BANK-OLD', display_name: 'Cuenta anterior' }];
    component.init();

    dispatchFilterChange(dom, document.getElementById('company'), 'NEW');

    assert.strictEqual(component.selectedValue, '');
    assert.strictEqual(component.search, '');
    assert.deepStrictEqual(component.options, []);
    assert.strictEqual(header.bank_account_id, '');
    assert.strictEqual(header.currency, '');
  });

  it('runs the payment account selector cascade from the rendered template', function () {
    const source = readTemplate('pago_nuevo.html');
    const dom = new JSDOM(`<!doctype html><html><body>
      <input id="company_val" value="cacao">
      <input id="currency_val" value="NIO">
      <input id="payment_type" value="pay">
      <input id="mode_of_payment_val" value="check">
      <div id="bank-account"><input type="hidden" id="bank_account_val" name="bank_account_id"></div>
      <div id="cash-account"><input type="hidden" id="cash_bank_account_val" name="cash_bank_account_id"></div>
    </body></html>`);
    globalThis.Event = dom.window.Event;
    globalThis.CustomEvent = dom.window.CustomEvent;
    globalThis.$dispatch = () => {};
    const factory = loadSmartSelect(dom);

    for (const [name, marker, expectedKind] of [
      ['bank_account_id', 'name: "bank_account_id"', 'bank'],
      ['cash_bank_account_id', 'name: "cash_bank_account_id"', 'cash'],
    ]) {
      document.getElementById('mode_of_payment_val').value = 'check';
      const config = extractSmartSelectConfig(source, marker);
      const root = document.getElementById(name === 'bank_account_id' ? 'bank-account' : 'cash-account');
      const hidden = root.querySelector('input[type="hidden"]');
      const component = factory(config);
      component.$root = root;
      component.$el = root;
      component.selectedValue = 'ACCOUNT-OLD';
      component.selectedLabel = 'Cuenta anterior';
      component.search = 'Cuenta anterior';
      component.options = [{ value: 'ACCOUNT-OLD', display_name: 'Cuenta anterior' }];
      hidden.value = 'ACCOUNT-OLD';

      let changeEvents = 0;
      hidden.addEventListener('change', () => { changeEvents += 1; });
      component.init();
      assert.strictEqual(component.resolvedFilters().account_kind, expectedKind);
      assert.strictEqual(component.resolvedFilters().mode_of_payment, 'check');

      dispatchFilterChange(dom, document.getElementById('mode_of_payment_val'), 'transfer');

      assert.strictEqual(component.selectedValue, '');
      assert.strictEqual(component.selectedLabel, '');
      assert.strictEqual(component.search, '');
      assert.deepStrictEqual(component.options, []);
      assert.strictEqual(hidden.value, '');
      assert.ok(changeEvents > 0, 'the named hidden input must receive the change event');
      component.destroy();
    }
  });

  it('keeps the selected series and checkbook when changing bank accounts', function () {
    const dom = new JSDOM(`<!doctype html><html><body>
      <input id="company_val" value="cacao">
      <input id="currency_val" value="NIO">
      <input id="payment_type" value="pay">
      <input id="mode_of_payment_val" value="check">
      <input id="party_type_val" value="supplier">
      <div id="bank-root"><input type="hidden" id="bank_account_val" name="bank_account_id" value="BANK-A"></div>
      <div id="series-root"><input type="hidden" id="naming_series_val" name="naming_series_id" value="SERIES-A"></div>
      <div id="counter-root"><input type="hidden" id="counter_val" name="external_counter_id" value="COUNTER-A"></div>
    </body></html>`);
    globalThis.Event = dom.window.Event;
    globalThis.CustomEvent = dom.window.CustomEvent;
    const paymentForm = loadPaymentEntryForm(dom, { payment_type: 'pay', mode_of_payment: 'check', currency: 'NIO' });
    globalThis.header = paymentForm.header;
    globalThis.$dispatch = (name, detail) => {
      dom.window.document.dispatchEvent(new dom.window.CustomEvent(name, { detail }));
    };
    paymentForm.fetchTaxPreview = () => {};
    paymentForm.$watch = () => {};
    paymentForm.header.bank_account_id = 'BANK-A';
    paymentForm.header.naming_series_id = 'SERIES-A';
    paymentForm.header.external_counter_id = 'COUNTER-A';
    paymentForm.header.external_counter_label = 'Chequera A';
    paymentForm.header.external_number = 'CHK-001';
    paymentForm.init();

    const factory = loadSmartSelect(dom);
    const source = readTemplate('pago_nuevo.html');
    const bankRoot = document.getElementById('bank-root');
    const bankAccount = factory(extractSmartSelectConfig(source, 'name: "bank_account_id"'));
    bankAccount.$root = bankRoot;
    bankAccount.$el = bankRoot;
    bankAccount.init();

    const seriesRoot = document.getElementById('series-root');
    const series = factory(extractSmartSelectConfig(source, 'name: "naming_series_id"'));
    series.$root = seriesRoot;
    series.$el = seriesRoot;
    let syncSeries;
    series.$watch = (path, callback) => {
      if (path === 'header.naming_series_id') syncSeries = callback;
    };
    series.init();

    const counterRoot = document.getElementById('counter-root');
    const counter = factory(extractSmartSelectConfig(source, 'name: "external_counter_id"'));
    counter.$root = counterRoot;
    counter.$el = counterRoot;
    counter.selectedValue = 'COUNTER-A';
    counter.selectedLabel = 'Chequera A';
    counter.search = 'Chequera A';
    let syncCounter;
    let syncCounterLabel;
    counter.$watch = (path, callback) => {
      if (path === 'header.external_counter_id') syncCounter = callback;
      if (path === 'header.external_counter_label') syncCounterLabel = callback;
    };
    counter.init();

    bankAccount.selectOption({
      value: 'BANK-B',
      display_name: 'Cuenta B',
      currency: 'NIO',
      payment_naming_series_id: 'SERIES-B',
      payment_naming_series_label: 'Serie B',
      payment_external_counter_id: 'COUNTER-B',
      payment_external_counter_label: 'Chequera B',
      payment_external_number: 'CHK-002',
    });
    syncSeries(paymentForm.header.naming_series_id);
    syncCounter(paymentForm.header.external_counter_id);
    syncCounterLabel(paymentForm.header.external_counter_label);

    assert.strictEqual(paymentForm.header.bank_account_id, 'BANK-B');
    assert.strictEqual(paymentForm.header.naming_series_id, 'SERIES-B');
    assert.strictEqual(series.selectedValue, 'SERIES-B');
    assert.strictEqual(document.getElementById('naming_series_val').value, 'SERIES-B');
    assert.strictEqual(paymentForm.header.external_counter_id, 'COUNTER-B');
    assert.strictEqual(paymentForm.header.external_number, 'CHK-002');
    assert.strictEqual(counter.selectedValue, 'COUNTER-B');
    assert.strictEqual(document.getElementById('counter_val').value, 'COUNTER-B');

    bankAccount.destroy();
    series.destroy();
    counter.destroy();
  });

  it('invalidates foreign currency rates when the posting date changes', function () {
    const dom = new JSDOM('<!doctype html><html><body></body></html>');
    const paymentForm = loadPaymentEntryForm(dom, {
      payment_type: 'pay',
      mode_of_payment: 'transfer',
      currency: 'NIO',
    });
    paymentForm.lines = [
      { currency: 'USD', payment_exchange_rate: '36', allocated_amount: '100', payment_amount: '3600' },
      { currency: 'NIO', payment_exchange_rate: '1', allocated_amount: '50', payment_amount: '50' },
    ];
    const watchers = {};
    let totalsRecalculated = 0;
    paymentForm.$watch = (path, callback) => { watchers[path] = callback; };
    paymentForm.fetchTaxPreview = () => {};
    paymentForm.calculateTotal = () => { totalsRecalculated += 1; };
    paymentForm.init();

    watchers['header.posting_date']('2026-05-16', '2026-05-15');

    assert.strictEqual(paymentForm.paymentRatesNeedReview, true);
    assert.strictEqual(paymentForm.lines[0].payment_exchange_rate, '0');
    assert.strictEqual(paymentForm.lines[0].payment_amount, '0');
    assert.strictEqual(paymentForm.lines[1].payment_exchange_rate, '1');
    assert.strictEqual(paymentForm.lines[1].payment_amount, '50');
    assert.strictEqual(totalsRecalculated, 1);
  });

  it('clears the bank note header when the selected account is edited', function () {
    const dom = new JSDOM('<!doctype html><html><body><input id="company" value="OLD"></body></html>');
    const factory = loadSmartSelect(dom);
    const header = { bank_account_id: 'BANK-OLD', currency: 'NIO' };
    globalThis.header = header;
    const config = extractSmartSelectConfig(readTemplate('nota_nueva.html'), 'name: "bank_account_id"');
    const component = factory(config);
    component.selectedValue = 'BANK-OLD';
    component.selectedLabel = 'Cuenta anterior';
    component.search = 'Cuenta anterior';
    component.options = [{ value: 'BANK-OLD', display_name: 'Cuenta anterior' }];
    component.init();

    component.onInput({ target: { value: 'Otra cuenta' } });

    assert.strictEqual(component.selectedValue, '');
    assert.strictEqual(header.bank_account_id, '');
    assert.strictEqual(header.currency, '');
  });

  it('blocks the bank note submit without a bank account and sends the selected one', function () {
    const source = readTemplate('nota_nueva.html');
    const noteScript = extractScript(source, 'bankNoteForm');
    const dom = new JSDOM('<!doctype html><html><body></body></html>');
    globalThis.document = dom.window.document;
    globalThis.Event = dom.window.Event;
    globalThis.cacaoLocalIsoDate = () => '2026-01-01';
    globalThis.alert = () => {};
    // eslint-disable-next-line no-eval
    (0, eval)(noteScript);

    const component = globalThis.bankNoteForm({ paymentType: 'debit_note' });
    component.header.company = 'COMP';
    component.header.paid_amount = 10;
    const blocked = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(blocked);
    assert.strictEqual(blocked.prevented, true);

    component.header.bank_account_id = 'BANK-NEW';
    const accepted = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(accepted);
    assert.strictEqual(accepted.prevented, false);
    const payload = JSON.parse(component.payload);
    assert.strictEqual(payload.company, 'COMP');
    assert.strictEqual(payload.bank_account_id, 'BANK-NEW');
  });

  it('clears the transfer currencies and resets the exchange rate', function () {
    const source = readTemplate('transferencia_nueva.html');
    const originClearSource = extractFunction(source, 'on_clear', 'header.currency');
    const targetClearSource = extractFunction(source, 'on_clear', 'header.target_currency');
    globalThis.header = { currency: 'NIO', target_currency: 'USD', exchange_rate: 36 };
    // eslint-disable-next-line no-eval
    const originClear = (0, eval)(`(${originClearSource})`);
    // eslint-disable-next-line no-eval
    const targetClear = (0, eval)(`(${targetClearSource})`);

    originClear();
    assert.strictEqual(globalThis.header.currency, '');
    assert.strictEqual(globalThis.header.exchange_rate, 1);

    globalThis.header.currency = 'NIO';
    globalThis.header.exchange_rate = 36;
    targetClear();
    assert.strictEqual(globalThis.header.target_currency, '');
    assert.strictEqual(globalThis.header.exchange_rate, 1);
  });

  it('clears both transfer selectors when the company changes', function () {
    const source = readTemplate('transferencia_nueva.html');
    const dom = new JSDOM('<!doctype html><html><body><input id="company" value="OLD"></body></html>');
    const factory = loadSmartSelect(dom);
    const header = {
      bank_account_id: 'ORIGIN-OLD',
      currency: 'NIO',
      target_bank_account_id: 'TARGET-OLD',
      target_currency: 'USD',
      exchange_rate: 36,
    };
    globalThis.header = header;
    // eslint-disable-next-line no-eval
    const originClear = (0, eval)(`(${extractFunction(source, 'on_clear', 'header.currency')})`);
    // eslint-disable-next-line no-eval
    const targetClear = (0, eval)(`(${extractFunction(source, 'on_clear', 'header.target_currency')})`);
    const origin = factory({
      doctype: 'bank_account',
      name: 'bank_account_id',
      filters: { company: { selector: '#company' } },
      filterSources: ['#company'],
      onClear: originClear,
    });
    const target = factory({
      doctype: 'bank_account',
      name: 'target_bank_account_id',
      filters: { company: { selector: '#company' } },
      filterSources: ['#company'],
      onClear: targetClear,
    });
    for (const component of [origin, target]) {
      component.selectedValue = 'SEL-OLD';
      component.selectedLabel = 'Cuenta anterior';
      component.search = 'Cuenta anterior';
      component.options = [{ value: 'SEL-OLD', display_name: 'Cuenta anterior' }];
      component.init();
    }

    dispatchFilterChange(dom, document.getElementById('company'), 'NEW');

    assert.strictEqual(origin.selectedValue, '');
    assert.strictEqual(target.selectedValue, '');
    assert.strictEqual(header.currency, '');
    assert.strictEqual(header.target_currency, '');
    assert.strictEqual(header.exchange_rate, 1);
  });

  it('clears the transfer header when either bank account text is edited', function () {
    const source = readTemplate('transferencia_nueva.html');
    const dom = new JSDOM('<!doctype html><html><body><input id="company" value="OLD"></body></html>');
    const factory = loadSmartSelect(dom);
    const header = { currency: 'NIO', target_currency: 'USD', exchange_rate: 36 };
    globalThis.header = header;
    // eslint-disable-next-line no-eval
    const originClear = (0, eval)(`(${extractFunction(source, 'on_clear', 'header.currency')})`);
    // eslint-disable-next-line no-eval
    const targetClear = (0, eval)(`(${extractFunction(source, 'on_clear', 'header.target_currency')})`);
    const origin = factory({
      doctype: 'bank_account',
      name: 'bank_account_id',
      filters: { company: { selector: '#company' } },
      filterSources: ['#company'],
      onClear: originClear,
    });
    const target = factory({
      doctype: 'bank_account',
      name: 'target_bank_account_id',
      filters: { company: { selector: '#company' } },
      filterSources: ['#company'],
      onClear: targetClear,
    });
    for (const component of [origin, target]) {
      component.selectedValue = 'SEL-OLD';
      component.selectedLabel = 'Cuenta anterior';
      component.search = 'Cuenta anterior';
      component.options = [{ value: 'SEL-OLD', display_name: 'Cuenta anterior' }];
      component.init();
    }

    origin.onInput({ target: { value: 'Otra cuenta' } });
    assert.strictEqual(header.currency, '');
    assert.strictEqual(header.exchange_rate, 1);

    header.currency = 'NIO';
    header.exchange_rate = 36;
    target.onInput({ target: { value: 'Otra cuenta destino' } });
    assert.strictEqual(header.target_currency, '');
    assert.strictEqual(header.exchange_rate, 1);
  });

  it('blocks the transfer submit after clearing either bank account', function () {
    const source = readTemplate('transferencia_nueva.html');
    const dom = new JSDOM('<!doctype html><html><body></body></html>');
    globalThis.document = dom.window.document;
    globalThis.cacaoLocalIsoDate = () => '2026-01-01';
    globalThis.alert = () => {};
    // eslint-disable-next-line no-eval
    (0, eval)(extractScript(source, 'bankTransferForm'));

    const component = globalThis.bankTransferForm({ paymentType: 'internal_transfer' });
    component.header.company = 'COMP';
    component.header.paid_amount = 10;
    component.header.bank_account_id = 'ORIGIN';
    const blocked = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(blocked);
    assert.strictEqual(blocked.prevented, true);

    component.header.target_bank_account_id = 'TARGET';
    component.header.exchange_rate = 2;
    const accepted = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(accepted);
    assert.strictEqual(accepted.prevented, false);
    const payload = JSON.parse(component.payload);
    assert.strictEqual(payload.bank_account_id, 'ORIGIN');
    assert.strictEqual(payload.target_bank_account_id, 'TARGET');
    assert.strictEqual(payload.exchange_rate, 2);

    component.header.bank_account_id = '';
    const cleared = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(cleared);
    assert.strictEqual(cleared.prevented, true);
  });

  it('filters the bank account GL selector by the selected currency code', function () {
    const source = readTemplate('banco_cuenta_nuevo.html');
    const config = extractSmartSelectConfig(source, 'name: "gl_account_id"');
    const currencySelector = config.filters.currency.selector;
    const hiddenCurrency = new RegExp('<input[^>]*type="hidden"[^>]*name="currency"[^>]*>').exec(source);
    assert.ok(hiddenCurrency, 'El formulario debe tener un input oculto para la moneda');
    assert.ok(
      hiddenCurrency[0].includes(`id="${currencySelector.slice(1)}"`),
      'El filtro de moneda debe leer el código seleccionado, no el texto de búsqueda'
    );

    const dom = new JSDOM(`<!doctype html><html><body>
      <input id="company" value="cacao">
      <select id="account_kind"><option value="bank" selected>banco</option></select>
      <input id="currency" value="NIO - Cordoba Oro">
      <input id="currency_val" value="NIO">
    </body></html>`);
    const factory = loadSmartSelect(dom);
    const resolved = factory(config).resolvedFilters();
    assert.deepStrictEqual(resolved, { company: 'cacao', account_type: 'bank', currency: 'NIO', is_active: 'true' });
  });
});
