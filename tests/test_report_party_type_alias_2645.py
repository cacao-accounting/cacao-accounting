# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2645: Aging AR/AP acepta el tipo de tercero habitual y no responde 500.

El campo "Tipo tercero" es texto libre: vacío o "Cliente" llegaba al
subledger, que solo soporta customer/supplier, y la ruta no protegía el
ValueError. Se aceptan alias en español e inglés y un valor desconocido
responde 400 legible.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

import pytest


@pytest.mark.parametrize("party_type", ["", "Cliente", "cliente", "customer", "Proveedor", "supplier"])
def test_aging_acepta_el_tipo_de_tercero_habitual(party_type, entorno_contable, authenticated_client):
    """Vacío y los alias de cliente/proveedor cargan el reporte."""
    del entorno_contable

    response = authenticated_client("admin").get(f"/reports/aging?company=cacao&party_type={party_type}")

    assert response.status_code == 200, response.get_data(as_text=True)[:400]


@pytest.mark.parametrize("ruta", ["/reports/aging", "/reports/subledger"])
def test_el_tipo_de_tercero_invalido_avisa_y_no_falla(ruta, entorno_contable, authenticated_client):
    """Un valor desconocido se descarta con aviso, nunca con error de servidor."""
    del entorno_contable

    response = authenticated_client("admin").get(f"{ruta}?company=cacao&party_type=banana", follow_redirects=True)

    assert response.status_code == 200
    assert "cliente o proveedor" in response.get_data(as_text=True)
