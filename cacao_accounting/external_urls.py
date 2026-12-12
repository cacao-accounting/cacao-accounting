# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Construcción de enlaces absolutos para correos y documentos externos.

El host de una petición HTTP lo controla el cliente. Construir enlaces de
recuperación de contraseña o de confirmación con ``_external=True`` sin más
permite que un atacante envíe un correo legítimo con un enlace apuntando a su
propio dominio (envenenamiento por cabecera ``Host``). Cuando el despliegue
declara ``PUBLIC_BASE_URL`` ese valor es la autoridad; en caso contrario se
conserva el comportamiento histórico basado en la petición.
"""

from __future__ import annotations

from flask import current_app, has_request_context, url_for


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
    return url_for(endpoint, _external=True, **values)
