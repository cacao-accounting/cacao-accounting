# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1048: la importación de terceros conserva grupo y clasificación.

`grupo` se resuelve por nombre exacto de un PartyGroup activo y compatible;
`clasificacion` corresponde a Party.person_type (natural/juridical). Los
valores inválidos se rechazan; nunca se descartan en silencio.
"""

# Pytest injects the scenario fixture using its declared argument name.
# pylint: disable=redefined-outer-name

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Party, PartyGroup, database
from cacao_accounting.imports.adapters.customer import CustomerAdapter
from cacao_accounting.imports.adapters.vendor import VendorAdapter
from cacao_accounting.party_management import find_party_group_by_name


@pytest.fixture
def party_import_scenario():
    """Create active and inactive groups for both roles."""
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

    with app.app_context():
        database.create_all()
        groups = {
            "customer": PartyGroup(group_type="customer", name="Minoristas", is_active=True, description=suffix),
            "customer_inactive": PartyGroup(
                group_type="customer", name="Clientes inactivos", is_active=False, description=suffix
            ),
            "supplier": PartyGroup(group_type="supplier", name="Mayoristas", is_active=True, description=suffix),
        }
        database.session.add_all(groups.values())
        database.session.commit()
        ids = {key: group.id for key, group in groups.items()}

    yield app, ids

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _row(name: str, **extra) -> dict:
    """Build one party import row."""
    return {"nombre": name, **extra}


def test_customer_import_maps_group_and_person_type(party_import_scenario):
    """The valid values are persisted on the Party."""
    app, ids = party_import_scenario
    adapter = CustomerAdapter()

    with app.app_context():
        row = _row("Cliente A", grupo="Minoristas", clasificacion="natural")
        assert not adapter.validate_row(row)
        document = adapter.build_document([row], {"company_id": None})
        party = document["party"]
        assert party.party_group_id == ids["customer"]
        assert party.person_type == "natural"
        adapter.persist_document(document)
        database.session.commit()
        persisted = database.session.get(Party, party.id)
        assert persisted.party_group_id == ids["customer"]
        assert persisted.person_type == "natural"


def test_vendor_import_maps_its_group_and_juridical_person(party_import_scenario):
    """The supplier adapter uses the supplier group."""
    app, ids = party_import_scenario
    adapter = VendorAdapter()

    with app.app_context():
        row = _row("Proveedor A", grupo="Mayoristas", clasificacion="juridical")
        assert not adapter.validate_row(row)
        document = adapter.build_document([row], {"company_id": None})
        party = document["party"]
        assert party.party_group_id == ids["supplier"]
        assert party.person_type == "juridical"
        adapter.persist_document(document)
        database.session.commit()
        persisted = database.session.get(Party, party.id)
        assert persisted.party_group_id == ids["supplier"]
        assert persisted.person_type == "juridical"


def test_group_name_is_exact_and_must_be_active_and_compatible(party_import_scenario):
    """Case, inactivity and role mismatches are rejected."""
    app, ids = party_import_scenario
    customer = CustomerAdapter()

    with app.app_context():
        assert find_party_group_by_name("Minoristas", "customer").id == ids["customer"]
        assert find_party_group_by_name("minoristas", "customer") is None
        assert find_party_group_by_name("Mayoristas", "customer") is None

        for group_name in ("NoExiste", "Clientes inactivos", "Mayoristas"):
            errors = customer.validate_row(_row("Cliente", grupo=group_name))
            assert any("grupo" in error for error in errors), group_name
            with pytest.raises(ValueError, match="grupo"):
                customer.build_document([_row("Cliente", grupo=group_name)], {"company_id": None})


@pytest.mark.parametrize("adapter_cls", [CustomerAdapter, VendorAdapter])
@pytest.mark.parametrize("value", ["empresa", "fisica", "JURIDICA", "Natural", "juridica "])
def test_invalid_or_noncanonical_classification_is_rejected(party_import_scenario, adapter_cls, value):
    """Only canonical natural/juridical values are accepted for both adapters."""
    app, _ids = party_import_scenario
    adapter = adapter_cls()

    with app.app_context():
        errors = adapter.validate_row(_row("Tercero", clasificacion=value))
        assert any("clasificaci" in error.lower() for error in errors)
        with pytest.raises(ValueError, match="clasificación"):
            adapter.build_document([_row("Tercero", clasificacion=value)], {"company_id": None})


@pytest.mark.parametrize(
    ("adapter_cls", "group_name"),
    [
        (CustomerAdapter, "NoExiste"),
        (CustomerAdapter, "Clientes inactivos"),
        (CustomerAdapter, "Mayoristas"),
        (VendorAdapter, "NoExiste"),
        (VendorAdapter, "Clientes inactivos"),
        (VendorAdapter, "Minoristas"),
    ],
)
def test_invalid_group_is_rejected_for_both_adapters(party_import_scenario, adapter_cls, group_name):
    """Missing, inactive, or role-incompatible groups are rejected before persist."""
    app, _ids = party_import_scenario
    adapter = adapter_cls()

    with app.app_context():
        errors = adapter.validate_row(_row("Tercero", grupo=group_name))
        assert any("grupo" in error.lower() for error in errors), group_name
        with pytest.raises(ValueError, match="grupo"):
            adapter.build_document([_row("Tercero", grupo=group_name)], {"company_id": None})


@pytest.mark.parametrize("adapter_cls", [CustomerAdapter, VendorAdapter])
def test_empty_optional_group_and_classification_are_accepted(party_import_scenario, adapter_cls):
    """Empty/omitted group and classification remain optional."""
    app, _ids = party_import_scenario
    adapter = adapter_cls()

    with app.app_context():
        row = _row("Tercero opcional", grupo="", clasificacion="")
        assert adapter.validate_row(row) == []
        document = adapter.build_document([row], {"company_id": None})
        party = document["party"]
        assert party.party_group_id is None
        assert party.person_type is None
        adapter.persist_document(document)
        database.session.commit()
        persisted = database.session.get(Party, party.id)
        assert persisted.party_group_id is None
        assert persisted.person_type is None


def _series(entity_type: str, prefix: str):
    """Crea una serie activa con secuencia para pruebas de importación."""
    from cacao_accounting.database import NamingSeries, Sequence, SeriesSequenceMap

    sequence = Sequence(name=f"Seq {prefix}", current_value=0, increment=1, padding=5, reset_policy="never")
    database.session.add(sequence)
    database.session.flush()
    series = NamingSeries(
        name=f"Serie {prefix}",
        entity_type=entity_type,
        prefix_template=prefix,
        is_default=False,
        is_active=True,
    )
    database.session.add(series)
    database.session.flush()
    database.session.add(SeriesSequenceMap(naming_series_id=series.id, sequence_id=sequence.id, priority=0))
    database.session.commit()
    return series


@pytest.mark.parametrize(
    ("adapter_cls", "entity_type", "prefix"),
    [
        (CustomerAdapter, "customer", "SEL-CUST-"),
        (VendorAdapter, "supplier", "SEL-VEND-"),
    ],
)
def test_party_import_uses_selected_naming_series(party_import_scenario, adapter_cls, entity_type, prefix):
    """#1394: la serie elegida en el lote se usa al generar el código."""
    app, _ids = party_import_scenario
    adapter = adapter_cls()

    with app.app_context():
        series = _series(entity_type, prefix)
        document = adapter.build_document([_row("Tercero serie")], {"company_id": None, "sequence_id": series.id})
        adapter.persist_document(document)
        database.session.commit()
        persisted = database.session.get(Party, document["party"].id)
        assert persisted is not None
        assert persisted.code.startswith(prefix)
