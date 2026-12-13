# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2617: el seed demo del CLI se rechaza en modo escritorio.

El seed demo crea varias entidades y no fue pensado para el modo escritorio,
que opera con una sola entidad. Los comandos que lo cargan deben fallar antes
de tocar la base de datos en lugar de dejar un esquema o datos parciales.
"""

from __future__ import annotations

import sqlite3

from click.testing import CliRunner

from cacao_accounting import cli, create_app
from cacao_accounting.database import CacaoConfig, database
from cacao_accounting.database import helpers as db_helpers


def _app(tmp_path, name="desktop.sqlite"):
    """Crea una aplicación real con una base SQLite aislada y modo escritorio."""
    return create_app(
        {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / name}",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "WTF_CSRF_ENABLED": False,
            "MODO_ESCRITORIO": True,
        }
    )


def _tablas(ruta) -> set[str]:
    """Devuelve las tablas de usuario presentes en un archivo SQLite."""
    with sqlite3.connect(ruta) as conexion:
        return {fila[0] for fila in conexion.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _fallar_si_se_ejecuta(nombre: str):
    """Devuelve un reemplazo que delata una llamada no esperada."""

    def _fallar(*args, **kwargs):
        raise AssertionError(f"{nombre} no debe ejecutarse en modo escritorio")

    return _fallar


def test_db_init_seed_no_crea_base_en_modo_escritorio(tmp_path, monkeypatch):
    """`db init --seed` se rechaza antes de crear el esquema."""
    desktop_app = _app(tmp_path, "init.sqlite")
    ruta = tmp_path / "init.sqlite"
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: desktop_app)
    monkeypatch.setattr(db_helpers, "resolver_credenciales_iniciales", lambda: ("admin", "AdminPass!123"))

    with desktop_app.app_context():
        result = CliRunner().invoke(cli.db_init, ["--seed"])
        database.session.remove()
        database.engine.dispose()

    assert result.exit_code == 1
    assert "modo escritorio" in result.output
    assert _tablas(ruta) == set()


def test_db_reset_seed_no_elimina_base_en_modo_escritorio(tmp_path, monkeypatch):
    """`db reset --seed` se rechaza antes de la operación destructiva."""
    desktop_app = _app(tmp_path, "reset.sqlite")
    with desktop_app.app_context():
        database.create_all()
        database.session.add(CacaoConfig(key="MARCADOR", value="1"))
        database.session.commit()

    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: desktop_app)
    monkeypatch.setattr(db_helpers, "resolver_credenciales_iniciales", lambda: ("admin", "AdminPass!123"))

    with desktop_app.app_context():
        result = CliRunner().invoke(cli.db_reset, ["--force", "--seed"])
        marcador = database.session.execute(database.select(CacaoConfig).filter_by(key="MARCADOR")).first()
        database.session.remove()
        database.engine.dispose()

    assert result.exit_code == 1
    assert "modo escritorio" in result.output
    assert marcador is not None


def test_db_seed_no_inserta_datos_en_modo_escritorio(tmp_path, monkeypatch):
    """`db seed` se rechaza sin invocar la carga de datos demo."""
    desktop_app = _app(tmp_path, "seed.sqlite")
    with desktop_app.app_context():
        database.create_all()

    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: desktop_app)
    monkeypatch.setattr("cacao_accounting.datos.dev.dev_data", _fallar_si_se_ejecuta("dev_data"))

    with desktop_app.app_context():
        result = CliRunner().invoke(cli.db_seed, ["--force"])
        database.session.remove()
        database.engine.dispose()

    assert result.exit_code == 1
    assert "modo escritorio" in result.output
