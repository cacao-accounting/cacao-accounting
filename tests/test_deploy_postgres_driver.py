# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1851: Compose usa psycopg y espera a PostgreSQL con su configuración real."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import yaml

RAIZ = Path(__file__).resolve().parents[1]


def _compose_services() -> dict[str, dict]:
    """Load the public services configuration from the Compose YAML document."""
    compose = yaml.safe_load((RAIZ / "docker-compose.yml").read_text(encoding="utf-8"))
    return compose["services"]


def _environment(service: dict) -> dict[str, str]:
    """Normalize Compose environment entries represented as mapping or list."""
    entries = service.get("environment", {})
    if isinstance(entries, dict):
        return entries
    return dict(entry.split("=", maxsplit=1) for entry in entries)


def test_configuracion_compone_url_con_psycopg_y_preserva_credenciales() -> None:
    """La configuración pública construye una URL válida para el driver instalado."""
    password = "clave@segura:2026/01"
    environment = os.environ.copy()
    for key in ("CACAO_DATABASE_URL", "CACAO_DB", "DATABASE_URL", "CACAO_DB_USER", "CACAO_DB_PASSWORD", "CACAO_DB_NAME"):
        environment.pop(key, None)
    environment.update(
        {
            "CACAO_TEST": "1",
            "CACAO_DB_USER": "cacao",
            "CACAO_DB_PASSWORD": password,
            "CACAO_DB_NAME": "cacaodb",
        }
    )
    script = (
        "import json; from sqlalchemy.engine import make_url; "
        "from cacao_accounting.config import configuracion; "
        "url = make_url(configuracion['SQLALCHEMY_DATABASE_URI']); "
        "print(json.dumps([url.drivername, url.username, url.password, url.database]))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        env=environment,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["postgresql+psycopg", "cacao", password, "cacaodb"]


def test_compose_exige_password_y_alinea_healthcheck_con_postgres() -> None:
    """La contraseña no puede estar vacía y la app espera al DB configurado."""
    services = _compose_services()
    app_environment = _environment(services["app"])
    db_environment = _environment(services["db"])
    required_password = "${DB_PASSWORD:?DB_PASSWORD must be set}"

    assert app_environment["CACAO_DB_USER"] == "${DB_USER:-cacao}"
    assert app_environment["CACAO_DB_NAME"] == "${DB_NAME:-cacaodb}"
    assert app_environment["CACAO_DB_PASSWORD"] == required_password
    assert db_environment["POSTGRES_USER"] == app_environment["CACAO_DB_USER"]
    assert db_environment["POSTGRES_DB"] == app_environment["CACAO_DB_NAME"]
    assert db_environment["POSTGRES_PASSWORD"] == required_password

    healthcheck = services["db"]["healthcheck"]["test"]
    assert healthcheck[0] == "CMD-SHELL"
    assert healthcheck[1] == 'pg_isready -U "$${POSTGRES_USER}" -d "$${POSTGRES_DB}"'
    assert services["app"]["depends_on"]["db"]["condition"] == "service_healthy"
