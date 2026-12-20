# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Dimensiones analíticas de caja chica limitadas a la compañía.

Escenario de negocio: un vale o gasto de caja chica de ``cacao`` no puede
referenciar centro de costo, unidad de negocio o proyecto de ``alpha``. Los
Smart Selects de la UI filtran, pero el servicio debe rechazar el payload
aunque llegue manipulado.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting import create_app
from cacao_accounting.bancos.services import (
    PettyCashExpenseDetails,
    create_petty_cash_expense,
    create_petty_cash_expense_from_voucher,
    create_petty_cash_voucher,
    set_petty_cash_voucher_status,
    toggle_petty_cash_active,
)
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Book,
    ComprobanteContable,
    CostCenter,
    Currency,
    Entity,
    FiscalYear,
    Modules,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashVoucher,
    Project,
    Unit,
    GLEntry,
    User,
    UserCompanyAccess,
    database,
)

FECHA = date(2026, 10, 20)


@pytest.fixture
def caja_dimensiones():
    """Dos compañías con dimensiones homónimas y un fondo en cacao."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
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
                Modules(module="cash", default=False, enabled=True),
                Modules(module="accounting", default=False, enabled=True),
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                User(
                    id="admin",
                    user="admin",
                    name="Administrador",
                    password=b"x",
                    classification="admin",
                    active=True,
                    company="cacao",
                ),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                Entity(
                    code="alpha",
                    name="Alpha",
                    company_name="Alpha SA",
                    tax_id="J0002",
                    currency="NIO",
                    enabled=True,
                    status="activo",
                ),
            ]
        )
        database.session.flush()
        # #1828: en Cloud la clasificación admin no concede compañías por sí sola.
        database.session.add_all(
            [
                UserCompanyAccess(user_id="admin", company_code="cacao"),
                UserCompanyAccess(user_id="admin", company_code="alpha"),
            ]
        )
        database.session.add_all(
            [
                Book(
                    entity="cacao",
                    code="LOCAL",
                    name="Principal",
                    status="activo",
                    currency="NIO",
                    default=True,
                    is_primary=True,
                ),
            ]
        )
        cacao_year = FiscalYear(
            entity="cacao",
            name="AF2026",
            year_start_date=date(2026, 1, 1),
            year_end_date=date(2026, 12, 31),
            is_closed=False,
            financial_closed=False,
        )
        database.session.add(cacao_year)
        database.session.flush()
        database.session.add(
            AccountingPeriod(
                entity="cacao",
                fiscal_year_id=cacao_year.id,
                name="PERIODO-CACAO",
                start=date(2026, 10, 1),
                end=date(2026, 10, 31),
                enabled=True,
                is_closed=False,
            )
        )
        database.session.flush()
        caja = Accounts(
            code="1.01.05.001",
            name="Caja Chica",
            entity="cacao",
            group=False,
            active=True,
            enabled=True,
            account_type="petty_cash",
        )
        gasto = Accounts(
            code="5.01.01.001",
            name="Gastos Operativos",
            entity="cacao",
            group=False,
            active=True,
            enabled=True,
            account_type="expense",
        )
        database.session.add_all([caja, gasto])
        database.session.flush()
        fondo = PettyCashAccount(
            company="cacao",
            account_id=caja.id,
            name="Fondo Cacao",
            currency="NIO",
            float_amount=Decimal("1000"),
            is_default=True,
            is_active=True,
        )
        database.session.add(fondo)
        database.session.flush()
        dimensiones = {}
        for company in ("cacao", "alpha"):
            centro = CostCenter(
                entity=company,
                code=f"CC-{company.upper()}",
                name=f"Centro {company}",
                active=True,
                enabled=True,
                group=False,
            )
            unidad = Unit(entity=company, code=f"UN-{company.upper()}", name=f"Unidad {company}", enabled=True)
            proyecto = Project(entity=company, code=f"PR-{company.upper()}", name=f"Proyecto {company}", enabled=True)
            database.session.add_all([centro, unidad, proyecto])
            dimensiones[company] = {
                "centro": centro.code,
                "unidad": unidad.code,
                "proyecto": proyecto.code,
            }
        database.session.commit()
        ids = {
            "fondo": fondo.id,
            "cuenta_gasto": gasto.code,
            "dimensiones": dimensiones,
        }
    yield application, ids
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def _crear_vale(ids, dimensiones, **extra):
    return create_petty_cash_voucher(
        company="cacao",
        petty_cash_id=ids["fondo"],
        posted_date=FECHA,
        delivered_to="Cajero",
        concept="Vale de prueba",
        amount=Decimal("50"),
        cost_center_code=dimensiones["centro"],
        unit_code=dimensiones["unidad"],
        project_code=dimensiones["proyecto"],
        **extra,
    )


@pytest.mark.parametrize(
    ("dimension", "error"),
    [("centro", "centro de costo"), ("unidad", "unidad de negocio"), ("proyecto", "proyecto")],
)
def test_vale_rechaza_dimensiones_de_otra_compania(caja_dimensiones, dimension, error):
    """El vale no se persiste si cualquiera de sus dimensiones pertenece a alpha."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]
    ajenas = ids["dimensiones"]["alpha"]
    payload = dict(propias)
    payload[dimension] = ajenas[dimension]

    with application.app_context():
        with pytest.raises(ValueError, match=error):
            _crear_vale(ids, payload)
        assert database.session.execute(database.select(PettyCashVoucher)).scalars().all() == []


def test_vale_acepta_dimensiones_de_su_compania(caja_dimensiones):
    """Control positivo: las dimensiones de cacao sí se persisten."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]

    with application.app_context():
        vale = _crear_vale(ids, propias)
        assert vale.cost_center_code == propias["centro"]
        assert vale.unit_code == propias["unidad"]
        assert vale.project_code == propias["proyecto"]


@pytest.mark.parametrize(
    ("dimension", "error"),
    [("centro", "centro de costo"), ("unidad", "unidad de negocio"), ("proyecto", "proyecto")],
)
def test_ruta_de_vale_rechaza_payload_con_dimension_ajena(caja_dimensiones, dimension, error):
    """El POST real no guarda una dimensión ajena enviada fuera de los filtros del selector."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]
    ajenas = ids["dimensiones"]["alpha"]
    payload = dict(propias)
    payload[dimension] = ajenas[dimension]
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = "admin"
        session["_fresh"] = True

    response = client.post(
        "/cash_management/petty-cash-voucher/new",
        data={
            "company": "cacao",
            "petty_cash_id": ids["fondo"],
            "posting_date": FECHA.isoformat(),
            "delivered_to": "Cajero",
            "concept": "Vale con dimensión manipulada",
            "amount": "50.00",
            "cost_center_code": payload["centro"],
            "unit_code": payload["unidad"],
            "project_code": payload["proyecto"],
        },
    )

    assert response.status_code == 200
    with application.app_context():
        assert database.session.execute(database.select(PettyCashVoucher)).scalars().all() == []


def test_ruta_de_vale_persiste_dimensiones_de_su_compania(caja_dimensiones):
    """Control HTTP positivo para crear un vale con dimensiones autorizadas."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = "admin"
        session["_fresh"] = True

    response = client.post(
        "/cash_management/petty-cash-voucher/new",
        data={
            "company": "cacao",
            "petty_cash_id": ids["fondo"],
            "posting_date": FECHA.isoformat(),
            "delivered_to": "Cajero",
            "concept": "Vale válido",
            "amount": "50.00",
            "cost_center_code": propias["centro"],
            "unit_code": propias["unidad"],
            "project_code": propias["proyecto"],
        },
    )

    assert response.status_code == 302
    with application.app_context():
        voucher = database.session.execute(database.select(PettyCashVoucher)).scalar_one()
        assert (voucher.cost_center_code, voucher.unit_code, voucher.project_code) == (
            propias["centro"],
            propias["unidad"],
            propias["proyecto"],
        )


def test_gasto_rechaza_centro_de_costo_ajeno(caja_dimensiones):
    """La liquidación tampoco acepta dimensiones de otra compañía."""
    application, ids = caja_dimensiones
    ajenas = ids["dimensiones"]["alpha"]

    with application.app_context():
        with pytest.raises(ValueError, match="compañía"):
            create_petty_cash_expense(
                company="cacao",
                petty_cash_id=ids["fondo"],
                expense_account_code=ids["cuenta_gasto"],
                concept="Gasto con dimensión ajena",
                amount=Decimal("10"),
                cost_center_code=ajenas["centro"],
                details=PettyCashExpenseDetails(
                    unit_code=ajenas["unidad"],
                    project_code=ajenas["proyecto"],
                    posted_date=FECHA,
                ),
            )
        assert database.session.execute(database.select(PettyCashExpense)).scalars().all() == []


def test_gasto_rechaza_unidad_ajena_con_centro_propio(caja_dimensiones):
    """El ownership de unidad y proyecto no depende del centro de costo."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]
    ajenas = ids["dimensiones"]["alpha"]

    with application.app_context():
        with pytest.raises(ValueError, match="unidad de negocio"):
            create_petty_cash_expense(
                company="cacao",
                petty_cash_id=ids["fondo"],
                expense_account_code=ids["cuenta_gasto"],
                concept="Gasto con unidad ajena",
                amount=Decimal("10"),
                cost_center_code=propias["centro"],
                details=PettyCashExpenseDetails(
                    unit_code=ajenas["unidad"],
                    project_code=propias["proyecto"],
                    posted_date=FECHA,
                ),
            )
        assert database.session.execute(database.select(PettyCashExpense)).scalars().all() == []


def test_gasto_rechaza_proyecto_ajeno_con_dimensiones_propias(caja_dimensiones):
    """El proyecto ajeno se rechaza aunque centro y unidad sean propios."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]
    ajenas = ids["dimensiones"]["alpha"]

    with application.app_context():
        with pytest.raises(ValueError, match="proyecto"):
            create_petty_cash_expense(
                company="cacao",
                petty_cash_id=ids["fondo"],
                expense_account_code=ids["cuenta_gasto"],
                concept="Gasto con proyecto ajeno",
                amount=Decimal("10"),
                cost_center_code=propias["centro"],
                details=PettyCashExpenseDetails(
                    unit_code=propias["unidad"],
                    project_code=ajenas["proyecto"],
                    posted_date=FECHA,
                ),
            )
        assert database.session.execute(database.select(PettyCashExpense)).scalars().all() == []


@pytest.mark.parametrize(
    ("dimension", "error"),
    [("centro", "centro de costo"), ("unidad", "unidad de negocio"), ("proyecto", "proyecto")],
)
def test_liquidacion_rechaza_dimension_ajena_sin_mutar_el_vale(caja_dimensiones, dimension, error):
    """Una dimensión ajena del vale o gasto impide liquidar y postear."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]
    ajenas = ids["dimensiones"]["alpha"]
    payload = dict(propias)
    payload[dimension] = ajenas[dimension]

    with application.app_context():
        vale = PettyCashVoucher(
            company="cacao",
            petty_cash_id=ids["fondo"],
            posting_date=FECHA,
            delivered_to="Cajero",
            concept="Vale heredado",
            amount=Decimal("25"),
            cost_center_code=payload["centro"],
            unit_code=payload["unidad"],
            project_code=payload["proyecto"],
            voucher_status="entregado",
            docstatus=1,
        )
        database.session.add(vale)
        database.session.commit()
        vale_id = vale.id

        with pytest.raises(ValueError, match=error):
            create_petty_cash_expense_from_voucher(
                vale,
                expense_account_code=ids["cuenta_gasto"],
                cost_center_code=payload["centro"],
                posted_date=FECHA,
            )
        database.session.rollback()

        vale = database.session.get(PettyCashVoucher, vale_id)
        assert vale.voucher_status == "entregado"
        assert vale.expense_id is None
        assert database.session.execute(database.select(PettyCashExpense)).scalars().all() == []
        assert database.session.execute(database.select(ComprobanteContable)).scalars().all() == []
        assert database.session.execute(database.select(GLEntry)).scalars().all() == []


def test_liquidacion_acepta_dimensiones_propias(caja_dimensiones):
    """Control positivo: la liquidación con dimensiones de cacao postea."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]

    with application.app_context():
        vale = _crear_vale(ids, propias)
        vale = set_petty_cash_voucher_status(vale, "entregado")
        gasto = create_petty_cash_expense_from_voucher(
            vale,
            expense_account_code=ids["cuenta_gasto"],
            cost_center_code=propias["centro"],
            posted_date=FECHA,
            actor_id="admin",
        )
        database.session.commit()

        assert gasto.id is not None
        assert vale.voucher_status == "liquidado"
        assert vale.expense_id == gasto.id
        journal = database.session.get(ComprobanteContable, gasto.journal_id)
        asientos = database.session.execute(database.select(GLEntry).filter_by(voucher_id=gasto.journal_id)).scalars().all()
        assert gasto.docstatus == 1
        assert journal is not None and journal.status == "submitted"
        assert len(asientos) == 2
        assert (
            sum((entry.debit for entry in asientos), Decimal("0"))
            == sum((entry.credit for entry in asientos), Decimal("0"))
            == Decimal("50.0000")
        )


@pytest.mark.parametrize("desktop", [False, True])
def test_liquidacion_rechaza_beneficiario_distinto_al_vale(caja_dimensiones, desktop):
    """No se liquida ni contabiliza un vale a nombre de otra persona."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]

    with application.app_context():
        vale = _crear_vale(ids, propias)
        vale = set_petty_cash_voucher_status(vale, "entregado")
        application.config["MODO_ESCRITORIO"] = desktop

        with pytest.raises(ValueError, match="debe coincidir con el titular indicado en el vale"):
            create_petty_cash_expense(
                company="cacao",
                petty_cash_id=ids["fondo"],
                expense_account_code=ids["cuenta_gasto"],
                concept=vale.concept,
                amount=vale.amount,
                cost_center_code=propias["centro"],
                details=PettyCashExpenseDetails(
                    beneficiary="Otra persona",
                    posted_date=FECHA,
                    voucher_id=vale.id,
                    actor_id="admin",
                ),
            )

        vale_id = vale.id
        database.session.rollback()
        vale = database.session.get(PettyCashVoucher, vale_id)
        assert vale is not None and vale.voucher_status == "entregado"
        assert vale.expense_id is None
        assert database.session.execute(database.select(PettyCashExpense)).scalars().all() == []
        assert database.session.execute(database.select(ComprobanteContable)).scalars().all() == []
        assert database.session.execute(database.select(GLEntry)).scalars().all() == []


@pytest.mark.parametrize("desktop", [False, True])
def test_liquidacion_rechaza_gasto_mayor_al_vale_aunque_haya_sobregiro(caja_dimensiones, desktop):
    """La liquidación rechaza excesos incluso con motivo y autorización de sobregiro."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]

    with application.app_context():
        fondo = database.session.get(PettyCashAccount, ids["fondo"])
        assert fondo is not None
        fondo.overdraft_limit = Decimal("100")
        database.session.commit()
        vale = _crear_vale(ids, propias)
        vale = set_petty_cash_voucher_status(vale, "entregado")

        application.config["MODO_ESCRITORIO"] = desktop
        application.config["INTERNAL_CONTROLS_ENFORCE"] = True
        with pytest.raises(ValueError, match="no puede exceder el importe del vale"):
            create_petty_cash_expense(
                company="cacao",
                petty_cash_id=ids["fondo"],
                expense_account_code=ids["cuenta_gasto"],
                concept="Gasto superior al vale",
                amount=Decimal("75"),
                cost_center_code=propias["centro"],
                details=PettyCashExpenseDetails(
                    posted_date=FECHA,
                    voucher_id=vale.id,
                    actor_id="admin",
                    overdraft_reason="Diferencia autorizada contra el efectivo disponible",
                ),
            )

        database.session.rollback()
        vale = database.session.get(PettyCashVoucher, vale.id)
        assert vale is not None and vale.voucher_status == "entregado"
        assert vale.expense_id is None
        assert database.session.execute(database.select(PettyCashExpense)).scalars().all() == []
        assert database.session.execute(database.select(ComprobanteContable)).scalars().all() == []
        assert database.session.execute(database.select(GLEntry)).scalars().all() == []


def test_vale_entregado_se_liquida_con_fondo_inactivo(caja_dimensiones):
    """El vale existente se cierra sin reactivar el fondo para nuevas operaciones."""
    application, ids = caja_dimensiones
    propias = ids["dimensiones"]["cacao"]
    with application.app_context():
        vale = _crear_vale(ids, propias)
        vale = set_petty_cash_voucher_status(vale, "entregado")
        fondo = database.session.get(PettyCashAccount, ids["fondo"])
        assert fondo is not None
        toggle_petty_cash_active(fondo)

        gasto = create_petty_cash_expense_from_voucher(
            vale,
            expense_account_code=ids["cuenta_gasto"],
            cost_center_code=propias["centro"],
            posted_date=FECHA,
            actor_id="admin",
        )

        assert gasto.docstatus == 1
        assert vale.voucher_status == "liquidado"
        assert vale.expense_id == gasto.id
        database.session.refresh(fondo)
        assert fondo.is_active is False
        with pytest.raises(ValueError, match="no esta activa"):
            create_petty_cash_expense(
                company="cacao",
                petty_cash_id=ids["fondo"],
                expense_account_code=ids["cuenta_gasto"],
                concept="Gasto nuevo",
                amount=Decimal("10"),
                cost_center_code=propias["centro"],
                details=PettyCashExpenseDetails(
                    posted_date=FECHA,
                ),
            )
        with pytest.raises(ValueError, match="no esta activa"):
            _crear_vale(ids, propias)
