# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1979: una cuenta bancaria no acepta monedas inactivas."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.contabilidad import auxiliares
from cacao_accounting.database import Bank, BankAccount, Currency, database


def _banco() -> str:
    banco = Bank(name=f"Banco QA {uuid4().hex[:6]}")
    database.session.add(banco)
    database.session.commit()
    return banco.id


def _post_bank_account(client, bank_id: str, currency: str):
    """Submit a complete bank-account form through the authenticated route."""
    suffix = uuid4().hex[:8]
    return client.post(
        "/cash_management/bank-account/new",
        data={
            "bank_id": bank_id,
            "company": "cacao",
            "account_name": f"Cuenta {suffix}",
            "account_no": f"BCV-{suffix}",
            "iban": "",
            "currency": currency,
            "gl_account_id": "",
        },
    )


def test_moneda_inactiva_se_rechaza(app, authenticated_client, monkeypatch):
    """The POST rechecks currency activity after a stale choice was rendered."""
    with app.app_context():
        currency = f"OFF{uuid4().hex[:4]}"
        database.session.add(Currency(code=currency, name="Temporal", decimals=2, active=True))
        database.session.commit()
        banco_id = _banco()
        rows_before = database.session.query(BankAccount).count()

    original_choices = auxiliares.obtener_lista_monedas_activas

    def stale_active_choices():
        choices = original_choices()
        database.session.execute(database.update(Currency).where(Currency.code == currency).values(active=False))
        database.session.commit()
        return choices

    monkeypatch.setattr(auxiliares, "obtener_lista_monedas_activas", stale_active_choices)
    response = _post_bank_account(authenticated_client("admin"), banco_id, currency)

    assert response.status_code == 200
    assert "La moneda seleccionada no está activa." in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.query(BankAccount).count() == rows_before


def test_moneda_activa_se_acepta(app, authenticated_client):
    """The bank-account form persists an account using an active currency."""
    with app.app_context():
        currency = f"NI{uuid4().hex[:4]}"
        database.session.add(Currency(code=currency, name="Temporal", decimals=2, active=True, default=False))
        database.session.commit()
        banco_id = _banco()

    response = _post_bank_account(authenticated_client("admin"), banco_id, currency)

    assert response.status_code == 302
    with app.app_context():
        account = database.session.query(BankAccount).filter_by(bank_id=banco_id).one()
        assert account.company == "cacao"
        assert account.currency == currency
