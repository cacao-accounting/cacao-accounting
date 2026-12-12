# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""El parámetro ``next`` del cambio de compañía no puede salir del sitio."""

from __future__ import annotations

import pytest
from flask import url_for

from cacao_accounting.auth import _safe_redirect_target


@pytest.mark.parametrize(
    "target",
    [
        "//evil.example",
        "/\\evil.example",
        "/%5cevil.example",
        "/%2f%2fevil.example",
        "/\t/evil.example",
        "https://evil.example",
        "javascript:alert(1)",
    ],
)
def test_rechaza_destinos_externos_o_ambiguos(app, target):
    """Backslashes, controles y variantes codificadas se descartan."""
    with app.test_request_context("/auth/company"):
        assert _safe_redirect_target(target) == url_for("cacao_app.pagina_inicio")


def test_conserva_una_ruta_interna_valida(app):
    """Una ruta interna normal sigue funcionando como destino."""
    with app.test_request_context("/auth/company"):
        assert _safe_redirect_target("/reports/account-movement?company=cacao") == ("/reports/account-movement?company=cacao")
