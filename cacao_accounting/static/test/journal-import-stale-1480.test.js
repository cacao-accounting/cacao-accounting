// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2025 - 2026 William Jose Moreno Reyes

const assert = require("assert");
const fs = require("fs");
const path = require("path");

const TEMPLATE = path.join(
  __dirname,
  "../../contabilidad/templates/contabilidad/journal_nuevo.html",
);

function loadJournalForm() {
  const html = fs.readFileSync(TEMPLATE, "utf8");
  const match = html.match(/<script>([\s\S]*?)<\/script>/);
  const script = match[1]
    .replace(/{{[\s\S]*?}}/g, "x")
    .replace(/{%[\s\S]*?%}/g, "");

  globalThis.document = {
    getElementById: () => null,
    querySelector: () => null,
  };
  globalThis.Alpine = { data: () => {} };
  globalThis.bootstrap = {
    Modal: { getOrCreateInstance: () => ({ show() {}, hide() {} }) },
  };
  globalThis.cacaoLocalIsoDate = () => "2026-01-01";

  new Function(script)();
  return globalThis.journalEntryForm;
}

function flushPromises() {
  return new Promise((resolve) => setImmediate(resolve));
}

describe("journal import validation (#1480)", function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.Alpine;
    delete globalThis.bootstrap;
    delete globalThis.cacaoLocalIsoDate;
    delete globalThis.fetch;
    delete globalThis.journalEntryForm;
  });

  it("ignores an old validation response after pasted rows change", async function () {
    let resolveFetch;
    globalThis.fetch = () =>
      new Promise((resolve) => {
        resolveFetch = resolve;
      });
    const factory = loadJournalForm();
    const component = factory({ messages: {}, initialJournal: {} });
    component.header.company = "cacao";
    component.importModal.schema = {
      columns: [
        { key: "account", label: "Cuenta" },
        { key: "debit", label: "Debe" },
        { key: "credit", label: "Haber" },
      ],
    };
    component.importModal.parsedRows = [{ account: "OLD", debit: "1", credit: "0" }];

    component.validateImport();
    component.importModal.pastedText = "account\tdebit\tcredit\nNEW\t2\t0";
    component.parseImportedText();

    resolveFetch({
      ok: true,
      json: () =>
        Promise.resolve({
          valid: true,
          rows: [{ account: "OLD", debit: "1", credit: "0" }],
        }),
    });
    await flushPromises();
    await flushPromises();

    assert.strictEqual(component.importModal.isValidated, false);
    assert.strictEqual(component.importModal.parsedRows[0].account, "NEW");
    assert.strictEqual(component.importModal.validating, false);
  });

  it("applies the response while the rows remain unchanged", async function () {
    globalThis.fetch = async () => ({
      ok: true,
      json: () =>
        Promise.resolve({
          valid: true,
          rows: [{ account: "UNCHANGED", debit: "1", credit: "0" }],
        }),
    });
    const factory = loadJournalForm();
    const component = factory({ messages: {}, initialJournal: {} });
    component.header.company = "cacao";
    component.importModal.parsedRows = [{ account: "UNCHANGED", debit: "1", credit: "0" }];

    component.validateImport();
    await flushPromises();
    await flushPromises();

    assert.strictEqual(component.importModal.isValidated, true);
    assert.strictEqual(component.importModal.parsedRows[0].account, "UNCHANGED");
    assert.strictEqual(component.importModal.validating, false);
  });
});

describe("journal XLSX import keeps newer pasted rows (#1454)", function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.Alpine;
    delete globalThis.bootstrap;
    delete globalThis.cacaoLocalIsoDate;
    delete globalThis.fetch;
    delete globalThis.journalEntryForm;
  });

  it("ignores a file response after the paste area changes", async function () {
    let resolveFetch;
    globalThis.fetch = () =>
      new Promise((resolve) => {
        resolveFetch = resolve;
      });
    const factory = loadJournalForm();
    const component = factory({ messages: {}, initialJournal: {} });
    component.importModal.schema = {
      columns: [
        { key: "account", label: "Cuenta" },
        { key: "debit", label: "Debe" },
        { key: "credit", label: "Haber" },
      ],
    };

    const pendingUpload = component.handleFileUpload({ target: { files: [{}], value: "" } });
    await flushPromises();
    component.importModal.pastedText = "account\tdebit\tcredit\nNEW\t2\t0";
    component.onPasteAreaInput();
    resolveFetch({
      ok: true,
      json: () =>
        Promise.resolve({
          valid: true,
          rows: [{ account: "OLD", debit: "1", credit: "0" }],
        }),
    });
    await pendingUpload;
    await flushPromises();

    assert.strictEqual(component.importModal.pastedText, "account\tdebit\tcredit\nNEW\t2\t0");
    assert.strictEqual(component.importModal.parsedRows[0].account, "NEW");
    assert.strictEqual(component.importModal.fileLoading, false);
  });
});

describe("journal import reopen invalidates pending validation (#1453)", function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.Alpine;
    delete globalThis.bootstrap;
    delete globalThis.cacaoLocalIsoDate;
    delete globalThis.fetch;
    delete globalThis.journalEntryForm;
  });

  it("does not apply a validation started before the modal was reopened", async function () {
    let resolveValidation;
    globalThis.fetch = (url) =>
      url.includes("/api/line-import/validate")
        ? new Promise((resolve) => {
            resolveValidation = resolve;
          })
        : Promise.resolve({ ok: true, json: async () => ({ columns: [] }) });
    const factory = loadJournalForm();
    const component = factory({ messages: {}, initialJournal: {} });
    component.header.company = "cacao";
    component.importModal.schema = {
      columns: [
        { key: "account", label: "Cuenta" },
        { key: "debit", label: "Debe" },
        { key: "credit", label: "Haber" },
      ],
    };
    component.importModal.parsedRows = [{ account: "OLD", debit: "1", credit: "0" }];

    component.validateImport();
    component.openImportModal();
    resolveValidation({
      ok: true,
      json: async () => ({ valid: true, rows: [{ account: "OLD", debit: "1", credit: "0" }] }),
    });
    await flushPromises();
    await flushPromises();

    assert.strictEqual(component.importModal.isValidated, false);
    assert.deepStrictEqual(component.importModal.parsedRows, []);
  });
});
