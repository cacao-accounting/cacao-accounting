# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1399: el API de importación aplica el tercero elegido al lote conciliado."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import CompanyParty, Party, PaymentEntry, SalesInvoice, database


@pytest.fixture(name="party_scope_scenario")
def seed_party_scope_scenario(app):
    """Create a coherent Alice payment/invoice and a distinct Bob party."""
    suffix = uuid4().hex[:8]
    company = "cacao"
    with app.app_context():
        alice = Party(code=f"ALICE-{suffix}", name=f"Alice {suffix}", is_customer=True, is_active=True)
        bob = Party(code=f"BOB-{suffix}", name=f"Bob {suffix}", is_customer=True, is_active=True)
        database.session.add_all([alice, bob])
        database.session.flush()
        database.session.add_all(
            [
                CompanyParty(company=company, party_id=alice.id, is_active=True),
                CompanyParty(company=company, party_id=bob.id, is_active=True),
            ]
        )
        invoice = SalesInvoice(
            company=company,
            document_type="sales_invoice",
            document_no=f"INV-ALICE-{suffix}",
            customer_id=alice.id,
            customer_name=alice.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            posting_date=date(2026, 5, 9),
            docstatus=1,
            grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
        )
        payment = PaymentEntry(
            company=company,
            payment_type="receive",
            party_type="customer",
            party_id=alice.id,
            party_name=alice.name,
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            paid_amount=Decimal("100"),
            received_amount=Decimal("100"),
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"PAY-ALICE-{suffix}",
        )
        database.session.add_all([invoice, payment])
        database.session.commit()
        return {"company": company, "payment": payment.id, "invoice": invoice.id, "alice": alice.id, "bob": bob.id}


def _row(ids: dict[str, str]) -> dict[str, str]:
    """Build an allocation matching the persisted Alice documents."""
    return {
        "payment_id": ids["payment"],
        "reference_type": "sales_invoice",
        "reference_id": ids["invoice"],
        "allocated_amount": "10",
    }


def _validate(client, ids: dict[str, str], filters: dict[str, str] | None = None):
    """Submit one row through the line-import validation API."""
    context: dict[str, object] = {"company_id": ids["company"], "allocation_date": "2026-05-15"}
    if filters is not None:
        context["filters"] = filters
    return client.post(
        "/api/line-import/validate",
        json={"doctype": "payment_reconciliation", "context": context, "rows": [_row(ids)]},
    )


def test_api_rechaza_pago_que_no_coincide_con_el_tercero_seleccionado(party_scope_scenario, authenticated_client):
    """Una fila de Alice no valida si el filtro seleccionado es Bob."""
    ids = party_scope_scenario
    response = _validate(
        authenticated_client(),
        ids,
        {"party_type": "customer", "party_id": ids["bob"]},
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["rows"] == []
    assert any(
        error["row"] == 1 and error["field"] == "payment_id" and "tercero seleccionado" in error["message"]
        for error in payload["errors"]
    )


@pytest.mark.parametrize(
    "use_selected_filter",
    [True, False],
    ids=["party-selected", "legacy-no-filter"],
)
def test_api_acepta_tercero_coincidente_y_filtro_legacy_vacio(party_scope_scenario, authenticated_client, use_selected_filter):
    """El filtro coincidente y la ausencia legacy de filtro conservan validez."""
    ids = party_scope_scenario
    selected_filters = {"party_type": "customer", "party_id": ids["alice"]} if use_selected_filter else None
    response = _validate(authenticated_client(), ids, selected_filters)

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["valid"] is True
    assert payload["errors"] == []
    assert payload["rows"][0]["payment_id"] == ids["payment"]
    assert payload["rows"][0]["reference_id"] == ids["invoice"]


def test_api_rechaza_tipo_de_tercero_seleccionado_desconocido(party_scope_scenario, authenticated_client):
    """Un filtro de tercero fuera de cliente/proveedor produce HTTP 400."""
    ids = party_scope_scenario
    response = _validate(
        authenticated_client(),
        ids,
        {"party_type": "debtor", "party_id": "X"},
    )

    assert response.status_code == 400
    payload = response.get_json()
    assert payload["valid"] is False
    assert payload["errors"][0]["field"] == "party_type"
    assert "tercero no válido" in payload["errors"][0]["message"]
