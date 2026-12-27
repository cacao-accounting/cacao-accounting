# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Configuración, contactos, direcciones y roles de terceros sin HTTP (#2841)."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    Address,
    AuditTrail,
    CompanyParty,
    Contact,
    Party,
    PartyAddress,
    PartyContact,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.party_master_service import (
    deactivate_party_address_authorized,
    deactivate_party_contact_authorized,
    save_party_address,
    save_party_company_settings,
    save_party_contact,
    toggle_party_role,
)


def _actor_context():
    """Asegura acceso de compañía al administrador y devuelve el contexto de actor."""
    admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    if (
        database.session.execute(database.select(UserCompanyAccess).filter_by(user_id=admin.id, company_code="cacao")).first()
        is None
    ):
        database.session.add(UserCompanyAccess(user_id=admin.id, company_code="cacao"))
        database.session.commit()
    return audit_actor(str(admin.id), admin.name)


def _party(role: str) -> Party:
    """Crea un tercero con el rol indicado vinculado a la compañía cacao."""
    suffix = uuid4().hex[:8]
    party = Party(
        code=f"{role[:3].upper()}-{suffix}",
        name=f"Tercero {suffix}",
        is_supplier=role == "supplier",
        is_customer=role == "customer",
        is_active=True,
    )
    database.session.add(party)
    database.session.flush()
    database.session.add(CompanyParty(company="cacao", party_id=party.id, is_active=True))
    database.session.commit()
    return party


def test_party_company_settings_service_authorizes_partial_and_audits(app):
    """Guardar preferencias por compañía exige permisos y conserva lo omitido."""
    with app.app_context():
        party = _party("supplier")
        party_id = party.id
        values = {
            "company": ["cacao"],
            "company_is_active": ["1"],
            "allow_purchase_invoice_without_order": ["1"],
            "allow_purchase_invoice_without_receipt": ["1"],
        }
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            save_party_company_settings(party_id, "supplier", values)
        denied = database.session.execute(database.select(User).filter_by(user="no_access")).scalar_one()
        with audit_actor(str(denied.id), denied.name), pytest.raises(PermissionError):
            save_party_company_settings(party_id, "supplier", values)
        with _actor_context():
            save_party_company_settings(party_id, "supplier", values)
            database.session.commit()
            save_party_company_settings(
                party_id,
                "supplier",
                {"company": ["cacao"], "allow_purchase_invoice_without_order": ["0"]},
                partial=True,
            )
            database.session.commit()
        link = database.session.execute(database.select(CompanyParty).filter_by(party_id=party_id)).scalar_one()
        assert link.is_active is True
        assert link.allow_purchase_invoice_without_order is False
        assert link.allow_purchase_invoice_without_receipt is True
        events = (
            database.session.execute(
                database.select(AuditTrail)
                .filter_by(document_type="party", document_id=party_id)
                .order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        assert [event.action for event in events] == ["updated", "updated"]
        assert events[0].actor_user_id is not None
        assert "company_settings" in json.loads(events[0].after_json)


def test_party_settings_rejects_cross_company_scope(app):
    """Un actor de otra compañía no puede alterar la configuración del tercero."""
    with app.app_context():
        party = _party("customer")
        denied = database.session.execute(database.select(User).filter_by(user="no_access")).scalar_one()
        with audit_actor(str(denied.id), denied.name):
            with pytest.raises(PermissionError):
                save_party_company_settings(
                    party.id,
                    "customer",
                    {"company": ["cacao"], "company_is_active": ["1"]},
                )
        assert (
            database.session.execute(
                database.select(AuditTrail).filter_by(document_type="party", document_id=party.id)
            ).first()
            is None
        )


def test_party_contacts_and_addresses_service_crud_and_audit(app):
    """Contactos y direcciones se crean, editan y desactivan sin HTTP con auditoría."""
    with app.app_context():
        party = _party("supplier")
        party_id = party.id
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            save_party_contact(party_id, "purchases", {"first_name": "Sin actor"}, company="cacao")
        with _actor_context():
            contact = save_party_contact(
                party_id,
                "purchases",
                {"first_name": "Ana", "last_name": "Pérez", "email": "ana@example.com", "role": "compras"},
                company="cacao",
            )
            database.session.commit()
            contact_id = contact.id
            contact_link = database.session.execute(
                database.select(PartyContact.id).filter_by(party_id=party_id, contact_id=contact_id)
            ).scalar_one()
            save_party_contact(
                party_id,
                "purchases",
                {"first_name": "Ana María", "email": "ana@example.com"},
                link_id=contact_link,
                company="cacao",
            )
            database.session.commit()
            address = save_party_address(
                party_id,
                "purchases",
                {"address_line1": "Calle 1", "city": "Managua", "country": "NI", "is_primary": "on"},
            )
            database.session.commit()
            address_id = address.id
            address_link_id = database.session.execute(
                database.select(PartyAddress.id).filter_by(party_id=party_id, address_id=address_id)
            ).scalar_one()
            save_party_address(
                party_id,
                "purchases",
                {"address_line1": "Calle 2", "city": "León", "is_primary": "on"},
                link_id=address_link_id,
            )
            database.session.commit()
            save_party_contact(
                party_id,
                "purchases",
                {"phone": "555-0100"},
                link_id=contact_link,
                company="cacao",
                partial=True,
            )
            save_party_address(
                party_id,
                "purchases",
                {"city": "Granada"},
                link_id=address_link_id,
                partial=True,
            )
            database.session.commit()
            deactivate_party_contact_authorized(party_id, contact_link, "purchases")
            deactivate_party_address_authorized(party_id, address_link_id, "purchases")
            database.session.commit()
        saved_contact = database.session.get(Contact, contact_id)
        saved_address = database.session.get(Address, address_id)
        assert saved_contact is not None and saved_contact.first_name == "Ana María"
        assert saved_contact.phone == "555-0100"
        assert saved_address is not None and saved_address.address_line1 == "Calle 2"
        assert saved_address.city == "Granada"
        assert database.session.execute(database.select(PartyContact).filter_by(party_id=party_id)).first() is None
        assert database.session.execute(database.select(PartyAddress).filter_by(party_id=party_id)).first() is None
        contact_events = (
            database.session.execute(
                database.select(AuditTrail).filter_by(document_id=contact_id).order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        assert [event.action for event in contact_events][0] == "created"
        assert any(event.action == "updated" for event in contact_events)
        assert all(event.actor_user_id is not None for event in contact_events)


def test_party_role_toggle_service_requires_permission_and_audits(app):
    """El cambio de rol desde servicio exige identidad y módulo destino."""
    with app.app_context():
        party = _party("supplier")
        party_id = party.id
        with audit_actor(None, "sin identidad"), pytest.raises(PermissionError):
            toggle_party_role(party_id, "customer", True, "sales")
        denied = database.session.execute(database.select(User).filter_by(user="no_access")).scalar_one()
        with audit_actor(str(denied.id), denied.name), pytest.raises(PermissionError):
            toggle_party_role(party_id, "customer", True, "sales")
        with _actor_context():
            with pytest.raises(PermissionError):
                toggle_party_role(party_id, "customer", True, "purchases")
            toggle_party_role(party_id, "customer", True, "sales")
            database.session.commit()
        saved = database.session.get(Party, party_id)
        assert saved is not None and saved.is_customer is True
        event = database.session.execute(
            database.select(AuditTrail).filter_by(document_type="party", document_id=party_id, action="updated")
        ).scalar_one()
        assert event.actor_user_id is not None
        assert "is_customer" in (event.changes_json or "")


def test_party_master_service_rejects_invalid_role_module_and_missing_records(app):
    """Los servicios de terceros fallan cerrado ante roles, módulos o IDs inválidos."""
    with app.app_context():
        party = _party("supplier")
        with _actor_context():
            with pytest.raises(ValueError):
                save_party_company_settings(party.id, "other", {})
            with pytest.raises(LookupError):
                save_party_company_settings("missing-party", "supplier", {})
            with pytest.raises(LookupError):
                save_party_company_settings(party.id, "customer", {})
            with pytest.raises(ValueError):
                save_party_contact(party.id, "other", {"first_name": "X"})
            with pytest.raises(LookupError):
                save_party_contact("missing-party", "purchases", {"first_name": "X"})
            with pytest.raises(ValueError):
                toggle_party_role(party.id, "other", True, "purchases")
            with pytest.raises(PermissionError):
                toggle_party_role(party.id, "customer", True, "purchases")
