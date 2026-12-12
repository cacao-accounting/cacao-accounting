# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""A failed recipient keeps the last invitation credentials they received."""

from __future__ import annotations

import hashlib
from importlib import import_module
import json
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.auth import proteger_passwd
from cacao_accounting.config import configuracion
from cacao_accounting.contabilidad.balance_confirmation import compute_snapshot_hash
from cacao_accounting.database import (
    AuditTrail,
    BalanceConfirmation,
    BalanceConfirmationInvitation,
    Currency,
    Entity,
    Modules,
    Party,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.messaging.email import EmailError

CONTRASENA = "Confirmacion-Admin-2026!"
CODIGO_PREVIO = "123456"


def _crear_app(confirmation_status: str, resend: bool):
    """Build a cloud confirmation with a viable previous credential per invite."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False},
            },
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
            "PUBLIC_BASE_URL": "https://erp.example.test",
        }
    )
    previous_sent_at = datetime(2026, 11, 1, tzinfo=timezone.utc) if resend else None
    previous_status = "viewed" if resend else "pending"
    with application.app_context():
        database.create_all()
        party = Party(code="CLI-1", name="Cliente", is_customer=True)
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="accounting", default=False, enabled=True),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                User(
                    id="admin",
                    user="admin",
                    name="Administrador",
                    password=proteger_passwd(CONTRASENA),
                    active=True,
                    classification="admin",
                ),
                party,
            ]
        )
        database.session.flush()
        # #1828: en Cloud la clasificación admin no concede compañías por sí sola.
        database.session.add(UserCompanyAccess(user_id="admin", company_code="cacao"))
        confirmation = BalanceConfirmation(
            company="cacao",
            document_no="CONF-1",
            party_type="customer",
            party_id=party.id,
            cutoff_date=date(2026, 10, 31),
            status=confirmation_status,
            expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            snapshot_json='{"company_name":"Cacao SA","party_name":"Cliente","items":[],"totals":{}}',
        )
        database.session.add(confirmation)
        database.session.flush()

        old_tokens = {}
        invitation_ids = {}
        for recipient in ("ok@example.test", "failed@example.test"):
            old_token = f"previous-token-{recipient.split('@')[0]}"
            old_tokens[recipient] = old_token
            invitation = BalanceConfirmationInvitation(
                balance_confirmation_id=confirmation.id,
                email=recipient,
                token_hash=hashlib.sha256(old_token.encode("utf-8")).hexdigest(),
                verification_code_hash=hashlib.sha256(CODIGO_PREVIO.encode("ascii")).hexdigest(),
                status=previous_status,
                sent_at=previous_sent_at,
                failed_attempts=3 if resend else 0,
                expires_at=confirmation.expires_at,
            )
            database.session.add(invitation)
            database.session.flush()
            invitation_ids[recipient] = invitation.id
        database.session.commit()
        confirmation_id = confirmation.id

    return application, confirmation_id, invitation_ids, old_tokens, previous_status, previous_sent_at


@pytest.mark.parametrize(
    ("confirmation_status", "resend"),
    [("draft", False), ("sent", True)],
)
def test_sin_origen_confiable_no_envia_ni_cambia_credenciales(confirmation_status, resend, monkeypatch):
    """La configuración insegura rechaza ambos envíos sin cambiar invitaciones."""
    application, confirmation_id, invitation_ids, old_tokens, previous_status, _ = _crear_app(confirmation_status, resend)
    application.config["PUBLIC_BASE_URL"] = ""
    application.config["TRUSTED_HOSTS"] = None
    sent = []
    route_module = import_module("cacao_accounting.contabilidad.balance_confirmation_bp")
    monkeypatch.setattr(route_module, "send_email", lambda **kwargs: sent.append(kwargs))
    client = application.test_client()
    try:
        client.post("/login", data={"usuario": "admin", "acceso": CONTRASENA})
        action = "resend" if resend else "send"
        response = client.post(f"/accounting/balance-confirmations/{confirmation_id}/{action}")
        assert response.status_code == 302
        assert not sent
        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            assert confirmation.status == confirmation_status
            for recipient, invitation_id in invitation_ids.items():
                invitation = database.session.get(BalanceConfirmationInvitation, invitation_id)
                assert invitation.status == previous_status
                assert invitation.token_hash == hashlib.sha256(old_tokens[recipient].encode("utf-8")).hexdigest()
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


@pytest.mark.parametrize(
    ("confirmation_status", "resend"),
    [("draft", False), ("sent", True)],
)
def test_falla_individual_conserva_credenciales_previas(confirmation_status, resend, monkeypatch):
    """Mixed delivery rotates credentials only for recipients whose mail was accepted."""
    application, confirmation_id, invitation_ids, old_tokens, previous_status, previous_sent_at = _crear_app(
        confirmation_status, resend
    )
    sent_bodies = {}
    try:

        def deliver(*, to_email, **kwargs):
            if to_email == "failed@example.test":
                raise EmailError("SMTP unavailable")
            sent_bodies[to_email] = kwargs["body"]

        route_module = import_module("cacao_accounting.contabilidad.balance_confirmation_bp")
        monkeypatch.setattr(route_module, "send_email", deliver)
        client = application.test_client()
        login = client.post(
            "/login",
            data={"usuario": "admin", "acceso": CONTRASENA},
            follow_redirects=True,
        )
        assert login.status_code == 200

        action = "resend" if resend else "send"
        response = client.post(f"/accounting/balance-confirmations/{confirmation_id}/{action}")
        assert response.status_code == 302
        assert set(sent_bodies) == {"ok@example.test"}

        with application.app_context():
            invitations = {
                item.email: item
                for item in database.session.execute(
                    database.select(BalanceConfirmationInvitation).where(
                        BalanceConfirmationInvitation.id.in_(list(invitation_ids.values()))
                    )
                ).scalars()
            }
            successful = invitations["ok@example.test"]
            failed = invitations["failed@example.test"]
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)

            assert confirmation is not None and confirmation.status == "sent"
            assert successful.token_hash != hashlib.sha256(old_tokens["ok@example.test"].encode()).hexdigest()
            assert successful.verification_code_hash != hashlib.sha256(CODIGO_PREVIO.encode("ascii")).hexdigest()
            assert successful.status == "pending"
            assert successful.sent_at is not None
            assert successful.failed_attempts == 0

            assert failed.token_hash == hashlib.sha256(old_tokens["failed@example.test"].encode()).hexdigest()
            assert failed.verification_code_hash == hashlib.sha256(CODIGO_PREVIO.encode("ascii")).hexdigest()
            assert failed.status == previous_status
            # El contrato #2599 entrega instantes UTC aware al leer la base.
            assert failed.sent_at == previous_sent_at
            assert failed.failed_attempts == (3 if resend else 0)

        body = sent_bodies["ok@example.test"]
        link_match = re.search(r"https?://\S+/confirm-balance/([^\s]+)", body)
        code_match = re.search(r"(?:Nuevo )?código de verificación:\s*(\d{6})", body, re.IGNORECASE)
        assert link_match is not None and code_match is not None
        new_token = urlparse(link_match.group(0)).path.rsplit("/", maxsplit=1)[-1]
        with application.app_context():
            successful = database.session.get(BalanceConfirmationInvitation, invitation_ids["ok@example.test"])
            assert successful is not None
            assert hashlib.sha256(new_token.encode("utf-8")).hexdigest() == successful.token_hash
            assert hashlib.sha256(code_match.group(1).encode("ascii")).hexdigest() == successful.verification_code_hash

        assert client.get(f"/confirm-balance/{old_tokens['failed@example.test']}").status_code == 200
        assert client.get(f"/confirm-balance/{old_tokens['ok@example.test']}").status_code == 404
        assert client.get(f"/confirm-balance/{new_token}").status_code == 200
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


@pytest.mark.parametrize(
    ("confirmation_status", "resend", "action"),
    [("draft", False, "send"), ("sent", True, "resend")],
)
def test_bloquea_envio_de_confirmacion_expirada(confirmation_status, resend, action, monkeypatch):
    """Initial sends and resends must not deliver links after their deadline."""
    application, confirmation_id, invitation_ids, old_tokens, _, _ = _crear_app(confirmation_status, resend)
    try:
        expired_at = datetime.now(timezone.utc) - timedelta(days=1)
        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            assert confirmation is not None
            confirmation.expires_at = expired_at
            database.session.commit()

        route_module = import_module("cacao_accounting.contabilidad.balance_confirmation_bp")

        def unexpected_delivery(**_kwargs):
            pytest.fail("No debe enviarse una invitación expirada")

        monkeypatch.setattr(route_module, "send_email", unexpected_delivery)
        client = application.test_client()
        login = client.post(
            "/login",
            data={"usuario": "admin", "acceso": CONTRASENA},
            follow_redirects=True,
        )
        assert login.status_code == 200
        response = client.post(f"/accounting/balance-confirmations/{confirmation_id}/{action}")
        assert response.status_code == 302

        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            invitations = (
                database.session.execute(
                    database.select(BalanceConfirmationInvitation).where(
                        BalanceConfirmationInvitation.id.in_(list(invitation_ids.values()))
                    )
                )
                .scalars()
                .all()
            )
            assert confirmation is not None and confirmation.status == "expired"
            assert all(invitation.status == "expired" for invitation in invitations)
            assert {invitation.token_hash for invitation in invitations} == {
                hashlib.sha256(token.encode("utf-8")).hexdigest() for token in old_tokens.values()
            }
            expiry_events = (
                database.session.execute(
                    database.select(AuditTrail).where(
                        AuditTrail.document_type == "balance_confirmation",
                        AuditTrail.document_id == confirmation_id,
                        AuditTrail.action == "balance_confirmation_expired",
                    )
                )
                .scalars()
                .all()
            )
            assert len(expiry_events) == 1

        token = next(iter(old_tokens.values()))
        assert client.get(f"/confirm-balance/{token}").status_code == 200
        with application.app_context():
            expiry_events = (
                database.session.execute(
                    database.select(AuditTrail).where(
                        AuditTrail.document_type == "balance_confirmation",
                        AuditTrail.document_id == confirmation_id,
                        AuditTrail.action == "balance_confirmation_expired",
                    )
                )
                .scalars()
                .all()
            )
            assert len(expiry_events) == 1
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


@pytest.mark.parametrize("terminal_status", ["confirmed", "disputed", "cancelled"])
def test_expiracion_no_reemplaza_respuesta_terminal(terminal_status):
    """A later GET preserves the response recorded before the deadline elapsed."""
    application, confirmation_id, invitation_ids, old_tokens, _, _ = _crear_app("sent", resend=True)
    token = next(iter(old_tokens.values()))
    try:
        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            assert confirmation is not None
            confirmation.status = terminal_status
            confirmation.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
            confirmation.responded_at = datetime.now(timezone.utc) - timedelta(days=2)
            confirmation.response_type = terminal_status if terminal_status != "cancelled" else None
            confirmation.respondent_first_name = "Ana"
            confirmation.respondent_last_name = "Pérez"
            confirmation.respondent_email = "cliente@example.test"
            for invitation_id in invitation_ids.values():
                invitation = database.session.get(BalanceConfirmationInvitation, invitation_id)
                assert invitation is not None
                invitation.status = "cancelled" if terminal_status == "cancelled" else "responded"
            database.session.commit()

        response = application.test_client().get(f"/confirm-balance/{token}")
        assert response.status_code == 200

        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            assert confirmation is not None
            assert confirmation.status == terminal_status
            expected_response = terminal_status if terminal_status != "cancelled" else None
            assert confirmation.response_type == expected_response
            expiry_events = (
                database.session.execute(
                    database.select(AuditTrail).where(
                        AuditTrail.document_type == "balance_confirmation",
                        AuditTrail.document_id == confirmation_id,
                        AuditTrail.action == "balance_confirmation_expired",
                    )
                )
                .scalars()
                .all()
            )
            assert expiry_events == []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_reenvio_no_envia_si_la_confirmacion_cambia_antes_del_reclamo(monkeypatch):
    """El endpoint respeta la transición terminal ganadora antes de enviar."""
    application, confirmation_id, _invitation_ids, _old_tokens, _status, _sent_at = _crear_app("sent", True)
    try:
        route_module = import_module("cacao_accounting.contabilidad.balance_confirmation_bp")
        original_claim = route_module._claim_confirmation_delivery

        def transition_then_claim(confirmation, allowed_statuses):
            database.session.execute(
                database.update(BalanceConfirmation)
                .where(BalanceConfirmation.id == confirmation_id)
                .values(
                    status="confirmed",
                    response_type="confirmed",
                    responded_at=datetime.now(timezone.utc),
                )
            )
            database.session.commit()
            return original_claim(confirmation, allowed_statuses)

        def unexpected_delivery(**_kwargs):
            pytest.fail("No debe enviarse un correo después de una respuesta concurrente")

        monkeypatch.setattr(route_module, "_claim_confirmation_delivery", transition_then_claim)
        monkeypatch.setattr(route_module, "send_email", unexpected_delivery)
        client = application.test_client()
        login = client.post(
            "/login",
            data={"usuario": "admin", "acceso": CONTRASENA},
            follow_redirects=True,
        )
        assert login.status_code == 200
        response = client.post(f"/accounting/balance-confirmations/{confirmation_id}/resend")
        assert response.status_code == 302

        with application.app_context():
            confirmation = database.session.get(BalanceConfirmation, confirmation_id)
            assert confirmation is not None
            assert confirmation.status == "confirmed"
            assert confirmation.response_type == "confirmed"
            assert confirmation.responded_at is not None
            invitation = (
                database.session.execute(
                    database.select(BalanceConfirmationInvitation).where(
                        BalanceConfirmationInvitation.balance_confirmation_id == confirmation_id
                    )
                )
                .scalars()
                .all()
            )
            assert {item.failed_attempts for item in invitation} == {3}
            assert {item.status for item in invitation} == {"viewed"}
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


@pytest.fixture
def verified_snapshot_detail():
    """Prepare a real admin detail route with a balanced, valid snapshot digest."""
    application, confirmation_id, _invitation_ids, _tokens, _status, _sent_at = _crear_app("draft", False)
    snapshot = {
        "company_id": "cacao",
        "company_name": "Cacao SA",
        "party_id": "customer-id",
        "party_name": "Cliente",
        "party_type": "customer",
        "cutoff_date": "2026-10-31",
        "items": [
            {
                "document_type": "sales_invoice",
                "document_no": "ORIGINAL-SNAPSHOT-INVOICE",
                "document_date": "2026-10-01",
                "due_date": "2026-10-31",
                "currency": "NIO",
                "original_amount": "125.00",
                "outstanding_amount": "125.00",
            }
        ],
        "totals": {"NIO": "125.00"},
        "emails": ["client@example.test"],
    }
    snapshot_json = json.dumps(snapshot, ensure_ascii=False)
    snapshot_hash = compute_snapshot_hash(snapshot)
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, confirmation_id)
        assert confirmation is not None
        confirmation.snapshot_json = snapshot_json
        confirmation.snapshot_hash = snapshot_hash
        database.session.commit()

    client = application.test_client()
    login = client.post("/login", data={"usuario": "admin", "acceso": CONTRASENA}, follow_redirects=True)
    assert login.status_code == 200
    yield application, confirmation_id, client, snapshot_json, snapshot_hash
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def test_balance_confirmation_detail_renders_only_a_verified_snapshot(verified_snapshot_detail, caplog):
    """A draft displays its stored hash and contents only after validation succeeds."""
    application, confirmation_id, client, _snapshot_json, snapshot_hash = verified_snapshot_detail

    with caplog.at_level("WARNING"):
        response = client.get(f"/accounting/balance-confirmations/{confirmation_id}")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Snapshot integrity verified." in body or "Integridad del snapshot verificada." in body
    assert "ORIGINAL-SNAPSHOT-INVOICE" in body
    assert snapshot_hash in body
    assert "Balance confirmation snapshot rejected" not in caplog.text
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, confirmation_id)
        assert confirmation is not None and confirmation.snapshot_hash == snapshot_hash


def test_balance_confirmation_detail_hides_json_with_a_mismatched_hash(verified_snapshot_detail, caplog):
    """Tampered but valid JSON is not rendered as trusted accounting evidence."""
    application, confirmation_id, client, _snapshot_json, snapshot_hash = verified_snapshot_detail
    tampered_json = json.dumps(
        {"items": [{"document_no": "TAMPERED-SNAPSHOT-SECRET"}], "totals": {"NIO": "999999.00"}},
        ensure_ascii=False,
    )
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, confirmation_id)
        assert confirmation is not None
        confirmation.snapshot_json = tampered_json
        database.session.commit()

    with caplog.at_level("WARNING"):
        response = client.get(f"/accounting/balance-confirmations/{confirmation_id}")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "TAMPERED-SNAPSHOT-SECRET" not in body
    assert "999999.00" not in body
    assert "No se pudo verificar la integridad" in body
    assert "Balance confirmation snapshot rejected" in caplog.text
    assert confirmation_id in caplog.text
    assert "TAMPERED-SNAPSHOT-SECRET" not in caplog.text
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, confirmation_id)
        assert confirmation is not None
        assert confirmation.snapshot_json == tampered_json
        assert confirmation.snapshot_hash == snapshot_hash


def test_balance_confirmation_detail_hides_malformed_snapshot_without_http_500(verified_snapshot_detail, caplog):
    """Malformed stored JSON is logged and hidden without crashing or changing evidence."""
    application, confirmation_id, client, _snapshot_json, snapshot_hash = verified_snapshot_detail
    malformed_json = '{"items": ['
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, confirmation_id)
        assert confirmation is not None
        confirmation.snapshot_json = malformed_json
        database.session.commit()

    with caplog.at_level("WARNING"):
        response = client.get(f"/accounting/balance-confirmations/{confirmation_id}")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "No se pudo verificar la integridad" in body
    assert "El snapshot no contiene partidas abiertas." not in body
    assert "Balance confirmation snapshot rejected" in caplog.text
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, confirmation_id)
        assert confirmation is not None
        assert confirmation.snapshot_json == malformed_json
        assert confirmation.snapshot_hash == snapshot_hash


def test_balance_confirmation_detail_rejects_non_object_snapshot_with_matching_hash(verified_snapshot_detail, caplog):
    """A valid JSON digest still fails closed when the snapshot root is not an object."""
    application, confirmation_id, client, _snapshot_json, _snapshot_hash = verified_snapshot_detail
    invalid_snapshot = ["not a balance snapshot"]
    snapshot_json = json.dumps(invalid_snapshot)
    snapshot_hash = hashlib.sha256(json.dumps(invalid_snapshot, sort_keys=True).encode("utf-8")).hexdigest()
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, confirmation_id)
        assert confirmation is not None
        confirmation.snapshot_json = snapshot_json
        confirmation.snapshot_hash = snapshot_hash
        database.session.commit()

    with caplog.at_level("WARNING"):
        response = client.get(f"/accounting/balance-confirmations/{confirmation_id}")

    assert response.status_code == 200
    assert "No se pudo verificar la integridad" in response.get_data(as_text=True)
    assert "Balance confirmation snapshot rejected" in caplog.text
    with application.app_context():
        confirmation = database.session.get(BalanceConfirmation, confirmation_id)
        assert confirmation is not None
        assert confirmation.snapshot_json == snapshot_json
        assert confirmation.snapshot_hash == snapshot_hash
