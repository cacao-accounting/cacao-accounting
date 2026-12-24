// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2025 - 2026 William Jose MORENO Reyes

const assert = require('assert');
const { execFileSync } = require('child_process');
const path = require('path');

const nativeSetTimeout = globalThis.setTimeout;
const nativeClearTimeout = globalThis.clearTimeout;

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function loadTransactionForm() {
  const listeners = {};
  let transactionFormFactory = null;
  const scheduledTimeouts = new Map();
  let nextTimeoutId = 1;

  globalThis.window = {
    crypto: {
      randomUUID: () => 'uuid-test',
    },
  };

  globalThis.document = {
    addEventListener: (event, callback) => {
      listeners[event] = callback;
    },
    querySelector: () => null,
    getElementById: () => null,
  };

  globalThis.bootstrap = {
    Modal: {
      getOrCreateInstance: () => ({
        show() {},
        hide() {},
      }),
    },
  };

  globalThis.Alpine = {
    data: (name, factory) => {
      if (name === 'transactionForm') transactionFormFactory = factory;
    },
  };

  globalThis.setTimeout = (callback) => {
    const timeoutId = nextTimeoutId;
    nextTimeoutId += 1;
    scheduledTimeouts.set(timeoutId, callback);
    return timeoutId;
  };

  globalThis.clearTimeout = (timeoutId) => {
    scheduledTimeouts.delete(timeoutId);
  };

  const modulePath = require.resolve('../js/transaction-form.js');
  delete require.cache[modulePath];
  require(modulePath);
  listeners['alpine:init']();

  const create = function create(config) {
    return transactionFormFactory(config);
  };
  create.runNextTimeout = function runNextTimeout() {
    const next = scheduledTimeouts.entries().next().value;
    if (!next) return false;
    const [timeoutId, callback] = next;
    scheduledTimeouts.delete(timeoutId);
    callback();
    return true;
  };
  create.pendingTimeoutCount = () => scheduledTimeouts.size;
  return create;
}

describe('transaction-form', function () {
  afterEach(function () {
    delete globalThis.window;
    delete globalThis.document;
    delete globalThis.bootstrap;
    delete globalThis.Alpine;
    delete globalThis.ExcelJS;
    delete globalThis.fetch;
    delete globalThis.__CACAO_CURRENCY_DECIMALS__;
    globalThis.setTimeout = nativeSetTimeout;
    globalThis.clearTimeout = nativeClearTimeout;
  });

  it('returns default visible columns for transactional forms', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    component.init();

    assert.deepStrictEqual(
      component.visibleColumns.map((column) => column.field),
      ['item_code', 'item_name', 'uom', 'qty', 'rate', 'amount']
    );
    assert.strictEqual(component.lines.length, 1);
  });

  it('locks company and currency for document flow forms', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_quotation',
      initialSourceType: 'purchase_request',
      initialHeader: { company: 'cacao', currency: 'NIO' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    component.init();

    assert.strictEqual(component.isFlowFieldLocked('company'), true);
    assert.strictEqual(component.isFlowFieldLocked('currency'), true);
    assert.strictEqual(component.isFlowFieldLocked('naming_series'), false);
  });

  it('prevents submit while source lines are loading or missing', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_quotation',
      initialSourceType: 'purchase_request',
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();

    const loadingEvent = { prevented: false, preventDefault() { this.prevented = true; } };
    component.sourceHydrationPending = true;
    component.prepareSubmit(loadingEvent);
    assert.strictEqual(loadingEvent.prevented, true);

    const emptyEvent = { prevented: false, preventDefault() { this.prevented = true; } };
    component.sourceHydrationPending = false;
    component.prepareSubmit(emptyEvent);
    assert.strictEqual(emptyEvent.prevented, true);
  });

  it('accepts a purchase transaction currency when the generic currency field is absent', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_order',
      initialHeader: { transaction_currency: 'NIO' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();

    const event = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(event);

    assert.strictEqual(event.prevented, false);
    assert.strictEqual(component.submitError, '');
  });

  it('synchronizes selected currency from the submitted hidden input before validation', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'inventory.stock_entry',
      initialHeader: { currency: '' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.$root = {
      querySelector(selector) {
        return selector === '[name="currency"]' ? { value: 'NIO' } : null;
      },
    };

    const event = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(event);

    assert.strictEqual(event.prevented, false);
    assert.strictEqual(component.header.currency, 'NIO');
  });

  it('preserves a selected item code from its hidden smart-select input on submit', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'inventory.stock_entry',
      requiresLines: true,
      initialHeader: { currency: 'NIO' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.$root = {
      querySelector(selector) {
        if (selector === '[name="item_code_0"]') {
          return { value: 'ITEM-000001', dispatchEvent() {} };
        }
        return null;
      },
    };

    const event = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(event);

    assert.strictEqual(event.prevented, false);
    assert.strictEqual(component.lines[0].item_code, 'ITEM-000001');
  });

  it('omits zero-quantity lines from the submitted grid on returns', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_receipt',
      allowZeroQty: true,
      initialHeader: { currency: 'NIO' },
      items: [],
      uoms: [],
      defaultRows: 2,
    });
    component.init();
    component.lines[0].item_code = 'ITEM-A';
    component.lines[0].qty = '0';
    component.lines[1].item_code = 'ITEM-B';
    component.lines[1].qty = '5';
    const inputs = {
      item_code_0: { value: 'ITEM-A', dispatchEvent() {} },
      qty_0: { value: '0', dispatchEvent() {} },
      item_code_1: { value: 'ITEM-B', dispatchEvent() {} },
      qty_1: { value: '5', dispatchEvent() {} },
    };
    component.$root = {
      querySelector(selector) {
        const match = selector.match(/\[name="([^"]+)"\]/);
        return match ? inputs[match[1]] || null : null;
      },
    };

    component.syncLineInputs();

    assert.strictEqual(inputs.item_code_0.value, '');
    assert.strictEqual(inputs.qty_0.value, '');
    assert.strictEqual(inputs.item_code_1.value, 'ITEM-B');
    assert.strictEqual(inputs.qty_1.value, '5');
  });

  it('sends the purchase transaction currency to the fiscal preview', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'cacao', transaction_currency: 'USD' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    assert.strictEqual(component.buildFiscalPayload().currency, 'USD');

    component.header.transaction_currency = 'EUR';

    assert.strictEqual(component.buildFiscalPayload().currency, 'EUR');
  });

  it('uses the real credit note type for the fiscal preview', function () {
    const create = loadTransactionForm();
    for (const [formKey, documentType] of [
      ['purchases.purchase_invoice', 'purchase_credit_note'],
      ['sales.sales_invoice', 'sales_credit_note'],
    ]) {
      const component = create({
        formKey,
        documentType,
        initialHeader: { company: 'cacao', currency: 'NIO' },
        items: [],
        uoms: [],
        defaultRows: 1,
      });

      assert.strictEqual(component.documentType(), documentType);
      assert.strictEqual(component.supportsFiscalPreview(), true);
      assert.strictEqual(component.buildFiscalPayload().document_type, documentType);
    }
  });

  it('preserves a manually entered amount for value-only inventory adjustments', function () {
    const create = loadTransactionForm();
    const component = create({
      allowManualAmount: true,
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    const line = component.lines[0];
    line.qty = 0;
    line.rate = 100;
    line.amount = 25;

    component.calcAmount(line);

    assert.strictEqual(line.amount, '25');
  });

  it('always returns all default columns regardless of config', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_order',
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    assert.strictEqual(component.visibleColumns.length, 6);
    assert.strictEqual(component.visibleColumns[0].field, 'item_code');
    assert.strictEqual(component.visibleColumns[1].field, 'item_name');
    assert.strictEqual(component.visibleColumns[2].field, 'uom');
    assert.strictEqual(component.visibleColumns[3].field, 'qty');
    assert.strictEqual(component.visibleColumns[4].field, 'rate');
    assert.strictEqual(component.visibleColumns[5].field, 'amount');
  });

  it('hides price columns when pricing is disabled', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'inventory.stock_entry',
      showPricing: false,
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    const fields = component.preferences.columns.map((column) => column.field);
    assert.strictEqual(fields.includes('rate'), true);
    assert.strictEqual(fields.includes('amount'), true);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'rate'), false);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'amount'), false);
  });

  it('hides pricing for restricted PO sourcing while keeping manual entry visible', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_receipt',
      showPricing: true,
      showPricingForManual: true,
      hidePricingForSourceTypes: ['purchase_order', 'purchase_receipt'],
      sourcePricingFromApi: true,
      availableSourceTypes: [{ value: 'purchase_order', label: 'Orden de compra' }],
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    component.updateSourcePricingVisibility('purchase_order');
    assert.strictEqual(component.showPricing, false);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'rate'), false);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'amount'), false);

    component.updateSourcePricingVisibility('');
    assert.strictEqual(component.showPricing, true);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'rate'), true);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'amount'), true);

    component.updateSourcePricingVisibility('purchase_order', true);
    assert.strictEqual(component.showPricing, false);
    component.updateSourcePricingVisibility('purchase_order', false);
    assert.strictEqual(component.showPricing, true);
    component.updateSourcePricingVisibility('purchase_receipt');
    assert.strictEqual(component.showPricing, false);
  });

  it('adds the discount column when line discounts are enabled', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_order',
      enableLineDiscounts: true,
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    const discount = component.preferences.columns.find((column) => column.field === 'discount_percentage');
    assert.ok(discount);
    assert.strictEqual(discount.visible, true);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'discount_percentage'), true);
  });

  it('appends custom config columns but never the warehouse column', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_order',
      columns: [
        { field: 'warehouse', label: 'Almacén', visible: true, width: 2 },
        { field: 'custom_note', label: 'Nota', visible: true, width: 2 },
      ],
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    const fields = component.preferences.columns.map((column) => column.field);
    assert.strictEqual(fields.includes('custom_note'), true);
    assert.strictEqual(fields.includes('warehouse'), false);
  });

  it('keeps required default columns visible even when config hides them', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_order',
      columns: [{ field: 'item_code', visible: false, width: 4 }],
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    const itemCode = component.preferences.columns.find((column) => column.field === 'item_code');
    assert.strictEqual(itemCode.required, true);
    assert.strictEqual(itemCode.visible, true);
    assert.strictEqual(itemCode.width, 4);
  });

  it('keeps warehouse at the header level instead of the line grid', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_order',
      columns: [{ field: 'warehouse', label: 'Almacén', visible: true, width: 2 }],
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();

    assert.strictEqual(component.preferences.columns.some((column) => column.field === 'warehouse'), false);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'warehouse'), false);
    assert.strictEqual(component.header.warehouse, '');
  });

  it('keeps the configured line warehouse column when enabled', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_order',
      showLineWarehouse: true,
      columns: [{ field: 'warehouse', label: 'Almacén', visible: true, width: 2 }],
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    const warehouse = component.preferences.columns.find((column) => column.field === 'warehouse');
    assert.ok(warehouse);
    assert.strictEqual(warehouse.visible, true);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'warehouse'), true);
  });

  it('keeps lot and serial inputs in the detail modal instead of the inline grid', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'inventory.stock_entry',
      enableBatchSerial: true,
      initialHeader: { currency: 'NIO' },
      items: [{ code: 'LOT-ITEM', name: 'Artículo con lote', uom: 'UND', has_batch: true }],
      uoms: [{ code: 'UND', name: 'Unidad' }],
      defaultRows: 1,
    });
    component.init();
    const line = component.lines[0];
    line.item_code = 'LOT-ITEM';
    component.onItemChange(line);

    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'batch_id'), false);
    assert.strictEqual(component.visibleColumns.some((column) => column.field === 'serial_no'), false);
    const event = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(event);
    assert.strictEqual(event.prevented, true);
    assert.strictEqual(component.submitError, 'El item LOT-ITEM requiere lote.');
  });

  it('accepts a typed batch number as the line batch', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'inventory.stock_entry',
      initialHeader: { currency: 'NIO' },
      items: [{ code: 'LOT-ITEM', name: 'Artículo con lote', uom: 'UND', has_batch: true }],
      uoms: [{ code: 'UND', name: 'Unidad' }],
      defaultRows: 1,
    });
    component.init();
    const line = component.lines[0];
    line.item_code = 'LOT-ITEM';
    component.onItemChange(line);
    line.batch_no = 'LOTE-001';

    const event = { prevented: false, preventDefault() { this.prevented = true; } };
    component.prepareSubmit(event);

    assert.strictEqual(event.prevented, false);
    assert.strictEqual(component.submitError, '');
  });

  it('keeps required batch and serial status visible in the modal for tracked items', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'inventory.stock_entry',
      items: [{ code: 'LOT-ITEM', name: 'Artículo con lote', uom: 'UND', has_batch: true, has_serial_no: true }],
      uoms: [{ code: 'UND', name: 'Unidad' }],
      defaultRows: 1,
    });
    component.init();

    const line = component.lines[0];
    line.item_code = 'LOT-ITEM';
    line.batch_id = 'BATCH-001';
    line.serial_no = 'SER-001';
    const normalized = component.normalizeLine(line);

    assert.strictEqual(normalized.has_batch, true);
    assert.strictEqual(normalized.has_serial_no, true);
    assert.strictEqual(Boolean(normalized.batch_id), true);
    assert.strictEqual(Boolean(normalized.serial_no), true);
  });

  it('filters unit options based on the selected item and keeps the selected unit valid', function () {
    const create = loadTransactionForm();
    const component = create({
      items: [
        { code: 'ITEM-001', name: 'Caja de cacao', uom: 'UND', allowed_uoms: ['UND', 'CAJA'] },
        { code: 'ITEM-002', name: 'Servicio logístico', uom: 'SERV' },
      ],
      uoms: [
        { code: 'UND', name: 'Unidad' },
        { code: 'CAJA', name: 'Caja' },
        { code: 'SERV', name: 'Servicio' },
      ],
      defaultRows: 1,
    });

    component.init();
    const line = component.lines[0];
    line.item_code = 'ITEM-001';

    component.onItemChange(line);

    assert.strictEqual(line.item_name, 'Caja de cacao');
    assert.strictEqual(line.uom, 'UND');
    assert.deepStrictEqual(component.getLineUoms(line).map((uom) => uom.code), ['UND', 'CAJA']);

    line.uom = 'CAJA';
    line.item_code = 'ITEM-002';
    component.onItemChange(line);

    assert.strictEqual(line.item_name, 'Servicio logístico');
    assert.strictEqual(line.uom, 'SERV');
    assert.deepStrictEqual(component.getLineUoms(line).map((uom) => uom.code), ['SERV']);
  });

  it('preserves edited source quantities when importing lines', function () {
    const create = loadTransactionForm();
    const component = create({
      items: [{ code: 'ITEM-001', name: 'Caja de cacao', uom: 'UND' }],
      uoms: [{ code: 'UND', name: 'Unidad' }],
      defaultRows: 1,
    });

    component.init();
    component.sourceItems = [
      {
        selected: true,
        item_code: 'ITEM-001',
        item_name: 'Caja de cacao',
        qty: 2.5,
        pending_qty: 10,
        uom: 'UND',
        rate: 4,
        source_type: 'purchase_order',
        source_id: 'PO-001',
        source_item_id: 'PO-ROW-001',
      },
    ];

    component.applySource();

    assert.strictEqual(component.lines.length, 1);
    assert.strictEqual(component.lines[0].qty, '2.5');
    assert.strictEqual(component.lines[0].amount, '10');
  });

  it('matches required template headers and aliases when parsing pasted imports', function () {
    const create = loadTransactionForm();
    const component = create({
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    component.init();
    component.importModal.schema = {
      columns: [
        { key: 'item_code', label: 'Artículo', aliases: ['item'] },
        { key: 'quantity', label: 'Cantidad', aliases: ['qty'] },
      ],
    };
    component.importModal.pastedText = 'Artículo *\tqty\nITEM-001\t2\n\t\n';

    component.parsePastedText();

    assert.deepStrictEqual(component.importModal.parsedRows, [
      { item_code: 'ITEM-001', quantity: '2' },
    ]);
  });

  it('blocks pasted imports when two headers map to the same schema column', function () {
    const create = loadTransactionForm();
    const component = create({ items: [], uoms: [], defaultRows: 1 });

    component.init();
    component.importModal.schema = {
      columns: [
        { key: 'item_code', label: 'Artículo', aliases: ['item'] },
        { key: 'quantity', label: 'Cantidad', aliases: ['qty'] },
      ],
    };
    component.importModal.pastedText = 'item_code\titem_code\tquantity\nITEM-A\tITEM-B\t2';

    component.parsePastedText();

    assert.deepStrictEqual(component.importModal.parsedRows, []);
    assert.strictEqual(component.importModal.errors.length, 1);
    assert.strictEqual(component.importModal.errors[0].field, 'item_code');
    assert.match(component.importModal.errors[0].message, /duplicado/i);
  });

  it('keeps existing rows intact when appending imported lines', function () {
    const create = loadTransactionForm();
    const component = create({
      items: [{ code: 'ITEM-001', name: 'Caja de cacao', uom: 'UND' }],
      uoms: [{ code: 'UND', name: 'Unidad' }],
      defaultRows: 0,
      initialLines: [{ item_code: 'MANUAL-001', item_name: 'Manual', qty: 3, rate: 5, amount: 15 }],
    });

    component.init();
    component.importModal.doctype = 'purchase_request';
    component.importModal.isValidated = true;
    component.importModal.parsedRows = [
      { item_code: 'ITEM-001', item_name: 'Caja de cacao', description: 'Detalle importado', quantity: 2, uom: 'UND' },
    ];

    component.insertImportedLines();

    assert.strictEqual(component.lines.length, 2);
    assert.strictEqual(component.lines[0].item_code, 'MANUAL-001');
    assert.strictEqual(component.lines[0].item_name, 'Manual');
    assert.strictEqual(component.lines[0].qty, '3');
    assert.strictEqual(component.lines[0].rate, '5');
    assert.strictEqual(component.lines[0].amount, '15');
    assert.strictEqual(component.lines[1].item_code, 'ITEM-001');
    assert.strictEqual(component.lines[1].qty, '2');
    assert.strictEqual(component.lines[1].description, 'Detalle importado');
    assert.strictEqual(component.buildFiscalPayload().lines[1].description, 'Detalle importado');
  });

  it('keeps imported description for operational types without a destination column', function () {
    const create = loadTransactionForm();
    const component = create({
      items: [{ code: 'ITEM-002', name: 'Servicio', uom: 'UND' }],
      uoms: [{ code: 'UND', name: 'Unidad' }],
      defaultRows: 1,
    });

    component.init();
    component.importModal.doctype = 'sales_order';
    component.importModal.isValidated = true;
    component.importModal.parsedRows = [
      { item_code: 'ITEM-002', item_name: 'Servicio', description: 'Alcance solicitado', quantity: 1, uom: 'UND' },
    ];

    component.insertImportedLines();

    assert.strictEqual(component.lines[0].description, 'Alcance solicitado');
    assert.strictEqual(component.buildFiscalPayload().lines[0].description, 'Alcance solicitado');
  });

  it('enables line import for operational doctypes', function () {
    const create = loadTransactionForm();
    [
      'purchases.purchase_request',
      'purchases.purchase_quotation',
      'purchases.supplier_quotation',
      'purchases.purchase_order',
      'purchases.purchase_receipt',
      'purchases.purchase_invoice',
      'sales.sales_request',
      'sales.sales_quotation',
      'sales.sales_order',
      'sales.delivery_note',
      'sales.sales_invoice',
      'inventory.stock_entry',
    ].forEach((formKey) => {
      const supported = create({
        formKey,
        items: [],
        uoms: [],
        defaultRows: 1,
      });
      supported.init();
      assert.strictEqual(supported.supportsLineImport(), true, formKey);
    });

    const unsupported = create({
      formKey: 'sales.customer',
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    unsupported.init();
    assert.strictEqual(unsupported.supportsLineImport(), false);
  });

  it('adds same-document update sources to operational doctypes', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_order',
      items: [],
      uoms: [],
      defaultRows: 1,
      availableSourceTypes: [
        { value: 'purchase_request', label: 'Solicitud de Compra' },
      ],
    });
    component.init();

    assert.deepStrictEqual(
      component.availableSourceTypes.map((sourceType) => sourceType.value),
      ['purchase_order', 'purchase_request']
    );

    const firstDocument = create({
      formKey: 'sales.sales_request',
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    firstDocument.init();
    assert.deepStrictEqual(
      firstDocument.availableSourceTypes.map((sourceType) => sourceType.value),
      ['sales_request']
    );
  });

  it('limits configured purchase receipt selection to one source document', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialSourceType: 'purchase_receipt',
      singleSourceDocumentTypes: ['purchase_receipt'],
    });
    component.sourceDocuments = [
      { source_id: 'PR-1', selected: true },
      { source_id: 'PR-2', selected: false },
    ];

    assert.strictEqual(component.singleSourceDocumentSelectionActive(), true);
    assert.strictEqual(component.isSourceDocumentSelectionDisabled(component.sourceDocuments[0]), false);
    assert.strictEqual(component.isSourceDocumentSelectionDisabled(component.sourceDocuments[1]), true);
    component.sourceDocuments = [
      { source_id: 'PR-1', selected: false },
      { source_id: 'PR-2', selected: false },
    ];
    component.lines = [{ source_type: 'purchase_receipt', source_id: 'PR-1' }];
    assert.strictEqual(component.isSourceDocumentSelectionDisabled(component.sourceDocuments[1]), true);
    component.searchCriteria.source_type = 'purchase_order';
    assert.strictEqual(component.isSourceDocumentSelectionDisabled(component.sourceDocuments[1]), false);
  });

  it('opens line detail with existing analytical values and saves edits back to the row', function () {
    const create = loadTransactionForm();
    const component = create({
      items: [],
      uoms: [],
      defaultRows: 1,
      initialLines: [
        {
          item_code: 'ITEM-001',
          item_name: 'Caja de cacao',
          qty: 1,
          rate: 10,
          account: 'expense-cacao',
          cost_center: 'main-cc',
          unit: 'north',
          project: 'launch',
          remarks: 'Original',
        },
      ],
    });

    component.init();
    component.openDetails(0);

    assert.strictEqual(component.modalLine.account, 'expense-cacao');
    assert.strictEqual(component.modalLine.cost_center, 'main-cc');
    assert.strictEqual(component.modalLine.unit, 'north');
    assert.strictEqual(component.modalLine.project, 'launch');

    component.modalLine.account = 'inventory-cacao';
    component.modalLine.remarks = 'Updated';
    component.saveModalLine();

    assert.strictEqual(component.lines[0].account, 'inventory-cacao');
    assert.strictEqual(component.lines[0].remarks, 'Updated');
    assert.strictEqual(component.lines[0].amount, '10');
  });

  it('skips fiscal preview calls for document types outside the fiscal matrix', async function () {
    const create = loadTransactionForm();
    let called = false;
    globalThis.fetch = async () => {
      called = true;
      throw new Error('unexpected preview call');
    };
    const component = create({
      formKey: 'sales.sales_quotation',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'cacao' },
    });

    component.init();
    await component.fetchTaxPreview();

    assert.strictEqual(component.supportsFiscalPreview(), false);
    assert.strictEqual(called, false);
    assert.strictEqual(component.taxCharges.error, '');
  });

  it('reports fiscal preview fetch failures through the shared error handler', async function () {
    const create = loadTransactionForm();
    const warnings = [];
    const originalWarn = console.warn;
    console.warn = (...args) => warnings.push(args);
    globalThis.fetch = async () => {
      throw new Error('preview down');
    };

    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'cacao' },
    });

    component.init();
    await component.fetchTaxPreview();

    console.warn = originalWarn;
    assert.strictEqual(component.taxCharges.error, 'No se pudo calcular.');
    assert.strictEqual(component.taxCharges.loading, false);
    assert.strictEqual(warnings.length, 1);
  });

  it('drops stale calculated tax lines after a failed preview and preserves manual lines', async function () {
    const create = loadTransactionForm();
    globalThis.fetch = async () => ({
      ok: false,
      status: 422,
      json: () => Promise.resolve({ errors: ['Circular dependency detected in tax rules.'] }),
    });
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'cacao', currency: 'NIO' },
      initialLines: [{ item_code: 'ITEM-001', item_name: 'Caja', qty: 1, rate: 100 }],
    });

    component.init();
    component.taxCharges.profile = { name: 'Previous profile' };
    component.taxCharges.summary = { subtotal: '100', document_tax_total: '15', grand_total: '115' };
    component.taxCharges.lines = [
      { concept: 'Old computed tax', amount: 15, manual: false },
      { concept: 'Manual freight', amount: 3, manual: true, type: 'charge', base_amount: 40 },
    ];

    await component.fetchTaxPreview();

    assert.strictEqual(component.taxCharges.error, 'Circular dependency detected in tax rules.');
    assert.strictEqual(component.taxCharges.profile, null);
    assert.deepStrictEqual(component.taxCharges.lines.map((line) => line.concept), ['Manual freight']);
    assert.strictEqual(component.taxCharges.summary.document_tax_total, '3');
    assert.strictEqual(component.taxCharges.summary.grand_total, '103');
    assert.strictEqual(component.taxCharges.loading, false);
    assert.deepStrictEqual(component.mapTaxLinesToPayload().map((line) => line.concept), ['Manual freight']);
    assert.strictEqual(component.mapTaxLinesToPayload()[0].base_amount, '40');
  });

  it('adds manual tax or charge lines and updates fiscal totals', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'cacao' },
      initialLines: [{ item_code: 'ITEM-001', item_name: 'Caja de cacao', qty: 2, rate: 50 }],
    });

    component.init();
    component.addTaxLine();
    component.taxCharges.modalLine.concept = 'Flete';
    component.taxCharges.modalLine.type = 'charge';
    component.taxCharges.modalLine.amount = 12.5;
    component.taxCharges.modalLine.accounting_treatment = 'capitalizable_inventory_cost';
    component.saveTaxLineModal();

    assert.strictEqual(component.taxCharges.lines.length, 1);
    assert.strictEqual(component.taxCharges.lines[0].manual, true);
    assert.strictEqual(component.taxCharges.lines[0].concept, 'Flete');
    assert.strictEqual(component.taxCharges.lines[0].affects_inventory, true);
    assert.strictEqual(component.taxCharges.summary.document_tax_total, '12.5');
    assert.strictEqual(component.taxCharges.summary.capitalizable_tax_total, '12.5');
    assert.strictEqual(component.grandTotal, '112.5');

    const payload = component.buildFiscalPayload();
    assert.strictEqual(payload.tax_lines[0].manual, true);
    assert.strictEqual(payload.tax_lines[0].allocation_method, 'by_value');
    assert.strictEqual(payload.tax_lines[0].affects_inventory, true);
  });

  it('derives inventory impact from treatment and ignores stale checkbox data', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    const line = component.normalizeTaxLine({
      manual: true,
      accounting_treatment: 'expense',
      affects_inventory: true,
      amount: 10,
    });

    assert.strictEqual(line.affects_inventory, false);
    line.accounting_treatment = 'capitalizable_inventory_cost';
    component.syncTaxTreatment(line);
    assert.strictEqual(line.affects_inventory, true);
  });

  it('reports import validation fetch failures through the shared error handler', async function () {
    const create = loadTransactionForm();
    const warnings = [];
    const originalWarn = console.warn;
    console.warn = (...args) => warnings.push(args);
    globalThis.fetch = async () => {
      throw new Error('validation down');
    };

    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    component.init();
    component.importModal.doctype = 'purchase_invoice';
    component.importModal.schema = { columns: [] };
    component.importModal.parsedRows = [{ item_code: 'ITEM-001' }];

    await component.validateImport();

    console.warn = originalWarn;
    assert.strictEqual(component.importModal.validating, false);
    assert.deepStrictEqual(component.importModal.errors, [{ message: 'Error de conexión al validar.' }]);
    assert.strictEqual(warnings.length, 1);
  });

  it('ignores an old import validation response after rows change', async function () {
    const oldRequest = deferred();
    globalThis.fetch = () => oldRequest.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
    });

    component.init();
    component.importModal.doctype = 'purchase_invoice';
    component.importModal.schema = { columns: [{ key: 'item_code', label: 'Artículo' }] };
    component.importModal.parsedRows = [{ item_code: 'OLD' }];
    const pending = component.validateImport();

    component.importModal.pastedText = 'Artículo\nNEW';
    component.onPasteAreaInput();
    oldRequest.resolve({ ok: true, json: () => Promise.resolve({ valid: true, rows: [{ item_code: 'OLD' }] }) });
    await pending;

    assert.strictEqual(component.importModal.isValidated, false);
    assert.deepStrictEqual(component.importModal.parsedRows, [{ item_code: 'NEW' }]);
  });

  it('does not apply an old sales catalog price after pricing context changes', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    globalThis.fetch = () => requests.shift().promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'COMP', party: 'CUSTOMER-A', currency: 'USD', posting_date: '2026-10-28' },
    });
    const line = component.newLine();
    line.item_code = 'ITEM-001';
    line.uom = 'EA';
    component.lines = [line];

    const oldPrice = component.refreshCatalogPrice(line);
    component.header.party = 'CUSTOMER-B';
    const newPrice = component.refreshCatalogPrice(line);
    newRequest.resolve({ ok: true, json: () => Promise.resolve({ price: '80', price_list_name: 'B', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }) });
    await newPrice;
    oldRequest.resolve({ ok: true, json: () => Promise.resolve({ price: '100', price_list_name: 'A', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }) });
    await oldPrice;

    assert.strictEqual(line.rate, '80');
    assert.strictEqual(line.price_list_name, 'B');
  });

  it('includes the document currency and ignores a catalog price for a previous currency', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    const urls = [];
    globalThis.fetch = (url) => {
      urls.push(url);
      return requests.shift().promise;
    };
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'COMP', party: 'CUSTOMER-A', currency: 'USD', posting_date: '2026-10-28' },
    });
    const line = component.newLine();
    line.item_code = 'ITEM-001';
    line.uom = 'EA';
    component.lines = [line];

    const oldPrice = component.refreshCatalogPrice(line);
    component.header.currency = 'EUR';
    const newPrice = component.refreshCatalogPrice(line);
    newRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ price: '90', price_list_name: 'EUR', price_list_currency: 'USD', transaction_currency: 'EUR', exchange_rate: '0.9' }),
    });
    await newPrice;
    oldRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ price: '100', price_list_name: 'USD', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }),
    });
    await oldPrice;

    assert.strictEqual(line.rate, '90');
    assert.strictEqual(new URL(urls[0], 'http://localhost').searchParams.get('currency'), 'USD');
    assert.strictEqual(new URL(urls[1], 'http://localhost').searchParams.get('currency'), 'EUR');
  });

  it('refreshes catalog prices and clears the previous currency rate when the currency changes', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    const urls = [];
    globalThis.fetch = (url) => {
      urls.push(url);
      return requests.shift().promise;
    };
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      initialHeader: { company: 'COMP', party: 'CUSTOMER-A', currency: 'USD', posting_date: '2026-10-28' },
      initialLines: [{ item_code: 'ITEM-001', item_name: 'Cacao', qty: 1, uom: 'EA', rate: 0 }],
    });
    const watchers = {};
    component.$watch = (expression, callback) => {
      watchers[expression] = callback;
    };
    component.init();
    const line = component.lines[0];

    assert.strictEqual(typeof watchers['header.currency'], 'function');
    const initialLookup = component.refreshCatalogPrice(line);
    oldRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ price: '100', price_list_name: 'USD list', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }),
    });
    await initialLookup;
    assert.strictEqual(line.rate, '100');

    component.header.currency = 'EUR';
    watchers['header.currency']();
    assert.strictEqual(line.rate, '0');
    assert.strictEqual(line.price_list_name, '');

    newRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ price: '92', price_list_name: 'EUR list', price_list_currency: 'USD', transaction_currency: 'EUR', exchange_rate: '0.92' }),
    });
    await new Promise((resolve) => setImmediate(resolve));

    assert.strictEqual(line.rate, '92');
    assert.strictEqual(line.price_list_name, 'EUR list');
    assert.strictEqual(new URL(urls[0], 'http://localhost').searchParams.get('currency'), 'USD');
    assert.strictEqual(new URL(urls[1], 'http://localhost').searchParams.get('currency'), 'EUR');
  });

  it('does not keep a catalog rate when the new currency has no exchange rate', async function () {
    const responses = [
      {
        ok: true,
        json: () => Promise.resolve({ price: '100', price_list_name: 'USD list', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }),
      },
      { ok: false, json: () => Promise.resolve({ error: 'No hay tasa de cambio vigente para la fecha.' }) },
    ];
    globalThis.fetch = () => responses.shift();
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      initialHeader: { company: 'COMP', party: 'CUSTOMER-A', currency: 'USD', posting_date: '2026-10-28' },
      initialLines: [{ item_code: 'ITEM-001', item_name: 'Cacao', qty: 1, uom: 'EA', rate: 0 }],
    });
    const watchers = {};
    component.$watch = (expression, callback) => {
      watchers[expression] = callback;
    };
    component.init();
    const line = component.lines[0];

    await component.refreshCatalogPrice(line);
    assert.strictEqual(line.rate, '100');

    component.header.currency = 'EUR';
    watchers['header.currency']();
    await new Promise((resolve) => setImmediate(resolve));

    assert.strictEqual(line.rate, '0');
    assert.strictEqual(line.price_list_name, '');
  });

  it('keeps a manually edited rate when the catalog lookup for a new currency is pending', async function () {
    const responses = [
      {
        ok: true,
        json: () => Promise.resolve({ price: '100', price_list_name: 'USD list', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }),
      },
    ];
    const pending = deferred();
    globalThis.fetch = () => responses.shift() || pending.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      initialHeader: { company: 'COMP', party: 'CUSTOMER-A', currency: 'USD', posting_date: '2026-10-28' },
      initialLines: [{ item_code: 'ITEM-001', item_name: 'Cacao', qty: 1, uom: 'EA', rate: 0 }],
    });
    const watchers = {};
    component.$watch = (expression, callback) => {
      watchers[expression] = callback;
    };
    component.init();
    const line = component.lines[0];

    await component.refreshCatalogPrice(line);
    line.rate = 75;
    component.onRateInput(line);
    component.header.currency = 'EUR';
    watchers['header.currency']();
    await new Promise((resolve) => setImmediate(resolve));

    assert.strictEqual(line.rate, '75');
  });

  it('keeps the applied catalog marker after saving the line detail modal', async function () {
    const applied = deferred();
    globalThis.fetch = () => applied.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      initialHeader: { company: 'COMP', party: 'CUSTOMER-A', currency: 'USD', posting_date: '2026-10-28' },
      initialLines: [{ item_code: 'ITEM-001', item_name: 'Cacao', qty: 1, uom: 'EA', rate: 0 }],
    });
    const watchers = {};
    component.$watch = (expression, callback) => {
      watchers[expression] = callback;
    };
    component.init();
    const lookup = component.refreshCatalogPrice(component.lines[0]);
    applied.resolve({
      ok: true,
      json: () => Promise.resolve({ price: '100', price_list_name: 'USD list', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }),
    });
    await lookup;
    assert.strictEqual(component.lines[0].rate, '100');

    component.openDetails(0);
    component.saveModalLine();
    component.header.currency = 'EUR';
    watchers['header.currency']();
    await new Promise((resolve) => setImmediate(resolve));

    assert.strictEqual(component.lines[0].rate, '0');
    assert.strictEqual(component.lines[0].price_list_name, '');
  });

  it('keeps the applied catalog marker when a line is duplicated', async function () {
    const applied = deferred();
    globalThis.fetch = () => applied.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      initialHeader: { company: 'COMP', party: 'CUSTOMER-A', currency: 'USD', posting_date: '2026-10-28' },
      initialLines: [{ item_code: 'ITEM-001', item_name: 'Cacao', qty: 1, uom: 'EA', rate: 0 }],
    });
    const watchers = {};
    component.$watch = (expression, callback) => {
      watchers[expression] = callback;
    };
    component.init();
    const lookup = component.refreshCatalogPrice(component.lines[0]);
    applied.resolve({
      ok: true,
      json: () => Promise.resolve({ price: '100', price_list_name: 'USD list', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }),
    });
    await lookup;
    component.duplicateRow(0);
    assert.strictEqual(component.lines.length, 2);

    component.header.currency = 'EUR';
    watchers['header.currency']();
    await new Promise((resolve) => setImmediate(resolve));

    assert.strictEqual(component.lines[0].rate, '0');
    assert.strictEqual(component.lines[1].rate, '0');
  });

  it('clears a catalog price seeded with the initial lines when the currency changes', async function () {
    globalThis.fetch = async () => ({ ok: false, json: async () => ({ error: 'sin tasa' }) });
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      initialHeader: { company: 'COMP', party: 'CUSTOMER-A', currency: 'USD', posting_date: '2026-10-28' },
      initialLines: [{ item_code: 'ITEM-001', item_name: 'Cacao', qty: 1, uom: 'EA', rate: 100, price_list_name: 'USD list' }],
    });
    const watchers = {};
    component.$watch = (expression, callback) => {
      watchers[expression] = callback;
    };
    component.init();

    component.header.currency = 'EUR';
    watchers['header.currency']();
    await new Promise((resolve) => setImmediate(resolve));

    assert.strictEqual(component.lines[0].rate, '0');
    assert.strictEqual(component.lines[0].price_list_name, '');
  });

  it('preserves a manual rate equal to the applied catalog rate after editing it', async function () {
    const applied = deferred();
    globalThis.fetch = () => applied.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      initialHeader: { company: 'COMP', party: 'CUSTOMER-A', currency: 'USD', posting_date: '2026-10-28' },
      initialLines: [{ item_code: 'ITEM-001', item_name: 'Cacao', qty: 1, uom: 'EA', rate: 0 }],
    });
    const watchers = {};
    component.$watch = (expression, callback) => {
      watchers[expression] = callback;
    };
    component.init();
    const lookup = component.refreshCatalogPrice(component.lines[0]);
    applied.resolve({
      ok: true,
      json: () => Promise.resolve({ price: '100', price_list_name: 'USD list', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }),
    });
    await lookup;

    component.lines[0].rate = 100;
    component.onRateInput(component.lines[0]);
    component.header.currency = 'EUR';
    watchers['header.currency']();
    await new Promise((resolve) => setImmediate(resolve));

    assert.strictEqual(component.lines[0].rate, '100');
  });

  it('refreshes the sales catalog price when the line UOM changes', async function () {
    let requestUrl = '';
    globalThis.fetch = async (url) => {
      requestUrl = url;
      return { ok: true, json: async () => ({ price: '24', price_list_name: 'Box prices', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }) };
    };
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'COMP', currency: 'USD' },
    });
    const line = component.newLine();
    line.item_code = 'ITEM-001';
    component.lines = [line];

    await component.onUomChange(line, 'BOX');

    assert.strictEqual(line.uom, 'BOX');
    assert.strictEqual(line.rate, '24');
    assert.strictEqual(new URL(requestUrl, 'http://localhost').searchParams.get('uom'), 'BOX');
  });

  it('clears the previous catalog price when the selected item has no price', async function () {
    const responses = [
      { price: '12', price_list_name: 'List', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' },
      { price: null, price_list_name: null, price_list_currency: null, transaction_currency: 'USD', exchange_rate: null },
    ];
    globalThis.fetch = async () => ({ ok: true, json: async () => responses.shift() });
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'COMP', currency: 'USD' },
    });
    const line = component.newLine();
    line.item_code = 'ITEM-A';
    component.lines = [line];

    await component.refreshCatalogPrice(line);
    line.item_code = 'ITEM-B';
    await component.refreshCatalogPrice(line);

    assert.strictEqual(line.rate, '0');
    assert.strictEqual(line.price_list_name, '');
  });

  it('does not replace a manually edited sales price with a pending lookup', async function () {
    const request = deferred();
    globalThis.fetch = () => request.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      canEditPrices: true,
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'COMP', currency: 'USD' },
    });
    const line = component.newLine();
    line.item_code = 'ITEM-001';
    component.lines = [line];

    const lookup = component.refreshCatalogPrice(line);
    line.rate = 75;
    component.onRateInput(line);
    request.resolve({ ok: true, json: () => Promise.resolve({ price: '100', price_list_name: 'List', price_list_currency: 'USD', transaction_currency: 'USD', exchange_rate: '1' }) });
    await lookup;

    assert.strictEqual(line.rate, '75');
  });

  it('keeps the latest fiscal preview when requests finish out of order', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    globalThis.fetch = () => requests.shift().promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'COMP', currency: 'USD' },
    });

    const oldPreview = component.fetchTaxPreview();
    component.header.posting_date = '2026-10-28';
    const newPreview = component.fetchTaxPreview();
    newRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ summary: { document_tax_total: '8' }, tax_lines: [{ concept: 'new' }] }),
    });
    await newPreview;
    oldRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ summary: { document_tax_total: '2' }, tax_lines: [{ concept: 'old' }] }),
    });
    await oldPreview;

    assert.strictEqual(component.taxCharges.summary.document_tax_total, '8');
    assert.strictEqual(component.taxCharges.lines[0].concept, 'new');
  });

  it('refreshes fiscal preview after header changes and ignores the prior context', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    globalThis.fetch = () => requests.shift().promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'COMP', currency: 'USD' },
    });
    const watchers = {};
    component.$watch = (expression, callback) => { watchers[expression] = callback; };
    component.init();

    assert.strictEqual(typeof watchers['header.currency'], 'function');
    assert.strictEqual(create.runNextTimeout(), true);
    component.header.currency = 'NIO';
    watchers['header.currency']();
    assert.strictEqual(create.runNextTimeout(), true);

    newRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ summary: { document_tax_total: '8' }, tax_lines: [{ concept: 'NIO' }] }),
    });
    await new Promise((resolve) => setImmediate(resolve));
    oldRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ summary: { document_tax_total: '2' }, tax_lines: [{ concept: 'USD' }] }),
    });
    await new Promise((resolve) => setImmediate(resolve));

    assert.strictEqual(component.taxCharges.summary.document_tax_total, '8');
    assert.strictEqual(component.taxCharges.lines[0].concept, 'NIO');
  });

  it('cancels a queued fiscal preview when opening tax-line editing', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
      initialHeader: { company: 'COMP', currency: 'USD' },
    });
    component.taxCharges.lines = [component.newTaxLine()];
    component.queueTaxPreview();
    assert.strictEqual(create.pendingTimeoutCount(), 1);

    component.openTaxLineDetails(0);

    assert.strictEqual(create.pendingTimeoutCount(), 0);
  });

  it('keeps source documents from the latest company lookup', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    globalThis.fetch = () => requests.shift().promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-1' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.searchCriteria.source_type = 'purchase_order';

    const oldLookup = component.fetchSourceDocuments();
    component.header.company = 'company-b';
    const newLookup = component.fetchSourceDocuments();

    newRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ source_documents: [{ source_id: 'PO-B', source_type: 'purchase_order' }] }),
    });
    await newLookup;
    oldRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ source_documents: [{ source_id: 'PO-A', source_type: 'purchase_order' }] }),
    });
    await oldLookup;

    assert.deepStrictEqual(component.sourceDocuments.map((doc) => doc.source_id), ['PO-B']);
    assert.strictEqual(component.loadingSource, false);
  });

  it('keeps pending source lines from the latest document selection', async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    globalThis.fetch = () => requests.shift().promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-1' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.searchCriteria.source_type = 'purchase_order';
    component.sourceDocuments = [{ source_id: 'PO-A', selected: true }];

    const oldLookup = component.fetchSourceItems();
    component.showSourceDocuments();
    component.sourceDocuments = [{ source_id: 'PO-B', selected: true }];
    const newLookup = component.fetchSourceItems();

    newRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ items: [{ source_id: 'PO-B', source_item_id: 'ROW-B', item_code: 'ITEM-B' }] }),
    });
    await newLookup;
    oldRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ items: [{ source_id: 'PO-A', source_item_id: 'ROW-A', item_code: 'ITEM-A' }] }),
    });
    await oldLookup;

    assert.deepStrictEqual(component.sourceItems.map((item) => item.source_item_id), ['ROW-B']);
    assert.strictEqual(component.loadingSource, false);
  });

  it('filters source documents by the selected source type', async function () {
    const requests = [];
    globalThis.fetch = async (url) => {
      requests.push(String(url));
      return {
        ok: true,
        json: async () => ({
          source_documents: [{ source_type: 'delivery_note', source_id: 'DN-A', document_no: 'DN-A' }],
        }),
      };
    };
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      initialHeader: { company: 'cacao', party_type: 'customer', party: 'customer-1' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.searchCriteria.source_type = 'delivery_note';

    await component.fetchSourceDocuments();

    assert.match(requests[0], /target_type=sales_invoice/);
    assert.match(requests[0], /source_type=delivery_note/);
    assert.deepStrictEqual(component.sourceDocuments.map((doc) => doc.source_id), ['DN-A']);
  });

  it('loads the same item from multiple selected delivery notes', async function () {
    const requests = [];
    globalThis.fetch = async (url) => {
      requests.push(String(url));
      return {
        ok: true,
        json: async () => ({
          header: { warehouse: 'BOD01' },
          conflicts: [],
          items: [
            {
              source_type: 'delivery_note',
              source_id: 'DN-A',
              source_item_id: 'ROW-A',
              item_code: 'ART01',
              item_name: 'Cacao',
              qty: '3',
              rate: '100',
              warehouse: 'BOD01',
            },
            {
              source_type: 'delivery_note',
              source_id: 'DN-B',
              source_item_id: 'ROW-B',
              item_code: 'ART01',
              item_name: 'Cacao',
              qty: '2',
              rate: '100',
              warehouse: 'BOD01',
            },
          ],
        }),
      };
    };
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      initialHeader: { company: 'cacao', party_type: 'customer', party: 'customer-1' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.lines = [];
    component.sourceDocuments = [
      { source_type: 'delivery_note', source_id: 'DN-A', selected: true },
      { source_type: 'delivery_note', source_id: 'DN-B', selected: true },
    ];

    await component.fetchSourceItems();

    const params = new URL(requests[0], 'http://localhost').searchParams;
    assert.strictEqual(params.get('source_type'), 'delivery_note');
    assert.deepStrictEqual(params.getAll('source_id'), ['DN-A', 'DN-B']);
    assert.strictEqual(component.header.warehouse, 'BOD01');
    component.applySource();
    assert.deepStrictEqual(component.lines.map((line) => line.item_code), ['ART01', 'ART01']);
    assert.deepStrictEqual(component.lines.map((line) => line.source_id), ['DN-A', 'DN-B']);
    assert.deepStrictEqual(component.lines.map((line) => line.qty), ['3', '2']);
  });

  it('applies the warehouse returned during URL source hydration', async function () {
    globalThis.fetch = async () => ({
      ok: true,
      json: async () => ({
        header: { warehouse: 'BOD01' },
        items: [
          {
            source_type: 'delivery_note',
            source_id: 'DN-A',
            source_item_id: 'ROW-A',
            item_code: 'ART01',
            item_name: 'Cacao',
            qty: '3',
            rate: '100',
          },
        ],
      }),
    });
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      initialHeader: { company: 'cacao', party_type: 'customer', party: 'customer-1' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();

    const loaded = await component.loadSourceFromUrl('/api/document-flow/pending-lines?source_type=delivery_note');

    assert.strictEqual(loaded, true);
    assert.strictEqual(component.header.warehouse, 'BOD01');
  });

  it('invalidates loaded source documents and lines when the party context changes', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-1' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    const watchers = {};
    component.$watch = (field, callback) => {
      watchers[field] = callback;
    };
    component.init();

    for (const field of ['header.company', 'header.party_type', 'header.party']) {
      component.sourceDocuments = [{ source_id: 'PO-A', selected: true }];
      component.sourceItems = [{ source_id: 'PO-A', source_item_id: 'ROW-A', item_code: 'ITEM-A' }];
      component.sourceLoadError = 'error anterior';
      component.autofillStep = 2;

      watchers[field]();

      assert.deepStrictEqual(component.sourceDocuments, [], field);
      assert.deepStrictEqual(component.sourceItems, [], field);
      assert.strictEqual(component.sourceLoadError, '', field);
      assert.strictEqual(component.autofillStep, 1, field);
    }
  });

  it('rejects URL source lines when the target party changes during loading', async function () {
    const pendingRequest = deferred();
    globalThis.fetch = () => pendingRequest.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_quotation',
      initialSourceType: 'sales_request',
      initialHeader: { company: 'company-a', party_type: 'customer', party: 'customer-a' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.lines = [];

    const hydration = component.loadSourceFromUrl('/api/source-lines?request=REQ-A');
    component.header.party = 'customer-b';
    pendingRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ items: [{ item_code: 'ITEM-A', source_id: 'REQ-A', source_item_id: 'ROW-A' }] }),
    });

    const loaded = await hydration;
    if (loaded) component.applySource();

    assert.strictEqual(loaded, false);
    assert.deepStrictEqual(component.sourceItems, []);
    assert.deepStrictEqual(component.lines, []);
    assert.strictEqual(component.sourceHydrationPending, false);
    assert.strictEqual(component.loadingSource, false);
  });

  it('invalidates pending URL source hydration when returning to document selection', async function () {
    const pendingRequest = deferred();
    globalThis.fetch = () => pendingRequest.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialSourceType: 'purchase_order',
      initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-a' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.lines = [];

    const hydration = component.loadSourceFromUrl('/api/source-lines?order=PO-A');
    component.showSourceDocuments();
    pendingRequest.resolve({
      ok: true,
      json: () => Promise.resolve({ items: [{ item_code: 'ITEM-A', source_id: 'PO-A', source_item_id: 'ROW-A' }] }),
    });

    const loaded = await hydration;
    if (loaded) component.applySource();

    assert.strictEqual(loaded, false);
    assert.deepStrictEqual(component.sourceItems, []);
    assert.deepStrictEqual(component.lines, []);
    assert.strictEqual(component.autofillStep, 1);
    assert.strictEqual(component.sourceHydrationPending, false);
    assert.strictEqual(component.loadingSource, false);
  });

  it('applies current URL source lines only after hydration completes', async function () {
    globalThis.fetch = () => Promise.resolve({
      ok: true,
      json: () => Promise.resolve({
        items: [{ item_code: 'ITEM-A', item_name: 'Cacao', qty: 2, rate: 5, source_id: 'PO-A', source_item_id: 'ROW-A' }],
      }),
    });
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialSourceType: 'purchase_order',
      initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-a' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();

    const loaded = await component.loadSourceFromUrl('/api/source-lines?order=PO-A');
    if (loaded) component.applySource();

    assert.strictEqual(loaded, true);
    assert.strictEqual(component.lines.length, 1);
    assert.strictEqual(component.lines[0].source_id, 'PO-A');
    assert.strictEqual(component.lines[0].amount, '10');
    assert.strictEqual(component.sourceHydrationPending, false);
    assert.strictEqual(component.loadingSource, false);
  });

  it('does not apply source lines while their lookup is still loading', function () {
    const create = loadTransactionForm();
    const component = create({ items: [], uoms: [], defaultRows: 1 });
    component.init();
    component.lines = [];
    component.loadingSource = true;
    component.sourceItems = [{
      selected: true,
      item_code: 'ITEM-001',
      item_name: 'Caja de cacao',
      qty: 1,
      source_type: 'purchase_order',
      source_id: 'PO-001',
      source_item_id: 'PO-ROW-001',
    }];

    component.applySource();

    assert.deepStrictEqual(component.lines, []);
  });

  it('reports source document lookup failures to the user', async function () {
    const originalWarn = console.warn;
    console.warn = () => {};
    globalThis.fetch = async () => ({ ok: false, statusText: 'Unavailable' });
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-1' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();

    try {
      await component.fetchSourceDocuments();
    } finally {
      console.warn = originalWarn;
    }

    assert.strictEqual(component.sourceLoadError, 'No se pudieron cargar los documentos de origen.');
    assert.strictEqual(component.loadingSource, false);
    assert.deepStrictEqual(component.sourceDocuments, []);
  });

  it('waits for a company before loading source documents', async function () {
    const requests = [];
    globalThis.fetch = async (url) => {
      requests.push(String(url));
      return {
        ok: true,
        json: async () => ({
          source_documents: [{ source_type: 'purchase_order', source_id: 'po-1', document_no: 'OC-2026-0001' }],
        }),
      };
    };
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();

    await component.fetchSourceDocuments();
    assert.deepStrictEqual(requests, []);
    assert.strictEqual(component.sourceLoadError, '');
    assert.strictEqual(component.loadingSource, false);

    component.header.company = 'cacao';
    component.searchCriteria.source_type = 'purchase_order';
    await component.fetchSourceDocuments();

    assert.strictEqual(requests.length, 1);
    assert.match(requests[0], /target_type=purchase_invoice/);
    assert.match(requests[0], /company=cacao/);
    assert.deepStrictEqual(component.sourceDocuments, [
      { source_type: 'purchase_order', source_id: 'po-1', document_no: 'OC-2026-0001', selected: false },
    ]);
    assert.strictEqual(component.sourceLoadError, '');
  });

  it('reports pending source line failures and does not apply an empty result', async function () {
    const originalWarn = console.warn;
    console.warn = () => {};
    globalThis.fetch = async () => ({ ok: false, statusText: 'Unavailable' });
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-1' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.sourceDocuments = [{ source_id: 'PO-001', selected: true }];
    const placeholder = component.lines[0];

    try {
      await component.fetchSourceItems();
      component.applySource();
    } finally {
      console.warn = originalWarn;
    }

    assert.notStrictEqual(component.sourceLoadError, '');
    assert.strictEqual(component.loadingSource, false);
    assert.strictEqual(component.lines[0], placeholder);
    assert.deepStrictEqual(component.sourceItems, []);
  });

  it('blocks source hydration when the captured header conflicts', async function () {
    globalThis.fetch = async () => ({
      ok: true,
      json: async () => ({
        items: [{ item_code: 'ART01', qty: '1', uom: 'UND', rate: '5' }],
        header: { party: 'supplier-2', party_label: 'Proveedor B', transaction_currency: 'USD' },
        conflicts: [{ field: 'party', current: 'supplier-1', source: 'supplier-2' }],
      }),
    });
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-1', party_label: 'Proveedor A' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.sourceDocuments = [{ source_id: 'PO-001', selected: true }];

    await component.fetchSourceItems();

    assert.match(component.sourceLoadError, /party/);
    assert.match(component.sourceLoadError, /supplier-1/);
    assert.match(component.sourceLoadError, /supplier-2/);
    assert.strictEqual(component.header.party, 'supplier-1');
    assert.ok(!component.header.transaction_currency);
    assert.deepStrictEqual(component.sourceItems, []);
    component.applySource();
    assert.strictEqual(component.lines.length, 1);
  });

  it('clears stale source conflicts when the selection is emptied', async function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.sourceDocuments = [];
    component.sourceConflicts = [{ field: 'party', current: 'a', source: 'b' }];
    component.sourceLoadError = 'conflicto previo';

    await component.fetchSourceItems();
    assert.deepStrictEqual(component.sourceConflicts, []);
    assert.strictEqual(component.sourceLoadError, '');

    component.sourceConflicts = [{ field: 'party', current: 'a', source: 'b' }];
    component.sourceLoadError = 'conflicto previo';
    component.invalidateSourceSelection();
    assert.deepStrictEqual(component.sourceConflicts, []);
    assert.strictEqual(component.sourceLoadError, '');
  });

  it('applies an unconflicted source header and preserves target profile', async function () {
    globalThis.fetch = async () => ({
      ok: true,
      json: async () => ({
        items: [{ item_code: 'ART01', qty: '1', uom: 'UND', rate: '5' }],
        header: { party: 'supplier-1', party_label: 'Proveedor A', transaction_currency: 'USD', party_type: 'supplier', payment_type: 'pay' },
        conflicts: [],
      }),
    });
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-1', party_label: 'Proveedor A' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.sourceDocuments = [{ source_id: 'PO-001', selected: true }];

    await component.fetchSourceItems();

    assert.strictEqual(component.sourceLoadError, '');
    assert.strictEqual(component.header.transaction_currency, 'USD');
    assert.deepStrictEqual(component.sourceItems.map((item) => item.item_code), ['ART01']);
  });

  it('copies warehouse, description and analytic dimensions from source lines', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    const line = component.createLineFromSourceItem({
      item_code: 'ART01',
      item_name: 'Artículo',
      description: 'Descripción origen',
      qty: '2',
      uom: 'UND',
      rate: '5',
      discount_percentage: '20',
      discount_amount: '0',
      warehouse: 'BOD01',
      cost_center_code: 'CC1',
      unit_code: 'U1',
      project_code: 'P1',
      source_type: 'purchase_order',
      source_id: 'po-1',
      source_item_id: 'po-item-1',
    });
    assert.strictEqual(line.description, 'Descripción origen');
    assert.strictEqual(line.warehouse, 'BOD01');
    assert.strictEqual(line.cost_center, 'CC1');
    assert.strictEqual(line.unit, 'U1');
    assert.strictEqual(line.project, 'P1');
    assert.strictEqual(line.discount_percentage, '20');
    assert.strictEqual(line.amount, '8');
  });

  it('ignores URL source errors from an obsolete party context', async function () {
    const pendingRequest = deferred();
    globalThis.fetch = () => pendingRequest.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_quotation',
      initialSourceType: 'sales_request',
      initialHeader: { company: 'company-a', party_type: 'customer', party: 'customer-a' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    const originalWarn = console.warn;
    console.warn = () => {};

    let loaded;
    try {
      const hydration = component.loadSourceFromUrl('/api/source-lines?request=REQ-A');
      component.header.party = 'customer-b';
      pendingRequest.resolve({ ok: false, statusText: 'Not found' });
      loaded = await hydration;
    } finally {
      console.warn = originalWarn;
    }
    assert.strictEqual(loaded, false);
    assert.strictEqual(component.sourceLoadError, '');
    assert.strictEqual(component.sourceHydrationPending, false);
    assert.strictEqual(component.loadingSource, false);
  });

  it('clears URL source errors when the target party changes', async function () {
    const originalWarn = console.warn;
    console.warn = () => {};
    globalThis.fetch = async () => ({ ok: false, statusText: 'Unavailable' });
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_quotation',
      initialSourceType: 'sales_request',
      initialHeader: { company: 'company-a', party_type: 'customer', party: 'customer-a' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    const watchers = {};
    component.$watch = (expression, callback) => { watchers[expression] = callback; };
    component.init();

    try {
      await component.loadSourceFromUrl('/api/source-lines?request=REQ-A');
      assert.notStrictEqual(component.sourceLoadError, '');
      component.header.party = 'customer-b';
      watchers['header.party']();
    } finally {
      console.warn = originalWarn;
    }

    assert.strictEqual(component.sourceLoadError, '');
  });

  it('clears URL source errors when returning and retrying document lookup', async function () {
    const originalWarn = console.warn;
    console.warn = () => {};
    let component;
    try {
      globalThis.fetch = async () => ({ ok: false, statusText: 'Unavailable' });
      const create = loadTransactionForm();
      component = create({
        formKey: 'purchases.purchase_invoice',
        initialSourceType: 'purchase_order',
        initialHeader: { company: 'company-a', party_type: 'supplier', party: 'supplier-a' },
        items: [],
        uoms: [],
        defaultRows: 1,
      });
      component.init();
      await component.loadSourceFromUrl('/api/source-lines?order=PO-A');
      assert.notStrictEqual(component.sourceLoadError, '');

      component.showSourceDocuments();
      assert.strictEqual(component.sourceLoadError, '');
      globalThis.fetch = async () => ({
        ok: true,
        json: async () => ({ source_documents: [{ source_id: 'PO-A', source_type: 'purchase_order' }] }),
      });
      await component.fetchSourceDocuments();
    } finally {
      console.warn = originalWarn;
    }

    assert.deepStrictEqual(component.sourceDocuments.map((doc) => doc.source_id), ['PO-A']);
    assert.strictEqual(component.sourceLoadError, '');
  });

  it('does not mark pasted rows valid using a stale import response', async function () {
    const request = deferred();
    globalThis.fetch = () => request.promise;
    const create = loadTransactionForm();
    const component = create({ formKey: 'purchases.purchase_invoice', items: [], uoms: [], defaultRows: 1 });
    component.importModal.doctype = 'purchase_invoice';
    component.importModal.schema = { columns: [{ key: 'item_code', label: 'Item' }] };
    component.importModal.parsedRows = [{ item_code: 'OLD' }];

    const validation = component.validateImport();
    component.importModal.pastedText = 'Item\nNEW';
    component.onPasteAreaInput();
    request.resolve({ ok: true, json: () => Promise.resolve({ valid: true, rows: [{ item_code: 'OLD' }] }) });
    await validation;

    assert.deepStrictEqual(component.importModal.parsedRows, [{ item_code: 'NEW' }]);
    assert.strictEqual(component.importModal.isValidated, false);
  });

  it('does not validate imported rows against an outdated company or currency', async function () {
    const pendingRequest = deferred();
    globalThis.fetch = () => pendingRequest.promise;
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a', currency: 'NIO' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    const watchers = {};
    component.$watch = (path, callback) => { watchers[path] = callback; };
    component.init();
    component.importModal.doctype = 'purchase_invoice';
    component.importModal.parsedRows = [{ item_code: 'ITEM-001' }];

    const validation = component.validateImport();
    component.header.company = 'company-b';
    watchers['header.company']();
    component.header.currency = 'USD';
    watchers['header.currency']();
    pendingRequest.resolve({ ok: true, json: () => Promise.resolve({ valid: true, rows: [{ item_code: 'ITEM-001' }] }) });
    await validation;

    assert.strictEqual(component.importModal.isValidated, false);
    assert.strictEqual(component.importModal.validating, false);
    assert.deepStrictEqual(component.importModal.parsedRows, [{ item_code: 'ITEM-001' }]);
  });

  it('keeps XLSX parsing when the company changes during file loading', async function () {
    const pendingLoad = deferred();
    globalThis.ExcelJS = {
      Workbook: class {
        constructor() {
          this.worksheets = [{
            eachRow(_options, callback) {
              for (const value of ['Item', 'ITEM-001']) {
                callback({ cellCount: 1, getCell: () => ({ value }) });
              }
            },
          }];
          this.xlsx = { load: () => pendingLoad.promise };
        }
      },
    };
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    const watchers = {};
    component.$watch = (path, callback) => { watchers[path] = callback; };
    component.init();
    component.importModal.schema = { columns: [{ key: 'item_code', label: 'Item' }] };
    const upload = component.handleFileUpload({
      target: { files: [{ name: 'items.xlsx', arrayBuffer: () => Promise.resolve(new ArrayBuffer(0)) }], value: 'items.xlsx' },
    });

    component.header.company = 'company-b';
    watchers['header.company']();
    pendingLoad.resolve();
    await upload;

    assert.deepStrictEqual(component.importModal.parsedRows, [{ item_code: 'ITEM-001' }]);
    assert.strictEqual(component.importModal.fileLoading, false);
  });

  it('rejects XLSX formulas even when they carry a cached result', async function () {
    const rows = [
      [{ value: 'Item' }, { value: 'Quantity' }],
      [{ value: 'ITEM-1' }, { value: { formula: '1+1', result: 999 } }],
    ];
    globalThis.ExcelJS = {
      Workbook: class {
        constructor() {
          this.worksheets = [{
            eachRow(_options, callback) {
              for (const values of rows) {
                callback({ cellCount: values.length, getCell: (index) => values[index - 1] });
              }
            },
          }];
          this.xlsx = { load: () => Promise.resolve() };
        }
      },
    };
    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    const originalError = console.error;
    console.error = () => {};

    component.init();
    component.importModal.schema = {
      columns: [{ key: 'item_code', label: 'Item' }, { key: 'quantity', label: 'Quantity' }],
    };
    await component.handleFileUpload({
      target: {
        files: [{ name: 'formulas.xlsx', arrayBuffer: () => Promise.resolve(new ArrayBuffer(0)) }],
        value: 'formulas.xlsx',
      },
    });
    console.error = originalError;

    assert.deepStrictEqual(component.importModal.parsedRows, []);
    assert.strictEqual(component.importModal.errors.length, 1);
    assert.match(component.importModal.errors[0].message, /fórmulas/);
  });

  it('blocks XLSX imports when two headers map to the same schema column', async function () {
    const rows = [
      ['item_code', 'item_code', 'quantity'],
      ['ITEM-A', 'ITEM-B', '2'],
    ];
    globalThis.ExcelJS = {
      Workbook: class {
        constructor() {
          this.worksheets = [{
            eachRow(_options, callback) {
              for (const values of rows) {
                callback({ cellCount: values.length, getCell: (index) => ({ value: values[index - 1] }) });
              }
            },
          }];
          this.xlsx = { load: () => Promise.resolve() };
        }
      },
    };
    const create = loadTransactionForm();
    const component = create({ items: [], uoms: [], defaultRows: 1 });
    component.init();
    component.importModal.schema = {
      columns: [
        { key: 'item_code', label: 'Artículo', aliases: ['item'] },
        { key: 'quantity', label: 'Cantidad', aliases: ['qty'] },
      ],
    };

    await component.handleFileUpload({
      target: {
        files: [{ name: 'duplicate-headers.xlsx', arrayBuffer: () => Promise.resolve(new ArrayBuffer(0)) }],
        value: 'duplicate-headers.xlsx',
      },
    });

    assert.deepStrictEqual(component.importModal.parsedRows, []);
    assert.strictEqual(component.importModal.errors.length, 1);
    assert.strictEqual(component.importModal.errors[0].field, 'item_code');
    assert.match(component.importModal.errors[0].message, /duplicado/i);
  });

  it('rejects a real ExcelJS formula workbook with a cached result', async function () {
    this.timeout(15000);
    const ExcelJS = require('exceljs');
    const workbook = new ExcelJS.Workbook();
    const sheet = workbook.addWorksheet('Items');
    sheet.addRow(['Item', 'Quantity']);
    sheet.addRow(['ITEM-1', { formula: '1+1', result: 2 }]);
    const buffer = await workbook.xlsx.writeBuffer();
    globalThis.ExcelJS = ExcelJS;

    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    const originalError = console.error;
    console.error = () => {};

    component.init();
    component.importModal.schema = {
      columns: [{ key: 'item_code', label: 'Item' }, { key: 'quantity', label: 'Quantity' }],
    };
    await component.handleFileUpload({
      target: {
        files: [{ name: 'real-formulas.xlsx', arrayBuffer: () => Promise.resolve(buffer) }],
        value: 'real-formulas.xlsx',
      },
    });
    console.error = originalError;

    assert.deepStrictEqual(component.importModal.parsedRows, []);
    assert.strictEqual(component.importModal.errors.length, 1);
    assert.match(component.importModal.errors[0].message, /fórmulas/);
  });

  it('accepts a real ExcelJS workbook with fixed values', async function () {
    const ExcelJS = require('exceljs');
    const workbook = new ExcelJS.Workbook();
    const sheet = workbook.addWorksheet('Items');
    sheet.addRow(['Item', 'Quantity']);
    sheet.addRow(['ITEM-2', 3]);
    const buffer = await workbook.xlsx.writeBuffer();
    globalThis.ExcelJS = ExcelJS;

    const create = loadTransactionForm();
    const component = create({
      formKey: 'purchases.purchase_invoice',
      initialHeader: { company: 'company-a' },
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.init();
    component.importModal.schema = {
      columns: [{ key: 'item_code', label: 'Item' }, { key: 'quantity', label: 'Quantity' }],
    };

    await component.handleFileUpload({
      target: {
        files: [{ name: 'real-values.xlsx', arrayBuffer: () => Promise.resolve(buffer) }],
        value: 'real-values.xlsx',
      },
    });

    assert.deepStrictEqual(component.importModal.parsedRows, [{ item_code: 'ITEM-2', quantity: '3' }]);
    assert.deepStrictEqual(component.importModal.errors, []);
  });

  it('clears batch and serial requirements when switching to a plain item', function () {
    const create = loadTransactionForm();
    const component = create({
      items: [
        { code: 'TRACKED', name: 'Tracked', default_uom: 'UND', has_batch: true, allowed_uoms: ['UND'] },
        { code: 'PLAIN', name: 'Plain', default_uom: 'UND', has_batch: false, allowed_uoms: ['UND'] },
      ],
      uoms: [{ code: 'UND', name: 'Unidad' }],
      defaultRows: 1,
    });
    component.init();
    const line = component.newLine();
    line.item_code = 'TRACKED';
    component.syncLineFromItem(line, false);
    line.batch_id = 'BATCH-1';
    line.batch_no = 'BATCH-1';
    line.serial_no = 'SERIAL-1';

    line.item_code = 'PLAIN';
    component.syncLineFromItem(line, false);

    assert.strictEqual(line.has_batch, false);
    assert.strictEqual(line.has_serial_no, false);
    assert.strictEqual(line.has_expiry_date, false);
    assert.strictEqual(line.batch_id, '');
    assert.strictEqual(line.batch_no, '');
    assert.strictEqual(line.serial_no, '');
  });

  it('uses the selected option tracking flags when the catalog omits them', function () {
    const create = loadTransactionForm();
    const component = create({
      items: [
        { code: 'TRACKED', name: 'Tracked', default_uom: 'UND', allowed_uoms: ['UND'] },
        { code: 'PLAIN', name: 'Plain', default_uom: 'UND', allowed_uoms: ['UND'] },
      ],
      uoms: [{ code: 'UND', name: 'Unidad' }],
      defaultRows: 1,
    });
    component.init();
    const line = component.newLine();

    line.item_code = 'TRACKED';
    component.onItemChange(line, { value: 'TRACKED', has_batch: true, has_serial_no: true, has_expiry_date: false });

    assert.strictEqual(line.has_batch, true);
    assert.strictEqual(line.has_serial_no, true);
    assert.strictEqual(line.has_expiry_date, false);

    line.batch_id = 'BATCH-OPTION';
    line.batch_no = 'BATCH-OPTION';
    line.serial_no = 'SERIAL-OPTION';
    line.item_code = 'PLAIN';
    component.onItemChange(line, { value: 'PLAIN', has_batch: false, has_serial_no: false, has_expiry_date: false });

    assert.strictEqual(line.has_batch, false);
    assert.strictEqual(line.has_serial_no, false);
    assert.strictEqual(line.has_expiry_date, false);
    assert.strictEqual(line.batch_id, '');
    assert.strictEqual(line.batch_no, '');
    assert.strictEqual(line.serial_no, '');
  });

  it('clears the previous XLSX preview when a replacement file cannot be parsed', async function () {
    globalThis.ExcelJS = {
      Workbook: class {
        constructor() {
          this.worksheets = [];
          this.xlsx = { load: () => Promise.reject(new Error('invalid workbook')) };
        }
      },
    };
    const create = loadTransactionForm();
    const component = create({ formKey: 'purchases.purchase_invoice', items: [], uoms: [], defaultRows: 1 });
    component.importModal.schema = { columns: [{ key: 'item_code', label: 'Item' }] };
    component.importModal.parsedRows = [{ item_code: 'OLD-ITEM' }];
    const originalError = console.error;
    console.error = () => {};

    await component.handleFileUpload({
      target: { files: [{ name: 'broken.xlsx', arrayBuffer: () => Promise.resolve(new ArrayBuffer(0)) }], value: 'broken.xlsx' },
    });

    console.error = originalError;
    assert.deepStrictEqual(component.importModal.parsedRows, []);
    assert.deepStrictEqual(component.importModal.errors, [{ message: 'Error al procesar el archivo XLSX.' }]);
    assert.strictEqual(component.importModal.fileLoading, false);
  });

  it('keeps the newest XLSX rows when file reads finish out of order', async function () {
    const oldLoad = deferred();
    const newLoad = deferred();
    let workbookIndex = 0;
    globalThis.ExcelJS = {
      Workbook: class {
        constructor() {
          const index = workbookIndex;
          workbookIndex += 1;
          const itemCode = index === 0 ? 'OLD' : 'NEW';
          this.worksheets = [{
            eachRow(_options, callback) {
              for (const value of ['Item', itemCode]) {
                callback({ cellCount: 1, getCell: () => ({ value }) });
              }
            },
          }];
          this.xlsx = { load: () => (index === 0 ? oldLoad.promise : newLoad.promise) };
        }
      },
    };
    const create = loadTransactionForm();
    const component = create({ formKey: 'purchases.purchase_invoice', items: [], uoms: [], defaultRows: 1 });
    component.importModal.schema = { columns: [{ key: 'item_code', label: 'Item' }] };
    const fileEvent = (name) => ({
      target: { files: [{ name, arrayBuffer: () => Promise.resolve(new ArrayBuffer(0)) }], value: name },
    });

    const oldUpload = component.handleFileUpload(fileEvent('old.xlsx'));
    const newUpload = component.handleFileUpload(fileEvent('new.xlsx'));
    newLoad.resolve();
    await newUpload;
    oldLoad.resolve();
    await oldUpload;

    assert.deepStrictEqual(component.importModal.parsedRows, [{ item_code: 'NEW' }]);
    assert.strictEqual(component.importModal.fileLoading, false);
  });

  it("keeps a manual tax line base of zero instead of the subtotal", function () {
    const create = loadTransactionForm();
    const component = create({ items: [], uoms: [], defaultRows: 1 });
    component.lines = [{ amount: 200 }];
    const line = {
      manual: true,
      calculation_method: 'percentage',
      base_amount: 0,
      rate: 10,
      amount: 0,
    };

    component.calcTaxLine(line);

    assert.strictEqual(String(line.base_amount), '0');
    assert.strictEqual(String(line.amount), '0');
  });

  it("falls back to the subtotal when a manual tax line has no base", function () {
    const create = loadTransactionForm();
    const component = create({ items: [], uoms: [], defaultRows: 1 });
    component.lines = [{ amount: 200 }];
    const line = {
      manual: true,
      calculation_method: 'percentage',
      base_amount: '',
      rate: 10,
      amount: 0,
    };

    component.calcTaxLine(line);

    assert.strictEqual(String(line.base_amount), '200');
    assert.strictEqual(String(line.amount), '20');
  });

  it("formats money with the configured currency precision", function () {
    globalThis.__CACAO_CURRENCY_DECIMALS__ = { TST4: 4, TST0: 0 };
    const create = loadTransactionForm();

    const precise = create({});
    precise.header.currency = "TST4";
    const integer = create({});
    integer.header.transaction_currency = "TST0";
    const fallback = create({});

    assert.match(precise.formatMoney(1.004), /^1[.,]0040$/);
    assert.match(integer.formatMoney(1.6), /^2$/);
    assert.match(fallback.formatMoney(1.004), /^1[.,]00$/);
  });

  it('preserves a high precision line from calculation through the payload', function () {
    const create = loadTransactionForm();
    const component = create({ formKey: 'sales.sales_order', items: [], uoms: [] });
    const line = { ...component.newLine(), item_code: 'ITEM-001', qty: '1', rate: '9999999999999.9999' };
    component.lines = [line];

    component.calcAmount(line);
    const payload = component.mapLinesToPayload()[0];

    assert.strictEqual(line.amount, '9999999999999.9999');
    assert.strictEqual(payload.qty, '1');
    assert.strictEqual(payload.rate, '9999999999999.9999');
    assert.strictEqual(payload.amount, '9999999999999.9999');
    assert.strictEqual(component.totalAmount, '9999999999999.9999');
    globalThis.__CACAO_CURRENCY_DECIMALS__ = { NIO: 4 };
    component.header.currency = 'NIO';
    assert.ok(component.formatMoney(line.amount).includes('9,999,999,999,999.9999'));
  });

  it('calculates fractional quantities and percentage discounts at the money scale', function () {
    const create = loadTransactionForm();
    const component = create({ formKey: 'purchases.purchase_invoice', items: [], uoms: [] });
    const line = {
      ...component.newLine(),
      qty: '1.5',
      rate: '123456789012.3456',
      discount_percentage: '2.5',
    };

    component.calcAmount(line);

    assert.strictEqual(line.amount, '180555553930.5554');
    assert.strictEqual(component._serializeLine(line).amount, '180555553930.5554');
  });

  it('rounds the final discounted amount instead of a binary intermediate', function () {
    const create = loadTransactionForm();
    const component = create({ items: [], uoms: [] });
    const line = { ...component.newLine(), qty: '0.01', rate: '1', discount_percentage: '50' };

    component.calcAmount(line);

    assert.strictEqual(line.amount, '0.005');
  });

  it('converts UOM factors without converting quantities or rates to Number', function () {
    const create = loadTransactionForm();
    const component = create({ formKey: 'purchases.purchase_order', items: [], uoms: [] });
    const line = {
      ...component.newLine(),
      qty: '1.234567890',
      rate: '123456789012.3456',
      uom: 'OLD',
      uom_factors: { OLD: '0.000000003', NEW: '0.000000001' },
    };

    component.onUomChange(line, 'NEW');

    assert.strictEqual(line.qty, '3.70370367');
    assert.strictEqual(line.rate, '41152263004.1152');
    assert.strictEqual(component._serializeLine(line).qty, '3.70370367');
    assert.strictEqual(component._serializeLine(line).rate, '41152263004.1152');
  });

  it('calculates and serializes a high precision percentage tax', function () {
    const create = loadTransactionForm();
    const component = create({ formKey: 'purchases.purchase_invoice', items: [], uoms: [] });
    component.lines = [{ amount: '123456789012.3456' }];
    const tax = component.normalizeTaxLine({
      manual: true,
      calculation_method: 'percentage',
      base_amount: '123456789012.3456',
      rate: '7.25',
      amount: '0',
      type: 'tax',
      accounting_treatment: 'separate_tax_account',
      affects_document_total: true,
      included_in_price: false,
    });
    component.taxCharges.lines = [tax];
    component.recalculateTaxSummary();

    assert.strictEqual(tax.amount, '8950617203.3951');
    assert.strictEqual(component.taxCharges.summary.document_tax_total, '8950617203.3951');
    assert.strictEqual(component.taxCharges.summary.grand_total, '132407406215.7407');
    assert.strictEqual(JSON.parse(component.serializedTaxLines())[0].base_amount, '123456789012.3456');
  });

  it('keeps source document decimals exact when hydrating a line', function () {
    const create = loadTransactionForm();
    const component = create({ formKey: 'sales.sales_invoice', items: [], uoms: [] });
    const line = component.createLineFromSourceItem({
      item_code: 'ITEM-001',
      qty: '123456789012.345678',
      rate: '1.2345',
      uom: 'UND',
      source_type: 'delivery_note',
      source_id: 'DN-001',
      source_item_id: 'DN-ROW-001',
    });

    const payload = component._serializeLine(line);
    assert.strictEqual(payload.qty, '123456789012.345678');
    assert.strictEqual(payload.rate, '1.2345');
    assert.strictEqual(payload.amount, '152407406035.7407');
  });

  it("builds the accounting date in the local timezone, not in UTC", function () {
    const script = [
      "globalThis.window = { crypto: { randomUUID: () => 'uuid-test' } };",
      'globalThis.document = { addEventListener() {}, querySelector() { return null; }, getElementById() { return null; } };',
      'globalThis.Alpine = { data() {} };',
      `require(${JSON.stringify(path.join(__dirname, '..', 'js', 'transaction-form.js'))});`,
      'process.stdout.write(globalThis.cacaoLocalIsoDate(new Date("2026-11-01T00:30:00Z")));',
    ].join('\n');
    const localDate = execFileSync(process.execPath, ['-e', script], {
      encoding: 'utf8',
      env: { ...process.env, TZ: 'America/Managua' },
    });

    assert.strictEqual(localDate, '2026-10-31');
  });

  it('sends existing source lines when loading pending lines for the remainder', function () {
    const create = loadTransactionForm();
    const component = create({
      formKey: 'sales.sales_invoice',
      items: [],
      uoms: [],
      defaultRows: 1,
    });
    component.lines = [
      {
        source_type: 'sales_order',
        source_id: 'SO-1',
        source_item_id: 'LINE-1',
        qty: '1',
      },
    ];

    const params = component.buildSourceItemsParams(['SO-1'], {
      source_type: 'sales_order',
      target_type: 'sales_invoice',
      company: 'cacao',
    });
    const context = JSON.parse(params.get('target_context'));

    assert.deepStrictEqual(context.lines, [
      {
        source_type: 'sales_order',
        source_id: 'SO-1',
        source_item_id: 'LINE-1',
        qty: '1',
      },
    ]);
  });

});
