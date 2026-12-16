# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2641: el selector de plantilla de impuestos muestra su nombre legible.

El registro de ``tax_template`` usaba ``str(objeto)`` como etiqueta, así que la
API devolvía ``"<TaxTemplate ULID>"`` en ``display_name``/``label``.
"""

# pylint: disable=redefined-outer-name  # pytest inyecta fixtures como argumentos.

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import TaxTemplate, database
from cacao_accounting.search_select import search_select


def test_plantilla_de_impuestos_devuelve_etiqueta_legible(app):
    """display_name y label son el nombre de la plantilla, no su repr."""
    sufijo = uuid4().hex[:5]
    with app.app_context():
        plantilla = TaxTemplate(
            name=f"Plantilla QA {sufijo}",
            company="cacao",
            template_type="selling",
            is_active=True,
        )
        database.session.add(plantilla)
        database.session.commit()

        resultado = search_select(doctype="tax_template", query=f"Plantilla QA {sufijo}", filters={})
        opcion = next(item for item in resultado["results"] if item["value"] == plantilla.id)

        assert opcion["display_name"] == plantilla.name
        assert opcion["label"] == plantilla.name
        assert "TaxTemplate" not in opcion["display_name"]
