# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1551: desactivar un vínculo no oculta contactos/direcciones compartidos."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import (
    Address,
    Contact,
    Party,
    PartyAddress,
    PartyContact,
    database,
)
from cacao_accounting.party_management import (
    deactivate_party_address,
    deactivate_party_contact,
    list_party_addresses,
    list_party_contacts,
)


def test_desactivar_contacto_compartido_conserva_el_otro_vinculo(entorno_contable):
    """Retirar un vínculo no desactiva ni oculta un contacto compartido."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        first = Party(code=f"P1-{suffix}", name="Tercero uno", is_customer=True)
        second = Party(code=f"P2-{suffix}", name="Tercero dos", is_customer=True)
        contact = Contact(first_name="Contacto", email="contacto@example.com", is_active=True)
        database.session.add_all([first, second, contact])
        database.session.flush()
        first_link = PartyContact(party_id=first.id, contact_id=contact.id, company="cacao")
        database.session.add_all([first_link, PartyContact(party_id=second.id, contact_id=contact.id, company="cacao")])
        database.session.commit()

        deactivate_party_contact(first.id, first_link.id)
        database.session.commit()

        assert contact.is_active is True
        assert [row.contact.id for row in list_party_contacts(second.id)] == [contact.id]
        assert list_party_contacts(first.id) == []


def test_desactivar_direccion_compartida_conserva_el_otro_vinculo(entorno_contable):
    """Retirar un vínculo no desactiva ni oculta una dirección compartida."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        first = Party(code=f"P1-{suffix}", name="Tercero uno", is_customer=True)
        second = Party(code=f"P2-{suffix}", name="Tercero dos", is_customer=True)
        address = Address(address_line1="Calle 1", is_active=True)
        database.session.add_all([first, second, address])
        database.session.flush()
        first_link = PartyAddress(party_id=first.id, address_id=address.id)
        database.session.add_all([first_link, PartyAddress(party_id=second.id, address_id=address.id)])
        database.session.commit()

        deactivate_party_address(first.id, first_link.id)
        database.session.commit()

        assert address.is_active is True
        assert [row.address.id for row in list_party_addresses(second.id)] == [address.id]
        assert list_party_addresses(first.id) == []
