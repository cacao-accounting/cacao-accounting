"""Regresiones de lectura incremental y carga diferida de dependencias."""

import os
import subprocess
import sys
from datetime import datetime
from io import BytesIO

import pytest
from openpyxl import Workbook

from cacao_accounting.attachment_service import _classify_text
from cacao_accounting.contabilidad.budget_import_service import BudgetImportService
from cacao_accounting.contabilidad.exchange_rate_import_service import ExchangeRateImportService
from cacao_accounting.printing.service import PrintService


@pytest.mark.parametrize("desktop", ["0", "1"])
def test_app_starts_without_spreadsheet_dependencies(desktop):
    """El arranque real en un intérprete limpio no carga los motores de Excel ni ODF."""
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from cacao_accounting import create_app
app = create_app(dict(SQLALCHEMY_DATABASE_URI="sqlite:///:memory:", TESTING=True))
assert not {"openpyxl", "xlrd", "odf"}.intersection(sys.modules)
""",
        ],
        env={**os.environ, "CACAO_TEST": "1", "CACAO_ACCOUNTING_DESKTOP": desktop},
        check=True,
        timeout=90,
    )


@pytest.mark.parametrize(
    "data, expected",
    [
        (b" " * 65534 + b"<!DOCTYPE HTML>", "markup"),
        (b"\xef\xbb\xbf" + b" " * 150000 + b"<sVg>", "markup"),
        (b"a" * 65535 + "ñ".encode(), "text"),
        (b"a" * 70000 + b"\x80", "text"),
        (b"a" * 70000 + b"\x00", None),
        (b"a" * 70000 + b"\x81", None),
    ],
)
def test_attachment_checks_entire_stream(tmp_path, data, expected):
    """Conserva las reglas de detección incluso en los límites entre bloques."""
    path = tmp_path / "adjunto.txt"
    path.write_bytes(data)
    assert _classify_text(str(path)) == expected


def test_sparse_workbook_preserves_dates_and_missing_values():
    """Una fila corta y una fila vacía no desplazan los datos posteriores."""
    book = Workbook()
    sheet = book.active
    sheet.append(["Fecha", "Importe"])
    day = datetime(2026, 1, 1)
    sheet.append([day])
    sheet.append([])
    sheet.append([day, 23])
    content = BytesIO()
    book.save(content)
    assert ExchangeRateImportService()._parse_xlsx(content.getvalue()) == [
        {"Fecha": day, "Importe": ""},
        {"Fecha": day, "Importe": "23"},
    ]
    assert BudgetImportService()._parse_xlsx(content.getvalue()) == [
        {"Fecha": str(day), "Importe": ""},
        {"Fecha": str(day), "Importe": "23"},
    ]


def test_print_environment_is_lazy_and_isolated():
    """Cada servicio reutiliza su sandbox sin compartir cambios con otras solicitudes."""
    service = PrintService()
    assert "env" not in vars(service)
    service.env.globals["company"] = "A"
    assert service.env.from_string("{{ company }}").render() == "A"
    assert "company" not in PrintService().env.globals
