# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Configuración de terceros con entradas independientes del formulario web."""

import json
from uuid import uuid4

import pytest
from werkzeug.datastructures import MultiDict

from cacao_accounting.compras.services import create_supplier, update_supplier
from cacao_accounting.database import AuditTrail, CompanyParty, Party, User, database
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.ventas.services import create_customer, update_customer


@pytest.fixture(autouse=True)
def authenticated_actor(app, monkeypatch):
    """Provee un usuario autorizado también fuera de una petición web."""
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    with app.app_context():
        user = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(str(user.id), user.name):
            yield


@pytest.mark.parametrize("input_type", [dict, MultiDict])
def test_supplier_company_settings_are_persisted_from_both_inputs(app, input_type):
    """La misma configuración crea el vínculo por servicio o por formulario."""
    name = f"Proveedor {uuid4().hex}"
    values = input_type({"name": name, "company": ["cacao"], "company_is_active": ["1"], "is_active": "on"})
    with app.app_context():
        supplier = create_supplier(values, selected_company="cacao")
        database.session.commit()
        link = database.session.execute(
            database.select(CompanyParty).filter_by(party_id=supplier.id, company="cacao")
        ).scalar_one()
        assert link.is_active is True


def test_duplicate_company_in_mapping_rolls_back_supplier(app):
    """Una configuración inválida no deja el tercero ni vínculos persistidos."""
    name = f"Proveedor {uuid4().hex}"
    with app.app_context():
        with pytest.raises(ValueError):
            create_supplier({"name": name, "company": ["cacao", "cacao"]}, selected_company="cacao")
        database.session.rollback()
        assert database.session.execute(database.select(Party).filter_by(name=name)).scalar_one_or_none() is None


@pytest.mark.parametrize(("create", "update"), [(create_supplier, update_supplier), (create_customer, update_customer)])
def test_partial_party_update_preserves_omitted_values_and_company(app, create, update):
    """Una edición parcial conserva perfil y vínculos; los vacíos son explícitos."""
    name = f"Tercero {uuid4().hex}"
    with app.app_context():
        party = create(
            {
                "name": name,
                "company": "cacao",
                "is_active": "on",
                "fiscal_name": "Nombre fiscal",
                "primary_phone": "12345",
                "legal_constitution_date": "2020-02-03",
            },
            selected_company="cacao",
        )
        database.session.commit()
        party_id = party.id
        update(party, {"name": "Nombre actualizado", "primary_phone": ""}, partial=True)
        database.session.commit()
        database.session.expire_all()
        saved = database.session.get(Party, party_id)
        assert saved.name == "Nombre actualizado"
        assert saved.fiscal_name == "Nombre fiscal"
        assert saved.primary_phone is None
        assert saved.legal_constitution_date.isoformat() == "2020-02-03"
        assert saved.is_active is True
        assert (
            database.session.execute(database.select(CompanyParty).filter_by(party_id=party_id, company="cacao"))
            .scalar_one()
            .is_active
            is True
        )

        update(saved, {"is_active": False}, partial=True)
        database.session.commit()
        assert database.session.get(Party, party_id).is_active is False


@pytest.mark.parametrize("create", [create_supplier, create_customer])
def test_anonymous_actor_cannot_create_party(app, create):
    """Un consumidor sin identidad no puede crear ni dejar filas parciales."""
    name = f"Anónimo {uuid4().hex}"
    with app.app_context(), audit_actor(None, "sin identidad"):
        with pytest.raises(PermissionError):
            create({"name": name, "company": "cacao"}, selected_company="cacao")
        assert database.session.execute(database.select(Party).filter_by(name=name)).scalar_one_or_none() is None


@pytest.mark.parametrize(("create", "update"), [(create_supplier, update_supplier), (create_customer, update_customer)])
def test_party_create_and_update_record_authenticated_actor(app, create, update):
    """Alta y edición dejan evidencia de auditoría asociada al usuario real."""
    with app.app_context():
        user = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        party = create({"name": f"Tercero {uuid4().hex}", "company": "cacao"}, selected_company="cacao")
        database.session.commit()
        update(party, {"name": "Nombre nuevo"}, partial=True)
        database.session.commit()
        events = (
            database.session.execute(
                database.select(AuditTrail)
                .filter_by(document_type="party", document_id=party.id)
                .order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        assert [event.action for event in events] == ["created", "updated"]
        assert all(event.actor_user_id == user.id for event in events)
        assert '"name"' in events[1].changes_json
        assert json.loads(events[0].after_json)["company_settings"][0]["company"] == "cacao"


@pytest.mark.parametrize("create", [create_supplier, create_customer])
def test_user_without_permission_or_company_cannot_create_party(app, create):
    """Permisos y compañías se calculan desde el usuario persistido."""
    with app.app_context():
        denied = database.session.execute(database.select(User).filter_by(user="no_access")).scalar_one()
        with audit_actor(str(denied.id), denied.name):
            with pytest.raises(PermissionError):
                create({"name": "No autorizado", "company": "cacao"}, selected_company="cacao")
        with pytest.raises(PermissionError):
            create({"name": "Otra compañía", "company": "alpha"}, selected_company="alpha")
        assert (
            database.session.execute(database.select(Party).where(Party.name.in_(["No autorizado", "Otra compañía"]))).first()
            is None
        )


@pytest.mark.parametrize(("create", "update"), [(create_supplier, update_supplier), (create_customer, update_customer)])
def test_anonymous_actor_cannot_update_party(app, create, update):
    """Una edición sin usuario deja intactos el tercero y su historial."""
    with app.app_context():
        name = f"Tercero {uuid4().hex}"
        party = create({"name": name, "company": "cacao"}, selected_company="cacao")
        database.session.commit()
        with audit_actor(None, "sin identidad"):
            with pytest.raises(PermissionError):
                update(party, {"name": "Cambio no autorizado"}, partial=True)
        assert party.name == name
        actions = (
            database.session.execute(database.select(AuditTrail.action).filter_by(document_type="party", document_id=party.id))
            .scalars()
            .all()
        )
        assert actions == ["created"]


@pytest.mark.parametrize("create", [create_supplier, create_customer])
def test_party_and_audit_are_rolled_back_together(app, create):
    """Una transacción fallida no conserva ni el maestro ni su auditoría."""
    with app.app_context():
        party = create({"name": f"Tercero {uuid4().hex}", "company": "cacao"}, selected_company="cacao")
        party_id = party.id
        database.session.flush()
        database.session.rollback()
        assert database.session.get(Party, party_id) is None
        assert database.session.execute(database.select(AuditTrail).filter_by(document_id=party_id)).first() is None


@pytest.mark.parametrize(
    ("url", "role", "create"),
    [("/buying/supplier/new", "is_supplier", create_supplier), ("/sales/customer/new", "is_customer", create_customer)],
)
def test_web_and_internal_create_match(app, authenticated_client, url, role, create):
    """La misma entrada web y Python produce perfil, vínculo y auditoría equivalentes."""
    suffix = uuid4().hex
    web_name, internal_name = f"Web {suffix}", f"Servicio {suffix}"
    values = {"company": "cacao", "is_active": "on", "fiscal_name": "Fiscal", "primary_phone": "12345"}
    response = authenticated_client("admin").post(url, data={**values, "name": web_name})
    assert response.status_code == 302
    with app.app_context():
        web_party = database.session.execute(database.select(Party).filter_by(name=web_name)).scalar_one()
        internal_party = create({**values, "name": internal_name}, selected_company="cacao")
        database.session.commit()
        for party in (web_party, internal_party):
            assert getattr(party, role) is True
            assert (party.fiscal_name, party.primary_phone, party.is_active) == ("Fiscal", "12345", True)
            link = database.session.execute(
                database.select(CompanyParty).filter_by(party_id=party.id, company="cacao")
            ).scalar_one()
            assert link.is_active is True
            event = database.session.execute(
                database.select(AuditTrail).filter_by(document_type="party", document_id=party.id, action="created")
            ).scalar_one()
            assert event.actor_user_id is not None


def test_partial_supplier_company_update_preserves_omitted_preferences(app):
    """Editar una preferencia no reinicia las demás ni el estado de compañía."""
    with app.app_context():
        supplier = create_supplier(
            {
                "name": f"Proveedor {uuid4().hex}",
                "company": "cacao",
                "company_is_active": "1",
                "allow_purchase_invoice_without_order": "1",
                "allow_purchase_invoice_without_receipt": "1",
            },
            selected_company="cacao",
        )
        database.session.commit()
        update_supplier(supplier, {"company": "cacao", "allow_purchase_invoice_without_order": "0"}, partial=True)
        database.session.commit()
        link = database.session.execute(
            database.select(CompanyParty).filter_by(party_id=supplier.id, company="cacao")
        ).scalar_one()
        assert link.is_active is True
        assert link.allow_purchase_invoice_without_order is False
        assert link.allow_purchase_invoice_without_receipt is True
