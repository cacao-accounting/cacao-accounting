# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1697: un esquema legacy sin unicidad falla cerrado antes del upsert."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.config_values import get_or_create_config_value, set_config_value
from cacao_accounting.database import CacaoConfig, database
from cacao_accounting.database.helpers import estado_esquema_base_datos, verificar_esquema_base_datos


@pytest.fixture
def legacy_config_app(tmp_path):
    """Crea una base completa y sustituye cacao_config por su definición sin unique."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'legacy-config.sqlite'}",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with app.app_context():
        database.create_all()
        CacaoConfig.__table__.drop(bind=database.engine)
        database.session.execute(
            text(
                "CREATE TABLE cacao_config ("
                "id VARCHAR(26) PRIMARY KEY, "
                "key VARCHAR(50) NOT NULL, "
                "value VARCHAR(500) NOT NULL)"
            )
        )
        database.session.commit()

    yield app

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def test_upsert_rechaza_esquema_legacy_sin_escribir(legacy_config_app):
    """El escritor no emite ON CONFLICT sobre una tabla que no puede satisfacerlo."""
    with legacy_config_app.app_context():
        with pytest.raises(RuntimeError, match="esquema parcial"):
            set_config_value("legacy-setting", "1")
        database.session.rollback()

        assert database.session.execute(database.select(CacaoConfig)).scalars().all() == []


def test_get_or_create_rechaza_esquema_legacy_antes_de_generar_valor(legacy_config_app):
    """Ni siquiera se genera una sal candidata si el esquema no garantiza unicidad."""
    invocado = False

    def candidato() -> str:
        nonlocal invocado
        invocado = True
        return "candidate"

    with legacy_config_app.app_context():
        with pytest.raises(RuntimeError, match="esquema parcial"):
            get_or_create_config_value("legacy-salt", candidato)
        database.session.rollback()

    assert invocado is False


def test_verificacion_de_arranque_rechaza_esquema_legacy(legacy_config_app):
    """El contrato #1898 detecta la falta del unique y no sella ni repara el esquema."""
    with legacy_config_app.app_context():
        assert estado_esquema_base_datos()["status"] == "partial"
        with pytest.raises(RuntimeError, match="esquema parcial"):
            verificar_esquema_base_datos(permitir_migrar=False)
