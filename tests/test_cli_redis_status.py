# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2091: `cacaoctl status` distingue configuración de conectividad."""

from __future__ import annotations

import redis
from click.testing import CliRunner
import pytest

from cacao_accounting import cli
from cacao_accounting.config import configuracion
from cacao_accounting.database import helpers as database_helpers


def _invoke_status(app, monkeypatch, *, cache_type: str, redis_url: str) -> str:
    """Run the public status command with controlled database and cache services."""
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)
    monkeypatch.setattr(database_helpers, "verifica_coneccion_db", lambda _app: True)
    monkeypatch.setitem(configuracion, "CACHE_TYPE", cache_type)
    monkeypatch.setitem(configuracion, "CACHE_REDIS_URL", redis_url)

    result = CliRunner().invoke(cli.linea_comandos, ["status"])
    assert result.exit_code == 0, result.output
    redis_lines = [line for line in result.output.splitlines() if line.startswith("Redis")]
    assert len(redis_lines) == 1
    return redis_lines[0].split(":", maxsplit=1)[1].strip()


def test_sin_configuracion_no_afirma_conexion(app, monkeypatch):
    monkeypatch.setattr(redis, "from_url", lambda *_args, **_kwargs: pytest.fail("Redis must not be contacted"))

    assert _invoke_status(app, monkeypatch, cache_type="SimpleCache", redis_url="") == "No configurado"


def test_redis_disponible_reporta_conectado(app, monkeypatch):
    class Client:
        def ping(self):
            return True

    monkeypatch.setattr(redis, "from_url", lambda *_args, **_kwargs: Client())
    status = _invoke_status(app, monkeypatch, cache_type="RedisCache", redis_url="redis://localhost:6379/0")
    assert status == "Conectado"


def test_redis_caido_reporta_no_disponible(app, monkeypatch):
    class Client:
        def ping(self):
            raise redis.ConnectionError("sin servidor")

    monkeypatch.setattr(redis, "from_url", lambda *_args, **_kwargs: Client())
    status = _invoke_status(app, monkeypatch, cache_type="RedisCache", redis_url="redis://localhost:6379/0")
    assert status == "No disponible"
