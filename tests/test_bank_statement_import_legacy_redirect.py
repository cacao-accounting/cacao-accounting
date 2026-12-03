# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1882: la importación bancaria usa solo el asistente compartido.

Se retiraron la plantilla obsoleta, la ruta de redirección y el enlace legacy;
el dashboard de Bancos apunta al asistente canónico.
"""

from __future__ import annotations


def test_dashboard_enlaza_al_asistente_canonico(authenticated_client):
    """El tablero lleva al asistente que ofrece importación de extractos."""
    client = authenticated_client("admin")

    response = client.get("/cash_management/bancos")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'href="/imports/new"' in body

    assistant = client.get("/imports/new")

    assert assistant.status_code == 200
    assert '<option value="bank_statement">' in assistant.get_data(as_text=True)
