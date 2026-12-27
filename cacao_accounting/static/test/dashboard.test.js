// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

const assert = require("assert");

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function response(data, ok = true) {
  return { ok, json: () => Promise.resolve(data) };
}

function loadDashboard(fetchImpl) {
  globalThis.document = { getElementById: () => null, querySelector: () => null };
  globalThis.fetch = fetchImpl;
  const modulePath = require.resolve("../js/dashboard.js");
  delete require.cache[modulePath];
  require(modulePath);
  const dashboard = globalThis.dashboard();
  dashboard.$nextTick = (callback) => callback();
  return dashboard;
}

async function flushPromises() {
  await new Promise((resolve) => setImmediate(resolve));
}

describe("dashboard", function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.fetch;
    delete globalThis.dashboard;
    delete globalThis.dashboardConfig;
    delete globalThis.Chart;
  });

  it("selects the current open period or the latest open period", function () {
    globalThis.dashboardConfig = {
      initialCompany: "COMP",
      today: "2026-06-15",
      companies: [{ code: "COMP" }],
      periods: [
        { id: "future", entity: "COMP", start: "2027-01-01", end: "2027-12-31", open: true },
        { id: "current", entity: "COMP", start: "2026-01-01", end: "2026-12-31", open: true },
        { id: "other", entity: "OTHER", start: "2026-01-01", end: "2026-12-31", open: true },
      ],
    };
    const dashboard = loadDashboard(() => new Promise(() => {}));
    dashboard.init();
    assert.strictEqual(dashboard.filters.period, "current");

    globalThis.dashboardConfig.today = "2028-01-01";
    const fallback = loadDashboard(() => new Promise(() => {}));
    fallback.init();
    assert.strictEqual(fallback.filters.period, "future");
  });

  it("keeps loading while a newer filter request is pending", async function () {
    const firstRequest = deferred();
    const secondRequest = deferred();
    const requests = [firstRequest, secondRequest];
    const dashboard = loadDashboard(() => requests.shift().promise);
    dashboard.filters.company = "COMP";

    dashboard.fetchData();
    dashboard.filters.period = "PER-NEW";
    dashboard.fetchData();

    firstRequest.resolve(response({ sections: { version: "old" } }));
    await flushPromises();

    assert.strictEqual(dashboard.loading, true);
    assert.strictEqual(dashboard.payload.sections.version, undefined);

    secondRequest.resolve(response({ sections: { version: "new" } }));
    await flushPromises();

    assert.strictEqual(dashboard.loading, false);
    assert.strictEqual(dashboard.payload.sections.version, "new");
  });

  it("hides previous figures while the new period request is pending", async function () {
    const firstRequest = deferred();
    const secondRequest = deferred();
    const requests = [firstRequest, secondRequest];
    const dashboard = loadDashboard(() => requests.shift().promise);
    dashboard.filters.company = "COMP";

    dashboard.fetchData();
    firstRequest.resolve(response({ sections: { version: "old" } }));
    await flushPromises();
    assert.strictEqual(dashboard.payload.sections.version, "old");

    dashboard.filters.period = "PER-NEW";
    dashboard.fetchData();

    assert.deepStrictEqual(dashboard.payload, { sections: {} });
    assert.strictEqual(dashboard.loading, true);

    secondRequest.resolve(response({ sections: { version: "new" } }));
    await flushPromises();

    assert.strictEqual(dashboard.payload.sections.version, "new");
    assert.strictEqual(dashboard.loading, false);
  });

  it("does not let a late response replace newer data or its error state", async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    const dashboard = loadDashboard(() => requests.shift().promise);
    dashboard.filters.company = "COMP";

    dashboard.fetchData();
    dashboard.filters.period = "PER-NEW";
    dashboard.fetchData();
    newRequest.resolve(response({ sections: { version: "new" } }));
    await flushPromises();

    oldRequest.resolve(response({ sections: { version: "old" } }));
    await flushPromises();

    assert.strictEqual(dashboard.payload.sections.version, "new");
    assert.strictEqual(dashboard.error, "");
    assert.strictEqual(dashboard.loading, false);
  });

  it("ignores errors from an obsolete request", async function () {
    const oldRequest = deferred();
    const newRequest = deferred();
    const requests = [oldRequest, newRequest];
    const dashboard = loadDashboard(() => requests.shift().promise);
    dashboard.filters.company = "COMP";

    dashboard.fetchData();
    dashboard.filters.period = "PER-NEW";
    dashboard.fetchData();
    newRequest.resolve(response({ sections: { version: "new" } }));
    await flushPromises();
    oldRequest.reject(new Error("stale network failure"));
    await flushPromises();

    assert.strictEqual(dashboard.payload.sections.version, "new");
    assert.strictEqual(dashboard.error, "");
    assert.strictEqual(dashboard.loading, false);
  });

  it("shows a load error when the current request fails", async function () {
    const currentRequest = deferred();
    const dashboard = loadDashboard(() => currentRequest.promise);
    dashboard.filters.company = "COMP";
    dashboard.payload = { sections: { version: "old" } };

    dashboard.fetchData();
    currentRequest.reject(new Error("network failure"));
    await flushPromises();

    assert.strictEqual(dashboard.error, "No se pudo cargar el dashboard.");
    assert.strictEqual(dashboard.loading, false);
    assert.deepStrictEqual(dashboard.payload, { sections: {} });
  });

  it("invalidates pending requests when the company filter is cleared", async function () {
    const pendingRequest = deferred();
    const dashboard = loadDashboard(() => pendingRequest.promise);
    dashboard.filters.company = "COMP";
    dashboard.fetchData();

    dashboard.filters.company = "";
    dashboard.fetchData();
    pendingRequest.resolve(response({ sections: { version: "stale" } }));
    await flushPromises();

    assert.deepStrictEqual(dashboard.payload, { sections: {} });
    assert.strictEqual(dashboard.loading, false);
    assert.strictEqual(dashboard.error, "");
  });

  it("exposes loading state for a pending request and clears it on success", async function () {
    globalThis.dashboardConfig = { messages: { dashboardLoading: "Cargando dashboard..." } };
    const pendingRequest = deferred();
    const dashboard = loadDashboard(() => pendingRequest.promise);
    dashboard.filters.company = "COMP";

    dashboard.fetchData();

    assert.strictEqual(dashboard.loading, true);
    assert.strictEqual(dashboard.error, "");
    assert.deepStrictEqual(dashboard.payload, { sections: {} });

    pendingRequest.resolve(response({ sections: { version: "ok" } }));
    await flushPromises();

    assert.strictEqual(dashboard.loading, false);
    assert.strictEqual(dashboard.payload.sections.version, "ok");
  });

  it("uses the warehouse to distinguish repeated inventory item rows", function () {
    const dashboard = loadDashboard(() => Promise.resolve(response({ sections: {} })));

    const firstKey = dashboard.rowKey({ item_code: "ITEM-001", warehouse: "Bodega Norte" });
    const secondKey = dashboard.rowKey({ item_code: "ITEM-001", warehouse: "Bodega Sur" });

    assert.notStrictEqual(firstKey, secondKey);
  });

  it("uses the customer identity to distinguish rows with the same visible name", function () {
    const dashboard = loadDashboard(() => Promise.resolve(response({ sections: {} })));

    const firstKey = dashboard.rowKey({ customer_id: "CUSTOMER-1", name: "Acme SA" });
    const secondKey = dashboard.rowKey({ customer_id: "CUSTOMER-2", name: "Acme SA" });

    assert.notStrictEqual(firstKey, secondKey);
  });

  it("preserves sub-cent stock quantities in the inventory table", function () {
    const dashboard = loadDashboard(() => Promise.resolve(response({ sections: {} })));

    const formatted = dashboard.formatQuantity("0.004");
    const quantityCell = dashboard.tableCells("inventory", {
      item_code: "ITEM-001",
      item_name: "Art?culo fraccionado",
      warehouse: "Bodega Norte",
      current_qty: "0.004",
    })[2];

    assert.notStrictEqual(formatted, "0");
    assert.notStrictEqual(formatted, "0,00");
    assert.strictEqual(quantityCell.value, formatted);
  });

  it("keeps nine decimals available for the stored unit precision", function () {
    const dashboard = loadDashboard(() => Promise.resolve(response({ sections: {} })));

    assert.match(dashboard.formatQuantity("0.000000001"), /^0[.,]000000001$/);
  });

  it("preserves large decimal KPI, table and quantity values", function () {
    const dashboard = loadDashboard(() => Promise.resolve(response({ sections: {} })));
    const formatted = dashboard.formatCurrency("9007199254740993.20", "NIO");

    assert.ok(formatted.includes("9,007,199,254,740,993.20"));
    assert.ok(!formatted.includes("9,007,199,254,740,994"));
    assert.strictEqual(dashboard.formatKpi({ format: "money", value: "9007199254740993.20", currency: "NIO" }), formatted);
    assert.strictEqual(dashboard.formatQuantity("12345678901.000000001"), "12,345,678,901.000000001");
    const salesTotal = dashboard.tableCells("sales", { name: "Cliente", total: "9007199254740993.20", currency: "NIO" })[1];
    assert.strictEqual(salesTotal.value, formatted);
  });

  it("falls back safely when currency code is invalid", function () {
    const dashboard = loadDashboard(() => Promise.resolve(response({ sections: {} })));

    assert.strictEqual(dashboard.formatCurrency(1234.5, "PE NT"), "1234.5");
    assert.strictEqual(dashboard.formatKpi({ format: "money", value: 10, currency: "pesos" }), "10");
  });

  it("keeps number formatting resilient to formatter failures", function () {
    const dashboard = loadDashboard(() => Promise.resolve(response({ sections: {} })));
    const original = Intl.NumberFormat;
    Intl.NumberFormat = function () {
      throw new RangeError("boom");
    };
    try {
      assert.strictEqual(dashboard.formatNumber(42), "42");
      assert.strictEqual(dashboard.formatQuantity(0.004), "0.004");
    } finally {
      Intl.NumberFormat = original;
    }
  });

  it("labels monthly chart points with the year when the series spans years", function () {
    const captured = [];
    globalThis.Chart = class {
      constructor(_canvas, configuration) {
        captured.push(configuration);
      }

      destroy() {}
    };
    const dashboard = loadDashboard(() => Promise.resolve(response({ sections: {} })));
    dashboard.payload.sections = {
      accounting: {
        charts: {
          monthly_result: [
            { year: 2025, month: 1, income: "100", expenses: "0" },
            { year: 2026, month: 1, income: "200", expenses: "0" },
          ],
        },
      },
      sales: {
        charts: {
          trend: [
            { year: 2025, month: 1, total: "100" },
            { year: 2026, month: 1, total: "200" },
          ],
        },
      },
    };

    globalThis.document = {
      getElementById: (id) => ({ id }),
      documentElement: { dataset: { theme: "light" } },
      querySelector: () => null,
    };
    dashboard.renderCharts();

    assert.deepStrictEqual(captured[0].data.labels, ["Ene 2025", "Ene 2026"]);
    assert.deepStrictEqual(captured[1].data.labels, ["Ene 2025", "Ene 2026"]);
    delete globalThis.Chart;
  });

  it("keeps the month-only label for payloads without a year", function () {
    const dashboard = loadDashboard(() => Promise.resolve(response({ sections: {} })));

    assert.strictEqual(dashboard.periodLabel({ month: 5 }), "May");
    assert.strictEqual(dashboard.periodLabel({ year: 2026, month: 5 }), "May 2026");
  });
});
