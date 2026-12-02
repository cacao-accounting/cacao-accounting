# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Utilidades genéricas para plugins externos de Cacao Accounting.

Este módulo no conoce proveedores ni plugins concretos. Expone únicamente
mecanismos de integración que el core ya inicializa, para que un paquete
``cacao_accounting_modulo_*`` pueda reutilizarlos sin duplicar la configuración
de seguridad de la aplicación.
"""

from __future__ import annotations

from flask import Blueprint, current_app
from flask_wtf.csrf import CSRFProtect


class PluginSupportError(RuntimeError):
    """El plugin solicitó un mecanismo que la aplicación no inicializó."""


def eximir_csrf(blueprint: Blueprint) -> None:
    """Exime un blueprint de la validación CSRF global.

    Se usa para endpoints server-to-server que se autentican con su propio
    mecanismo criptográfico, como webhooks firmados. Las rutas con sesión
    humana deben conservar la protección CSRF.
    """
    seguridad = current_app.extensions.get("csrf")
    if not isinstance(seguridad, CSRFProtect):
        raise PluginSupportError("La aplicación no inicializó la protección CSRF.")
    seguridad.exempt(blueprint)
