// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2025 - 2026 William Jose Moreno Reyes

'use strict';

const { expect } = require('chai');
const { JSDOM } = require('jsdom');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const MENSAJE_EXISTE = 'El código AC-01 ya existe para esta compañía.';
const MENSAJE_ERROR = 'No se pudo verificar el código. Se validará al guardar.';

function createComponent(fetchImpl, overrides) {
  const dom = new JSDOM(
    '<!doctype html><form id="form-cuenta"><input id="code" value="AC-01"><input id="entidad" value="cacao"></form>',
    { url: 'http://localhost/' }
  );
  const { window } = dom;
  let factory;
  window.fetch = fetchImpl;
  window.Alpine = {
    data(name, callback) {
      if (name === 'uniqueCodeCheck') factory = callback;
    },
  };

  const source = fs.readFileSync(path.join(__dirname, '..', 'js', 'unique-code-check.js'), 'utf8');
  vm.runInContext(source, vm.createContext(window));
  window.document.dispatchEvent(new window.Event('alpine:init'));

  const config = Object.assign(
    {
      model: 'account',
      endpoint: '/accounting/unique-code',
      codeSelector: '#code',
      entitySelector: '#entidad',
      formSelector: '#form-cuenta',
      messages: { checking: 'Verificando...', error: MENSAJE_ERROR },
    },
    overrides || {}
  );
  const component = factory(config);
  component.init();
  return { component, window };
}

function jsonResponse(payload, ok) {
  return async () => ({
    ok: ok === undefined ? true : ok,
    json: async () => payload,
  });
}

describe('uniqueCodeCheck', function () {
  it('avisa cuando el código ya existe al salir del campo', async function () {
    const urls = [];
    const { component, window } = createComponent(async (url) => {
      urls.push(new URL(url, 'http://localhost'));
      return jsonResponse({ exists: true, message: MENSAJE_EXISTE })();
    });

    window.document.querySelector('#code').dispatchEvent(new window.Event('blur'));
    await new Promise((resolve) => setImmediate(resolve));

    expect(urls).to.have.length(1);
    expect(urls[0].searchParams.get('model')).to.equal('account');
    expect(urls[0].searchParams.get('entity')).to.equal('cacao');
    expect(urls[0].searchParams.get('code')).to.equal('AC-01');
    expect(component.exists).to.equal(true);
    expect(component.message).to.equal(MENSAJE_EXISTE);
    expect(component.checking).to.equal(false);
  });

  it('bloquea el submit cuando el código existe', async function () {
    const { component } = createComponent(jsonResponse({ exists: true, message: MENSAJE_EXISTE }));
    let enviado = false;
    const event = {
      preventDefaultCalled: false,
      preventDefault() {
        this.preventDefaultCalled = true;
      },
      target: { submit: () => (enviado = true) },
    };

    await component.submit(event);

    expect(event.preventDefaultCalled).to.equal(true);
    expect(enviado).to.equal(false);
    expect(component.exists).to.equal(true);
  });

  it('permite el submit cuando el código está disponible', async function () {
    const { component } = createComponent(jsonResponse({ exists: false, message: '' }));
    let enviado = false;
    const event = {
      preventDefault() {},
      target: { submit: () => (enviado = true) },
    };

    await component.submit(event);

    expect(enviado).to.equal(true);
    expect(component.exists).to.equal(false);
    expect(component.message).to.equal('');
  });

  it('no bloquea el guardado si la consulta falla y deja que el servidor valide', async function () {
    const { component } = createComponent(async () => ({ ok: false, json: async () => ({}) }));
    let enviado = false;
    const event = {
      preventDefault() {},
      target: { submit: () => (enviado = true) },
    };

    await component.submit(event);

    expect(enviado).to.equal(true);
    expect(component.exists).to.equal(false);
    expect(component.message).to.equal(MENSAJE_ERROR);
  });

  it('omite la consulta cuando faltan código o compañía', async function () {
    let llamadas = 0;
    const { component, window } = createComponent(async () => {
      llamadas += 1;
      return jsonResponse({ exists: true, message: MENSAJE_EXISTE })();
    });
    window.document.querySelector('#code').value = '';

    const existe = await component.check();

    expect(existe).to.equal(false);
    expect(llamadas).to.equal(0);
    expect(component.exists).to.equal(false);
    expect(component.message).to.equal('');
  });

  it('envía exclude_id al editar para no marcar el propio registro', async function () {
    const urls = [];
    const { component } = createComponent(
      async (url) => {
        urls.push(new URL(url, 'http://localhost'));
        return jsonResponse({ exists: false, message: '' })();
      },
      { excludeId: 'ACCOUNT-1' }
    );

    await component.check();

    expect(urls[0].searchParams.get('exclude_id')).to.equal('ACCOUNT-1');
  });
});
