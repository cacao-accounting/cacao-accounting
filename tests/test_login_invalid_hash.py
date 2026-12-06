# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1965: un hash de contraseña ilegible no rompe ni autentica el login.

Las dos formas de credencial corrupta deben rechazarse de manera controlada,
sin convertir el intento en una sesión autenticada ni alterar el hash guardado.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting.database import User, database

HASHES_INVALIDOS = [
    pytest.param(b"bad", id="sin-encabezado-argon2"),
    pytest.param(b"$argon2id$v=19$m=65536,t=3,p=4$c2FsdA$no-es-un-hash", id="cuerpo-argon2-corrupto"),
]


@pytest.mark.parametrize("hash_invalido", HASHES_INVALIDOS)
def test_login_rechaza_hash_invalido_sin_mutar_credencial(app, client, hash_invalido):
    """El login rechaza hashes corruptos y conserva la cuenta sin autenticar."""
    usuario = f"hash-{uuid4().hex[:8]}"
    with app.app_context():
        database.session.add(
            User(
                user=usuario,
                name="Hash inválido",
                password=hash_invalido,
                classification="user",
                active=True,
                company="cacao",
            )
        )
        database.session.commit()

    try:
        response = client.post("/login", data={"usuario": usuario, "acceso": "CualquierClave1"})

        assert response.status_code == 302
        assert response.headers["Location"].endswith("/login")
        with client.session_transaction() as session:
            assert "_user_id" not in session

        with app.app_context():
            registro = database.session.execute(database.select(User).filter_by(user=usuario)).scalar_one()
            assert registro.password == hash_invalido
            assert registro.active is True
    finally:
        with app.app_context():
            registro = database.session.execute(database.select(User).filter_by(user=usuario)).scalar_one_or_none()
            if registro is not None:
                database.session.delete(registro)
                database.session.commit()
