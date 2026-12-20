# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Pruebas de revocación de dispositivos y desbloqueo administrativo."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from cacao_accounting.admin import session_security_service as service


@pytest.mark.parametrize("method_name", ["delete", "flush"])
def test_revocar_dispositivo_existente_elimina_y_confirma_cambios(monkeypatch, method_name):
    """La revocación de un dispositivo existente lo elimina y hace flush."""
    device = object()
    session = Mock()
    session.get.return_value = device
    monkeypatch.setattr(service.database, "session", session)

    assert service.revocar_dispositivo("device-1") is True

    session.get.assert_called_once_with(service.RecognizedDevice, "device-1")
    getattr(session, method_name).assert_called_once_with(*(() if method_name == "flush" else (device,)))


def test_revocar_dispositivo_inexistente_no_muta_la_sesion(monkeypatch):
    """Un identificador desconocido se informa sin borrar ni hacer flush."""
    session = Mock()
    session.get.return_value = None
    monkeypatch.setattr(service.database, "session", session)

    assert service.revocar_dispositivo("missing") is False

    session.delete.assert_not_called()
    session.flush.assert_not_called()


@pytest.mark.parametrize(
    ("user", "expected"),
    [
        (None, False),
        (Mock(lockout_until=None, failed_login_count=0), False),
        (Mock(lockout_until=None, failed_login_count=2), True),
    ],
)
def test_desbloquear_cuenta_usuario_respeta_estado_y_existencia(monkeypatch, user, expected):
    """Solo se desbloquean cuentas existentes que tengan bloqueo o intentos fallidos."""
    session = Mock()
    session.get.return_value = user
    monkeypatch.setattr(service.database, "session", session)
    desbloquear = Mock()
    monkeypatch.setattr("cacao_accounting.auth.account_throttling.desbloquear_cuenta", desbloquear)

    assert service.desbloquear_cuenta_usuario("user-1") is expected

    if expected:
        desbloquear.assert_called_once_with(user)
        session.flush.assert_called_once_with()
    else:
        desbloquear.assert_not_called()
        session.flush.assert_not_called()
