# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1400/#1401: contrato del lector XLSX de importación de líneas.

Un ZIP válido que no sea OOXML debe rechazarse con un 400 accionable y un
libro con más de una hoja de líneas no puede importarse parcialmente en
silencio.
"""

import io
import tempfile
import zipfile

import openpyxl
from werkzeug.datastructures import FileStorage

_HEADERS = ["Cuenta", "Descripción", "Debe", "Haber"]


def _xlsx_bytes(sheet_titles: tuple[str, ...] = ("Lines",)) -> bytes:
    """Construye un XLSX en memoria con las hojas indicadas."""
    workbook = openpyxl.Workbook()
    workbook.active.title = sheet_titles[0]
    workbook.active.append(_HEADERS)
    workbook.active.append(["1101", "Caja", "100", "0"])
    for title in sheet_titles[1:]:
        sheet = workbook.create_sheet(title)
        sheet.append(_HEADERS)
        sheet.append(["1102", "Banco", "0", "100"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


def _fake_zip_bytes() -> bytes:
    """Construye un ZIP válido que no contiene partes OOXML."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("not-an-xlsx.txt", "contenido")
    return buffer.getvalue()


def test_endpoint_rechaza_zip_que_no_es_ooxml(authenticated_client):
    """La ruta responde 400, no 500, ante un ZIP que no es un libro."""
    client = authenticated_client("admin")

    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_fake_zip_bytes()), "falso.xlsx")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["errors"][0]["field"] == "file"
    assert "dañado" in payload["errors"][0]["message"]


def _entity_expansion_ooxml_bytes() -> bytes:
    """Construye un ZIP OOXML cuyo XML obligatorio declara entidades."""
    payload = (
        b'<?xml version="1.0"?>\n'
        b"<!DOCTYPE Types [\n"
        b'  <!ENTITY lol "lol">\n'
        b'  <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">\n'
        b"]>\n"
        b"<Types>&lol2;</Types>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_xlsx_bytes())) as valido, zipfile.ZipFile(buffer, "w") as archive:
        for item in valido.infolist():
            datos = valido.read(item.filename)
            if item.filename == "[Content_Types].xml":
                datos = payload
            archive.writestr(item.filename, datos)
    return buffer.getvalue()


def test_endpoint_rechaza_xml_con_entidades(authenticated_client):
    """La expansión de entidades XML se rechaza antes de llegar a openpyxl."""
    client = authenticated_client("admin")

    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_entity_expansion_ooxml_bytes()), "entidades.xlsx")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["errors"][0]["field"] == "file"
    assert "dañado" in payload["errors"][0]["message"]


def _malformed_ooxml_bytes() -> bytes:
    """Construye un ZIP con las partes obligatorias pero XML truncado."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_xlsx_bytes())) as valido, zipfile.ZipFile(buffer, "w") as archive:
        for item in valido.infolist():
            datos = valido.read(item.filename)
            if item.filename in {"[Content_Types].xml", "xl/workbook.xml"}:
                datos = datos[: len(datos) // 2]
            archive.writestr(item.filename, datos)
    return buffer.getvalue()


def _oversized_part_ooxml_bytes() -> bytes:
    """Construye un ZIP OOXML con una parte obligatoria por encima de la cota por entrada."""
    inflada = b"<Types>" + b"<Default/>" * 900_000 + b"</Types>"  # ~9 MB declarados
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_xlsx_bytes())) as valido, zipfile.ZipFile(buffer, "w") as archive:
        for item in valido.infolist():
            datos = valido.read(item.filename)
            if item.filename == "[Content_Types].xml":
                datos = inflada
            archive.writestr(item.filename, datos)
    return buffer.getvalue()


def test_endpoint_rechaza_parte_unicamente_sobredimensionada(authenticated_client):
    """Una sola parte bajo el total global pero sobre la cota por entrada se rechaza.

    El límite global de descompresión (64 MB) no impide que una única entrada
    concentre memoria; la cota por parte lo acota antes de parsear.
    """
    client = authenticated_client("admin")

    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_oversized_part_ooxml_bytes()), "inflada.xlsx")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["errors"][0]["field"] == "file"
    assert "límites" in payload["errors"][0]["message"]


def test_endpoint_rechaza_xml_truncado(authenticated_client):
    """Un OOXML malformado responde 400 y nunca llega al parser del libro."""
    client = authenticated_client("admin")

    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_malformed_ooxml_bytes()), "truncado.xlsx")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["errors"][0]["field"] == "file"
    assert "dañado" in payload["errors"][0]["message"]


def test_endpoint_rechaza_varias_hojas_de_lineas(authenticated_client):
    """El endpoint informa la ambigüedad de hojas sin importar filas parciales."""
    client = authenticated_client("admin")

    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_xlsx_bytes(("Lines", "Lineas"))), "ambigua.xlsx")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["rows"] == []
    assert len(payload["errors"]) == 1
    assert payload["errors"][0]["field"] == "sheet"


def _residuales(directorio) -> list[str]:
    """Nombres de temporales de importación que quedaron en el directorio."""
    return sorted(ruta.name for ruta in directorio.iterdir() if ruta.name.startswith("cacao-import-"))


def test_endpoint_exitoso_no_deja_temporal(monkeypatch, tmp_path, authenticated_client):
    """Una carga válida responde y elimina el archivo de trabajo."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    client = authenticated_client("admin")

    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_xlsx_bytes()), "valido.xlsx")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["valid"] is True
    assert payload["errors"] == []
    assert payload["rows"] == [{"_excel_row": 2, "account": "1101", "description": "Caja", "debit": "100", "credit": "0"}]
    assert _residuales(tmp_path) == []
    assert str(tmp_path) not in response.get_data(as_text=True)


def test_endpoint_con_error_de_parseo_no_deja_temporal(monkeypatch, tmp_path, authenticated_client):
    """Un archivo dañado responde 400 y no deja evidencia temporal."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    client = authenticated_client("admin")

    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_fake_zip_bytes()), "falso.xlsx")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["errors"][0]["field"] == "file"
    assert _residuales(tmp_path) == []
    assert str(tmp_path) not in response.get_data(as_text=True)


def test_fallo_de_copia_inicial_elimina_el_parcial(monkeypatch, tmp_path, authenticated_client):
    """Si la copia falla tras escribir parte del archivo, el residual se borra."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    destinos: list[str] = []

    def _copia_y_falla(self, dst, buffer_size=16384):
        del self, buffer_size
        if isinstance(dst, (str, bytes)):
            destinos.append(str(dst))
            with open(dst, "wb") as parcial:
                parcial.write(b"parcial")
        else:
            dst.write(b"parcial")
        raise OSError("falló la copia del archivo")

    monkeypatch.setattr(FileStorage, "save", _copia_y_falla)
    client = authenticated_client("admin")

    response = client.post(
        "/api/line-import/parse-xlsx",
        data={"doctype": "journal_entry", "file": (io.BytesIO(_xlsx_bytes()), "valido.xlsx")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["errors"][0]["field"] == "file"
    assert destinos, "la ruta debe copiar a un archivo temporal nombrado"
    assert _residuales(tmp_path) == []
    assert str(tmp_path) not in response.get_data(as_text=True)
