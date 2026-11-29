# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1131: las consultas de lotes y series no exponen fechas inertes.

``get_inventory_batches`` y ``get_inventory_serials`` recibían ``date_from`` y
``date_to`` pero los descartaban (``_ = date_from, date_to``). El esquema público
no declaraba esos campos, así que un caller directo podía enviar un rango
aparentemente válido que no alteraba los resultados. Se retiraron los parámetros.
"""

from __future__ import annotations

import inspect

import pytest

from cacao_accounting.query_tools.handlers.advanced import get_inventory_batches, get_inventory_serials

_HERRAMIENTAS = (get_inventory_batches, get_inventory_serials)


@pytest.mark.parametrize("herramienta", _HERRAMIENTAS)
def test_el_esquema_no_declara_fechas_para_lotes_ni_series(herramienta) -> None:
    """El contrato publicado no promete un filtro temporal inexistente (#1131)."""
    propiedades = herramienta.parameters_schema["properties"]
    assert "date_from" not in propiedades
    assert "date_to" not in propiedades


@pytest.mark.parametrize("herramienta", _HERRAMIENTAS)
def test_el_handler_no_acepta_fechas_inertes(herramienta) -> None:
    """La firma no conserva argumentos que el resultado ignora (#1131)."""
    parametros = inspect.signature(herramienta.handler).parameters
    assert "date_from" not in parametros
    assert "date_to" not in parametros
