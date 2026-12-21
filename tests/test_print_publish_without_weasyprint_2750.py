# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2750: publicar una plantilla fija sin WeasyPrint no responde 500."""

from __future__ import annotations

import sys

import pytest

from cacao_accounting.printing.exceptions import TemplateValidationError
from cacao_accounting.printing.service import PrintService


def test_pdf_no_disponible_es_error_controlado(monkeypatch):
    """La ausencia de WeasyPrint se traduce en un error de validación."""
    monkeypatch.setitem(sys.modules, "weasyprint", None)

    with pytest.raises(TemplateValidationError, match="WeasyPrint"):
        PrintService()._render_pdf_document("<p>Plantilla</p>")
