// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2025 - 2026 William Jose Moreno Reyes

const assert = require('assert');
const { createEnvironment } = require('./setup');

describe('smart-select option pointer', function () {
  it('previene el mousedown sobre una opción para conservar el foco del input', function () {
    const environment = createEnvironment();
    try {
      const root = environment.document.createElement('div');
      root.innerHTML =
        '<button class="ca-smart-select-option" type="button">Opcion</button>' +
        '<button class="otro-control" type="button">Otro</button>';
      environment.document.body.appendChild(root);

      const component = environment.factory({ doctype: 'company', name: 'company' }, root);
      component.$el = root;
      component.init();

      const optionDown = new environment.window.MouseEvent('mousedown', { bubbles: true, cancelable: true });
      root.querySelector('.ca-smart-select-option').dispatchEvent(optionDown);
      assert.strictEqual(optionDown.defaultPrevented, true);

      const otherDown = new environment.window.MouseEvent('mousedown', { bubbles: true, cancelable: true });
      root.querySelector('.otro-control').dispatchEvent(otherDown);
      assert.strictEqual(otherDown.defaultPrevented, false);

      component.destroy();
    } finally {
      environment.window.close();
    }
  });
});
