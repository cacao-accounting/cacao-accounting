// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2025 - 2026 William Jose MORENO Reyes

(function () {
  const decimal = globalThis.cacaoDecimal || (typeof module !== 'undefined' && module.exports
    ? require('./decimal.js')
    : null);
  let uidCounter = 0;

  function createUid() {
    if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
    uidCounter += 1;
    return `transaction-line-${Date.now()}-${uidCounter}`;
  }

  /** Calcula el día calendario en una zona IANA concreta. */
  function isoDateInTimeZone(date, timeZone) {
    try {
      const parts = new Intl.DateTimeFormat('en-US', {
        timeZone,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
      }).formatToParts(date);
      const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
      if (!values.year || !values.month || !values.day) return null;
      return `${values.year}-${values.month}-${values.day}`;
    } catch {
      // Una fecha inválida se descarta; el llamador aplica su valor por defecto.
      return null;
    }
  }

  /** Devuelve la fecha calendario local en formato ISO (YYYY-MM-DD).
   *
   * ``toISOString()`` convierte el instante a UTC; en husos al oeste de UTC
   * eso adelanta el día durante la noche. Se aplica la zona configurada
   * (usuario → compañía) y, si no existe o es inválida, el sistema local
   * (#1390, #1514).
   */
  function localIsoDate(value) {
    const date = value instanceof Date ? value : new Date(value);
    const configured = typeof globalThis !== 'undefined' ? globalThis.__CACAO_TIMEZONE__ : null;
    if (configured) {
      const zoned = isoDateInTimeZone(date, configured);
      if (zoned) return zoned;
    }
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    return `${date.getFullYear()}-${month}-${day}`;
  }

  globalThis.cacaoLocalIsoDate = localIsoDate;
  globalThis.cacaoIsoDateInTimeZone = isoDateInTimeZone;

  /** Serializa un decimal sin coerción binaria ni pérdida de sus dígitos. */
  function toCurrencyString(value, scale = 9) {
    return decimal.normalize(value, scale);
  }

  function normalizeAllowedUoms(source, fallback) {
    const values = Array.isArray(source) ? [...source] : [];
    if (!values.length && fallback) values.push(fallback);
    const seen = new Set();
    return values
      .map((value) => {
        if (!value) return '';
        if (typeof value === 'object') return value.code || value.value || value.id || '';
        return String(value);
      })
      .filter((value) => {
        if (!value || seen.has(value)) return false;
        seen.add(value);
        return true;
      });
  }

  function normalizeItems(items) {
    if (!Array.isArray(items)) return [];
    return items.map((item) => {
      const normalized = item || {};
      const defaultUom = normalized.uom || normalized.default_uom || '';
      return {
        ...normalized,
        code: normalized.code || normalized.value || '',
        name: normalized.name || normalized.item_name || normalized.label || '',
        default_uom: defaultUom,
        allowed_uoms: normalizeAllowedUoms(normalized.allowed_uoms || normalized.uoms, defaultUom),
      };
    });
  }

  function defaultTaxSummary() {
    return {
      subtotal: '0',
      document_tax_total: '0',
      capitalizable_tax_total: '0',
      separate_tax_total: '0',
      withholding_total: '0',
      grand_total: '0',
    };
  }

  const FISCAL_PREVIEW_DOCUMENT_TYPES = new Set([
    'purchase_request',
    'purchase_order',
    'purchase_receipt',
    'purchase_invoice',
    'purchase_credit_note',
    'sales_request',
    'sales_order',
    'delivery_note',
    'sales_invoice',
    'sales_credit_note',
    'sales_return',
    'stock_entry',
    'payment_entry',
  ]);

  const LINE_IMPORT_DOCUMENT_TYPES = new Set([
    'purchase_request',
    'purchase_quotation',
    'supplier_quotation',
    'purchase_order',
    'purchase_receipt',
    'purchase_invoice',
    'sales_request',
    'sales_quotation',
    'sales_order',
    'delivery_note',
    'sales_invoice',
    'journal_entry',
    'bank_transaction',
    'stock_entry',
  ]);

  const i18n = globalThis.__TXF_I18N__ || {};
  const OPERATIONAL_DOCUMENT_LABELS = {
    purchase_request: i18n.purchaseRequest || 'Solicitud de Compra',
    purchase_quotation: i18n.purchaseQuotation || 'Solicitud de Cotización',
    supplier_quotation: i18n.supplierQuotation || 'Cotización de Proveedor',
    purchase_order: i18n.purchaseOrder || 'Orden de Compra',
    purchase_receipt: i18n.purchaseReceipt || 'Recepción de Compra',
    purchase_invoice: i18n.purchaseInvoice || 'Factura de Compra',
    sales_request: i18n.salesRequest || 'Pedido de Venta',
    sales_quotation: i18n.salesQuotation || 'Cotización de Venta',
    sales_order: i18n.salesOrder || 'Orden de Venta',
    delivery_note: i18n.deliveryNote || 'Nota de Entrega',
    sales_invoice: i18n.salesInvoice || 'Factura de Venta',
    stock_entry: i18n.stockEntry || 'Movimiento de Inventario',
  };

  function normalizeAvailableSourceTypes(formKey, configuredTypes) {
    const documentType = String(formKey || '').split('.')[1] || '';
    const configured = Array.isArray(configuredTypes) ? [...configuredTypes] : [];
    if (!Object.hasOwn(OPERATIONAL_DOCUMENT_LABELS, documentType)) {
      return configured;
    }

    const sourceTypes = [{ value: documentType, label: OPERATIONAL_DOCUMENT_LABELS[documentType] }, ...configured];
    const seen = new Set();
    return sourceTypes.filter((sourceType) => {
      const value = sourceType?.value;
      if (!value || seen.has(value)) return false;
      seen.add(value);
      return true;
    });
  }

  function normalizeImportHeader(value) {
    let header = String(value || '').trim().toLowerCase();
    while (header.endsWith('*')) {
      header = header.slice(0, -1).trimEnd();
    }
    return header
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .replace(/[_-]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
  }

  function mapImportedRows(rawRows, schema) {
    if (!schema || !Array.isArray(schema.columns) || rawRows.length < 2) return { rows: [], errors: [] };

    const headers = (rawRows[0] || []).map((value) => normalizeImportHeader(value));
    const errors = [];
    const matchedIndexes = [];
    const usedHeaderIndexes = new Set();
    schema.columns.forEach((col) => {
      const candidates = new Set([col.key, col.label, ...(Array.isArray(col.aliases) ? col.aliases : [])]
        .map((value) => normalizeImportHeader(value))
        .filter(Boolean));
      const indexes = [];
      headers.forEach((header, headerIndex) => {
        if (candidates.has(header)) indexes.push(headerIndex);
      });
      if (indexes.length > 1) {
        errors.push({
          row: 1,
          field: col.key,
          message: `${i18n.errorDuplicateHeader || 'El encabezado está duplicado.'} ${col.label || col.key}`,
        });
      }
      const first = indexes.length ? indexes[0] : -1;
      if (first >= 0 && usedHeaderIndexes.has(first)) {
        errors.push({
          row: 1,
          field: col.key,
          message: `${i18n.errorDuplicateHeader || 'El encabezado está duplicado.'} ${col.label || col.key}`,
        });
      }
      if (first >= 0) usedHeaderIndexes.add(first);
      matchedIndexes.push(first);
    });
    if (errors.length) return { rows: [], errors };
    const hasHeaderMatches = matchedIndexes.some((index) => index >= 0);
    const rows = rawRows
      .slice(1)
      .map((row) => {
        const obj = {};
        schema.columns.forEach((col, columnIndex) => {
          const foundIndex = matchedIndexes[columnIndex];
          let effectiveIndex;
          if (foundIndex >= 0) {
            effectiveIndex = foundIndex;
          } else if (!hasHeaderMatches) {
            effectiveIndex = columnIndex;
          } else {
            effectiveIndex = -1;
          }
          if (effectiveIndex >= 0) {
            obj[col.key] = row[effectiveIndex] === undefined ? '' : String(row[effectiveIndex]).trim();
          }
        });
        return obj;
      })
      .filter((row) => Object.values(row).some((val) => val !== null && val !== undefined && String(val).trim() !== ''));
    return { rows, errors: [] };
  }

  function normalizeWorksheetValue(value) {
    if (value === null || value === undefined) return '';
    if (value instanceof Date) return localIsoDate(value);
    if (typeof value === 'object') {
      if (value.formula !== undefined || value.sharedFormula !== undefined) {
        const error = new Error(i18n.errorFormulaNotAllowed || 'El archivo contiene fórmulas. Reemplace las celdas por valores fijos.');
        error.code = 'FORMULA_NOT_ALLOWED';
        throw error;
      }
      if (Array.isArray(value.richText)) {
        return value.richText.map((part) => part.text || '').join('');
      }
      if (value.text !== undefined) return String(value.text);
      if (value.result !== undefined) return normalizeWorksheetValue(value.result);
      if (value.hyperlink !== undefined) return String(value.text || value.hyperlink);
    }
    return String(value);
  }

  function worksheetToRows(worksheet) {
    if (!worksheet) return [];
    const rows = [];
    worksheet.eachRow({ includeEmpty: false }, (row) => {
      const values = [];
      for (let index = 1; index <= row.cellCount; index += 1) {
        values.push(normalizeWorksheetValue(row.getCell(index).value));
      }
      rows.push(values);
    });
    return rows;
  }

  function isItemSelected(doc) {
    return doc.selected;
  }

  function extractSourceId(doc) {
    return doc.source_id;
  }

  function mapColumnHeader(col) {
    return col.required ? `${col.label} *` : col.label;
  }

  function normalizeLineWithCb(ctx) {
    return function (line) {
      return ctx.normalizeLine(line);
    };
  }

  function matchItemCode(code) {
    return function (item) {
      return item.code === code;
    };
  }

  function splitTab(line) {
    return line.split("\t");
  }

  function buildMessages(config) {
    return {
      itemCode: i18n.itemCodeLabel || 'Código del item',
      itemName: i18n.itemNameLabel || 'Descripción del item',
      uom: i18n.uomLabel || 'Unidad de medida',
      qty: i18n.qtyLabel || 'Cantidad',
      rate: i18n.rateLabel || 'Precio / Costo Unitario',
      amount: i18n.amountLabel || 'Precio / Costo Total',
      weight: i18n.weightLabel || 'Peso',
      weightUom: i18n.weightUomLabel || 'UOM de peso',
      volume: i18n.volumeLabel || 'Volumen',
      volumeUom: i18n.volumeUomLabel || 'UOM de volumen',
      ...config.messages
    };
  }

  function buildDefaultColumns(config) {
    return [
      { field: 'item_code', label: i18n.itemCodeLabel || 'Código', visible: true, width: 2, required: true },
      { field: 'item_name', label: i18n.itemNameLabel || 'Descripción', visible: true, width: 3, required: false },
      { field: 'uom', label: i18n.uomLabel || 'UOM', visible: true, width: 1, required: false },
      { field: 'qty', label: i18n.qtyLabel || 'Cantidad', visible: true, width: 1, required: false },
      { field: 'rate', label: i18n.rateLabel || 'Precio', visible: true, width: 1, required: false },
      { field: 'discount_percentage', label: 'Descuento %', visible: config.enableLineDiscounts === true, width: 1, required: false },
      ...(config.enableDimensions ? [
        { field: 'weight', label: i18n.weightLabel || 'Peso', visible: true, width: 1, required: false },
        { field: 'weight_uom', label: i18n.weightUomLabel || 'UOM peso', visible: true, width: 1, required: false },
        { field: 'volume', label: i18n.volumeLabel || 'Volumen', visible: true, width: 1, required: false },
        { field: 'volume_uom', label: i18n.volumeUomLabel || 'UOM volumen', visible: true, width: 1, required: false },
      ] : []),
      { field: 'amount', label: i18n.amountLabel || 'Monto', visible: true, width: 1, required: false },
    ];
  }

  function mergeConfiguredColumn(defCol, matchingConfig) {
    const merged = { ...defCol, ...matchingConfig };
    if (defCol.required) {
      merged.required = true;
      merged.visible = true;
    }
    return merged;
  }

  function applyColumnVisibility(columnsList, config) {
    for (const column of columnsList) {
      if (config.showPricing === false && (column.field === 'rate' || column.field === 'amount')) {
        column.visible = false;
      }
      if (column.field === 'warehouse' && config.showLineWarehouse === true) {
        continue;
      }
      if (column.field === 'warehouse') {
        column.visible = false;
      }
    }
  }

  function resolveColumnsList(config) {
    const defaultCols = buildDefaultColumns(config);
    const configColumns = Array.isArray(config.columns) ? config.columns : [];

    const columnsList = defaultCols.map((defCol) => {
      const matchingConfig = configColumns.find(c => c.field === defCol.field);
      return matchingConfig ? mergeConfiguredColumn(defCol, matchingConfig) : { ...defCol };
    });

    for (const confCol of configColumns) {
      if (confCol.field === 'warehouse' && config.showLineWarehouse !== true) {
        continue;
      }
      if (!defaultCols.some(d => d.field === confCol.field)) {
        columnsList.push({ ...confCol });
      }
    }

    applyColumnVisibility(columnsList, config);
    return columnsList;
  }

  function resolveFlowLockedFields(config) {
    const flowLockedFields = Array.isArray(config.flowLockedFields)
      ? [...config.flowLockedFields]
      : [];
    if (!flowLockedFields.length && config.initialSourceType) {
      flowLockedFields.push('company', 'currency');
    }
    return flowLockedFields;
  }

  document.addEventListener('alpine:init', () => {
    Alpine.data('transactionForm', (config) => {
      const messages = buildMessages(config);
      const columnsList = resolveColumnsList(config);
      const flowLockedFields = resolveFlowLockedFields(config);
      const catalogPriceRequestIds = new WeakMap();
      let catalogPriceRequestSequence = 0;
      let taxPreviewRequestId = 0;
      let sourceRequestSequence = 0;
      let importValidationRequestId = 0;
      let importFileRequestId = 0;

      return {
        formKey: config.formKey || '',
        showPricing: config.showPricing !== false,
        showPricingForManual: config.showPricingForManual === true,
        hidePricingForSourceTypes: Array.isArray(config.hidePricingForSourceTypes)
          ? [...config.hidePricingForSourceTypes]
          : [],
        canEditPrices: config.canEditPrices === true || !String(config.formKey || '').startsWith('sales.'),
        enableSalesPriceLookup: String(config.formKey || '').startsWith('sales.'),
        viewKey: config.viewKey || 'draft',
        flowLockedFields,
        messages,
        preferences: {
          columns: columnsList
        },
        get visibleColumns() {
          return (this.preferences?.columns || []).filter((column) => column.visible);
        },
        header: {
          company: '',
          naming_series: '',
          currency: '',
          posting_date: localIsoDate(new Date()),
          party_type: '',
          party: '',
          party_label: '',
          warehouse: '',
          from_warehouse: '',
          to_warehouse: '',
          source_id: '',
          ...config.initialHeader
        },
        availableItems: normalizeItems(config.items),
        availableUoms: Array.isArray(config.uoms) ? [...config.uoms] : [],
        availableWarehouses: Array.isArray(config.warehouses) ? [...config.warehouses] : [],
        availableSourceTypes: normalizeAvailableSourceTypes(config.formKey, config.availableSourceTypes),
        singleSourceDocumentTypes: Array.isArray(config.singleSourceDocumentTypes)
          ? [...config.singleSourceDocumentTypes]
          : [],
        allowManualAmount: config.allowManualAmount === true,
        allowZeroQty: config.allowZeroQty === true,
        searchCriteria: {
          source_type: config.initialSourceType || ''
        },
        autofillStep: 1,
        sourceDocuments: [],
        lines: [],
        sourceItems: [],
        loadingSource: false,
        sourceHydrationPending: false,
        sourceLoadError: '',
        sourceConflicts: [],
        submitError: '',
        activeIndex: null,
        modalLine: null,
        payload: '',
        importModal: {
          show: false,
          doctype: '',
          schema: null,
          pastedText: '',
          parsedRows: [],
          errors: [],
          validating: false,
          isValidated: false,
          isInserting: false,
          fileLoading: false,
        },
        taxPreviewDebounceId: null,
        taxCharges: {
          loading: false,
          error: '',
          profile: null,
          summary: defaultTaxSummary(),
          lines: [],
          activeIndex: null,
          modalLine: null,
        },

        init() {
          if (this.$root?.addEventListener) {
            this.$root.addEventListener('submit', this.prepareSubmit.bind(this));
          }
          if (!this.header.party_type) {
            if (this.formKey.startsWith('sales.')) this.header.party_type = 'customer';
            if (this.formKey.startsWith('purchases.')) this.header.party_type = 'supplier';
          }
          this.lines = (config.initialLines || []).map(normalizeLineWithCb(this));
          this._seedAppliedCatalogPrices();
          if (!this.lines.length) this.addMultipleRows(config.defaultRows || 2);
          if (typeof this.$watch === 'function') {
            const pricingFields = new Set(['company', 'party', 'currency', 'posting_date']);
            const fiscalFields = ['company', 'currency', 'posting_date', 'party_type', 'party', 'purpose', 'payment_type'];
            for (const field of fiscalFields) {
              this.$watch(`header.${field}`, () => {
                if (pricingFields.has(field)) this.refreshCatalogPrices();
                if (field === 'company' || field === 'currency') this._invalidateImportValidation();
                if (field === 'company' || field === 'party_type' || field === 'party') {
                  this.invalidateSourceSelection();
                }
                this.queueTaxPreview();
              });
            }
          }
          this.queueTaxPreview();
        },

        isFlowFieldLocked(field) {
          return this.flowLockedFields.includes(field);
        },

        prepareSubmit(event) {
          this.submitError = '';
          this.syncHeaderInputs();
          this.syncLineInputs();
          if (this.sourceHydrationPending || this.loadingSource) {
            this.submitError = i18n.errorLoadingSourceStep || 'Espere a que termine la carga del documento origen.';
            event.preventDefault();
            return;
          }
          if (!this.header.currency && !this.header.transaction_currency) {
            this.submitError = i18n.errorCurrencyRequired || 'La moneda transaccional es obligatoria.';
            event.preventDefault();
            return;
          }
          const requiresLines = Boolean(config.sourceApiUrl || config.requiresLines || config.initialSourceType);
          if (requiresLines && !this.lines.some((line) => String(line.item_code || '').trim())) {
            this.submitError = i18n.errorLinesRequired || 'El documento requiere al menos una línea.';
            event.preventDefault();
          }
          const batchErrorTemplate = i18n.errorBatchRequired || 'El item {item_code} requiere lote.';
          const serialErrorTemplate = i18n.errorSerialRequired || 'El item {item_code} requiere número de serie.';
          for (const line of this.lines) {
            if (line.item_code && line.has_batch && !line.batch_id && !line.batch_no) {
              this.submitError = batchErrorTemplate.replace('{item_code}', line.item_code);
              event.preventDefault();
              return;
            }
            if (line.item_code && line.has_serial_no && !line.serial_no) {
              this.submitError = serialErrorTemplate.replace('{item_code}', line.item_code);
              event.preventDefault();
              return;
            }
          }
        },

        syncLineInputs() {
          const root = this.$root || document;
          const fields = ['item_code', 'item_name', 'description', 'uom', 'qty', 'rate', 'amount',
            'discount_percentage', 'discount_amount',
            'batch_id', 'serial_no', 'account', 'warehouse', 'source_warehouse', 'target_warehouse',
            'cost_center', 'unit', 'project', 'remarks', 'source_type', 'source_id', 'source_item_id'];
          const monetaryScales = new Map([
            ['qty', 9], ['rate', 9], ['amount', 4], ['discount_percentage', 4], ['discount_amount', 4]
          ]);
          for (const [index, line] of this.lines.entries()) {
            const excludedLine = this.allowZeroQty && decimal.isZero(line.qty);
            for (const field of fields) {
              const input = root.querySelector(`[name="${field}_${index}"]`);
              if (!input) continue;
              if (excludedLine) {
                // Una línea devuelta por completo no debe enviarse: el
                // servidor exige cantidad positiva y la omite sin item_code.
                input.value = '';
                continue;
              }
              if (field === 'item_code' && input.value) line.item_code = input.value;
              const value = line[field];
              const scale = monetaryScales.get(field);
              const stringValue = scale === undefined ? String(value) : toCurrencyString(value, scale);
              input.value = value === undefined || value === null ? '' : stringValue;
              input.dispatchEvent(new Event('input', { bubbles: true }));
              input.dispatchEvent(new Event('change', { bubbles: true }));
            }
          }
        },

        syncHeaderInputs() {
          const root = this.$root || document;
          for (const field of ['currency', 'transaction_currency']) {
            const input = root.querySelector(`[name="${field}"]`);
            if (input?.value) this.header[field] = input.value;
          }
        },

        get defaultColumns() {
          return [
            { field: 'item_code', label: this.messages.itemCode, width: 2 },
            { field: 'item_name', label: this.messages.itemName, width: 3 },
            { field: 'uom', label: this.messages.uom, width: 1 },
            { field: 'qty', label: this.messages.qty, width: 1 },
            { field: 'rate', label: this.messages.rate, width: 1 },
            { field: 'amount', label: this.messages.amount, width: 1 },
          ];
        },

        get totalAmount() {
          return this._sumLineAmounts(this.lines);
        },

        _sumLineAmounts(lines) {
          return decimal.sum(lines.map((line) => toCurrencyString(line.amount, 4)));
        },

        get documentTaxTotal() {
          return toCurrencyString(this.taxCharges.summary.document_tax_total, 4);
        },

        get grandTotal() {
          return decimal.add(this.totalAmount, this.documentTaxTotal);
        },

        newLine() {
          return {
            uid: createUid(),
            item_code: '',
            item_name: '',
            description: '',
            qty: '1',
            uom: '',
            rate: '0',
            discount_percentage: '0',
            discount_amount: '0',
            amount: '0',
            warehouse: '',
            weight: '',
            weight_uom: '',
            volume: '',
            volume_uom: '',
            batch_id: '',
            serial_no: '',
            has_batch: false,
            has_serial_no: false,
            has_expiry_date: false,
            batch_no: '',
            account: '',
            cost_center: '',
            unit: '',
            project: '',
            remarks: '',
            source_warehouse: '',
            target_warehouse: '',
            source_type: '',
            source_id: '',
            source_item_id: '',
            allowed_uoms: [],
            uom_factors: {},
            ...config.linePrototype
          };
        },

        normalizeLine(line) {
          const base = this.newLine();
          const normalized = { ...base, ...line };
          normalized.uid = normalized.uid || base.uid;
          normalized.allowed_uoms = normalizeAllowedUoms(normalized.allowed_uoms, normalized.uom);
          this.calcAmount(normalized);
          this.syncLineFromItem(normalized, Boolean(normalized.item_name));
          return normalized;
        },

        findItem(itemCode) {
          return this.availableItems.find(matchItemCode(itemCode)) || null;
        },

        getLineUoms(line) {
          const item = this.findItem(line.item_code);
          const allowed = normalizeAllowedUoms(
            item?.allowed_uoms || line.allowed_uoms,
            item?.default_uom || line.uom
          );
          if (!allowed.length) {
            return [...this.availableUoms];
          }
          return this.mapAllowedUomCodes(allowed);
        },

        mapAllowedUomCodes(allowed) {
          const result = [];
          for (const code of allowed) {
            const uom = this._findUomByCode(code);
            result.push(uom || { code, name: code });
          }
          return result;
        },

        _findUomByCode(code) {
          for (const uom of this.availableUoms) {
            if (uom.code === code) return uom;
          }
          return undefined;
        },

        syncLineFromItem(line, keepCustomName, option = null) {
          const item = this.findItem(line.item_code);
          this._applyTrackingFlags(line, item, option);
          if (!item) {
            line.allowed_uoms = normalizeAllowedUoms(line.allowed_uoms, line.uom);
            return;
          }
          if (!keepCustomName || !line.item_name) {
            line.item_name = item.name || line.item_name;
          }
          this._applyItemUom(line, item);
          if ((line.weight === '' || line.weight === null || line.weight === undefined) && item.weight !== undefined && item.weight !== null) {
            line.weight = item.weight;
            line.weight_uom = item.weight_uom || line.weight_uom;
          }
          if ((line.volume === '' || line.volume === null || line.volume === undefined) && item.volume !== undefined && item.volume !== null) {
            line.volume = item.volume;
            line.volume_uom = item.volume_uom || line.volume_uom;
          }
        },

        _applyTrackingFlags(line, item, option) {
          // #1611: los catálogos de ventas/compras pueden omitir los flags de
          // trazabilidad. En ese caso vale el flag de la opción seleccionada;
          // si tampoco existe, se conserva lo que ya tenía la línea (edición).
          const fallback = option || line || {};
          const hasBatch = item?.has_batch ?? fallback.has_batch;
          const hasSerial = item?.has_serial_no ?? fallback.has_serial_no;
          const hasExpiry = item?.has_expiry_date ?? fallback.has_expiry_date;
          line.has_batch = Boolean(hasBatch || hasExpiry);
          line.has_serial_no = Boolean(hasSerial);
          line.has_expiry_date = Boolean(hasExpiry);
          if (!line.has_batch) {
            line.batch_id = '';
            line.batch_no = '';
          }
          if (!line.has_serial_no) line.serial_no = '';
        },

        _applyItemUom(line, item) {
          line.allowed_uoms = normalizeAllowedUoms(item.allowed_uoms, item.default_uom);
          line.uom_factors = item.uom_factors || {};
          const allowedUomSet = new Set(line.allowed_uoms);
          if (line.allowed_uoms.length && !allowedUomSet.has(line.uom)) {
            line.uom = line.allowed_uoms[0];
          }
          if (!line.uom && item.default_uom) line.uom = item.default_uom;
        },

        onItemChange(line, option = null) {
          line.batch_id = '';
          line.batch_no = '';
          line.serial_no = '';
          line.has_batch = false;
          line.has_serial_no = false;
          line.has_expiry_date = false;
          this.syncLineFromItem(line, false, option);
          this.calcAmount(line);
          void this.refreshCatalogPrice(line);
        },

        onItemClear(line) {
          this._invalidateCatalogPriceRequest(line);
          line.item_code = '';
          line.item_name = '';
          line.uom = '';
          line.allowed_uoms = [];
          line.uom_factors = {};
          line.batch_id = '';
          line.batch_no = '';
          line.serial_no = '';
          line.has_batch = false;
          line.has_serial_no = false;
          line.has_expiry_date = false;
          line.weight = '';
          line.weight_uom = '';
          line.volume = '';
          line.volume_uom = '';
          line.source_type = '';
          line.source_id = '';
          line.source_document_no = '';
          line.source_item_id = '';
          line.price_list_name = '';
          line.rate = '0';
          line.amount = '0';
        },

        onUomChange(line, uom) {
          const oldFactor = toCurrencyString(line.uom_factors?.[line.uom], 9);
          const newFactor = toCurrencyString(line.uom_factors?.[uom], 9);
          if (decimal.isPositive(oldFactor) && decimal.isPositive(newFactor)) {
            line.qty = decimal.divide(decimal.multiply(line.qty, oldFactor), newFactor, 9);
            // El backend calcula el importe con esta tasa antes de aplicar su
            // escala Numeric(20, 4); conservar nueve decimales evita cambiar
            // el valor de la línea al convertir una UOM con factor no exacto.
            line.rate = decimal.divide(decimal.multiply(line.rate, newFactor), oldFactor, 9);
          }
          line.uom = uom;
          this.calcAmount(line);
          return this.refreshCatalogPrice(line);
        },

        onRateInput(line) {
          this._invalidateCatalogPriceRequest(line);
          delete line._catalogPriceApplied;
          this.calcAmount(line);
        },

        _invalidateCatalogPriceRequest(line) {
          catalogPriceRequestIds.set(line, ++catalogPriceRequestSequence);
        },

        _seedAppliedCatalogPrices() {
          for (const line of this.lines) {
            if (!line.price_list_name || decimal.isZero(line.rate)) continue;
            line._catalogPriceApplied = {
              signature: JSON.stringify(this._pricingContext(line)),
              rate: toCurrencyString(line.rate, 9),
            };
          }
        },

        _pricingContext(line) {
          return {
            company: this.header.company,
            customer_id: this.header.party || '',
            currency: this.header.currency || this.header.transaction_currency || '',
            item_code: line.item_code,
            qty: decimal.isZero(line.qty) ? '1' : toCurrencyString(line.qty, 9),
            uom: line.uom || '',
            posting_date: this.header.posting_date || '',
          };
        },

        _clearStaleCatalogPrice(line, signature) {
          const applied = line._catalogPriceApplied;
          const currentRate = toCurrencyString(line.rate, 9);
          if (!applied || applied.signature === signature || currentRate !== applied.rate) return;
          line.rate = '0';
          line.price_list_name = '';
          delete line._catalogPriceApplied;
          this.calcAmount(line);
        },

        async refreshCatalogPrice(line) {
          if (!this.enableSalesPriceLookup || line.source_item_id || !line.item_code || !this.header.company) return;
          const requestId = ++catalogPriceRequestSequence;
          catalogPriceRequestIds.set(line, requestId);
          const getPricingContext = () => this._pricingContext(line);
          const requestedContext = getPricingContext();
          const signature = JSON.stringify(requestedContext);
          // Un precio de otra moneda (o fecha, cantidad, UOM, etc.) no debe
          // permanecer en la línea si la nueva consulta falla o no responde.
          this._clearStaleCatalogPrice(line, signature);
          const params = new URLSearchParams(requestedContext);
          try {
            const response = await fetch(`/api/sales/catalog-price?${params.toString()}`, { credentials: 'same-origin' });
            const payload = await response.json();
            if (
              requestId !== catalogPriceRequestIds.get(line) ||
              JSON.stringify(getPricingContext()) !== signature ||
              line.source_item_id ||
              !response.ok ||
              (payload.transaction_currency && payload.transaction_currency !== requestedContext.currency)
            ) return;
            if (payload.price === null) {
              line.rate = '0';
              line.price_list_name = '';
              delete line._catalogPriceApplied;
              this.calcAmount(line);
              return;
            }
            line.rate = toCurrencyString(payload.price, 9);
            line.price_list_name = payload.price_list_name || '';
            line._catalogPriceApplied = { signature, rate: line.rate };
            this.calcAmount(line);
          } catch (err) {
            console.warn('transactionForm catalog price lookup failed', err);
          }
        },

        refreshCatalogPrices() {
          for (const line of this.lines) void this.refreshCatalogPrice(line);
        },

        addRow() {
          this.lines.push(this.newLine());
          this.queueTaxPreview();
        },

        addMultipleRows(count) {
          for (let index = 0; index < count; index += 1) this.addRow();
        },

        insertRow(index, direction) {
          const target = direction < 0 ? index : index + 1;
          this.lines.splice(target, 0, this.newLine());
          this.queueTaxPreview();
        },

        moveRow(index, direction) {
          const target = index + direction;
          if (target < 0 || target >= this.lines.length) return;
          const current = this.lines[index];
          this.lines[index] = this.lines[target];
          this.lines[target] = current;
          this.queueTaxPreview();
        },

        duplicateRow(index) {
          const copy = this.normalizeLine(this.lines[index]);
          copy.uid = createUid();
          this.lines.splice(index + 1, 0, copy);
          this.queueTaxPreview();
        },

        removeRow(index) {
          if (this.lines.length === 1) {
            this.lines[index] = this.newLine();
            this.queueTaxPreview();
            return;
          }
          this.lines.splice(index, 1);
          this.queueTaxPreview();
        },

        calcAmount(line) {
          line.qty = toCurrencyString(line.qty, 9);
          line.rate = toCurrencyString(line.rate, 9);
          line.discount_percentage = toCurrencyString(line.discount_percentage, 4);
          line.discount_amount = toCurrencyString(line.discount_amount, 4);
          if (this.allowManualAmount && decimal.isZero(line.qty)) {
            line.amount = toCurrencyString(line.amount, 4);
            this.queueTaxPreview();
            return;
          }
          const gross = decimal.multiply(line.qty, line.rate);
          if (decimal.isPositive(line.discount_percentage)) {
            const payableShare = decimal.subtract('100', line.discount_percentage);
            line.amount = decimal.divide(decimal.multiply(gross, payableShare), '100', 4);
          } else if (decimal.isPositive(line.discount_amount)) {
            line.amount = decimal.round(decimal.maximum(decimal.subtract(gross, line.discount_amount), '0'), 4);
          } else {
            line.amount = decimal.round(gross, 4);
          }
          this.queueTaxPreview();
        },

        openDetails(index) {
          this.activeIndex = index;
          this.modalLine = this.normalizeLine(this.lines[index]);
          const modalEl = document.getElementById('lineDetailModal');
          if (modalEl) bootstrap.Modal.getOrCreateInstance(modalEl).show();
        },

        saveModalLine() {
          if (this.activeIndex !== null && this.modalLine) {
            this.calcAmount(this.modalLine);
            this.lines[this.activeIndex] = this.normalizeLine(this.modalLine);
          }
          const modalEl = document.getElementById('lineDetailModal');
          if (modalEl) bootstrap.Modal.getOrCreateInstance(modalEl).hide();
          this.queueTaxPreview();
        },

        documentType() {
          if (config.documentType) return config.documentType;
          const chunks = (this.formKey || '').split('.');
          return chunks.length > 1 ? chunks[1] : '';
        },

        supportsFiscalPreview() {
          if (config.enableFiscalPreview === false) return false;
          return FISCAL_PREVIEW_DOCUMENT_TYPES.has(this.documentType());
        },

        supportsLineImport() {
          return LINE_IMPORT_DOCUMENT_TYPES.has(this.documentType());
        },

        buildFiscalPayload() {
          return {
            document_type: this.documentType(),
            company: this.header.company || '',
            currency: this.header.currency || this.header.transaction_currency || '',
            posting_date: this.header.posting_date || '',
            party_type: this.header.party_type || '',
            party_id: this.header.party || '',
            purpose: this.header.purpose || '',
            payment_type: this.header.payment_type || '',
            lines: this.mapLinesToPayload(),
            tax_lines: this.mapTaxLinesToPayload(),
          };
        },

        mapLinesToPayload() {
          const result = [];
          for (const line of this.lines) {
            result.push(this._serializeLine(line));
          }
          return result;
        },

        _serializeLine(line) {
          return {
            uid: line.uid || '',
            item_code: line.item_code || '',
            item_name: line.item_name || '',
            description: line.description || '',
            qty: toCurrencyString(line.qty, 9),
            uom: line.uom || '',
            rate: toCurrencyString(line.rate, 9),
            amount: toCurrencyString(line.amount, 4),
            discount_percentage: toCurrencyString(line.discount_percentage, 4),
            discount_amount: toCurrencyString(line.discount_amount, 4),
            weight: line.weight === '' || line.weight === null || line.weight === undefined ? '' : toCurrencyString(line.weight, 9),
            weight_uom: line.weight_uom || '',
            volume: line.volume === '' || line.volume === null || line.volume === undefined ? '' : toCurrencyString(line.volume, 9),
            volume_uom: line.volume_uom || '',
            batch_id: line.batch_id || '',
            serial_no: line.serial_no || '',
            source_warehouse: line.source_warehouse || '',
            target_warehouse: line.target_warehouse || '',
            warehouse: line.warehouse || '',
          };
        },

        mapTaxLinesToPayload() {
          const result = [];
          for (const line of this.taxCharges.lines) {
            result.push(this._serializeTaxLine(line));
          }
          return result;
        },

        _serializeTaxLine(line) {
          this.syncTaxTreatment(line);
          const accountingTreatment = line.accounting_treatment || 'separate_tax_account';
          return {
            source_rule_id: line.source_rule_id || '',
            manual: Boolean(line.manual),
            concept: line.concept || '',
            type: line.type || 'tax',
            calculation_method: line.calculation_method || 'percentage',
            base_mode: line.base_mode || 'goods',
            base_amount: toCurrencyString(line.base_amount, 4),
            include_concepts: line.include_concepts || [],
            exclude_concepts: line.exclude_concepts || [],
            rate: toCurrencyString(line.rate, 4),
            amount: toCurrencyString(line.amount, 4),
            accounting_treatment: accountingTreatment,
            allocation_method: line.allocation_method || '',
            affects_inventory: accountingTreatment === 'capitalizable_inventory_cost',
            affects_document_total: Boolean(line.affects_document_total),
            included_in_price: Boolean(line.included_in_price),
            account_id: line.account_id || '',
            notes: line.notes || '',
          };
        },

        queueTaxPreview() {
          if (!this.supportsFiscalPreview()) return;
          this._invalidateTaxPreviewRequest();
          const hasWindowTimers = typeof globalThis !== 'undefined' &&
            typeof globalThis.setTimeout === 'function' &&
            typeof globalThis.clearTimeout === 'function';
          if (!hasWindowTimers) return;
          if (this.taxPreviewDebounceId !== null) {
            globalThis.clearTimeout(this.taxPreviewDebounceId);
          }
          this.taxPreviewDebounceId = globalThis.setTimeout(this.executeTaxPreview.bind(this), 250);
        },

        executeTaxPreview() {
          this.taxPreviewDebounceId = null;
          void this.fetchTaxPreview();
        },

        async fetchTaxPreview() {
          this._invalidateTaxPreviewRequest();
          const requestId = taxPreviewRequestId;
          if (!this.supportsFiscalPreview()) {
            this.taxCharges.loading = false;
            this.taxCharges.error = '';
            return;
          }
          if (!this.header.company) {
            this.taxCharges.loading = false;
            return;
          }
          this.taxCharges.loading = true;
          this.taxCharges.error = '';
          await this._executeTaxPreviewRequest(requestId);
        },

        async _executeTaxPreviewRequest(requestId) {
          try {
            const response = await this.requestTaxPreview();
            const data = await response.json();
            if (requestId !== taxPreviewRequestId) return;
            if (!response.ok) {
              const detail = Array.isArray(data?.errors) && data.errors.length
                ? data.errors.join(' ')
                : (data?.message || i18n.errorTaxPreview || 'No se pudo calcular.');
              this._handleTaxPreviewFailure(detail);
              return;
            }
            this.applyTaxPreviewData(data);
          } catch (err) {
            if (requestId !== taxPreviewRequestId) return;
            this.handleTaxPreviewError(err);
          }
        },

        _invalidateTaxPreviewRequest() {
          taxPreviewRequestId += 1;
          if (this.taxPreviewDebounceId !== null && typeof globalThis.clearTimeout === 'function') {
            globalThis.clearTimeout(this.taxPreviewDebounceId);
          }
          this.taxPreviewDebounceId = null;
          this.taxCharges.loading = false;
        },

        handleTaxPreviewError(err) {
          console.warn('transactionForm tax preview failed', err);
          this._handleTaxPreviewFailure(i18n.errorTaxPreview || 'No se pudo calcular.');
        },

        _handleTaxPreviewFailure(message) {
          this.taxCharges.error = message;
          this.taxCharges.profile = null;
          this.taxCharges.lines = (this.taxCharges.lines || []).filter((line) => line.manual);
          this.taxCharges.activeIndex = null;
          this.taxCharges.modalLine = null;
          this.recalculateTaxSummary();
          this.taxCharges.loading = false;
        },

        async requestTaxPreview() {
          const csrfInput = document.querySelector('input[name="csrf_token"]');
          const csrfToken = csrfInput ? csrfInput.value : '';
          return fetch('/api/fiscal/preview', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
            credentials: 'same-origin',
            body: JSON.stringify(this.buildFiscalPayload()),
          });
        },

        applyTaxPreviewData(data) {
          const errors = Array.isArray(data.errors) ? data.errors.filter(Boolean) : [];
          if (errors.length) {
            this._handleTaxPreviewFailure(errors.join(' '));
            return;
          }
          this.taxCharges.error = '';
          this.taxCharges.profile = data.profile || null;
          this.taxCharges.summary = data.summary || this.taxCharges.summary;
          this.taxCharges.lines = Array.isArray(data.tax_lines) ? data.tax_lines : [];
          this.taxCharges.loading = false;
        },

	        openTaxLineDetails(index) {
          this._invalidateTaxPreviewRequest();
	          this.taxCharges.activeIndex = index;
	          this.taxCharges.modalLine = this.normalizeTaxLine(this.taxCharges.lines[index] || {});
	          const modalEl = document.getElementById('taxChargeDetailModal');
	          if (modalEl) bootstrap.Modal.getOrCreateInstance(modalEl).show();
	        },

	        saveTaxLineModal() {
          this._invalidateTaxPreviewRequest();
	          if (this.taxCharges.activeIndex !== null && this.taxCharges.modalLine) {
	            this.syncTaxTreatment(this.taxCharges.modalLine);
	            if (this.taxCharges.modalLine.manual) {
	              this.calcTaxLine(this.taxCharges.modalLine);
	            }
	            this.taxCharges.lines[this.taxCharges.activeIndex] = this.normalizeTaxLine(this.taxCharges.modalLine);
	            this.recalculateTaxSummary();
	          }
	          const modalEl = document.getElementById('taxChargeDetailModal');
	          if (modalEl) bootstrap.Modal.getOrCreateInstance(modalEl).hide();
	        },

	        newTaxLine() {
	          return {
	            line_id: createUid(),
	            source_rule_id: `MANUAL-${createUid().replace(/[^a-zA-Z0-9]/g, "").slice(0, 18)}`,
	            manual: true,
	            concept: i18n.manualTaxConcept || 'Cargo manual',
	            type: 'charge',
	            calculation_method: 'manual',
	            base_mode: 'goods',
	            base_amount: this.totalAmount,
	            rate: 0,
	            amount: 0,
	            accounting_treatment: 'separate_tax_account',
	            allocation_method: 'by_value',
	            affects_inventory: false,
	            affects_document_total: true,
	            included_in_price: false,
	            account_id: '',
	            notes: '',
	          };
	        },

	        normalizeTaxLine(line) {
	          const normalized = { ...this.newTaxLine(), ...line };
	          normalized.manual = Boolean(normalized.manual || String(normalized.source_rule_id || '').startsWith('MANUAL-'));
	          this.syncTaxTreatment(normalized);
	          if (normalized.manual) {
	            this.calcTaxLine(normalized);
	          }
	          return normalized;
	        },

	        syncTaxTreatment(line) {
	          if (!line) return;

	          line.affects_inventory = line.accounting_treatment === 'capitalizable_inventory_cost';
	        },

	        addTaxLine() {
          this._invalidateTaxPreviewRequest();
	          const line = this.newTaxLine();
	          this.taxCharges.lines.push(line);
	          this.taxCharges.activeIndex = this.taxCharges.lines.length - 1;
	          this.taxCharges.modalLine = { ...line };
	          this.recalculateTaxSummary();
	          const modalEl = document.getElementById('taxChargeDetailModal');
	          if (modalEl) bootstrap.Modal.getOrCreateInstance(modalEl).show();
	        },

	        removeTaxLine(index) {
          this._invalidateTaxPreviewRequest();
	          this.taxCharges.lines.splice(index, 1);
	          this.recalculateTaxSummary();
	        },

        calcTaxLine(line) {
          const hasBase = line.base_amount !== null && line.base_amount !== undefined && line.base_amount !== '';
          line.base_amount = toCurrencyString(hasBase ? line.base_amount : this.totalAmount, 4);
          line.rate = toCurrencyString(line.rate, 4);
          line.amount = this.calculateTaxAmount(line);
        },

        calculateTaxAmount(line) {
          if (line.calculation_method === 'percentage') {
            return decimal.divide(decimal.multiply(line.base_amount, line.rate), '100', 4);
          }
          return toCurrencyString(line.amount, 4);
        },

        recalculateTaxSummary() {
          const summary = defaultTaxSummary();
          const lines = this.taxCharges.lines || [];
          const documentTaxTotal = this.calcDocumentTaxTotal(lines);
          const capitalizableTaxTotal = this.calcCapitalizableTaxTotal(lines);
          const separateTaxTotal = this.calcSeparateTaxTotal(lines);
          const withholdingTotal = this.calcWithholdingTotal(lines);
          summary.subtotal = toCurrencyString(this.totalAmount);
          summary.document_tax_total = toCurrencyString(documentTaxTotal);
          summary.capitalizable_tax_total = toCurrencyString(capitalizableTaxTotal);
          summary.separate_tax_total = toCurrencyString(separateTaxTotal);
          summary.withholding_total = toCurrencyString(withholdingTotal);
          summary.grand_total = decimal.add(this.totalAmount, documentTaxTotal);
          this.taxCharges.summary = summary;
        },

        calcDocumentTaxTotal(lines) {
          return this._sumLinesByTaxType(lines, 'affects');
        },

        _sumLinesByTaxType(lines, taxType) {
          const amounts = lines.map((line) => {
            if (taxType === 'affects') return this._taxAmountIfAffects(line);
            if (taxType === 'capitalizable') return this._taxAmountIfCapitalizable(line);
            if (taxType === 'separate') return this._taxAmountIfSeparate(line);
            if (taxType === 'withholding') return this._taxAmountIfWithholding(line);
            return '0';
          });
          return decimal.sum(amounts);
        },

        _taxAmountIfAffects(line) {
          const isWithholding = line.type === 'withholding';
          const isIncludedInPrice = line.included_in_price;
          const notAffectsTotal = line.affects_document_total === false;
          if (isWithholding || isIncludedInPrice || notAffectsTotal) return 0;
          return toCurrencyString(line.amount, 4);
        },

        calcCapitalizableTaxTotal(lines) {
          return this._sumLinesByTaxType(lines, 'capitalizable');
        },

        _taxAmountIfCapitalizable(line) {
          const isCapitalizable = line.accounting_treatment === 'capitalizable_inventory_cost';
          if (!isCapitalizable) return 0;
          return toCurrencyString(line.amount, 4);
        },

        calcSeparateTaxTotal(lines) {
          return this._sumLinesByTaxType(lines, 'separate');
        },

        _taxAmountIfSeparate(line) {
          const isSeparate = line.accounting_treatment === 'separate_tax_account';
          if (!isSeparate) return 0;
          return toCurrencyString(line.amount, 4);
        },

        calcWithholdingTotal(lines) {
          return this._sumLinesByTaxType(lines, 'withholding');
        },

        _taxAmountIfWithholding(line) {
          const isWithholding = line.type === 'withholding';
          if (!isWithholding) return 0;
          return toCurrencyString(line.amount, 4);
        },

	        async fetchSource(apiUrl) {
          if (apiUrl) {
            return this.loadSourceFromUrl(apiUrl);
          } else {
            this.autofillStep = 1;
            void this.fetchSourceDocuments();
          }
        },

        async loadSourceFromUrl(apiUrl) {
          const requestId = this.beginSourceRequest();
          const contextSignature = this.sourceLookupSignature();
          this.sourceHydrationPending = true;
          this.loadingSource = true;
          this.sourceLoadError = '';
          this.sourceItems = [];
          this.autofillStep = 2;
          try {
            const response = await fetch(apiUrl, { credentials: 'same-origin' });
            if (!response.ok) throw new Error(response.statusText || 'source request failed');
            const data = await response.json();
            if (requestId !== sourceRequestSequence || contextSignature !== this.sourceLookupSignature()) return false;
            if (config.sourcePricingFromApi === true && typeof data.pricing_redacted === 'boolean') {
              this.updateSourcePricingVisibility(this.searchCriteria.source_type, data.pricing_redacted);
            }
            if (data.header && typeof data.header === 'object') {
              this.applySourceHeader(data.header);
            }
            this.sourceItems = this.mapSourceItems(data.items);
            return true;
          } catch (err) {
            if (requestId !== sourceRequestSequence || contextSignature !== this.sourceLookupSignature()) return false;
            console.warn('Error al obtener source lines:', err);
            this.sourceLoadError = i18n.errorLoadingSource || 'No se pudieron cargar las líneas del documento origen.';
            return false;
          } finally {
            if (requestId === sourceRequestSequence) {
              this.loadingSource = false;
              this.sourceHydrationPending = false;
            }
          }
        },

        mapSourceItems(rawItems) {
          const items = rawItems || [];
          const result = [];
          for (const item of items) {
            result.push({ ...item, selected: true });
          }
          return result;
        },

        sourceLookupContext() {
          return {
            source_type: this.searchCriteria.source_type || '',
            target_type: this.formKey.split('.')[1] || '',
            company: this.header.company || '',
            party_type: this.header.party_type || '',
            party_id: this.header.party || '',
          };
        },

        selectedSourceIds() {
          return [...new Set(this.sourceDocuments.filter(isItemSelected).map(extractSourceId).filter(Boolean))];
        },

        singleSourceDocumentSelectionActive() {
          return this.singleSourceDocumentTypes.includes(this.searchCriteria.source_type || '');
        },

        isSourceDocumentSelectionDisabled(document) {
          if (!this.singleSourceDocumentSelectionActive()) return false;
          const selectedIds = new Set([
            ...(this.lines || [])
              .filter((line) => line.source_type === this.searchCriteria.source_type && line.source_id)
              .map((line) => line.source_id),
            ...this.sourceDocuments.filter((candidate) => candidate.selected).map((candidate) => candidate.source_id),
          ]);
          return [...selectedIds].some((sourceId) => sourceId !== document.source_id);
        },

        sourceLookupSignature(selectedIds = []) {
          return JSON.stringify({
            ...this.sourceLookupContext(),
            selected_source_ids: [...selectedIds].sort((left, right) => String(left).localeCompare(String(right), "en")),
          });
        },

        beginSourceRequest() {
          this.sourceHydrationPending = false;
          return ++sourceRequestSequence;
        },

        showSourceDocuments() {
          this.beginSourceRequest();
          this.loadingSource = false;
          this.sourceHydrationPending = false;
          this.sourceLoadError = '';
          this.sourceConflicts = [];
          this.sourceItems = [];
          this.autofillStep = 1;
        },

        invalidateSourceSelection() {
          this.beginSourceRequest();
          this.loadingSource = false;
          this.sourceHydrationPending = false;
          this.sourceLoadError = '';
          this.sourceConflicts = [];
          this.sourceDocuments = [];
          this.sourceItems = [];
          this.autofillStep = 1;
        },

        updateSourcePricingVisibility(sourceType = this.searchCriteria.source_type, pricingRedacted = null) {
          const restrictedSource = this.hidePricingForSourceTypes.includes(sourceType || '');
          let showPricing = false;
          if (!restrictedSource) {
            showPricing = sourceType
              ? config.showPricing !== false
              : this.showPricingForManual || config.showPricing !== false;
          }
          if (config.sourcePricingFromApi === true && typeof pricingRedacted === 'boolean') {
            showPricing = !pricingRedacted;
          }
          this.showPricing = showPricing;
          for (const column of this.preferences.columns) {
            if (column.field === 'rate' || column.field === 'amount') {
              column.visible = this.showPricing;
            }
          }
        },

        async fetchSourceDocuments() {
          this.updateSourcePricingVisibility();
          const requestId = this.beginSourceRequest();
          const context = this.sourceLookupContext();
          const contextSignature = this.sourceLookupSignature();
          if (!context.company) {
            this.sourceDocuments = [];
            this.sourceItems = [];
            this.sourceLoadError = '';
            this.loadingSource = false;
            return;
          }
          const params = new URLSearchParams();
          params.append('target_type', context.target_type);
          params.append('company', context.company);
          if (context.source_type) params.append('source_type', context.source_type);
          params.append('party_type', context.party_type);
          params.append('party_id', context.party_id);

          this.sourceDocuments = [];
          this.sourceItems = [];
          this.sourceLoadError = '';
          this.loadingSource = true;
          try {
            const response = await fetch(`/api/document-flow/source-documents?${params.toString()}`, { credentials: 'same-origin' });
            if (!response.ok) throw new Error(response.statusText || 'source documents request failed');
            const data = await response.json();
            if (requestId !== sourceRequestSequence || contextSignature !== this.sourceLookupSignature()) return;
            this.sourceDocuments = this.processSourceDocuments(data.source_documents);
          } catch (err) {
            if (requestId !== sourceRequestSequence || contextSignature !== this.sourceLookupSignature()) return;
            console.warn('Error al obtener source documents:', err);
            this.sourceLoadError = i18n.errorLoadingSourceDocuments || 'No se pudieron cargar los documentos de origen.';
          } finally {
            if (requestId === sourceRequestSequence) this.loadingSource = false;
          }
        },

        processSourceDocuments(rawDocs) {
          const docs = rawDocs || [];
          const result = [];
          const sourceType = this.searchCriteria.source_type;
          for (const doc of docs) {
            if (!sourceType || doc.source_type === sourceType) {
              result.push({ ...doc, selected: false });
            }
          }
          return result;
        },

        resolveSelectionSourceType() {
          if (this.searchCriteria.source_type) return this.searchCriteria.source_type;
          const selectedTypes = [
            ...new Set(
              this.sourceDocuments.filter(isItemSelected).map((doc) => doc.source_type).filter(Boolean)
            ),
          ];
          if (selectedTypes.length === 1) {
            this.searchCriteria.source_type = selectedTypes[0];
          }
          return this.searchCriteria.source_type || '';
        },

        async fetchSourceItems() {
          const selectedIds = this.selectedSourceIds();
          this.resolveSelectionSourceType();
          const requestId = this.beginSourceRequest();
          const context = this.sourceLookupContext();
          const requestSignature = this.sourceLookupSignature(selectedIds);
          if (!selectedIds.length) {
            this.sourceItems = [];
            this.sourceConflicts = [];
            this.sourceLoadError = '';
            this.loadingSource = false;
            return;
          }

          const params = this.buildSourceItemsParams(selectedIds, context);
          this.sourceItems = [];
          this.sourceLoadError = '';
          this.sourceConflicts = [];
          this.loadingSource = true;
          this.autofillStep = 2;
          try {
            const response = await fetch(`/api/document-flow/pending-lines?${params.toString()}`, { credentials: 'same-origin' });
            if (!response.ok) throw new Error(response.statusText || 'source items request failed');
            const data = await response.json();
            if (
              requestId !== sourceRequestSequence ||
              requestSignature !== this.sourceLookupSignature(this.selectedSourceIds())
            ) return;
            if (config.sourcePricingFromApi === true && typeof data.pricing_redacted === 'boolean') {
              this.updateSourcePricingVisibility(context.source_type, data.pricing_redacted);
            }
            this.sourceConflicts = Array.isArray(data.conflicts) ? data.conflicts : [];
            if (this.sourceConflicts.length) {
              this.sourceLoadError = this.describeSourceConflicts(this.sourceConflicts);
              this.sourceItems = [];
              return;
            }
            if (data.header && typeof data.header === 'object') {
              this.applySourceHeader(data.header);
            }
            this.sourceItems = this.mapSourceItems(data.items);
          } catch (err) {
            if (
              requestId !== sourceRequestSequence ||
              requestSignature !== this.sourceLookupSignature(this.selectedSourceIds())
            ) return;
            console.warn('Error al obtener source items:', err);
            this.sourceLoadError = i18n.errorLoadingSource || 'No se pudieron cargar las líneas del documento origen.';
          } finally {
            if (requestId === sourceRequestSequence) this.loadingSource = false;
          }
        },

        buildSourceItemsParams(selectedIds, context = this.sourceLookupContext()) {
          const params = new URLSearchParams();
          params.append('source_type', context.source_type);
          params.append('target_type', context.target_type);
          params.append('company', context.company);
          for (const id of selectedIds) {
            params.append('source_id', id);
          }
          const existingLines = (this.lines || [])
            .filter((line) => line.source_type && line.source_id && line.source_item_id)
            .map((line) => ({
              source_type: line.source_type,
              source_id: line.source_id,
              source_item_id: line.source_item_id,
              qty: line.qty,
            }));
          if (existingLines.length) {
            params.append('target_context', JSON.stringify({ lines: existingLines, header: this.sourceHeaderContext() }));
          } else {
            params.append('target_context', JSON.stringify({ lines: [], header: this.sourceHeaderContext() }));
          }
          return params;
        },

        sourceHeaderContext() {
          const header = this.header || {};
          return {
            company: header.company || '',
            posting_date: header.posting_date || '',
            party: header.party || header.party_id || '',
            party_id: header.party_id || header.party || '',
            party_name: header.party_name || header.party_label || '',
            party_label: header.party_label || header.party_name || '',
            party_type: header.party_type || '',
            payment_type: header.payment_type || '',
            supplier_id: header.supplier_id || '',
            customer_id: header.customer_id || '',
            transaction_currency: header.transaction_currency || header.currency || '',
            currency: header.currency || header.transaction_currency || '',
            base_currency: header.base_currency || '',
            exchange_rate: header.exchange_rate || '',
          };
        },

        describeSourceConflicts(conflicts) {
          const title = i18n.sourceHeaderConflicts || 'La cabecera capturada entra en conflicto con el origen seleccionado.';
          const details = (conflicts || [])
            .map((conflict) => {
              const field = conflict.field || '';
              const current = conflict.current === undefined || conflict.current === null ? '' : String(conflict.current);
              const source = conflict.source === undefined || conflict.source === null ? '' : String(conflict.source);
              return `${field}: ${current} → ${source}`;
            })
            .filter((detail) => detail.trim() !== ': →');
          return details.length ? `${title} ${details.join('; ')}` : title;
        },

        applySourceHeader(header) {
          if (!header || !this.header) return;
          for (const [key, value] of Object.entries(header)) {
            if (value === null || value === undefined || value === '') continue;
            const current = this.header[key];
            if (current === null || current === undefined || current === '') {
              this.header[key] = value;
            }
          }
        },

        applySource() {
          if (this.loadingSource || this.sourceHydrationPending || this.sourceLoadError || this.sourceConflicts.length) return;
          this.updateSourcePricingVisibility();
          this.processSelectedSourceItems();
          this.cleanupEmptyLines();
          if (!this.lines.length) this.addRow();
          this.queueTaxPreview();
        },

        processSelectedSourceItems() {
          for (const item of this.sourceItems) {
            if (item.selected) this.addSourceItemAsLine(item);
          }
        },

        addSourceItemAsLine(item) {
          if (this.lineAlreadyExists(item)) return;
          const line = this.createLineFromSourceItem(item);
          this.lines.push(line);
        },

        lineAlreadyExists(item) {
          return this._hasMatchingSourceLine(this.lines, item);
        },

        _hasMatchingSourceLine(lines, item) {
          for (const line of lines) {
            if (
              line.source_type === item.source_type &&
              line.source_id === item.source_id &&
              line.source_item_id === item.source_item_id
            ) return true;
          }
          return false;
        },

        createLineFromSourceItem(item) {
          const line = this.newLine();
          line.item_code = item.item_code || '';
          line.item_name = item.item_name || '';
          line.description = item.description || line.description || '';
          line.qty = this.normalizeSourceQty(item);
          line.uom = item.uom || '';
          line.rate = toCurrencyString(item.rate, 9);
          if (item.discount_percentage !== undefined && item.discount_percentage !== null) {
            line.discount_percentage = toCurrencyString(item.discount_percentage, 4);
          }
          if (item.discount_amount !== undefined && item.discount_amount !== null) {
            line.discount_amount = toCurrencyString(item.discount_amount, 4);
          }
          line.warehouse = item.warehouse || item.target_warehouse || line.warehouse || '';
          line.source_warehouse = item.source_warehouse || line.source_warehouse || '';
          line.target_warehouse = item.target_warehouse || line.target_warehouse || '';
          line.cost_center = item.cost_center_code || line.cost_center || '';
          line.unit = item.unit_code || line.unit || '';
          line.project = item.project_code || line.project || '';
          line.source_type = item.source_type || '';
          line.source_id = item.source_id || '';
          line.source_document_no = item.source_document_no || '';
          line.source_item_id = item.source_item_id || '';
          this.syncLineFromItem(line, false);
          // #1895: preserve batch/serial/expiry traceability from source line after sync.
          if (item.batch_id !== undefined && item.batch_id !== null && line.has_batch) line.batch_id = item.batch_id;
          if (item.serial_no !== undefined && item.serial_no !== null && line.has_serial_no) line.serial_no = item.serial_no;
          if (item.expiry_date !== undefined && item.expiry_date !== null && line.has_expiry_date) line.expiry_date = item.expiry_date;
          this.calcAmount(line);
          return line;
        },

        normalizeSourceQty(item) {
          const qty = item.qty;
          if (qty !== null && qty !== undefined && qty !== '') return toCurrencyString(qty, 9);
          return toCurrencyString(item.pending_qty, 9);
        },

        cleanupEmptyLines() {
          const filtered = [];
          for (const line of this.lines) {
            if (line.item_code || line.item_name || line.source_id) {
              filtered.push(line);
            }
          }
          this.lines = filtered;
        },

        currencyDecimals() {
          const code = String(this.header.currency || this.header.transaction_currency || '');
          const map = globalThis.__CACAO_CURRENCY_DECIMALS__ || {};
          const configured = Number(map[code]);
          return Number.isInteger(configured) ? Math.max(0, Math.min(configured, 8)) : 2;
        },

        formatMoney(value) {
          const decimals = this.currencyDecimals();
          return decimal.format(value, {
            locale: globalThis.navigator?.language,
            minimumFractionDigits: decimals,
            maximumFractionDigits: decimals,
          });
        },

        serializedTaxLines() {
          return JSON.stringify(
            (this.taxCharges.lines || []).map((line) => ({
              ...line,
              base_amount: toCurrencyString(line.base_amount, 4),
              rate: toCurrencyString(line.rate, 4),
              amount: toCurrencyString(line.amount, 4),
            }))
          );
        },

        serializedTaxSummary() {
          return JSON.stringify(this.taxCharges.summary || {});
        },

        async openImportModal() {
          if (!this.supportsLineImport()) return;
          this._invalidateImportValidation();
          this._invalidateImportFileLoad();
          this.importModal.doctype = this.documentType();
          this.importModal.schema = null;
          this.importModal.pastedText = "";
          this.importModal.parsedRows = [];
          this.importModal.errors = [];
          this.importModal.isValidated = false;
          this.importModal.isInserting = false;

          try {
            const response = await fetch(
              `/api/line-import/schema?doctype=${this.importModal.doctype}`,
              { credentials: "same-origin" }
            );
            const payload = await response.json();
            if (response.ok) {
              this.importModal.schema = payload;
            } else {
              this.importModal.schema = { columns: [] };
              this.importModal.errors = [{ message: payload.error || "No se pudo cargar la plantilla de importación." }];
            }
          } catch (err) {
            console.error("Error fetching import schema:", err);
            this.importModal.schema = { columns: [] };
            this.importModal.errors = [{ message: "No se pudo cargar la plantilla de importación." }];
          } finally {
            const modalEl = document.getElementById("modalImportLines");
            if (modalEl) bootstrap.Modal.getOrCreateInstance(modalEl).show();
          }
        },

        onPasteAreaInput() {
          this._invalidateImportValidation();
          this._invalidateImportFileLoad();
          this.importModal.isValidated = false;
          this.importModal.isInserting = false;
          this.importModal.errors = [];
          this.parsePastedText();
        },

        parsePastedText() {
          const text = this.importModal.pastedText.trim();
          if (!text) {
            this.importModal.parsedRows = [];
            return;
          }

          const lines = text.split(/\r?\n/);
          const rows = lines.map(splitTab);
          const mapped = mapImportedRows(rows, this.importModal.schema);
          this.importModal.parsedRows = mapped.rows;
          if (mapped.errors.length) this.importModal.errors = mapped.errors;
        },

        async validateImport() {
          if (this.importModal.fileLoading || !this.importModal.parsedRows.length) return;
          const validation = this.importValidationSnapshot();
          const validationSignature = JSON.stringify(validation);
          const requestId = ++importValidationRequestId;
          this.importModal.validating = true;
          this.importModal.isValidated = false;
          this.importModal.isInserting = false;
          this.importModal.errors = [];

          const csrfInput = document.querySelector('input[name="csrf_token"]');
          const csrfToken = csrfInput ? csrfInput.value : "";

          try {
            const response = await fetch("/api/line-import/validate", {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": csrfToken,
              },
              credentials: "same-origin",
              body: JSON.stringify(validation),
            });

            const data = await response.json();
            if (
              requestId !== importValidationRequestId ||
              validationSignature !== JSON.stringify(this.importValidationSnapshot())
            ) return;
            if (response.ok && data.valid) {
              this.importModal.isValidated = true;
              this.importModal.parsedRows = data.rows;
            } else {
              this.importModal.errors = data.errors || [{ message: data.error || "No se pudo validar." }];
              this.importModal.isValidated = false;
          this.importModal.isInserting = false;
            }
          } catch (err) {
            if (
              requestId !== importValidationRequestId ||
              validationSignature !== JSON.stringify(this.importValidationSnapshot())
            ) return;
            this.handleImportValidationError(err);
          } finally {
            if (requestId === importValidationRequestId) this.importModal.validating = false;
          }
        },

        importValidationSnapshot() {
          const context = {
            company_id: this.header.company || '',
            currency_id: this.header.currency || '',
          };
          if (this.importModal.doctype === 'journal_entry') {
            context.existing_lines = (this.lines || []).map((line) => ({
              account: line.account || line.item_code || '',
              debit: toCurrencyString(line.debit, 4),
              credit: toCurrencyString(line.credit, 4),
              currency: line.currency || this.header.currency || '',
              exchange_rate: toCurrencyString(line.exchange_rate || 1, 9),
              party_type: line.party_type || '',
              party: line.party || '',
              cost_center: line.cost_center || '',
              project: line.project || '',
              bank_account: line.bank_account || line.bank_account_id || '',
              reference_type: line.reference_type || '',
              reference_name: line.reference_name || line.reference_document || '',
              reference_open_item_id: line.reference_open_item_id || '',
            }));
          }
          return {
            doctype: this.importModal.doctype,
            context,
            rows: this.importModal.parsedRows.map((row) => ({ ...row })),
          };
        },

        _invalidateImportValidation() {
          importValidationRequestId += 1;
          this.importModal.validating = false;
          this.importModal.isValidated = false;
          this.importModal.isInserting = false;
          this.importModal.errors = [];
        },

        _invalidateImportFileLoad() {
          importFileRequestId += 1;
          this.importModal.fileLoading = false;
        },

        handleImportValidationError(err) {
          console.warn('transactionForm import validation failed', err);
          this.importModal.errors = [
            { message: "Error de conexión al validar." },
          ];
        },

        insertImportedLines() {
          if (!this.importModal.isValidated || this.importModal.isInserting) return;
          this.importModal.isInserting = true;
          this.importModal.isValidated = false;
          this.importModal.isInserting = false;

          const rowsToInsert = [...this.importModal.parsedRows];
          this.importModal.parsedRows = [];

          // Safer placeholder clearing: if grid has only one empty row, clear it before appending
          if (
            this.lines.length === 1 &&
            !this.lines[0].item_code &&
            !this.lines[0].account &&
            !this.lines[0].item_name &&
            !this.lines[0].source_id
          ) {
            this.lines = [];
          }

          // Append-only behavior: push to existing lines
          for (const row of rowsToInsert) {
            this._processImportedRow(row);
          }

          if (!this.lines.length) this.addRow();

          const modalEl = document.getElementById("modalImportLines");
          if (modalEl) bootstrap.Modal.getOrCreateInstance(modalEl).hide();
          this.importModal.isInserting = false;
          this.queueTaxPreview();
        },

        _processImportedRow(row) {
          const line = this.newLine();
          for (const key of Object.keys(row)) {
            this._assignRowKeyToLine(line, row, key);
          }

          // Handle specific mappings
          if (row.quantity !== undefined) line.qty = toCurrencyString(row.quantity, 9);
          if (row.rate !== undefined) line.rate = toCurrencyString(row.rate, 9);
          if (row.account !== undefined) line.account = row.account;
          if (row.discount !== undefined) {
            line.discount_percentage = toCurrencyString(row.discount, 4);
            line.discount_amount = '0';
          }
          if (row.discount_percentage !== undefined) {
            line.discount_percentage = toCurrencyString(row.discount_percentage, 4);
            line.discount_amount = '0';
          }
          if (row.discount_amount !== undefined) {
            line.discount_amount = toCurrencyString(row.discount_amount, 4);
            line.discount_percentage = '0';
          }
          if (row.warehouse !== undefined) line.warehouse = row.warehouse;
          if (row.source_warehouse !== undefined) line.source_warehouse = row.source_warehouse;
          if (row.target_warehouse !== undefined) line.target_warehouse = row.target_warehouse;
          if (row.description !== undefined) {
            const desc = String(row.description || '').trim();
            if (desc) {
              line.item_name = desc;
              line.description = desc;
            }
          }

          // Journal Entry specific mapping for debit/credit into value/rate
          if (this.importModal.doctype === "journal_entry") {
            this._applyJournalEntryDebitCredit(line, row);
          }

          if (line.item_code) {
            this.syncLineFromItem(line, Boolean(line.item_name));
          }
          this.calcAmount(line);
          this.lines.push(line);
        },

        _assignRowKeyToLine(line, row, key) {
          if (key in line || key === "item_id") {
            line[key] = row[key];
          }
        },

        _applyJournalEntryDebitCredit(line, row) {
          const debit = toCurrencyString(row.debit, 4);
          const credit = toCurrencyString(row.credit, 4);
          if (decimal.isPositive(debit)) {
            line.rate = debit;
            line.qty = '1';
            line.debit = debit;
            line.credit = '0';
          } else if (decimal.isPositive(credit)) {
            line.rate = decimal.subtract('0', credit);
            line.qty = '1';
            line.debit = '0';
            line.credit = credit;
          }
        },

        async downloadTemplate() {
          if (!this.importModal.schema) return;
          const headers = this.importModal.schema.columns.map(mapColumnHeader);
          const workbook = new ExcelJS.Workbook();
          const worksheet = workbook.addWorksheet("Plantilla");
          worksheet.addRow(headers);
          const buffer = await workbook.xlsx.writeBuffer();
          const blob = new Blob(
            [buffer],
            { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" }
          );
          const url = globalThis.URL.createObjectURL(blob);
          const link = document.createElement('a');
          link.href = url;
          link.download = `${this.importModal.doctype}_template.xlsx`;
          link.click();
          globalThis.URL.revokeObjectURL(url);
        },

        async handleFileUpload(event) {
          this._invalidateImportValidation();
          this._invalidateImportFileLoad();
          const requestId = ++importFileRequestId;
          const file = event.target.files[0];
          this.importModal.parsedRows = [];
          if (!file) return;
          this.importModal.isValidated = false;
          this.importModal.isInserting = false;
          this.importModal.errors = [];
          if (!/\.xlsx$/i.test(file.name || '')) {
            this.importModal.errors = [{ message: "Solo se permiten archivos .xlsx." }];
            this.importModal.parsedRows = [];
            event.target.value = '';
            return;
          }

          this.importModal.fileLoading = true;
          this.importModal.isValidated = false;
          this.importModal.isInserting = false;
          this.importModal.errors = [];

          try {
            const workbook = new ExcelJS.Workbook();
            await workbook.xlsx.load(await file.arrayBuffer());
            if (requestId !== importFileRequestId) return;
            const mapped = mapImportedRows(worksheetToRows(workbook.worksheets[0]), this.importModal.schema);
            this.importModal.parsedRows = mapped.rows;
            if (mapped.errors.length) this.importModal.errors = mapped.errors;
          } catch (err) {
            if (requestId !== importFileRequestId) return;
            console.error("Error processing XLSX:", err);
            this.importModal.parsedRows = [];
            this.importModal.errors = [
              {
                message:
                  err?.code === "FORMULA_NOT_ALLOWED"
                    ? err.message
                    : "Error al procesar el archivo XLSX.",
              },
            ];
          } finally {
            if (requestId === importFileRequestId) this.importModal.fileLoading = false;
          }
        },
      };
    });
  });
}());
