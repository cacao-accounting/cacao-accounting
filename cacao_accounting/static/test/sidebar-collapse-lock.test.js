// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

'use strict';

const assert = require('assert');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const MACROS = path.join(__dirname, '..', '..', 'templates', 'macros.html');

function readSidebarScript() {
  const source = fs.readFileSync(MACROS, 'utf8');
  const scripts = source.match(/<script>([\s\S]*?)<\/script>/g) || [];
  const script = scripts.find((block) => block.includes('ca-sidebar-toggle'));
  assert.ok(script, 'No se encontró el script de la barra lateral');
  return script.replace(/<script>|<\/script>/g, '').replace(/\{\{[\s\S]*?\}\}/g, '""');
}

describe('sidebar collapse lock', function () {
  afterEach(function () {
    delete globalThis.document;
    delete globalThis.window;
  });

  it('keeps the collapsed sidebar narrow while the pointer stays over it', function () {
    const dom = new JSDOM(`<!doctype html><html><body>
      <nav id="BarraLateralMenu" class="ca-sidebar">
        <ul class="nav"><li class="nav-item"><a class="nav-link" href="#"><span class="ca-sidebar-text">Inicio</span></a></li></ul>
        <div class="ca-sidebar-controls">
          <button id="ca-sidebar-toggle" type="button" aria-expanded="true"><i class="bi bi-layout-sidebar-inset"></i></button>
        </div>
      </nav>
    </body></html>`);
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    dom.window.matchMedia = () => ({ matches: true, addEventListener() {} });

    // eslint-disable-next-line no-eval
    (0, eval)(readSidebarScript());

    const sidebar = document.getElementById('BarraLateralMenu');
    const toggle = document.getElementById('ca-sidebar-toggle');

    toggle.click();
    assert.ok(sidebar.classList.contains('is-collapsed'), 'El clic debe colapsar la barra');
    assert.ok(
      sidebar.classList.contains('is-collapse-locked'),
      'El hover no debe reexpandir la barra inmediatamente después del clic'
    );

    sidebar.dispatchEvent(new dom.window.Event('mouseleave'));
    assert.ok(!sidebar.classList.contains('is-collapse-locked'), 'Al salir del puntero se libera el hover');

    toggle.click();
    assert.ok(!sidebar.classList.contains('is-collapsed'), 'El segundo clic debe expandir la barra');
    assert.ok(!sidebar.classList.contains('is-collapse-locked'));
  });
});
