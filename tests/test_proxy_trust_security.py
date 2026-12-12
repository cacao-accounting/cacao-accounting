# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Las cabeceras de proxy solo se aceptan con confianza configurada."""

from flask import request

from cacao_accounting import create_app
from cacao_accounting.config import configuracion


def _app(trust_proxy: bool):
    """Construye una aplicación aislada para consultar la IP percibida."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "TESTING": True,
            "TRUST_PROXY_HEADERS": trust_proxy,
        }
    )

    @app.get("/test-proxy-ip")
    def proxy_ip():
        return request.remote_addr or ""

    return app


def test_direct_client_cannot_spoof_forwarded_address():
    """Sin proxy de confianza prevalece la IP real de la conexión."""
    app = _app(False)
    response = app.test_client().get("/test-proxy-ip", headers={"X-Forwarded-For": "203.0.113.9"})
    assert response.get_data(as_text=True) == "127.0.0.1"


def test_explicit_proxy_trust_uses_forwarded_address():
    """El despliegue detrás de un proxy confiable puede habilitar sus cabeceras."""
    app = _app(True)
    response = app.test_client().get("/test-proxy-ip", headers={"X-Forwarded-For": "203.0.113.9"})
    assert response.get_data(as_text=True) == "203.0.113.9"
