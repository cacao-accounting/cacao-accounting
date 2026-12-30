# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Consentimiento MCP, elegibilidad fail-closed y autogestión de perfil (#2842).

Cubre la tabla de verdad de administrador, acceso a compañía, cuatro ojos
explícito y consentimiento; la invalidación inmediata al cambiar cada condición
en una sesión activa; el rechazo backend para perfiles ajenos y no admin; y el
rechazo de campos de canal/consentimiento inyectados por el boundary MCP.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def _set_engine_config(company: str, value: str | None) -> None:
    """Fija, actualiza o elimina la configuración general de aprobación."""
    from cacao_accounting.database import CacaoConfig, database

    key = f"approval_engine_enabled_{company}"
    row = database.session.execute(database.select(CacaoConfig).filter_by(key=key)).scalar_one_or_none()
    if value is None:
        if row is not None:
            database.session.delete(row)
    elif row is None:
        database.session.add(CacaoConfig(key=key, value=value))
    else:
        row.value = value
    database.session.commit()


def test_eligibility_condiciones_e_invalidacion_inmediata(entorno_contable_aislado, monkeypatch):
    """Todas las condiciones son necesarias y revocarlas pierde elegibilidad sin re-login."""
    from cacao_accounting import approval_policy
    from cacao_accounting.database import User, UserCompanyAccess, database

    app = entorno_contable_aislado.app
    with app.app_context():
        # El despliegue multiempresa exige UserCompanyAccess; el bypass desktop se
        # prueba aparte. Se fija el modo cloud de forma determinista.
        monkeypatch.setattr("cacao_accounting.runtime_mode.is_desktop_mode", lambda: False)
        company = "cacao"
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()

        _set_engine_config(company, "0")
        admin.active = True
        admin.classification = "admin"
        admin.mcp_autoapproval_consent = True
        database.session.commit()

        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is True

        # Consentimiento personal.
        admin.mcp_autoapproval_consent = False
        database.session.commit()
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is False
        admin.mcp_autoapproval_consent = True
        database.session.commit()
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is True

        # Cuatro ojos: activado deniega; ausente no se infiere desactivado; "0" expreso habilita.
        _set_engine_config(company, "1")
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is False
        _set_engine_config(company, None)
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is False
        _set_engine_config(company, "0")
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is True

        # Baja del usuario.
        admin.active = False
        database.session.commit()
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is False
        admin.active = True
        database.session.commit()
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is True

        # Pérdida de acceso efectivo a la compañía.
        access = database.session.execute(
            database.select(UserCompanyAccess).filter_by(user_id=admin.id, company_code=company)
        ).scalar_one_or_none()
        assert access is not None
        database.session.delete(access)
        database.session.commit()
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is False
        database.session.add(UserCompanyAccess(user_id=admin.id, company_code=company))
        database.session.commit()
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is True

        # Pérdida del rol de administrador (la clasificación es la autoridad en este entorno).
        admin.classification = "reader"
        database.session.commit()
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is False
        admin.classification = "admin"
        database.session.commit()
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is True


def test_dos_admins_preferencias_distintas_y_consentimiento_no_basta(entorno_contable_aislado, monkeypatch):
    """Dos administradores con distinto consentimiento y un no-admin con consentimiento."""
    from cacao_accounting import approval_policy
    from cacao_accounting.database import User, UserCompanyAccess, database

    app = entorno_contable_aislado.app
    with app.app_context():
        monkeypatch.setattr("cacao_accounting.runtime_mode.is_desktop_mode", lambda: False)
        company = "cacao"
        _set_engine_config(company, "0")

        admin1 = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin1.active = True
        admin1.classification = "admin"
        admin1.mcp_autoapproval_consent = True

        admin2 = User(
            user="admin2_mcp_2842",
            name="Admin Dos",
            password=b"!",
            classification="admin",
            active=True,
            company=company,
        )
        database.session.add(admin2)
        database.session.flush()
        database.session.add(UserCompanyAccess(user_id=admin2.id, company_code=company))

        reader = User(
            user="reader_mcp_2842",
            name="Lector MCP",
            password=b"!",
            classification="reader",
            active=True,
            company=company,
        )
        database.session.add(reader)
        database.session.flush()
        database.session.add(UserCompanyAccess(user_id=reader.id, company_code=company))
        # El consentimiento por sí solo nunca otorga permisos.
        reader.mcp_autoapproval_consent = True

        database.session.commit()

        assert approval_policy.mcp_autoapproval_eligibility(admin1, company) is True
        assert approval_policy.mcp_autoapproval_eligibility(admin2, company) is False

        admin2.mcp_autoapproval_consent = True
        database.session.commit()
        assert approval_policy.mcp_autoapproval_eligibility(admin2, company) is True

        assert approval_policy.mcp_autoapproval_eligibility(reader, company) is False


def test_perfil_consentimiento_http_propio_revoca_y_rechaza_ajeno(app, authenticated_client, reference_users, monkeypatch):
    """El titular admin se otorga/revoca; un id ajeno se rechaza con 403 y audita el cambio."""
    from cacao_accounting.database import AuditTrail, User, database

    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    admin_id = str(reference_users["admin"].id)
    reader_id = str(reference_users["reader"].id)

    with app.app_context():
        admin = database.session.get(User, admin_id)
        admin.active = True
        admin.classification = "admin"
        admin.mcp_autoapproval_consent = False
        database.session.commit()

    client = authenticated_client("admin")

    response = client.get("/auth/profile")
    assert response.status_code == 200
    assert "Permitir autoaprobaciones vía MCP".encode("utf-8") in response.data

    # Otorgamiento propio.
    response = client.post("/auth/profile/mcp-consent", data={"mcp_autoapproval_consent": "on"})
    assert response.status_code in (302, 303)

    with app.app_context():
        assert database.session.get(User, admin_id).mcp_autoapproval_consent is True
        evento = (
            database.session.execute(
                database.select(AuditTrail)
                .where(
                    AuditTrail.document_id == admin_id,
                    AuditTrail.comment == "mcp_consent_change",
                )
                .order_by(AuditTrail.id.desc())
            )
            .scalars()
            .first()
        )
        assert evento is not None
        assert (evento.mcp_transaction, evento.mcp_autoapprove) == (False, False)
        assert evento.actor_user_id == admin_id
        assert "mcp_autoapproval_consent" in (evento.changes_json or "")

        from cacao_accounting.setup.repository import get_setup_value

        initial_epoch = get_setup_value(f"mcp_consent_epoch_{admin_id}")

    # Revocación propia (checkbox ausente).
    response = client.post("/auth/profile/mcp-consent", data={})
    assert response.status_code in (302, 303)
    with app.app_context():
        assert database.session.get(User, admin_id).mcp_autoapproval_consent is False

        epoch = get_setup_value(f"mcp_consent_epoch_{admin_id}")
        assert epoch and epoch != initial_epoch

    # Intento de cambiar el consentimiento de otro usuario: el endpoint solo actúa
    # sobre el titular autenticado; un id ajeno manipulado se rechaza con 403.
    response = client.post(
        "/auth/profile/mcp-consent",
        data={"mcp_autoapproval_consent": "on", "user_id": reader_id},
    )
    assert response.status_code == 403
    with app.app_context():
        assert database.session.get(User, reader_id).mcp_autoapproval_consent is False


def test_perfil_consentimiento_rechaza_usuario_no_admin(app, authenticated_client, reference_users, monkeypatch):
    """Un usuario autenticado no administrador recibe 403 al gestionar el consentimiento."""
    from cacao_accounting.database import User, database

    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    reader_id = str(reference_users["reader"].id)
    with app.app_context():
        database.session.get(User, reader_id).mcp_autoapproval_consent = False
        database.session.commit()

    client_reader = authenticated_client("reader")
    response = client_reader.post("/auth/profile/mcp-consent", data={"mcp_autoapproval_consent": "on"})
    assert response.status_code == 403
    with app.app_context():
        assert database.session.get(User, reader_id).mcp_autoapproval_consent is False


def test_mcp_boundary_rechaza_campos_de_canal_y_consentimiento(app, monkeypatch):
    """El payload MCP no puede inyectar consentimiento ni banderas de canal."""
    from cacao_accounting.document_flow import mcp as mcp_flow

    with app.app_context():
        monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
        monkeypatch.setattr(
            mcp_flow,
            "current_user",
            SimpleNamespace(id="USER-1", is_authenticated=True, name="Usuario MCP"),
        )
        payload = {
            "company_id": "cacao",
            "target_document_type": "sales_quotation",
            "posting_date": "2026-12-27",
            "mcp_autoapproval_consent": True,
            "_mcp_autoapprove": True,
            "_mcp_transaction": True,
        }
        with pytest.raises(ValueError):
            mcp_flow.create_flow_draft_via_mcp(payload, idempotency_key="inject-consent-2842")


def test_elegibilidad_denegada_en_modo_desktop(entorno_contable_aislado, monkeypatch):
    """La autoaprobación MCP es de Cloud: Desktop deniega aun cumpliendo lo demás.

    Desktop opera por diseño con un único usuario: el principio de cuatro ojos
    no existe en ese modo y la integración MCP no está soportada, por lo que la
    elegibilidad deniega con independencia de la configuración persistida y del
    consentimiento otorgado (decisión del mantenedor en #2842, opción B).
    """
    from cacao_accounting import approval_policy
    from cacao_accounting.database import User, database

    app = entorno_contable_aislado.app
    with app.app_context():
        company = "cacao"
        _set_engine_config(company, "0")
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin.active = True
        admin.classification = "admin"
        admin.mcp_autoapproval_consent = True
        database.session.commit()

        # En Cloud, con cuatro ojos expresamente desactivado y consentimiento, la
        # elegibilidad es viable: el punto de comparación para el gate de Desktop.
        monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is True

        # El mismo actor y configuración, en modo Desktop, se deniega.
        monkeypatch.setitem(app.config, "MODO_ESCRITORIO", True)
        assert approval_policy.mcp_autoapproval_eligibility(admin, company) is False


def test_perfil_consentimiento_no_disponible_en_desktop(app, authenticated_client, reference_users, monkeypatch):
    """En Desktop la tarjeta no se muestra y el endpoint se deniega con 403."""
    from cacao_accounting.database import User, database

    admin_id = str(reference_users["admin"].id)
    client = authenticated_client("admin")
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", True)

    response = client.get("/auth/profile")
    assert response.status_code == 200
    assert "Permitir autoaprobaciones vía MCP".encode("utf-8") not in response.data

    response = client.post("/auth/profile/mcp-consent", data={"mcp_autoapproval_consent": "on"})
    assert response.status_code == 403
    with app.app_context():
        assert database.session.get(User, admin_id).mcp_autoapproval_consent is False


def test_boundary_mcp_deniega_en_modo_desktop(app, monkeypatch):
    """Ninguna operación MCP se ejecuta en Desktop; el gate es previo a la base."""
    from cacao_accounting.document_flow import mcp as mcp_flow

    with app.app_context():
        monkeypatch.setitem(app.config, "MODO_ESCRITORIO", True)
        with pytest.raises(ValueError, match="modo Desktop"):
            mcp_flow.request_document_approval_via_mcp(
                {"company_id": "cacao", "document_type": "sales_order", "document_id": "DESKTOP-2842"}
            )
        with pytest.raises(ValueError, match="modo Desktop"):
            mcp_flow.create_flow_draft_via_mcp({}, idempotency_key="desktop-gate-2842")
