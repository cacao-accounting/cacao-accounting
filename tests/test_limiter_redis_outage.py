# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""El limitador conserva servicio y restricciones ante una caída de Redis."""

from flask import Flask
import pytest

from cacao_accounting.limiter import _crear_limiter


def test_redis_unavailable_falls_back_to_local_rate_limit():
    """Una ruta limitada funciona y sigue rechazando exceso de peticiones."""
    app = Flask(__name__)
    app.config["RATELIMIT_STORAGE_URI"] = "redis://127.0.0.1:1/0"
    limiter = _crear_limiter()
    limiter.init_app(app)

    @app.get("/limited")
    @limiter.limit("1 per minute")
    def limited():
        return "ok"

    client = app.test_client()
    assert client.get("/limited").status_code == 200
    assert client.get("/limited").status_code == 429


def test_cloud_does_not_start_without_the_rate_limiter(monkeypatch):
    """La ausencia de la dependencia no elimina silenciosamente la protección Cloud."""
    from cacao_accounting import limiter as limiter_module

    monkeypatch.setattr(limiter_module, "_has_limiter", False)
    app = Flask(__name__)
    app.config["MODO_ESCRITORIO"] = False
    with pytest.raises(RuntimeError):
        limiter_module.init_limiter(app)


def test_desktop_can_start_without_the_rate_limiter(monkeypatch):
    """Desktop no requiere el limitador ni Redis."""
    from cacao_accounting import limiter as limiter_module

    monkeypatch.setattr(limiter_module, "_has_limiter", False)
    app = Flask(__name__)
    app.config["MODO_ESCRITORIO"] = True
    limiter_module.init_limiter(app)
