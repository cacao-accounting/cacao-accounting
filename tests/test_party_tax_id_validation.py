# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2130: el alta manual de terceros no duplica la identificación fiscal."""

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting.database import CompanyParty, Party, database
from cacao_accounting.party_management import validated_party_tax_id


def test_rechaza_identificacion_de_otro_tercero(app, entorno_contable):
    """Un `tax_id` ya usado por otro tercero se rechaza antes de crear."""
    del entorno_contable  # Prepara la base compartida con los datos de compañía.
    sufijo = uuid4().hex[:8]
    with app.app_context():
        existente = Party(code=f"TAX-{sufijo}", name="Existente", tax_id=f"J-{sufijo}")
        database.session.add(existente)
        database.session.commit()
        existente_id = existente.id
        tax_id = existente.tax_id

        with pytest.raises(ValueError, match="identificador fiscal"):
            validated_party_tax_id({"tax_id": tax_id})

        assert validated_party_tax_id({"tax_id": tax_id}, exclude_party_id=existente_id) == tax_id
        assert validated_party_tax_id({"tax_id": ""}) is None


@pytest.mark.parametrize(
    ("path", "existing_role"),
    [
        pytest.param("/sales/customer/new", "is_supplier", id="customer-against-supplier"),
        pytest.param("/buying/supplier/new", "is_customer", id="supplier-against-customer"),
    ],
)
def test_manual_creation_rejects_global_tax_id_duplicate(app, authenticated_client, path, existing_role):
    """Manual customer/supplier creation rejects a duplicate across roles."""
    suffix = uuid4().hex[:8].upper()
    tax_id = f"J-{suffix}"
    with app.app_context():
        existing = Party(
            code=f"TAX-EXIST-{suffix}",
            name="Existente",
            tax_id=tax_id,
            is_active=True,
            **{existing_role: True},
        )
        database.session.add(existing)
        database.session.commit()
        existing_id = existing.id

    response = authenticated_client("admin").post(
        path,
        data={"name": "Duplicado manual", "company": "cacao", "tax_id": f"j.{suffix}", "is_active": "on"},
    )

    assert response.status_code == 200
    assert "Ya existe un tercero con ese identificador fiscal." in response.get_data(as_text=True)
    with app.app_context():
        matches = database.session.execute(database.select(Party).where(Party.tax_id_key == f"J{suffix}")).scalars().all()
        assert [(party.id, party.name) for party in matches] == [(existing_id, "Existente")]
        assert (
            database.session.execute(
                database.select(CompanyParty.id).where(
                    CompanyParty.party_id == existing_id,
                    CompanyParty.company == "cacao",
                )
            ).scalar_one_or_none()
            is None
        )
