# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1104: los candidatos de conciliación exigen permiso de Caja.

El endpoint expone IDs, tercero y saldos de pagos; además del módulo comercial
del tercero, debe exigir consulta de Caja en la compañía solicitada.
"""

# pylint: disable=redefined-outer-name  # Pytest inyecta estas fixtures en cada caso.

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Book,
    Currency,
    Entity,
    Modules,
    Party,
    PaymentEntry,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)

PATH = "/api/document-flow/payment-reconciliation-candidates"


@pytest.fixture
def candidates_scope_scenario():
    """Create sales readers with and without cash permission."""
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
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="sales", default=True, enabled=True),
                Modules(module="cash", default=True, enabled=True),
                Entity(
                    code="alpha",
                    name="Alpha",
                    company_name=f"Alpha {suffix}",
                    tax_id=f"TAX-A-{suffix}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                Entity(
                    code="beta",
                    name="Beta",
                    company_name=f"Beta {suffix}",
                    tax_id=f"TAX-B-{suffix}",
                    currency="NIO",
                    enabled=True,
                ),
            ]
        )
        database.session.flush()
        database.session.add(Book(code=f"A{suffix}", name="Libro Alpha", entity="alpha", currency="NIO", is_primary=True))
        database.session.flush()
        payments: dict[str, PaymentEntry] = {}
        party_ids = {}
        for company in ("alpha", "beta"):
            customer = Party(
                code=f"CUSTOMER-{company}-{suffix}",
                name=f"Cliente Confidencial {company} {suffix}",
                is_customer=True,
                is_active=True,
            )
            database.session.add(customer)
            database.session.flush()
            payment = PaymentEntry(
                company=company,
                payment_type="receive",
                posting_date=date(2026, 5, 15),
                docstatus=1,
                party_type="customer",
                party_id=customer.id,
                party_name=customer.name,
                currency="NIO",
                transaction_currency="NIO",
                received_amount=Decimal("987.65"),
                document_no=f"PAY-SECRET-{company}-{suffix}",
            )
            database.session.add(payment)
            database.session.flush()
            database.session.add(
                ARAPLedgerEntry(
                    company=company,
                    ledger_type="AR",
                    party_type="customer",
                    party_id=customer.id,
                    document_type="payment_entry",
                    document_id=payment.id,
                    document_no=payment.document_no,
                    posting_date=date(2026, 5, 15),
                    event_type="opening",
                    currency="NIO",
                    document_amount=Decimal("-987.65"),
                )
            )
            payments[company] = payment
            party_ids[company] = str(customer.id)
        database.session.add_all(
            [
                User(
                    id=f"sales-{suffix}",
                    user=f"sales-{suffix}",
                    name="Ventas",
                    password=b"unused",
                    active=True,
                    company="alpha",
                ),
                User(
                    id=f"sales-cash-{suffix}",
                    user=f"sales-cash-{suffix}",
                    name="Ventas y Caja",
                    password=b"unused",
                    active=True,
                    company="alpha",
                ),
            ]
        )
        database.session.flush()
        sales_module = database.session.execute(database.select(Modules.id).filter_by(module="sales")).scalar_one()
        cash_module = database.session.execute(database.select(Modules.id).filter_by(module="cash")).scalar_one()
        sales_role = Roles(name=f"cand-sales-{suffix}", note="Ventas")
        cash_role = Roles(name=f"cand-cash-{suffix}", note="Caja")
        database.session.add_all([sales_role, cash_role])
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(rol_id=sales_role.id, module_id=sales_module, access=True, view=True),
                RolesAccess(rol_id=cash_role.id, module_id=cash_module, access=True, view=True),
                RolesUser(user_id=f"sales-{suffix}", role_id=sales_role.id, active=True),
                RolesUser(user_id=f"sales-cash-{suffix}", role_id=sales_role.id, active=True),
                RolesUser(user_id=f"sales-cash-{suffix}", role_id=cash_role.id, active=True),
                UserCompanyAccess(user_id=f"sales-{suffix}", company_code="alpha"),
                UserCompanyAccess(user_id=f"sales-cash-{suffix}", company_code="alpha"),
            ]
        )
        database.session.commit()
        ids = {
            "sales": f"sales-{suffix}",
            "sales_cash": f"sales-cash-{suffix}",
            "alpha_payment": payments["alpha"].id,
            "alpha_party_id": party_ids["alpha"],
            "alpha_document_no": payments["alpha"].document_no,
            "alpha_party_name": payments["alpha"].party_name,
            "beta_document_no": payments["beta"].document_no,
            "beta_party_id": party_ids["beta"],
            "beta_party_name": payments["beta"].party_name,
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


def test_candidates_reject_sales_reader_without_cash(candidates_scope_scenario):
    """Sales permission alone cannot read payment balances."""
    app, ids = candidates_scope_scenario
    client = _authenticated_client(app, ids["sales"])

    response = client.get(f"{PATH}?company=alpha&party_type=customer&party_id={ids['alpha_party_id']}")

    assert response.status_code == 403
    body = response.get_data(as_text=True)
    assert ids["alpha_document_no"] not in body
    assert ids["alpha_party_id"] not in body
    assert ids["alpha_party_name"] not in body
    assert "987.65" not in body


def test_reconciliation_screen_defaults_to_cash_accessible_company(candidates_scope_scenario):
    """The screen preselects an authorized company and ignores an out-of-scope request."""
    app, ids = candidates_scope_scenario
    client = _authenticated_client(app, ids["sales_cash"])

    response = client.get("/cash_management/payment-reconciliation?company=beta")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'paymentReconciliation("alpha")' in body
    assert 'value="alpha"' in body
    assert 'syncModel: "criteria.party_id"' in body
    assert "criteria.party_id = selectedValue" in body
    assert 'syncModel: "criteria.currency"' in body
    assert "criteria.currency = selectedValue" in body


def test_candidates_accept_reader_with_sales_and_cash(candidates_scope_scenario):
    """Sales plus cash keeps the candidates endpoint available."""
    app, ids = candidates_scope_scenario
    client = _authenticated_client(app, ids["sales_cash"])

    response = client.get(f"{PATH}?company=alpha&party_type=customer&party_id={ids['alpha_party_id']}")

    assert response.status_code == 200
    assert response.get_json() == {
        "documents": [],
        "payments": [
            {
                "payment_id": ids["alpha_payment"],
                "document_no": ids["alpha_document_no"],
                "payment_type": "receive",
                "posting_date": "2026-05-15",
                "party_type": "customer",
                "party_id": ids["alpha_party_id"],
                "party_name": ids["alpha_party_name"],
                "company": "alpha",
                "currency": "NIO",
                "unallocated_amount": "987.65000000",
            }
        ],
    }


def test_candidates_reject_company_outside_scope(candidates_scope_scenario):
    """An explicit company outside the cash scope is refused."""
    app, ids = candidates_scope_scenario
    client = _authenticated_client(app, ids["sales_cash"])

    response = client.get(f"{PATH}?company=beta&party_type=customer&party_id={ids['beta_party_id']}")

    assert response.status_code == 403
    body = response.get_data(as_text=True)
    assert ids["beta_document_no"] not in body
    assert ids["beta_party_id"] not in body
    assert ids["beta_party_name"] not in body
    assert "987.65" not in body
