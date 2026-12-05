# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2007: la pantalla de permisos etiqueta cada módulo con su nombre.

La plantilla mostraba el módulo a partir de un atributo inexistente y el
encabezado quedaba vacío. La regresión renderiza la pantalla real y exige que
cada módulo habilitado aparezca con el nombre que expone el modelo (`module`),
no con un identificador interno ni con una cadena vacía.
"""

from __future__ import annotations

import re

MODULOS_ESPERADOS = {
    "accounting": "Accounting",
    "sales": "Sales",
    "purchases": "Purchases",
    "cash": "Cash",
    "inventory": "Inventory",
}


def test_pantalla_de_permisos_muestra_el_nombre_de_cada_modulo(authenticated_client):
    """Cada encabezado de módulo contiene el nombre legible, no un atributo vacío."""
    client = authenticated_client("admin")

    response = client.get("/permisos_usuario")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    encabezados = set(re.findall(r"(?:Módulo|Module):\s*([A-Za-zÁÉÍÓÚáéíóúÑñ]+)", html))
    esperados = set(MODULOS_ESPERADOS.values())
    assert esperados <= encabezados
