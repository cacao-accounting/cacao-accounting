# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William JosǸ Moreno Reyes

"""#2040: el Smart Select de cuentas bancarias expone la moneda en primer nivel."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import Bank, BankAccount, database


def test_search_select_de_banco_expone_currency_en_la_opcion(app, authenticated_client, entorno_contable):
    """La opción HTTP incluye valor, etiqueta y moneda para el selector bancario."""
    del entorno_contable
    suffix = uuid4().hex[:6]
    account_no = f"API-{suffix}"
    with app.app_context():
        bank = Bank(name=f"Banco API {suffix}")
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name="Cuenta API",
            account_no=account_no,
            currency="USD",
            is_active=True,
        )
        database.session.add(account)
        database.session.commit()
        account_id, bank_id = account.id, bank.id

    try:
        response = authenticated_client("admin").get(
            "/api/search-select",
            query_string={"doctype": "bank_account", "q": account_no},
        )

        assert response.status_code == 200, response.get_json()
        results = response.get_json()["results"]
        option = next(item for item in results if item["value"] == account_id)
        assert option["label"] == f"Cuenta API {account_no}"
        assert option["currency"] == "USD"
    finally:
        with app.app_context():
            database.session.execute(database.delete(BankAccount).where(BankAccount.id == account_id))
            database.session.execute(database.delete(Bank).where(Bank.id == bank_id))
            database.session.commit()
