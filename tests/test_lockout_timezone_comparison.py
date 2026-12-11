# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1738: el bloqueo compara valores con zona horaria sin TypeError."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

AHORA_UTC = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def test_lockout_aware_futuro_bloquea(app, monkeypatch):
    """Un lockout aware futuro se interpreta como bloqueado."""
    from cacao_accounting.auth import account_throttling

    hora_local = datetime(2026, 11, 23, 14, 5, tzinfo=timezone(timedelta(hours=2)))
    usuario = SimpleNamespace(lockout_until=hora_local)
    monkeypatch.setattr(account_throttling, "_now_utc", lambda: AHORA_UTC)

    with app.app_context():
        assert account_throttling.esta_bloqueada(usuario) is True


@pytest.mark.parametrize("minutos_respecto_a_ahora", [0, -1])
def test_lockout_aware_vencido_o_en_limite_desbloquea(app, monkeypatch, minutos_respecto_a_ahora):
    """El lockout vencido o exactamente al límite deja de bloquear."""
    from cacao_accounting.auth import account_throttling

    instante = AHORA_UTC + timedelta(minutes=minutos_respecto_a_ahora)
    lockout_local = instante.replace(tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=2)))
    usuario = SimpleNamespace(lockout_until=lockout_local)
    monkeypatch.setattr(account_throttling, "_now_utc", lambda: AHORA_UTC)

    with app.app_context():
        assert account_throttling.esta_bloqueada(usuario) is False
        assert usuario.lockout_until is None


def test_tiempo_restante_acepta_lockout_aware(app, monkeypatch):
    """El tiempo restante calcula lockouts PostgreSQL aware en UTC."""
    from cacao_accounting.auth import account_throttling

    ahora = AHORA_UTC.replace(tzinfo=timezone.utc)
    usuario = SimpleNamespace(lockout_until=ahora + timedelta(minutes=5))
    monkeypatch.setattr(account_throttling, "_now_utc", lambda: AHORA_UTC)

    with app.app_context():
        assert account_throttling.tiempo_restante_bloqueo(usuario) == 300


def test_tiempo_restante_limpia_lockout_aware_en_el_limite(app, monkeypatch):
    """El tiempo restante cero ya no cuenta como bloqueo activo."""
    from cacao_accounting.auth import account_throttling

    lockout_en_limite = AHORA_UTC.replace(tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=-5)))
    usuario = SimpleNamespace(lockout_until=lockout_en_limite)
    monkeypatch.setattr(account_throttling, "_now_utc", lambda: AHORA_UTC)

    with app.app_context():
        assert account_throttling.tiempo_restante_bloqueo(usuario) is None
        assert usuario.lockout_until is None


def test_listar_cuentas_bloqueadas_acepta_lockout_aware(app, monkeypatch):
    """El listado calcula el tiempo de filas aware sin comparar zonas mixtas."""
    from cacao_accounting.auth import account_throttling

    ahora = AHORA_UTC.replace(tzinfo=timezone.utc)
    usuario = SimpleNamespace(lockout_until=ahora + timedelta(minutes=5))
    expirado = SimpleNamespace(lockout_until=AHORA_UTC.replace(tzinfo=timezone.utc) - timedelta(minutes=1))
    monkeypatch.setattr(account_throttling, "_now_utc", lambda: AHORA_UTC)
    monkeypatch.setattr(
        account_throttling.database.session,
        "scalars",
        lambda _query: SimpleNamespace(all=lambda: [usuario, expirado]),
    )

    with app.app_context():
        assert account_throttling.listar_cuentas_bloqueadas() == [(usuario, 300)]


@pytest.mark.database
def test_lockout_persistido_en_postgresql():
    """Un lockout real con zona se lee por las tres rutas de throttling."""
    from cacao_accounting import create_app
    from cacao_accounting.auth import account_throttling
    from cacao_accounting.config import configuracion
    from cacao_accounting.database import User, database

    application = create_app({**configuracion, "TESTING": True, "WTF_CSRF_ENABLED": False})
    user_id = f"lockout-{uuid4().hex[:8]}"
    with application.app_context():
        if database.engine.dialect.name != "postgresql":
            pytest.skip("La persistencia de lockout con zona requiere PostgreSQL.")
        try:
            database.session.add(
                User(
                    id=user_id,
                    user=user_id,
                    name="Lockout",
                    password=b"x",
                    active=True,
                    lockout_until=datetime.now(timezone.utc) + timedelta(minutes=5),
                )
            )
            database.session.commit()
            database.session.expire_all()
            usuario = database.session.get(User, user_id)

            assert account_throttling.esta_bloqueada(usuario) is True
            restante = account_throttling.tiempo_restante_bloqueo(usuario)
            assert restante is not None and 0 < restante <= 300
            bloqueadas = account_throttling.listar_cuentas_bloqueadas()
            assert any(str(bloqueado.id) == user_id for bloqueado, _ in bloqueadas)
        finally:
            usuario = database.session.get(User, user_id)
            if usuario is not None:
                database.session.delete(usuario)
                database.session.commit()
