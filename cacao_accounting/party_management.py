# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios compartidos para maestros de terceros."""

from __future__ import annotations

import sqlite3
from datetime import date
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from cacao_accounting.database import (
    Address,
    CompanyParty,
    Contact,
    Entity,
    Party,
    PartyAccount,
    PartyAddress,
    PartyContact,
    PartyGroup,
    UserCompanyAccess,
    database,
)
from cacao_accounting.party_settings import PartyCompanySettings, build_party_company_settings


from cacao_accounting.i18n import LazyText, _, _l

NATIONALITY_LABELS: dict[str, LazyText] = {"national": _l("Nacional"), "foreign": _l("Extranjero")}
PERSON_TYPE_LABELS: dict[str, LazyText] = {"natural": _l("Natural"), "juridical": _l("Jurídica")}

_PARTY_PROFILE_FIELDS = (
    "nationality_type",
    "person_type",
    "fiscal_name",
    "primary_phone",
    "primary_email",
    "website",
    "primary_address_line1",
    "primary_address_line2",
    "primary_address_city",
    "primary_address_state",
    "primary_address_country",
    "primary_address_postal_code",
    "legal_representative_name",
    "legal_representative_id",
    "legal_representative_position",
    "legal_representative_email",
    "legal_representative_phone",
    "legal_constitution_date",
    "legal_constitution_place",
    "legal_registration_number",
    "legal_notification_address",
    "legal_notes",
)


def partial_party_update_values(party: Party, values: Mapping[str, Any]) -> dict[str, Any]:
    """Completa una edición parcial con los valores actuales del tercero.

    Las filas por compañía se procesan por separado, conservando los campos
    y filas que no se incluyan en la edición parcial.
    """
    fields = ("name", "comercial_name", "tax_id", "party_group_id", *_PARTY_PROFILE_FIELDS)
    merged = {field: getattr(party, field) for field in fields}
    constitution_date = merged["legal_constitution_date"]
    if constitution_date is not None:
        merged["legal_constitution_date"] = constitution_date.isoformat()
    merged["is_active"] = "on" if party.is_active else None
    merged.update(values)
    if isinstance(merged.get("is_active"), bool):
        merged["is_active"] = "on" if merged["is_active"] else None
    return merged


def filtrar_parties_por_companias(query: Any, companies: Iterable[str], *, include_inactive: bool = False) -> Any:
    """Limita una consulta de Party a los tercero vinculados a compañías concretas.

    Los terceros son registros globales; su aislamiento comercial vive en los
    vínculos ``CompanyParty``. Una consulta sin compañías autorizadas no
    devuelve ninguna fila, evitando que un usuario con acceso vacío pueda
    enumerar tercero privados (#1525).
    """
    autorizadas = [str(company) for company in companies if str(company).strip()]
    if not autorizadas:
        return query.where(database.false())
    membership = database.select(CompanyParty.party_id).where(CompanyParty.company.in_(autorizadas))
    if not include_inactive:
        membership = membership.where(CompanyParty.is_active.is_(True))
    return query.where(Party.id.in_(membership))


def tercero_tiene_vinculo_autorizado(party_id: str, companies: Iterable[str], *, include_inactive: bool = False) -> bool:
    """Indica si un tercero tiene vínculo en alguna compañía autorizada."""
    autorizadas = [str(company) for company in companies]
    if not autorizadas:
        return False
    membership = database.select(CompanyParty.id).where(
        CompanyParty.party_id == party_id,
        CompanyParty.company.in_(autorizadas),
    )
    if not include_inactive:
        membership = membership.where(CompanyParty.is_active.is_(True))
    return database.session.execute(membership).first() is not None


def companias_autorizadas_por_accion(module: str, action: str) -> list[str]:
    """Return action-scoped company grants, requiring explicit Cloud grants."""
    from flask_login import current_user

    return companias_autorizadas_para_actor(getattr(current_user, "id", None), module, action)


def companias_autorizadas_para_actor(actor_id: str | None, module: str, action: str) -> list[str]:
    """Resuelve permisos y compañías del actor real sin depender de HTTP."""
    from cacao_accounting.auth.permisos import Permisos as _Permisos
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre as _obtener_id
    from cacao_accounting.runtime_mode import is_desktop_mode

    permisos = _Permisos(modulo=_obtener_id(module), usuario=actor_id)
    if not getattr(permisos, action, False):
        return []
    if not is_desktop_mode():
        return list(
            database.session.execute(
                database.select(UserCompanyAccess.company_code)
                .join(Entity, Entity.code == UserCompanyAccess.company_code)
                .where(UserCompanyAccess.user_id == actor_id, Entity.enabled.is_(True))
                .order_by(UserCompanyAccess.company_code)
            ).scalars()
        )
    return list(permisos.obtener_companias_autorizadas())


def authorize_party_write(
    module: str,
    action: str,
    companies: Iterable[str],
    *,
    selected_company: str | None = None,
    party: Party | None = None,
    replace_companies: bool = True,
) -> None:
    """Exige actor autenticado, permiso por acción y alcance del tercero."""
    from cacao_accounting.internal_control_service import current_audit_actor

    actor_id, _actor_name = current_audit_actor()
    allowed = set(companias_autorizadas_para_actor(actor_id, module, action)) if actor_id else set()
    if not allowed or (party is None and not selected_company):
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
    targets = {str(company).strip() for company in companies if str(company).strip()}
    if selected_company:
        targets.add(selected_company)
    if party is not None:
        if not tercero_tiene_vinculo_autorizado(party.id, allowed):
            raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
        if replace_companies:
            existing = database.session.execute(
                database.select(CompanyParty.company)
                .join(Entity, Entity.code == CompanyParty.company)
                .where(CompanyParty.party_id == party.id, CompanyParty.is_active.is_(True), Entity.enabled.is_(True))
            ).scalars()
            targets.update(existing)
    if not targets.issubset(allowed):
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))


def party_audit_snapshot(party: Party) -> dict[str, Any]:
    """Captura el tercero y su configuración por compañía para la auditoría."""
    snapshot = {column.name: getattr(party, column.name) for column in party.__table__.columns}
    for model, key in ((CompanyParty, "company_settings"), (PartyAccount, "company_accounts")):
        rows = database.session.execute(database.select(model).filter_by(party_id=party.id).order_by(model.company)).scalars()
        snapshot[key] = [{column.name: getattr(row, column.name) for column in model.__table__.columns} for row in rows]
    return snapshot


def companias_editables_de_modulo(module: str) -> list[str]:
    """Compañías donde el usuario actual puede editar en el módulo dado (#1282)."""
    return companias_autorizadas_por_accion(module, "editar")


def exigir_companias_tercero(party_id: str, module: str, submitted: Iterable[str], action: str = "editar") -> None:
    """Exige autorización para cada compañía procesada en la configuración (#1280).

    El POST procesa las compañías presentes en el formulario y elimina las
    asociaciones omitidas: ambas listas se validan antes de mutar.
    """
    from flask import abort as _abort

    presentes = [str(company).strip() for company in submitted if str(company).strip()]
    # Solo cuentan como "omitidas" las asociaciones vigentes: un vínculo
    # inactivo o de una entidad deshabilitada no debe bloquear la limpieza
    # con un 403 falso positivo (feedback QA1 #1280).
    restantes = list(
        database.session.execute(
            database.select(CompanyParty.company)
            .join(Entity, Entity.code == CompanyParty.company)
            .where(
                CompanyParty.party_id == party_id,
                CompanyParty.is_active.is_(True),
                Entity.enabled.is_(True),
            )
        ).scalars()
    )
    objetivo = list(dict.fromkeys(presentes + [company for company in restantes if company not in presentes]))
    autorizadas = set(companias_autorizadas_por_accion(module, action))
    if any(company not in autorizadas for company in objetivo):
        _abort(403)


def requiere_edicion_tercero(party_id: str, module: str) -> None:
    """Guard de mutación de contactos/direcciones/roles de un tercero (#1282).

    Exige permiso de edición del módulo y que el tercero tenga vínculo en
    alguna compañía editable (los datos son compartidos entre compañías).
    Para una transición de rol cruzado, ``module`` es el módulo cuyo rol se
    concede o retira: Compras al habilitar un proveedor y Ventas al habilitar
    un cliente.
    """
    from flask import abort as _abort

    editable = companias_editables_de_modulo(module)
    if not editable:
        _abort(403)
    if not tercero_tiene_vinculo_autorizado(party_id, editable):
        _abort(403)


@dataclass(frozen=True)
class ContactRow:
    """Contacto asociado a un tercero."""

    link_id: str
    contact: Contact
    role: str


@dataclass(frozen=True)
class AddressRow:
    """Direccion asociada a un tercero."""

    link_id: str
    address: Address
    address_type: str
    is_primary: bool


@dataclass(frozen=True)
class PartyDetailContext:
    """Datos agregados para la vista de detalle de un tercero."""

    group_label: str
    nationality_label: str
    person_type_label: str
    primary_phone: str
    primary_email: str
    website: str
    primary_address_label: str
    company_settings: list[PartyCompanySettings]
    contacts: list[ContactRow]
    addresses: list[AddressRow]


def party_group_label(group_id: str | None) -> str:
    """Devuelve el nombre de un grupo de tercero."""
    if not group_id:
        return ""
    group = database.session.get(PartyGroup, group_id)
    return group.name if group else ""


def find_party_group_by_name(name: str | None, role: str) -> PartyGroup | None:
    """Resuelve un grupo activo por nombre exacto y rol compatible (#1048)."""
    if role not in ("customer", "supplier"):
        raise ValueError(_("El rol debe ser 'customer' o 'supplier'."))
    text = (name or "").strip()
    if not text:
        return None
    return database.session.execute(
        database.select(PartyGroup).filter_by(group_type=role, name=text, is_active=True)
    ).scalar_one_or_none()


def normalize_person_type(value: str | None) -> str | None:
    """Normaliza la clasificación de tercero a natural/juridical (#1048)."""
    text = (value or "").strip().lower()
    return text or None


def _lock_party_group_for_write(group_id: str) -> None:
    """Serializa cambios/asignaciones del grupo en SQLite; PG usa FOR UPDATE."""
    if database.engine.dialect.name != "sqlite":
        return
    connection = database.session.connection()
    original_timeout = int(connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one())
    connection.exec_driver_sql("PRAGMA busy_timeout=1000")
    try:
        connection.exec_driver_sql("UPDATE party_group SET id = id WHERE id = ?", (group_id,))
    except OperationalError as exc:
        error_code = getattr(exc.orig, "sqlite_errorcode", None)
        if error_code is None or error_code & 0xFF not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise
        database.session.rollback()
        raise ValueError(_("El grupo de terceros est? siendo modificado. Intente nuevamente.")) from exc
    finally:
        connection.exec_driver_sql(f"PRAGMA busy_timeout={original_timeout}")


def locked_party_group(group_id: str) -> PartyGroup | None:
    """Carga el grupo emitiendo un SELECT FOR UPDATE que refresca el identity map.

    ``Session.get(..., with_for_update=True)`` puede devolver una instancia ya
    cargada sin emitir el bloqueo. La ruta administrativa y la asignación deben
    validar el tipo vigente bajo el mismo ancla compartida.
    """
    _lock_party_group_for_write(group_id)
    return database.session.execute(
        database.select(PartyGroup)
        .where(PartyGroup.id == group_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def validate_party_group(group_id: str | None, role: str, *, lock: bool = False) -> PartyGroup | None:
    """Valida que el grupo exista, este activo y corresponda al rol del tercero."""
    if not group_id:
        return None
    if role not in ("customer", "supplier"):
        raise ValueError(_("El rol debe ser 'customer' o 'supplier'."))
    if lock:
        group = locked_party_group(group_id)
    else:
        group = database.session.get(PartyGroup, group_id)
    if not group:
        raise ValueError(_("El tipo seleccionado no existe."))
    if group.group_type != role:
        raise ValueError(_("El tipo seleccionado no corresponde al tercero."))
    if not group.is_active:
        raise ValueError(_("El tipo seleccionado no est? activo."))
    return group


def apply_party_group(party: Party, group_id: str | None, role: str) -> None:
    """Asigna el grupo segun el rol (customer/supplier)."""
    group = validate_party_group(group_id, role, lock=True)
    party.party_group_id = group.id if group else None


def apply_party_profile(party: Party, values: Mapping[str, str | None]) -> None:
    """Asigna los campos basicos y legales de un tercero."""
    nationality_type = (values.get("nationality_type") or "").strip() or None
    person_type = (values.get("person_type") or "").strip() or None
    if nationality_type and nationality_type not in NATIONALITY_LABELS:
        raise ValueError(_("La nacionalidad seleccionada no es válida."))
    if person_type and person_type not in PERSON_TYPE_LABELS:
        raise ValueError(_("El tipo de persona seleccionado no es válido."))

    party.nationality_type = nationality_type
    party.person_type = person_type
    party.fiscal_name = _clean_text(values.get("fiscal_name"))
    party.primary_phone = _clean_text(values.get("primary_phone"))
    party.primary_email = _clean_text(values.get("primary_email"))
    party.website = _clean_text(values.get("website"))
    party.primary_address_line1 = _clean_text(values.get("primary_address_line1"))
    party.primary_address_line2 = _clean_text(values.get("primary_address_line2"))
    party.primary_address_city = _clean_text(values.get("primary_address_city"))
    party.primary_address_state = _clean_text(values.get("primary_address_state"))
    party.primary_address_country = _clean_text(values.get("primary_address_country"))
    party.primary_address_postal_code = _clean_text(values.get("primary_address_postal_code"))
    party.legal_representative_name = _clean_text(values.get("legal_representative_name"))
    party.legal_representative_id = _clean_text(values.get("legal_representative_id"))
    party.legal_representative_position = _clean_text(values.get("legal_representative_position"))
    party.legal_representative_email = _clean_text(values.get("legal_representative_email"))
    party.legal_representative_phone = _clean_text(values.get("legal_representative_phone"))
    party.legal_constitution_date = _parse_date(values.get("legal_constitution_date"))
    party.legal_constitution_place = _clean_text(values.get("legal_constitution_place"))
    party.legal_registration_number = _clean_text(values.get("legal_registration_number"))
    party.legal_notification_address = _clean_text(values.get("legal_notification_address"))
    party.legal_notes = _clean_text(values.get("legal_notes"))


def _clean_text(value: str | None) -> str | None:
    """Normaliza texto opcional eliminando espacios vacios."""
    cleaned = (value or "").strip()
    return cleaned or None


def _parse_date(value: str | None) -> date | None:
    """Convierte una fecha ISO opcional en un objeto date."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:  # pragma: no cover - validado en rutas
        raise ValueError(_("La fecha de constitución no es válida.")) from exc


def _choice_label(labels: Mapping[str, LazyText], value: str | None) -> str:
    """Resuelve un valor de lista a su etiqueta legible."""
    if not value:
        return ""
    return str(labels.get(value, ""))


def _compose_address_label(
    line1: str | None,
    line2: str | None,
    city: str | None,
    state: str | None,
    country: str | None,
    postal_code: str | None,
) -> str:
    """Concatena una direccion principal en formato compacto."""
    parts = [line1, line2, city, state, postal_code, country]
    return ", ".join([part for part in parts if part])


def build_party_detail_context(party: Party, authorized_companies: Iterable[str]) -> PartyDetailContext:
    """Construye el detalle usando solo configuraciones de compañías autorizadas."""
    company_scope = {str(company) for company in authorized_companies if str(company).strip()}
    company_query = select(CompanyParty).filter_by(party_id=party.id)
    if company_scope:
        company_query = company_query.where(CompanyParty.company.in_(company_scope))
    else:
        company_query = company_query.where(database.false())
    company_rows = database.session.execute(company_query.order_by(CompanyParty.company)).scalars().all()
    settings = [build_party_company_settings(party.id, row.company) for row in company_rows]
    return PartyDetailContext(
        group_label=party_group_label(party.party_group_id) or "",
        nationality_label=_choice_label(NATIONALITY_LABELS, party.nationality_type),
        person_type_label=_choice_label(PERSON_TYPE_LABELS, party.person_type),
        primary_phone=party.primary_phone or "",
        primary_email=party.primary_email or "",
        website=party.website or "",
        primary_address_label=_compose_address_label(
            party.primary_address_line1,
            party.primary_address_line2,
            party.primary_address_city,
            party.primary_address_state,
            party.primary_address_country,
            party.primary_address_postal_code,
        ),
        company_settings=settings,
        contacts=list_party_contacts(party.id),
        addresses=list_party_addresses(party.id),
    )


def list_party_contacts(party_id: str) -> list[ContactRow]:
    """Lista contactos activos asociados a un tercero."""
    rows = database.session.execute(
        select(PartyContact, Contact)
        .join(Contact, Contact.id == PartyContact.contact_id)
        .filter(PartyContact.party_id == party_id, Contact.is_active.is_(True))
        .order_by(Contact.first_name, Contact.last_name)
    ).all()
    return [ContactRow(link_id=link.id, contact=contact, role=link.role or "") for link, contact in rows]


def list_party_addresses(party_id: str) -> list[AddressRow]:
    """Lista direcciones activas asociadas a un tercero."""
    rows = database.session.execute(
        select(PartyAddress, Address)
        .join(Address, Address.id == PartyAddress.address_id)
        .filter(PartyAddress.party_id == party_id, Address.is_active.is_(True))
        .order_by(PartyAddress.is_primary.desc(), Address.city, Address.address_line1)
    ).all()
    return [
        AddressRow(
            link_id=link.id,
            address=address,
            address_type=link.address_type or "",
            is_primary=bool(link.is_primary),
        )
        for link, address in rows
    ]


def _validated_contact_email(raw_email: str | None) -> str | None:
    """Normaliza el correo o falla si no es válido según email-validator."""
    email = (raw_email or "").strip()
    if not email:
        return None
    try:
        return validate_email(email, check_deliverability=False).normalized
    except EmailNotValidError as exc:
        raise ValueError(_("El correo electrónico del contacto no es válido.")) from exc


def validated_party_name(values: Mapping[str, str | None]) -> str:
    """Devuelve el nombre del tercero o falla si viene vacío."""
    name = (values.get("name") or "").strip()
    if not name:
        raise ValueError(_("El nombre del tercero es obligatorio."))
    return name


def validated_party_tax_id(values: Mapping[str, str | None], *, exclude_party_id: str | None = None) -> str | None:
    """Devuelve la identificación fiscal o falla si ya pertenece a otro tercero."""
    from cacao_accounting.party_identity import find_party_by_tax_id

    tax_id = (values.get("tax_id") or "").strip()
    if not tax_id:
        return None
    if find_party_by_tax_id(tax_id, exclude_party_id=exclude_party_id) is not None:
        raise ValueError(_("Ya existe un tercero con ese identificador fiscal."))
    return tax_id


def _contact_company_for_party(party_id: str, company: str | None = None) -> str:
    """Resuelve y valida la compañía explícita de un vínculo de contacto (#1777)."""
    from cacao_accounting.company_context import get_active_company

    target = (company or get_active_company() or "").strip()
    if not target:
        raise ValueError(_("La compañía del contacto es obligatoria."))
    link = database.session.execute(
        select(CompanyParty.id).where(
            CompanyParty.party_id == party_id,
            CompanyParty.company == target,
            CompanyParty.is_active.is_(True),
        )
    ).first()
    if link is None:
        raise ValueError(_("El tercero no está habilitado para la compañía seleccionada."))
    return target


def create_party_contact(party_id: str, values: Mapping[str, str | None], company: str | None = None) -> Contact:
    """Crea un contacto y lo vincula al tercero en una compañía explícita."""
    target_company = _contact_company_for_party(party_id, company)
    contact = Contact(
        first_name=(values.get("first_name") or "").strip(),
        last_name=(values.get("last_name") or "").strip() or None,
        email=_validated_contact_email(values.get("email")),
        phone=(values.get("phone") or "").strip() or None,
        mobile=(values.get("mobile") or "").strip() or None,
        is_active=True,
    )
    if not contact.first_name:
        raise ValueError(_("El nombre del contacto es obligatorio."))
    database.session.add(contact)
    database.session.flush()
    database.session.add(
        PartyContact(
            party_id=party_id,
            contact_id=contact.id,
            company=target_company,
            role=(values.get("role") or "") or None,
        )
    )
    return contact


def _assert_contact_not_shared(link: PartyContact) -> None:
    """Impide editar un contacto compartido entre compañías (#1777)."""
    other = database.session.execute(
        select(PartyContact.id).where(
            PartyContact.contact_id == link.contact_id,
            PartyContact.id != link.id,
        )
    ).first()
    if other is not None:
        raise ValueError(_("El contacto está compartido con otra compañía; registre uno propio."))


def update_party_contact(party_id: str, link_id: str, values: Mapping[str, str | None], company: str | None = None) -> Contact:
    """Actualiza un contacto vinculado al tercero dentro de su compañía."""
    link = _party_contact_link(party_id, link_id)
    target_company = _contact_company_for_party(party_id, company)
    if link.company != target_company:
        raise ValueError(_("El contacto no pertenece a la compañía seleccionada."))
    _assert_contact_not_shared(link)
    contact = database.session.get(Contact, link.contact_id)
    if not contact:
        raise ValueError(_("Contacto no encontrado."))
    first_name = (values.get("first_name") or "").strip()
    if not first_name:
        raise ValueError(_("El nombre del contacto es obligatorio."))
    contact.first_name = first_name
    contact.last_name = (values.get("last_name") or "").strip() or None
    contact.email = _validated_contact_email(values.get("email"))
    contact.phone = (values.get("phone") or "").strip() or None
    contact.mobile = (values.get("mobile") or "").strip() or None
    link.role = (values.get("role") or "").strip() or None
    return contact


def deactivate_party_contact(party_id: str, link_id: str) -> None:
    """Desactiva el vínculo del contacto, preservando otros terceros que lo comparten."""
    link = _party_contact_link(party_id, link_id)
    contact_id = link.contact_id
    database.session.delete(link)
    database.session.flush()
    remaining = database.session.execute(
        select(PartyContact.id).where(PartyContact.contact_id == contact_id).limit(1)
    ).scalar_one_or_none()
    if remaining is None:
        contact = database.session.get(Contact, contact_id)
        if contact:
            contact.is_active = False


def create_party_address(party_id: str, values: Mapping[str, str | None]) -> Address:
    """Crea una direccion y la vincula al tercero."""
    address = Address(
        address_line1=(values.get("address_line1") or "").strip(),
        address_line2=(values.get("address_line2") or "").strip() or None,
        city=(values.get("city") or "").strip() or None,
        state=(values.get("state") or "").strip() or None,
        country=(values.get("country") or "").strip() or None,
        postal_code=(values.get("postal_code") or "").strip() or None,
        is_active=True,
    )
    if not address.address_line1:
        raise ValueError(_("La dirección es obligatoria."))
    database.session.add(address)
    database.session.flush()
    database.session.add(
        PartyAddress(
            party_id=party_id,
            address_id=address.id,
            address_type=(values.get("address_type") or "").strip() or None,
            is_primary=values.get("is_primary") is not None,
        )
    )
    return address


def update_party_address(party_id: str, link_id: str, values: Mapping[str, str | None]) -> Address:
    """Actualiza una direccion vinculada al tercero."""
    link = _party_address_link(party_id, link_id)
    address = database.session.get(Address, link.address_id)
    if not address:
        raise ValueError(_("Dirección no encontrada."))
    line1 = (values.get("address_line1") or "").strip()
    if not line1:
        raise ValueError(_("La dirección es obligatoria."))
    address.address_line1 = line1
    address.address_line2 = (values.get("address_line2") or "").strip() or None
    address.city = (values.get("city") or "").strip() or None
    address.state = (values.get("state") or "").strip() or None
    address.country = (values.get("country") or "").strip() or None
    address.postal_code = (values.get("postal_code") or "").strip() or None
    link.address_type = (values.get("address_type") or "").strip() or None
    link.is_primary = values.get("is_primary") is not None
    return address


def deactivate_party_address(party_id: str, link_id: str) -> None:
    """Desactiva el vínculo de la dirección, preservando otros terceros."""
    link = _party_address_link(party_id, link_id)
    address_id = link.address_id
    database.session.delete(link)
    database.session.flush()
    remaining = database.session.execute(
        select(PartyAddress.id).where(PartyAddress.address_id == address_id).limit(1)
    ).scalar_one_or_none()
    if remaining is None:
        address = database.session.get(Address, address_id)
        if address:
            address.is_active = False


def _party_contact_link(party_id: str, link_id: str) -> PartyContact:
    link = database.session.get(PartyContact, link_id)
    if not link or link.party_id != party_id:
        raise ValueError(_("Contacto no encontrado."))
    return link


def _party_address_link(party_id: str, link_id: str) -> PartyAddress:
    link = database.session.get(PartyAddress, link_id)
    if not link or link.party_id != party_id:
        raise ValueError(_("Dirección no encontrada."))
    return link


def generate_party_code(
    party_id: str,
    company: str | None,
    role: str,
    naming_series_id: str | None = None,
) -> str:
    """Genera un codigo unico para un tercero via naming series."""
    from cacao_accounting.document_identifiers import generate_entity_code

    return generate_entity_code(
        entity_type=role,
        entity_id=party_id,
        company=company,
        naming_series_id=naming_series_id,
    )


class PartyRoleToggleError(ValueError):
    """Error al togglear rol de tercero."""


def _toggle_party_role(party: Party, field: str, enable: bool, user_id: str | None, label: str) -> Party:
    """Persist the party role with its actor and audit evidence."""
    from cacao_accounting.audit_trail_service import log_update
    from cacao_accounting.database import User
    from cacao_accounting.internal_control_service import audit_actor

    before = {
        "is_supplier": bool(party.is_supplier),
        "is_customer": bool(party.is_customer),
        "modified_by": party.modified_by,
    }
    setattr(party, field, bool(enable))
    party.modified_by = user_id
    database.session.add(party)
    database.session.flush()
    after = {
        "is_supplier": bool(party.is_supplier),
        "is_customer": bool(party.is_customer),
        "modified_by": party.modified_by,
    }
    actor = database.session.get(User, user_id) if user_id else None
    actor_name = getattr(actor, "name", None) or user_id or "system"
    with audit_actor(user_id, str(actor_name)):
        log_update(
            party,
            before=before,
            after=after,
            comment=_("Cambio de rol de %(role)s.") % {"role": label},
        )
    return party


def toggle_party_supplier_role(party_id: str, enable: bool, user_id: str | None = None) -> Party:
    """Habilita o deshabilita el rol de proveedor para un tercero.

    Args:
        party_id: ID del tercero.
        enable: True para habilitar como proveedor, False para deshabilitar.
        user_id: ID del usuario que ejecuta la accion (para auditoria).

    Returns:
        El tercero actualizado.

    Raises:
        PartyRoleToggleError: Si el tercero no existe o la operacion no es valida.
    """
    party = database.session.get(Party, party_id)
    if party is None:
        raise PartyRoleToggleError(_("El tercero no existe."))

    if enable and party.is_supplier:
        raise PartyRoleToggleError(_("El tercero ya es proveedor."))

    if not enable and not party.is_supplier:
        raise PartyRoleToggleError(_("El tercero no es proveedor."))

    return _toggle_party_role(party, "is_supplier", enable, user_id, "proveedor")


def toggle_party_customer_role(party_id: str, enable: bool, user_id: str | None = None) -> Party:
    """Habilita o deshabilita el rol de cliente para un tercero.

    Args:
        party_id: ID del tercero.
        enable: True para habilitar como cliente, False para deshabilitar.
        user_id: ID del usuario que ejecuta la accion (para auditoria).

    Returns:
        El tercero actualizado.

    Raises:
        PartyRoleToggleError: Si el tercero no existe o la operacion no es valida.
    """
    party = database.session.get(Party, party_id)
    if party is None:
        raise PartyRoleToggleError(_("El tercero no existe."))

    if enable and party.is_customer:
        raise PartyRoleToggleError(_("El tercero ya es cliente."))

    if not enable and not party.is_customer:
        raise PartyRoleToggleError(_("El tercero no es cliente."))

    return _toggle_party_role(party, "is_customer", enable, user_id, "cliente")
