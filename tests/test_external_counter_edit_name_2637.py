# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2637: editar un contador externo precarga el nombre persistido.

El campo del formulario se llamaba ``nombre`` mientras el modelo expone
``name``: ``FormularioExternalCounter(obj=counter)`` no encontraba el valor, el
input obligatorio se renderizaba vacío y el navegador bloqueaba el guardado.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

import re
from uuid import uuid4

import pytest

from cacao_accounting.database import ExternalCounter, database


def _valor_input(html: str, campo: str) -> str | None:
    """Devuelve el atributo value del input cuyo name coincide con campo."""
    for etiqueta in re.findall(r"<input[^>]*>", html):
        if f'name="{campo}"' not in etiqueta:
            continue
        valor = re.search(r'value="([^"]*)"', etiqueta)
        return valor.group(1) if valor else ""
    return None


@pytest.fixture
def contador_externo(app):
    """Contador externo persistido con nombre y padding conocidos."""
    sufijo = uuid4().hex[:5]
    with app.app_context():
        contador = ExternalCounter(
            company="cacao",
            name=f"Contador QA {sufijo}",
            counter_type="checkbook",
            prefix=f"C{sufijo}-",
            padding=4,
            is_active=True,
        )
        database.session.add(contador)
        database.session.commit()
        datos = {"id": contador.id, "name": contador.name}
    yield datos
    with app.app_context():
        database.session.execute(database.delete(ExternalCounter).where(ExternalCounter.id == datos["id"]))
        database.session.commit()


def test_editar_contador_conserva_el_nombre_sin_reescribirlo(authenticated_client, app, contador_externo):
    """El formulario muestra el nombre y permite guardar otros cambios tal cual."""
    cliente = authenticated_client("admin")
    response = cliente.get(f"/accounting/external-counter/{contador_externo['id']}/edit")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert _valor_input(html, "name") == contador_externo["name"]

    # Simula pulsar Guardar sin tocar el nombre: se reenvía lo que muestra la página.
    response = cliente.post(
        f"/accounting/external-counter/{contador_externo['id']}/edit",
        data={
            "company": "cacao",
            "name": _valor_input(html, "name"),
            "counter_type": "checkbook",
            "padding": "6",
            "is_active": "y",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        contador = database.session.get(ExternalCounter, contador_externo["id"])
        assert contador.name == contador_externo["name"]
        assert contador.padding == 6
