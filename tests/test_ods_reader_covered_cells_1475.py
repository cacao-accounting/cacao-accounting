# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William JosÃ© Moreno Reyes

"""#1475: ODSReader conserva la posición de celdas cubiertas por combinaciones."""

from __future__ import annotations

from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import CoveredTableCell, Table, TableCell, TableRow
from odf.text import P

from cacao_accounting.imports.readers.ods_reader import ODSReader


def test_celda_combinada_no_desplaza_las_columnas_siguientes(tmp_path):
    """Una celda cubierta conserva su columna lógica vacía en la lectura real."""
    document = OpenDocumentSpreadsheet()
    table = Table(name="Datos")

    header = TableRow()
    for value in ("nombre", "cuenta", "monto"):
        cell = TableCell(valuetype="string")
        cell.addElement(P(text=value))
        header.addElement(cell)
    table.addElement(header)

    data = TableRow()
    merged = TableCell(valuetype="string", numbercolumnsspanned="2")
    merged.addElement(P(text="Cliente"))
    data.addElement(merged)
    data.addElement(CoveredTableCell())
    amount = TableCell(valuetype="float", value="250")
    data.addElement(amount)
    table.addElement(data)

    document.spreadsheet.addElement(table)
    path = tmp_path / "celdas-combinadas.ods"
    document.save(str(path))

    result = ODSReader().read(str(path))

    assert result.columns == ["nombre", "cuenta", "monto"]
    assert result.rows == [["Cliente", "", "250"]]
