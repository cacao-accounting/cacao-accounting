# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1265: la caja chica predeterminada solo usa cuentas utilizables."""

from __future__ import annotations

from datetime import date

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.bancos.services import create_default_petty_cash
from cacao_accounting.database import Accounts, Currency, Entity, PettyCashAccount, User, database


def _cuenta(company: str, code: str, *, active: bool = True, enabled: bool = True) -> Accounts:
    account = Accounts(
        entity=company,
        code=code,
        name=f"Caja chica {code}",
        account_type="petty_cash",
        group=False,
        active=active,
        enabled=enabled,
    )
    database.session.add(account)
    return account


def _limpiar_fondos(company: str) -> None:
    """Elimina solo los fondos de caja chica de la compañía."""

    for record in database.session.execute(database.select(PettyCashAccount).filter_by(company=company)).scalars():
        database.session.delete(record)
    database.session.flush()


def _limpiar_cuentas(company: str, codes: tuple[str, ...]) -> None:
    """Elimina solo las cuentas de caja chica creadas por la prueba."""

    for account in database.session.execute(
        database.select(Accounts).filter_by(entity=company).where(Accounts.code.in_(codes))
    ).scalars():
        database.session.delete(account)
    database.session.flush()


def test_setup_omite_cuentas_inactivas_y_elige_la_activa(entorno_contable_aislado):
    """Una cuenta petty_cash inactiva no se elige sobre la activa disponible."""
    app = entorno_contable_aislado.app
    company = "cacao"
    with app.app_context():
        _limpiar_fondos(company)
        _cuenta(company, "9205", active=False)
        _cuenta(company, "9206", active=True)
        database.session.flush()

        fondo = create_default_petty_cash(company)
        assert fondo is not None
        cuenta = database.session.get(Accounts, fondo.account_id)
        assert cuenta.code == "9206"
        _limpiar_fondos(company)
        _limpiar_cuentas(company, ("9205", "9206"))
        database.session.commit()


def test_setup_omite_cuentas_deshabilitadas(entorno_contable_aislado):
    """Una cuenta petty_cash deshabilitada tampoco se elige."""
    app = entorno_contable_aislado.app
    company = "cacao"
    with app.app_context():
        _limpiar_fondos(company)
        _cuenta(company, "9207", enabled=False)
        _cuenta(company, "9208", active=True, enabled=True)
        database.session.flush()

        fondo = create_default_petty_cash(company)
        assert fondo is not None
        cuenta = database.session.get(Accounts, fondo.account_id)
        assert cuenta.code == "9208"
        _limpiar_fondos(company)
        _limpiar_cuentas(company, ("9207", "9208"))
        database.session.commit()


def test_setup_sin_cuenta_utilizable_no_crea_fondo(entorno_contable_aislado):
    """Si solo hay cuentas inactivas, el setup deja el fondo sin crear."""
    app = entorno_contable_aislado.app
    company = "cacao"
    with app.app_context():
        _limpiar_fondos(company)
        _cuenta(company, "9209", active=False)
        _cuenta(company, "9210", enabled=False)
        database.session.flush()

        assert create_default_petty_cash(company) is None
        assert database.session.execute(database.select(PettyCashAccount).filter_by(company=company)).first() is None
        _limpiar_cuentas(company, ("9209", "9210"))
        database.session.commit()


def test_setup_idempotente_conserva_el_fondo_existente(entorno_contable_aislado):
    """Si ya existe un fondo por defecto, no se crea otro ni se reasigna."""
    app = entorno_contable_aislado.app
    company = "cacao"
    with app.app_context():
        _limpiar_fondos(company)
        account = _cuenta(company, "9211", active=True)
        database.session.flush()
        admin_id = database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one()
        database.session.add(
            PettyCashAccount(
                company=company,
                name="Fondo existente",
                account_id=account.id,
                custodian_id=admin_id,
                is_default=True,
                is_active=True,
            )
        )
        database.session.flush()

        fondo = create_default_petty_cash(company)
        assert fondo is not None
        assert fondo.name == "Fondo existente"
        assert len(database.session.execute(database.select(PettyCashAccount).filter_by(company=company)).scalars().all()) == 1
        _limpiar_fondos(company)
        _limpiar_cuentas(company, ("9211",))
        database.session.commit()


def test_finalize_setup_devuelve_false_si_catalogo_no_tiene_cuenta_utilizable(monkeypatch):
    """La finalización real completa la empresa e informa que no hay fondo."""
    import cacao_accounting.setup.service as setup_service

    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": True,
        }
    )
    with application.app_context():
        database.create_all()
        database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
        database.session.commit()

        aplicar_mapping = setup_service.apply_catalog_default_mapping

        def aplicar_mapping_sin_caja(company: str, catalog: str) -> None:
            aplicar_mapping(company, catalog)
            cuentas_caja = database.session.execute(
                database.select(Accounts).where(Accounts.entity == company, Accounts.account_type == "petty_cash")
            ).scalars()
            for account in cuentas_caja:
                account.active = False
            database.session.flush()

        monkeypatch.setattr(setup_service, "apply_catalog_default_mapping", aplicar_mapping_sin_caja)
        payload = {
            "id": "PC1265",
            "razon_social": "Fondo SA",
            "nombre_comercial": "Fondo",
            "id_fiscal": "J-PC1265",
            "tipo_entidad": "company",
            "moneda": "NIO",
            "pais": "NI",
            "inicio_anio_fiscal": date(2026, 1, 1),
            "fin_anio_fiscal": date(2026, 12, 31),
        }

        ready = setup_service.finalize_setup(payload, "preexistente", "NI", "es", "base_es.csv")

        assert ready is False
        entity = database.session.execute(database.select(Entity).filter_by(code="PC1265")).scalar_one()
        assert entity.company_name == "Fondo SA"
        assert (
            database.session.execute(
                database.select(PettyCashAccount).filter_by(company="PC1265", is_default=True)
            ).scalar_one_or_none()
            is None
        )
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def test_asistente_advierte_si_no_se_creo_fondo_predeterminado(app, authenticated_client, monkeypatch):
    """El asistente informa que el fondo debe configurarse manualmente."""
    import cacao_accounting.setup as setup_module

    monkeypatch.setattr(setup_module, "finalize_setup", lambda *_args, **_kwargs: False)
    client = authenticated_client("admin")
    with client.session_transaction() as session:
        session["setup_step"] = 3

    response = client.post(
        "/setup/",
        data={
            "id": "PCWARN",
            "razon_social": "Empresa de prueba",
            "nombre_comercial": "Prueba",
            "id_fiscal": "J-PCWARN",
            "tipo_entidad": "Sociedad Anonima",
            "catalogo": "en_cero",
            "inicio_anio_fiscal": "2026-01-01",
            "fin_anio_fiscal": "2026-12-31",
            "action": "next",
        },
    )

    assert response.status_code == 302
    with client.session_transaction() as session:
        flashes = session.get("_flashes", [])
    assert any(category == "warning" and "fondo predeterminado no se creó" in message for category, message in flashes)
