// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

const assert = require("assert");

function loadLocalTime() {
  const modulePath = require.resolve("../js/local-time.js");
  delete require.cache[modulePath];
  require(modulePath);
  return globalThis.CacaoLocalTime;
}

function fakeElement(datetime) {
  const attributes = { datetime: datetime };
  return {
    textContent: "",
    getAttribute: (name) => attributes[name],
    setAttribute: (name, value) => {
      attributes[name] = value;
    },
    removeAttribute: (name) => {
      delete attributes[name];
    },
    attributes,
  };
}

function fakeRoot(elements) {
  return { querySelectorAll: () => elements };
}

describe("presentación local de instantes UTC (#2599)", function () {
  afterEach(function () {
    delete globalThis.__CACAO_TIMEZONE__;
    delete globalThis.CacaoLocalTime;
  });

  it("muestra el mismo instante en la zona configurada del usuario", function () {
    globalThis.__CACAO_TIMEZONE__ = "America/Managua";
    const localTime = loadLocalTime();
    const element = fakeElement("2026-11-02T05:30:00Z");

    localTime.formatLocalTimes(fakeRoot([element]));

    // 05:30Z es la noche anterior en Managua (UTC-6); el formato exacto
    // depende del locale del navegador (12 o 24 horas, «PM» o «p. m.»).
    assert.match(element.textContent, /11:30:00\s*(?:[ap]\.?\s*m\.?)|23:30:00/i);
    assert.match(element.textContent, /11\/01\/2026|01\/11\/2026/);
    assert.strictEqual(element.attributes.title, "2026-11-02T05:30:00.000Z");
  });

  it("no altera elementos sin instante válido", function () {
    const localTime = loadLocalTime();
    const vacio = fakeElement("");
    const invalido = fakeElement("no-es-fecha");

    localTime.formatLocalTimes(fakeRoot([vacio, invalido]));

    assert.strictEqual(vacio.textContent, "");
    assert.strictEqual(invalido.textContent, "");
  });

  it("cae a la zona local del entorno si la configurada es inválida", function () {
    globalThis.__CACAO_TIMEZONE__ = "Zona/Inventada";
    const localTime = loadLocalTime();
    const element = fakeElement("2026-11-02T05:30:00Z");

    assert.doesNotThrow(() => localTime.formatLocalTimes(fakeRoot([element])));
    assert.notStrictEqual(element.textContent, "");
  });
});
