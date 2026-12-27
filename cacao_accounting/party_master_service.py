# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Operaciones headless de configuración, contactos y direcciones de terceros."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cacao_accounting.audit_trail_service import log_create, log_update
from cacao_accounting.database import Address, Contact, Party, database
from cacao_accounting.i18n import _
from cacao_accounting.internal_control_service import current_audit_actor
from cacao_accounting.party_management import (
    authorize_party_write,
    create_party_address,
    create_party_contact,
    deactivate_party_address,
    deactivate_party_contact,
    party_audit_snapshot,
    toggle_party_customer_role,
    toggle_party_supplier_role,
    update_party_address,
    update_party_contact,
)
from cacao_accounting.party_settings import upsert_party_company_settings_rows

_ROLE_MODULES = {"supplier": "purchases", "customer": "sales"}


def _snapshot(record: Any) -> dict[str, Any]:
    """Captura las columnas persistentes de un registro para auditoría."""
    return {column.name: getattr(record, column.name) for column in record.__table__.columns}


def _party_for_role(party_id: str, role: str) -> Party:
    """Carga el tercero y exige que tenga el rol indicado."""
    if role not in _ROLE_MODULES:
        raise ValueError(_("El rol debe ser 'customer' o 'supplier'."))
    party = database.session.get(Party, party_id)
    if party is None:
        raise LookupError("Party not found")
    if role == "supplier" and not party.is_supplier:
        raise LookupError("Party not found")
    if role == "customer" and not party.is_customer:
        raise LookupError("Party not found")
    return party


def _authorize_party_edit(module: str, party: Party, *, replace_companies: bool = False) -> None:
    """Exige permiso de edición y vínculo del tercero en una compañía autorizada."""
    authorize_party_write(module, "editar", [], party=party, replace_companies=replace_companies)


def _address_values(values: Mapping[str, Any]) -> dict[str, Any]:
    """Normaliza ``is_primary`` booleano del API a la convención del formulario."""
    payload = dict(values)
    if "is_primary" in payload and isinstance(payload["is_primary"], bool):
        payload["is_primary"] = "on" if payload["is_primary"] else None
    return payload


def save_party_company_settings(
    party_id: str,
    role: str,
    values: Mapping[str, Any],
    *,
    partial: bool = False,
) -> Party:
    """Guarda la configuración por compañía de un tercero con autorización y auditoría."""
    party = _party_for_role(party_id, role)
    module = _ROLE_MODULES[role]
    from cacao_accounting.party_settings import _request_values

    submitted = _request_values(values, "company")
    authorize_party_write(module, "editar", submitted, party=party, replace_companies=not partial)
    before = party_audit_snapshot(party)
    upsert_party_company_settings_rows(party_id, role, values, partial=partial)
    database.session.flush()
    log_update(party, before=before, after=party_audit_snapshot(party))
    return party


def _party_for_module(party_id: str, module: str) -> Party:
    """Carga el tercero y valida el módulo de edición recibido."""
    if module not in {"purchases", "sales"}:
        raise ValueError(_("Seleccione una opción válida de la lista."))
    party = database.session.get(Party, party_id)
    if party is None:
        raise LookupError("Party not found")
    return party


def save_party_contact(
    party_id: str,
    module: str,
    values: Mapping[str, Any],
    *,
    link_id: str | None = None,
    company: str | None = None,
    partial: bool = False,
) -> Contact:
    """Crea o edita un contacto de tercero con autorización y auditoría."""
    party = _party_for_module(party_id, module)
    _authorize_party_edit(module, party)
    if link_id is None:
        contact = create_party_contact(party_id, values, company)
        database.session.flush()
        log_create(contact)
        return contact
    from cacao_accounting.party_management import _party_contact_link

    link = _party_contact_link(party_id, link_id)
    existing_contact = database.session.get(Contact, link.contact_id)
    before = _snapshot(existing_contact) if existing_contact is not None else None
    payload: Mapping[str, Any] = values
    if partial and existing_contact is not None:
        merged = {field: getattr(existing_contact, field) for field in ("first_name", "last_name", "email", "phone", "mobile")}
        merged["role"] = link.role
        merged.update(values)
        payload = merged
    updated = update_party_contact(party_id, link_id, payload, company)
    database.session.flush()
    if before is not None:
        log_update(updated, before=before, after=_snapshot(updated))
    return updated


def deactivate_party_contact_authorized(party_id: str, link_id: str, module: str) -> None:
    """Desactiva un contacto de tercero con autorización y auditoría."""
    party = _party_for_module(party_id, module)
    _authorize_party_edit(module, party)
    from cacao_accounting.party_management import _party_contact_link

    link = _party_contact_link(party_id, link_id)
    contact = database.session.get(Contact, link.contact_id)
    before = _snapshot(contact) if contact is not None else None
    deactivate_party_contact(party_id, link_id)
    database.session.flush()
    if contact is not None and before is not None:
        log_update(contact, before=before, after=_snapshot(contact))


def save_party_address(
    party_id: str,
    module: str,
    values: Mapping[str, Any],
    *,
    link_id: str | None = None,
    partial: bool = False,
) -> Address:
    """Crea o edita una dirección de tercero con autorización y auditoría."""
    party = _party_for_module(party_id, module)
    _authorize_party_edit(module, party)
    normalized = _address_values(values)
    if link_id is None:
        address = create_party_address(party_id, normalized)
        database.session.flush()
        log_create(address)
        return address
    from cacao_accounting.party_management import _party_address_link

    link = _party_address_link(party_id, link_id)
    existing_address = database.session.get(Address, link.address_id)
    before = _snapshot(existing_address) if existing_address is not None else None
    payload: Mapping[str, Any] = normalized
    if partial and existing_address is not None:
        merged = {
            field: getattr(existing_address, field)
            for field in ("address_line1", "address_line2", "city", "state", "country", "postal_code")
        }
        merged["address_type"] = link.address_type
        merged["is_primary"] = "on" if link.is_primary else None
        merged.update(normalized)
        payload = merged
    updated = update_party_address(party_id, link_id, payload)
    database.session.flush()
    if before is not None:
        log_update(updated, before=before, after=_snapshot(updated))
    return updated


def deactivate_party_address_authorized(party_id: str, link_id: str, module: str) -> None:
    """Desactiva una dirección de tercero con autorización y auditoría."""
    party = _party_for_module(party_id, module)
    _authorize_party_edit(module, party)
    from cacao_accounting.party_management import _party_address_link

    link = _party_address_link(party_id, link_id)
    address = database.session.get(Address, link.address_id)
    before = _snapshot(address) if address is not None else None
    deactivate_party_address(party_id, link_id)
    database.session.flush()
    if address is not None and before is not None:
        log_update(address, before=before, after=_snapshot(address))


def toggle_party_role(party_id: str, role: str, enable: bool, module: str) -> Party:
    """Habilita o deshabilita un rol de tercero usando identidad y permisos reales."""
    if role not in _ROLE_MODULES:
        raise ValueError(_("El rol debe ser 'customer' o 'supplier'."))
    if _ROLE_MODULES[role] != module:
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
    party = _party_for_module(party_id, module)
    _authorize_party_edit(module, party)
    actor_id, _actor_name = current_audit_actor()
    if role == "supplier":
        return toggle_party_supplier_role(party_id, enable=enable, user_id=actor_id)
    return toggle_party_customer_role(party_id, enable=enable, user_id=actor_id)
