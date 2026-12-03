# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1851: la contraseña de PostgreSQL se codifica al componer la URL."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from sqlalchemy.engine import make_url
import yaml

from cacao_accounting.database_url import database_url_from_parts

RAIZ = Path(__file__).resolve().parents[1]


def test_caracteres_reservados_sobreviven_a_la_url():
    """@, :, /, % y espacios se codifican y se recuperan al parsear."""
    password = "p@ss:/word con % y espacios"

    url = database_url_from_parts(user="cacao", password=password, host="db", port="5432", name="cacaodb")

    parsed = make_url(url)
    assert parsed.username == "cacao"
    assert parsed.password == password
    assert parsed.database == "cacaodb"


def test_compose_no_interpola_la_contrasena_en_la_uri():
    """Compose entrega componentes y la app compone la URL codificada."""
    compose = yaml.safe_load((RAIZ / "docker-compose.yml").read_text(encoding="utf-8"))
    environment = compose["services"]["app"]["environment"]
    if isinstance(environment, list):
        environment = dict(item.split("=", maxsplit=1) for item in environment)

    assert "CACAO_DATABASE_URL" not in environment
    assert environment["CACAO_DB_USER"] == "${DB_USER:-cacao}"
    assert environment["CACAO_DB_PASSWORD"] == "${DB_PASSWORD:?DB_PASSWORD must be set}"
    assert environment["CACAO_DB_NAME"] == "${DB_NAME:-cacaodb}"


def test_la_configuracion_compone_la_url_desde_componentes():
    """config.py acepta CACAO_DB_* como fuente cuando no hay URL explícita."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"CACAO_DATABASE_URL", "CACAO_DB", "DATABASE_URL", "CACAO_DB_USER", "CACAO_DB_PASSWORD", "CACAO_DB_NAME"}
    }
    environment.update(
        {
            "CACAO_TEST": "1",
            "CACAO_DB_USER": "cacao",
            "CACAO_DB_PASSWORD": "clave@segura:2026/01",
            "CACAO_DB_NAME": "cacaodb",
        }
    )
    script = (
        "import json; from sqlalchemy.engine import make_url; "
        "from cacao_accounting.config import configuracion; "
        "url = make_url(configuracion['SQLALCHEMY_DATABASE_URI']); "
        "print(json.dumps([url.username, url.password, url.database]))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=environment,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["cacao", "clave@segura:2026/01", "cacaodb"]
