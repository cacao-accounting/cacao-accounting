# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1603: el lector XLSX cierra el libro y libera el archivo temporal."""

from __future__ import annotations

import io
import tempfile

import openpyxl
import pytest

from cacao_accounting.api import line_import


def _crear_xlsx(encabezados: list[str]) -> bytes:
    """Crea un XLSX mínimo en memoria con los encabezados indicados."""
    libro = openpyxl.Workbook()
    hoja = libro.active
    hoja.append(encabezados)
    if "Cuenta" in encabezados:
        hoja.append(["1101", "Caja", "100", "0"])
    buffer = io.BytesIO()
    libro.save(buffer)
    libro.close()
    return buffer.getvalue()


@pytest.fixture
def cierres_de_workbook(monkeypatch):
    """Registra el cierre real de cada workbook abierto por la ruta pública."""
    estados = []
    abrir = line_import.load_workbook

    def abrir_y_registrar(*args, **kwargs):
        libro = abrir(*args, **kwargs)
        cerrar = libro.close
        estado = {"cerrado": False}

        def cerrar_y_registrar():
            cerrar()
            estado["cerrado"] = True

        libro.close = cerrar_y_registrar
        estados.append(estado)
        return libro

    monkeypatch.setattr(line_import, "load_workbook", abrir_y_registrar)
    return estados


def test_endpoint_cierra_workbook_tras_lectura_valida(tmp_path, cierres_de_workbook, monkeypatch, authenticated_client):
    """Una importación válida devuelve filas y libera el recurso del libro."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    response = authenticated_client("admin").post(
        "/api/line-import/parse-xlsx",
        data={
            "doctype": "journal_entry",
            "file": (io.BytesIO(_crear_xlsx(["Cuenta", "Descripción", "Debe", "Haber"])), "lineas.xlsx"),
        },
        content_type="multipart/form-data",
    )

    payload = response.get_json()
    assert response.status_code == 200
    assert payload["valid"] is True
    assert payload["rows"] == [{"_excel_row": 2, "account": "1101", "description": "Caja", "debit": "100", "credit": "0"}]
    assert [state["cerrado"] for state in cierres_de_workbook] == [True]


def test_endpoint_cierra_workbook_tras_error_estructural(tmp_path, cierres_de_workbook, monkeypatch, authenticated_client):
    """El rechazo temprano de encabezados también libera el recurso del libro."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    response = authenticated_client("admin").post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_crear_xlsx(["Descripción"])), "incompleto.xlsx")},
        content_type="multipart/form-data",
    )

    payload = response.get_json()
    assert response.status_code == 200
    assert payload["valid"] is False
    assert payload["rows"] == []
    assert {error["field"] for error in payload["errors"]} == {"account"}
    assert [state["cerrado"] for state in cierres_de_workbook] == [True]
