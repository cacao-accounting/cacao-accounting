# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2041: el listado de pagos explica el resultado vacío."""

from uuid import uuid4


def test_listado_de_pagos_sin_coincidencias_muestra_estado(authenticated_client):
    """Sin resultados se muestra el mensaje de vacío, no una tabla muda."""
    response = authenticated_client("admin").get(f"/cash_management/payment/list?search=VACIO-{uuid4().hex}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "No se encontraron documentos para los filtros seleccionados." in html
    assert "Página 1 de 0" not in html
