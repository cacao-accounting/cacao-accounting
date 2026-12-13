// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2025 - 2026 William Jose Moreno Reyes

/**
 * Validacion previa de codigos unicos por compania.
 *
 * El componente consulta el endpoint compartido al salir del campo de codigo,
 * al cambiar la compania y antes de enviar el formulario. Si el codigo ya
 * existe muestra el mensaje devuelto por el servidor y bloquea el POST. El
 * servidor sigue siendo la autoridad final: este control solo evita enviar un
 * formulario que ya se sabe invalido.
 */
document.addEventListener('alpine:init', () => {
  Alpine.data('uniqueCodeCheck', (config) => ({
    checking: false,
    exists: false,
    message: '',
    requestId: 0,

    init() {
      this.handleCodeBlur = () => this.check();
      this.handleEntityChange = () => this.check();
      this.handleSubmit = (event) => this.submit(event);

      this.codeElement?.addEventListener('blur', this.handleCodeBlur);
      this.entityElement?.addEventListener('change', this.handleEntityChange);
      this.formElement?.addEventListener('submit', this.handleSubmit);
    },

    destroy() {
      this.codeElement?.removeEventListener('blur', this.handleCodeBlur);
      this.entityElement?.removeEventListener('change', this.handleEntityChange);
      this.formElement?.removeEventListener('submit', this.handleSubmit);
    },

    get codeElement() {
      return document.querySelector(config.codeSelector);
    },

    get entityElement() {
      return document.querySelector(config.entitySelector);
    },

    get formElement() {
      return document.querySelector(config.formSelector);
    },

    reset() {
      this.requestId += 1;
      this.checking = false;
      this.exists = false;
      this.message = '';
    },

    /**
     * Consulta el endpoint compartido y actualiza el aviso del componente.
     *
     * @returns {Promise<boolean>} true cuando el codigo ya existe.
     */
    async check() {
      const code = (this.codeElement?.value || '').trim();
      const entity = (this.entityElement?.value || '').trim();
      if (!code || !entity) {
        this.reset();
        return false;
      }

      const requestId = ++this.requestId;
      this.checking = true;
      this.message = config.messages.checking || '';

      try {
        const params = new URLSearchParams({ model: config.model, entity, code });
        if (config.excludeId) params.set('exclude_id', config.excludeId);
        const response = await fetch(`${config.endpoint}?${params}`, {
          credentials: 'same-origin',
          headers: { Accept: 'application/json' },
        });
        if (!response.ok) throw new Error('unique-code request failed');
        const data = await response.json();
        if (requestId !== this.requestId) return this.exists;

        this.exists = Boolean(data.exists);
        this.message = this.exists ? data.message || config.messages.exists || '' : '';
        return this.exists;
      } catch {
        // Un fallo de red no debe impedir guardar: el servidor valida de nuevo.
        if (requestId === this.requestId) {
          this.exists = false;
          this.message = config.messages.error || '';
        }
        return false;
      } finally {
        if (requestId === this.requestId) this.checking = false;
      }
    },

    /**
     * Valida el codigo antes de enviar el formulario.
     *
     * @param {SubmitEvent} event Evento submit del formulario.
     */
    async submit(event) {
      event.preventDefault();
      const taken = await this.check();
      if (taken) return;
      // submit() nativo evita reentrar en este mismo manejador.
      event.target.submit();
    },
  }));
});
