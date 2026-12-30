// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2025 - 2026 William Jose Moreno Reyes

const assert = require('assert');
const { createEnvironment } = require('./setup');

function loadSmartSelect(overrides = {}) {
  const listeners = {};
  const elements = overrides.elements || {};
  const fetchImpl = overrides.fetch || (() => Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) }));
  let smartSelectFactory = null;

  if (overrides.window) {
    globalThis.window = overrides.window;
  }

  globalThis.document = {
    documentElement: {
      clientWidth: overrides.clientWidth || 1024,
      clientHeight: overrides.clientHeight || 768,
    },
    addEventListener: (event, callback) => {
      listeners[event] = callback;
    },
    querySelector: (selector) => elements[selector] || null,
  };

  globalThis.Alpine = {
    data: (name, factory) => {
      if (name === 'smartSelect') smartSelectFactory = factory;
    },
  };

  globalThis.fetch = fetchImpl;

  const modulePath = require.resolve('../js/smart-select.js');
  delete require.cache[modulePath];
  require(modulePath);
  listeners['alpine:init']();

  return function create(config) {
    return smartSelectFactory(config);
  };
}

async function flushPromises() {
  await new Promise((resolve) => setImmediate(resolve));
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

describe('smart-select', function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.Alpine;
    delete globalThis.fetch;
    delete globalThis.window;
  });

  it('registers the factory inside its isolated JSDOM context', function () {
    const environment = createEnvironment();
    try {
      const component = environment.factory({ doctype: 'company', name: 'company' });
      assert.strictEqual(component.doctype, 'company');
      assert.strictEqual(component.selectedValue, '');
    } finally {
      environment.window.close();
    }
  });

  it('does not preload on focus when preloadOnFocus is disabled', async function () {
    let fetchCalls = 0;
    const create = loadSmartSelect({
      fetch: () => {
        fetchCalls += 1;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) });
      },
    });
    const component = create({
      doctype: 'naming_series',
      name: 'naming_series_id',
      preload: true,
      preloadOnFocus: false,
      initialValue: 'SER-001',
      minChars: 1,
    });

    component.init();
    component.onFocus();
    await flushPromises();

    assert.strictEqual(fetchCalls, 0);
    assert.strictEqual(component.open, false);
  });

  it('allows preload on focus when explicitly enabled', async function () {
    let fetchCalls = 0;
    const create = loadSmartSelect({
      fetch: () => {
        fetchCalls += 1;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'cafe' }] }) });
      },
    });
    const component = create({
      doctype: 'company',
      name: 'company',
      preload: true,
      preloadOnFocus: true,
      minChars: 1,
    });

    component.onFocus();
    await flushPromises();

    assert.strictEqual(fetchCalls, 1);
    assert.strictEqual(component.open, true);
    assert.strictEqual(component.options.length, 1);
  });

  it('opens menu on first focus while preload is still loading', async function () {
    let resolveRequest;
    const create = loadSmartSelect({
      fetch: () => new Promise((resolve) => { resolveRequest = resolve; }),
    });

    const component = create({
      doctype: 'company',
      name: 'company',
      preload: true,
      preloadOnFocus: true,
      minChars: 1,
    });

    component.init();
    assert.strictEqual(component.loading, true);
    assert.strictEqual(component.open, false);

    component.onFocus();
    assert.strictEqual(component.open, true);

    resolveRequest({ ok: true, json: () => Promise.resolve({ results: [{ value: 'cafe' }] }) });
    await flushPromises();
    assert.strictEqual(component.loading, false);
    assert.strictEqual(component.options.length, 1);
  });

  it('clears dependent state on filter change without fetching when preload is disabled', async function () {
    let fetchCalls = 0;
    const companyElement = {
      value: 'cafe',
      listeners: {},
      addEventListener: function (eventName, callback) {
        this.listeners[eventName] = callback;
      },
    };
    const create = loadSmartSelect({
      elements: { '#company': companyElement },
      fetch: () => {
        fetchCalls += 1;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) });
      },
    });
    const component = create({
      doctype: 'naming_series',
      name: 'naming_series_id',
      filters: { company: { selector: '#company' } },
      filterSources: ['#company'],
      preload: false,
      minChars: 1,
    });

    component.init();
    component.selectedValue = 'SER-001';
    component.selectedLabel = 'Serie 001';
    component.search = 'Serie 001';
    component.options = [{ value: 'SER-001' }];
    companyElement.value = 'choco';

    component.handleFilterChange();
    await flushPromises();

    assert.strictEqual(component.selectedValue, '');
    assert.strictEqual(component.selectedLabel, '');
    assert.strictEqual(component.search, '');
    assert.deepStrictEqual(component.options, []);
    assert.strictEqual(fetchCalls, 0);
  });

  it('clears an import naming series when the record type changes', async function () {
    const environment = createEnvironment();
    const { window, document } = environment;
    const recordType = document.createElement('select');
    recordType.id = 'import-record-type';
    for (const value of ['sales_invoice', 'purchase_order']) {
      const option = document.createElement('option');
      option.value = value;
      recordType.appendChild(option);
    }
    recordType.value = 'sales_invoice';
    document.body.appendChild(recordType);
    const calls = [];
    window.fetch = (url) => {
      calls.push(url);
      return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) });
    };
    const component = environment.factory({
      endpoint: '/api/search-select',
      doctype: 'naming_series',
      name: 'sequence_id',
      filters: { entity_type: { selector: '#import-record-type' } },
      filterSources: ['#import-record-type'],
      requiredFilters: ['entity_type'],
      loadOnFilterChange: true,
      initialValue: 'SER-SALES',
    });
    component.init();
    component.options = [{ value: 'SER-SALES' }];
    recordType.value = 'purchase_order';
    recordType.dispatchEvent(new window.Event('change', { bubbles: true }));
    await flushPromises();

    assert.strictEqual(component.selectedValue, '');
    assert.strictEqual(component.options.length, 0);
    assert.strictEqual(calls.length, 1);
    assert.ok(calls[0].includes('entity_type=purchase_order'));
    window.close();
  });

  it('clears the selected value and copied model when its company filter changes', async function () {
    const environment = createEnvironment();
    const { window, document } = environment;
    const company = document.createElement('input');
    company.id = 'party-company-0';
    company.value = 'alpha';
    document.body.appendChild(company);

    const row = {
      company: 'alpha',
      accountId: 'AR-ALPHA',
      accountLabel: 'Receivable Alpha',
    };
    const component = environment.factory({
      doctype: 'account',
      name: 'receivable_account_id',
      initialValue: row.accountId,
      initialLabel: row.accountLabel,
      filters: { company: () => row.company },
      filterSources: ['#party-company-0'],
      requiredFilters: ['company'],
      onClear: () => {
        row.accountId = '';
        row.accountLabel = '';
      },
    });
    component.init();

    row.company = 'beta';
    company.value = 'beta';
    company.dispatchEvent(new window.Event('change', { bubbles: true }));
    await flushPromises();

    assert.strictEqual(component.selectedValue, '');
    assert.strictEqual(component.selectedLabel, '');
    assert.deepStrictEqual(row, { company: 'beta', accountId: '', accountLabel: '' });
    window.close();
  });

  it('removes external filter listeners when a component is destroyed', async function () {
    const environment = createEnvironment();
    const { window, document } = environment;
    const company = document.createElement('select');
    company.id = 'company';
    for (const value of ['cacao', 'alpha']) {
      const option = document.createElement('option');
      option.value = value;
      company.appendChild(option);
    }
    company.value = 'cacao';
    document.body.appendChild(company);
    let fetchCalls = 0;
    window.fetch = () => {
      fetchCalls += 1;
      return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) });
    };
    for (let index = 0; index < 4; index += 1) {
      const stale = environment.factory({
        doctype: 'book',
        name: 'book_id',
        filters: { company: { selector: '#company' } },
        filterSources: ['#company'],
        requiredFilters: ['company'],
        loadOnFilterChange: true,
      });
      stale.init();
      stale.destroy();
    }
    const active = environment.factory({
      doctype: 'book',
      name: 'book_id',
      filters: { company: { selector: '#company' } },
      filterSources: ['#company'],
      requiredFilters: ['company'],
      loadOnFilterChange: true,
    });
    active.init();
    company.value = 'alpha';
    company.dispatchEvent(new window.Event('change', { bubbles: true }));
    await flushPromises();

    assert.strictEqual(fetchCalls, 1);
    active.destroy();
    window.close();
  });

  it('auto-selects default naming series when company changes and filter is present', async function () {
    let fetchCalls = 0;
    const companyElement = {
      value: 'cafe',
      listeners: {},
      addEventListener: function (eventName, callback) {
        this.listeners[eventName] = callback;
      },
    };
    const create = loadSmartSelect({
      elements: { '#company': companyElement },
      fetch: () => {
        fetchCalls += 1;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'SER-001', display_name: 'Serie 001', is_default: true }] }) });
      },
    });
    const component = create({
      doctype: 'naming_series',
      name: 'naming_series_id',
      filters: { company: { selector: '#company' } },
      filterSources: ['#company'],
      preload: false,
      loadOnFilterChange: true,
      requiredFilters: ['company'],
      autoSelectDefault: true,
      minChars: 1,
    });

    component.init();
    companyElement.value = 'choco';

    component.handleFilterChange();
    await flushPromises();

    assert.strictEqual(fetchCalls, 1);
    assert.strictEqual(component.selectedValue, 'SER-001');
    assert.strictEqual(component.selectedLabel, 'Serie 001');
    assert.strictEqual(component.options.length, 1);
  });

  it('loads the default naming series after the deferred initial wait', async function () {
    let fetchCalls = 0;
    const companyElement = { value: 'cacao', addEventListener() {} };
    const create = loadSmartSelect({
      elements: { '#company': companyElement },
      fetch: () => {
        fetchCalls += 1;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'SER-DEFAULT', is_default: true }] }) });
      },
    });
    const component = create({
      doctype: 'naming_series',
      name: 'naming_series',
      filters: { company: { selector: '#company' } },
      requiredFilters: ['company'],
      autoSelectDefault: true,
      defaultAfterMs: 1,
    });

    component.init();
    await new Promise((resolve) => setTimeout(resolve, 5));
    await flushPromises();

    assert.strictEqual(fetchCalls, 1);
    assert.strictEqual(component.selectedValue, 'SER-DEFAULT');
  });

  it('does not allow changes to a locked smart select', function () {
    const create = loadSmartSelect();
    const component = create({ doctype: 'company', name: 'company', locked: true, initialValue: 'cacao' });

    component.selectOption({ value: 'otra', display_name: 'Otra' });
    component.clearSelection();
    component.onInput({ target: { value: 'otra' } });

    assert.strictEqual(component.selectedValue, 'cacao');
  });

  it('does not call onSelect for values offered to a locked selector', function () {
    let selected = null;
    const create = loadSmartSelect();
    const component = create({
      doctype: 'company',
      name: 'company',
      locked: true,
      initialValue: 'cacao',
      onSelect: (option) => {
        selected = option;
      },
    });

    component.selectOptionFromValues('cafe', 'Cafe SA', { value: 'cafe', display_name: 'Cafe SA' });

    assert.strictEqual(component.selectedValue, 'cacao');
    assert.strictEqual(selected, null);
  });

  it('keeps typed or pasted text after the selected-value watcher clears the old option', function () {
    const events = [];
    const hiddenInput = {
      value: 'cust-old',
      dispatchEvent: (event) => events.push(event.type),
    };
    const create = loadSmartSelect();
    const component = create({ doctype: 'party', name: 'party_id', initialValue: 'cust-old' });
    let watchSelectedValue;
    component.$root = {
      classList: { toggle() {} },
      querySelector: (selector) => selector.startsWith('input[type="hidden"]') ? hiddenInput : null,
    };
    component.$watch = (property, callback) => {
      if (property === 'selectedValue') watchSelectedValue = callback;
    };
    component.selectedLabel = 'Old Customer';
    component.search = 'Old Customer';
    component.init();

    component.onInput({ target: { value: 'New Customer' } });
    watchSelectedValue('');

    assert.strictEqual(component.selectedValue, '');
    assert.strictEqual(component.search, 'New Customer');
    assert.strictEqual(hiddenInput.value, '');
    assert.deepStrictEqual(events, ['input', 'change']);

    component.selectedValue = 'cust-old';
    component.selectedLabel = 'Old Customer';
    component.search = 'Old Customer';
    component.onInput({ target: { value: 'Pasted Customer' } });
    watchSelectedValue('');

    assert.strictEqual(component.search, 'Pasted Customer');
    assert.strictEqual(hiddenInput.value, '');
    assert.deepStrictEqual(events, ['input', 'change', 'input', 'change']);
  });

  it('clears copied consumer state when typing invalidates or explicitly clears a selection', function () {
    const create = loadSmartSelect();
    const model = { accountCode: '1101', accountLabel: 'Cash' };
    const component = create({
      doctype: 'account',
      initialValue: model.accountCode,
      initialLabel: model.accountLabel,
      onClear: () => {
        model.accountCode = '';
        model.accountLabel = '';
      },
    });

    component.onInput({ target: { value: 'Expense' } });

    assert.deepStrictEqual(model, { accountCode: '', accountLabel: '' });
    assert.strictEqual(component.search, 'Expense');

    model.accountCode = '5201';
    model.accountLabel = 'Expense';
    component.selectedValue = '5201';
    component.selectedLabel = 'Expense';
    component.clearSelection();

    assert.deepStrictEqual(model, { accountCode: '', accountLabel: '' });
    assert.strictEqual(component.search, '');
  });

  it('clears an initial value without a resolved label when typing empties the field', function () {
    const events = [];
    const hiddenInput = {
      value: 'cust-old',
      dispatchEvent: (event) => events.push(event.type),
    };
    const create = loadSmartSelect();
    const component = create({ doctype: 'party', name: 'party_id', initialValue: 'cust-old' });
    component.$root = { classList: { toggle() {} }, querySelector: (selector) => selector.startsWith('input[type="hidden"]') ? hiddenInput : null };
    component.init();

    component.onInput({ target: { value: '' } });

    assert.strictEqual(component.selectedValue, '');
    assert.strictEqual(hiddenInput.value, '');
    assert.deepStrictEqual(events, ['input', 'change']);

    component.selectedValue = 'cust-old';
    component.selectedLabel = '';
    hiddenInput.value = 'cust-old';
    events.length = 0;

    component.onInput({ target: { value: 'Cust' } });

    assert.strictEqual(component.selectedValue, '');
    assert.strictEqual(hiddenInput.value, '');
    assert.deepStrictEqual(events, ['input', 'change']);
  });

  it('clears and reloads the dependent selector after the source filter is invalidated', async function () {
    const companyInput = {
      value: 'cacao',
      listeners: {},
      addEventListener(eventName, handler) {
        (this.listeners[eventName] ||= []).push(handler);
      },
      removeEventListener() {},
      dispatchEvent(event) {
        for (const handler of this.listeners[event.type] || []) handler(event);
      },
    };
    const calls = [];
    const create = loadSmartSelect({
      elements: { '#company': companyInput },
      fetch: (url) => {
        calls.push(url);
        const results = url.includes('doctype=naming_series')
          ? [{ value: 'SER-NUEVA', display_name: 'Serie nueva' }]
          : [];
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results }) });
      },
    });
    const company = create({ doctype: 'company', name: 'company', initialValue: 'cacao' });
    company.$root = { querySelector: (selector) => selector.startsWith('input[type="hidden"]') ? companyInput : null, classList: { toggle() {} } };
    company.selectedLabel = 'Cacao SA';
    company.search = 'Cacao SA';
    const sequence = create({
      doctype: 'naming_series',
      name: 'sequence_id',
      filters: { company: { selector: '#company' } },
      filterSources: ['#company'],
      initialValue: 'SER-CACAO',
      loadOnFilterChange: true,
      minChars: 1,
    });
    sequence.init();

    company.onInput({ target: { value: 'Ca' } });
    await flushPromises();

    assert.strictEqual(sequence.selectedValue, '');
    assert.strictEqual(calls.filter((url) => url.includes('doctype=naming_series')).length, 1);
    assert.deepStrictEqual(
      sequence.options.map((option) => option.value),
      ['SER-NUEVA'],
    );
  });

  it('selectOption updates hidden input and dispatches input/change events', function () {
    const create = loadSmartSelect();
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
    });

    const events = [];
    const hiddenInput = {
      value: '',
      dispatchEvent: function (event) {
        events.push(event.type);
      },
    };

    component.$root = {
      querySelector: function (selector) {
        if (selector === 'input[type="hidden"][name="company"]') return hiddenInput;
        return null;
      },
    };

    component.selectOption({ value: 'cacao', display_name: 'Cacao SA' });

    assert.strictEqual(hiddenInput.value, 'cacao');
    assert.ok(events.includes('input'));
    assert.ok(events.includes('change'));
  });

  it('selectOptionValue keeps scalar value and visible label', function () {
    const create = loadSmartSelect();
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
    });

    const hiddenInput = {
      value: '',
      dispatchEvent: function () {},
    };

    component.$root = {
      querySelector: function (selector) {
        if (selector === 'input[type="hidden"][name="company"]') return hiddenInput;
        return null;
      },
    };

    component.selectOptionValue('cacao', 'cacao - Choco Sonrisas Sociedad Anonima');

    assert.strictEqual(component.selectedValue, 'cacao');
    assert.strictEqual(component.selectedLabel, 'cacao - Choco Sonrisas Sociedad Anonima');
    assert.strictEqual(component.search, 'cacao - Choco Sonrisas Sociedad Anonima');
    assert.strictEqual(hiddenInput.value, 'cacao');
  });

  it('updates label from matched option when selected value changes', function () {
    const create = loadSmartSelect();
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
    });

    component.options = [
      { value: 'cacao', display_name: 'Cacao SA' },
      { value: 'cafe', display_name: 'Cafe SA' },
    ];
    component.selectedLabel = 'Etiqueta vieja';
    component.search = 'Etiqueta vieja';

    component.handleSelectedValueChange('cafe');

    assert.strictEqual(component.selectedLabel, 'Cafe SA');
    assert.strictEqual(component.search, 'Cafe SA');
  });

  it('selectOptionFromValues keeps scalar value and passes option payload to callback', function () {
    const create = loadSmartSelect();
    let selectedOption = null;
    const component = create({
      doctype: 'item',
      name: 'item_code_0',
      minChars: 1,
      onSelect: function (option) {
        selectedOption = option;
      },
    });

    const hiddenInput = {
      value: '',
      dispatchEvent: function () {},
    };

    component.$root = {
      querySelector: function (selector) {
        if (selector === 'input[type="hidden"][name="item_code_0"]') return hiddenInput;
        return null;
      },
    };

    component.selectOptionFromValues('ART-001', 'ART-001 - Chocolate 100g', {
      value: 'ART-001',
      display_name: 'ART-001 - Chocolate 100g',
      name: 'Chocolate 100g',
    });

    assert.strictEqual(component.selectedValue, 'ART-001');
    assert.strictEqual(hiddenInput.value, 'ART-001');
    assert.strictEqual(selectedOption.name, 'Chocolate 100g');
  });

  it('uses the input event value when fetching options', async function () {
    let requestUrl = '';
    const create = loadSmartSelect({
      fetch: (url) => {
        requestUrl = url;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) });
      },
    });
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
    });

    component.onInput({ target: { value: 'cacao' } });
    await flushPromises();

    assert.strictEqual(component.search, 'cacao');
    assert.ok(decodeURIComponent(requestUrl).includes('q=cacao'));
  });

  it('keeps the latest search results when requests finish out of order', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    const create = loadSmartSelect({ fetch: () => requests.shift().promise });
    const component = create({ doctype: 'company', name: 'company', minChars: 1 });

    component.search = 'old';
    const oldSearch = component.fetchOptions();
    component.search = 'new';
    const newSearch = component.fetchOptions();

    newRequest.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'NEW' }] }) });
    await newSearch;
    oldRequest.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'OLD' }] }) });
    await oldSearch;

    assert.deepStrictEqual(component.options.map((option) => option.value), ['NEW']);
    assert.strictEqual(component.loading, false);
  });

  it('ignores errors from an obsolete search request', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    const create = loadSmartSelect({ fetch: () => requests.shift().promise });
    const component = create({ doctype: 'company', name: 'company', minChars: 1 });

    component.search = 'old';
    const oldSearch = component.fetchOptions();
    component.search = 'new';
    const newSearch = component.fetchOptions();
    newRequest.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'NEW' }] }) });
    await newSearch;
    oldRequest.reject(new Error('stale network failure'));
    await oldSearch;

    assert.deepStrictEqual(component.options.map((option) => option.value), ['NEW']);
    assert.strictEqual(component.error, '');
    assert.strictEqual(component.loading, false);
  });

  it('keeps the latest preload results when requests finish out of order', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    const create = loadSmartSelect({ fetch: () => requests.shift().promise });
    const component = create({ doctype: 'company', name: 'company' });

    const oldPreload = component.preloadOptions();
    const newPreload = component.preloadOptions();
    newRequest.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'NEW' }] }) });
    await newPreload;
    oldRequest.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'OLD' }] }) });
    await oldPreload;

    assert.deepStrictEqual(component.options.map((option) => option.value), ['NEW']);
    assert.strictEqual(component.loading, false);
  });

  it('ignores errors from an obsolete preload request', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    const create = loadSmartSelect({ fetch: () => requests.shift().promise });
    const component = create({ doctype: 'company', name: 'company' });

    const oldPreload = component.preloadOptions();
    const newPreload = component.preloadOptions();
    newRequest.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'NEW' }] }) });
    await newPreload;
    oldRequest.reject(new Error('stale network failure'));
    await oldPreload;

    assert.deepStrictEqual(component.options.map((option) => option.value), ['NEW']);
    assert.strictEqual(component.error, '');
    assert.strictEqual(component.loading, false);
  });

  it('stops loading when a new query becomes shorter than minChars', async function () {
    const pendingRequest = deferred();
    const create = loadSmartSelect({ fetch: () => pendingRequest.promise });
    const component = create({ doctype: 'company', name: 'company', minChars: 2 });
    component.options = [{ value: 'PRELOADED' }];
    component.search = 'long';

    const pendingSearch = component.fetchOptions();
    assert.strictEqual(component.loading, true);

    component.search = 'x';
    await component.fetchOptions();
    pendingRequest.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'STALE' }] }) });
    await pendingSearch;

    assert.deepStrictEqual(component.options.map((option) => option.value), ['PRELOADED']);
    assert.strictEqual(component.loading, false);
    assert.strictEqual(component.open, true);
  });

  it('invalidates pending searches when filters change or selection is cleared', async function () {
    const pendingRequest = deferred();
    const companyElement = {
      value: 'old-company',
      addEventListener() {},
    };
    const create = loadSmartSelect({
      elements: { '#company': companyElement },
      fetch: () => pendingRequest.promise,
    });
    const component = create({
      doctype: 'item',
      name: 'item',
      filters: { company: { selector: '#company' } },
      filterSources: ['#company'],
      minChars: 1,
    });
    component.init();

    component.search = 'item';
    const oldSearch = component.fetchOptions();
    companyElement.value = 'new-company';
    component.handleFilterChange();
    pendingRequest.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'STALE' }] }) });
    await oldSearch;

    assert.deepStrictEqual(component.options, []);
    assert.strictEqual(component.loading, false);

    const nextRequest = deferred();
    globalThis.fetch = () => nextRequest.promise;
    component.search = 'item';
    const nextSearch = component.fetchOptions();
    component.clearSelection();
    nextRequest.resolve({ ok: true, json: () => Promise.resolve({ results: [{ value: 'STALE' }] }) });
    await nextSearch;

    assert.deepStrictEqual(component.options, []);
    assert.strictEqual(component.loading, false);
  });

  it('cancels the delayed close when the field is focused again', function () {
    const originalSetTimeout = globalThis.setTimeout;
    const originalClearTimeout = globalThis.clearTimeout;
    const timers = new Map();
    let nextTimerId = 1;
    globalThis.setTimeout = (callback) => {
      const timerId = nextTimerId;
      nextTimerId += 1;
      timers.set(timerId, callback);
      return timerId;
    };
    globalThis.clearTimeout = (timerId) => timers.delete(timerId);

    try {
      const create = loadSmartSelect();
      const component = create({ doctype: 'company', name: 'company' });
      component.options = [{ value: 'CACAO' }];
      component.closeSoon();
      component.onFocus();

      for (const callback of timers.values()) callback();

      assert.strictEqual(component.open, true);
      assert.strictEqual(timers.size, 0);
    } finally {
      globalThis.setTimeout = originalSetTimeout;
      globalThis.clearTimeout = originalClearTimeout;
    }
  });

  it('keeps the menu open while focus is on an option', function () {
    const create = loadSmartSelect();
    const component = create({ doctype: 'company', name: 'company' });
    const option = { classList: { contains: (name) => name === 'ca-smart-select-option' } };
    component.$el = { contains: (node) => node === option };
    component.$root = { querySelector: () => null };
    globalThis.document.activeElement = option;
    component.open = true;

    component._closeSoonHandler();

    assert.strictEqual(component.open, true);
  });

  it('closes the delayed menu when focus left the component', function () {
    const create = loadSmartSelect();
    const component = create({ doctype: 'company', name: 'company' });
    component.$el = { contains: () => false };
    component.$root = { querySelector: () => null };
    globalThis.document.activeElement = { classList: { contains: () => false } };
    component.open = true;

    component._closeSoonHandler();

    assert.strictEqual(component.open, false);
  });

  it('positions the open menu with fixed viewport coordinates', function () {
    const addedListeners = [];
    const removedListeners = [];
    const create = loadSmartSelect({
      window: {
        innerWidth: 1024,
        innerHeight: 768,
        setTimeout: function (callback) {
          callback();
          return 1;
        },
        addEventListener: function (name, callback, options) {
          addedListeners.push({ name, callback, options });
        },
        removeEventListener: function (name, callback, options) {
          removedListeners.push({ name, callback, options });
        },
      },
    });
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
    });
    const menu = { style: {} };
    const anchor = {
      getBoundingClientRect: function () {
        return { left: 100, top: 200, right: 340, bottom: 230, width: 240 };
      },
    };

    component.$root = {
      querySelector: function (selector) {
        if (selector === '.ca-smart-select-menu') return menu;
        if (selector === '.ca-smart-select-input-wrap') return anchor;
        return null;
      },
    };

    component.openMenu();

    assert.strictEqual(component.open, true);
    assert.strictEqual(menu.style.position, 'fixed');
    assert.strictEqual(menu.style.left, '100px');
    assert.strictEqual(menu.style.top, '234px');
    assert.strictEqual(menu.style.width, '240px');
    assert.strictEqual(menu.style.maxHeight, '256px');
    assert.strictEqual(menu.style.zIndex, '2000');
    assert.strictEqual(addedListeners.length, 2);

    component.closeMenu();

    assert.strictEqual(component.open, false);
    assert.strictEqual(menu.style.position, '');
    assert.strictEqual(menu.style.left, '');
    assert.strictEqual(menu.style.top, '');
    assert.strictEqual(menu.style.width, '');
    assert.strictEqual(menu.style.maxHeight, '');
    assert.strictEqual(menu.style.zIndex, '');
    assert.strictEqual(removedListeners.length, 2);
  });

  it('opens the menu above the field when there is no space below', function () {
    const create = loadSmartSelect({
      window: {
        innerWidth: 1024,
        innerHeight: 360,
        setTimeout: function (callback) {
          callback();
          return 1;
        },
        addEventListener: function () {},
        removeEventListener: function () {},
      },
    });
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
    });
    const menu = { style: {} };
    const anchor = {
      getBoundingClientRect: function () {
        return { left: 100, top: 250, right: 340, bottom: 280, width: 240 };
      },
    };

    component.$root = {
      querySelector: function (selector) {
        if (selector === '.ca-smart-select-menu') return menu;
        if (selector === '.ca-smart-select-input-wrap') return anchor;
        return null;
      },
    };

    component.openMenu();

    assert.strictEqual(menu.style.position, 'fixed');
    assert.strictEqual(menu.style.top, '8px');
    assert.strictEqual(menu.style.maxHeight, '238px');
  });

  it('keeps the fixed menu inside a narrow mobile viewport', function () {
    const create = loadSmartSelect({
      window: {
        innerWidth: 360,
        innerHeight: 640,
        setTimeout: function (callback) {
          callback();
          return 1;
        },
        addEventListener: function () {},
        removeEventListener: function () {},
      },
    });
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
    });
    const menu = { style: {} };
    const anchor = {
      getBoundingClientRect: function () {
        return { left: 260, top: 120, right: 340, bottom: 150, width: 160 };
      },
    };

    component.$root = {
      querySelector: function (selector) {
        if (selector === '.ca-smart-select-menu') return menu;
        if (selector === '.ca-smart-select-input-wrap') return anchor;
        return null;
      },
    };

    component.openMenu();

    assert.strictEqual(menu.style.left, '192px');
    assert.strictEqual(menu.style.width, '160px');
  });

  it('company selection stores scalar value in hidden input when option value is object', function () {
    const create = loadSmartSelect();
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
    });

    const events = [];
    const hiddenInput = {
      value: '',
      dispatchEvent: function (event) {
        events.push(event.type);
      },
    };

    component.$root = {
      querySelector: function (selector) {
        if (selector === 'input[type="hidden"][name="company"]') return hiddenInput;
        return null;
      },
    };

    component.selectOption({ value: { id: 'cacao' }, display_name: 'Cacao SA' });

    assert.strictEqual(component.selectedValue, 'cacao');
    assert.strictEqual(hiddenInput.value, 'cacao');
    assert.ok(events.includes('input'));
    assert.ok(events.includes('change'));
  });

  it('normalizes object option values on selection', function () {
    const create = loadSmartSelect();
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
    });

    component.selectOption({ value: { id: 'cacao' }, display_name: 'Cacao SA' });

    assert.strictEqual(component.selectedValue, 'cacao');
  });

  it('normalizes object initialValue to scalar', function () {
    const create = loadSmartSelect();
    const component = create({
      doctype: 'company',
      name: 'company',
      minChars: 1,
      initialValue: { value: 'cacao' },
      initialLabel: 'Cacao SA',
    });

    component.init();

    assert.strictEqual(component.selectedValue, 'cacao');
  });

  it('normalizes object filters to scalar values for backend queries', async function () {
    let requestUrl = '';
    const create = loadSmartSelect({
      fetch: (url) => {
        requestUrl = url;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) });
      },
    });
    const component = create({
      doctype: 'naming_series',
      name: 'naming_series_id',
      minChars: 1,
      filters: {
        company: () => ({ value: 'cafe' }),
        entity_type: { id: 'journal_entry' },
        ignored_filter: { unexpected_key: 'x' },
      },
    });

    component.search = 'caf';
    component.fetchOptions();
    await flushPromises();

    const queryString = decodeURIComponent(requestUrl.split('?')[1] || '');
    assert.ok(queryString.includes('company=cafe'));
    assert.ok(queryString.includes('entity_type=journal_entry'));
    assert.strictEqual(queryString.includes('ignored_filter='), false);
    assert.strictEqual(queryString.includes('[object Object]'), false);
  });

  it('normalizes selector filter when DOM value is an object', async function () {
    let requestUrl = '';
    const create = loadSmartSelect({
      elements: {
        '#company': { value: { value: 'cafe' } },
      },
      fetch: (url) => {
        requestUrl = url;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) });
      },
    });
    const component = create({
      doctype: 'account',
      name: 'account',
      minChars: 1,
      filters: {
        company: { selector: '#company' },
      },
    });

    component.search = '11';
    component.fetchOptions();
    await flushPromises();

    const queryString = decodeURIComponent(requestUrl.split('?')[1] || '');
    assert.ok(queryString.includes('company=cafe'));
    assert.strictEqual(queryString.includes('[object Object]'), false);
  });

  it('skips object filters without supported scalar keys', async function () {
    let requestUrl = '';
    const create = loadSmartSelect({
      fetch: (url) => {
        requestUrl = url;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) });
      },
    });
    const component = create({
      doctype: 'naming_series',
      name: 'naming_series_id',
      minChars: 1,
      filters: {
        company: { code: 'cafe' },
        unsupported: { label: 'Not allowed as scalar' },
      },
    });

    component.search = 'caf';
    component.fetchOptions();
    await flushPromises();

    const queryString = decodeURIComponent(requestUrl.split('?')[1] || '');
    assert.ok(queryString.includes('company=cafe'));
    assert.strictEqual(queryString.includes('unsupported='), false);
  });

  it('preserves array filters and appends each value', async function () {
    let requestUrl = '';
    const create = loadSmartSelect({
      fetch: (url) => {
        requestUrl = url;
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ results: [] }) });
      },
    });
    const component = create({
      doctype: 'account',
      name: 'account',
      minChars: 1,
      filters: {
        company: 'cafe',
        account_type: ['asset', 'expense'],
      },
    });

    component.search = 'ca';
    component.fetchOptions();
    await flushPromises();

    const queryString = decodeURIComponent(requestUrl.split('?')[1] || '');
    assert.ok(queryString.includes('account_type=asset'));
    assert.ok(queryString.includes('account_type=expense'));
  });
});
