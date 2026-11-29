// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

const assert = require("assert");

function loadLocalIsoDate() {
  globalThis.window = { crypto: { randomUUID: () => "uuid-test" } };
  globalThis.document = {
    addEventListener: () => {},
    querySelector: () => null,
    getElementById: () => null,
  };
  globalThis.bootstrap = {
    Modal: {
      getOrCreateInstance: () => ({ show() {}, hide() {} }),
    },
  };
  globalThis.Alpine = { data: () => {} };
  const modulePath = require.resolve("../js/transaction-form.js");
  delete require.cache[modulePath];
  require(modulePath);
  return globalThis.cacaoLocalIsoDate;
}

function localDate(date) {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

describe("zona horaria de la fecha contable (#1514)", function () {
  afterEach(function () {
    delete globalThis.__CACAO_TIMEZONE__;
    delete globalThis.cacaoLocalIsoDate;
    delete globalThis.cacaoIsoDateInTimeZone;
  });

  it("usa la zona configurada para el día calendario", function () {
    globalThis.__CACAO_TIMEZONE__ = "America/Managua";
    const isoDate = loadLocalIsoDate();

    assert.strictEqual(isoDate(new Date("2026-11-02T05:30:00Z")), "2026-11-01");
  });

  it("no adelanta el día en husos al este de UTC", function () {
    globalThis.__CACAO_TIMEZONE__ = "Asia/Tokyo";
    const isoDate = loadLocalIsoDate();

    assert.strictEqual(isoDate(new Date("2026-11-02T05:30:00Z")), "2026-11-02");
  });

  it("respeta cambios de mes y de año en la zona configurada", function () {
    globalThis.__CACAO_TIMEZONE__ = "America/Managua";
    const isoDate = loadLocalIsoDate();

    assert.strictEqual(isoDate(new Date("2027-01-01T03:00:00Z")), "2026-12-31");
    assert.strictEqual(isoDate(new Date("2026-12-01T05:30:00Z")), "2026-11-30");
  });

  it("cae al sistema cuando la zona configurada es inválida", function () {
    globalThis.__CACAO_TIMEZONE__ = "Invalid/Zone";
    const isoDate = loadLocalIsoDate();
    const instant = new Date("2026-11-02T05:30:00Z");

    assert.strictEqual(isoDate(instant), localDate(instant));
  });

  it("cae al sistema cuando no hay configuración", function () {
    const isoDate = loadLocalIsoDate();
    const instant = new Date("2026-11-02T05:30:00Z");

    assert.strictEqual(isoDate(instant), localDate(instant));
  });
});
