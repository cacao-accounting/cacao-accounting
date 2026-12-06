# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1206/#1373: el lector XLSX de líneas consume filas de forma acotada.

Una hoja con dimensión inflada o con muchas filas reales no debe
materializarse completa antes de aplicar los límites de filas y columnas.
"""

import io
from zipfile import ZIP_DEFLATED, ZipFile

import openpyxl

# pylint: disable=protected-access
from cacao_accounting.api import line_import
from cacao_accounting.api.line_import_registry import LineImportSchemaRegistry

_HEADERS = ["Cuenta", "Descripción", "Debe", "Haber"]


def _xlsx_bytes(headers: list[str], rows: list[list[str]]) -> bytes:
    """Crea un libro XLSX de líneas con los encabezados y filas recibidos."""
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.title = "Lines"
    worksheet.append(headers)
    for row in rows:
        worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


def _xlsx_bytes_with_understated_dimension() -> bytes:
    """Reduce la dimensión declarada sin quitar filas presentes en el XML."""
    original = io.BytesIO(_xlsx_bytes(_HEADERS, [["1101", "Caja", "100", "0"], ["1102", "Banco", "0", "100"]]))
    rewritten = io.BytesIO()
    with ZipFile(original) as source, ZipFile(rewritten, "w", ZIP_DEFLATED) as target:
        for entry in source.infolist():
            content = source.read(entry.filename)
            if entry.filename == "xl/worksheets/sheet1.xml":
                assert b'ref="A1:D3"' in content
                content = content.replace(b'ref="A1:D3"', b'ref="A1"')
            target.writestr(entry, content)
    return rewritten.getvalue()


class _Cell:  # pylint: disable=too-few-public-methods
    """Celda mínima compatible con el lector canónico."""

    def __init__(self, value):
        """Conserva el valor y simula una celda sin fórmula."""
        self.value = value
        self.data_type = "n"


class _Worksheet:  # pylint: disable=too-few-public-methods
    """Hoja controlada que cuenta las filas efectivamente consumidas."""

    title = "Lines"

    def __init__(self, rows):
        """Registra las filas que el lector podrá iterar."""
        self._rows = rows
        self.consumed = 0
        self.reset_called = False

    def reset_dimensions(self):
        """Registra que el lector descarta la dimensión declarada."""
        self.reset_called = True

    def iter_rows(self):
        """Genera las filas de prueba contando cada consumo."""
        for row in self._rows:
            self.consumed += 1
            yield tuple(_Cell(value) for value in row)


class _Workbook:  # pylint: disable=too-few-public-methods
    """Libro mínimo con una única hoja."""

    def __init__(self, worksheet):
        """Expone la hoja como única hoja del libro."""
        self.worksheets = [worksheet]


def _read(rows):
    """Ejecuta el lector productivo sobre una hoja controlada."""
    worksheet = _Worksheet(rows)
    schema = LineImportSchemaRegistry.get_schema("journal_entry")
    result, errors = line_import._read_xlsx_workbook(_Workbook(worksheet), schema)
    return worksheet, result, errors


def test_lector_deja_de_consumir_al_llegar_al_limite():
    """Con más de 500 líneas solo se consumen las necesarias para rechazar."""
    rows = [_HEADERS] + [["1101", f"Fila {index}", "1", "0"] for index in range(1450)]

    worksheet, result, errors = _read(rows)

    assert len(result) == 500
    assert any("500 líneas" in error["message"] for error in errors)
    assert worksheet.consumed < len(rows)


def test_endpoint_no_omite_filas_fuera_de_dimension_declarada(authenticated_client):
    """La dimensión declarada no oculta líneas que siguen presentes en XML."""
    response = authenticated_client("admin").post(
        "/api/line-import/parse-xlsx",
        data={
            "doctype": "journal_entry",
            "file": (io.BytesIO(_xlsx_bytes_with_understated_dimension()), "dimension-incompleta.xlsx"),
        },
        content_type="multipart/form-data",
    )

    payload = response.get_json()
    assert response.status_code == 200
    assert payload["valid"] is True
    assert payload["rows"] == [
        {"_excel_row": 2, "account": "1101", "description": "Caja", "debit": "100", "credit": "0"},
        {"_excel_row": 3, "account": "1102", "description": "Banco", "debit": "0", "credit": "100"},
    ]


def test_endpoint_rechaza_columnas_excesivas(authenticated_client):
    """El endpoint rechaza archivos con más de 100 encabezados."""
    headers = [f"C{index}" for index in range(101)]
    response = authenticated_client("admin").post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_xlsx_bytes(headers, [])), "demasiadas-columnas.xlsx")},
        content_type="multipart/form-data",
    )

    payload = response.get_json()
    assert response.status_code == 200
    assert payload["valid"] is False
    assert payload["rows"] == []
    assert [error["field"] for error in payload["errors"]] == ["header"]


def test_endpoint_rechaza_datos_sin_encabezado(authenticated_client):
    """El endpoint no descarta silenciosamente datos bajo encabezado vacío."""
    headers = [*_HEADERS, ""]
    rows = [["1101", "Caja", "100", "0", "dato"]]
    response = authenticated_client("admin").post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_xlsx_bytes(headers, rows)), "columna-sin-titulo.xlsx")},
        content_type="multipart/form-data",
    )

    payload = response.get_json()
    assert response.status_code == 200
    assert payload["valid"] is False
    assert payload["rows"] == []
    assert [error["field"] for error in payload["errors"]] == ["column_5"]


def test_lector_acota_filas_fisicas_dispersas():
    """Una celda lejana no obliga a recorrer miles de huecos (#2385)."""
    rows = [_HEADERS] + [["", "", "", ""] for _ in range(6000)] + [["1101", "Tarde", "1", "0"]]

    worksheet, result, errors = _read(rows)

    assert not result
    assert any("recursos de importación" in error["message"] for error in errors)
    assert worksheet.consumed < len(rows)


def test_endpoint_conserva_huecos_moderados(authenticated_client):
    """Las filas vacías moderadas no ocultan las líneas posteriores."""
    rows = [["1101", "Caja", "1", "0"], *[["", "", "", ""] for _ in range(20)], ["1102", "Banco", "0", "1"]]
    response = authenticated_client("admin").post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_xlsx_bytes(_HEADERS, rows)), "huecos.xlsx")},
        content_type="multipart/form-data",
    )

    payload = response.get_json()
    assert response.status_code == 200
    assert payload["valid"] is True
    assert payload["rows"] == [
        {"_excel_row": 2, "account": "1101", "description": "Caja", "debit": "1", "credit": "0"},
        {"_excel_row": 23, "account": "1102", "description": "Banco", "debit": "0", "credit": "1"},
    ]


def test_endpoint_rechaza_fila_dispersa_lejana(authenticated_client):
    """Un XLSX con una celda al final de la hoja se rechaza sin materializarlo."""
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.title = "Lines"
    worksheet.append(_HEADERS)
    worksheet.cell(row=20_000, column=1, value="1101")
    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()

    client = authenticated_client("admin")
    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(buffer.getvalue()), "dispersa.xlsx")},
        content_type="multipart/form-data",
    )

    payload = response.get_json()
    assert response.status_code == 200
    assert payload["valid"] is False
    assert payload["rows"] == []
    assert any("recursos de importación" in error["message"] for error in payload["errors"])


def test_endpoint_limita_filas_reales(authenticated_client):
    """La ruta devuelve 500 filas y error de límite sin materializar el resto."""
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.title = "Lines"
    worksheet.append(_HEADERS)
    for index in range(650):
        worksheet.append(["1101", f"Fila {index}", "1", "0"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()

    client = authenticated_client("admin")
    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(buffer.getvalue()), "filas.xlsx")},
        content_type="multipart/form-data",
    )

    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["rows"] == []
    assert any("500 líneas" in error["message"] for error in payload["errors"])
