# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Contrato de bootstrap y diagnóstico estructural Pre-Alpha (#1898)."""

from __future__ import annotations

import pytest
from click.testing import CliRunner
from sqlalchemy import MetaData, inspect, text

from cacao_accounting import cli, create_app
from cacao_accounting.database import database
from cacao_accounting.database.helpers import estado_esquema_base_datos, verificar_esquema_base_datos


def _app(tmp_path, name="app.sqlite"):
    """Construye una aplicación con una base SQLite aislada."""
    return create_app(
        {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / name}",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "WTF_CSRF_ENABLED": False,
        }
    )


def _registrar_bootstrap_completo() -> None:
    """Marca una base existente como inicializada sin crear historial Alembic."""
    from cacao_accounting.database import CacaoConfig, User

    database.session.add(User(user="admin", password=b"x", active=True, classification="admin"))
    database.session.add(CacaoConfig(key="SETUP_COMPLETE", value="True"))
    database.session.commit()


def test_estado_empty_db(tmp_path):
    """Una base vacía se distingue de un esquema parcialmente inicializado."""
    app = _app(tmp_path)
    with app.app_context():
        estado = estado_esquema_base_datos()
        assert estado["status"] == "empty"
        assert estado["alembic_table"] is False
        database.session.remove()
        database.engine.dispose()


def test_db_init_fresh_db_stamps_alembic_head(tmp_path, monkeypatch):
    """La inicialización nueva crea el modelo y registra el baseline dummy."""
    app = _app(tmp_path, "init.sqlite")
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)
    from cacao_accounting.database import helpers as db_helpers

    monkeypatch.setattr(db_helpers, "resolver_credenciales_iniciales", lambda: ("admin", "secret-pass"))
    result = CliRunner().invoke(cli.db_init)
    assert result.exit_code == 0, result.output
    with app.app_context():
        estado = estado_esquema_base_datos()
        assert estado["status"] == "current"
        assert inspect(database.engine).has_table("user")
        assert inspect(database.engine).has_table("alembic_version")
        database.session.remove()
        database.engine.dispose()


def test_db_migrate_rejects_empty_db(tmp_path, monkeypatch):
    """El diagnóstico no inicializa una base vacía como si fuera una actualización."""
    app = _app(tmp_path, "empty.sqlite")
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)
    result = CliRunner().invoke(cli.db_migrate)
    assert result.exit_code != 0
    assert "db init" in result.output.lower() or "inicializada" in result.output.lower()


def test_db_migrate_rejects_partial_schema(tmp_path, monkeypatch):
    """Una base parcial se rechaza sin completar ni reparar tablas."""
    app = _app(tmp_path, "partial.sqlite")
    with app.app_context():
        database.session.execute(text("CREATE TABLE user (id VARCHAR(26) PRIMARY KEY)"))
        database.session.commit()
        database.session.remove()
        database.engine.dispose()
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)
    result = CliRunner().invoke(cli.db_migrate)
    assert result.exit_code != 0
    assert "parcial" in result.output.lower() or "respaldo" in result.output.lower()


def test_db_migrate_rejects_bootstrap_incomplete(tmp_path, monkeypatch):
    """Un esquema completo sin seeds no se reporta como actualización exitosa."""
    app = _app(tmp_path, "bootstrap_incomplete.sqlite")
    with app.app_context():
        database.create_all()
        estado = estado_esquema_base_datos()
        assert estado["status"] == "bootstrap_incomplete"
        database.session.remove()
        database.engine.dispose()
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)
    result = CliRunner().invoke(cli.db_migrate)
    assert result.exit_code != 0
    assert "parcial" in result.output.lower() or "respaldo" in result.output.lower()


def test_unversioned_schema_missing_required_column_is_rejected(tmp_path, monkeypatch):
    """La falta de una columna requerida impide sellar un esquema incompleto."""
    app = _app(tmp_path, "unversioned_missing_column.sqlite")
    with app.app_context():
        from cacao_accounting.database import CacaoConfig, User

        database.create_all()
        database.session.execute(text("ALTER TABLE audit_trail DROP COLUMN hash_version"))
        database.session.add(User(user="admin", password=b"x", active=True, classification="admin"))
        database.session.add(CacaoConfig(key="SETUP_COMPLETE", value="True"))
        database.session.commit()

        columns = {column["name"] for column in inspect(database.engine).get_columns("audit_trail")}
        assert "hash_version" not in columns
        estado = estado_esquema_base_datos()
        assert estado["status"] == "partial"
        with pytest.raises(RuntimeError, match="parcial|inconsistente"):
            verificar_esquema_base_datos(permitir_migrar=True)
        assert not inspect(database.engine).has_table("alembic_version")
        assert database.session.execute(database.select(database.func.count()).select_from(User)).scalar_one() == 1
        assert database.session.execute(database.select(database.func.count()).select_from(CacaoConfig)).scalar_one() == 1
        database.session.remove()
        database.engine.dispose()

    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)
    result = CliRunner().invoke(cli.db_migrate)
    assert result.exit_code != 0
    assert "parcial" in result.output.lower() or "respaldo" in result.output.lower()
    with app.app_context():
        assert not inspect(database.engine).has_table("alembic_version")
        assert database.session.execute(database.select(database.func.count()).select_from(User)).scalar_one() == 1
        assert database.session.execute(database.select(database.func.count()).select_from(CacaoConfig)).scalar_one() == 1
        database.session.remove()
        database.engine.dispose()


@pytest.mark.parametrize("missing_structure", ["index", "foreign_key"])
def test_unversioned_schema_missing_index_or_fk_is_rejected(tmp_path, missing_structure):
    """Columnas completas no bastan si falta un índice o una clave foránea."""
    app = _app(tmp_path, f"missing_{missing_structure}.sqlite")
    with app.app_context():
        from cacao_accounting.database import CacaoConfig, CompanyParty, User

        database.create_all()
        if missing_structure == "index":
            database.session.execute(text("DROP INDEX ix_audit_trail_document_lookup"))
        else:
            metadata = MetaData()
            replacement = CompanyParty.__table__.to_metadata(metadata)
            for foreign_key in list(replacement.foreign_key_constraints):
                replacement.constraints.remove(foreign_key)
            CompanyParty.__table__.drop(bind=database.engine)
            replacement.create(bind=database.engine)
        _registrar_bootstrap_completo()

        assert estado_esquema_base_datos()["status"] == "partial"
        with pytest.raises(RuntimeError, match="parcial|inconsistente"):
            verificar_esquema_base_datos(permitir_migrar=True)
        assert not inspect(database.engine).has_table("alembic_version")
        assert database.session.execute(database.select(database.func.count()).select_from(User)).scalar_one() == 1
        assert database.session.execute(database.select(database.func.count()).select_from(CacaoConfig)).scalar_one() == 1
        database.session.remove()
        database.engine.dispose()
