# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1979: una cuenta bancaria no acepta monedas inactivas."""

from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.contabilidad import auxiliares
from cacao_accounting.contabilidad import routes as accounting_routes
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    Currency,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentExternalReference,
    database,
)


def _banco() -> str:
    banco = Bank(name=f"Banco QA {uuid4().hex[:6]}")
    database.session.add(banco)
    database.session.commit()
    return banco.id


def _post_bank_account(client, bank_id: str, currency: str, gl_account_id: str | None = None, account_kind: str = "bank"):
    """Submit a complete bank-account form through the authenticated route."""
    suffix = uuid4().hex[:8]
    return client.post(
        "/cash_management/bank-account/new",
        data={
            "bank_id": bank_id,
            "company": "cacao",
            "account_kind": account_kind,
            "account_name": f"Cuenta {suffix}",
            "account_no": f"BCV-{suffix}",
            "iban": "",
            "currency": currency,
            "gl_account_id": gl_account_id or "",
            "default_naming_series_id": "",
            "default_external_counter_id": "",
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


@pytest.mark.usefixtures("entorno_contable")
@pytest.mark.parametrize("desktop", [True, False], ids=["desktop", "cloud-sqlite"])
def test_cuenta_gl_bancaria_configura_moneda_y_se_vincula_por_http(app, authenticated_client, monkeypatch, desktop):
    """The accounting UI can create a bank GL account usable by cash management."""
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", desktop)
    monkeypatch.setitem(app.config, "INTERNAL_CONTROLS_ENFORCE", True)
    suffix = uuid4().hex[:8].upper()
    currency = "NIO"
    account_code = f"9{suffix[:7]}"
    with app.app_context():
        existing_currency = database.session.execute(database.select(Currency).filter_by(code=currency)).scalar_one_or_none()
        if existing_currency is None:
            database.session.add(Currency(code=currency, name="Córdoba", decimals=2, active=True, default=True))
            database.session.commit()
        bank_id = _banco()
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = str(supplier.id)
        canonical_supplier_name = supplier.fiscal_name or supplier.name

    client = authenticated_client("admin")
    response = client.post(
        "/accounting/account/new",
        data={
            "entidad": "cacao",
            "code": account_code,
            "name": f"Banco GL {suffix}",
            "clasificacion": "activo",
            "account_type": "bank",
            "currency": currency,
            "activo": "y",
            "grupo": "",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        account = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code=account_code)).scalar_one()
        account_id = str(account.id)
        assert account.currency == currency

    response = _post_bank_account(client, bank_id, currency, account_id)

    assert response.status_code == 302
    with app.app_context():
        bank_account = database.session.execute(database.select(BankAccount).filter_by(bank_id=bank_id)).scalar_one()
        assert bank_account.gl_account_id == account_id
        assert bank_account.currency == account.currency == currency
        bank_account_id = str(bank_account.id)

    response = client.post(
        "/cash_management/payment/new",
        data={
            "payment_payload": json.dumps(
                {
                    "payment_type": "pay",
                    "company": "cacao",
                    "bank_account_id": bank_account_id,
                    "mode_of_payment": "transfer",
                    "currency": currency,
                    "posting_date": "2026-05-20",
                    "paid_amount": "25",
                    "party_type": "supplier",
                    "party_id": supplier_id,
                    "party_name": "Nombre manipulado",
                    "advance_mode": True,
                    "external_reference": "REF-2573",
                    "lines": [],
                }
            )
        },
    )

    assert response.status_code == 302
    with app.app_context():
        payment = database.session.execute(
            database.select(PaymentEntry).filter_by(bank_account_id=bank_account_id)
        ).scalar_one()
        assert payment.docstatus == 0
        assert payment.currency == currency
        assert payment.party_name == canonical_supplier_name
        assert payment.is_advance is True
        assert payment.unallocated_amount == Decimal("25")
        reference = database.session.execute(
            database.select(PaymentExternalReference).filter_by(payment_id=payment.id, version=1)
        ).scalar_one()
        assert reference.external_reference == "REF-2573"


def test_edicion_de_cuenta_sin_uso_configura_moneda_activa(app, authenticated_client):
    """An unused GL account can receive its active currency from the edit form."""
    suffix = uuid4().hex[:8].upper()
    code = f"7{suffix[:7]}"
    client = authenticated_client("admin")
    response = client.post(
        "/accounting/account/new",
        data={
            "entidad": "cacao",
            "code": code,
            "name": "Cuenta sin moneda",
            "clasificacion": "activo",
            "account_type": "bank",
            "activo": "y",
            "grupo": "",
        },
    )
    assert response.status_code == 302

    with app.app_context():
        account = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code=code)).scalar_one()
        account_id = str(account.id)
        assert account.currency is None

    response = client.post(
        f"/accounting/account/{account_id}/edit",
        data={
            "entidad": "cacao",
            "code": code,
            "name": "Cuenta con moneda",
            "clasificacion": "activo",
            "account_type": "bank",
            "currency": "NIO",
            "activo": "y",
            "grupo": "",
            "padre": "",
        },
    )

    assert response.status_code == 302, response.get_data(as_text=True)[-2500:]
    with app.app_context():
        account = database.session.get(Accounts, account_id)
        assert account is not None
        assert account.currency == "NIO"


def test_alta_cuenta_gl_revalida_moneda_si_se_desactiva_tras_cargar_choices(app, authenticated_client, monkeypatch):
    """The account form rejects a currency deactivated between choices and commit."""
    suffix = uuid4().hex[:8].upper()
    currency = f"ST{suffix[:4]}"
    code = f"6{suffix[:7]}"
    with app.app_context():
        database.session.add(Currency(code=currency, name="Moneda temporal", decimals=2, active=True))
        database.session.commit()

    original_choices = accounting_routes.obtener_lista_monedas_activas

    def stale_active_choices():
        choices = original_choices()
        database.session.execute(database.update(Currency).where(Currency.code == currency).values(active=False))
        database.session.commit()
        return choices

    monkeypatch.setattr(accounting_routes, "obtener_lista_monedas_activas", stale_active_choices)
    response = authenticated_client("admin").post(
        "/accounting/account/new",
        data={
            "entidad": "cacao",
            "code": code,
            "name": "Cuenta con moneda obsoleta",
            "clasificacion": "activo",
            "account_type": "bank",
            "currency": currency,
            "activo": "y",
            "grupo": "",
        },
    )

    assert response.status_code == 200
    assert "La moneda indicada esta inactiva." in response.get_data(as_text=True)
    with app.app_context():
        assert (
            database.session.execute(database.select(Accounts).filter_by(entity="cacao", code=code)).scalar_one_or_none()
            is None
        )


def test_edicion_conserva_moneda_actual_inactiva(app, authenticated_client):
    """Editing other account fields does not clear a pre-existing inactive currency."""
    suffix = uuid4().hex[:8].upper()
    code = f"5{suffix[:7]}"
    currency = f"IN{suffix[:4]}"
    with app.app_context():
        database.session.add(Currency(code=currency, name="Moneda inactiva", decimals=2, active=False))
        database.session.flush()
        account = Accounts(
            entity="cacao",
            code=code,
            name="Cuenta existente",
            classification="activo",
            account_type="bank",
            currency=currency,
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.commit()
        account_id = str(account.id)

    response = authenticated_client("admin").post(
        f"/accounting/account/{account_id}/edit",
        data={
            "entidad": "cacao",
            "code": code,
            "name": "Cuenta existente revisada",
            "clasificacion": "activo",
            "account_type": "bank",
            "currency": currency,
            "activo": "y",
            "grupo": "",
            "padre": "",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        account = database.session.get(Accounts, account_id)
        assert account is not None
        assert account.name == "Cuenta existente revisada"
        assert account.currency == currency


def test_edicion_de_cuenta_rechaza_cambiar_moneda_tras_vincular_banco(app, authenticated_client):
    """Changing a linked account currency cannot invalidate bank mapping or history."""
    suffix = uuid4().hex[:8].upper()
    code = f"8{suffix[:7]}"
    with app.app_context():
        currency = database.session.execute(database.select(Currency).filter_by(code="NIO")).scalar_one()
        other_currency = database.session.execute(database.select(Currency).filter_by(code="USD")).scalar_one()
        other_currency_code = str(other_currency.code)
        account = Accounts(
            entity="cacao",
            code=code,
            name="Cuenta bancaria protegida",
            classification="activo",
            account_type="bank",
            currency=currency.code,
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
        bank_id = _banco()
        account_id = str(account.id)
        database.session.commit()

    client = authenticated_client("admin")
    linked = _post_bank_account(client, bank_id, "NIO", account_id)
    assert linked.status_code == 302

    response = client.post(
        f"/accounting/account/{account_id}/edit",
        data={
            "entidad": "cacao",
            "code": code,
            "name": "Cuenta bancaria protegida",
            "clasificacion": "activo",
            "account_type": "bank",
            "currency": other_currency_code,
            "activo": "y",
            "grupo": "",
            "padre": "",
        },
    )

    assert response.status_code == 200
    assert "No se puede cambiar la moneda de una cuenta" in response.get_data(as_text=True)
    with app.app_context():
        account = database.session.get(Accounts, account_id)
        assert account is not None
        assert account.currency == "NIO"
        assert database.session.query(GLEntry).filter_by(account_id=account_id).count() == 0
