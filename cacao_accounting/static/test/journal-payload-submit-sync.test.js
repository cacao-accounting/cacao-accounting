// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose MORENO Reyes

"use strict";

const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const TEMPLATE = path.join(
  __dirname,
  "..",
  "..",
  "contabilidad",
  "templates",
  "contabilidad",
  "journal_nuevo.html",
);

function loadFactory() {
  const source = fs.readFileSync(TEMPLATE, "utf8");
  const scripts = source.match(/<script>([\s\S]*?)<\/script>/g) || [];
  const script = scripts.find((block) =>
    block.includes("globalThis.journalEntryForm"),
  );
  assert.ok(script, "No se encontró journalEntryForm en la plantilla");
  const executable = script
    .replace(/<script>|<\/script>/g, "")
    .replace(/\{\{[\s\S]*?\}\}/g, "");
  globalThis.cacaoLocalIsoDate = () => "2026-05-15";
  // eslint-disable-next-line no-eval
  (0, eval)(executable);
  return globalThis.journalEntryForm;
}

describe("journal payload submit sync", function () {
  afterEach(function () {
    delete globalThis.journalEntryForm;
    delete globalThis.cacaoLocalIsoDate;
    delete globalThis.document;
  });

  it("sincroniza el payload oculto dentro del evento submit", function () {
    globalThis.document = {
      getElementById(id) {
        return id === "naming_series_id" ? { value: "SER-2662" } : null;
      },
      querySelector() {
        return null;
      },
      addEventListener() {},
    };
    const payloadInput = { value: "" };
    const form = {
      querySelector(selector) {
        return selector === 'input[name="journal_payload"]'
          ? payloadInput
          : null;
      },
    };
    const factory = loadFactory();
    const component = factory({
      messages: {},
      initialJournal: {
        company: "cacao",
        naming_series_id: "SER-2662",
        posting_date: "2026-05-15",
        transaction_currency: "NIO",
        lines: [
          { account: "1101", debit: "2000", credit: "", currency: "NIO" },
        ],
      },
    });

    component.prepareSubmit({ preventDefault() {}, target: form });

    assert.ok(payloadInput.value);
    const submitted = JSON.parse(payloadInput.value);
    assert.strictEqual(submitted.lines.length, 1);
    assert.strictEqual(submitted.lines[0].account, "1101");
    assert.strictEqual(submitted.lines[0].debit, "2000");
    assert.strictEqual(submitted.naming_series_id, "SER-2662");
  });
});
