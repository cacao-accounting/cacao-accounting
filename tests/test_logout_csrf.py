# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2153: el cierre de sesión exige POST y token CSRF.

Un enlace GET permitía que un sitio externo cerrara la sesión de la víctima.
La ruta ya es POST-only; esta regresión fija el contrato y comprueba que un
POST sin token no muta la sesión.
"""

from __future__ import annotations

from html.parser import HTMLParser

import pytest


class _CsrfTokenParser(HTMLParser):
    """Busca el campo CSRF por sus atributos, sin asumir orden HTML."""

    def __init__(self):
        """Inicializa el parser sin un token encontrado."""
        super().__init__()
        self.token = None

    def handle_starttag(self, tag, attrs):
        """Conserva el value del input cuyo name es csrf_token."""
        if tag == "input":
            attributes = dict(attrs)
            if attributes.get("name") == "csrf_token":
                self.token = attributes.get("value")


def _csrf_token(client) -> str:
    """Obtiene el token del formulario que presenta la interfaz autenticada."""
    response = client.get("/")
    assert response.status_code == 200
    parser = _CsrfTokenParser()
    parser.feed(response.get_data(as_text=True))
    assert parser.token, "La página autenticada no expone csrf_token."
    return parser.token


@pytest.mark.parametrize("logout_path", ["/logout", "/exit", "/salir"])
def test_logout_requires_post_and_csrf(app, authenticated_client, logout_path):
    """Todos los aliases rechazan GET y POST sin token, y aceptan CSRF válido."""
    previous_setting = app.config["WTF_CSRF_ENABLED"]
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        client = authenticated_client("admin")
        token = _csrf_token(client)

        get_response = client.get(logout_path)
        assert get_response.status_code == 405
        assert client.get("/app").status_code == 200

        missing_token = client.post(logout_path)
        assert missing_token.status_code == 400
        assert client.get("/app").status_code == 200

        logged_out = client.post(logout_path, data={"csrf_token": token})
        assert logged_out.status_code == 302
        assert logged_out.headers["Location"].endswith("/login")
        protected = client.get("/app")
        assert protected.status_code == 302
        assert protected.headers["Location"].endswith("/login")
    finally:
        # `app` es de alcance sesión por worker: no contaminar las demás pruebas.
        app.config["WTF_CSRF_ENABLED"] = previous_setting
