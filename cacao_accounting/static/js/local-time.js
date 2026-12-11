/* SPDX-License-Identifier: Apache-2.0
 * SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
 *
 * Presentación local de instantes UTC (#2599).
 *
 * El servidor entrega instantes ISO 8601 en UTC dentro de
 * <time datetime="..." data-ca-local-time>. Este helper los muestra en la
 * zona horaria local del navegador o WebView, sin alterar el instante ni la
 * fecha contable. Si el usuario tiene una zona configurada explícitamente
 * (globalThis.__CACAO_TIMEZONE__, igual que #1514), se respeta; en caso
 * contrario se usa la zona local del navegador o WebView.
 */
(function () {
  'use strict';

  var DEFAULT_OPTIONS = {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    timeZoneName: 'short',
  };

  function configuredTimeZone() {
    var configured = globalThis.__CACAO_TIMEZONE__;
    if (!configured) {
      return undefined;
    }
    try {
      new Intl.DateTimeFormat(undefined, { timeZone: configured });
      return configured;
    } catch (error) {
      return undefined;
    }
  }

  function resolvedOptions(options) {
    var resolved = Object.assign({}, DEFAULT_OPTIONS, options || {});
    if (!resolved.timeZone) {
      var timeZone = configuredTimeZone();
      if (timeZone) {
        resolved.timeZone = timeZone;
      }
    }
    return resolved;
  }

  function formatLocalTimes(root, options) {
    var scope = root || document;
    var elements = scope.querySelectorAll('time[data-ca-local-time]');
    var formatterOptions = resolvedOptions(options);
    Array.prototype.forEach.call(elements, function (element) {
      var raw = element.getAttribute('datetime');
      if (!raw) {
        return;
      }
      var instant = new Date(raw);
      if (isNaN(instant.getTime())) {
        return;
      }
      element.textContent = new Intl.DateTimeFormat(undefined, formatterOptions).format(instant);
      element.setAttribute('title', instant.toISOString());
      // Evita reformatear (y realimentar al observador) el mismo nodo.
      element.removeAttribute('data-ca-local-time');
    });
  }

  function observeDynamicContent() {
    if (typeof MutationObserver === 'undefined' || !document.body) {
      return;
    }
    new MutationObserver(function () {
      formatLocalTimes(document);
    }).observe(document.body, { childList: true, subtree: true });
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', function () {
        formatLocalTimes(document);
        observeDynamicContent();
      });
    } else {
      formatLocalTimes(document);
      observeDynamicContent();
    }
  }

  globalThis.CacaoLocalTime = { formatLocalTimes: formatLocalTimes };
})();
