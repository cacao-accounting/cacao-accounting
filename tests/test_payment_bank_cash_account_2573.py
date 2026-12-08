# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2573: pagos seleccionan cuentas bancarias/cajas, no cuentas GL sueltas.

Cubre el tipo de cuenta (banco/caja), el filtro del selector, la moneda
obligatoria y los defaults de serie/chequera mapeados desde la cuenta.
"""

from __future__ import annotations

import json
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    BankAccountNumberingConfig,
    Currency,
    ExternalCounter,
    NamingSeries,
    Party,
    Sequence,
    SeriesSequenceMap,
    User,
    database,
)


def _client(env):
    """Autentica al administrador del escenario aislado."""
    client = env.app.test_client()
    with env.app.app_context():
        admin_id = database.session.execute(select(User).filter_by(user="admin")).scalar_one().id
    with client.session_transaction() as session:
        session["_user_id"] = str(admin_id)
        session["_fresh"] = True
    return client


def _seed_accounts(env):
    """Crea una cuenta bancaria y una caja con serie/chequera mapeadas."""
    suffix = uuid4().hex[:6].upper()
    with env.app.app_context():
        bank = Bank(name=f"Banco Pay {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        bank_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        cash_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
        series = NamingSeries(
            name=f"Pago banco {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"PAG-{suffix}-",
            is_active=True,
        )
        counter = ExternalCounter(
            company="cacao",
            name=f"Chequera {suffix}",
            counter_type="checkbook",
            prefix=f"CHK-{suffix}-",
            last_used=0,
            padding=4,
            is_active=True,
            naming_series_id=None,
        )
        database.session.add_all([series, counter])
        database.session.flush()
        bank_account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_kind="bank",
            account_name=f"Cuenta banco {suffix}",
            account_no=f"BNK-{suffix}",
            currency="NIO",
            gl_account_id=bank_gl.id,
            default_naming_series_id=series.id,
            default_external_counter_id=counter.id,
            is_active=True,
        )
        cash_series = NamingSeries(
            name=f"Pago caja {suffix}",
            entity_type="bank_payment",
            company="cacao",
            prefix_template=f"CAJ-{suffix}-",
            is_active=True,
        )
        cash_sequence = Sequence(name=f"Secuencia caja {suffix}")
        database.session.add_all([cash_series, cash_sequence])
        database.session.flush()
        database.session.add(SeriesSequenceMap(naming_series_id=cash_series.id, sequence_id=cash_sequence.id, priority=0))
        cash_account = BankAccount(
            bank_id=None,
            company="cacao",
            account_kind="cash",
            account_name=f"Caja {suffix}",
            account_no=f"CAJ-{suffix}",
            currency="NIO",
            gl_account_id=cash_gl.id,
            is_active=True,
        )
        database.session.add_all([bank_account, cash_account])
        database.session.flush()
        database.session.add(
            BankAccountNumberingConfig(
                bank_account_id=bank_account.id,
                payment_type="pay",
                naming_series_id=series.id,
                use_external_counter=True,
                external_counter_id=counter.id,
            )
        )
        database.session.add(
            BankAccountNumberingConfig(
                bank_account_id=cash_account.id,
                payment_type="pay",
                naming_series_id=cash_series.id,
                use_external_counter=False,
            )
        )
        database.session.commit()
        cash_series_id = cash_series.id
        return {
            "bank_id": bank.id,
            "bank_account_id": bank_account.id,
            "cash_account_id": cash_account.id,
            "series_id": series.id,
            "cash_series_id": cash_series_id,
            "counter_id": counter.id,
            "suffix": suffix,
        }


def test_selector_filtra_tipo_y_expone_serie_y_chequera(entorno_contable_aislado):
    """El selector de banco separa caja/banco y entrega los defaults del mapeo."""
    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    client = _client(env)

    bank_response = client.get(
        "/api/search-select",
        query_string={
            "doctype": "bank_account",
            "q": f"BNK-{ids['suffix']}",
            "company": "cacao",
            "currency": "NIO",
            "payment_type": "pay",
            "account_kind": "bank",
            "is_active": "True",
        },
    )
    assert bank_response.status_code == 200, bank_response.get_json()
    bank_results = bank_response.get_json()["results"]
    bank_option = next(item for item in bank_results if item["value"] == ids["bank_account_id"])
    assert bank_option["payment_naming_series_id"] == ids["series_id"]
    assert bank_option["payment_external_counter_id"] == ids["counter_id"]
    assert bank_option["payment_external_number"].startswith(f"CHK-{ids['suffix']}-")

    cash_response = client.get(
        "/api/search-select",
        query_string={
            "doctype": "bank_account",
            "q": f"CAJ-{ids['suffix']}",
            "company": "cacao",
            "account_kind": "cash",
            "is_active": "True",
        },
    )
    assert cash_response.status_code == 200
    cash_results = cash_response.get_json()["results"]
    assert [item["value"] for item in cash_results] == [ids["cash_account_id"]]


def test_pago_rechaza_tipo_de_cuenta_incorrecto(entorno_contable_aislado):
    """Una caja no puede usarse como cuenta de cheque y viceversa."""
    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    with env.app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id
    payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": ids["cash_account_id"],
        "posting_date": "2026-05-15",
        "paid_amount": "10",
        "currency": "NIO",
        "mode_of_payment": "check",
        "party_type": "supplier",
        "party_id": supplier_id,
        "lines": [],
    }
    response = _client(env).post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})

    assert response.status_code == 200
    assert "El tipo de cuenta seleccionada no corresponde al modo de pago." in response.get_data(as_text=True)


def test_pago_exige_moneda_explicita(entorno_contable_aislado):
    """La moneda no se infiere desde la cuenta bancaria seleccionada."""
    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    with env.app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id
    payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": ids["bank_account_id"],
        "posting_date": "2026-05-15",
        "paid_amount": "10",
        "mode_of_payment": "check",
        "party_type": "supplier",
        "party_id": supplier_id,
        "lines": [],
    }
    response = _client(env).post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})

    assert response.status_code == 200
    assert "La moneda del pago es obligatoria." in response.get_data(as_text=True)


def test_caja_se_crea_sin_banco_y_banco_sin_banco_se_rechaza(entorno_contable_aislado):
    """La caja no exige banco; la cuenta bancaria sí."""
    env = entorno_contable_aislado
    client = _client(env)
    with env.app.app_context():
        cash_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
        cash_gl_id = cash_gl.id
        suffix = uuid4().hex[:6].upper()
        if database.session.execute(select(Currency).filter_by(code="NIO")).scalar_one_or_none() is None:
            database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
            database.session.commit()

    cash_response = client.post(
        "/cash_management/bank-account/new",
        data={
            "bank_id": "",
            "company": "cacao",
            "account_kind": "cash",
            "account_name": f"Caja HTTP {suffix}",
            "account_no": f"CAJA-{suffix}",
            "iban": "",
            "currency": "NIO",
            "gl_account_id": cash_gl_id,
            "default_naming_series_id": "",
            "default_external_counter_id": "",
        },
    )
    assert cash_response.status_code == 302
    with env.app.app_context():
        created = database.session.execute(select(BankAccount).filter_by(account_no=f"CAJA-{suffix}")).scalar_one()
        assert created.account_kind == "cash"
        assert created.bank_id is None

    bank_response = client.post(
        "/cash_management/bank-account/new",
        data={
            "bank_id": "",
            "company": "cacao",
            "account_kind": "bank",
            "account_name": f"Banco HTTP {suffix}",
            "account_no": f"BANCO-{suffix}",
            "iban": "",
            "currency": "NIO",
            "gl_account_id": cash_gl_id,
            "default_naming_series_id": "",
            "default_external_counter_id": "",
        },
    )
    assert bank_response.status_code == 200
    assert "Seleccione un banco activo." in bank_response.get_data(as_text=True)


def test_varias_cajas_virtuales_comparten_cuenta_gl(entorno_contable_aislado):
    """Varias cajas BankAccount pueden operar sobre una misma cuenta contable."""
    env = entorno_contable_aislado
    client = _client(env)
    suffix = uuid4().hex[:6].upper()
    with env.app.app_context():
        cash_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
        cash_gl_id = cash_gl.id

    for label in ("PRINCIPAL", "SUCURSAL"):
        response = client.post(
            "/cash_management/bank-account/new",
            data={
                "bank_id": "",
                "company": "cacao",
                "account_kind": "cash",
                "account_name": f"Caja virtual {label} {suffix}",
                "account_no": f"CAJA-{label}-{suffix}",
                "iban": "",
                "currency": "NIO",
                "gl_account_id": cash_gl_id,
                "default_naming_series_id": "",
                "default_external_counter_id": "",
            },
        )
        assert response.status_code == 302

    with env.app.app_context():
        boxes = (
            database.session.execute(select(BankAccount).where(BankAccount.account_no.like(f"CAJA-%-{suffix}")))
            .scalars()
            .all()
        )
        assert len(boxes) == 2
        assert {box.account_kind for box in boxes} == {"cash"}
        assert {box.gl_account_id for box in boxes} == {cash_gl_id}


def test_formulario_de_pago_carga_serie_y_chequera_mapeadas(entorno_contable_aislado):
    """Al elegir la cuenta, el formulario aplica serie y contador mapeados."""
    env = entorno_contable_aislado
    _seed_accounts(env)
    response = _client(env).get("/cash_management/payment/new")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'account_kind: function() { return "bank" }' in html
    assert 'account_kind: function() { return "cash" }' in html
    assert 'mode_of_payment: { selector: "#mode_of_payment_val" }' in html
    assert "this.header.naming_series_id = option.payment_naming_series_id || ''" in html
    assert "this.header.external_counter_id = this.header.bank_default_external_counter_id" in html
    assert 'syncModel: "header.external_counter_id"' in html
    assert 'syncLabelModel: "header.external_counter_label"' in html


def test_pago_en_efectivo_usa_cuenta_de_caja(entorno_contable_aislado):
    """Un pago en efectivo se registra contra la caja configurada, no contra una GL suelta."""
    from cacao_accounting.database import PaymentEntry

    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    with env.app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id
    payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": ids["cash_account_id"],
        "posting_date": "2026-05-15",
        "paid_amount": "10",
        "currency": "NIO",
        "mode_of_payment": "cash",
        "party_type": "supplier",
        "party_id": supplier_id,
        "lines": [],
    }
    response = _client(env).post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})

    assert response.status_code == 302
    with env.app.app_context():
        payment = database.session.execute(select(PaymentEntry).filter_by(bank_account_id=ids["cash_account_id"])).scalar_one()
        assert payment.mode_of_payment == "cash"
        assert payment.bank_account_id == ids["cash_account_id"]
