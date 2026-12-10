# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Security regression for stored Payment Entry selector labels (#2573)."""

from __future__ import annotations

import json
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    Entity,
    ExternalCounter,
    NamingSeries,
    Party,
    User,
    database,
)


def _seed_labels(env, malicious_label: str) -> dict[str, str]:
    """Create stored labels reachable through the rejected payment draft."""
    suffix = uuid4().hex[:8]
    with env.app.app_context():
        company = database.session.execute(select(Entity).filter_by(code="cacao")).scalar_one()
        company.name = malicious_label
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        supplier.name = malicious_label
        bank_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        bank = Bank(name=f"Banco {suffix}", is_active=True)
        series = NamingSeries(
            name=malicious_label,
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"PAY-{suffix}-",
            is_active=True,
        )
        counter = ExternalCounter(
            company="cacao",
            name=malicious_label,
            counter_type="checkbook",
            prefix=f"CHK-{suffix}-",
            last_used=0,
            padding=4,
            is_active=True,
        )
        database.session.add_all([bank, series, counter])
        database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_kind="bank",
            account_name=malicious_label,
            account_no=f"BNK-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.commit()
        return {
            "bank_account_id": str(bank_account.id),
            "series_id": str(series.id),
            "counter_id": str(counter.id),
            "party_id": str(supplier.id),
        }


def _authenticated_client(env):
    """Authenticate the environment administrator for the payment form."""
    client = env.app.test_client()
    with env.app.app_context():
        admin_id = database.session.execute(select(User).filter_by(user="admin")).scalar_one().id
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True
    return client


def test_formulario_serializa_etiquetas_guardadas_como_json_seguro(entorno_contable_aislado):
    """Stored labels with quotes cannot escape the payment form's x-data values."""
    env = entorno_contable_aislado
    malicious_label = "x');alert(1);//<img src=x onerror=alert(1)>"
    ids = _seed_labels(env, malicious_label)
    payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": ids["bank_account_id"],
        "posting_date": "2026-05-15",
        "paid_amount": "10",
        "currency": "NIO",
        "mode_of_payment": "invalid",
        "party_type": "supplier",
        "party_id": ids["party_id"],
        "naming_series_id": ids["series_id"],
        "external_counter_id": ids["counter_id"],
        "lines": [],
    }
    response = _authenticated_client(env).post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    safe_marker = "x" + chr(92) + "u0027);alert(1);//" + chr(92) + "u003cimg"
    assert safe_marker in html
    assert "x');alert(1);//<img" not in html
