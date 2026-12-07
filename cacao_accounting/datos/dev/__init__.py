# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Datos de ejemplo."""

# ---------------------------------------------------------------------------------------
# Libreria estandar
# ---------------------------------------------------------------------------------------

# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------

# ---------------------------------------------------------------------------------------
# Recursos locales
# ---------------------------------------------------------------------------------------
import json
from datetime import date, datetime, timezone

from cacao_accounting.auth.roles import asigna_rol_a_usuario
from cacao_accounting.database import (
    DeliveryNote,
    Item,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseReceipt,
    SalesInvoice,
    SalesOrder,
    database,
)
from cacao_accounting.datos.dev.data import (
    BASE_USUARIOS,
    USUARIO_ROLES,
    _make_articulos,
    _make_bancos,
    _make_bodegas,
    _make_centros_de_costos,
    _make_comprobantes_contables,
    _make_cuentas,
    _make_documentos,
    _make_entidades,
    _make_items_entrega,
    _make_items_factura_compra,
    _make_items_factura_venta,
    _make_items_orden_compra,
    _make_items_orden_venta,
    _make_items_recepcion,
    _make_periodos,
    _make_proyectos,
    _make_recurring_templates,
    _make_tasas_de_cambio,
    _make_terceros,
    _make_unidades,
    _make_unidades_medida,
)
from cacao_accounting.logs import log


from cacao_accounting.i18n import _


def asignar_usuario_a_roles():
    """Asigna roles a usuarios."""
    for r in USUARIO_ROLES:
        asigna_rol_a_usuario(r[0], r[1])


def demo_usuarios():
    """Usuarios para demostracion."""
    from cacao_accounting.database import User

    for u in BASE_USUARIOS:
        exists = database.session.execute(database.select(User).filter_by(user=u.get("user"))).scalars().first()
        if exists:
            continue
        usuario = User(
            user=u.get("user"),
            e_mail=u.get("e_mail"),
            password=u.get("password"),
            active=u.get("active"),
            classification=u.get("classification"),
            created_by="system",
        )
        database.session.add(usuario)
    database.session.commit()


def demo_entidad():
    """Entidad de demostración."""
    from cacao_accounting.compras.purchase_reconciliation_service import seed_matching_config_for_company
    from cacao_accounting.runtime_mode import force_single_entity
    from cacao_accounting.setup.service import create_company

    fiscal_year_start = date(date.today().year, 1, 1)
    fiscal_year_end = date(date.today().year, 12, 31)

    entidades = _make_entidades()
    if force_single_entity():
        entidades = entidades[:1]

    for e in entidades:
        company_data = {
            "id": e.code,
            "razon_social": e.company_name,
            "nombre_comercial": e.name,
            "id_fiscal": e.tax_id,
            "moneda": e.currency,
            "pais": e.country,
            "tipo_entidad": e.entity_type,
            "correo_electronico": e.e_mail,
            "web": e.web,
            "telefono1": e.phone1,
            "telefono2": e.phone2,
            "fax": e.fax,
            "inicio_anio_fiscal": fiscal_year_start,
            "fin_anio_fiscal": fiscal_year_end,
        }
        create_company(
            company_data,
            status=e.status or "active",
            default=bool(e.default),
        )
        seed_matching_config_for_company(e.code)
    database.session.commit()


def demo_unidades():
    """Unidades de Negocio de Demostración."""
    for u in _make_unidades():
        database.session.add(u)
    database.session.commit()


def cargar_catalogo_de_cuentas():
    """Catalogo de cuentas de demostración."""
    from cacao_accounting.contabilidad.ctas import base, cargar_catalogos
    from cacao_accounting.contabilidad.default_accounts import apply_catalog_default_mapping
    from cacao_accounting.database import Entity
    from cacao_accounting.runtime_mode import force_single_entity

    log.debug("Cargando catalogos de cuentas.")
    companies = ("CACAO",) if force_single_entity() else ("CACAO", "DULCE", "CAFE")
    for company in companies:
        entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
        moneda = entity.currency if entity else None
        cargar_catalogos(base, company, moneda=moneda)
        apply_catalog_default_mapping(company, base.file)

    for c in _make_cuentas():
        database.session.add(c)
    database.session.commit()


def cargar_centros_de_costos():
    """Centros de Costos de demostración."""
    for cc in _make_centros_de_costos():
        database.session.add(cc)
    database.session.commit()


def cargar_proyectos():
    """Proyectos de demostración."""
    for p in _make_proyectos():
        database.session.add(p)
    database.session.commit()


def demo_libros():
    """Libros contables adicionales para la empresa cacao."""
    from cacao_accounting.database import Book

    libros = [
        Book(code="FIN", name="Financiero", entity="CACAO", currency="USD", is_primary=False, default=False, status="activo"),
        Book(code="MGMT", name="Gerencia", entity="CACAO", currency="EUR", is_primary=False, default=False, status="activo"),
    ]
    for lib in libros:
        database.session.add(lib)
    database.session.commit()


def cargar_comprobantes():
    """Crea y contabiliza comprobantes de demostración."""
    from cacao_accounting.contabilidad.journal_service import create_journal_draft, submit_journal

    user_id = _demo_admin_user_id()
    for c in _make_comprobantes_contables():
        journal = create_journal_draft(c, user_id=user_id)
        submit_journal(journal.id, user_id=user_id)


def cargar_plantillas_recurrentes():
    """Crea plantillas recurrentes de demostración."""
    from cacao_accounting.contabilidad.recurring_journal_service import create_recurring_template

    user_id = _demo_admin_user_id()
    for t in _make_recurring_templates():
        create_recurring_template(t["data"], t["items"], user_id=user_id)


def _demo_admin_user_id() -> str:
    """Resuelve el ID persistido del usuario administrador de demostración."""
    from cacao_accounting.database import User

    user = database.session.execute(database.select(User).filter_by(user="admin")).scalars().first()
    if user is None:
        raise RuntimeError(_("El usuario administrador de demostración no existe."))
    return str(user.id)


def tasas_de_cambio():
    """Tasa de Cambio de demostración."""
    for t in _make_tasas_de_cambio():
        database.session.add(t)
    database.session.commit()


def cargar_bancos():
    """Bancos, cuentas bancarias y chequeras de demostración."""
    from cacao_accounting.database import (
        Accounts,
        Bank,
        BankAccount,
        BankAccountNumberingConfig,
        ExternalCounter,
        NamingSeries,
        SeriesExternalCounterMap,
    )
    from cacao_accounting.document_identifiers import (
        PAYMENT_TYPE_TO_ENTITY_TYPE,
        ensure_default_naming_series_for_company,
        ensure_global_naming_series,
    )

    for b in _make_bancos():
        database.session.add(b)
    database.session.flush()

    ensure_global_naming_series()
    ensure_default_naming_series_for_company("CACAO", ["payment_entry"])
    ensure_default_naming_series_for_company("CACAO", list(PAYMENT_TYPE_TO_ENTITY_TYPE.values()))

    payment_series = (
        database.session.execute(
            database.select(NamingSeries)
            .filter_by(company="CACAO", entity_type="payment_entry", is_active=True)
            .order_by(NamingSeries.is_default.desc(), NamingSeries.name)
        )
        .scalars()
        .first()
    )
    if payment_series is None:
        raise RuntimeError(_("No se pudo preparar la serie compartida de pagos para el seed."))

    bank_by_name = {
        bank.name: bank for bank in database.session.execute(database.select(Bank).order_by(Bank.name)).scalars().all()
    }
    gl_by_code = {
        account.code: account
        for account in database.session.execute(database.select(Accounts).filter(Accounts.entity == "CACAO")).scalars()
    }

    def gl_id(code):
        account = gl_by_code.get(code)
        return account.id if account else None

    bank_accounts_data = [
        {
            "bank": bank_by_name["Banco Nacional de Desarrollo"],
            "account_name": "Cuenta Corriente Cacao NIO",
            "account_no": "CTA-DEMO-NIO",
            "currency": "NIO",
            "gl_account_id": gl_id("11.01.002.001"),
            "counter_name": "Chequera Cacao NIO",
            "counter_prefix": "NIO-CHK-",
        },
        {
            "bank": bank_by_name["Banco de América Central"],
            "account_name": "Cuenta Corriente Cacao USD",
            "account_no": "CTA-DEMO-USD",
            "currency": "USD",
            "gl_account_id": gl_id("11.01.002.002"),
            "counter_name": "Chequera Cacao USD",
            "counter_prefix": "USD-CHK-",
        },
    ]
    for data in bank_accounts_data:
        counter = ExternalCounter(
            company="CACAO",
            name=data["counter_name"],
            counter_type="checkbook",
            prefix=data["counter_prefix"],
            last_used=0,
            padding=5,
            is_active=True,
            naming_series_id=payment_series.id,
        )
        database.session.add(counter)
        database.session.flush()
        bank_account = BankAccount(
            bank_id=data["bank"].id,
            company="CACAO",
            account_kind="bank",
            account_name=data["account_name"],
            account_no=data["account_no"],
            currency=data["currency"],
            gl_account_id=data["gl_account_id"],
            default_naming_series_id=payment_series.id,
            default_external_counter_id=counter.id,
            is_active=True,
        )
        database.session.add(bank_account)
        database.session.flush()
        database.session.add(
            SeriesExternalCounterMap(
                naming_series_id=payment_series.id,
                external_counter_id=counter.id,
                priority=0,
                condition_json=json.dumps({"bank_account_id": bank_account.id}, sort_keys=True),
            )
        )
        for payment_type, entity_type in PAYMENT_TYPE_TO_ENTITY_TYPE.items():
            naming_series = (
                database.session.execute(
                    database.select(NamingSeries)
                    .filter_by(company="CACAO", entity_type=entity_type, is_active=True)
                    .order_by(NamingSeries.is_default.desc())
                )
                .scalars()
                .first()
            )
            use_external = payment_type in ("pay", "receive")
            cfg = BankAccountNumberingConfig(
                bank_account_id=bank_account.id,
                payment_type=payment_type,
                naming_series_id=naming_series.id if naming_series else None,
                use_external_counter=use_external,
                external_counter_id=counter.id if use_external else None,
            )
            database.session.add(cfg)

    cash_gl_id = gl_id("11.01.001.001")
    if cash_gl_id:
        cash_account = BankAccount(
            bank_id=None,
            company="CACAO",
            account_kind="cash",
            account_name="Caja Cacao NIO",
            account_no="CAJA-DEMO-NIO",
            currency="NIO",
            gl_account_id=cash_gl_id,
            is_active=True,
        )
        database.session.add(cash_account)
        database.session.flush()
        for payment_type, entity_type in PAYMENT_TYPE_TO_ENTITY_TYPE.items():
            naming_series = (
                database.session.execute(
                    database.select(NamingSeries)
                    .filter_by(company="CACAO", entity_type=entity_type, is_active=True)
                    .order_by(NamingSeries.is_default.desc())
                )
                .scalars()
                .first()
            )
            database.session.add(
                BankAccountNumberingConfig(
                    bank_account_id=cash_account.id,
                    payment_type=payment_type,
                    naming_series_id=naming_series.id if naming_series else None,
                    use_external_counter=False,
                    external_counter_id=None,
                )
            )

    database.session.commit()


def cargar_terceros():
    """Terceros de demostración."""
    from cacao_accounting.database import CompanyParty

    for t in _make_terceros():
        database.session.add(t)
        database.session.flush()
        database.session.add(CompanyParty(company="CACAO", party_id=t.id, is_active=True))
    database.session.commit()


def cargar_unidades_medida():
    """Unidades de medida de demostración."""
    for u in _make_unidades_medida():
        existing = database.session.execute(database.select(type(u)).filter_by(code=u.code)).scalars().first()
        if existing:
            continue
        database.session.add(u)
    database.session.commit()


def cargar_articulos():
    """Articulos de demostración."""
    for a in _make_articulos():
        database.session.add(a)
    database.session.commit()


def cargar_bodegas():
    """Bodegas de demostración."""
    from cacao_accounting.database import Accounts, WarehouseCompanyAccount

    inv_account = (
        database.session.execute(database.select(Accounts).filter_by(entity="CACAO", code="11.03.001")).scalars().first()
    )
    warehouses = []
    for b in _make_bodegas():
        warehouse = database.session.execute(database.select(type(b)).filter_by(code=b.code)).scalars().first()
        if warehouse is None:
            warehouse = b
            database.session.add(warehouse)
        else:
            warehouse.name = b.name
            warehouse.company = b.company
            warehouse.is_active = True
        warehouses.append(warehouse)
        database.session.flush()
        if inv_account:
            account = (
                database.session.execute(
                    database.select(WarehouseCompanyAccount).filter_by(warehouse_code=b.code, company=b.company)
                )
                .scalars()
                .first()
            )
            if account is None:
                database.session.add(
                    WarehouseCompanyAccount(
                        warehouse_code=b.code,
                        company=b.company,
                        inventory_account_id=inv_account.id,
                        is_active=True,
                    )
                )
            else:
                account.inventory_account_id = inv_account.id
                account.is_active = True
    principal = next((warehouse for warehouse in warehouses if warehouse.code == "PRINCIPAL"), None)
    if principal:
        database.session.execute(
            database.update(Item)
            .where(Item.is_stock_item.is_(True), Item.default_warehouse_id.is_(None))
            .values(default_warehouse_id=principal.code)
        )
    database.session.commit()
    return warehouses


def master_data():
    """Carga datos maestros de desarrollo a la base de datos."""
    log.info("Iniciando carga de master data de pruebas.")

    demo_usuarios()
    asignar_usuario_a_roles()
    demo_entidad()
    demo_libros()
    demo_unidades()
    cargar_centros_de_costos()
    cargar_proyectos()
    tasas_de_cambio()
    cargar_catalogo_de_cuentas()
    cargar_bancos()
    cargar_terceros()
    cargar_unidades_medida()
    cargar_articulos()
    cargar_bodegas()

    log.debug("Master data de prueba creada correctamente.")


def periodo_contable():
    """Crea periodos contables para desarrollo."""
    for p in _make_periodos():
        database.session.add(p)
    database.session.commit()


def transacciones():
    """Crea transacciones de desarrollo en la base de datos."""
    periodo_contable()
    _cargar_documentos_demo()
    cargar_comprobantes()
    cargar_plantillas_recurrentes()
    log.debug("Transacciones de Pruebas Creadas correctamente.")


def _cargar_documentos_demo():
    """Crea documentos transaccionales de demostración.

    Los documentos se insertan en tres commits separados para respetar
    las dependencias de foreign keys. MySQL valida las FK a nivel de
    statement, no al final de la transacción, por lo que el orden de
    inserción es crítico:

    - Commit 1: Documentos padre sin dependencias entre sí.
    - Commit 2: Documentos que referencian solo documentos del commit 1.
    - Commit 3: Documentos que referencian documentos del commit 1 y 2.
    """
    documentos = _make_documentos()
    commit_1 = [d for d in documentos if isinstance(d, (PurchaseOrder, SalesOrder))]
    commit_2 = [d for d in documentos if isinstance(d, (PurchaseReceipt, DeliveryNote))]
    commit_3 = [d for d in documentos if isinstance(d, (PurchaseInvoice, SalesInvoice))]
    for d in commit_1:
        database.session.add(d)
    database.session.commit()
    for d in commit_2:
        database.session.add(d)
    database.session.commit()
    for d in commit_3:
        database.session.add(d)
    database.session.commit()
    for i in _make_items_orden_compra():
        database.session.add(i)
    for i in _make_items_orden_venta():
        database.session.add(i)
    for i in _make_items_recepcion():
        database.session.add(i)
    for i in _make_items_factura_compra():
        database.session.add(i)
    for i in _make_items_entrega():
        database.session.add(i)
    for i in _make_items_factura_venta():
        database.session.add(i)
    database.session.commit()


DEMO_SEED_KEY = "DEMO_SEED_COMPLETE"


def marcar_seed_demo_completo() -> None:
    """Persistir la señal de seed demo completo (#2168).

    La señal solo se escribe cuando ``dev_data`` termina sin errores; una
    carga parcial no la produce, de modo que el reintento no declare éxito
    sobre datos incompletos.
    """
    from cacao_accounting.database import CacaoConfig

    registro = database.session.execute(database.select(CacaoConfig).filter_by(key=DEMO_SEED_KEY)).scalar_one_or_none()
    if registro is None:
        database.session.add(CacaoConfig(key=DEMO_SEED_KEY, value=datetime.now(timezone.utc).isoformat()))
    else:
        registro.value = datetime.now(timezone.utc).isoformat()
    database.session.commit()


def seed_demo_completo() -> bool:
    """Indica si la señal de seed demo completo está persistida (#2168)."""
    from cacao_accounting.database import CacaoConfig

    return database.session.execute(database.select(CacaoConfig.id).filter_by(key=DEMO_SEED_KEY)).first() is not None


def dev_data():
    """Carga datos de desarrollo a la base de datos."""
    log.trace("Iniciando carga de datos de prueba.")
    master_data()
    transacciones()
    marcar_seed_demo_completo()
