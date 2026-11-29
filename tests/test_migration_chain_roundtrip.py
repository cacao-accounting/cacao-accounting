# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Contrato dummy de Alembic para el esquema nuevo Pre-Alpha (#1898)."""

from __future__ import annotations

import sqlalchemy as sa

from cacao_accounting import alembic, create_app
from cacao_accounting.database import database


def test_alembic_solo_mantiene_un_baseline_noop(tmp_path):
    """La única revisión marca versión sin construir ni destruir el esquema."""
    app = create_app(
        {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'baseline-migration.sqlite'}",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "baseline-migration-test",
        }
    )

    with app.app_context():
        assert alembic.script_directory.get_heads() == ["20260809_0001"]
        assert not sa.inspect(database.engine).has_table("user")
        alembic.upgrade("head")
        assert {script.revision for script in alembic.current()} == {"20260809_0001"}
        inspector = sa.inspect(database.engine)
        assert not inspector.has_table("user")
        assert not inspector.has_table("audit_trail")

        alembic.downgrade("base")
        assert alembic.current() == ()
        assert not sa.inspect(database.engine).has_table("user")
        database.session.remove()
        database.engine.dispose()
