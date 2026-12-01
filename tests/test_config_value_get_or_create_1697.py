# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1697: la sal SMTP se inicializa una sola vez aunque haya carrera.

`_get_or_create_password_salt()` hacía lectura y luego inserción directa, así
que dos procesos podían observar ausencia: uno insertaba y el otro fallaba al
chocar con la clave única. La creación condicional atómica garantiza que
ambos obtienen la misma sal sin duplicar la fila.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.config_values import get_or_create_config_value, set_config_value
from cacao_accounting.database import CacaoConfig, database
from cacao_accounting.messaging import email as email_module
from cacao_accounting.messaging.email import (
    SMTP_PASSWORD_SALT_KEY,
    _get_or_create_password_salt,
    decrypt_smtp_pass,
    encrypt_smtp_pass,
)


@pytest.fixture
def config_scenario(tmp_path):
    """Crea una base SQLite por prueba para aislar la configuración."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'config-get-or-create.sqlite'}",
            "SQLALCHEMY_ENGINE_OPTIONS": {"pool_size": 4, "max_overflow": 0},
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "SECRET_KEY": "config-get-or-create-test",
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with app.app_context():
        database.create_all()

    yield app

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def test_get_or_create_conserva_el_valor_existente(config_scenario):
    """Una clave ya persistida no se sobrescribe con el candidato nuevo."""
    app = config_scenario
    key = f"sal-{uuid4().hex[:8]}"

    with app.app_context():
        primero = get_or_create_config_value(key, lambda: "primera")
        database.session.commit()
        segundo = get_or_create_config_value(key, lambda: "segunda")
        database.session.commit()
        filas = database.session.execute(database.select(CacaoConfig).filter_by(key=key)).scalars().all()

    assert primero == "primera"
    assert segundo == "primera"
    assert [fila.value for fila in filas] == ["primera"]


def test_perdedor_relee_la_sal_ganadora(config_scenario, monkeypatch):
    """Si otra sesión gana la carrera, se usa su sal y no se duplica la clave."""
    app = config_scenario
    ganadora = base64.urlsafe_b64encode(b"x" * 16).decode("ascii")

    def urandom_con_competidor(_size):
        with app.app_context():
            set_config_value(SMTP_PASSWORD_SALT_KEY, ganadora)
            database.session.commit()
        return b"y" * 16

    with app.app_context():
        monkeypatch.setattr(email_module, "os", SimpleNamespace(urandom=urandom_con_competidor))
        salt = _get_or_create_password_salt()
        database.session.commit()
        filas = database.session.execute(database.select(CacaoConfig).filter_by(key=SMTP_PASSWORD_SALT_KEY)).scalars().all()

    assert salt == b"x" * 16
    assert [fila.value for fila in filas] == [ganadora]


def test_creacion_concurrente_de_la_sal_comparte_el_valor(config_scenario):
    """Dos inicializaciones simultáneas obtienen la misma sal sin error."""
    app = config_scenario
    barrier = Barrier(2, timeout=30)

    def crear_sal() -> bytes:
        with app.app_context():
            try:
                barrier.wait(timeout=20)
                salt = _get_or_create_password_salt()
                database.session.commit()
                return salt
            finally:
                database.session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:
        resultados = list(executor.map(lambda _: crear_sal(), range(2)))

    assert resultados[0] == resultados[1]
    assert len(resultados[0]) == 16

    with app.app_context():
        filas = database.session.execute(database.select(CacaoConfig).filter_by(key=SMTP_PASSWORD_SALT_KEY)).scalars().all()
        assert len(filas) == 1
        cifrado = encrypt_smtp_pass("secreto-smtp")
        database.session.commit()
        assert decrypt_smtp_pass(cifrado) == "secreto-smtp"
