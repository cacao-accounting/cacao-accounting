# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2646: la cabecera "Registros" cuenta las filas listadas.

Kardex y movimiento bancario construyen ``PaginatedReport`` sin fijar
``total_rows`` (0 por defecto), así que el resumen mostraba "Records: 0" con la
tabla llena.
"""

from __future__ import annotations

from cacao_accounting.reportes.helpers import _operational_context_summary
from cacao_accounting.reportes.services import PaginatedReport, ReportRow


def test_registros_refleja_las_filas_listadas_sin_total_rows():
    """Sin total_rows explícito se cuenta lo que la tabla lista."""
    report = PaginatedReport(rows=[ReportRow(values={"a": 1}), ReportRow(values={"a": 2})], totals={})

    summary = _operational_context_summary(report, company="cacao")

    assert summary["records"] == "2"


def test_registros_respeta_el_total_explicito():
    """Un total paginado declarado por el reporte no se sustituye por la página."""
    report = PaginatedReport(rows=[ReportRow(values={"a": 1})], totals={}, total_rows=250)

    summary = _operational_context_summary(report, company="cacao")

    assert summary["records"] == "250"


def test_registros_vacio_sin_filas():
    """Sin filas el conteo sigue siendo cero."""
    report = PaginatedReport(rows=[], totals={})

    summary = _operational_context_summary(report, company="cacao")

    assert summary["records"] == "0"
