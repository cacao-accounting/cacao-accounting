# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Pruebas del mapeo de DATABASE_URL en la CLI ``cacaoctl``.

La configuración de la base de datos se resuelve al importar
``cacao_accounting.config``, pero ``cacaoctl`` debe respetar ``DATABASE_URL``
del entorno vigente al crear la aplicación Flask, incluso cuando la variable
se define tras cargar el módulo de configuración.
"""

from __future__ import annotations

from cacao_accounting.cli import _obtener_aplicacion


def test_obtener_aplicacion_respeta_database_url(monkeypatch, tmp_path):
    """``cacaoctl`` usa DATABASE_URL del entorno al crear la app.

    La variable se re-evalúa dentro de ``_obtener_aplicacion`` para que la CLI
    respete ``DATABASE_URL`` aunque se inyectara después de importar
    ``cacao_accounting.config``.
    """
    db_file = tmp_path / "mapping.db"

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("CACAO_DATABASE_URL", raising=False)
    monkeypatch.delenv("CACAO_DB", raising=False)

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")

    app = _obtener_aplicacion()

    assert app.config["SQLALCHEMY_DATABASE_URI"] == f"sqlite:///{db_file}"


def test_database_url_se_usa_aunque_cacao_db_sea_un_nombre(monkeypatch, tmp_path):
    """Una variable de mayor prioridad que no es URI no oculta DATABASE_URL."""
    db_file = tmp_path / "fallback.db"
    for name in ("DATABASE_URL", "CACAO_DATABASE_URL", "CACAO_DB", "CACAO_DB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CACAO_DB", "cacaodb")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")

    app = _obtener_aplicacion()

    assert app.config["SQLALCHEMY_DATABASE_URI"] == f"sqlite:///{db_file}"


def test_resolver_entorno_ignora_uri_invalida_y_usa_la_siguiente(monkeypatch):
    """El resolver recorre las variables hasta encontrar una URI válida."""
    from cacao_accounting.config import resuelve_direccion_base_datos_entorno

    for name in ("DATABASE_URL", "CACAO_DATABASE_URL", "CACAO_DB", "CACAO_DB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CACAO_DATABASE_URL", "cacaodb")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/cacaodb")

    resuelta = resuelve_direccion_base_datos_entorno()

    assert resuelta is not None
    uri, opciones = resuelta
    assert uri == "postgresql+psycopg://user:pass@localhost:5432/cacaodb"
    assert opciones["pool_pre_ping"] is True


def test_resolver_entorno_devuelve_none_si_todo_es_invalido(monkeypatch):
    """Sin ninguna URI válida el llamador conserva su fallback explícito."""
    from cacao_accounting.config import resuelve_direccion_base_datos_entorno

    for name in ("DATABASE_URL", "CACAO_DATABASE_URL", "CACAO_DB", "CACAO_DB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CACAO_DB", "cacaodb")

    assert resuelve_direccion_base_datos_entorno() is None
