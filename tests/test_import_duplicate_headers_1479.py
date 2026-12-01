# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1479: rechaza encabezados duplicados en importaciones tabulares."""

from __future__ import annotations

import pytest

from cacao_accounting.contabilidad.budget_import_service import BudgetError, BudgetImportService


def test_budget_import_rejects_duplicate_headers_1479():
    """Presupuesto no debe sobrescribir silenciosamente columnas duplicadas."""
    service = BudgetImportService.__new__(BudgetImportService)

    with pytest.raises(BudgetError, match="Encabezados duplicados"):
        service._matrix_to_dicts(
            [
                ["Cuenta", "Centro de Costo", "Enero", "Enero"],
                ["6000", "MAIN", "100", ""],
            ]
        )
