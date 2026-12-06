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
