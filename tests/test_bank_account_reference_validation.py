# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Las cuentas bancarias rechazan referencias inactivas.

Escenario de negocio (paraguas #1716): el selector ofrecía solo registros
activos, pero el POST aceptaba una moneda, banco, cuenta GL, serie o chequera
desactivada y la persistía.

Cubre los hijos #1979 (moneda), #1982 (numeración), #2086 (banco) y #2088
(cuenta GL).
"""

from __future__ import annotations

import pytest
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    BankAccountNumberingConfig,
    Currency,
    Entity,
    ExternalCounter,
    GLEntry,
    Modules,
    NamingSeries,
    PaymentEntry,
    User,
    UserCompanyAccess,
    database,
)


def _crear_app():
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False},
            },
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Modules(module="admin", default=False, enabled=True),
                Modules(module="cash", default=False, enabled=True),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Currency(code="USD", name="Dólar", decimals=2, active=True, default=False),
                Currency(code="OFF", name="Moneda inactiva", decimals=2, active=False, default=False),
                Bank(name="Banco activo", is_active=True),
                Bank(name="Banco inactivo", is_active=False),
            ]
        )
        database.session.flush()
        database.session.add(
            Entity(
                code="cacao",
                name="Cacao",
                company_name="Cacao SA",
                tax_id="J0001",
                currency="NIO",
                enabled=True,
                status="default",
            )
        )
        database.session.flush()
        database.session.add_all(
            [
                User(
                    id="admin",
                    user="admin",
                    name="Administrador",
                    password=b"x",
                    active=True,
                    classification="admin",
                    company="cacao",
                ),
                UserCompanyAccess(user_id="admin", company_code="cacao"),
                Accounts(
                    entity="cacao",
                    code="110101",
                    name="Banco activo",
                    account_type="bank",
                    currency="NIO",
                    active=True,
                    enabled=True,
                    group=False,
                ),
                Accounts(
                    entity="cacao",
                    code="110102",
                    name="Banco inactivo",
                    account_type="bank",
                    active=False,
                    enabled=True,
                    group=False,
                ),
                Accounts(
                    entity="cacao",
                    code="110103",
                    name="Cuenta agrupadora",
                    account_type="bank",
                    active=True,
                    enabled=True,
                    group=True,
                ),
                NamingSeries(
                    name="Pagos activos",
                    entity_type="payment_entry",
                    company="cacao",
                    prefix_template="PAGO-",
                    is_active=True,
                ),
                NamingSeries(
                    name="Pagos inactivos",
                    entity_type="payment_entry",
                    company="cacao",
                    prefix_template="OFF-",
                    is_active=False,
                ),
                NamingSeries(
                    name="Ventas activas",
                    entity_type="sales_invoice",
                    company="cacao",
                    prefix_template="FAC-",
                    is_active=True,
                ),
                ExternalCounter(
                    company="cacao",
                    name="Chequera activa",
                    counter_type="checkbook",
                    is_active=True,
                ),
                ExternalCounter(
                    company="cacao",
                    name="Chequera inactiva",
                    counter_type="checkbook",
                    is_active=False,
                ),
                ExternalCounter(
                    company="cacao",
                    name="Contador no chequera",
                    counter_type="other",
                    is_active=True,
                ),
            ]
        )
        database.session.commit()
        return application, _ids()


def _ids() -> dict[str, str]:
    """Identificadores estables de las referencias activas e inactivas."""
    return {
        "bank_active": database.session.execute(database.select(Bank).filter_by(is_active=True)).scalar_one().id,
        "bank_inactive": database.session.execute(database.select(Bank).filter_by(is_active=False)).scalar_one().id,
        "gl_active": database.session.execute(database.select(Accounts).filter_by(code="110101")).scalar_one().id,
        "gl_inactive": database.session.execute(database.select(Accounts).filter_by(code="110102")).scalar_one().id,
        "gl_group": database.session.execute(database.select(Accounts).filter_by(code="110103")).scalar_one().id,
        "series_inactive": database.session.execute(database.select(NamingSeries).filter_by(is_active=False)).scalar_one().id,
        "series_wrong_type": database.session.execute(database.select(NamingSeries).filter_by(entity_type="sales_invoice"))
        .scalar_one()
        .id,
        "counter_inactive": database.session.execute(database.select(ExternalCounter).filter_by(is_active=False))
        .scalar_one()
        .id,
        "counter_other": database.session.execute(database.select(ExternalCounter).filter_by(counter_type="other"))
        .scalar_one()
        .id,
    }


def _cliente(application):
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = "admin"
        session["_fresh"] = True
    return client


def _formulario(ids: dict[str, str], **overrides) -> dict[str, str]:
    datos = {
        "bank_id": ids["bank_active"],
        "company": "cacao",
        "account_name": "Cuenta operativa",
        "account_no": "CTA-001",
        "currency": "NIO",
        "gl_account_id": ids["gl_active"],
    }
    datos.update(overrides)
    return datos


@pytest.mark.parametrize(
    ("campo", "valor"),
    [
        ("bank_id", "bank_inactive"),
        ("currency", "OFF"),
        ("gl_account_id", "gl_inactive"),
    ],
)
def test_rechaza_referencias_inactivas(campo, valor):
    """Ni el banco, ni la moneda, ni la cuenta GL inactivos se persisten."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        datos = _formulario(ids, **{campo: ids[valor] if valor in ids else valor})

        respuesta = client.post("/cash_management/bank-account/new", data=datos)

        assert respuesta.status_code == 200
        with application.app_context():
            assert database.session.execute(database.select(BankAccount)).scalars().all() == []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_crea_con_referencias_activas():
    """La combinación vigente crea la cuenta bancaria."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        respuesta = client.post("/cash_management/bank-account/new", data=_formulario(ids))

        assert respuesta.status_code == 302
        with application.app_context():
            cuenta = database.session.execute(database.select(BankAccount)).scalar_one()
            assert cuenta.bank_id == ids["bank_active"]
            assert cuenta.currency == "NIO"
            assert cuenta.gl_account_id == ids["gl_active"]
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_guarda_numeracion_rechaza_serie_inactiva():
    """#1982: una serie desactivada no se guarda en la configuración."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        creacion = client.post("/cash_management/bank-account/new", data=_formulario(ids))
        assert creacion.status_code == 302
        with application.app_context():
            cuenta = database.session.execute(database.select(BankAccount)).scalar_one()
            account_id = cuenta.id

        respuesta = client.post(
            f"/cash_management/bank-account/{account_id}/numbering-config",
            json={
                "configs": [
                    {
                        "payment_type": "pay",
                        "naming_series_id": ids["series_inactive"],
                        "use_external_counter": False,
                    }
                ]
            },
        )

        assert respuesta.status_code == 400
        with application.app_context():
            config = database.session.execute(
                database.select(BankAccountNumberingConfig).filter_by(
                    bank_account_id=account_id,
                    payment_type="pay",
                )
            ).scalar_one()
            assert config.naming_series_id is None
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_al_desactivarse_el_banco_tras_validar_el_formulario_no_se_crea_la_cuenta(monkeypatch):
    """El POST revalida la vigencia del banco antes de persistir."""
    application, ids = _crear_app()
    try:
        from cacao_accounting.bancos.forms import FormularioCuentaBancaria

        validate_on_submit = FormularioCuentaBancaria.validate_on_submit

        def validate_then_deactivate(form):
            valid = validate_on_submit(form)
            if valid:
                bank = database.session.get(Bank, ids["bank_active"])
                assert bank is not None
                bank.is_active = False
                database.session.commit()
            return valid

        monkeypatch.setattr(FormularioCuentaBancaria, "validate_on_submit", validate_then_deactivate)
        client = _cliente(application)
        response = client.post("/cash_management/bank-account/new", data=_formulario(ids))

        assert response.status_code == 200
        assert "Seleccione un banco activo." in response.get_data(as_text=True)
        with application.app_context():
            assert database.session.execute(database.select(BankAccount)).scalars().all() == []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


@pytest.mark.parametrize("currency", ["USD", ""])
def test_rechaza_moneda_distinta_o_ausente_de_la_cuenta_gl(currency):
    """El POST exige moneda y que coincida con la cuenta GL."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        datos = _formulario(ids, currency=currency, gl_account_id=ids["gl_active"])
        response = client.post("/cash_management/bank-account/new", data=datos)

        expected = "La moneda es obligatoria." if not currency else "debe coincidir con la moneda de su cuenta contable GL"
        assert response.status_code == 200
        assert expected in response.get_data(as_text=True)
        with application.app_context():
            assert database.session.execute(database.select(BankAccount)).scalars().all() == []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_guarda_numeracion_rechaza_chequera_inactiva():
    """#1982: una chequera desactivada no se guarda como contador externo."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        creacion = client.post("/cash_management/bank-account/new", data=_formulario(ids))
        assert creacion.status_code == 302
        with application.app_context():
            cuenta = database.session.execute(database.select(BankAccount)).scalar_one()
            account_id = cuenta.id

        respuesta = client.post(
            f"/cash_management/bank-account/{account_id}/numbering-config",
            json={
                "configs": [
                    {
                        "payment_type": "pay",
                        "use_external_counter": True,
                        "external_counter_id": ids["counter_inactive"],
                    }
                ]
            },
        )

        assert respuesta.status_code == 400
        with application.app_context():
            config = database.session.execute(
                database.select(BankAccountNumberingConfig).filter_by(
                    bank_account_id=account_id,
                    payment_type="pay",
                )
            ).scalar_one()
            assert config.external_counter_id is None
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_duplicado_de_cuenta_devuelve_error_controlado():
    """#1980: repetir compañía y número devuelve formulario, no HTTP 500."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        primera = client.post("/cash_management/bank-account/new", data=_formulario(ids))
        segunda = client.post(
            "/cash_management/bank-account/new",
            data=_formulario(ids, account_name="Otra cuenta"),
        )

        assert primera.status_code == 302
        assert segunda.status_code == 200
        assert "Ya existe una cuenta bancaria con ese número" in segunda.get_data(as_text=True)
        with application.app_context():
            assert len(database.session.execute(database.select(BankAccount)).scalars().all()) == 1
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_cuentas_sin_numero_no_colisionan():
    """#2605: un número vacío es ausencia de número y no bloquea otra cuenta."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        primera = client.post("/cash_management/bank-account/new", data=_formulario(ids, account_no=""))
        segunda = client.post(
            "/cash_management/bank-account/new",
            data=_formulario(ids, account_name="Otra cuenta", account_no="   "),
        )

        assert primera.status_code == 302
        assert segunda.status_code == 302
        with application.app_context():
            cuentas = database.session.execute(database.select(BankAccount)).scalars().all()
            assert len(cuentas) == 2
            assert {cuenta.account_no for cuenta in cuentas} == {None}
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_rechazo_conserva_selecciones_de_smart_select():
    """#2605: el formulario rechazado re-renderiza banco y compañía elegidos."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        respuesta = client.post(
            "/cash_management/bank-account/new",
            data=_formulario(ids, account_name=""),
        )

        assert respuesta.status_code == 200
        html = respuesta.get_data(as_text=True)
        assert 'initialValue: "cacao"' in html
        assert 'initialLabel: "Cacao"' in html
        assert 'initialLabel: "Banco activo"' in html
        assert ids["bank_active"] in html
        with application.app_context():
            assert database.session.execute(database.select(BankAccount)).scalars().all() == []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()

def test_rechaza_nombre_de_cuenta_fuera_de_limite():
    """#2087: el nombre respeta el VARCHAR(150) del modelo antes de persistir."""
    application, ids = _crear_app()
    try:
        client = _cliente(application)
        respuesta = client.post(
            "/cash_management/bank-account/new",
            data=_formulario(ids, account_name="A" * 151),
        )

        assert respuesta.status_code == 200
        assert "El nombre de la cuenta no puede superar los 150 caracteres." in respuesta.get_data(as_text=True)
        with application.app_context():
            assert database.session.execute(database.select(BankAccount)).scalars().all() == []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def _crear_cuenta(application, ids):
    client = _cliente(application)
    assert client.post("/cash_management/bank-account/new", data=_formulario(ids)).status_code == 302
    with application.app_context():
        return database.session.execute(database.select(BankAccount)).scalar_one().id


def test_guarda_numeracion_rechaza_serie_de_otro_tipo():
    """#1983: la serie debe corresponder al entity_type del tipo de pago."""
    application, ids = _crear_app()
    try:
        account_id = _crear_cuenta(application, ids)
        client = _cliente(application)
        respuesta = client.post(
            f"/cash_management/bank-account/{account_id}/numbering-config",
            json={
                "configs": [
                    {
                        "payment_type": "pay",
                        "naming_series_id": ids["series_wrong_type"],
                        "use_external_counter": False,
                    }
                ]
            },
        )

        assert respuesta.status_code == 400
        with application.app_context():
            config = database.session.execute(
                database.select(BankAccountNumberingConfig).filter_by(
                    bank_account_id=account_id,
                    payment_type="pay",
                )
            ).scalar_one()
            assert config.naming_series_id is None
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


def test_guarda_numeracion_rechaza_contador_no_chequera():
    """#1983: el contador externo debe ser una chequera."""
    application, ids = _crear_app()
    try:
        account_id = _crear_cuenta(application, ids)
        client = _cliente(application)
        respuesta = client.post(
            f"/cash_management/bank-account/{account_id}/numbering-config",
            json={
                "configs": [
                    {
                        "payment_type": "pay",
                        "use_external_counter": True,
                        "external_counter_id": ids["counter_other"],
                    }
                ]
            },
        )

        assert respuesta.status_code == 400
        with application.app_context():
            config = database.session.execute(
                database.select(BankAccountNumberingConfig).filter_by(
                    bank_account_id=account_id,
                    payment_type="pay",
                )
            ).scalar_one()
            assert config.external_counter_id is None
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()


@pytest.mark.parametrize("clave_cuenta", ["gl_inactive", "gl_group"])
def test_submit_rechaza_una_cuenta_gl_no_contabilizable(clave_cuenta):
    """#2180: el flujo de contabilización conserva el borrador y no genera GL."""
    application, ids = _crear_app()
    try:
        with application.app_context():
            pago = PaymentEntry(
                company="cacao",
                payment_type="debit_note",
                paid_from_account_id=ids["gl_active"],
                paid_to_account_id=ids[clave_cuenta],
                docstatus=0,
            )
            database.session.add(pago)
            database.session.commit()
            payment_id = pago.id

        client = _cliente(application)
        respuesta = client.post(f"/cash_management/payment/{payment_id}/submit")

        assert respuesta.status_code == 302
        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
            assert any("debe estar activa, habilitada y ser una cuenta hoja" in message for _category, message in flashes)
        with application.app_context():
            pago = database.session.get(PaymentEntry, payment_id)
            assert pago is not None and pago.docstatus == 0
            assert database.session.execute(database.select(GLEntry).filter_by(voucher_id=payment_id)).scalars().all() == []
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()
