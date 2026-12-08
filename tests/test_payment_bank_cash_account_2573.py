# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2573: pagos seleccionan cuentas bancarias/cajas, no cuentas GL sueltas.

Cubre el tipo de cuenta (banco/caja), el filtro del selector, la moneda
obligatoria y los defaults de serie/chequera mapeados desde la cuenta.
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import (
    Accounts,
    AccountingPeriod,
    Bank,
    BankAccount,
    BankAccountNumberingConfig,
    Currency,
    ExternalCounter,
    Entity,
    NamingSeries,
    Party,
    Modules,
    Roles,
    RolesAccess,
    RolesUser,
    Sequence,
    SeriesExternalCounterMap,
    SeriesSequenceMap,
    User,
    UserCompanyAccess,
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


def _treasury_client(env, *, can_create: bool = True):
    """Authenticate a Treasury-only user with company-scoped access."""
    suffix = uuid4().hex[:8]
    user_id = f"cash-payment-{suffix}"
    with env.app.app_context():
        module = database.session.execute(select(Modules).filter_by(module="cash")).scalar_one()
        user = User(
            id=user_id,
            user=user_id,
            name="Operador de Tesorería",
            password=b"unused",
            active=True,
            classification="user",
            company="cacao",
        )
        role = Roles(name=f"cash-payment-role-{suffix}", note="Prueba de Tesorería")
        database.session.add_all([user, role])
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(
                    rol_id=role.id,
                    module_id=module.id,
                    access=True,
                    view=True,
                    create=can_create,
                    edit=True,
                    approve=True,
                ),
                RolesUser(user_id=user_id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=user_id, company_code="cacao"),
            ]
        )
        database.session.commit()
        auth_version = user.auth_version

    client = env.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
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


def test_selector_de_chequera_marca_la_configurada_sin_consumir_numero(entorno_contable_aislado):
    """La chequera configurada sigue elegible por cuenta aunque no tenga mapa directo de serie."""
    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    response = _client(env).get(
        "/api/search-select",
        query_string={
            "doctype": "external_counter",
            "q": f"{ids['suffix']}",
            "company": "cacao",
            "counter_type": "checkbook",
            "is_active": "True",
            "naming_series_id": ids["series_id"],
            "bank_account_id": ids["bank_account_id"],
            "mode_of_payment": "check",
            "payment_method": "check",
            "payment_type": "pay",
            "party_type": "supplier",
        },
    )

    assert response.status_code == 200, response.get_json()
    options = response.get_json()["results"]
    selected = next(option for option in options if option["value"] == ids["counter_id"])
    assert selected["is_default"] is True
    assert selected["next_suggested_formatted"] == f"CHK-{ids['suffix']}-0001"
    with env.app.app_context():
        counter = database.session.get(ExternalCounter, ids["counter_id"])
        assert counter is not None
        assert counter.last_used == 0


def test_selector_de_chequera_respeta_mapeo_condicional_de_serie(entorno_contable_aislado):
    """A checkbook mapped through the series context is selectable only for that context."""
    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    with env.app.app_context():
        mapped_counter = ExternalCounter(
            company="cacao",
            name=f"Chequera mapeada {ids['suffix']}",
            counter_type="checkbook",
            prefix=f"MAP-{ids['suffix']}-",
            last_used=0,
            padding=4,
            is_active=True,
            naming_series_id=None,
        )
        database.session.add(mapped_counter)
        database.session.flush()
        database.session.add(
            SeriesExternalCounterMap(
                naming_series_id=ids["series_id"],
                external_counter_id=mapped_counter.id,
                condition_json=json.dumps(
                    {
                        "mode_of_payment": "check",
                        "payment_type": "pay",
                        "party_type": "supplier",
                        "bank_account_id": ids["bank_account_id"],
                    }
                ),
            )
        )
        mapped_counter_id = mapped_counter.id
        database.session.commit()

    client = _client(env)
    common = {
        "doctype": "external_counter",
        "company": "cacao",
        "counter_type": "checkbook",
        "is_active": "True",
        "naming_series_id": ids["series_id"],
        "bank_account_id": ids["bank_account_id"],
        "mode_of_payment": "check",
        "payment_method": "check",
        "payment_type": "pay",
    }
    matching = client.get(
        "/api/search-select",
        query_string={**common, "q": f"{ids['suffix']}", "party_type": "supplier"},
    )
    nonmatching = client.get(
        "/api/search-select",
        query_string={**common, "q": f"{ids['suffix']}", "party_type": "customer"},
    )

    assert matching.status_code == 200, matching.get_json()
    assert nonmatching.status_code == 200, nonmatching.get_json()
    assert any(option["value"] == mapped_counter_id for option in matching.get_json()["results"])
    assert all(option["value"] != mapped_counter_id for option in nonmatching.get_json()["results"])


def test_selector_cubre_direccion_medio_y_moneda_sin_cuentas_incompatibles(entorno_contable_aislado):
    """The selector matrix keeps cash/bank and currency options within the requested context."""
    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    suffix = ids["suffix"]
    with env.app.app_context():
        bank_gl = Accounts(
            entity="cacao",
            code=f"98{suffix}",
            name=f"Banco USD {suffix}",
            classification="asset",
            account_type="bank",
            active=True,
            enabled=True,
            group=False,
            currency="USD",
        )
        cash_gl = Accounts(
            entity="cacao",
            code=f"97{suffix}",
            name=f"Caja USD {suffix}",
            classification="asset",
            account_type="cash",
            active=True,
            enabled=True,
            group=False,
            currency="USD",
        )
        database.session.add_all([bank_gl, cash_gl])
        database.session.flush()
        if database.session.execute(select(Currency).filter_by(code="USD")).scalar_one_or_none() is None:
            database.session.add(Currency(code="USD", name="Dólar", decimals=2, active=True, default=False))
        bank = database.session.get(Bank, ids["bank_id"])
        assert bank is not None
        usd_account_ids = {"bank": set(), "cash": set()}
        for kind, gl_account, abbreviation in (("bank", bank_gl, "BNK"), ("cash", cash_gl, "CAJ")):
            account = BankAccount(
                bank_id=bank.id if kind == "bank" else None,
                company="cacao",
                account_kind=kind,
                account_name=f"{abbreviation} USD {suffix}",
                account_no=f"{abbreviation}-USD-{suffix}",
                currency="USD",
                gl_account_id=gl_account.id,
                is_active=True,
            )
            database.session.add(account)
            database.session.flush()
            usd_account_ids[kind].add(account.id)
        invalid_gl_options = (
            ("inactive", "bank", "NIO", False, True, False),
            ("disabled", "bank", "NIO", True, False, False),
            ("group", "bank", "NIO", True, True, True),
            ("wrong-kind", "cash", "NIO", True, True, False),
            ("wrong-currency", "bank", "USD", True, True, False),
        )
        for index, (label, account_type, gl_currency, active, enabled, group) in enumerate(invalid_gl_options):
            invalid_gl = Accounts(
                entity="cacao",
                code=f"96{suffix}{index}",
                name=f"GL inválida {label} {suffix}",
                classification="asset",
                account_type=account_type,
                active=active,
                enabled=enabled,
                group=group,
                currency=gl_currency,
            )
            database.session.add(invalid_gl)
            database.session.flush()
            database.session.add(
                BankAccount(
                    bank_id=bank.id,
                    company="cacao",
                    account_kind="bank",
                    account_name=f"Cuenta inválida {label} {suffix}",
                    account_no=f"BAD-{label}-{suffix}",
                    currency="NIO",
                    gl_account_id=invalid_gl.id,
                    is_active=True,
                )
            )
        database.session.commit()

    client = _client(env)
    for currency in ("NIO", "USD"):
        for payment_type in ("pay", "receive"):
            for mode in ("cash", "check", "transfer"):
                expected_kind = "cash" if mode == "cash" else "bank"
                response = client.get(
                    "/api/search-select",
                    query_string={
                        "doctype": "bank_account",
                        "q": suffix,
                        "company": "cacao",
                        "currency": currency,
                        "payment_type": payment_type,
                        "mode_of_payment": mode,
                        "account_kind": expected_kind,
                        "is_active": "True",
                    },
                )
                assert response.status_code == 200, response.get_json()
                options = response.get_json()["results"]
                assert options
                assert all(option["currency"] == currency for option in options)
                assert all(option["account_kind"] == expected_kind for option in options)
                if currency == "NIO":
                    expected_ids = {ids[f"{expected_kind}_account_id"]}
                else:
                    expected_ids = usd_account_ids[expected_kind]
                assert all(option["value"] in expected_ids for option in options)

    invalid_mode = client.get(
        "/api/search-select",
        query_string={
            "doctype": "bank_account",
            "q": suffix,
            "company": "cacao",
            "currency": "NIO",
            "payment_type": "pay",
            "mode_of_payment": "unrecognized",
            "account_kind": "bank",
            "is_active": "True",
        },
    )
    assert invalid_mode.status_code == 200
    assert invalid_mode.get_json()["results"] == []


def test_pago_rechaza_fecha_en_periodo_cerrado_sin_persistir(entorno_contable_aislado):
    """A payment date in a closed period is rejected before any payment is saved."""
    from cacao_accounting.database import PaymentEntry

    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    with env.app.app_context():
        period = database.session.get(AccountingPeriod, "P2026-05")
        assert period is not None
        period.is_closed = True
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id
        payments_before = database.session.query(PaymentEntry).count()
        database.session.commit()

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

    assert response.status_code == 200
    assert "cerrado" in response.get_data(as_text=True).lower()
    with env.app.app_context():
        assert database.session.query(PaymentEntry).count() == payments_before


def test_tesoreria_consulta_catalogos_requeridos_y_puede_aprobar_pago(entorno_contable_aislado):
    """Treasury-only access is sufficient for payment catalogs and a cash payment lifecycle."""
    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    client = _treasury_client(env)
    with env.app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id

    catalog_queries = [
        {"doctype": "account", "account_type": "cash", "company": "cacao"},
        {"doctype": "naming_series", "company": "cacao", "entity_type": "bank_payment"},
        {
            "doctype": "external_counter",
            "company": "cacao",
            "counter_type": "checkbook",
            "naming_series_id": ids["series_id"],
            "bank_account_id": ids["bank_account_id"],
            "payment_type": "pay",
            "mode_of_payment": "check",
            "payment_method": "check",
            "party_type": "supplier",
        },
        {"doctype": "party", "company": "cacao", "role": "supplier"},
    ]
    for query in catalog_queries:
        response = client.get("/api/search-select", query_string=query)
        assert response.status_code == 200, (query, response.get_json())

    response = client.post(
        "/cash_management/payment/new",
        data={
            "payment_payload": json.dumps(
                {
                    "payment_type": "pay",
                    "company": "cacao",
                    "bank_account_id": ids["cash_account_id"],
                    "mode_of_payment": "cash",
                    "currency": "NIO",
                    "posting_date": "2026-05-15",
                    "paid_amount": "10",
                    "party_type": "supplier",
                    "party_id": supplier_id,
                    "lines": [],
                }
            )
        },
    )
    assert response.status_code == 302, response.get_data(as_text=True)
    payment_id = response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
    approval = client.post(f"/cash_management/payment/{payment_id}/submit")
    assert approval.status_code == 302, approval.get_data(as_text=True)

    with env.app.app_context():
        from cacao_accounting.database import PaymentEntry

        payment = database.session.get(PaymentEntry, payment_id)
        assert payment is not None
        assert payment.docstatus == 1
        assert payment.mode_of_payment == "cash"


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


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("invalid_mode", "La forma de pago no es válida."),
        ("missing_account", "La cuenta es obligatoria."),
        ("missing_date", "La fecha del pago es obligatoria."),
        ("zero_amount", "El monto del pago debe ser mayor que cero."),
        ("inactive_currency", "La moneda seleccionada no existe o está inactiva."),
        ("missing_bank_account", "La cuenta seleccionada no existe."),
        ("wrong_account_company", "La cuenta seleccionada no pertenece a la misma compañía del pago."),
        ("inactive_bank_account", "La cuenta seleccionada está inactiva."),
        ("currency_mismatch", "La moneda de la cuenta seleccionada debe coincidir con la moneda del pago."),
        ("invalid_gl", "La cuenta seleccionada debe tener una cuenta GL activa"),
        ("wrong_party_role", "El tercero seleccionado no está activo o no tiene el rol indicado."),
    ],
)
def test_payload_de_pago_invalido_se_rechaza_sin_persistir(entorno_contable_aislado, case, message):
    """Invalid payment context and account payloads fail before creating evidence."""
    from cacao_accounting.database import PaymentEntry

    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    with env.app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id
        if case == "inactive_currency":
            database.session.add(Currency(code="OFF", name="Inactiva", decimals=2, active=False, default=False))
        if case == "wrong_account_company":
            database.session.add(
                Entity(
                    code="external",
                    name="Empresa externa",
                    company_name="Empresa externa SA",
                    tax_id="EXTERNAL-2573",
                    currency="NIO",
                    enabled=True,
                )
            )
            database.session.flush()
            foreign_account = BankAccount(
                bank_id=None,
                company="external",
                account_kind="cash",
                account_name="Caja ajena",
                account_no=f"CAJA-AJENA-{ids['suffix']}",
                currency="NIO",
                gl_account_id=database.session.execute(select(Accounts).filter_by(entity="cacao", code="1101"))
                .scalar_one()
                .id,
                is_active=True,
            )
            database.session.add(foreign_account)
            database.session.flush()
            ids["foreign_account_id"] = foreign_account.id
        if case == "inactive_bank_account":
            account = database.session.get(BankAccount, ids["cash_account_id"])
            assert account is not None
            account.is_active = False
        if case == "invalid_gl":
            account = database.session.get(BankAccount, ids["cash_account_id"])
            assert account is not None
            account.gl_account_id = None
        if case == "wrong_party_role":
            supplier.is_customer = False
        payments_before = database.session.query(PaymentEntry).count()
        database.session.commit()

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
    match case:
        case "invalid_mode":
            payload["mode_of_payment"] = "bank-note"
        case "missing_account":
            payload["bank_account_id"] = ""
        case "missing_date":
            payload["posting_date"] = ""
        case "zero_amount":
            payload["paid_amount"] = "0"
        case "inactive_currency":
            payload["currency"] = "OFF"
        case "missing_bank_account":
            payload["bank_account_id"] = f"missing-{uuid4().hex}"
        case "wrong_account_company":
            payload["bank_account_id"] = ids["foreign_account_id"]
        case "inactive_bank_account":
            pass
        case "currency_mismatch":
            payload["currency"] = "USD"
        case "invalid_gl":
            pass
        case "wrong_party_role":
            payload["party_type"] = "customer"

    response = _client(env).post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})

    assert response.status_code == 200
    assert message in response.get_data(as_text=True)
    with env.app.app_context():
        assert database.session.query(PaymentEntry).count() == payments_before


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


def test_error_de_pago_repuebla_el_borrador_en_el_formulario(entorno_contable_aislado):
    """Un rechazo conserva los datos visibles para corregir y reenviar el pago."""
    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": ids["bank_account_id"],
        "posting_date": "2026-05-15",
        "paid_amount": "23.45",
        "currency": "USD",
        "mode_of_payment": "check",
        "party_type": "supplier",
        "party_id": "PRV001",
        "external_reference": "REF-BORRADOR-2573",
        "reference_no": "CHK-BORRADOR-2573",
        "remarks": "Conservar este comentario",
        "lines": [],
    }

    response = _client(env).post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "payment_type: config.initial.payment_type || 'receive'" in html
    assert '"posting_date": "2026-05-15"' in html
    assert '"paid_amount": "23.45"' in html
    assert '"external_reference": "REF-BORRADOR-2573"' in html
    assert '"reference_no": "CHK-BORRADOR-2573"' in html
    assert "Conservar este comentario" in html
    assert ids["bank_account_id"] in html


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


def test_cheque_recibido_no_consumo_chequera_propia(entorno_contable_aislado):
    """A received third-party check does not consume the company's checkbook."""
    from cacao_accounting.database import PaymentEntry

    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    with env.app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        receipt_series = NamingSeries(
            name=f"Recibo cheque {ids['suffix']}",
            entity_type="bank_receipt",
            company="cacao",
            prefix_template=f"REC-{ids['suffix']}-",
            is_active=True,
        )
        receipt_sequence = Sequence(name=f"Secuencia recibo cheque {ids['suffix']}")
        database.session.add_all([receipt_series, receipt_sequence])
        database.session.flush()
        database.session.add(SeriesSequenceMap(naming_series_id=receipt_series.id, sequence_id=receipt_sequence.id))
        bank_account = database.session.get(BankAccount, ids["bank_account_id"])
        assert bank_account is not None
        bank_account.default_naming_series_id = receipt_series.id
        counter = database.session.get(ExternalCounter, ids["counter_id"])
        assert counter is not None
        last_used_before = counter.last_used
        customer_id = customer.id
        database.session.commit()

    payload = {
        "payment_type": "receive",
        "company": "cacao",
        "bank_account_id": ids["bank_account_id"],
        "posting_date": "2026-05-15",
        "paid_amount": "10",
        "currency": "NIO",
        "mode_of_payment": "check",
        "party_type": "customer",
        "party_id": customer_id,
        "external_number": "CHEQUE-TERCERO-123",
        "lines": [],
    }
    response = _client(env).post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})

    assert response.status_code == 302, response.get_data(as_text=True)
    with env.app.app_context():
        payment = database.session.execute(select(PaymentEntry).filter_by(payment_type="receive")).scalar_one()
        counter = database.session.get(ExternalCounter, ids["counter_id"])
        assert payment.mode_of_payment == "check"
        assert payment.external_counter_id is None
        assert payment.reference_no == "CHEQUE-TERCERO-123"
        assert counter is not None
        assert counter.last_used == last_used_before


@pytest.mark.parametrize("case", ["configured", "unknown", "disabled"])
def test_pago_por_cheque_revalida_la_chequera_configurada(entorno_contable_aislado, case):
    """Issued checks accept the account's configured checkbook and reject incompatible IDs."""
    from cacao_accounting.database import PaymentEntry

    env = entorno_contable_aislado
    ids = _seed_accounts(env)
    with env.app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_id = supplier.id
        sequence = Sequence(name=f"Secuencia cheque {ids['suffix']}")
        database.session.add(sequence)
        database.session.flush()
        database.session.add(SeriesSequenceMap(naming_series_id=ids["series_id"], sequence_id=sequence.id, priority=0))
        config = database.session.execute(
            select(BankAccountNumberingConfig).filter_by(
                bank_account_id=ids["bank_account_id"], payment_type="pay"
            )
        ).scalar_one()
        if case == "disabled":
            config.use_external_counter = False
        database.session.commit()

    payload = {
        "payment_type": "pay",
        "company": "cacao",
        "bank_account_id": ids["bank_account_id"],
        "posting_date": "2026-05-15",
        "paid_amount": "10",
        "currency": "NIO",
        "mode_of_payment": "check",
        "party_type": "supplier",
        "party_id": supplier_id,
        "naming_series_id": ids["series_id"],
        "external_counter_id": ids["counter_id"] if case != "unknown" else "COUNTER-NOT-FOUND",
        "lines": [],
    }
    response = _client(env).post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})

    if case == "configured":
        assert response.status_code == 302, response.get_data(as_text=True)
        payment_id = response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]
        with env.app.app_context():
            payment = database.session.get(PaymentEntry, payment_id)
            assert payment is not None
            assert payment.external_counter_id == ids["counter_id"]
    else:
        assert response.status_code == 200
        expected = "no permite chequeras" if case == "disabled" else "no está activa"
        assert expected in response.get_data(as_text=True)
        with env.app.app_context():
            assert database.session.query(PaymentEntry).count() == 0
