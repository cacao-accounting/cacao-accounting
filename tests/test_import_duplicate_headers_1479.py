# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1479: rechaza encabezados duplicados en importaciones tabulares."""

from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import Workbook

from cacao_accounting.contabilidad.budget_import_service import BudgetError, BudgetImportService


@pytest.mark.parametrize("extension", ["csv", "xlsx"])
def test_budget_import_rejects_duplicate_headers_1479(extension):
    """Presupuesto no debe sobrescribir columnas duplicadas en formatos soportados."""
    if extension == "csv":
        content = b"Cuenta,Centro de Costo,Enero,Enero\n6000,MAIN,100,\n"
    else:
        workbook = Workbook()
        workbook.active.append(["Cuenta", "Centro de Costo", "Enero", "Enero"])
        workbook.active.append(["6000", "MAIN", "100", ""])
        stream = BytesIO()
        workbook.save(stream)
        content = stream.getvalue()

    with pytest.raises(BudgetError, match="Encabezados duplicados"):
        BudgetImportService().parse_file(f"presupuesto.{extension}", content)
