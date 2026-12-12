# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Construcción de enlaces absolutos para correos y documentos externos.

El host de una petición HTTP lo controla el cliente. Construir enlaces de
recuperación de contraseña o de confirmación con ``_external=True`` sin más
permite que un atacante envíe un correo legítimo con un enlace apuntando a su
propio dominio (envenenamiento por cabecera ``Host``). En Cloud se exige una
base pública o una lista explícita de hosts confiables.
"""

from __future__ import annotations

from flask import current_app, has_request_context, url_for

from cacao_accounting.runtime_mode import is_desktop_mode


def external_url(endpoint: str, **values: object) -> str:
    """Devuelve una URL absoluta usando la base pública configurada si existe.

    Args:
        endpoint: Nombre del endpoint de Flask.
        **values: Parámetros de la ruta.

    Returns:
        La URL absoluta del endpoint.
    """
    base = str(current_app.config.get("PUBLIC_BASE_URL") or "").rstrip("/")
    path = url_for(endpoint, **values)
    if base:
        return f"{base}{path}"
    if not has_request_context():
        raise RuntimeError("Se requiere una petición o PUBLIC_BASE_URL para construir una URL absoluta.")
    if not is_desktop_mode() and not current_app.config.get("TRUSTED_HOSTS"):
        raise RuntimeError("Cloud requiere PUBLIC_BASE_URL o TRUSTED_HOSTS para construir enlaces externos.")
    return url_for(endpoint, _external=True, **values)
