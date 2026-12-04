# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1702: expiración y respuesta compiten sin sobrescribir el estado terminal."""

from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from threading import Event, get_ident
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.contabilidad import balance_confirmation_bp
from cacao_accounting.contabilidad.balance_confirmation import compute_snapshot_hash
from cacao_accounting.contabilidad.balance_confirmation_bp import _mark_expired
from cacao_accounting.database import (
    BalanceConfirmation,
    BalanceConfirmationInvitation,
    Currency,
    Entity,
    Party,
    database,
)

pytestmark = pytest.mark.database


def _confirmacion(application, *, expira_en: timedelta) -> tuple[str, str, str]:
    sufijo = uuid4().hex[:12]
    token = f"race-{sufijo}"
    with application.app_context():
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="alpha",
                    name="Alfa",
                    company_name=f"Alfa {sufijo}",
                    tax_id=f"T-{sufijo}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
            ]
        )
        database.session.flush()
        party = Party(code=f"CLI-{sufijo}", name="Cliente", is_customer=True, is_active=True)
        database.session.add(party)
        database.session.flush()
        confirmation = BalanceConfirmation(
            company="alpha",
            document_no=f"BC-{sufijo}",
            party_type="customer",
            party_id=party.id,
            cutoff_date=date(2026, 5, 31),
            status="sent",
            expires_at=datetime.now(timezone.utc) + expira_en,
            snapshot_json=json.dumps({"items": [], "totals": {}, "company_name": "Alfa"}),
        )
        confirmation.snapshot_hash = compute_snapshot_hash(json.loads(confirmation.snapshot_json))
        database.session.add(confirmation)
        database.session.flush()
        invitation = BalanceConfirmationInvitation(
            balance_confirmation_id=confirmation.id,
            email="cliente@example.test",
            token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            verification_code_hash=hashlib.sha256(b"123456").hexdigest(),
            status="pending",
            failed_attempts=0,
            expires_at=confirmation.expires_at,
        )
        database.session.add(invitation)
        database.session.commit()
        return confirmation.id, token, invitation.id


def _post_public_response(application, confirmation_id: str, token: str, invitation_id: str):
    """Answer through the same public route used by an external reviewer."""
    client = application.test_client()
    with client.session_transaction() as session:
        session[f"verified_confirmation_{confirmation_id}"] = invitation_id
        session[f"verified_confirmation_name_{confirmation_id}"] = ("Cliente", "Prueba")
    return client.post(f"/confirm-balance/{token}/respond", data={"response_type": "confirmed"})


def _expirar(
    application,
    confirmation_id: str,
    *,
    now: datetime,
    capturado: Event | None = None,
) -> bool:
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, confirmation_id)
        if capturado is not None:
            capturado.set()
        expiration_thread = get_ident()
        original_clock = balance_confirmation_bp._utcnow

        def clock_for_expiration_thread():
            if get_ident() == expiration_thread:
                return now
            return original_clock()

        with patch.object(balance_confirmation_bp, "_utcnow", side_effect=clock_for_expiration_thread):
            resultado = _mark_expired(confirmation)
        database.session.commit()
        return resultado


def _postgresql_uri() -> str:
    """Devuelve la URI Tier 1 configurada o salta el caso fuera de CI."""
    uri = str(configuracion.get("SQLALCHEMY_DATABASE_URI", ""))
    if not uri.startswith("postgresql"):
        pytest.skip("La carrera expiración/respuesta se valida en PostgreSQL Tier 1.")
    if os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true.")
    return uri


@contextmanager
def _postgresql_app(uri: str):
    """Crea y limpia una app PostgreSQL en un esquema aislado por ejecución."""
    schema_name = f"bc_race_{uuid4().hex[:12]}"
    bootstrap_engine = create_engine(uri)
    application = None
    try:
        with bootstrap_engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        engine_options: Any = {
            "pool_size": 4,
            "max_overflow": 0,
            "connect_args": {"options": f"-csearch_path={schema_name}"},
        }
        application = create_app(
            {
                **configuracion,
                "SQLALCHEMY_DATABASE_URI": uri,
                "SQLALCHEMY_ENGINE_OPTIONS": cast(Any, engine_options),
                "SQLALCHEMY_TRACK_MODIFICATIONS": False,
                "WTF_CSRF_ENABLED": False,
                "TESTING": True,
                "MODO_ESCRITORIO": False,
                "SECRET_KEY": "isolated-balance-race-test",
            }
        )
        with application.app_context():
            database.create_all()
        yield application
    finally:
        if application is not None:
            with application.app_context():
                database.session.remove()
                database.engine.dispose()
        with bootstrap_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
        bootstrap_engine.dispose()


def test_postgresql_respuesta_publica_gana_y_expiracion_no_sobrescribe(monkeypatch):
    """La ruta pública gana con lock y una expiración concurrente no la revierte."""
    with _postgresql_app(_postgresql_uri()) as application:
        confirmation_id, token, invitation_id = _confirmacion(application, expira_en=timedelta(hours=1))
        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            assert confirmation is not None and confirmation.expires_at is not None
            deadline = confirmation.expires_at
        validada = Event()
        continuar_respuesta = Event()
        original_validation = balance_confirmation_bp._validated_public_response

        def validate_then_hold():
            result = original_validation()
            validada.set()
            assert continuar_respuesta.wait(timeout=30), "No se liberó la respuesta pública"
            return result

        monkeypatch.setattr(balance_confirmation_bp, "_validated_public_response", validate_then_hold)
        with ThreadPoolExecutor(max_workers=2) as workers:
            response = workers.submit(_post_public_response, application, confirmation_id, token, invitation_id)
            try:
                assert validada.wait(timeout=10), "La ruta pública no validó la respuesta"
                expiration_started = Event()
                expiration = workers.submit(
                    _expirar, application, confirmation_id, now=deadline + timedelta(seconds=1), capturado=expiration_started
                )
                assert expiration_started.wait(timeout=10)
            finally:
                continuar_respuesta.set()
            response = response.result(timeout=30)
            expired = expiration.result(timeout=30)

        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            invitation = database.session.get(BalanceConfirmationInvitation, invitation_id)
            assert response.status_code == 200
            assert expired is False
            assert confirmation.status == "confirmed"
            assert confirmation.response_type == "confirmed"
            assert confirmation.responded_at is not None
            assert invitation.status == "responded"


def test_postgresql_expiracion_gana_y_ruta_publica_rechaza_respuesta(monkeypatch):
    """La ruta pública no responde una solicitud cuya expiración está en curso."""
    with _postgresql_app(_postgresql_uri()) as application:
        confirmation_id, token, invitation_id = _confirmacion(application, expira_en=timedelta(hours=1))
        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            assert confirmation is not None and confirmation.expires_at is not None
            deadline = confirmation.expires_at
        expiration_updated = Event()
        continue_expiration = Event()
        original_log = balance_confirmation_bp.log_balance_confirmation_event

        def log_then_hold(confirmation, action, **kwargs):
            if action == "balance_confirmation_expired":
                expiration_updated.set()
                assert continue_expiration.wait(timeout=30), "No se liberó la expiración"
            return original_log(confirmation, action, **kwargs)

        monkeypatch.setattr(balance_confirmation_bp, "log_balance_confirmation_event", log_then_hold)
        with ThreadPoolExecutor(max_workers=2) as workers:
            expiracion = workers.submit(
                _expirar,
                application,
                confirmation_id,
                now=deadline + timedelta(seconds=1),
            )
            try:
                assert expiration_updated.wait(timeout=10), "La transición de expiración no escribió estado"
                response = workers.submit(_post_public_response, application, confirmation_id, token, invitation_id)
            finally:
                continue_expiration.set()
            response = response.result(timeout=30)
            expiro = expiracion.result(timeout=30)

        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            invitation = database.session.get(BalanceConfirmationInvitation, invitation_id)
            assert response.status_code == 302
            assert expiro is True
            assert confirmation.status == "expired"
            assert confirmation.response_type is None
            assert confirmation.responded_at is None
            assert invitation.status == "expired"
