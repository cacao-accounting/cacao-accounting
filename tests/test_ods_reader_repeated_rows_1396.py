# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1396: ODSReader debe expandir filas repetidas en importaciones."""

from __future__ import annotations

from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import Table, TableCell, TableRow
from odf.text import P

from cacao_accounting.imports.readers.ods_reader import ODSReader


def _cell(value: str) -> TableCell:
    cell = TableCell()
    cell.addElement(P(text=value))
    return cell


def test_ods_reader_expands_repeated_data_rows_1396(tmp_path):
    """Una fila de datos con number-rows-repeated debe producir N filas."""
    doc = OpenDocumentSpreadsheet()
    table = Table(name="Sheet1")

    header = TableRow()
    header.addElement(_cell("nombre"))
    table.addElement(header)

    repeated = TableRow(numberrowsrepeated="3")
    repeated.addElement(_cell("Ana"))
    table.addElement(repeated)

    doc.spreadsheet.addElement(table)
    path = tmp_path / "repeated.ods"
    doc.save(str(path))

    book = ODSReader().read(str(path))

    assert book.columns == ["nombre"]
    assert book.rows == [["Ana"], ["Ana"], ["Ana"]]
