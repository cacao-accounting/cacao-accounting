# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2729: el prorrateo por cantidad soportado por el motor se ofrece en la UI."""

from __future__ import annotations

from cacao_accounting.accounting_engine.landed_cost.engine import (
    VALID_ALLOCATION_METHODS,
    validate_allocation_method,
)
from cacao_accounting.compras.forms import FormularioImportLandedCost


def test_el_formulario_ofrece_prorrateo_por_cantidad(entorno_contable_aislado):
    """La opción by_quantity del motor está disponible en el selector."""
    del entorno_contable_aislado
    assert "by_quantity" in VALID_ALLOCATION_METHODS
    assert validate_allocation_method("by_quantity") == "by_quantity"
    choices = dict(FormularioImportLandedCost().allocation_method.choices)
    assert choices["by_quantity"] == "Por Cantidad"
