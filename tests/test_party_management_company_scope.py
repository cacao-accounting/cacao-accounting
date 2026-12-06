# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1524/#1525: clientes y proveedores exigen permiso y vínculo de compañía.

Los listados y detalles solo muestran terceros vinculados a compañías
consultables del módulo; las rutas de escritura exigen la acción del módulo y
autorización sobre cada compañía que intentan modificar.
"""

# Pytest injects the scenario fixture using its declared argument name.
# pylint: disable=redefined-outer-name

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Address,
    CompanyParty,
    Contact,
    Currency,
    Entity,
    Modules,
    Party,
    PartyAddress,
    PartyContact,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)

SUPPLIER_LIST_PATH = "/buying/supplier/list"
CUSTOMER_LIST_PATH = "/sales/customer/list"


def _seed_scope_parties(suffix: str, companies: dict[str, str]) -> dict[str, Party]:
    """Create parties and active/inactive links used by company-scope cases."""
    specs = {
        "supplier_alpha": (f"SUP-A-{suffix}", f"Proveedor Alfa {suffix}", False, True),
        "supplier_beta": (f"SUP-B-{suffix}", f"Proveedor Beta {suffix}", False, True),
        "customer_alpha": (f"CUS-A-{suffix}", f"Cliente Alfa {suffix}", True, False),
        "customer_beta": (f"CUS-B-{suffix}", f"Cliente Beta {suffix}", True, False),
        "supplier_shared": (f"SUP-SH-{suffix}", f"Proveedor Compartido {suffix}", False, True),
        "supplier_stale": (f"SUP-ST-{suffix}", f"Proveedor Vínculo Inactivo {suffix}", False, True),
        "customer_shared": (f"CUS-SH-{suffix}", f"Cliente Compartido {suffix}", True, False),
    }
    parties = {
        key: Party(code=code, name=name, is_customer=is_customer, is_supplier=is_supplier, is_active=True)
        for key, (code, name, is_customer, is_supplier) in specs.items()
    }
    database.session.add_all(parties.values())
    database.session.flush()

    links = [
        ("supplier_alpha", "alpha", True),
        ("supplier_beta", "beta", True),
        ("customer_alpha", "alpha", True),
        ("customer_beta", "beta", True),
        ("supplier_shared", "alpha", True),
        ("supplier_shared", "beta", True),
        ("supplier_stale", "alpha", True),
        ("supplier_stale", "beta", False),
        ("customer_shared", "alpha", True),
        ("customer_shared", "beta", True),
    ]
    database.session.add_all(
        CompanyParty(company=companies[company], party_id=parties[party].id, is_active=active)
        for party, company, active in links
    )
    return parties


def _seed_scope_users(suffix: str, company: str) -> dict[str, str]:
    """Create view/edit users and role grants for both operational modules."""
    specs = {
        "purchases_viewer": ("purchases", "Consulta de Compras", False),
        "purchases_editor": ("purchases", "Edición de Compras", True),
        "sales_viewer": ("sales", "Consulta de Ventas", False),
        "sales_editor": ("sales", "Edición de Ventas", True),
        "denied": (None, "Sin Roles", False),
    }
    users = {
        key: User(
            id=f"{key}-{suffix}",
            user=f"{key}-{suffix}",
            name=name,
            password=b"unused",
            active=True,
            company=company,
        )
        for key, (_, name, _) in specs.items()
    }
    database.session.add_all(users.values())
    database.session.flush()

    modules = {
        module: database.session.execute(database.select(Modules.id).filter_by(module=module)).scalar_one()
        for module in ("purchases", "sales")
    }
    role_specs = {key: (module, can_edit) for key, (module, _, can_edit) in specs.items() if module}
    roles = {key: Roles(name=f"{key}-{suffix}", note=name) for key, (module, name, _) in specs.items() if module is not None}
    database.session.add_all(roles.values())
    database.session.flush()

    access_rows = [
        RolesAccess(
            rol_id=roles[key].id,
            module_id=modules[module],
            access=True,
            view=True,
            edit=can_edit,
        )
        for key, (module, can_edit) in role_specs.items()
    ]
    assignments = [RolesUser(user_id=users[key].id, role_id=roles[key].id, active=True) for key in roles]
    company_access = [UserCompanyAccess(user_id=user.id, company_code=company) for user in users.values()]
    database.session.add_all([*access_rows, *assignments, *company_access])
    return {key: user.id for key, user in users.items()}


@pytest.fixture
def party_scope_scenario():
    """Create suppliers and customers linked to different companies."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6]
    companies = {"alpha": f"a{suffix}", "beta": f"b{suffix}"}

    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="purchases", default=False, enabled=True),
                Modules(module="sales", default=False, enabled=True),
                Entity(
                    code=companies["alpha"],
                    name="Alfa",
                    company_name=f"Compañía Alfa {suffix}",
                    tax_id=f"TAX-A-{suffix}",
                    currency="NIO",
                    enabled=True,
                ),
                Entity(
                    code=companies["beta"],
                    name="Beta",
                    company_name=f"Compañía Beta {suffix}",
                    tax_id=f"TAX-B-{suffix}",
                    currency="NIO",
                    enabled=True,
                ),
            ]
        )
        database.session.flush()
        parties = _seed_scope_parties(suffix, companies)
        user_ids = _seed_scope_users(suffix, companies["alpha"])
        database.session.commit()
        ids = {
            "company_alpha": companies["alpha"],
            "company_beta": companies["beta"],
            **{key: party.id for key, party in parties.items()},
            **{f"{key}_name": party.name for key, party in parties.items()},
            **user_ids,
        }

    yield app, ids

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _authenticated_client(app, user_id: str):
    """Authenticate an isolated test client as the requested seeded user."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_supplier_list_requires_purchases_permission(party_scope_scenario):
    """An authenticated user without purchases roles cannot list suppliers."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["denied"])

    response = client.get(SUPPLIER_LIST_PATH)

    assert response.status_code == 403
    assert ids["supplier_alpha_name"] not in response.get_data(as_text=True)


def test_supplier_list_only_shows_authorized_company_links(party_scope_scenario):
    """The listing hides suppliers linked only to a foreign company."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["purchases_viewer"])

    response = client.get(SUPPLIER_LIST_PATH)

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert ids["supplier_alpha_name"] in body
    assert ids["supplier_beta_name"] not in body


def test_supplier_detail_requires_authorized_company_link(party_scope_scenario):
    """The supplier detail denies a party linked only to another company."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["purchases_viewer"])

    own_detail = client.get(f"/buying/supplier/{ids['supplier_alpha']}")
    assert own_detail.status_code == 200
    assert ids["supplier_alpha_name"] in own_detail.get_data(as_text=True)

    foreign_detail = client.get(f"/buying/supplier/{ids['supplier_beta']}")
    assert foreign_detail.status_code == 403
    assert ids["supplier_beta_name"] not in foreign_detail.get_data(as_text=True)


def test_customer_list_and_detail_are_company_scoped(party_scope_scenario):
    """Sales customer list and detail follow the same company link rule."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["sales_viewer"])

    listing = client.get(CUSTOMER_LIST_PATH)
    body = listing.get_data(as_text=True)
    assert listing.status_code == 200
    assert ids["customer_alpha_name"] in body
    assert ids["customer_beta_name"] not in body

    assert client.get(f"/sales/customer/{ids['customer_alpha']}").status_code == 200
    foreign_detail = client.get(f"/sales/customer/{ids['customer_beta']}")
    assert foreign_detail.status_code == 403
    assert ids["customer_beta_name"] not in foreign_detail.get_data(as_text=True)


def test_supplier_creation_requires_create_permission(party_scope_scenario):
    """A purchases reader cannot open the supplier creation form."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["purchases_viewer"])

    response = client.get("/buying/supplier/new")

    assert response.status_code == 403


def test_supplier_company_settings_reject_foreign_company(party_scope_scenario):
    """Company settings cannot add or remove links outside the editor's grant."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["purchases_editor"])

    response = client.post(
        f"/buying/supplier/{ids['supplier_alpha']}/company-settings",
        data={"company": ids["company_beta"], "company_is_active": "on"},
    )

    assert response.status_code == 403
    with app.app_context():
        companies = set(
            database.session.execute(database.select(CompanyParty.company).filter_by(party_id=ids["supplier_alpha"])).scalars()
        )
        assert companies == {ids["company_alpha"]}


def test_supplier_contacts_require_edit_permission(party_scope_scenario):
    """A reader cannot add contacts; an editor can."""
    app, ids = party_scope_scenario
    reader = _authenticated_client(app, ids["purchases_viewer"])
    editor = _authenticated_client(app, ids["purchases_editor"])

    denied = reader.post(f"/buying/supplier/{ids['supplier_alpha']}/contacts", data={"first_name": "Contacto Ajeno"})
    assert denied.status_code == 403
    with app.app_context():
        assert database.session.execute(database.select(Contact).filter_by(first_name="Contacto Ajeno")).first() is None

    allowed = editor.post(f"/buying/supplier/{ids['supplier_alpha']}/contacts", data={"first_name": "Contacto Propio"})
    assert allowed.status_code == 302
    with app.app_context():
        contact = database.session.execute(database.select(Contact).filter_by(first_name="Contacto Propio")).scalar_one()
        link = database.session.execute(
            database.select(PartyContact).filter_by(party_id=ids["supplier_alpha"], contact_id=contact.id)
        ).scalar_one()
        assert link.company == ids["company_alpha"]


def test_supplier_customer_role_toggle_requires_sales_edit(party_scope_scenario):
    """Granting the customer role requires edit in Sales, the destination module."""
    app, ids = party_scope_scenario
    purchases_editor = _authenticated_client(app, ids["purchases_editor"])
    sales_editor = _authenticated_client(app, ids["sales_editor"])

    denied = purchases_editor.post(f"/buying/supplier/{ids['supplier_alpha']}/habilitar-cliente")
    assert denied.status_code == 403
    with app.app_context():
        assert database.session.get(Party, ids["supplier_alpha"]).is_customer is False

    allowed = sales_editor.post(f"/buying/supplier/{ids['supplier_alpha']}/habilitar-cliente")
    assert allowed.status_code == 302
    with app.app_context():
        assert database.session.get(Party, ids["supplier_alpha"]).is_customer is True

    denied_again = purchases_editor.post(f"/buying/supplier/{ids['supplier_alpha']}/deshabilitar-cliente")
    assert denied_again.status_code == 403
    with app.app_context():
        assert database.session.get(Party, ids["supplier_alpha"]).is_customer is True


def test_customer_supplier_role_toggle_requires_purchases_edit(party_scope_scenario):
    """Granting the supplier role requires edit in Purchases, the destination module."""
    app, ids = party_scope_scenario
    sales_editor = _authenticated_client(app, ids["sales_editor"])
    purchases_editor = _authenticated_client(app, ids["purchases_editor"])

    denied = sales_editor.post(f"/sales/cliente/{ids['customer_alpha']}/habilitar-proveedor")
    assert denied.status_code == 403
    with app.app_context():
        assert database.session.get(Party, ids["customer_alpha"]).is_supplier is False

    allowed = purchases_editor.post(f"/sales/cliente/{ids['customer_alpha']}/habilitar-proveedor")
    assert allowed.status_code == 302
    with app.app_context():
        assert database.session.get(Party, ids["customer_alpha"]).is_supplier is True


def test_supplier_contact_and_address_routes_require_authorized_link(party_scope_scenario):
    """Contacts and addresses cannot mutate a foreign-only supplier or bypass edit."""
    app, ids = party_scope_scenario
    editor = _authenticated_client(app, ids["purchases_editor"])
    reader = _authenticated_client(app, ids["purchases_viewer"])

    foreign_contact = editor.post(
        f"/buying/supplier/{ids['supplier_beta']}/contacts",
        data={"first_name": "Contacto Ajeno"},
    )
    assert foreign_contact.status_code == 403
    foreign_address = editor.post(
        f"/buying/supplier/{ids['supplier_beta']}/addresses",
        data={"address_line1": "Calle Ajena 1"},
    )
    assert foreign_address.status_code == 403
    with app.app_context():
        assert database.session.execute(database.select(Contact).filter_by(first_name="Contacto Ajeno")).first() is None
        assert database.session.execute(database.select(Address).filter_by(address_line1="Calle Ajena 1")).first() is None

    reader_contact = reader.post(
        f"/buying/supplier/{ids['supplier_alpha']}/contacts",
        data={"first_name": "Contacto Lector"},
    )
    assert reader_contact.status_code == 403
    reader_address = reader.post(
        f"/buying/supplier/{ids['supplier_alpha']}/addresses",
        data={"address_line1": "Calle Lector 1"},
    )
    assert reader_address.status_code == 403
    with app.app_context():
        assert database.session.execute(database.select(Contact).filter_by(first_name="Contacto Lector")).first() is None
        assert database.session.execute(database.select(Address).filter_by(address_line1="Calle Lector 1")).first() is None


def test_customer_contact_and_address_routes_require_authorized_link(party_scope_scenario):
    """The customer equivalents enforce the same company and edit guards."""
    app, ids = party_scope_scenario
    editor = _authenticated_client(app, ids["sales_editor"])
    reader = _authenticated_client(app, ids["sales_viewer"])

    foreign_contact = editor.post(
        f"/sales/customer/{ids['customer_beta']}/contacts",
        data={"first_name": "Contacto Cliente Ajeno"},
    )
    assert foreign_contact.status_code == 403
    with app.app_context():
        assert (
            database.session.execute(database.select(Contact).filter_by(first_name="Contacto Cliente Ajeno")).first() is None
        )
    reader_address = reader.post(
        f"/sales/customer/{ids['customer_alpha']}/addresses",
        data={"address_line1": "Calle Cliente Lector 1"},
    )
    assert reader_address.status_code == 403
    with app.app_context():
        assert (
            database.session.execute(database.select(Address).filter_by(address_line1="Calle Cliente Lector 1")).first()
            is None
        )

    allowed = editor.post(
        f"/sales/customer/{ids['customer_alpha']}/addresses",
        data={"address_line1": "Calle Cliente Autorizada 1"},
    )
    assert allowed.status_code == 302
    with app.app_context():
        address = database.session.execute(
            database.select(Address).filter_by(address_line1="Calle Cliente Autorizada 1")
        ).scalar_one()
        link = database.session.execute(
            database.select(PartyAddress).filter_by(party_id=ids["customer_alpha"], address_id=address.id)
        ).scalar_one()
        assert link.party_id == ids["customer_alpha"]


def test_supplier_edit_rejects_foreign_company_and_requires_edit(party_scope_scenario):
    """Editing a party cannot relink it to another company or bypass the edit action."""
    app, ids = party_scope_scenario
    reader = _authenticated_client(app, ids["purchases_viewer"])
    editor = _authenticated_client(app, ids["purchases_editor"])

    assert reader.get(f"/buying/supplier/{ids['supplier_alpha']}/edit").status_code == 403

    forged = editor.post(
        f"/buying/supplier/{ids['supplier_alpha']}/edit",
        data={
            "name": "Nombre Alterado",
            "company": ids["company_beta"],
            "company_is_active": "on",
        },
    )

    assert forged.status_code == 403
    with app.app_context():
        supplier = database.session.get(Party, ids["supplier_alpha"])
        assert supplier.name == ids["supplier_alpha_name"]
        companies = set(
            database.session.execute(database.select(CompanyParty.company).filter_by(party_id=ids["supplier_alpha"])).scalars()
        )
        assert companies == {ids["company_alpha"]}


def _linked_companies(app, party_id: str) -> set[str]:
    """Return the companies linked to a party."""
    with app.app_context():
        return set(database.session.execute(database.select(CompanyParty.company).filter_by(party_id=party_id)).scalars())


def test_supplier_company_settings_reject_foreign_shared_link(party_scope_scenario):
    """Sending a foreign company for a shared supplier is denied without mutation (#1280)."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["purchases_editor"])

    response = client.post(
        f"/buying/supplier/{ids['supplier_shared']}/company-settings",
        data={"company": ids["company_beta"], "company_is_active": "on"},
    )

    assert response.status_code == 403
    assert _linked_companies(app, ids["supplier_shared"]) == {ids["company_alpha"], ids["company_beta"]}


def test_supplier_company_settings_reject_omitting_foreign_link(party_scope_scenario):
    """Omitting the foreign link of a shared supplier is denied, not deleted (#1280)."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["purchases_editor"])

    response = client.post(
        f"/buying/supplier/{ids['supplier_shared']}/company-settings",
        data={"company": ids["company_alpha"], "company_is_active": "on"},
    )

    assert response.status_code == 403
    assert _linked_companies(app, ids["supplier_shared"]) == {ids["company_alpha"], ids["company_beta"]}


def test_supplier_company_settings_require_edit_permission(party_scope_scenario):
    """A purchases reader cannot modify supplier settings."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["purchases_viewer"])

    response = client.post(
        f"/buying/supplier/{ids['supplier_alpha']}/company-settings",
        data={"company": ids["company_alpha"], "company_is_active": "on"},
    )

    assert response.status_code == 403
    assert _linked_companies(app, ids["supplier_alpha"]) == {ids["company_alpha"]}


def test_customer_company_settings_reject_foreign_shared_link(party_scope_scenario):
    """Sending a foreign company for a shared customer is denied without mutation (#1280)."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["sales_editor"])

    response = client.post(
        f"/sales/customer/{ids['customer_shared']}/company-settings",
        data={"company": ids["company_beta"], "company_is_active": "on"},
    )

    assert response.status_code == 403
    assert _linked_companies(app, ids["customer_shared"]) == {ids["company_alpha"], ids["company_beta"]}


def test_customer_company_settings_reject_omitting_foreign_link(party_scope_scenario):
    """Omitting the foreign link of a shared customer is denied, not deleted (#1280)."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["sales_editor"])

    response = client.post(
        f"/sales/customer/{ids['customer_shared']}/company-settings",
        data={"company": ids["company_alpha"], "company_is_active": "on"},
    )

    assert response.status_code == 403
    assert _linked_companies(app, ids["customer_shared"]) == {ids["company_alpha"], ids["company_beta"]}


def test_customer_company_settings_require_edit_permission(party_scope_scenario):
    """A sales reader cannot modify customer settings."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["sales_viewer"])

    response = client.post(
        f"/sales/customer/{ids['customer_alpha']}/company-settings",
        data={"company": ids["company_alpha"], "company_is_active": "on"},
    )

    assert response.status_code == 403
    assert _linked_companies(app, ids["customer_alpha"]) == {ids["company_alpha"]}


def test_supplier_contact_edit_and_deactivate_require_edit(party_scope_scenario):
    """Editing or deactivating a supplier contact is denied to a reader."""
    app, ids = party_scope_scenario
    editor = _authenticated_client(app, ids["purchases_editor"])
    reader = _authenticated_client(app, ids["purchases_viewer"])

    created = editor.post(
        f"/buying/supplier/{ids['supplier_alpha']}/contacts",
        data={"first_name": "Contacto Editable"},
    )
    assert created.status_code == 302
    with app.app_context():
        contact = database.session.execute(database.select(Contact).filter_by(first_name="Contacto Editable")).scalar_one()
        link = database.session.execute(database.select(PartyContact).filter_by(contact_id=contact.id)).scalar_one()
        contact_id, link_id = contact.id, link.id

    denied_edit = reader.post(
        f"/buying/supplier/{ids['supplier_alpha']}/contacts/{link_id}/edit",
        data={"first_name": "Nombre Alterado"},
    )
    assert denied_edit.status_code == 403
    denied_deactivate = reader.post(f"/buying/supplier/{ids['supplier_alpha']}/contacts/{link_id}/deactivate")
    assert denied_deactivate.status_code == 403
    with app.app_context():
        contact = database.session.get(Contact, contact_id)
        assert contact.first_name == "Contacto Editable"
        assert contact.is_active is True
        assert database.session.get(PartyContact, link_id) is not None


def test_customer_address_edit_and_deactivate_require_edit(party_scope_scenario):
    """Editing or deactivating a customer address is denied to a reader."""
    app, ids = party_scope_scenario
    editor = _authenticated_client(app, ids["sales_editor"])
    reader = _authenticated_client(app, ids["sales_viewer"])

    created = editor.post(
        f"/sales/customer/{ids['customer_alpha']}/addresses",
        data={"address_line1": "Calle Editable 1"},
    )
    assert created.status_code == 302
    with app.app_context():
        address = database.session.execute(database.select(Address).filter_by(address_line1="Calle Editable 1")).scalar_one()
        link = database.session.execute(database.select(PartyAddress).filter_by(address_id=address.id)).scalar_one()
        address_id, link_id = address.id, link.id

    denied_edit = reader.post(
        f"/sales/customer/{ids['customer_alpha']}/addresses/{link_id}/edit",
        data={"address_line1": "Calle Alterada 1"},
    )
    assert denied_edit.status_code == 403
    denied_deactivate = reader.post(f"/sales/customer/{ids['customer_alpha']}/addresses/{link_id}/deactivate")
    assert denied_deactivate.status_code == 403
    with app.app_context():
        address = database.session.get(Address, address_id)
        assert address.address_line1 == "Calle Editable 1"
        assert address.is_active is True
        assert database.session.get(PartyAddress, link_id) is not None


def test_supplier_settings_ignore_inactive_foreign_link(party_scope_scenario):
    """An inactive foreign link does not cause a false 403 when editing own settings."""
    app, ids = party_scope_scenario
    client = _authenticated_client(app, ids["purchases_editor"])

    response = client.post(
        f"/buying/supplier/{ids['supplier_stale']}/company-settings",
        data={"company": ids["company_alpha"], "company_is_active": "on"},
    )

    assert response.status_code == 302
    with app.app_context():
        active_companies = set(
            database.session.execute(
                database.select(CompanyParty.company).filter_by(party_id=ids["supplier_stale"], is_active=True)
            ).scalars()
        )
        assert active_companies == {ids["company_alpha"]}
