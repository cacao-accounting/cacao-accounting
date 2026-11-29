# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Moreno Reyes

"""Fresh-schema bootstrap and no-upgrade contract (#1898)."""

from __future__ import annotations

from click.testing import CliRunner
from sqlalchemy import inspect, text

from cacao_accounting import cli, create_app
from cacao_accounting.database import Currency, User, database
from cacao_accounting.database.helpers import estado_esquema_base_datos, verificar_esquema_base_datos


def _app(tmp_path, name="app.sqlite"):
    """Create a Flask app backed by an isolated SQLite database."""
    return create_app(
        {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / name}",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "WTF_CSRF_ENABLED": False,
        }
    )


def _run_db_init(app, monkeypatch, *, seed=False):
    """Initialize a fresh database through the public CLI command."""
    from cacao_accounting.database import helpers

    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)
    monkeypatch.setattr(helpers, "resolver_credenciales_iniciales", lambda: ("admin", "secret-pass"))
    args = ["--seed"] if seed else []
    return CliRunner().invoke(cli.db_init, args)


def test_empty_database_is_classified_without_creating_tables(tmp_path):
    """A new database stays empty until `db init` is requested."""
    app = _app(tmp_path)
    with app.app_context():
        assert estado_esquema_base_datos()["status"] == "empty"
        assert inspect(database.engine).get_table_names() == []
        database.session.remove()
        database.engine.dispose()


def test_db_init_creates_fresh_schema(tmp_path, monkeypatch):
    """Fresh bootstrap creates the current model columns and initial data."""
    app = _app(tmp_path, "init.sqlite")
    result = _run_db_init(app, monkeypatch)

    assert result.exit_code == 0, result.output
    with app.app_context():
        assert estado_esquema_base_datos()["status"] == "current"
        inspector = inspect(database.engine)
        assert set(database.Model.metadata.tables).issubset(set(inspector.get_table_names()))
        assert "timezone" in {column["name"] for column in inspector.get_columns("user")}
        assert "timezone" in {column["name"] for column in inspector.get_columns("entity")}
        assert database.session.execute(database.select(User.id)).first() is not None
        database.session.remove()
        database.engine.dispose()


def test_repeating_db_init_does_not_duplicate_initial_data(tmp_path, monkeypatch):
    """A complete fresh bootstrap remains idempotent when init is repeated."""
    app = _app(tmp_path, "repeat.sqlite")
    first = _run_db_init(app, monkeypatch)
    assert first.exit_code == 0, first.output

    with app.app_context():
        user_count = database.session.execute(database.select(database.func.count()).select_from(User)).scalar_one()
        currency_count = database.session.execute(database.select(database.func.count()).select_from(Currency)).scalar_one()
    second = _run_db_init(app, monkeypatch)

    assert second.exit_code == 0, second.output
    with app.app_context():
        assert database.session.execute(database.select(database.func.count()).select_from(User)).scalar_one() == user_count
        assert database.session.execute(database.select(database.func.count()).select_from(Currency)).scalar_one() == currency_count
        database.session.remove()
        database.engine.dispose()


def test_db_init_rejects_partial_schema_without_repairing_it(tmp_path, monkeypatch):
    """A partial database is rejected and left for explicit recreation."""
    app = _app(tmp_path, "partial.sqlite")
    with app.app_context():
        database.session.execute(text("CREATE TABLE user (id VARCHAR(26) PRIMARY KEY)"))
        database.session.commit()
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)

    result = CliRunner().invoke(cli.db_init)

    assert result.exit_code != 0
    assert "reset --force" in result.output
    with app.app_context():
        assert inspect(database.engine).get_table_names() == ["user"]
        database.session.remove()
        database.engine.dispose()


def test_db_init_rejects_interrupted_seed_without_completing_it(tmp_path, monkeypatch):
    """A schema without its completed seed is discarded instead of resumed."""
    app = _app(tmp_path, "incomplete-seed.sqlite")
    with app.app_context():
        database.create_all()
        database.session.add(User(user="partial", password=b"x", active=True, classification="admin"))
        database.session.commit()
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)

    result = CliRunner().invoke(cli.db_init)

    assert result.exit_code != 0
    assert "reset --force" in result.output
    with app.app_context():
        assert database.session.execute(database.select(database.func.count()).select_from(Currency)).scalar_one() == 0
        database.session.remove()
        database.engine.dispose()


def test_db_migrate_is_diagnostic_only_for_a_current_database(tmp_path, monkeypatch):
    """The compatibility command never stamps or upgrades the application schema."""
    app = _app(tmp_path, "noop.sqlite")
    initialized = _run_db_init(app, monkeypatch)
    assert initialized.exit_code == 0, initialized.output
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)

    result = CliRunner().invoke(cli.db_migrate)

    assert result.exit_code == 0, result.output
    assert "no se aplican migraciones" in result.output.lower()
    with app.app_context():
        assert estado_esquema_base_datos()["status"] == "current"
        database.session.remove()
        database.engine.dispose()


def test_db_migrate_rejects_empty_database_without_initializing_it(tmp_path, monkeypatch):
    """The compatibility command does not create product tables on an empty database."""
    app = _app(tmp_path, "empty-migrate.sqlite")
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)

    result = CliRunner().invoke(cli.db_migrate)

    assert result.exit_code != 0
    assert "db init" in result.output.lower()
    with app.app_context():
        assert inspect(database.engine).get_table_names() == []
        database.session.remove()
        database.engine.dispose()


def test_startup_verifier_requires_explicit_recreation_for_partial_schema(tmp_path):
    """Runtime verification rejects an incompatible schema without altering it."""
    app = _app(tmp_path, "partial-startup.sqlite")
    with app.app_context():
        database.session.execute(text("CREATE TABLE user (id VARCHAR(26) PRIMARY KEY)"))
        database.session.commit()

        try:
            verificar_esquema_base_datos()
        except RuntimeError as exc:
            assert "reset --force" in str(exc)
        else:
            raise AssertionError("partial schema was accepted")

        assert inspect(database.engine).get_table_names() == ["user"]
        database.session.remove()
        database.engine.dispose()


def test_db_migrate_no_longer_accepts_historical_revision_arguments(tmp_path, monkeypatch):
    """The public CLI exposes no incrementally selectable schema revisions."""
    app = _app(tmp_path, "revision-argument.sqlite")
    monkeypatch.setattr(cli, "_obtener_aplicacion", lambda: app)

    result = CliRunner().invoke(cli.db_migrate, ["--revision", "20261015_0001"])

    assert result.exit_code != 0
    assert "no such option" in result.output.lower()
    with app.app_context():
        assert inspect(database.engine).get_table_names() == []
        database.session.remove()
        database.engine.dispose()
