# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Definicion de base de datos."""

# ---------------------------------------------------------------------------------------
# Libreria estandar
# ---------------------------------------------------------------------------------------
from decimal import Decimal
from dataclasses import dataclass
import hashlib
import hmac
import logging
import os
import sqlite3
from typing import Any, cast

# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------
from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import (
    and_,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    or_,
    UniqueConstraint,
    event,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declared_attr, validates
from sqlalchemy.orm.state import InstanceState
from ulid import ULID

from cacao_accounting.dimension_identity import normalize_dimension_value
from cacao_accounting.database.decimal import ExactNumeric
from cacao_accounting.database.utc import UTCDateTime, utcnow
from cacao_accounting.email_identity import normalize_user_email
from cacao_accounting.i18n import _, _l

DDL_DIALECTS = cast(Any, ("sqlite", "postgresql"))

PROJECT_ID = "project.id"
SEQUENCE_ID = "sequence.id"
UNIT_ID = "unit.id"

_UNIT_CODE_FK = "unit.code"
_PROJECT_CODE_FK = "project.code"
_PURCHASE_RECEIPT_ITEM_ID_FK = "purchase_receipt_item.id"
_PURCHASE_INVOICE_ITEM_ID_FK = "purchase_invoice_item.id"
_IMPORT_LANDED_COST_ID_FK = "import_landed_cost.id"
_IMPORT_LANDED_COST_CHARGE_ID_FK = "import_landed_cost_charge.id"

# ---------------------------------------------------------------------------------------
# Recursos locales
# ---------------------------------------------------------------------------------------

# < --------------------------------------------------------------------------------------------- >
# Se utiliza en idioma ingles para facilitar el acceso a usuarios de herramientas de BI.
# < --------------------------------------------------------------------------------------------- >

# < --------------------------------------------------------------------------------------------- >
# Definición principal de la clase del ORM.
# < --------------------------------------------------------------------------------------------- >
database = SQLAlchemy()
LOGGER = logging.getLogger(__name__)


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection: Any, connection_record: Any) -> None:
    """Enable declared foreign keys on every new SQLite connection."""
    del connection_record
    if dbapi_connection.__class__.__module__ != "sqlite3":
        return

    previous_autocommit = dbapi_connection.autocommit
    dbapi_connection.autocommit = True
    try:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
    finally:
        dbapi_connection.autocommit = previous_autocommit


@event.listens_for(Engine, "connect")
def _restrict_sqlite_file_permissions(dbapi_connection: Any, connection_record: Any) -> None:
    """Restringe el archivo SQLite al usuario que ejecuta la aplicación.

    La base de escritorio contiene toda la información contable y los hashes
    de credenciales. SQLite crea el archivo con el umask del proceso (a menudo
    0644), lo que permitiría a otras cuentas locales leerlo.
    """
    del connection_record
    if dbapi_connection.__class__.__module__ != "sqlite3" or os.name == "nt":
        return
    try:
        rows = dbapi_connection.execute("PRAGMA database_list").fetchall()
        for _sequence, name, path in rows:
            if name == "main" and path:
                os.chmod(path, 0o600)
    except (OSError, sqlite3.Error) as exc:
        LOGGER.warning("No se pudieron restringir los permisos de la base SQLite: %s", exc)


ENTITY_CODE = "entity.code"
CURRENCY_CODE = "currency.code"
ACCOUNT_ID = "accounts.id"
PARTY_ID = "party.id"
PARTY_GROUP_ID = "party_group.id"
WAREHOUSE_CODE = "warehouse.code"
ITEM_CODE = "item.code"
ITEM_CATEGORY_ID = "item_category.id"
UOM_CODE = "uom.code"
BOOK_CODE = "book.code"
NAMING_SERIES_ID = "naming_series.id"
EXTERNAL_COUNTER_ID = "external_counter.id"
USER_ID = "user.id"
FISCAL_YEAR_ID = "fiscal_year.id"
CONTACT_ID = "contact.id"
ADDRESS_ID = "address.id"
TAX_TEMPLATE_ID = "tax_template.id"
BATCH_ID = "batch.id"
PURCHASE_ORDER_ID = "purchase_order.id"
PURCHASE_RECEIPT_ID = "purchase_receipt.id"
PURCHASE_INVOICE_ID = "purchase_invoice.id"
PURCHASE_QUOTATION_ID = "purchase_quotation.id"
SALES_ORDER_ID = "sales_order.id"
GL_ENTRY_ID = "gl_entry.id"
BANK_ACCOUNT_ID = "bank_account.id"
VOUCHER_ID = "comprobante_contable.id"
RECURRING_JOURNAL_TEMPLATE_ID = "recurring_journal_template.id"
BOOK_ID = "book.id"
WORKFLOW_STATE_ID = "workflow_state.id"
ACCOUNTING_PERIOD_ID = "accounting_period.id"
PAYMENT_ENTRY_ID = "payment_entry.id"
AR_AP_LEDGER_ENTRY_ID = "ar_ap_ledger_entry.id"
AR_AP_LEDGER_BOOK_ENTRY_ID = "ar_ap_ledger_book_entry.id"
AR_AP_OPEN_ITEM_ID = "ar_ap_open_item.id"
PURCHASE_REQUEST_ID = "purchase_request.id"
PURCHASE_REQUEST_COMPARISON_ID = "purchase_request_comparison.id"
SUPPLIER_QUOTATION_ID = "supplier_quotation.id"
SUPPLIER_QUOTATION_ITEM_ID = "supplier_quotation_item.id"
PETTY_CASH_ID = "petty_cash_account.id"
PETTY_CASH_VOUCHER_ID = "petty_cash_voucher.id"
PETTY_CASH_EXPENSE_ID = "petty_cash_expense.id"
PETTY_CASH_RECONCILIATION_ID = "petty_cash_reconciliation.id"
PETTY_CASH_REPLENISHMENT_ID = "petty_cash_replenishment.id"

ROLES_ID_COLUMN = "roles.id"
AMOUNT_NON_NEGATIVE_CHECK = "amount >= '0'"
RATE_NON_NEGATIVE_CHECK = "rate >= '0'"
QTY_POSITIVE_CHECK = "qty > '0'"

# < ---------------------------------------------------------------------------------------------> #
# Foreign key cascade policies — referential integrity configuration.
#
# RESTRICT:  Parent cannot be deleted while children exist (master data)
# CASCADE:   Deleting parent also deletes children (order lines, GL entries)
# SET NULL:  Parent deletion nullifies the FK (optional references)
# < --------------------------------------------------------------------------------------------->
FK_RESTRICT = "RESTRICT"
FK_CASCADE = "CASCADE"
FK_SET_NULL = "SET NULL"

# < --------------------------------------------------------------------------------------------- >
# Definición central de status web.
# < --------------------------------------------------------------------------------------------- >


@dataclass(frozen=True)
class StatusWeb:
    """Representa el estado visual de un elemento en la interfaz web."""

    color: str
    leyenda: str


STATUS: dict[str, StatusWeb] = {
    "open": StatusWeb(color="LimeGreen", leyenda="Abierto"),
    "active": StatusWeb(color="LightSeaGreen", leyenda="Activo"),
    "current": StatusWeb(color="DodgerBlue", leyenda="Actual"),
    "canceled": StatusWeb(color="SlateGray", leyenda="Cancelado"),
    "overdue": StatusWeb(color="OrangeRed", leyenda="Atrasado"),
    "closed": StatusWeb(color="Silver", leyenda="Cerrado"),
    "inactive": StatusWeb(color="LightSlateGray", leyenda="Inactivo"),
    "indeterminate": StatusWeb(color="WhiteSmoke", leyenda="Status no definido"),
    "disabled": StatusWeb(color="GhostWhite", leyenda="Inhabilitado"),
    "enabled": StatusWeb(color="PaleGreen", leyenda="Habilitado"),
    "paid": StatusWeb(color="SeaGreen", leyenda="Pagado"),
    "default": StatusWeb(color="Goldenrod", leyenda="Predeterminado"),
    "applied": StatusWeb(color="Green", leyenda="Aplicado"),
}

# <---------------------------------------------------------------------------------------------> #
# Textos unicos
# <---------------------------------------------------------------------------------------------> #


def obtiene_texto_unico() -> str:
    """Genera un texto unico en base a ULID."""
    # Genera un id unico de 26 caracteres
    # Es ID son URL SAFE y se utilizan en los registros principales
    return str(ULID())


# <---------------------------------------------------------------------------------------------> #
# Key / Value config.
# <---------------------------------------------------------------------------------------------> #
class CacaoConfig(database.Model):  # type: ignore[name-defined]
    """Key / Value config."""

    __table_args__ = (database.UniqueConstraint("key", name="uq_cacao_config_key"),)

    id = database.Column(
        database.String(26),
        primary_key=True,
        nullable=False,
        default=obtiene_texto_unico,
    )
    key = database.Column(database.String(50), nullable=False)
    value = database.Column(database.String(500), nullable=False, index=True)


# <---------------------------------------------------------------------------------------------> #
# Contiene campos comunes que se pueden reutilizar en otras tablas que deriven de ellas.
# <---------------------------------------------------------------------------------------------> #
class BaseTabla:
    """Columnas estandar para todas las tablas de la base de datos."""

    # La clave primaria ya crea su índice: un index=True adicional solo
    # duplicaba el índice en los tres motores (#2597).
    id = database.Column(
        database.String(26),
        primary_key=True,
        nullable=False,
        default=obtiene_texto_unico,
    )
    status = database.Column(database.String(50), nullable=True)
    created = database.Column(UTCDateTime(), default=utcnow, nullable=False)
    created_by = database.Column(database.String(26), nullable=True)
    modified = database.Column(
        UTCDateTime(),
        default=utcnow,
        onupdate=utcnow,
        nullable=True,
    )
    modified_by = database.Column(database.String(26), nullable=True)


class BaseTransaccion(BaseTabla):
    """Base para crear transacciones en la entidad."""

    entity = database.Column(database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE))
    book = database.Column(database.String(10), database.ForeignKey(BOOK_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE))
    user_id = database.Column(database.String(26))
    date = database.Column(database.Date())
    reference = database.Column(database.String(50))
    memo = database.Column(database.String(200), nullable=True)
    cancelled_at = database.Column(UTCDateTime(), nullable=True)
    cancelled_by = database.Column(database.String(26), nullable=True)
    cancel_reason = database.Column(database.Text(), nullable=True)
    applied = database.Column(UTCDateTime(), nullable=True)
    serie = database.Column(database.String(100), nullable=True)


# <---------------------------------------------------------------------------------------------> #
# Base for transactional documents with full accounting lifecycle.
# <---------------------------------------------------------------------------------------------> #
class DocBase(BaseTabla):
    """Base para documentos transaccionales con ciclo de vida contable completo."""

    # Vocabulario documental vigente (0 borrador, 1 aprobado/contabilizado,
    # 2 anulado). El nombre del CHECK incluye la tabla para que sea único e
    # identificable por tabla. Las subclases
    # con __table_args__ propio repiten este mismo CHECK porque el de un
    # mixin no se fusiona con el de la subclase.
    # SQLAlchemy invokes this directive with the mapped subclass, not an instance.
    @declared_attr.directive
    def __table_args__(cls) -> tuple[Any, ...]:  # pylint: disable=no-self-argument
        """Declara el CHECK de vocabulario con un nombre único por tabla."""
        # pylint: disable-next=no-member
        return (database.CheckConstraint("docstatus IN (0, 1, 2)", name=f"ck_{cls.__tablename__}_docstatus_vocab"),)

    docstatus = database.Column(database.Integer(), default=0, nullable=False, index=True)
    posting_date = database.Column(database.Date(), nullable=True, index=True)
    document_date = database.Column(database.Date(), nullable=True)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    # Human-readable identifier generated from NamingSeries + Sequence
    document_no = database.Column(database.String(100), nullable=True, index=True)
    naming_series_id = database.Column(
        database.String(26), database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    # External counter support — llevar numeracion paralela externa (cheque, numero fiscal, etc.)
    # external_counter_id: FK al ExternalCounter seleccionado para este documento
    external_counter_id = database.Column(
        database.String(26),
        database.ForeignKey(EXTERNAL_COUNTER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    # external_number: numero fisico asignado (puede ser distinto del sugerido por el contador)
    external_number = database.Column(database.String(100), nullable=True, index=True)
    # Multi-currency support
    transaction_currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    base_currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    # Reversal support (never delete, always reverse)
    is_reversal = database.Column(database.Boolean(), default=False, nullable=False)
    reversal_of = database.Column(database.String(26), nullable=True)
    # Voucher traceability
    voucher_type = database.Column(database.String(50), nullable=True, index=True)
    voucher_id = database.Column(database.String(26), nullable=True, index=True)
    # Optimistic locking — increment on each save to detect concurrent edits
    version = database.Column(database.Integer(), default=1, nullable=False)
    cancelled_at = database.Column(UTCDateTime(), nullable=True)
    cancelled_by = database.Column(database.String(26), nullable=True)
    cancel_reason = database.Column(database.Text(), nullable=True)

    __mapper_args__ = {"version_id_col": version}


# <---------------------------------------------------------------------------------------------> #
# Administración de monedas, localización, tasas de cambio.
# <---------------------------------------------------------------------------------------------> #
class Currency(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Una moneda para los registros de la entidad."""

    __table_args__ = (CheckConstraint("decimals BETWEEN 0 AND 8", name="ck_currency_decimals_range"),)

    code = database.Column(database.String(10), index=True, nullable=False, unique=True)
    name = database.Column(database.String(75), nullable=False)
    decimals = database.Column(database.Integer(), nullable=False, default=2, server_default=text("2"))
    active = database.Column(database.Boolean, nullable=True)
    default = database.Column(database.Boolean, nullable=True)


class ExchangeRate(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Tasa de conversión entre dos monedas distintas."""

    __tablename__ = "exchange_rate"
    __table_args__ = (
        UniqueConstraint("origin", "destination", "date", name="uq_exchange_rate_date"),
        database.CheckConstraint("rate > '0'", name="ck_exchange_rate_positive"),
    )
    origin = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    destination = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    date = database.Column(database.Date(), nullable=False)


# <---------------------------------------------------------------------------------------------> #
# Administración de usuario, roles, grupos y permisos.
# <---------------------------------------------------------------------------------------------> #
class User(UserMixin, database.Model, BaseTabla):  # type: ignore[name-defined]
    """Una entidad con acceso al sistema."""

    __allow_unmapped__ = True

    user = database.Column(database.String(50), unique=True, nullable=False)
    name = database.Column(database.String(80))
    name2 = database.Column(database.String(80))
    last_name = database.Column(database.String(80))
    last_name2 = database.Column(database.String(80))
    e_mail = database.Column(database.String(150), unique=True, nullable=True)
    email_identity = database.Column(database.String(150), nullable=True, index=True)
    password = database.Column(database.LargeBinary(), nullable=False)
    classification = database.Column(database.String(15))
    active = database.Column(database.Boolean())
    auth_version = database.Column(database.Integer(), nullable=False, default=0, server_default="0")
    api_token_hash = database.Column(database.String(64), nullable=True, index=True)
    api_credential_hash = database.Column(database.String(64), nullable=True)
    genre = database.Column(database.String(10))
    birthday = database.Column(database.Date())
    phone = database.Column(database.String(50))
    language = database.Column(database.String(10), nullable=True)
    timezone = database.Column(database.String(64), nullable=True)
    failed_login_count = database.Column(database.Integer(), nullable=False, default=0)
    lockout_until = database.Column(UTCDateTime(), nullable=True)
    last_failed_login = database.Column(UTCDateTime(), nullable=True)
    party_id = database.Column(
        database.String(26), database.ForeignKey(PARTY_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    # Preferencia personal del administrador titular para autoaprobaciones MCP.
    # Es no nula y nace desactivada para usuarios actuales y nuevos; por si sola
    # no autoriza nada: la elegibilidad exige ademas rol admin, acceso efectivo a
    # la compania y cuatro ojos expresamente desactivado (#2842).
    mcp_autoapproval_consent = database.Column(
        database.Boolean(), nullable=False, default=False, server_default=database.false()
    )

    @validates("e_mail")
    def _normalize_email(self, _key: str, value: str | None) -> str | None:
        """Store and index the canonical identity for every ORM email assignment."""
        normalized = normalize_user_email(value)
        self.email_identity = normalized
        return normalized

    @property
    def is_portal_customer(self) -> bool:
        """Retorna verdadero si el usuario puede entrar al portal de clientes."""
        from cacao_accounting.runtime_mode import is_desktop_mode

        if is_desktop_mode():
            return False
        return self.classification == "customer" and bool(self.party_id and self.company)

    @property
    def is_portal_supplier(self) -> bool:
        """Retorna verdadero si el usuario puede entrar al portal de proveedores."""
        from cacao_accounting.runtime_mode import is_desktop_mode

        if is_desktop_mode():
            return False
        return self.classification == "supplier" and bool(self.party_id and self.company)

    @property
    def token(self) -> str | None:
        """Obtiene el token volátil de esta instancia, sin leerlo de la caché.

        El JWT vigente nunca se persiste en claro en la caché: la huella
        ``api_token_hash`` es la autoridad de validación y el valor volátil
        solo vive en la instancia que lo emitió durante la solicitud.
        """
        return getattr(self, "_token_volatile", None)

    @token.setter
    def token(self, value: str | None) -> None:
        """Guarda la huella del JWT vigente; al revocarlo purga legados de la caché."""
        self._token_volatile = value
        self.api_token_hash = hashlib.sha256(value.encode("utf-8")).hexdigest() if value else None
        if value is None and self.id:
            try:
                from cacao_accounting.cache import cache

                cache.delete(f"jwt_token:{self.id}")
            except Exception as exc:
                # Credential-version checks revoke stale JWTs even when cache cleanup is unavailable.
                LOGGER.warning("JWT token cache cleanup failed (%s)", type(exc).__name__)

    def token_matches(self, candidate: str | None) -> bool:
        """Compara un JWT con la huella persistida, sin depender de la caché.

        La huella es la única autoridad: un valor volátil o una caché obsoleta
        no pueden revalidar un token revocado. Las filas previas a la columna
        no tienen huella y requieren un nuevo inicio de sesión.
        """
        if not candidate or not self.api_token_hash:
            return False
        fingerprint = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
        return hmac.compare_digest(self.api_token_hash, fingerprint)

    def set_api_credential(self, value: str | None) -> None:
        """Registra la huella de una credencial de integración.

        La credencial de integración vive en su propia columna para que un
        inicio de sesión de navegador no la reemplace ni la invalide (#2285).
        """
        self.api_credential_hash = hashlib.sha256(value.encode("utf-8")).hexdigest() if value else None

    def api_credential_matches(self, candidate: str | None) -> bool:
        """Compara un JWT de integración con su huella persistida."""
        if not candidate or not self.api_credential_hash:
            return False
        fingerprint = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
        return hmac.compare_digest(self.api_credential_hash, fingerprint)


class Roles(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Roles para las administración de permisos de usuario."""

    name = database.Column(database.String(50), nullable=False, unique=True)
    note = database.Column(database.String(100), nullable=False)


class RolesAccess(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Los roles definen una cantidad de permisos."""

    __table_args__ = (database.Index("ix_roles_access_rol_module", "rol_id", "module_id"),)

    rol_id = database.Column(
        database.String(26), database.ForeignKey(ROLES_ID_COLUMN, ondelete=FK_RESTRICT, onupdate=FK_CASCADE)
    )
    module_id = database.Column(
        database.String(26), database.ForeignKey("modules.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE)
    )
    access = database.Column(database.Boolean, nullable=False, default=False)
    update = database.Column(database.Boolean, nullable=False, default=False)
    set_null = database.Column(database.Boolean, nullable=False, default=False)
    approve = database.Column(database.Boolean, nullable=False, default=False)
    bi = database.Column(database.Boolean, nullable=False, default=False)
    close = database.Column(database.Boolean, nullable=False, default=False)
    setup = database.Column(database.Boolean, nullable=False, default=False)
    view = database.Column(database.Boolean, nullable=False, default=False)
    create = database.Column(database.Boolean, nullable=False, default=False)
    edit = database.Column(database.Boolean, nullable=False, default=False)
    delete = database.Column(database.Boolean, nullable=False, default=False)
    import_ = database.Column(database.Boolean, nullable=False, default=False)
    report = database.Column(database.Boolean, nullable=False, default=False)
    request = database.Column(database.Boolean, nullable=False, default=False)
    validate = database.Column(database.Boolean, nullable=False, default=False)
    approval_rank = database.Column(database.Integer(), nullable=True)


class RolesUser(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Roles dan permisos a los usuarios del sistema."""

    __table_args__ = (
        database.Index("ix_roles_user_role_user", "role_id", "user_id"),
        database.UniqueConstraint("user_id", "role_id", name="uq_roles_user"),
    )

    user_id = database.Column(database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE))
    role_id = database.Column(
        database.String(26), database.ForeignKey(ROLES_ID_COLUMN, ondelete=FK_RESTRICT, onupdate=FK_CASCADE)
    )
    active = database.Column(database.Boolean, nullable=False, default=True, server_default=database.true())


# <---------------------------------------------------------------------------------------------> #
# Administración de módulos del sistema.
# <---------------------------------------------------------------------------------------------> #
class Modules(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Lista de los modulos del sistema."""

    module = database.Column(database.String(50), unique=True, index=True)
    default = database.Column(database.Boolean(), nullable=False)
    enabled = database.Column(database.Boolean(), nullable=True)


# <---------------------------------------------------------------------------------------------> #
# Descripción de la estructura funcional de la entidad (Compañía).
# <---------------------------------------------------------------------------------------------> #
class Entity(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Todas las transacciones se deben grabar a una entidad."""

    __tablename__ = "entity"
    code = database.Column(database.String(10), unique=True, index=True, nullable=False)
    status = database.Column(database.String(50), nullable=True)
    company_name = database.Column(database.String(100), unique=True, nullable=False)
    name = database.Column(database.String(100))
    tax_id = database.Column(database.String(50), unique=True, nullable=False)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE)
    )
    country = database.Column(database.String(2), nullable=True)
    timezone = database.Column(database.String(64), nullable=True)
    entity_type = database.Column(database.String(50))
    tipo_entidad_lista = [
        _l("Asociación"),
        _l("Compañia Limitada"),
        _l("Cooperativa"),
        _l("Sociedad Anonima"),
        _l("Organización sin Fines de Lucro"),
        _l("Persona Natural"),
    ]
    e_mail = database.Column(database.String(150))
    web = database.Column(database.String(50))
    phone1 = database.Column(database.String(50))
    phone2 = database.Column(database.String(50))
    fax = database.Column(database.String(50))
    enabled = database.Column(database.Boolean(), default=True, nullable=False)
    default = database.Column(database.Boolean())
    valuation_method = database.Column(database.String(20), default="moving_average")


class Unit(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Unidad de negocio: sucursal, oficina o area operativa.

    Ademas de ser una entidad organizacional, la Unidad actua como
    dimension analitica de primer nivel en el General Ledger,
    permitiendo analizar resultados por sucursal o punto de operacion.
    """

    __table_args__ = (
        database.UniqueConstraint("entity", "code", name="unidad_unica"),
        database.UniqueConstraint("entity", "id", name="uq_unit_entity_id"),
        database.ForeignKeyConstraint(
            ["entity", "parent_id"],
            ["unit.entity", UNIT_ID],
            name="fk_unit_parent_same_entity",
            ondelete=FK_RESTRICT,
            onupdate=FK_RESTRICT,
        ),
    )
    code = database.Column(database.String(10), index=True, unique=True)
    # unique=True se conserva a proposito: gl_entry.unit_code, stock_entry.unit_code y
    # petty_cash_voucher/expense.unit_code referencian esta columna por codigo, y una
    # clave ajena solo puede apuntar a una fila. La regla de negocio sigue siendo por
    # compania (unidad_unica); el indice global protege las referencias del ledger (#2619).
    name = database.Column(database.String(50), nullable=False)
    entity = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    enabled = database.Column(database.Boolean(), nullable=True)
    parent_id = database.Column(
        database.String(26), database.ForeignKey(UNIT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    level = database.Column(database.Integer(), default=0)
    path = database.Column(database.String(500), nullable=True)

    @property
    def parent(self):
        """Return the parent Unit or None if this is a root node."""
        if not self.parent_id:
            return None
        return database.session.get(Unit, self.parent_id)

    @property
    def children(self):
        """Return the list of direct child Unit records."""
        return database.session.execute(database.select(Unit).filter_by(parent_id=self.id)).scalars().all()

    @property
    def ancestors(self):
        """Return the ordered list of ancestor Unit records from closest to farthest."""
        res = []
        curr = self.parent
        visited = set()
        while curr:
            if curr.id in visited:
                break
            visited.add(curr.id)
            res.append(curr)
            curr = curr.parent
        return res

    @property
    def descendants(self):
        """Return the flat list of all descendant Unit records (recursive)."""
        return _get_hierarchy_descendants(self, Unit)


# <---------------------------------------------------------------------------------------------> #
# Multi-Ledger: soporte para multiples libros contables paralelos.
# Ejemplos: Fiscal (NIO), NIIF/IFRS (USD), Board Review, Tax Book, etc.
# Un solo documento genera multiples gl_entry, una por libro activo.
# <---------------------------------------------------------------------------------------------> #


class Book(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Libro contable — cada compania puede tener multiples libros paralelos.

    Ejemplos de libros:
    - Fiscal (moneda local, normas fiscales)
    - NIIF/IFRS (USD, normas internacionales)
    - Board Review (consolidacion gerencial)
    - Tax Book (calculo de impuestos)

    Cada transaccion genera una entrada en gl_entry por cada libro activo.
    """

    __table_args__ = (database.UniqueConstraint("entity", "code", name="libro_unico"),)
    # unique=True es la identidad que usan comprobante_contable.book, import_batch y
    # ledger_mapping_rule al referenciar el libro por codigo. La unicidad real de
    # negocio la define libro_unico (entity, code); el indice global protege las
    # referencias y por eso no se retira sin redisenar esas claves ajenas (#2619).
    code = database.Column(database.String(10), unique=True, index=True, nullable=False)
    name = database.Column(database.String(100), nullable=False)
    entity = database.Column(database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE))
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    # Los libros nacen activos: el estado NULL ya no se interpreta como activo.
    status = database.Column(database.String(50), nullable=True, default="activo")
    # El libro primario es la fuente de verdad base
    is_primary = database.Column(database.Boolean(), default=False, nullable=False)
    default = database.Column(database.Boolean())
    # Reglas especificas del libro (JSON: ajustes de depreciacion, etc.)
    mapping_rules = database.Column(database.Text(), nullable=True)


class LedgerMappingRule(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Regla de diferencia entre libros contables.

    Define ajustes automaticos entre el libro primario y libros secundarios.
    Ejemplo: cuenta de depreciacion diferente entre libro fiscal e IFRS.
    """

    __tablename__ = "ledger_mapping_rule"
    source_book = database.Column(
        database.String(10),
        database.ForeignKey(BOOK_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    target_book = database.Column(
        database.String(10),
        database.ForeignKey(BOOK_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    source_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    target_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    rule_description = database.Column(database.String(200), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class FiscalYear(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Anio fiscal de una entidad."""

    __tablename__ = "fiscal_year"
    __table_args__ = (
        database.UniqueConstraint("entity", "name", name="uq_fiscal_year_name"),
        database.CheckConstraint("year_start_date <= year_end_date", name="ck_fiscal_year_start_le_end"),
    )
    entity = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    name = database.Column(database.String(50), nullable=False)
    year_start_date = database.Column(database.Date(), nullable=False)
    year_end_date = database.Column(database.Date(), nullable=False)
    is_closed = database.Column(database.Boolean(), default=False, nullable=False)
    financial_closed = database.Column(database.Boolean(), default=False, nullable=False)
    closing_voucher_id = database.Column(
        database.String(26),
        database.ForeignKey(
            VOUCHER_ID, ondelete=FK_SET_NULL, use_alter=True, onupdate=FK_CASCADE, name="fk_fiscal_year_closing_voucher"
        ),
        nullable=True,
    )


class AccountingPeriod(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Todas las transaciones deben estar vinculadas a un periodo contable."""

    entity = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), index=True
    )
    fiscal_year_id = database.Column(
        database.String(26), database.ForeignKey(FISCAL_YEAR_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    name = database.Column(database.String(50), nullable=False)
    status = database.Column(database.String(50))
    enabled = database.Column(database.Boolean(), index=True)
    # Periodo cerrado: no se permiten nuevas transacciones
    is_closed = database.Column(database.Boolean(), default=False, nullable=False)
    start = database.Column(database.Date(), nullable=False)
    end = database.Column(database.Date(), nullable=False)

    # Expresión con objetos columna (no texto): «end» es palabra reservada
    # en PostgreSQL y cada dialecto debe citarla a su manera.
    __table_args__ = (database.CheckConstraint(start <= end, name="ck_accounting_period_start_le_end"),)


class Accounts(database.Model, BaseTabla):  # type: ignore[name-defined]
    """La base de contabilidad es el catalogo de cuentas."""

    __table_args__ = (database.UniqueConstraint("entity", "code", name="cta_unica"),)
    active = database.Column(database.Boolean(), index=True)
    enabled = database.Column(database.Boolean(), index=True)
    entity = database.Column(database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE))
    # Sin indice unico global: varias companias pueden operar sobre el mismo plan de
    # cuentas y repetir el codigo es valido. La unicidad la exige solo cta_unica,
    # dentro de la compania (#2619).
    code = database.Column(database.String(50), index=True)
    name = database.Column(database.String(100))
    group = database.Column(database.Boolean())
    parent = database.Column(database.String(50), nullable=True, index=True)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    # Activo, Pasivo, Patrimonio, Ingresos, Gastos
    classification = database.Column(database.String(50), index=True)
    # Efectivo, Cta. Bancaria, Inventario, Por Cobrar, Por Pagar
    type_ = database.Column(database.String(50))
    # receivable, payable, bank, cash, expense, income, asset, liability
    account_type = database.Column(database.String(50), nullable=True, index=True)


class CostCenter(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Centro de Costos — dimension analitica para clasificacion de gastos e ingresos."""

    __table_args__ = (database.UniqueConstraint("entity", "code", name="cc_unico"),)
    active = database.Column(database.Boolean(), index=True)
    default = database.Column(database.Boolean())
    enabled = database.Column(database.Boolean(), index=True)
    entity = database.Column(database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE))
    # Mismo criterio que Accounts: cc_unico reserva el codigo dentro de la compania y
    # distintas companias pueden usar el mismo (#2619).
    code = database.Column(database.String(10), index=True)
    name = database.Column(database.String(100))
    group = database.Column(database.Boolean())
    parent = database.Column(database.String(100), nullable=True, index=True)


class BusinessUnit(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Unidad de Negocio — dimension organizacional para segmentar operaciones."""

    __tablename__ = "business_unit"
    __table_args__ = (database.UniqueConstraint("entity", "code", name="bu_unico"),)
    active = database.Column(database.Boolean(), index=True)
    entity = database.Column(database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE))
    code = database.Column(database.String(10), index=True)
    name = database.Column(database.String(100))
    parent_id = database.Column(
        database.String(26), database.ForeignKey("business_unit.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    level = database.Column(database.Integer(), default=0)
    path = database.Column(database.String(500), nullable=True)

    @property
    def parent(self):
        """Return the parent BusinessUnit or None if this is a root node."""
        if not self.parent_id:
            return None
        return database.session.get(BusinessUnit, self.parent_id)

    @property
    def children(self):
        """Return the list of direct child BusinessUnit records."""
        return database.session.execute(database.select(BusinessUnit).filter_by(parent_id=self.id)).scalars().all()

    @property
    def ancestors(self):
        """Return the ordered list of ancestor BusinessUnit records from closest to farthest."""
        res = []
        curr = self.parent
        visited = set()
        while curr:
            if curr.id in visited:
                break
            visited.add(curr.id)
            res.append(curr)
            curr = curr.parent
        return res

    @property
    def descendants(self):
        """Return the flat list of all descendant BusinessUnit records (recursive)."""
        return _get_hierarchy_descendants(self, BusinessUnit)


class Project(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Proyecto — dimension analitica con presupuesto y fechas definidas."""

    __table_args__ = (
        database.UniqueConstraint("entity", "code", name="py_unico"),
        database.UniqueConstraint("entity", "id", name="uq_project_entity_id"),
        database.ForeignKeyConstraint(
            ["entity", "parent_id"],
            ["project.entity", PROJECT_ID],
            name="fk_project_parent_same_entity",
            ondelete=FK_RESTRICT,
            onupdate=FK_RESTRICT,
        ),
    )
    enabled = database.Column(database.Boolean(), index=True)
    entity = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    code = database.Column(database.String(10), index=True, unique=True)
    # Mismo criterio que Unit: gl_entry.project_code y stock_entry_item.project_code
    # apuntan a este codigo, asi que la unicidad global sostiene esas claves ajenas
    # mientras py_unico mantiene la regla de negocio por compania (#2619).
    name = database.Column(database.String(100))
    start = database.Column(database.Date())
    end = database.Column(database.Date())
    budget = database.Column(ExactNumeric(precision=20, scale=2), nullable=True)
    budget_currency_code = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    parent_id = database.Column(
        database.String(26), database.ForeignKey(PROJECT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    level = database.Column(database.Integer(), default=0)
    path = database.Column(database.String(500), nullable=True)
    capitalizable = database.Column(database.Boolean(), default=False)
    capitalization_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )

    @property
    def parent(self):
        """Return the parent Project or None if this is a root node."""
        if not self.parent_id:
            return None
        return database.session.get(Project, self.parent_id)

    @property
    def children(self):
        """Return the list of direct child Project records."""
        return database.session.execute(database.select(Project).filter_by(parent_id=self.id)).scalars().all()

    @property
    def ancestors(self):
        """Return the ordered list of ancestor Project records from closest to farthest."""
        res = []
        curr = self.parent
        visited = set()
        while curr:
            if curr.id in visited:
                break
            visited.add(curr.id)
            res.append(curr)
            curr = curr.parent
        return res

    @property
    def descendants(self):
        """Return the flat list of all descendant Project records (recursive)."""
        return _get_hierarchy_descendants(self, Project)


# <---------------------------------------------------------------------------------------------> #
# Series e Identificadores — Framework robusto multi-contexto.
# <---------------------------------------------------------------------------------------------> #
class NamingSeries(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Define el formato logico de una serie de numeracion.

    Soporta tokens dinamicos basados en posting_date (no created_at):
    *YYYY*, *YY*, *MMM*, *MM*, *DD*, *COMP*

    Ejemplo: CHOCO-SI-*YYYY*-*MMM*-

    Regla de negocio: como maximo una serie puede ser predeterminada (is_default=True)
    por combinacion de entity_type + company. Para series globales, company=NULL.
    """

    __tablename__ = "naming_series"
    __table_args__ = (
        database.UniqueConstraint("entity_type", "company", "name", name="uq_naming_series_name"),
        Index(
            "uq_naming_series_default_company",
            "entity_type",
            "company",
            unique=True,
            sqlite_where=text("is_default = 1 AND company IS NOT NULL"),
            postgresql_where=text("is_default IS TRUE AND company IS NOT NULL"),
        ).ddl_if(dialect=DDL_DIALECTS),
        Index(
            "uq_naming_series_default_global",
            "entity_type",
            unique=True,
            sqlite_where=text("is_default = 1 AND company IS NULL"),
            postgresql_where=text("is_default IS TRUE AND company IS NULL"),
        ).ddl_if(dialect=DDL_DIALECTS),
    )
    name = database.Column(database.String(100), nullable=False)
    # Tipo de entidad: sales_invoice, payment_entry, journal_entry, etc.
    entity_type = database.Column(database.String(50), nullable=False, index=True)
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    prefix_template = database.Column(database.String(100), nullable=False)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)
    # Solo una serie activa puede ser predeterminada por entity_type + company.
    is_default = database.Column(database.Boolean(), default=False, nullable=False, index=True)


class DefaultScopeLock(database.Model):  # type: ignore[name-defined]
    """Fila estable para serializar cambios en valores predeterminados."""

    __tablename__ = "default_scope_lock"
    scope_key = database.Column(database.String(64), primary_key=True, nullable=False)


class Sequence(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Contador fisico para una serie.

    Permite multiples secuencias por serie:
    - Cheques Banco A, Cheques Banco B, Transferencias
    - POS1, POS2, POS3
    - Serie fiscal autorizada por gobierno
    """

    __tablename__ = "sequence"
    __table_args__ = (database.CheckConstraint("increment > 0", name="ck_sequence_increment_positive"),)
    name = database.Column(database.String(100), nullable=False)
    current_value = database.Column(database.Integer(), default=0, nullable=False)
    increment = database.Column(database.Integer(), default=1, nullable=False)
    # Padding: 5 => 00001, 8 => 00000001
    padding = database.Column(database.Integer(), default=5, nullable=False)
    # never, yearly, monthly
    reset_policy = database.Column(database.String(20), default="never", nullable=False)


class SequencePeriodCounter(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Contador de una secuencia para un periodo de numeracion.

    Cada politica de reinicio (anual o mensual) mantiene su propio contador,
    de modo que un documento retroactivo consume el consecutivo de su periodo
    y no reutiliza numeros de otro periodo ni reinicia el actual.
    """

    __tablename__ = "sequence_period_counter"
    __table_args__ = (database.UniqueConstraint("sequence_id", "period_key", name="uq_sequence_period_counter"),)
    sequence_id = database.Column(
        database.String(26),
        database.ForeignKey(SEQUENCE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    # 'global' para politica never; YYYY para anual; YYYY-MM para mensual
    period_key = database.Column(database.String(20), nullable=False, index=True)
    current_value = database.Column(database.Integer(), default=0, nullable=False)


class SeriesSequenceMap(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Mapa N:M entre series y secuencias — flexibilidad maxima."""

    __tablename__ = "series_sequence_map"
    naming_series_id = database.Column(
        database.String(26),
        database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    sequence_id = database.Column(
        database.String(26),
        database.ForeignKey(SEQUENCE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    priority = database.Column(database.Integer(), default=0, nullable=False)
    # Condicion JSON para seleccion dinamica (banco, metodo de pago, etc.)
    condition = database.Column(database.Text(), nullable=True)


class GeneratedIdentifierLog(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Auditoria obligatoria de identificadores generados.

    Los folios comerciales son únicos por compañía y tipo documental; dos
    compañías pueden coincidir. Los identificadores internos, registrados sin
    compañía, conservan su unicidad global. Los tokens se resuelven usando
    posting_date, nunca created_at. Un identificador emitido no se libera ni se
    reutiliza; si un borrador se numeró con datos incorrectos, debe anularse y
    crearse un registro nuevo.
    """

    __tablename__ = "generated_identifier_log"
    __table_args__ = (
        database.Index(
            "uq_generated_identifier_log_company_type_identifier",
            "company",
            "entity_type",
            "full_identifier",
            unique=True,
        ),
        Index(
            "uq_generated_identifier_log_global_identifier",
            "full_identifier",
            unique=True,
            sqlite_where=text("company IS NULL"),
            postgresql_where=text("company IS NULL"),
        ).ddl_if(dialect=DDL_DIALECTS),
    )
    entity_type = database.Column(database.String(50), nullable=False, index=True)
    entity_id = database.Column(database.String(26), nullable=False, index=True)
    full_identifier = database.Column(database.String(200), nullable=False)
    sequence_id = database.Column(
        database.String(26), database.ForeignKey(SEQUENCE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    # Periodo de numeracion consumido: YYYY, YYYY-MM o global.
    sequence_period = database.Column(database.String(20), nullable=True, index=True)
    generated_at = database.Column(UTCDateTime(), default=utcnow, nullable=False)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    posting_date = database.Column(database.Date(), nullable=True)


class ExternalCounter(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Contador externo para numeraciones fuera del control directo del sistema.

    Representa numeraciones fisicas, fiscales o bancarias: chequeras, resoluciones
    fiscales, recibos preimpresos, etc.

    El sistema sugiere el siguiente numero pero el usuario conserva control
    operativo. Toda modificacion del ultimo numero usado queda auditada en
    ExternalCounterAuditLog.
    """

    __tablename__ = "external_counter"
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    name = database.Column(database.String(100), nullable=False)
    # Tipo: checkbook, fiscal, receipt, bank_transfer, other
    counter_type = database.Column(database.String(50), nullable=True)
    prefix = database.Column(database.String(30), nullable=True)
    last_used = database.Column(database.Integer(), default=0, nullable=False)
    padding = database.Column(database.Integer(), default=5, nullable=False)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)
    description = database.Column(database.Text(), nullable=True)
    # Relacion opcional con una NamingSeries interna
    naming_series_id = database.Column(
        database.String(26), database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )

    @property
    def next_suggested(self) -> int:
        """Devuelve el siguiente numero externo sugerido."""
        return (self.last_used or 0) + 1

    @property
    def next_suggested_formatted(self) -> str:
        """Devuelve el siguiente numero externo formateado con padding y prefijo."""
        val = self.next_suggested
        prefix = self.prefix or ""
        return f"{prefix}{str(val).zfill(self.padding or 5)}"


class ExternalCounterAuditLog(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Bitacora de auditoria obligatoria de cambios en contadores externos.

    Registra cada ajuste al campo last_used de ExternalCounter.
    El motivo es obligatorio para garantizar trazabilidad operativa completa.
    """

    __tablename__ = "external_counter_audit_log"
    external_counter_id = database.Column(
        database.String(26),
        database.ForeignKey(EXTERNAL_COUNTER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    previous_value = database.Column(database.Integer(), nullable=False)
    new_value = database.Column(database.Integer(), nullable=False)
    # Motivo obligatorio por politica de negocio
    reason = database.Column(database.Text(), nullable=False)
    changed_by = database.Column(database.String(26), nullable=True)
    changed_at = database.Column(UTCDateTime(), default=utcnow, nullable=False)


class SeriesExternalCounterMap(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Mapa N:M entre series y contadores externos — un contador por tipo de operacion.

    Permite que una misma serie tenga multiples contadores externos asociados,
    seleccionados dinamicamente mediante condition_json.

    Ejemplo: Serie PAY puede tener:
    - Contador "Chequera BANPRO": condition_json = {"payment_method": "check", "bank": "BANPRO"}
    - Contador "Chequera BDF":    condition_json = {"payment_method": "check", "bank": "BDF"}
    - Sin condicion (prioridad 0): contador predeterminado para transferencias

    El campo condition_json soporta claves arbitrarias del contexto del documento:
    payment_method, bank_account_id, party_type, etc.
    """

    __tablename__ = "series_external_counter_map"
    naming_series_id = database.Column(
        database.String(26),
        database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    external_counter_id = database.Column(
        database.String(26),
        database.ForeignKey(EXTERNAL_COUNTER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    priority = database.Column(database.Integer(), default=0, nullable=False)
    # JSON con condiciones para seleccion dinamica. Ejemplo:
    # {"payment_method": "check", "bank_account_id": "abc123"}
    condition_json = database.Column(database.Text(), nullable=True)


class ExternalNumberUsage(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Registro de uso de numeros externos por documento.

    Garantiza unicidad de (external_counter_id, external_number):
    un mismo numero externo no puede asignarse dos veces al mismo contador.
    Permite trazabilidad completa: saber que documento uso que cheque/numero fiscal.
    """

    __tablename__ = "external_number_usage"
    __table_args__ = (UniqueConstraint("external_counter_id", "external_number", name="uq_external_number_per_counter"),)
    external_counter_id = database.Column(
        database.String(26),
        database.ForeignKey(EXTERNAL_COUNTER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    # Numero externo como string para soportar prefijos alfanumericos
    external_number = database.Column(database.String(100), nullable=False, index=True)
    # Tipo y ID del documento que uso este numero
    entity_type = database.Column(database.String(50), nullable=False, index=True)
    entity_id = database.Column(database.String(26), nullable=False, index=True)
    # Valor entero del numero para facilitar validaciones de rango
    sequence_value = database.Column(database.Integer(), nullable=True)
    recorded_at = database.Column(UTCDateTime(), default=utcnow, nullable=False)


# <---------------------------------------------------------------------------------------------> #
# Party System — Clientes y Proveedores (entidades globales).
# <---------------------------------------------------------------------------------------------> #
class PartyGroup(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Categoria global para clasificar clientes y proveedores."""

    __tablename__ = "party_group"
    __table_args__ = (UniqueConstraint("group_type", "name", name="uq_party_group_type_name"),)
    # customer, supplier
    group_type = database.Column(database.String(20), nullable=False, index=True)
    name = database.Column(database.String(100), nullable=False)
    description = database.Column(database.Text(), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class Party(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Entidad global para terceros (clientes y proveedores).

    Los terceros son globales — no pertenecen a una sola compania.
    La activacion por compania se gestiona mediante CompanyParty.
    Un tercero puede ser cliente, proveedor o ambos simultaneamente.
    """

    __tablename__ = "party"
    code = database.Column(database.String(50), unique=True, index=True, nullable=False)
    is_customer = database.Column(database.Boolean(), default=False, nullable=False)
    is_supplier = database.Column(database.Boolean(), default=False, nullable=False)
    party_group_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_GROUP_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    name = database.Column(database.String(150), nullable=False)
    comercial_name = database.Column(database.String(150), nullable=True)
    fiscal_name = database.Column(database.String(150), nullable=True)
    tax_id = database.Column(database.String(50), nullable=True, index=True)
    # Clave fiscal normalizada y única globalmente (#1051). `tax_id` conserva
    # la representación capturada.
    tax_id_key = database.Column(database.String(50), nullable=True, unique=True, index=True)
    nationality_type = database.Column(database.String(20), nullable=True)
    person_type = database.Column(database.String(20), nullable=True)
    primary_phone = database.Column(database.String(50), nullable=True)
    primary_email = database.Column(database.String(150), nullable=True)
    website = database.Column(database.String(150), nullable=True)
    primary_address_line1 = database.Column(database.String(200), nullable=True)
    primary_address_line2 = database.Column(database.String(200), nullable=True)
    primary_address_city = database.Column(database.String(100), nullable=True)
    primary_address_state = database.Column(database.String(100), nullable=True)
    primary_address_country = database.Column(database.String(100), nullable=True)
    primary_address_postal_code = database.Column(database.String(20), nullable=True)
    legal_representative_name = database.Column(database.String(150), nullable=True)
    legal_representative_id = database.Column(database.String(50), nullable=True)
    legal_representative_position = database.Column(database.String(100), nullable=True)
    legal_representative_email = database.Column(database.String(150), nullable=True)
    legal_representative_phone = database.Column(database.String(50), nullable=True)
    legal_constitution_date = database.Column(database.Date(), nullable=True)
    legal_constitution_place = database.Column(database.String(150), nullable=True)
    legal_registration_number = database.Column(database.String(100), nullable=True)
    legal_notification_address = database.Column(database.Text(), nullable=True)
    legal_notes = database.Column(database.Text(), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False, index=True)


class Contact(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Contacto de un tercero."""

    __tablename__ = "contact"
    first_name = database.Column(database.String(100), nullable=False)
    last_name = database.Column(database.String(100), nullable=True)
    email = database.Column(database.String(150), nullable=True)
    phone = database.Column(database.String(50), nullable=True)
    mobile = database.Column(database.String(50), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False, index=True)


class Address(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Direccion de un tercero."""

    __tablename__ = "address"
    address_line1 = database.Column(database.String(200), nullable=False)
    address_line2 = database.Column(database.String(200), nullable=True)
    city = database.Column(database.String(100), nullable=True)
    state = database.Column(database.String(100), nullable=True)
    country = database.Column(database.String(100), nullable=True)
    postal_code = database.Column(database.String(20), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class PartyContact(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Relacion N:M entre terceros y contactos."""

    __tablename__ = "party_contact"
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    contact_id = database.Column(
        database.String(26),
        database.ForeignKey(CONTACT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    # #1777: el contacto es global, pero su visibilidad operativa se asocia a
    # la compañía del vínculo. NULL en filas legacy: no se exponen hasta migrar
    # con una regla explícita.
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    # billing, sales, purchasing, logistics, support, primary
    role = database.Column(database.String(30), nullable=True)


class PartyAddress(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Relacion N:M entre terceros y direcciones."""

    __tablename__ = "party_address"
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    address_id = database.Column(
        database.String(26),
        database.ForeignKey(ADDRESS_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    # billing, shipping, office, branch, warehouse
    address_type = database.Column(database.String(30), nullable=True)
    is_primary = database.Column(database.Boolean(), default=False, nullable=False)


class PaymentTerms(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Condiciones de pago para terceros.

    Define plazos, descuentos por pronto pago y politica de vencimiento.
    """

    __tablename__ = "payment_terms"
    name = database.Column(database.String(100), nullable=False, unique=True)
    description = database.Column(database.Text(), nullable=True)
    # Days from posting_date until payment is due
    due_days = database.Column(database.Integer(), default=0, nullable=False)
    # Days from posting_date to qualify for early payment discount
    discount_days = database.Column(database.Integer(), nullable=True)
    # Percentage discount for early payment (e.g. 2.5 = 2.5%)
    discount_percent = database.Column(ExactNumeric(precision=5, scale=2), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


PAYMENT_TERMS_ID = "payment_terms.id"


@event.listens_for(Party, "before_insert")
def _set_party_tax_id_key(mapper, connection, target: Party) -> None:
    """Calcula la clave fiscal normalizada al insertar un tercero."""
    from cacao_accounting.party_identity import normalize_tax_id

    target.tax_id_key = normalize_tax_id(target.tax_id)


@event.listens_for(Party, "before_update")
def _update_party_tax_id_key(mapper, connection, target: Party) -> None:
    """Recalcula la clave solo cuando cambia la identificación fiscal.

    Un duplicado histórico queda deliberadamente con clave nula; editar otros
    campos (rol, nombre, grupo) no debe reactivarlo y provocar un conflicto
    de unicidad (#1051, QA2 O-3).
    """
    from cacao_accounting.party_identity import normalize_tax_id

    state: Any = inspect(target)
    if not state.attrs.tax_id.history.has_changes():
        return
    target.tax_id_key = normalize_tax_id(target.tax_id)


class CompanyParty(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Activa el uso de un tercero dentro de una compania."""

    __tablename__ = "company_party"
    __table_args__ = (UniqueConstraint("company", "party_id", name="uq_company_party"),)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    party = database.relationship("Party", foreign_keys=[party_id])
    is_active = database.Column(database.Boolean(), default=True, nullable=False)
    credit_limit = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    payment_terms_id = database.Column(
        database.String(26),
        database.ForeignKey(PAYMENT_TERMS_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    tax_template_id = database.Column(
        database.String(26),
        database.ForeignKey(TAX_TEMPLATE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    default_tax_rule_id = database.Column(
        database.String(26),
        database.ForeignKey("tax_rule.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    default_price_list_id = database.Column(
        database.String(26),
        database.ForeignKey("price_list.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    allow_purchase_invoice_without_order = database.Column(database.Boolean(), default=False, nullable=False)
    allow_purchase_invoice_without_receipt = database.Column(database.Boolean(), default=False, nullable=False)
    default_cost_center = database.Column(database.String(10), nullable=True)
    default_business_unit = database.Column(database.String(10), nullable=True)
    block_overdue = database.Column(database.Boolean(), default=False, nullable=False)


# <---------------------------------------------------------------------------------------------> #
# Inventory — Items, UOM, Almacenes y Stock.
# <---------------------------------------------------------------------------------------------> #
class UOM(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Unidad de medida."""

    __tablename__ = "uom"
    code = database.Column(database.String(20), unique=True, index=True, nullable=False)
    name = database.Column(database.String(100), nullable=False)
    is_active = database.Column(database.Boolean(), default=True, nullable=False, index=True)


class Item(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Articulo o servicio.

    Reglas de clasificacion:
    - service: nunca es stock_item
    - goods + is_stock_item=True: afecta inventario y stock_ledger_entry
    - goods + is_stock_item=False: gasto directo, no afecta inventario
    """

    __tablename__ = "item"
    code = database.Column(database.String(50), unique=True, index=True, nullable=False)
    name = database.Column(database.String(200), nullable=False)
    description = database.Column(database.Text(), nullable=True)
    # goods, service
    item_type = database.Column(database.String(20), nullable=False, index=True)
    is_stock_item = database.Column(database.Boolean(), default=False, nullable=False)
    is_purchase_item = database.Column(database.Boolean(), default=True, nullable=False)
    is_sale_item = database.Column(database.Boolean(), default=True, nullable=False)
    item_category_id = database.Column(
        database.String(26),
        database.ForeignKey(ITEM_CATEGORY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    has_batch = database.Column(database.Boolean(), default=False, nullable=False)
    has_serial_no = database.Column(database.Boolean(), default=False, nullable=False)
    has_expiry_date = database.Column(database.Boolean(), default=False, nullable=False)
    default_uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    purchase_uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    sale_uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    weight = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    weight_uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    volume = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    volume_uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_warehouse_id = database.Column(
        database.String(20),
        database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    default_supplier_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    allow_negative_stock = database.Column(database.Boolean(), default=False, nullable=False)
    min_stock_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    max_stock_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    reorder_level = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    standard_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    last_purchase_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    brand = database.Column(database.String(100), nullable=True)
    model_name = database.Column(database.String(100), nullable=True)
    barcode = database.Column(database.String(100), nullable=True)
    image_path = database.Column(database.String(500), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False, index=True)


class ItemProperty(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Propiedad comercial textual de un artículo.

    La identidad del valor se conserva en ``property_code`` y ``value_code``;
    ``display_value`` es únicamente la etiqueta visible y puede cambiar sin
    alterar la combinación vendible. Cada artículo admite una fila por código
    de propiedad.
    """

    __tablename__ = "item_property"
    __table_args__ = (UniqueConstraint("item_code", "property_code", name="uq_item_property"),)
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    property_code = database.Column(database.String(50), nullable=False, index=True)
    value_code = database.Column(database.String(50), nullable=False)
    display_value = database.Column(database.String(150), nullable=False)


class EcommerceProductGroup(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Ficha comercial de un grupo de variantes vendibles.

    El grupo no tiene saldo, precio ni participación documental: cada
    combinación publicable es un ``Item`` con su propio SKU.
    """

    __tablename__ = "ecommerce_product_group"
    __table_args__ = (UniqueConstraint("company", "code", name="uq_ecommerce_product_group"),)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    code = database.Column(database.String(50), nullable=False, index=True)
    name = database.Column(database.String(200), nullable=False)
    is_active = database.Column(database.Boolean(), default=True, nullable=False, index=True)


class EcommerceProductGroupAxis(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Eje ordenado de un grupo comercial definido por código de propiedad."""

    __tablename__ = "ecommerce_product_group_axis"
    __table_args__ = (
        UniqueConstraint("group_id", "property_code", name="uq_ecommerce_group_axis_property"),
        UniqueConstraint("group_id", "position", name="uq_ecommerce_group_axis_position"),
    )
    group_id = database.Column(
        database.String(26),
        database.ForeignKey("ecommerce_product_group.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    property_code = database.Column(database.String(50), nullable=False)
    position = database.Column(database.Integer(), nullable=False)


class EcommerceProductGroupItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Miembro vendible de un grupo comercial; siempre referencia un SKU real."""

    __tablename__ = "ecommerce_product_group_item"
    __table_args__ = (
        UniqueConstraint("group_id", "item_code", name="uq_ecommerce_group_item"),
        UniqueConstraint("company", "item_code", name="uq_ecommerce_group_item_company"),
    )
    group_id = database.Column(
        database.String(26),
        database.ForeignKey("ecommerce_product_group.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )


class ItemUOMConversion(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Conversiones de unidades de medida por item (no globales)."""

    __tablename__ = "item_uom_conversion"
    __table_args__ = (UniqueConstraint("item_code", "from_uom", "to_uom", name="uq_item_uom_conv"),)
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    from_uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    to_uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    conversion_factor = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)


class Warehouse(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Almacen o bodega."""

    __tablename__ = "warehouse"
    __table_args__ = (
        UniqueConstraint("company", "code", name="uq_warehouse_code"),
        UniqueConstraint("code", name="uq_warehouse_code_global"),
    )
    code = database.Column(database.String(20), nullable=False)
    name = database.Column(database.String(150), nullable=False)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    parent_warehouse = database.Column(database.String(20), nullable=True)
    is_group = database.Column(database.Boolean(), default=False, nullable=False)
    is_active = database.Column(database.Boolean(), default=True, nullable=False, index=True)


class WarehouseCompanyAccount(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Configuración contable de una bodega por compañía."""

    __tablename__ = "warehouse_company_account"
    __table_args__ = (
        UniqueConstraint("warehouse_code", "company", name="uq_warehouse_company_account"),
        ForeignKeyConstraint(["warehouse_code"], ["warehouse.code"], ondelete=FK_RESTRICT),
        ForeignKeyConstraint(["company"], ["entity.code"], ondelete=FK_RESTRICT),
        ForeignKeyConstraint(["inventory_account_id"], ["accounts.id"], ondelete=FK_RESTRICT),
    )
    warehouse_code = database.Column(database.String(20), nullable=False, index=True)
    company = database.Column(database.String(10), nullable=False, index=True)
    inventory_account_id = database.Column(database.String(26), nullable=True, index=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class ItemCategory(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Categoria para clasificar items de inventario."""

    __tablename__ = "item_category"
    name = database.Column(database.String(100), nullable=False)
    description = database.Column(database.Text(), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class Batch(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Lote de un item inventariable."""

    __tablename__ = "batch"
    __table_args__ = (UniqueConstraint("item_code", "batch_no", name="uq_batch"),)
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    batch_no = database.Column(database.String(100), nullable=False, index=True)
    expiry_date = database.Column(database.Date(), nullable=True)
    manufacturing_date = database.Column(database.Date(), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class SerialNumber(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Numero de serie de un item inventariable."""

    __tablename__ = "serial_number"
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    serial_no = database.Column(database.String(100), nullable=False, unique=True, index=True)
    serial_status = database.Column(database.String(20), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    purchase_date = database.Column(database.Date(), nullable=True)
    warranty_expiry_date = database.Column(database.Date(), nullable=True)


class StockEntry(database.Model, DocBase):  # type: ignore[name-defined]
    """Entrada de almacen (movimiento de inventario)."""

    __tablename__ = "stock_entry"
    __table_args__ = (
        database.Index("ix_stock_entry_company_docstatus", "company", "docstatus"),
        database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_stock_entry_docstatus_vocab"),
    )
    # receipt, issue, transfer
    purpose = database.Column(database.String(30), nullable=False, index=True)
    from_warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    to_warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    total_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    adjustment_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    cost_center_code = database.Column(database.String(10), nullable=True)
    unit_code = database.Column(
        database.String(10), database.ForeignKey(_UNIT_CODE_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    project_code = database.Column(
        database.String(10), database.ForeignKey(_PROJECT_CODE_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.Text(), nullable=True)


class StockEntryItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de una entrada de almacen."""

    __tablename__ = "stock_entry_item"
    __table_args__ = (database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_sei_amount_non_negative"),)
    stock_entry_id = database.Column(
        database.String(26),
        database.ForeignKey("stock_entry.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    source_warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    target_warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    basic_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    batch_id = database.Column(
        database.String(26), database.ForeignKey(BATCH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    expiry_date = database.Column(database.Date(), nullable=True)
    serial_no = database.Column(database.String(100), nullable=True)
    # Decision #1888: solo centro de costo, proyecto y observaciones forman parte
    # del detalle; la cuenta contable se resuelve por reglas de contabilización.
    cost_center_code = database.Column(database.String(10), nullable=True)
    project_code = database.Column(
        database.String(10), database.ForeignKey(_PROJECT_CODE_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.Text(), nullable=True)
    valuation_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    current_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    counted_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    qty_difference = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    current_valuation_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    target_valuation_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    current_stock_value = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    target_stock_value = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    stock_value_difference = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)

    @property
    def rate(self) -> Decimal | None:
        """Alias de basic_rate para compatibilidad con validacion generica."""
        return self.basic_rate


class StockLedgerEntry(database.Model):  # type: ignore[name-defined]
    """Libro mayor de inventario — fuente de verdad del stock."""

    __tablename__ = "stock_ledger_entry"
    __table_args__ = (database.Index("ix_stock_ledger_entry_company_item_warehouse", "company", "item_code", "warehouse"),)
    id = database.Column(
        database.String(26),
        primary_key=True,
        nullable=False,
        default=obtiene_texto_unico,
    )
    posting_date = database.Column(database.Date(), nullable=False, index=True)
    posting_time = database.Column(database.Time(), nullable=True)
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    warehouse = database.Column(
        database.String(20),
        database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    qty_change = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    qty_after_transaction = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    valuation_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    stock_value_difference = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    stock_value = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    voucher_type = database.Column(database.String(50), nullable=False, index=True)
    voucher_id = database.Column(database.String(26), nullable=False, index=True)
    batch_id = database.Column(
        database.String(26),
        database.ForeignKey(BATCH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    serial_no = database.Column(database.String(100), nullable=True)
    is_cancelled = database.Column(database.Boolean(), default=False, nullable=False)
    is_reversal = database.Column(database.Boolean(), default=False, nullable=False)
    reversal_of = database.Column(
        database.String(26),
        database.ForeignKey("stock_ledger_entry.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
    )
    created = database.Column(UTCDateTime(), default=utcnow, nullable=False)
    created_by = database.Column(database.String(26), nullable=True)


def _persisted_ledger_is_cancelled(connection, state, target) -> bool:
    """Read the stored cancellation flag without trusting stale object memory."""
    table = state.mapper.local_table
    column = table.c["is_cancelled"]
    identity = state.identity
    value = getattr(target, state.mapper.primary_key[0].key, None)
    if identity:
        value = identity[0]
    if value is None:
        return False
    row = connection.execute(select(column).where(table.c[state.mapper.primary_key[0].key] == value)).first()
    return bool(row is not None and row[0])


def _reject_ledger_mutation(mapper, connection, target) -> None:
    """Keep append-only ledger rows immutable with monotonic cancellation.

    La cancelacion de una linea contable va en una sola dirección
    (``False -> True``): una vez cancelada, la evidencia queda bajo lápida
    y no puede ser reactivada; cualquier corrección debe usar una nueva
    línea append-only (ver AGENTS.md, política append-only).
    """
    state = inspect(target)
    changed = [
        attribute.key for attribute in state.attrs if attribute.key != "is_cancelled" and attribute.history.has_changes()
    ]
    if changed:
        raise ValueError(_("Las líneas del ledger son inmutables; use una reversa append-only."))
    if "is_cancelled" not in state.attrs:
        return
    cancellation = state.attrs["is_cancelled"]
    # #925: solo la transición False -> True es válida. Comparar por valor y
    # no por identidad evita que un 0 reasigne la lápida y reactive la fila.
    if not cancellation.history.has_changes():
        return
    if bool(target.is_cancelled):
        from cacao_accounting.internal_control_service import _ledger_cancellation_is_authorized

        if not _ledger_cancellation_is_authorized(target):
            raise ValueError(_("La cancelación del ledger debe realizarse mediante el servicio auditado."))
        return
    if cancellation.history.deleted:
        was_cancelled = bool(cancellation.history.deleted[0])
    else:
        was_cancelled = _persisted_ledger_is_cancelled(connection, state, target)
    if was_cancelled:
        raise ValueError(_("Una línea del ledger cancelada no se reactiva; registre una nueva línea."))


def _reject_ledger_delete(mapper, connection, target) -> None:
    """Prevent physical deletion of financial or inventory ledger evidence."""
    raise ValueError(_("Las líneas del ledger no se pueden eliminar; use una reversa."))


event.listens_for(StockLedgerEntry, "before_update")(_reject_ledger_mutation)
event.listens_for(StockLedgerEntry, "before_delete")(_reject_ledger_delete)


class StockBin(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Snapshot de stock por item y almacen (optimizacion de performance)."""

    __tablename__ = "stock_bin"
    __table_args__ = (
        UniqueConstraint("item_code", "warehouse", name="uq_stock_bin"),
        database.CheckConstraint("reserved_qty >= '0'", name="ck_stock_bin_reserved_non_negative"),
        database.Index("ix_stock_bin_company_item_warehouse", "company", "item_code", "warehouse"),
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    warehouse = database.Column(
        database.String(20),
        database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    actual_qty = database.Column(ExactNumeric(precision=20, scale=9), default=0, nullable=False)
    reserved_qty = database.Column(ExactNumeric(precision=20, scale=9), default=0, nullable=False)
    ordered_qty = database.Column(ExactNumeric(precision=20, scale=9), default=0, nullable=True)
    valuation_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    stock_value = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)


class StockValuationLayer(database.Model):  # type: ignore[name-defined]
    """Capa de valuacion de inventario para FIFO y Promedio Movil.

    ``source_layer_id`` fija la trazabilidad de capas exigida por AUDIT-004:

    - En capas de consumo (qty < 0): identifica la capa de ingreso consumida,
      de modo que receipts retroactivos no reescriban la composicion historica.
    - En capas de reversa (qty > 0 creadas al cancelar): identifica la capa de
      ingreso a la que debe devolverse cantidad/valor exactamente.
    """

    __tablename__ = "stock_valuation_layer"
    __table_args__ = (
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_svl_rate_non_negative"),
        database.Index("ix_svl_company_item_warehouse", "company", "item_code", "warehouse"),
    )
    id = database.Column(
        database.String(26),
        primary_key=True,
        nullable=False,
        default=obtiene_texto_unico,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    warehouse = database.Column(
        database.String(20),
        database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    stock_value_difference = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    remaining_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    remaining_stock_value = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    voucher_type = database.Column(database.String(50), nullable=False, index=True)
    voucher_id = database.Column(database.String(26), nullable=False, index=True)
    posting_date = database.Column(database.Date(), nullable=False, index=True)
    source_layer_id = database.Column(database.String(26), nullable=True, index=True)
    created = database.Column(UTCDateTime(), default=utcnow, nullable=False)
    # El lote es una dimension de primer nivel del almacen: al valorar una
    # salida que selecciona un lote especifico se consumen solo las capas de
    # entrada creadas para ese lote, no la cola FIFO global del articulo.
    # En esquemas nuevos create_all() crea la columna directamente desde el modelo.
    batch_id = database.Column(
        database.String(26),
        database.ForeignKey(BATCH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    # Serialización JSON de la composición FIFO consumida por esta capa.
    # Formato: [{"layer_id": str, "qty": str, "rate": str}, ...]
    # Solo se aplica a salidas (qty < 0); None para entradas y capas agregadas
    # de una sola capa. Permite reconstruir el costo exacto de devoluciones
    # parciales cuando la venta original consumió múltiples capas de recepción.
    consumed_layers = database.Column(database.Text, nullable=True)


@event.listens_for(StockValuationLayer, "before_update")
def _guard_stock_valuation_layer_update(mapper, connection, target) -> None:
    """Protege la evidencia histórica y acota los saldos derivados (#759)."""
    del mapper, connection
    from cacao_accounting.internal_control_service import guard_stock_valuation_layer_update

    guard_stock_valuation_layer_update(target)


@event.listens_for(StockValuationLayer, "before_delete")
def _reject_stock_valuation_layer_delete(mapper, connection, target) -> None:
    """Impide la eliminación física de capas de valoración (#759)."""
    del mapper, connection
    from cacao_accounting.internal_control_service import guard_stock_valuation_layer_delete

    guard_stock_valuation_layer_delete(target)


class StockLedgerBookEntry(database.Model):  # type: ignore[name-defined]
    """Snapshot append-only del valor de cada movimiento en cada libro activo."""

    __tablename__ = "stock_ledger_book_entry"
    __table_args__ = (
        UniqueConstraint("stock_ledger_entry_id", "ledger_id", name="uq_stock_ledger_book_entry_ledger"),
        CheckConstraint("exchange_rate > '0'", name="ck_stock_ledger_book_entry_rate_positive"),
        Index("ix_stock_ledger_book_entry_ledger_date", "ledger_id", "posting_date"),
    )

    id = database.Column(database.String(26), primary_key=True, default=obtiene_texto_unico, nullable=False)
    stock_ledger_entry_id = database.Column(
        database.String(26),
        database.ForeignKey("stock_ledger_entry.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    ledger_id = database.Column(
        database.String(26),
        database.ForeignKey(BOOK_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    posting_date = database.Column(database.Date(), nullable=False, index=True)
    book_currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    book_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)


event.listens_for(StockLedgerBookEntry, "before_update")(_reject_ledger_mutation)
event.listens_for(StockLedgerBookEntry, "before_delete")(_reject_ledger_delete)


class LandedCostAllocation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Detalle persistido del prorrateo de costos capitalizables por linea."""

    __tablename__ = "landed_cost_allocation"
    __table_args__ = (
        UniqueConstraint("document_type", "document_id", "document_line_id", name="uq_landed_cost_line"),
        database.CheckConstraint("base_amount >= '0'", name="ck_lca_base_amount_nn"),
        database.CheckConstraint("allocated_amount >= '0'", name="ck_lca_allocated_amount_nn"),
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    document_type = database.Column(database.String(50), nullable=False, index=True)
    document_id = database.Column(database.String(26), nullable=False, index=True)
    document_line_id = database.Column(database.String(26), nullable=False, index=True)
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    warehouse = database.Column(
        database.String(20),
        database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    posting_date = database.Column(database.Date(), nullable=False, index=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    allocated_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    final_inventory_cost = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    unit_inventory_cost = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    allocation_method = database.Column(database.String(30), nullable=True)
    allocation_detail_json = database.Column(database.Text(), nullable=True)
    stock_valuation_layer_id = database.Column(
        database.String(26),
        database.ForeignKey("stock_valuation_layer.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )


# <---------------------------------------------------------------------------------------------> #
# Purchasing — Compras y Cuentas por Pagar.
# <---------------------------------------------------------------------------------------------> #
class Incoterm(database.Model):  # type: ignore[name-defined]
    """Catálogo de términos comerciales internacionales."""

    __tablename__ = "incoterm"
    code = database.Column(database.String(20), primary_key=True)
    version = database.Column(database.String(10), primary_key=True, default="2020")
    name = database.Column(database.String(100), nullable=False)
    description = database.Column(database.Text(), nullable=True)
    is_active = database.Column(database.Boolean(), nullable=False, default=True, index=True)


class PurchaseOrder(database.Model, DocBase):  # type: ignore[name-defined]
    """Orden de compra."""

    __tablename__ = "purchase_order"
    supplier_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    supplier_name = database.Column(database.String(200), nullable=True)
    supplier_invoice_no = database.Column(database.String(50), nullable=True)
    total_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    net_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    tax_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    tax_template_id = database.Column(
        database.String(26),
        database.ForeignKey(TAX_TEMPLATE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    billing_address_id = database.Column(
        database.String(26), database.ForeignKey(ADDRESS_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.Text(), nullable=True)
    incoterm_code = database.Column(database.String(20), nullable=True, index=True)
    incoterm_version = database.Column(database.String(10), nullable=True)
    delivery_date = database.Column(database.Date(), nullable=True)
    delivery_place = database.Column(database.String(255), nullable=True)
    purchase_terms = database.Column(database.Text(), nullable=True)
    landed_cost_estimates_json = database.Column(database.Text(), nullable=True)
    purchase_award_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_quotation_award.id", ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    purchase_request_comparison_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_REQUEST_COMPARISON_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    comparison_exception_reason = database.Column(database.Text(), nullable=True)
    comparison_exception_approved_by = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
    )
    items = database.relationship(
        "PurchaseOrderItem",
        back_populates="purchase_order",
        foreign_keys="PurchaseOrderItem.purchase_order_id",
        cascade="all, delete-orphan",
    )


class PurchaseOrderItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de una orden de compra."""

    __tablename__ = "purchase_order_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_poi_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_poi_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_poi_amount_non_negative"),
    )
    purchase_order_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_ORDER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    discount_percentage = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    discount_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    received_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    billed_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    purchase_order = database.relationship(
        "PurchaseOrder",
        back_populates="items",
        foreign_keys=[purchase_order_id],
    )


class PurchaseQuotation(database.Model, DocBase):  # type: ignore[name-defined]
    """Solicitud de cotización de compra."""

    __tablename__ = "purchase_quotation"
    supplier_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    supplier_name = database.Column(database.String(200), nullable=True)
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    remarks = database.Column(database.Text(), nullable=True)
    incoterm_code = database.Column(database.String(20), nullable=True, index=True)
    incoterm_version = database.Column(database.String(10), nullable=True)
    delivery_date = database.Column(database.Date(), nullable=True)
    delivery_place = database.Column(database.String(255), nullable=True)
    purchase_terms = database.Column(database.Text(), nullable=True)


class PurchaseQuotationItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de una solicitud de cotización de compra."""

    __tablename__ = "purchase_quotation_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_pqi_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_pqi_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_pqi_amount_non_negative"),
    )
    purchase_quotation_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_QUOTATION_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )


class PurchaseRequest(database.Model, DocBase):  # type: ignore[name-defined]
    """Solicitud de compra interna."""

    __tablename__ = "purchase_request"
    status = database.Column(database.String(20), nullable=False, default="open", index=True)
    requested_by = database.Column(database.String(100), nullable=True)
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    remarks = database.Column(database.Text(), nullable=True)


class PurchaseRequestItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de una solicitud de compra."""

    __tablename__ = "purchase_request_item"
    __table_args__ = (database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_preqi_qty_positive"),)
    purchase_request_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_REQUEST_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )


class PurchaseNegotiationRound(database.Model):  # type: ignore[name-defined]
    """Ronda de negociación asociada a una solicitud de cotización."""

    __tablename__ = "purchase_negotiation_round"
    __table_args__ = (
        database.UniqueConstraint("purchase_quotation_id", "round_number", name="uq_purchase_negotiation_round_number"),
    )
    id = database.Column(database.String(26), primary_key=True, default=obtiene_texto_unico)
    purchase_quotation_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_QUOTATION_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    round_number = database.Column(database.Integer, nullable=False)
    status = database.Column(database.String(20), nullable=False, default="open", index=True)
    created_by = database.Column(database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL), nullable=True)
    created = database.Column(UTCDateTime(), nullable=False, default=utcnow)


class SupplierQuotation(database.Model, DocBase):  # type: ignore[name-defined]
    """Cotización de proveedor derivada de una solicitud de cotización."""

    __tablename__ = "supplier_quotation"
    supplier_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    supplier_name = database.Column(database.String(200), nullable=True)
    purchase_quotation_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_QUOTATION_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    negotiation_round_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_negotiation_round.id", ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    remarks = database.Column(database.Text(), nullable=True)
    incoterm_code = database.Column(database.String(20), nullable=True, index=True)
    incoterm_version = database.Column(database.String(10), nullable=True)
    delivery_date = database.Column(database.Date(), nullable=True)
    delivery_place = database.Column(database.String(255), nullable=True)
    purchase_terms = database.Column(database.Text(), nullable=True)
    landed_cost_estimates_json = database.Column(database.Text(), nullable=True)


class SupplierQuotationItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de una cotización de proveedor."""

    __tablename__ = "supplier_quotation_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_sqi_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_sqi_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_sqi_amount_non_negative"),
    )
    supplier_quotation_id = database.Column(
        database.String(26),
        database.ForeignKey(SUPPLIER_QUOTATION_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )


class PurchaseRequestComparison(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Comparativo de cotizaciones de proveedor para una solicitud de compra."""

    __tablename__ = "purchase_request_comparison"
    posting_date = database.Column(database.Date(), nullable=True, index=True)
    document_no = database.Column(database.String(100), nullable=True, index=True)
    naming_series_id = database.Column(
        database.String(26),
        database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    purchase_request_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_REQUEST_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    authorization_reason = database.Column(database.Text(), nullable=True)
    authorized_by = database.Column(database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL), nullable=True)
    authorized_at = database.Column(UTCDateTime(), nullable=True)
    finalized_by = database.Column(database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL), nullable=True)
    finalized_at = database.Column(UTCDateTime(), nullable=True)
    used_at = database.Column(UTCDateTime(), nullable=True)


class PurchaseRequestComparisonOffer(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Cotización de proveedor participante en un comparativo."""

    __tablename__ = "purchase_request_comparison_offer"
    __table_args__ = (
        database.UniqueConstraint("comparison_id", "supplier_quotation_id", name="uq_purchase_request_comparison_offer"),
    )
    comparison_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_REQUEST_COMPARISON_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    supplier_quotation_id = database.Column(
        database.String(26),
        database.ForeignKey(SUPPLIER_QUOTATION_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )


class PurchaseRequestComparisonLine(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Selección y recomendación de una línea del comparativo."""

    __tablename__ = "purchase_request_comparison_line"
    __table_args__ = (
        database.UniqueConstraint(
            "comparison_id", "purchase_request_item_id", name="uq_purchase_request_comparison_line_item"
        ),
    )
    comparison_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_REQUEST_COMPARISON_ID, ondelete=FK_RESTRICT),
        nullable=False,
        index=True,
    )
    purchase_request_item_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_request_item.id", ondelete=FK_RESTRICT),
        nullable=False,
        index=True,
    )
    recommended_supplier_quotation_id = database.Column(
        database.String(26), database.ForeignKey(SUPPLIER_QUOTATION_ID, ondelete=FK_SET_NULL), nullable=True, index=True
    )
    recommended_supplier_quotation_item_id = database.Column(
        database.String(26),
        database.ForeignKey(SUPPLIER_QUOTATION_ITEM_ID, ondelete=FK_SET_NULL),
        nullable=True,
        index=True,
    )
    selected_supplier_quotation_id = database.Column(
        database.String(26), database.ForeignKey(SUPPLIER_QUOTATION_ID, ondelete=FK_SET_NULL), nullable=True, index=True
    )
    selected_supplier_quotation_item_id = database.Column(
        database.String(26),
        database.ForeignKey(SUPPLIER_QUOTATION_ITEM_ID, ondelete=FK_SET_NULL),
        nullable=True,
        index=True,
    )
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    manual_override = database.Column(database.Boolean(), nullable=False, default=False)
    override_reason = database.Column(database.Text(), nullable=True)
    authorized_by = database.Column(database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL), nullable=True)


class PurchaseQuotationAward(database.Model):  # type: ignore[name-defined]
    """Adjudicación por línea de una solicitud de cotización."""

    __tablename__ = "purchase_quotation_award"
    # Un comparativo finalizado/usado tiene una única adjudicación (#2140):
    # dos awards para el mismo comparativo producen el doble aviso en los GETs.
    __table_args__ = (database.UniqueConstraint("purchase_quotation_id", name="uq_purchase_quotation_award_quotation"),)
    id = database.Column(database.String(26), primary_key=True, default=obtiene_texto_unico)
    purchase_quotation_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_QUOTATION_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    negotiation_round_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_negotiation_round.id", ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    status = database.Column(database.String(20), nullable=False, default="finalized", index=True)
    created_by = database.Column(database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL), nullable=True)
    authorized_by = database.Column(database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL), nullable=True)
    authorization_reason = database.Column(database.Text(), nullable=True)
    created = database.Column(UTCDateTime(), nullable=False, default=utcnow)


class PurchaseQuotationAwardItem(database.Model):  # type: ignore[name-defined]
    """Línea adjudicada a una cotización de proveedor."""

    __tablename__ = "purchase_quotation_award_item"
    id = database.Column(database.String(26), primary_key=True, default=obtiene_texto_unico)
    award_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_quotation_award.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    purchase_quotation_item_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_quotation_item.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    supplier_quotation_id = database.Column(
        database.String(26),
        database.ForeignKey(SUPPLIER_QUOTATION_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    supplier_quotation_item_id = database.Column(
        database.String(26),
        database.ForeignKey(SUPPLIER_QUOTATION_ITEM_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    manual_override = database.Column(database.Boolean(), nullable=False, default=False)
    override_reason = database.Column(database.Text(), nullable=True)


class PurchaseReceipt(database.Model, DocBase):  # type: ignore[name-defined]
    """Recepcion de compra."""

    __tablename__ = "purchase_receipt"
    supplier_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    supplier_name = database.Column(database.String(200), nullable=True)
    purchase_order_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_ORDER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    import_landed_cost_id = database.Column(
        database.String(26),
        database.ForeignKey(_IMPORT_LANDED_COST_ID_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    is_return = database.Column(database.Boolean(), default=False, nullable=False)
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    remarks = database.Column(database.Text(), nullable=True)
    incoterm_code = database.Column(database.String(20), nullable=True, index=True)
    incoterm_version = database.Column(database.String(10), nullable=True)
    delivery_date = database.Column(database.Date(), nullable=True)
    delivery_place = database.Column(database.String(255), nullable=True)
    purchase_terms = database.Column(database.Text(), nullable=True)
    landed_cost_estimates_json = database.Column(database.Text(), nullable=True)


class PurchaseReceiptItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de recepcion de compra."""

    __tablename__ = "purchase_receipt_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_prci_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_prci_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_prci_amount_non_negative"),
    )
    purchase_receipt_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_RECEIPT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    discount_percentage = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    discount_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    batch_id = database.Column(
        database.String(26), database.ForeignKey(BATCH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    serial_no = database.Column(database.String(100), nullable=True)
    valuation_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    is_superseded = database.Column(database.Boolean, default=False, nullable=False, server_default="0")


class PurchaseInvoice(database.Model, DocBase):  # type: ignore[name-defined]
    """Factura de compra.

    S2P-24: El número de factura física del proveedor (supplier_invoice_no) para un mismo
    proveedor (supplier_id) debe ser único entre todas las facturas activas (no canceladas).
    """

    __tablename__ = "purchase_invoice"
    __table_args__ = (
        database.Index("ix_purchase_invoice_company_docstatus", "company", "docstatus"),
        database.UniqueConstraint("supplier_id", "supplier_invoice_key", name="uq_purchase_invoice_supplier_number"),
        database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_purchase_invoice_docstatus_vocab"),
    )
    supplier_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    supplier_name = database.Column(database.String(200), nullable=True)
    supplier_invoice_no = database.Column(database.String(50), nullable=True)  # Validado contra duplicados
    idempotency_key = database.Column(database.String(80), nullable=True, unique=True, index=True)
    supplier_invoice_key = database.Column(database.String(50), nullable=True, index=True)
    incoterm_code = database.Column(database.String(20), nullable=True, index=True)
    incoterm_version = database.Column(database.String(10), nullable=True)
    delivery_date = database.Column(database.Date(), nullable=True)
    delivery_place = database.Column(database.String(255), nullable=True)
    purchase_terms = database.Column(database.Text(), nullable=True)
    landed_cost_estimates_json = database.Column(database.Text(), nullable=True)
    document_type = database.Column(database.String(50), nullable=False, default="purchase_invoice")
    credit_note_type = database.Column(database.String(30), nullable=True)
    is_return = database.Column(database.Boolean(), default=False, nullable=False)
    is_monetary_adjustment = database.Column(database.Boolean(), default=False, nullable=False)
    adjustment_account_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
    )
    purchase_order_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_ORDER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    purchase_receipt_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_RECEIPT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    import_landed_cost_id = database.Column(
        database.String(26),
        database.ForeignKey(_IMPORT_LANDED_COST_ID_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    tax_template_id = database.Column(
        database.String(26),
        database.ForeignKey(TAX_TEMPLATE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    tax_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    outstanding_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_outstanding_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    billing_address_id = database.Column(
        database.String(26), database.ForeignKey(ADDRESS_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.Text(), nullable=True)


def _purchase_invoice_supplier_key(invoice: PurchaseInvoice) -> str | None:
    """S2P-24: clave de duplicidad de factura de proveedor para la base de datos.

    Devuelve el número de factura del proveedor normalizado (sin espacios) cuando
    la factura no está cancelada; las canceladas y las que no declaran número
    quedan con ``None`` para no bloquear la reutilización del número.
    """
    if getattr(invoice, "docstatus", None) == 2:
        return None
    number = getattr(invoice, "supplier_invoice_no", None)
    if not number:
        return None
    cleaned = str(number).strip()
    return cleaned or None


@event.listens_for(PurchaseInvoice, "before_insert")
@event.listens_for(PurchaseInvoice, "before_update")
def _set_purchase_invoice_supplier_key(mapper, connection, target: PurchaseInvoice) -> None:
    """Mantiene sincronizada la clave de duplicidad en escrituras."""
    target.supplier_invoice_key = _purchase_invoice_supplier_key(target)


class PurchaseInvoiceItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de factura de compra."""

    __tablename__ = "purchase_invoice_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_pii_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_pii_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_pii_amount_non_negative"),
    )
    purchase_invoice_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_INVOICE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    discount_percentage = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    discount_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    expense_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    import_landed_cost_charge_id = database.Column(
        database.String(26),
        database.ForeignKey(_IMPORT_LANDED_COST_CHARGE_ID_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    batch_id = database.Column(
        database.String(26), database.ForeignKey(BATCH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    serial_no = database.Column(database.String(100), nullable=True)
    is_superseded = database.Column(database.Boolean, default=False, nullable=False, server_default="0")


# <---------------------------------------------------------------------------------------------> #
# Import Landed Cost — Costos de Importacion.
# <---------------------------------------------------------------------------------------------> #
class ImportLandedCost(database.Model, DocBase):  # type: ignore[name-defined]
    """Documento de costos de importacion.

    Agrupa los cargos capitalizables (flete, seguro, aduana, DAI, ISC, etc.)
    que deben prorratearse entre las lineas de una factura de compra de importacion.
    """

    __tablename__ = "import_landed_cost"
    purchase_invoice_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_INVOICE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    purchase_order_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_ORDER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    supplier_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    supplier_name = database.Column(database.String(200), nullable=True)
    document_type = database.Column(database.String(50), nullable=False, default="import_landed_cost")
    allocation_method = database.Column(database.String(30), nullable=False, default="by_value")
    total_base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    total_charges_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    total_inventory_value = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.Text(), nullable=True)


class ImportLandedCostItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de item en documento de costos de importacion."""

    __tablename__ = "import_landed_cost_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_ilci_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_ilci_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_ilci_amount_non_negative"),
    )
    import_landed_cost_id = database.Column(
        database.String(26),
        database.ForeignKey(_IMPORT_LANDED_COST_ID_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    allocated_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    weight = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    weight_uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    volume = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    volume_uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    final_inventory_cost = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    unit_inventory_cost = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )


class ImportLandedCostCharge(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Cargo capitalizable individual en un documento de costos de importacion."""

    __tablename__ = "import_landed_cost_charge"
    __table_args__ = (database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_ilcc_amount_non_negative"),)
    import_landed_cost_id = database.Column(
        database.String(26),
        database.ForeignKey(_IMPORT_LANDED_COST_ID_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    concept = database.Column(database.String(200), nullable=False)
    charge_type = database.Column(database.String(30), nullable=False, default="charge")
    currency = database.Column(
        database.String(10),
        database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    exchange_rate_pair = database.Column(database.String(21), nullable=True)
    exchange_rate_date = database.Column(database.Date(), nullable=True)
    exchange_rate_source = database.Column(database.String(30), nullable=True)
    allocation_method = database.Column(database.String(30), nullable=True)
    accounting_treatment = database.Column(database.String(50), nullable=False, default="capitalizable_inventory_cost")
    account_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    supplier_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    support_reference = database.Column(database.Text(), nullable=True)


class ImportLandedCostChargeTarget(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Asignación opcional de un cargo a una línea concreta del embarque."""

    __tablename__ = "import_landed_cost_charge_target"
    __table_args__ = (database.UniqueConstraint("charge_id", name="uq_import_landed_cost_charge_target_charge"),)
    charge_id = database.Column(
        database.String(26),
        database.ForeignKey(_IMPORT_LANDED_COST_CHARGE_ID_FK, ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    import_landed_cost_item_id = database.Column(
        database.String(26),
        database.ForeignKey("import_landed_cost_item.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )


class ImportLandedCostChargeClosure(database.Model, DocBase):  # type: ignore[name-defined]
    """Immutable accounting snapshot for the final billing of an import charge."""

    __tablename__ = "import_landed_cost_charge_closure"
    charge_id = database.Column(
        database.String(26),
        database.ForeignKey(_IMPORT_LANDED_COST_CHARGE_ID_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    previous_closure_id = database.Column(
        database.String(26),
        database.ForeignKey("import_landed_cost_charge_closure.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    invoice_lines_snapshot = database.Column(database.Text(), nullable=False)
    recognized_base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    invoiced_base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    adjustment_base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)

    @property
    def document_type(self) -> str:
        """The closure belongs to the import landed cost document family."""
        return "import_landed_cost"


class ImportLandedCostAdministrativeClosure(database.Model, DocBase):  # type: ignore[name-defined]
    """Auditable administrative closure of an import landed-cost shipment."""

    __tablename__ = "import_landed_cost_administrative_closure"
    __table_args__ = (
        database.UniqueConstraint(
            "import_landed_cost_id",
            name="uq_ilc_admin_closure_shipment",
        ),
        database.CheckConstraint(
            "docstatus IN (0, 1, 2)",
            name="ck_import_landed_cost_administrative_closure_docstatus_vocab",
        ),
    )
    import_landed_cost_id = database.Column(
        database.String(26),
        database.ForeignKey(_IMPORT_LANDED_COST_ID_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    reason = database.Column(database.Text(), nullable=False)
    confirmed_no_obligation = database.Column(database.Boolean(), nullable=False, default=False)
    obligations_snapshot = database.Column(database.Text(), nullable=False)
    approved_by = database.Column(database.String(26), nullable=True)
    closure_ids = database.Column(database.Text(), nullable=True)

    @property
    def document_type(self) -> str:
        """The administrative closure has its own audit document type."""
        return "import_landed_cost_administrative_closure"


# <---------------------------------------------------------------------------------------------> #
# Sales — Ventas y Cuentas por Cobrar.
# <---------------------------------------------------------------------------------------------> #
class SalesOrder(database.Model, DocBase):  # type: ignore[name-defined]
    """Orden de venta."""

    __tablename__ = "sales_order"
    customer_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    customer_name = database.Column(database.String(200), nullable=True)
    stock_reservation_status = database.Column(database.String(20), default="not_reserved", nullable=False)
    sales_quotation_id = database.Column(
        database.String(26),
        database.ForeignKey("sales_quotation.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    is_pos = database.Column(database.Boolean(), default=False, nullable=False)
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    tax_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    billing_address_id = database.Column(
        database.String(26), database.ForeignKey(ADDRESS_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    shipping_address_id = database.Column(
        database.String(26), database.ForeignKey(ADDRESS_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    contact_id = database.Column(
        database.String(26), database.ForeignKey(CONTACT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.Text(), nullable=True)
    incoterm_code = database.Column(database.String(20), nullable=True, index=True)
    incoterm_version = database.Column(database.String(10), nullable=True)
    delivery_date = database.Column(database.Date(), nullable=True)
    delivery_place = database.Column(database.String(255), nullable=True)
    sales_terms = database.Column(database.Text(), nullable=True)
    status = database.Column(database.String(20), nullable=False, default="open", index=True)


class SalesRequest(database.Model, DocBase):  # type: ignore[name-defined]
    """Pedido de venta interno."""

    __tablename__ = "sales_request"
    customer_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    customer_name = database.Column(database.String(200), nullable=True)
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    remarks = database.Column(database.Text(), nullable=True)


class SalesRequestItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de pedido de venta."""

    __tablename__ = "sales_request_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_sri_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_sri_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_sri_amount_non_negative"),
    )
    sales_request_id = database.Column(
        database.String(26),
        database.ForeignKey("sales_request.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    discount_percentage = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    discount_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )


class SalesQuotation(database.Model, DocBase):  # type: ignore[name-defined]
    """Cotización de venta."""

    __tablename__ = "sales_quotation"
    customer_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    customer_name = database.Column(database.String(200), nullable=True)
    sales_request_id = database.Column(
        database.String(26),
        database.ForeignKey("sales_request.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    remarks = database.Column(database.Text(), nullable=True)
    incoterm_code = database.Column(database.String(20), nullable=True, index=True)
    incoterm_version = database.Column(database.String(10), nullable=True)
    delivery_date = database.Column(database.Date(), nullable=True)
    valid_until = database.Column(database.Date(), nullable=True)
    delivery_place = database.Column(database.String(255), nullable=True)
    sales_terms = database.Column(database.Text(), nullable=True)


class SalesQuotationItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de cotización de venta."""

    __tablename__ = "sales_quotation_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_sqti_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_sqti_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_sqti_amount_non_negative"),
    )
    sales_quotation_id = database.Column(
        database.String(26),
        database.ForeignKey("sales_quotation.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    discount_percentage = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    discount_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )


class SalesOrderItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de orden de venta."""

    __tablename__ = "sales_order_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_soi_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_soi_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_soi_amount_non_negative"),
    )
    sales_order_id = database.Column(
        database.String(26),
        database.ForeignKey(SALES_ORDER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    discount_percentage = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    discount_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    delivered_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True, default=0)
    billed_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True, default=0)


class DeliveryNote(database.Model, DocBase):  # type: ignore[name-defined]
    """Nota de entrega."""

    __tablename__ = "delivery_note"
    customer_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    customer_name = database.Column(database.String(200), nullable=True)
    sales_order_id = database.Column(
        database.String(26),
        database.ForeignKey(SALES_ORDER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    is_return = database.Column(database.Boolean(), default=False, nullable=False)
    shipping_address_id = database.Column(
        database.String(26), database.ForeignKey(ADDRESS_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    contact_id = database.Column(
        database.String(26), database.ForeignKey(CONTACT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    reservation_released = database.Column(database.Boolean(), default=False, nullable=False)
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    remarks = database.Column(database.Text(), nullable=True)
    incoterm_code = database.Column(database.String(20), nullable=True, index=True)
    incoterm_version = database.Column(database.String(10), nullable=True)
    delivery_date = database.Column(database.Date(), nullable=True)
    delivery_place = database.Column(database.String(255), nullable=True)
    sales_terms = database.Column(database.Text(), nullable=True)


class DeliveryNoteItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de nota de entrega."""

    __tablename__ = "delivery_note_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_dni_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_dni_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_dni_amount_non_negative"),
    )
    delivery_note_id = database.Column(
        database.String(26),
        database.ForeignKey("delivery_note.id", ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    batch_id = database.Column(
        database.String(26), database.ForeignKey(BATCH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    serial_no = database.Column(database.String(100), nullable=True)
    discount_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    discount_percentage = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)


class SalesInvoice(database.Model, DocBase):  # type: ignore[name-defined]
    """Factura de venta."""

    __tablename__ = "sales_invoice"
    __table_args__ = (
        database.Index("ix_sales_invoice_company_docstatus", "company", "docstatus"),
        database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_sales_invoice_docstatus_vocab"),
    )
    customer_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    customer_name = database.Column(database.String(200), nullable=True)
    document_type = database.Column(database.String(50), nullable=False, default="sales_invoice")
    is_monetary_adjustment = database.Column(database.Boolean(), default=False, nullable=False)
    adjustment_account_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
    )
    is_pos = database.Column(database.Boolean(), default=False, nullable=False)
    poscashregister = database.Column(database.String(30), nullable=True)
    is_return = database.Column(database.Boolean(), default=False, nullable=False)
    sales_order_id = database.Column(
        database.String(26),
        database.ForeignKey(SALES_ORDER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    delivery_note_id = database.Column(
        database.String(26),
        database.ForeignKey("delivery_note.id", ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    update_inventory = database.Column(database.Boolean(), default=False, nullable=False)
    # Eleccion explicita de contabilizar ahora y generar la Nota de Entrega
    # despues. Solo aplica cuando la politica de la compania lo permite.
    defer_delivery = database.Column(database.Boolean(), default=False, nullable=False)
    tax_template_id = database.Column(
        database.String(26),
        database.ForeignKey(TAX_TEMPLATE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    tax_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    outstanding_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_outstanding_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    billing_address_id = database.Column(
        database.String(26), database.ForeignKey(ADDRESS_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    contact_id = database.Column(
        database.String(26), database.ForeignKey(CONTACT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.Text(), nullable=True)
    incoterm_code = database.Column(database.String(20), nullable=True, index=True)
    incoterm_version = database.Column(database.String(10), nullable=True)
    delivery_date = database.Column(database.Date(), nullable=True)
    delivery_place = database.Column(database.String(255), nullable=True)
    sales_terms = database.Column(database.Text(), nullable=True)
    print_customer_name = database.Column(database.String(150), nullable=True)
    print_customer_nit = database.Column(database.String(50), nullable=True)


class SalesInvoiceItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de factura de venta."""

    __tablename__ = "sales_invoice_item"
    __table_args__ = (
        database.CheckConstraint(QTY_POSITIVE_CHECK, name="ck_sii_qty_positive"),
        database.CheckConstraint(RATE_NON_NEGATIVE_CHECK, name="ck_sii_rate_non_negative"),
        database.CheckConstraint(AMOUNT_NON_NEGATIVE_CHECK, name="ck_sii_amount_non_negative"),
    )
    sales_invoice_id = database.Column(
        database.String(26),
        database.ForeignKey("sales_invoice.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_name = database.Column(database.String(200), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    discount_percentage = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    discount_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    income_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    warehouse = database.Column(
        database.String(20), database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    batch_id = database.Column(
        database.String(26), database.ForeignKey(BATCH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    serial_no = database.Column(database.String(100), nullable=True)


# <---------------------------------------------------------------------------------------------> #
# Banking — Bancos, Cuentas Bancarias y Pagos.
# <---------------------------------------------------------------------------------------------> #
class Bank(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Banco."""

    __tablename__ = "bank"
    name = database.Column(database.String(150), nullable=False)
    swift_code = database.Column(database.String(20), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class BankAccount(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Cuenta bancaria.

    El saldo no se almacena aqui. Se deriva del GL via ``gl_account_id``
    consultando ``SUM(debit - credit)`` en ``GLEntry``. Este es el diseño
    correcto de partida doble: el saldo siempre se calcula desde el libro
    mayor, nunca se almacena redundante.

    ``account_kind="cash"`` representa cajas virtuales. Varias cajas pueden
    compartir la misma cuenta contable GL y conservar identidad operativa propia.
    """

    __tablename__ = "bank_account"
    __table_args__ = (UniqueConstraint("company", "account_no", name="uq_bank_account"),)
    bank_id = database.Column(
        database.String(26),
        database.ForeignKey("bank.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    account_name = database.Column(database.String(150), nullable=False)
    account_no = database.Column(database.String(50), nullable=True)
    iban = database.Column(database.String(50), nullable=True)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    gl_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    # bank: cuenta bancaria (cheque/transferencia). cash: caja (efectivo).
    account_kind = database.Column(database.String(20), nullable=False, default="bank", server_default="bank")
    default_naming_series_id = database.Column(
        database.String(26), database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    default_external_counter_id = database.Column(
        database.String(26), database.ForeignKey(EXTERNAL_COUNTER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class PettyCashAccount(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Caja Chica.

    Registro maestro (patron de ``BankAccount``): el usuario crea un fondo de
    caja chica, le asigna una cuenta contable de tipo ``petty_cash``, una moneda
    y un responsable (usuario del sistema con acceso al modulo bancos, tipicamente
    una cajera).

    El saldo contable no se almacena aqui; se deriva del GL via ``account_id``
    consultando ``SUM(debit - credit)`` en ``GLEntry``. El campo ``float_amount``
    es el fondo autorizado/imprest, conceptualmente distinto del saldo contable.
    """

    __tablename__ = "petty_cash_account"
    __table_args__ = (
        database.UniqueConstraint("company", "name", name="uq_petty_cash_account"),
        Index(
            "uq_petty_cash_account_default_company",
            "company",
            unique=True,
            sqlite_where=text("is_default = 1"),
            postgresql_where=text("is_default IS TRUE"),
        ).ddl_if(dialect=DDL_DIALECTS),
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    name = database.Column(database.String(150), nullable=False)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    custodian_id = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True, index=True
    )
    float_amount = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    overdraft_limit = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    is_default = database.Column(database.Boolean(), default=False, nullable=False)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)
    notes = database.Column(database.Text(), nullable=True)


class PettyCashVoucher(database.Model, DocBase):  # type: ignore[name-defined]
    """Vale de Caja Chica.

    Documento de control de efectivo. Representa efectivo entregado a una
    persona antes de conocer o liquidar el gasto. NO genera asiento contable;
    el saldo de la caja solo se reduce cuando el vale se convierte en gasto.

    Ciclo de vida: ``borrador -> entregado -> liquidado | cancelado``.
    """

    __tablename__ = "petty_cash_voucher"
    __table_args__ = (
        database.UniqueConstraint("company", "voucher_no", name="uq_petty_cash_voucher"),
        database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_petty_cash_voucher_docstatus_vocab"),
    )
    petty_cash_id = database.Column(
        database.String(26),
        database.ForeignKey(PETTY_CASH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    voucher_no = database.Column(database.String(100), nullable=True, index=True)
    naming_series_id = database.Column(
        database.String(26), database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    # Estado del dominio: borrador, entregado, liquidado, cancelado
    voucher_status = database.Column(database.String(20), nullable=False, default="borrador", index=True)
    delivered_to = database.Column(database.String(150), nullable=True)
    # Fecha efectiva de entrega: evidencia auditable para reconstruir si el
    # vale estaba abierto en un corte histórico (#1830). NULL en filas
    # heredadas; la consulta histórica cae a posting_date.
    delivered_on = database.Column(database.Date(), nullable=True)
    concept = database.Column(database.String(255), nullable=False)
    amount = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    cost_center_code = database.Column(database.String(10), nullable=True)
    unit_code = database.Column(
        database.String(10), database.ForeignKey(_UNIT_CODE_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    project_code = database.Column(
        database.String(10), database.ForeignKey(_PROJECT_CODE_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    comments = database.Column(database.Text(), nullable=True)
    # Cuando el vale se convierte en gasto, se guarda la referencia.
    expense_id = database.Column(
        database.String(26),
        database.ForeignKey(PETTY_CASH_EXPENSE_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )


class PettyCashExpense(database.Model, DocBase):  # type: ignore[name-defined]
    """Gasto de Caja Chica.

    Documento que SI genera asiento contable. Puede originarse de forma directa
    o convirtiendo un vale liquidado en gasto.

    Posteo (via comprobante contable):

    .. code-block:: text

        Dr Gasto / Activo / Impuesto   importe
            Cr Caja Chica (petty_cash)          importe

    El saldo contable de la caja chica disminuye. Al reponer el fondo (flujo
    distinto) se restaura con una Nota de Debito Bancaria sobre la cuenta del
    banco, dejando el saldo inmediatamente antes de la reposicion.
    """

    __tablename__ = "petty_cash_expense"
    __table_args__ = (
        database.UniqueConstraint("company", "document_no", name="uq_petty_cash_expense"),
        database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_petty_cash_expense_docstatus_vocab"),
    )
    petty_cash_id = database.Column(
        database.String(26),
        database.ForeignKey(PETTY_CASH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    voucher_id = database.Column(
        database.String(26),
        database.ForeignKey(PETTY_CASH_VOUCHER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    beneficiary = database.Column(database.String(150), nullable=True)
    concept = database.Column(database.String(255), nullable=False)
    expense_account_code = database.Column(database.String(50), nullable=False)
    amount = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    # Retenciones del gasto: base bruta, impuesto retenido y efectivo neto.
    taxable_base = database.Column(ExactNumeric(24, 8), nullable=True)
    withholding_amount = database.Column(ExactNumeric(24, 8), nullable=True, default=0)
    net_cash_amount = database.Column(ExactNumeric(24, 8), nullable=True)
    withholding_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    withholding_tax_rule_id = database.Column(
        database.String(26), database.ForeignKey("tax_rule.id", ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    cost_center_code = database.Column(database.String(10), nullable=True)
    unit_code = database.Column(
        database.String(10), database.ForeignKey(_UNIT_CODE_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    project_code = database.Column(
        database.String(10), database.ForeignKey(_PROJECT_CODE_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.Text(), nullable=True)
    overdraft_reason = database.Column(database.Text(), nullable=True)
    overdraft_authorized_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    # Comprobante contable generado por el Posting Engine.
    journal_id = database.Column(
        database.String(26),
        database.ForeignKey(VOUCHER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    replenishment_id = database.Column(
        database.String(26),
        database.ForeignKey(PETTY_CASH_REPLENISHMENT_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )


class PettyCashExpenseTaxLine(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Línea fiscal de un gasto de caja chica (IVA, exenta o retención)."""

    __tablename__ = "petty_cash_expense_tax_line"
    expense_id = database.Column(
        database.String(26),
        database.ForeignKey("petty_cash_expense.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    tax_rule_id = database.Column(
        database.String(26), database.ForeignKey("tax_rule.id", ondelete="SET NULL", onupdate="CASCADE"), nullable=True
    )
    concept = database.Column(database.String(100), nullable=False)
    base_amount = database.Column(ExactNumeric(24, 8), nullable=True)
    rate = database.Column(ExactNumeric(20, 9), nullable=True)
    amount = database.Column(ExactNumeric(24, 8), nullable=True)
    account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete="RESTRICT", onupdate="CASCADE"), nullable=True
    )
    is_included = database.Column(database.Boolean(), default=False, nullable=False)
    is_exempt = database.Column(database.Boolean(), default=False, nullable=False)


class PettyCashReconciliation(database.Model, DocBase):  # type: ignore[name-defined]
    """Conciliacion de efectivo fisico contra el fondo de caja chica."""

    __tablename__ = "petty_cash_reconciliation"
    __table_args__ = (
        database.UniqueConstraint("company", "petty_cash_id", "reconciliation_date", name="uq_petty_cash_reconciliation"),
        database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_petty_cash_reconciliation_docstatus_vocab"),
    )
    petty_cash_id = database.Column(
        database.String(26),
        database.ForeignKey(PETTY_CASH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    reconciliation_date = database.Column(database.Date(), nullable=False, index=True)
    ledger_balance = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    open_vouchers = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    expected_cash = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    counted_cash = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    explained_amount = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    difference = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    explanation = database.Column(database.Text(), nullable=True)
    adjustment_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    adjustment_journal_id = database.Column(
        database.String(26), database.ForeignKey(VOUCHER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    reconciled_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )


class PettyCashReconciliationDenomination(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Detalle de billetes y monedas contados en un arqueo de caja chica."""

    __tablename__ = "petty_cash_reconciliation_denomination"
    __table_args__ = (
        database.UniqueConstraint("reconciliation_id", "denomination", name="uq_petty_cash_reconciliation_denomination"),
    )
    reconciliation_id = database.Column(
        database.String(26),
        database.ForeignKey("petty_cash_reconciliation.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    denomination = database.Column(ExactNumeric(20, 8), nullable=True)
    quantity = database.Column(database.Integer(), nullable=False, default=0)
    amount = database.Column(ExactNumeric(24, 8), nullable=True)


class PettyCashReplenishment(database.Model, DocBase):  # type: ignore[name-defined]
    """Movimiento de caja chica financiado o liquidado desde una cuenta bancaria."""

    __tablename__ = "petty_cash_replenishment"
    __table_args__ = (
        database.UniqueConstraint("company", "document_no", name="uq_petty_cash_replenishment"),
        database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_petty_cash_replenishment_docstatus_vocab"),
    )
    petty_cash_id = database.Column(
        database.String(26),
        database.ForeignKey(PETTY_CASH_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    transaction_type = database.Column(
        database.String(20), nullable=False, default="replenishment", server_default="replenishment"
    )
    request_date = database.Column(database.Date(), nullable=False, index=True)
    amount = database.Column(ExactNumeric(20, 8), nullable=False, default=0)
    bank_account_id = database.Column(
        database.String(26), database.ForeignKey(BANK_ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    bank_debit_note_id = database.Column(
        database.String(26), database.ForeignKey(PAYMENT_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    status = database.Column(database.String(20), nullable=False, default="borrador", index=True)
    notes = database.Column(database.Text(), nullable=True)
    requested_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    approved_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    replenished_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )


class PettyCashReplenishmentExpense(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Append-only history linking a posted petty-cash expense to replenishments."""

    __tablename__ = "petty_cash_replenishment_expense"
    __table_args__ = (database.Index("ix_pcre_expense", "petty_cash_expense_id"),)
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    petty_cash_replenishment_id = database.Column(
        database.String(26),
        database.ForeignKey(PETTY_CASH_REPLENISHMENT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    petty_cash_expense_id = database.Column(
        database.String(26),
        database.ForeignKey(PETTY_CASH_EXPENSE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )


class BankAccountNumberingConfig(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Configuracion de numeracion por tipo de transaccion para una cuenta bancaria.

    Permite configurar independientemente la serie interna y el contador externo
    para cada tipo de transaccion bancaria (pago, cobro, transferencia, notas).
    """

    __tablename__ = "bank_account_numbering_config"
    __table_args__ = (database.UniqueConstraint("bank_account_id", "payment_type", name="uq_bank_numbering_config"),)
    bank_account_id = database.Column(
        database.String(26),
        database.ForeignKey(BANK_ACCOUNT_ID, ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    payment_type = database.Column(database.String(30), nullable=False)
    naming_series_id = database.Column(
        database.String(26), database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    use_external_counter = database.Column(database.Boolean(), default=False, nullable=False)
    external_counter_id = database.Column(
        database.String(26),
        database.ForeignKey(EXTERNAL_COUNTER_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
    )


class PaymentEntry(database.Model, DocBase):  # type: ignore[name-defined]
    """Entrada de pago."""

    __tablename__ = "payment_entry"
    __table_args__ = (
        database.Index("ix_payment_entry_company_docstatus", "company", "docstatus"),
        database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_payment_entry_docstatus_vocab"),
    )
    # receive, pay, internal_transfer
    payment_type = database.Column(database.String(30), nullable=False, index=True)
    party_type = database.Column(database.String(20), nullable=True, index=True)
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    party_name = database.Column(database.String(200), nullable=True)
    bank_account_id = database.Column(
        database.String(26),
        database.ForeignKey(BANK_ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    target_bank_account_id = database.Column(
        database.String(26),
        database.ForeignKey(BANK_ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    paid_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_paid_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    received_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_received_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    # Caché de consulta rápida; el saldo canónico vive en ARAPLedgerEntry.
    unallocated_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    paid_from_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    paid_to_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    cost_center_code = database.Column(database.String(10), nullable=True)
    unit_code = database.Column(database.String(10), nullable=True)
    project_code = database.Column(database.String(10), nullable=True)
    reference_no = database.Column(database.String(100), nullable=True)
    reference_date = database.Column(database.Date(), nullable=True)
    mode_of_payment = database.Column(database.String(50), nullable=True)
    remarks = database.Column(database.Text(), nullable=True)
    is_advance = database.Column(database.Boolean(), default=False, nullable=False)


class PaymentExternalReference(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Versioned external identifiers associated with a payment."""

    __tablename__ = "payment_external_references"
    __table_args__ = (
        database.UniqueConstraint("payment_id", "version", name="uq_payment_external_reference_version"),
        CheckConstraint("version > 0", name="ck_payment_external_reference_version_positive"),
    )
    payment_id = database.Column(
        database.String(26),
        database.ForeignKey(PAYMENT_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    version = database.Column(database.Integer(), nullable=False)
    external_reference = database.Column(database.String(250), nullable=False)


def _reject_payment_external_reference_mutation(mapper: object, connection: object, target: PaymentExternalReference) -> None:
    """Prevent edits to an external-reference version after it is recorded."""
    state: InstanceState[PaymentExternalReference] = inspect(target)
    if any(attribute.history.has_changes() for attribute in state.attrs):
        raise ValueError(_("Las referencias externas de pagos son inmutables; agregue otra versión."))


def _reject_payment_external_reference_delete(mapper: object, connection: object, target: PaymentExternalReference) -> None:
    """Prevent physical deletion of external-reference history."""
    raise ValueError(_("Las versiones de referencias externas no se pueden eliminar."))


event.listens_for(PaymentExternalReference, "before_update")(_reject_payment_external_reference_mutation)
event.listens_for(PaymentExternalReference, "before_delete")(_reject_payment_external_reference_delete)


class PaymentReference(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Aplicacion de pagos a documentos — soporta pagos parciales."""

    __tablename__ = "payment_reference"
    __table_args__ = (UniqueConstraint("payment_id", "reference_type", "reference_id", name="uq_payment_reference"),)
    payment_id = database.Column(
        database.String(26),
        database.ForeignKey(PAYMENT_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    reference_type = database.Column(database.String(50), nullable=False, index=True)
    flow_source_type = database.Column(database.String(50), nullable=True, index=True)
    reference_id = database.Column(database.String(26), nullable=False, index=True)
    reference_document_no = database.Column(database.String(100), nullable=True)
    reference_date = database.Column(database.Date(), nullable=True, index=True)
    party_type = database.Column(database.String(20), nullable=True, index=True)
    party_id = database.Column(database.String(26), nullable=True, index=True)
    company = database.Column(database.String(26), nullable=True, index=True)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    total_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    outstanding_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    outstanding_amount_after = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    allocated_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    payment_currency = database.Column(database.String(10), nullable=True)
    payment_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    payment_exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    base_allocated_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_payment_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    fx_difference_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    difference_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    allocation_date = database.Column(database.Date(), nullable=True, index=True)
    discount_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    gain_loss_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    notes = database.Column(database.Text(), nullable=True)
    # #1836: la clave y su huella permiten verificar el contenido persistido
    # antes de tratar una asignación como repetición. create_all() las crea en
    # pre-alpha; no se agrega una migración incremental.
    idempotency_key = database.Column(database.String(255), nullable=True, index=True)
    allocation_fingerprint = database.Column(database.String(64), nullable=True)


class ArApReconciliationPolicy(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Política por compañía para validar el subledger AR/AP contra GL.

    La configuración es deliberadamente pequeña y se crea con ``create_all``
    junto con el resto del esquema de desarrollo. Un registro ausente no
    desactiva la validación: el servicio aplica su política segura por defecto.
    """

    __tablename__ = "ar_ap_reconciliation_policy"
    __table_args__ = (
        database.UniqueConstraint("company", name="uq_ar_ap_reconciliation_policy_company"),
        CheckConstraint("mode IN ('strict', 'warn', 'log')", name="ck_ar_ap_reconciliation_policy_mode"),
        CheckConstraint("tolerance >= '0'", name="ck_ar_ap_reconciliation_policy_tolerance_nonnegative"),
    )

    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    mode = database.Column(database.String(10), nullable=False, default="strict")
    tolerance = database.Column(ExactNumeric(precision=20, scale=9), nullable=False, default=Decimal("0.01"))
    enabled = database.Column(database.Boolean(), nullable=False, default=True)


class SavedReportView(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Vista guardada de un reporte financiero por usuario y compañía."""

    __tablename__ = "saved_report_view"
    __table_args__ = (
        database.UniqueConstraint("company", "user_id", "report_code", "name", name="uq_saved_report_view_name"),
    )

    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    user_id = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    report_code = database.Column(database.String(50), nullable=False, index=True)
    name = database.Column(database.String(100), nullable=False)
    filters_json = database.Column(database.Text, nullable=False, default="{}")
    display_json = database.Column(database.Text, nullable=False, default="{}")


class ARAPOpenItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Documento abierto del subledger AP/AR.

    El importe histórico se conserva en los eventos de ``ARAPLedgerEntry``;
    ``unallocated_amount`` es solamente una caché positiva para consultas
    rápidas. ``direction`` indica si el documento aumenta el saldo deudor o
    acreedor y evita inferir el sentido a partir de signos mezclados.
    """

    __tablename__ = "ar_ap_open_item"
    __table_args__ = (
        UniqueConstraint("document_type", "document_id", "economic_line_id", name="uq_ar_ap_open_item_source_line"),
        Index("ix_ar_ap_open_item_party_open", "company", "party_type", "party_id", "unallocated_amount"),
        Index("ix_ar_ap_open_item_reference", "document_type", "document_id", "line_number"),
        CheckConstraint("original_amount > '0'", name="ck_ar_ap_open_item_original_positive"),
        CheckConstraint("unallocated_amount >= '0'", name="ck_ar_ap_open_item_unallocated_nonnegative"),
        CheckConstraint("direction IN ('debit', 'credit')", name="ck_ar_ap_open_item_direction"),
    )

    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    ledger_type = database.Column(database.String(10), nullable=False, index=True)
    party_type = database.Column(database.String(20), nullable=False, index=True)
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    account_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    document_type = database.Column(database.String(50), nullable=False, index=True)
    document_id = database.Column(database.String(26), nullable=False, index=True)
    document_no = database.Column(database.String(100), nullable=True, index=True)
    economic_line_id = database.Column(database.String(26), nullable=False, index=True)
    line_number = database.Column(database.Integer(), nullable=True)
    posting_date = database.Column(database.Date(), nullable=False, index=True)
    document_date = database.Column(database.Date(), nullable=True)
    due_date = database.Column(database.Date(), nullable=True)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    original_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    unallocated_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    direction = database.Column(database.String(10), nullable=False)
    status = database.Column(database.String(20), nullable=False, default="open", index=True)
    source_voucher_type = database.Column(database.String(50), nullable=True, index=True)
    source_voucher_id = database.Column(database.String(26), nullable=True, index=True)
    version = database.Column(database.Integer(), nullable=False, default=1)
    memo = database.Column(database.Text(), nullable=True)


class ARAPLedgerEntry(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Movimiento documental inmutable del subledger de cuentas por cobrar y pagar.

    ``document_amount`` es el importe firmado en la moneda del documento: un
    documento que origina saldo lleva signo positivo y una aplicación,
    devolución o reversión lleva el signo que corresponda. El saldo de un
    documento se reconstruye sumando estos movimientos; ningún valor cacheado
    de una factura o pago es la fuente histórica de verdad.

    Las valoraciones por libro viven en :class:`ARAPLedgerBookEntry` para que
    el mismo movimiento documental pueda conciliarse con cada libro financiero
    y con sus líneas de GL, incluso cuando el libro usa otra moneda.
    """

    __tablename__ = "ar_ap_ledger_entry"
    __table_args__ = (
        Index("ix_ar_ap_ledger_entry_company_party_date", "company", "party_type", "party_id", "posting_date"),
        Index("ix_ar_ap_ledger_entry_document", "document_type", "document_id", "posting_date"),
        Index("ix_ar_ap_ledger_entry_reversal", "reversal_of"),
        Index("ix_ar_ap_ledger_entry_voucher", "voucher_type", "voucher_id"),
        CheckConstraint("document_amount <> '0'", name="ck_ar_ap_ledger_entry_amount_nonzero"),
    )

    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    ledger_type = database.Column(database.String(10), nullable=False, index=True)  # AR o AP
    party_type = database.Column(database.String(20), nullable=False, index=True)
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    document_type = database.Column(database.String(50), nullable=False, index=True)
    document_id = database.Column(database.String(26), nullable=False, index=True)
    document_no = database.Column(database.String(100), nullable=True, index=True)
    posting_date = database.Column(database.Date(), nullable=False, index=True)
    document_date = database.Column(database.Date(), nullable=True)
    event_type = database.Column(database.String(30), nullable=False, index=True)
    currency = database.Column(
        database.String(10),
        database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    document_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    # Línea económica que originó el movimiento (necesaria para reconstruir
    # saldos por línea de comprobantes contables sin mutar la evidencia).
    economic_line_id = database.Column(database.String(26), nullable=True, index=True)
    # Optional duplicate references make the row traceable to legacy vouchers.
    reference_type = database.Column(database.String(50), nullable=True, index=True)
    reference_id = database.Column(database.String(26), nullable=True, index=True)
    voucher_type = database.Column(database.String(50), nullable=True, index=True)
    voucher_id = database.Column(database.String(26), nullable=True, index=True)
    fiscal_year_id = database.Column(
        database.String(26), database.ForeignKey(FISCAL_YEAR_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    accounting_period_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNTING_PERIOD_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
    )
    is_reversal = database.Column(database.Boolean(), default=False, nullable=False, index=True)
    reversal_of = database.Column(
        database.String(26),
        database.ForeignKey(AR_AP_LEDGER_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
    )
    is_cancelled = database.Column(database.Boolean(), default=False, nullable=False, index=True)
    memo = database.Column(database.Text(), nullable=True)

    book_entries = database.relationship(
        "ARAPLedgerBookEntry",
        back_populates="ledger_entry",
        foreign_keys="ARAPLedgerBookEntry.ledger_entry_id",
        passive_deletes=True,
    )

    @classmethod
    def document_balance(
        cls,
        document_type: str,
        document_id: str,
        *,
        as_of_date=None,
        currency: str | None = None,
    ) -> Decimal:
        """Reconstruye el saldo documental hasta ``as_of_date``.

        Se incluyen los movimientos cancelados y sus contrapartidas: una
        anulación es evidencia append-only y su suma neta debe ser cero.
        """
        query = select(func.coalesce(func.sum(cls.document_amount), 0)).where(
            cls.document_type == document_type,
            cls.document_id == document_id,
        )
        if as_of_date is not None:
            query = query.where(cls.posting_date <= as_of_date)
        if currency is not None:
            query = query.where(cls.currency == currency)
        value = database.session.execute(query).scalar_one()
        return Decimal(str(value or 0))


class ARAPLedgerBookEntry(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Valoración de un movimiento AR/AP en un libro financiero.

    ``document_amount`` conserva el importe documental y ``book_amount`` su
    importe firmado en la moneda destino del libro. La tasa y las monedas son
    snapshots del posting; cambiar tasas posteriormente no altera una fila
    histórica. ``debit`` y ``credit`` son el importe positivo que se concilia
    con la línea correspondiente de ``GLEntry``.
    """

    __tablename__ = "ar_ap_ledger_book_entry"
    __table_args__ = (
        UniqueConstraint("ledger_entry_id", "ledger_id", name="uq_ar_ap_ledger_book_entry_ledger"),
        Index("ix_ar_ap_ledger_book_entry_ledger_date", "ledger_id", "posting_date"),
        Index("ix_ar_ap_ledger_book_entry_gl", "gl_entry_id"),
        CheckConstraint("exchange_rate > '0'", name="ck_ar_ap_ledger_book_entry_rate_positive"),
        CheckConstraint("book_amount <> '0'", name="ck_ar_ap_ledger_book_entry_amount_nonzero"),
        CheckConstraint(
            "(debit > '0' AND credit = '0') OR (debit = '0' AND credit > '0')",
            name="ck_ar_ap_ledger_book_entry_debit_credit_integrity",
        ),
    )

    ledger_entry_id = database.Column(
        database.String(26),
        database.ForeignKey(AR_AP_LEDGER_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    ledger_id = database.Column(
        database.String(26),
        database.ForeignKey(BOOK_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    posting_date = database.Column(database.Date(), nullable=False, index=True)
    document_currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    book_currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    document_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    book_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=False, default=Decimal("1"))
    debit = database.Column(ExactNumeric(precision=24, scale=8), nullable=False, default=Decimal("0"))
    credit = database.Column(ExactNumeric(precision=24, scale=8), nullable=False, default=Decimal("0"))
    account_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    account_code = database.Column(database.String(50), nullable=True, index=True)
    gl_entry_id = database.Column(
        database.String(26), database.ForeignKey(GL_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    is_reversal = database.Column(database.Boolean(), default=False, nullable=False, index=True)
    reversal_of = database.Column(
        database.String(26),
        database.ForeignKey(AR_AP_LEDGER_BOOK_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
    )
    is_cancelled = database.Column(database.Boolean(), default=False, nullable=False, index=True)
    memo = database.Column(database.Text(), nullable=True)

    ledger_entry = database.relationship(
        "ARAPLedgerEntry",
        back_populates="book_entries",
        foreign_keys=[ledger_entry_id],
    )


@event.listens_for(ARAPLedgerEntry, "before_update")
def _reject_ar_ap_ledger_mutation(mapper, connection, target) -> None:
    """Keep AR/AP documentary evidence immutable except for cancellation state."""
    _reject_ledger_mutation(mapper, connection, target)


@event.listens_for(ARAPLedgerEntry, "before_delete")
def _reject_ar_ap_ledger_delete(mapper, connection, target) -> None:
    """Prevent physical deletion of AR/AP documentary evidence."""
    _reject_ledger_delete(mapper, connection, target)


@event.listens_for(ARAPLedgerBookEntry, "before_update")
def _reject_ar_ap_book_ledger_mutation(mapper, connection, target) -> None:
    """Keep book valuations immutable except for cancellation state."""
    _reject_ledger_mutation(mapper, connection, target)


@event.listens_for(ARAPLedgerBookEntry, "before_insert")
def _populate_ar_ap_book_debit_credit(mapper, connection, target: ARAPLedgerBookEntry) -> None:
    """Derive the GL debit/credit snapshot when only the signed value is supplied."""
    if target.debit in (None, Decimal("0")) and target.credit in (None, Decimal("0")):
        amount = Decimal(str(target.book_amount))
        if amount > 0:
            target.debit = amount
        elif amount < 0:
            target.credit = abs(amount)


@event.listens_for(ARAPLedgerBookEntry, "before_delete")
def _reject_ar_ap_book_ledger_delete(mapper, connection, target) -> None:
    """Prevent physical deletion of book valuations."""
    _reject_ledger_delete(mapper, connection, target)


class WithholdingCertificate(database.Model, DocBase):  # type: ignore[name-defined]
    """Certificado fiscal emitido por una retención aplicada en un pago.

    El certificado conserva una copia inmutable de las líneas calculadas en el
    pago para que la impresión y los reportes fiscales no dependan de cambios
    posteriores en la configuración del proveedor.
    """

    __tablename__ = "withholding_certificate"
    __table_args__ = (
        database.UniqueConstraint("payment_id", name="uq_withholding_certificate_payment"),
        database.UniqueConstraint("certificate_no", name="uq_withholding_certificate_number"),
        database.Index("ix_withholding_certificate_company_date", "company", "posting_date"),
        database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_withholding_certificate_docstatus_vocab"),
    )
    document_type = database.Column(database.String(50), nullable=False, default="withholding_certificate")
    payment_id = database.Column(
        database.String(26),
        database.ForeignKey(PAYMENT_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    supplier_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    supplier_name = database.Column(database.String(200), nullable=False)
    certificate_no = database.Column(database.String(100), nullable=False)
    currency = database.Column(database.String(10), nullable=True)
    gross_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False, default=0)
    withheld_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False, default=0)
    cash_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False, default=0)
    lines_json = database.Column(database.Text(), nullable=False)
    status = database.Column(database.String(30), nullable=False, default="issued", index=True)


class DocumentRelation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Relacion generica entre documentos y sus lineas.

    Guarda la trazabilidad source row -> target row para parcialidades y flujos
    documentales sin acoplar tablas entre modulos.
    """

    __tablename__ = "document_relation"
    __table_args__ = (
        database.Index("ix_document_relation_source", "source_type", "source_id", "source_item_id"),
        database.Index("ix_document_relation_target", "target_type", "target_id", "target_item_id"),
        UniqueConstraint(
            "source_type",
            "source_id",
            "source_item_id",
            "target_type",
            "target_id",
            "target_item_id",
            "relation_type",
            "revision",
            name="uq_document_relation_line_revision",
        ),
        Index(
            "uq_document_relation_active_line",
            "source_type",
            "source_id",
            "source_item_id",
            "target_type",
            "target_id",
            "target_item_id",
            "relation_type",
            unique=True,
            sqlite_where=text("status = 'active' AND relation_type <> 'monetary_credit_allocation'"),
            postgresql_where=text("status = 'active' AND relation_type <> 'monetary_credit_allocation'"),
        ).ddl_if(dialect=DDL_DIALECTS),
    )
    source_type = database.Column(database.String(50), nullable=False)
    source_id = database.Column(database.String(26), nullable=False)
    source_item_id = database.Column(database.String(26), nullable=False, default="")
    target_type = database.Column(database.String(50), nullable=False)
    target_id = database.Column(database.String(26), nullable=False)
    target_item_id = database.Column(database.String(26), nullable=False, default="")

    def __init__(self, **kwargs):
        """Inicializa una relación documental normalizando identificadores nulos a cadena vacía."""
        if "source_item_id" in kwargs and kwargs["source_item_id"] is None:
            kwargs["source_item_id"] = ""
        if "target_item_id" in kwargs and kwargs["target_item_id"] is None:
            kwargs["target_item_id"] = ""
        super().__init__(**kwargs)

    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    rate = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    relation_type = database.Column(database.String(50), nullable=False, index=True)
    revision = database.Column(database.Integer(), nullable=False, default=1)
    # active, reverted, closed. Reverted/closed relations remain as historical trace.
    status = database.Column(database.String(20), default="active", nullable=False, index=True)
    reversed_at = database.Column(UTCDateTime(), nullable=True)
    reversed_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    reversal_reason = database.Column(database.Text(), nullable=True)
    cancelled_at = database.Column(UTCDateTime(), nullable=True)
    cancelled_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    metadata_json = database.Column(database.Text(), nullable=True)


class DocumentFlowLock(database.Model):  # type: ignore[name-defined]
    """Fila estable para serializar el consumo de una línea documental.

    El pendiente de una línea se calcula leyendo las relaciones ya
    registradas. Sin un bloqueo, dos transacciones pueden leer el mismo
    pendiente y crear relaciones hacia destinos distintos que, juntas,
    excedan la cantidad aprobada. La clave identifica el origen y la familia
    de destino para no serializar flujos independientes entre sí.
    """

    __tablename__ = "document_flow_lock"
    lock_key = database.Column(database.String(64), primary_key=True, nullable=False)


class DocumentTransition(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Registro inmutable de una anulación o reversión documental.

    Las referencias son deliberadamente genéricas para conservar el mismo
    contrato entre documentos de ventas, compras, tesorería, inventario y GL.
    """

    __tablename__ = "document_transition"
    __table_args__ = (
        database.UniqueConstraint("source_type", "source_id", "transition_type", name="uq_document_transition_effective"),
        database.Index("ix_document_transition_company_period", "company", "accounting_period_id"),
    )
    source_type = database.Column(database.String(50), nullable=False)
    source_id = database.Column(database.String(26), nullable=False)
    target_type = database.Column(database.String(50), nullable=True)
    target_id = database.Column(database.String(26), nullable=True)
    transition_type = database.Column(database.String(20), nullable=False, index=True)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    posting_date = database.Column(database.Date(), nullable=False)
    accounting_period_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNTING_PERIOD_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    actor_user_id = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    reason = database.Column(database.Text(), nullable=False)
    requested_at = database.Column(UTCDateTime(), nullable=True)
    executed_at = database.Column(UTCDateTime(), default=utcnow, nullable=False)


class DocumentLineFlowState(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Estado acumulado de una linea fuente dentro de un flujo documental.

    La fuente de verdad sigue siendo ``DocumentRelation``; esta tabla actua como
    cache auditable para consultas rapidas y cierres manuales de saldo.
    """

    __tablename__ = "document_line_flow_state"
    __table_args__ = (
        UniqueConstraint(
            "source_type",
            "source_id",
            "source_item_id",
            "target_type",
            name="uq_document_line_flow_state",
        ),
        database.Index("ix_document_line_flow_state_source", "source_type", "source_id", "source_item_id"),
    )
    source_type = database.Column(database.String(50), nullable=False)
    source_id = database.Column(database.String(26), nullable=False)
    source_item_id = database.Column(database.String(26), nullable=False)
    target_type = database.Column(database.String(50), nullable=False)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    source_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False, default=0)
    processed_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False, default=0)
    cancelled_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False, default=0)
    closed_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False, default=0)
    pending_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False, default=0)
    # open, partial, complete, closed, cancelled
    line_status = database.Column(database.String(30), default="open", nullable=False, index=True)
    closed_at = database.Column(UTCDateTime(), nullable=True)
    closed_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    close_reason = database.Column(database.Text(), nullable=True)


class BankTransaction(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Transaccion bancaria importada o ingresada manualmente."""

    __tablename__ = "bank_transaction"
    __table_args__ = (database.UniqueConstraint("identity_key", name="uq_bank_transaction_identity"),)
    identity_key = database.Column(database.String(64), nullable=False)
    bank_account_id = database.Column(
        database.String(26),
        database.ForeignKey(BANK_ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    posting_date = database.Column(database.Date(), nullable=False, index=True)
    deposit = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    withdrawal = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    description = database.Column(database.Text(), nullable=True)
    reference_number = database.Column(database.String(100), nullable=True)
    # Procedencia de importación para movimientos sin referencia bancaria:
    # permite distinguir cargos legítimos repetidos y conservar idempotencia
    # por archivo/fila (#1262).
    import_reference = database.Column(database.String(120), nullable=True, index=True)
    is_reconciled = database.Column(database.Boolean(), default=False, nullable=False)
    payment_entry_id = database.Column(
        database.String(26),
        database.ForeignKey(PAYMENT_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )


@event.listens_for(BankTransaction, "before_insert")
@event.listens_for(BankTransaction, "before_update")
def _validate_bank_transaction_amounts(mapper, connection, target: BankTransaction) -> None:
    """Enforce one positive economic direction for every bank transaction."""
    deposit = Decimal(str(target.deposit or 0))
    withdrawal = Decimal(str(target.withdrawal or 0))
    if deposit < 0 or withdrawal < 0:
        raise ValueError(_("Los montos bancarios no pueden ser negativos."))
    if (deposit > 0) == (withdrawal > 0):
        raise ValueError(_("La transacción bancaria requiere exactamente un deposito o retiro positivo."))


def _identity_amount(value: Any) -> str:
    """Normaliza un importe para que la identidad no dependa de su escala decimal."""
    if value is None:
        return ""
    try:
        return format(Decimal(str(value)).normalize(), "f")
    except (ArithmeticError, ValueError):
        return str(value)


def _bank_transaction_identity(transaction: BankTransaction) -> str:
    """Build a deterministic identity for a bank movement.

    Con referencia bancaria la identidad es la económica
    (cuenta/fecha/referencia/importes). Sin referencia, fecha e importe no
    identifican de forma segura un movimiento (#1262), así que la identidad
    incorpora la procedencia de importación (huella del archivo y posición de
    la fila) para permitir cargos legítimos repetidos sin perder idempotencia.
    """
    discriminator = str(getattr(transaction, "import_reference", "") or "")
    values = (
        str(transaction.bank_account_id or ""),
        transaction.posting_date.isoformat() if transaction.posting_date else "",
        str(transaction.reference_number or ""),
        _identity_amount(transaction.deposit),
        _identity_amount(transaction.withdrawal),
        discriminator,
    )
    return hashlib.sha256("|".join(values).encode("utf-8")).hexdigest()


@event.listens_for(BankTransaction, "before_insert")
@event.listens_for(BankTransaction, "before_update")
def _set_bank_transaction_identity(mapper, connection, target: BankTransaction) -> None:
    """Keep the database-enforced import identity synchronized on writes."""
    target.identity_key = _bank_transaction_identity(target)


# <---------------------------------------------------------------------------------------------> #
# General Ledger — Fuente unica de verdad contable.
#
# Arquitectura Multi-Ledger:
#   - ledger_id apunta al libro contable (Book) al que pertenece esta entrada
#   - Un documento genera N entradas en gl_entry, una por cada libro activo
#   - Libros posibles: Fiscal, NIIF/IFRS, Board Review, Tax, etc.
#
# Dimensiones analiticas en GL:
#   - cost_center_code: dimension Centro de Costo
#   - unit_code: dimension Unidad de Negocio (sucursal/oficina)
#   - project_code: dimension Proyecto
#
# <---------------------------------------------------------------------------------------------> #
class GLBase:
    """General Ledger Base — columnas compartidas por entidades GL."""

    id = database.Column(
        database.String(26),
        primary_key=True,
        nullable=False,
        default=obtiene_texto_unico,
    )
    entity = database.Column(database.String(10), index=True)
    account = database.Column(database.String(50), index=True)
    cost_center = database.Column(database.String(50), index=True)
    unit = database.Column(database.String(10), index=True)
    project = database.Column(database.String(50), index=True)
    book = database.Column(database.String(10), index=True)
    date = database.Column(database.Date)
    transaction = database.Column(database.String(50))
    transaction_id = database.Column(database.String(75))
    order = database.Column(database.Integer(), nullable=True)
    value = database.Column(ExactNumeric(precision=20, scale=8))
    currency_id = database.Column(database.String(10))
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9))
    value_default = database.Column(ExactNumeric(precision=20, scale=8))
    memo = database.Column(database.String(500), nullable=True)
    reference = database.Column(database.String(50))
    line_memo = database.Column(database.String(50), nullable=True)
    internal_reference = database.Column(database.String(50))
    internal_reference_id = database.Column(database.String(75))
    reference1 = database.Column(database.String(50))
    reference2 = database.Column(database.String(50))
    third_type = database.Column(database.String(26))
    third_code = database.Column(database.String(26))
    # Trazabilidad documental para detalle legacy
    voucher_type = database.Column(database.String(50), nullable=True, index=True)
    voucher_id = database.Column(database.String(26), nullable=True, index=True)
    document_no = database.Column(database.String(100), nullable=True, index=True)
    naming_series_id = database.Column(
        database.String(26), database.ForeignKey("naming_series.id", ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )


class ComprobanteContable(database.Model, BaseTransaccion):  # type: ignore[name-defined]
    """Comprobante contable manual."""

    __tablename__ = "comprobante_contable"

    @property
    def total(self) -> Decimal:
        """Suma de los débitos del comprobante contable para aprobación."""
        lines = database.session.execute(select(ComprobanteContableDetalle).filter_by(transaction_id=self.id)).scalars().all()
        return sum((Decimal(str(line.value)) for line in lines if line.value > 0), Decimal("0"))

    voucher_type = database.Column(database.String(50), nullable=True, index=True)
    voucher_id = database.Column(database.String(26), nullable=True, index=True)
    reversal_of = database.Column(database.String(26), nullable=True, index=True)
    document_no = database.Column(database.String(100), nullable=True, index=True)
    naming_series_id = database.Column(
        database.String(26), database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    book_codes = database.Column(database.Text(), nullable=True)
    transaction_currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    base_currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    is_closing = database.Column(database.Boolean(), default=False, nullable=False)
    is_fiscal_year_closing = database.Column(database.Boolean(), default=False, nullable=False)
    fiscal_year_id = database.Column(
        database.String(26),
        database.ForeignKey(
            FISCAL_YEAR_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE, use_alter=True, name="fk_comprobante_fiscal_year"
        ),
        nullable=True,
    )
    is_recurrent = database.Column(database.Boolean(), default=False, nullable=False)
    recurrent_template_id = database.Column(
        database.String(26),
        database.ForeignKey(RECURRING_JOURNAL_TEMPLATE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
    )
    recurrent_application_id = database.Column(
        database.String(26),
        database.ForeignKey(
            "recurring_journal_application.id",
            ondelete=FK_SET_NULL,
            use_alter=True,
            onupdate=FK_CASCADE,
            name="fk_comprobante_recurrent_application",
        ),
        nullable=True,
    )
    capitalized_by_id = database.Column(
        database.String(26),
        database.ForeignKey(
            VOUCHER_ID, ondelete=FK_SET_NULL, use_alter=True, onupdate=FK_CASCADE, name="fk_comprobante_capitalized_by"
        ),
        nullable=True,
    )
    capitalization_origin_id = database.Column(
        database.String(26),
        database.ForeignKey(
            VOUCHER_ID, ondelete=FK_SET_NULL, use_alter=True, onupdate=FK_CASCADE, name="fk_comprobante_capitalization_origin"
        ),
        nullable=True,
    )

    @property
    def capitalized_by_ref(self):
        """Devuelve el ComprobanteContable de capitalización que cubre este documento."""
        if not self.capitalized_by_id:
            return None
        return database.session.get(ComprobanteContable, self.capitalized_by_id)

    @property
    def capitalization_origin_ref(self):
        """Devuelve el ComprobanteContable original que fue capitalizado."""
        if not self.capitalization_origin_id:
            return None
        return database.session.get(ComprobanteContable, self.capitalization_origin_id)


class RecurringJournalTemplate(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Plantilla para comprobantes recurrentes."""

    __tablename__ = "recurring_journal_template"
    code = database.Column(database.String(50), unique=True, index=True, nullable=False)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    ledger_id = database.Column(
        database.String(26), database.ForeignKey(BOOK_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True, index=True
    )
    naming_series_id = database.Column(
        database.String(26), database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    book_codes = database.Column(database.Text(), nullable=True)
    name = database.Column(database.String(100), nullable=False)
    description = database.Column(database.Text(), nullable=True)
    start_date = database.Column(database.Date(), nullable=False)
    end_date = database.Column(database.Date(), nullable=False)
    # monthly, etc.
    frequency = database.Column(database.String(20), default="monthly", nullable=False)
    status = database.Column(database.String(20), default="draft", nullable=False, index=True)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    docstatus = database.Column(database.Integer(), default=0, nullable=False)
    approved_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    approved_at = database.Column(UTCDateTime(), nullable=True)
    cancelled_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    cancelled_at = database.Column(UTCDateTime(), nullable=True)
    cancel_reason = database.Column(database.Text(), nullable=True)
    last_applied_date = database.Column(database.Date(), nullable=True)
    is_completed = database.Column(database.Boolean(), default=False, nullable=False)


class RecurringJournalItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de plantilla para comprobantes recurrentes."""

    __tablename__ = "recurring_journal_item"
    template_id = database.Column(
        database.String(26),
        database.ForeignKey(RECURRING_JOURNAL_TEMPLATE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    account_code = database.Column(database.String(50), nullable=False)
    debit = database.Column(ExactNumeric(precision=20, scale=8), nullable=False, default=0)
    credit = database.Column(ExactNumeric(precision=20, scale=8), nullable=False, default=0)
    description = database.Column(database.String(200), nullable=True)
    cost_center = database.Column(database.String(10), nullable=True)
    unit = database.Column(database.String(10), nullable=True)
    project = database.Column(database.String(10), nullable=True)
    party_type = database.Column(database.String(20), nullable=True)
    party_id = database.Column(database.String(26), nullable=True)
    reference_type = database.Column(database.String(50), nullable=True)
    reference_name = database.Column(database.String(100), nullable=True)
    reference1 = database.Column(database.String(100), nullable=True)
    reference2 = database.Column(database.String(100), nullable=True)
    is_advance = database.Column(database.Boolean(), default=False, nullable=False)


class RecurringJournalApplication(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Registro de aplicacion de comprobante recurrente por periodo."""

    __tablename__ = "recurring_journal_application"
    __table_args__ = (
        UniqueConstraint(
            "company", "ledger_id", "template_id", "fiscal_year", "accounting_period_id", name="uq_recurring_application"
        ),
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    ledger_id = database.Column(
        database.String(26), database.ForeignKey(BOOK_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True, index=True
    )
    template_id = database.Column(
        database.String(26),
        database.ForeignKey(RECURRING_JOURNAL_TEMPLATE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    fiscal_year = database.Column(database.String(50), nullable=False)
    accounting_period_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNTING_PERIOD_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    # El nombre se conserva solo para presentación; la identidad es `accounting_period_id` (#1815).
    accounting_period = database.Column(database.String(50), nullable=False)
    application_date = database.Column(database.Date(), nullable=False)
    # applied, failed, reversed, skipped
    status = database.Column(database.String(20), default="applied", nullable=False, index=True)
    journal_id = database.Column(
        database.String(26),
        database.ForeignKey(
            VOUCHER_ID, ondelete=FK_SET_NULL, use_alter=True, onupdate=FK_CASCADE, name="fk_recurring_application_journal"
        ),
        nullable=True,
    )
    applied_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    error_message = database.Column(database.Text(), nullable=True)


class ComprobanteContableDetalle(database.Model, GLBase):  # type: ignore[name-defined]
    """Comprobante contable manual detalle."""

    __tablename__ = "comprobante_contable_detalle"
    __table_args__ = (database.Index("ix_comprobante_detalle_tx", "transaction", "transaction_id"),)

    is_advance = database.Column(database.Boolean(), default=False, nullable=False)
    bank_account_id = database.Column(
        database.String(26),
        database.ForeignKey(BANK_ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    # Identidad estable de la línea económica y referencia AP/AR estructurada.
    economic_line_id = database.Column(database.String(26), nullable=True, index=True)
    reference_open_item_id = database.Column(
        database.String(26), database.ForeignKey(AR_AP_OPEN_ITEM_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    reference_type = database.Column(database.String(50), nullable=True, index=True)
    reference_name = database.Column(database.String(100), nullable=True, index=True)
    reference_exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)


class GLEntry(database.Model):  # type: ignore[name-defined]
    """Todos los registros que afecten estados financieros vienen de esta tabla.

    Multi-Ledger: cada entrada pertenece a un ledger_id (libro contable).
    Para cada transaccion se genera una gl_entry por cada libro activo.
    Libros disponibles: Fiscal, NIIF/IFRS, Board Review, Tax, etc.

    Dimensiones analiticas de primer nivel:
    - cost_center_code: Centro de Costos
    - unit_code: Unidad de Negocio (sucursal/oficina) — dimension analitica
    - project_code: Proyecto
    """

    __tablename__ = "gl_entry"
    __table_args__ = (
        database.Index("ix_gl_entry_voucher", "voucher_type", "voucher_id"),
        database.Index("ix_gl_entry_party", "party_type", "party_id"),
        database.Index("ix_gl_entry_company_date", "company", "posting_date"),
        database.Index("ix_gl_entry_company_cost_center", "company", "cost_center_code"),
        database.Index("ix_gl_entry_ledger", "ledger_id", "posting_date"),
        database.Index("ix_gl_entry_report_scope", "company", "ledger_id", "posting_date", "account_id"),
        database.Index("ix_gl_entry_reversal", "reversal_of"),
        ForeignKeyConstraint(
            ["company", "cost_center_code"], ["cost_center.entity", "cost_center.code"], ondelete=FK_RESTRICT
        ),
        CheckConstraint(
            "(debit > '0' AND credit = '0') OR (debit = '0' AND credit > '0')",
            name="ck_gl_entry_debit_credit_integrity",
        ),
        CheckConstraint("debit >= '0'", name="ck_gl_entry_debit_non_negative"),
        CheckConstraint("credit >= '0'", name="ck_gl_entry_credit_non_negative"),
    )

    id = database.Column(
        database.String(26),
        primary_key=True,
        nullable=False,
        default=obtiene_texto_unico,
    )
    posting_date = database.Column(database.Date(), nullable=False, index=True)
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    # Libro contable al que pertenece esta entrada (Fiscal, NIIF, Board Review, etc.)
    ledger_id = database.Column(
        database.String(26), database.ForeignKey(BOOK_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    account_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    account_code = database.Column(database.String(50), nullable=True, index=True)
    # Debito y credito en moneda base de la compania
    debit = database.Column(ExactNumeric(precision=20, scale=8), nullable=False, default=0)
    credit = database.Column(ExactNumeric(precision=20, scale=8), nullable=False, default=0)
    # Debito y credito en moneda original de la transaccion
    debit_in_account_currency = database.Column(ExactNumeric(precision=20, scale=8), nullable=True)
    credit_in_account_currency = database.Column(ExactNumeric(precision=20, scale=8), nullable=True)
    account_currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    company_currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    # Tercero (AR/AP) — requerido si la cuenta es receivable o payable
    party_type = database.Column(database.String(20), nullable=True)
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    bank_account_id = database.Column(
        database.String(26),
        database.ForeignKey(BANK_ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    is_advance = database.Column(database.Boolean(), default=False, nullable=False)
    is_fiscal_year_closing = database.Column(database.Boolean(), default=False, nullable=False)
    # Trazabilidad de voucher — permite rastrear el origen de cada entrada
    voucher_type = database.Column(database.String(50), nullable=False)
    voucher_id = database.Column(database.String(26), nullable=False)
    # Identificador documental (series) persistido para trazabilidad cruzada
    document_no = database.Column(database.String(100), nullable=True, index=True)
    naming_series_id = database.Column(
        database.String(26), database.ForeignKey(NAMING_SERIES_ID, ondelete=FK_SET_NULL, onupdate=FK_CASCADE), nullable=True
    )
    # Periodo fiscal
    fiscal_year_id = database.Column(
        database.String(26),
        database.ForeignKey(FISCAL_YEAR_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    accounting_period_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNTING_PERIOD_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    reference_type = database.Column(database.String(50), nullable=True, index=True)
    reference_name = database.Column(database.String(100), nullable=True, index=True)
    reference_open_item_id = database.Column(
        database.String(26),
        database.ForeignKey(AR_AP_OPEN_ITEM_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    economic_line_id = database.Column(database.String(26), nullable=True, index=True)
    # Dimensiones analiticas de primer nivel
    cost_center_code = database.Column(database.String(10), nullable=True)
    # Unidad de negocio como dimension analitica (sucursal, oficina, punto de venta)
    unit_code = database.Column(
        database.String(10), database.ForeignKey(_UNIT_CODE_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    project_code = database.Column(
        database.String(10), database.ForeignKey(_PROJECT_CODE_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.String(500), nullable=True)
    # Reversion contable append-only
    is_reversal = database.Column(database.Boolean(), default=False, nullable=False)
    reversal_of = database.Column(
        database.String(26), database.ForeignKey(GL_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    is_cancelled = database.Column(database.Boolean(), default=False, nullable=False)
    created = database.Column(UTCDateTime(), default=utcnow, nullable=False)
    created_by = database.Column(database.String(26), nullable=True)
    modified = database.Column(
        UTCDateTime(),
        default=utcnow,
        onupdate=utcnow,
        nullable=True,
    )
    modified_by = database.Column(database.String(26), nullable=True)
    exchange_revaluation_run_id = database.Column(
        database.String(26),
        database.ForeignKey("exchange_revaluation.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )


# <---------------------------------------------------------------------------------------------> #
# Accounting Dimensions — Dimensiones analiticas adicionales en GL.
# Complementan las dimensiones de primer nivel (cost_center, unit, project).
# <---------------------------------------------------------------------------------------------> #
class DimensionType(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Tipo de dimension analitica adicional."""

    __tablename__ = "dimension_type"
    name = database.Column(database.String(50), nullable=False, unique=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class DimensionValue(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Valor de una dimension analitica con identidad normalizada unica."""

    __tablename__ = "dimension_value"
    __table_args__ = (
        database.Index(
            "uq_dimension_value_type_normalized_company",
            "dimension_type_id",
            "normalized_value",
            database.func.coalesce(database.literal_column("company IS NOT NULL"), database.false()),
            database.func.coalesce(database.literal_column("company"), ""),
            unique=True,
        ),
    )
    dimension_type_id = database.Column(
        database.String(26),
        database.ForeignKey("dimension_type.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    value = database.Column(database.String(100), nullable=False)
    normalized_value = database.Column(
        database.String(400).with_variant(database.String(400, collation="C"), "postgresql"),
        nullable=False,
    )
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


@event.listens_for(DimensionValue, "before_insert")
@event.listens_for(DimensionValue, "before_update")
def _normalize_dimension_value_before_write(mapper: Any, connection: Any, target: DimensionValue) -> None:
    """Deriva la clave normalizada en toda escritura ORM antes de persistir."""
    del mapper, connection
    target.normalized_value = normalize_dimension_value(target.value)


event.listens_for(GLEntry, "before_update")(_reject_ledger_mutation)
event.listens_for(GLEntry, "before_delete")(_reject_ledger_delete)


# <---------------------------------------------------------------------------------------------> #
# Account Mapping — Asignacion jerarquica de cuentas contables.
# Orden de resolucion: item_account > party_account > company_default_account
# <---------------------------------------------------------------------------------------------> #
class ItemAccount(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Asignacion de cuentas contables por item y compania."""

    __tablename__ = "item_account"
    __table_args__ = (UniqueConstraint("item_code", "company", name="uq_item_account"),)
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    income_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    expense_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    cogs_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    stock_adjustment_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    cost_center_code = database.Column(database.String(10), nullable=True)


class PartyAccount(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Asignacion de cuentas contables por tercero y compania."""

    __tablename__ = "party_account"
    __table_args__ = (UniqueConstraint("party_id", "company", name="uq_party_account"),)
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    receivable_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    payable_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )


class CompanyDefaultAccount(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Cuentas contables predeterminadas por compania."""

    __tablename__ = "company_default_account"
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        unique=True,
    )
    default_receivable = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_payable = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_cash = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_bank = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_income = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_expense = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_cogs = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    inventory_adjustment_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    # Cuenta puente para conciliacion de recepciones con facturas de compra
    bridge_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    landed_cost_pending_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    purchase_settlement_variance_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    customer_advance_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    supplier_advance_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    apply_advances_automatically = database.Column(database.Boolean(), default=False, nullable=False)
    bank_difference_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_sales_tax_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_purchase_tax_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    default_rounding_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    exchange_gain_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    exchange_loss_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    unrealized_exchange_gain_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    unrealized_exchange_loss_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    deferred_income_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    deferred_expense_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    sales_discount_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    purchase_discount_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    period_profit_loss_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    retained_earnings_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )


class CashFlowAccountMapping(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Clasificación NIC 7 explícita de una cuenta contable por compañía.

    La capa de presentación del Estado de Flujo de Efectivo no deduce nada
    del catálogo: cada cuenta con movimientos debe estar clasificada aquí
    (operación, inversión, financiamiento o efectivo) para poder generar
    el reporte. El catálogo contable describe la naturaleza de la cuenta;
    esta tabla decide cómo se presenta en el EFE.
    """

    __tablename__ = "cash_flow_account_mapping"
    __table_args__ = (
        database.UniqueConstraint("company", "account_id", name="uq_cash_flow_mapping_cuenta_compania"),
        database.Index("ix_cash_flow_mapping_company", "company"),
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    account_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    # operating | investing | financing | cash
    flow_section = database.Column(database.String(20), nullable=False)


# <---------------------------------------------------------------------------------------------> #
# Tax Structure — Impuestos (estructura sin logica de calculo).
# <---------------------------------------------------------------------------------------------> #
TAX_TYPES = frozenset({"percentage", "fixed"})


class Tax(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Definicion de impuesto."""

    __tablename__ = "tax"
    name = database.Column(database.String(100), nullable=False)
    rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    # percentage, fixed
    tax_type = database.Column(database.String(20), nullable=False)
    # purchase, sales, both
    applies_to = database.Column(database.String(20), default="both", nullable=False, index=True)
    account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    is_charge = database.Column(database.Boolean(), default=False, nullable=False)
    is_capitalizable = database.Column(database.Boolean(), default=False, nullable=False)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)

    @validates("tax_type")
    def _validate_tax_type(self, _key: str, value: str) -> str:
        """Rechaza tipos de impuesto fuera del contrato del modelo."""
        if value not in TAX_TYPES:
            raise ValueError(_("El tipo de impuesto seleccionado no es válido."))
        return value


class TaxTemplate(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Plantilla de impuestos para aplicar a documentos."""

    __tablename__ = "tax_template"
    name = database.Column(database.String(100), nullable=False)
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    # buying, selling
    template_type = database.Column(database.String(20), default="selling", nullable=False, index=True)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class TaxTemplateItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de plantilla de impuestos."""

    __tablename__ = "tax_template_item"
    tax_template_id = database.Column(
        database.String(26),
        database.ForeignKey("tax_template.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    tax_id = database.Column(
        database.String(26),
        database.ForeignKey("tax.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    sequence = database.Column(database.Integer(), nullable=True)
    # net_line, net_document, previous_total
    calculation_base = database.Column(database.String(30), default="net_document", nullable=False)
    # additive, deductive
    behavior = database.Column(database.String(20), default="additive", nullable=False)
    is_inclusive = database.Column(database.Boolean(), default=False, nullable=False)


class TaxRule(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Regla fiscal configurable para el motor de calculo."""

    __tablename__ = "tax_rule"
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    name = database.Column(database.String(100), nullable=False)
    applies_to = database.Column(database.String(20), default="both", nullable=False, index=True)
    level = database.Column(database.String(20), default="transaction", nullable=False, index=True)
    merge_strategy = database.Column(database.String(20), default="override", nullable=False, index=True)
    concept = database.Column(database.String(50), nullable=False, index=True)
    tax_type = database.Column(database.String(20), default="tax", nullable=False)
    calculation_method = database.Column(database.String(20), default="percentage", nullable=False)
    rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    base_mode = database.Column(database.String(30), default="goods", nullable=False)
    include_concepts = database.Column(database.Text(), nullable=True)
    exclude_concepts = database.Column(database.Text(), nullable=True)
    allowed_item_categories = database.Column(database.Text(), nullable=True)
    sequence = database.Column(database.Integer(), default=10, nullable=False, index=True)
    accounting_treatment = database.Column(database.String(50), default="separate_tax_account", nullable=False)
    recognition_event = database.Column(database.String(30), default="invoice", nullable=False)
    account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    affects_inventory = database.Column(database.Boolean(), default=False, nullable=False)
    affects_cost = database.Column(database.Boolean(), default=False, nullable=False)
    affects_document_total = database.Column(database.Boolean(), default=True, nullable=False)
    affects_settlement = database.Column(database.Boolean(), default=False, nullable=False)
    participates_in_next_base = database.Column(database.Boolean(), default=False, nullable=False)
    allocation_method = database.Column(database.String(30), nullable=True)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    country = database.Column(database.String(10), nullable=True)
    valid_from = database.Column(database.Date(), nullable=True)
    valid_to = database.Column(database.Date(), nullable=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False, index=True)


class DocumentTaxSummary(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Snapshot fiscal consolidado por documento."""

    __tablename__ = "document_tax_summary"
    __table_args__ = (UniqueConstraint("document_type", "document_id", name="uq_document_tax_summary_document"),)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    document_type = database.Column(database.String(50), nullable=False, index=True)
    document_id = database.Column(database.String(26), nullable=False, index=True)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    subtotal = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    document_tax_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    capitalizable_tax_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    separate_tax_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    withholding_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    grand_total = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    source_payload_json = database.Column(database.Text(), nullable=True)


class DocumentTaxLine(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Línea fiscal persistida y desacoplada de reglas futuras."""

    __tablename__ = "document_tax_line"
    __table_args__ = (UniqueConstraint("document_tax_summary_id", "line_index", name="uq_document_tax_line_idx"),)
    document_tax_summary_id = database.Column(
        database.String(26),
        database.ForeignKey("document_tax_summary.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    line_index = database.Column(database.Integer(), nullable=False)
    rule_id = database.Column(database.String(26), nullable=True, index=True)
    concept = database.Column(database.String(100), nullable=False)
    tax_type = database.Column(database.String(30), nullable=False)
    calculation_method = database.Column(database.String(30), nullable=False, default="manual")
    base_amount = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    accounting_treatment = database.Column(database.String(50), nullable=False, default="separate_tax_account")
    account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    affects_inventory = database.Column(database.Boolean(), default=False, nullable=False)
    affects_document_total = database.Column(database.Boolean(), default=True, nullable=False)
    affects_settlement = database.Column(database.Boolean(), default=False, nullable=False)
    included_in_price = database.Column(database.Boolean(), default=False, nullable=False)
    notes = database.Column(database.Text(), nullable=True)
    allocation_method = database.Column(database.String(30), nullable=True)
    metadata_json = database.Column(database.Text(), nullable=True)
    rule_snapshot_json = database.Column(database.Text(), nullable=True)
    source_payload_json = database.Column(database.Text(), nullable=True)


# <---------------------------------------------------------------------------------------------> #
# Pricing — Listas de precios e items.
# <---------------------------------------------------------------------------------------------> #
class PriceList(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Lista de precios."""

    __tablename__ = "price_list"
    name = database.Column(database.String(100), nullable=False)
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    is_buying = database.Column(database.Boolean(), default=False, nullable=False)
    is_selling = database.Column(database.Boolean(), default=True, nullable=False)
    is_default = database.Column(database.Boolean(), default=False, nullable=False)
    is_active = database.Column(database.Boolean(), default=True, nullable=False)


class ItemPrice(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Precio de un item en una lista de precios."""

    __tablename__ = "item_price"
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    price_list_id = database.Column(
        database.String(26),
        database.ForeignKey("price_list.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    price = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    min_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    valid_from = database.Column(database.Date(), nullable=True)
    valid_upto = database.Column(database.Date(), nullable=True)


class BankMatchingRule(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Regla configurable para matching de extractos bancarios."""

    __tablename__ = "bank_matching_rule"
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    bank_account_id = database.Column(
        database.String(26),
        database.ForeignKey("bank_account.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    name = database.Column(database.String(100), nullable=False)
    days_tolerance = database.Column(database.Integer(), default=7, nullable=False)
    amount_tolerance = database.Column(ExactNumeric(precision=24, scale=8), default=0, nullable=False)
    reference_contains = database.Column(database.String(100), nullable=True)
    priority = database.Column(database.Integer(), default=100, nullable=False, index=True)
    is_active = database.Column(database.Boolean(), default=True, nullable=False, index=True)
    auto_reconcile = database.Column(database.Boolean(), default=False, nullable=False)


# <---------------------------------------------------------------------------------------------> #
# Reconciliation — Conciliacion de cuentas (AR, AP, Bancos).
# <---------------------------------------------------------------------------------------------> #
class Reconciliation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Conciliacion de cuentas."""

    __tablename__ = "reconciliation"
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    recon_date = database.Column(database.Date(), nullable=False)
    # bank, AR, AP
    recon_type = database.Column(database.String(20), nullable=False)
    # Identificador legible por el usuario (series por compania/doctype
    # arap_settlement). Nullable: conciliaciones historicas conservan solo el
    # ULID interno y la interfaz hace fallback a el. La numeracion se asigna
    # manualmente por despliegue segun la politica vigente de la base de datos.
    document_no = database.Column(database.String(100), nullable=True, index=True)


class ReconciliationItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de conciliacion."""

    __tablename__ = "reconciliation_item"
    __table_args__ = (
        database.Index("ix_reconciliation_item_source", "source_type", "source_id"),
        database.Index("ix_reconciliation_item_target", "target_type", "target_id"),
        database.Index("ix_reconciliation_item_leg", "target_type", "target_id", "bank_account_id"),
    )
    reconciliation_id = database.Column(
        database.String(26),
        database.ForeignKey("reconciliation.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    reference_type = database.Column(database.String(50), nullable=False)
    reference_id = database.Column(database.String(26), nullable=False, index=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    allocated_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    reconciliation_date = database.Column(database.Date(), nullable=True, index=True)
    # draft, partial, reconciled, cancelled
    status = database.Column(database.String(20), default="reconciled", nullable=False, index=True)
    source_type = database.Column(database.String(50), nullable=True)
    source_id = database.Column(database.String(26), nullable=True)
    target_type = database.Column(database.String(50), nullable=True)
    target_id = database.Column(database.String(26), nullable=True)
    # Contexto contable de la asignacion (conciliacion bancaria).  Las
    # columnas son nullable para no romper datos legacy: las partidas sin
    # contexto deben diagnosticarse y migrarse con backfill.
    company = database.Column(database.String(10), nullable=True, index=True)
    bank_account_id = database.Column(database.String(26), nullable=True)
    # Moneda en la que esta expresado allocated_amount (moneda de la cuenta
    # bancaria de la pierna conciliada).
    currency = database.Column(database.String(10), nullable=True)
    ledger_id = database.Column(database.String(26), nullable=True)
    # Direccion economica de la pierna bancaria: deposit | withdrawal.
    direction = database.Column(database.String(20), nullable=True)
    # Tasa historica moneda funcional -> currency vigente a la fecha de la
    # conciliacion; 1 cuando ambas monedas coinciden.
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)


# <---------------------------------------------------------------------------------------------> #
# Conciliacion de Compras — Framework moderno (process-first, event-driven).
# Concilia recepciones de mercancia con facturas de proveedor de forma desacoplada.
# <---------------------------------------------------------------------------------------------> #


class PurchaseMatchingConfig(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Configuracion de matching de compras por compania.

    Parametros configurables que permiten al usuario ajustar el motor de
    conciliacion sin alterar datos historicos.
    """

    __tablename__ = "purchase_matching_config"
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        unique=True,
    )
    # 2-way: OC vs Factura | 3-way: OC vs Recepcion vs Factura
    matching_type = database.Column(database.String(10), default="3-way", nullable=False)
    # percentage | absolute
    price_tolerance_type = database.Column(database.String(10), default="percentage", nullable=False)
    price_tolerance_value = database.Column(ExactNumeric(precision=24, scale=8), default=0, nullable=False)
    # percentage | absolute
    qty_tolerance_type = database.Column(database.String(10), default="percentage", nullable=False)
    qty_tolerance_value = database.Column(ExactNumeric(precision=20, scale=9), default=0, nullable=False)
    # Si True, toda factura debe referenciar una OC
    require_purchase_order = database.Column(database.Boolean(), default=True, nullable=False)
    # Si True, se requiere cuenta puente configurada en CompanyDefaultAccount
    bridge_account_required = database.Column(database.Boolean(), default=True, nullable=False)
    # Si True, la conciliacion se ejecuta automaticamente al aprobar la factura
    auto_reconcile = database.Column(database.Boolean(), default=True, nullable=False)
    # Si True, diferencias de precio generan asiento de ajuste; False -> rechazo
    allow_price_difference = database.Column(database.Boolean(), default=False, nullable=False)


class SalesMatchingConfig(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Configuracion de matching de ventas por compania.

    Controla la validacion de precios entre Orden de Venta y Factura.
    El modo 3-way (OV + Nota de Entrega + Factura) es el predeterminado.
    """

    __tablename__ = "sales_matching_config"
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        unique=True,
    )
    # 3-way: OV + DN + Factura | 2-way: OV + Factura
    matching_type = database.Column(database.String(10), default="3-way", nullable=False)
    # percentage | absolute
    price_tolerance_type = database.Column(database.String(10), default="percentage", nullable=False)
    price_tolerance_value = database.Column(ExactNumeric(precision=24, scale=8), default=0, nullable=False)
    # Si True, toda factura debe referenciar una OV
    require_sales_order = database.Column(database.Boolean(), default=True, nullable=False)
    # Si False, diferencias de precio fuera de tolerancia rechazan; True -> permiten con warning
    allow_price_difference = database.Column(database.Boolean(), default=False, nullable=False)
    # Si True, la compania acepta contabilizar facturas con articulos inventariables
    # pendientes de entrega aunque no haya existencias suficientes. Desactivada por
    # defecto: la bandera nunca autoriza despachar con inventario negativo.
    allow_invoice_without_stock = database.Column(database.Boolean(), default=False, nullable=False)


class PurchaseEconomicEvent(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Evento economico inmutable generado por documentos de compra.

    Los eventos son append-only y trazables.  Cada accion relevante del
    flujo de compras produce un evento que el motor contable puede consumir
    de forma independiente.
    """

    __tablename__ = "purchase_economic_event"
    # GOODS_RECEIVED | INVOICE_RECEIVED | MATCH_COMPLETED | MATCH_FAILED | MATCH_CANCELLED
    event_type = database.Column(database.String(30), nullable=False, index=True)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    # purchase_receipt | purchase_invoice | purchase_reconciliation
    document_type = database.Column(database.String(50), nullable=False, index=True)
    document_id = database.Column(database.String(26), nullable=False, index=True)
    payload = database.Column(database.Text(), nullable=True)
    idempotency_key = database.Column(database.String(255), nullable=True, unique=True, index=True)
    # pending | processed | failed | skipped
    processing_status = database.Column(database.String(20), default="pending", nullable=False, index=True)
    processed_at = database.Column(UTCDateTime(), nullable=True)


class PurchaseReconciliation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Conciliacion de recepciones de compra con facturas de proveedor."""

    __tablename__ = "purchase_reconciliation"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_purchase_reconciliation_idempotency"),
        Index(
            "ix_purchase_recon_active_invoice",
            "purchase_invoice_id",
            unique=True,
            sqlite_where=text("status != 'cancelled'"),
            postgresql_where=text("status != 'cancelled'"),
        ),
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    purchase_order_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_order.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    purchase_receipt_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_receipt.id", ondelete=FK_SET_NULL, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    purchase_invoice_id = database.Column(
        database.String(26),
        database.ForeignKey(PURCHASE_INVOICE_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    idempotency_key = database.Column(database.String(255), nullable=True)
    # matching_type snapshot from config at the time of reconciliation
    matching_type = database.Column(database.String(10), default="3-way", nullable=False)
    price_tolerance_type = database.Column(database.String(10), nullable=True)
    price_tolerance_value = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    qty_tolerance_type = database.Column(database.String(10), nullable=True)
    qty_tolerance_value = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    matched_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    matched_date = database.Column(database.Date(), nullable=True)
    # pending_receipt | pending_invoice | partial | reconciled | disputed | cancelled
    status = database.Column(database.String(20), default="pending_receipt", nullable=False, index=True)


class PurchaseReconciliationItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Detalle de conciliacion de compra por linea de recepcion y factura."""

    __tablename__ = "purchase_reconciliation_item"
    __table_args__ = (
        database.Index("ix_purch_recon_item_order", "purchase_order_item_id"),
        database.Index("ix_purch_recon_item_receipt", "purchase_receipt_item_id"),
        database.Index("ix_purch_recon_item_invoice", "purchase_invoice_item_id"),
    )
    purchase_reconciliation_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_reconciliation.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    purchase_order_item_id = database.Column(
        database.String(26),
        database.ForeignKey("purchase_order_item.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    purchase_receipt_item_id = database.Column(
        database.String(26),
        database.ForeignKey(_PURCHASE_RECEIPT_ITEM_ID_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    purchase_invoice_item_id = database.Column(
        database.String(26),
        database.ForeignKey(_PURCHASE_INVOICE_ITEM_ID_FK, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey(ITEM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    warehouse = database.Column(
        database.String(20),
        database.ForeignKey(WAREHOUSE_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    uom = database.Column(
        database.String(20), database.ForeignKey(UOM_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    received_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    invoiced_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    matched_qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    received_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    invoiced_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    matched_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    price_difference = database.Column(ExactNumeric(precision=24, scale=8), nullable=False, default=0)
    # partial, reconciled, cancelled
    status = database.Column(database.String(20), default="reconciled", nullable=False, index=True)


class PurchaseReceiptReturnAllocation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Evidencia por línea de una devolución física de recepción.

    La fila es append-only: ``status`` puede pasar a ``cancelled`` durante una
    anulación, pero la cantidad y los importes históricos no se reescriben.
    """

    __tablename__ = "purchase_receipt_return_allocation"
    original_receipt_item_id = database.Column(
        database.String(26),
        database.ForeignKey(_PURCHASE_RECEIPT_ITEM_ID_FK, ondelete=FK_RESTRICT),
        nullable=False,
        index=True,
    )
    return_receipt_item_id = database.Column(
        database.String(26),
        database.ForeignKey(_PURCHASE_RECEIPT_ITEM_ID_FK, ondelete=FK_RESTRICT),
        nullable=False,
        unique=True,
        index=True,
    )
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT), nullable=False, index=True
    )
    qty = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    transaction_currency = database.Column(database.String(10), nullable=False)
    base_currency = database.Column(database.String(10), nullable=False)
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    status = database.Column(database.String(20), default="active", nullable=False, index=True)


class PurchaseInvoiceReceiptAllocation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Compensación auditable entre una línea de factura y una recepción."""

    __tablename__ = "purchase_invoice_receipt_allocation"
    invoice_item_id = database.Column(
        database.String(26),
        database.ForeignKey(_PURCHASE_INVOICE_ITEM_ID_FK, ondelete=FK_RESTRICT),
        nullable=False,
        index=True,
    )
    receipt_item_id = database.Column(
        database.String(26),
        database.ForeignKey(_PURCHASE_RECEIPT_ITEM_ID_FK, ondelete=FK_RESTRICT),
        nullable=False,
        index=True,
    )
    purchase_order_item_id = database.Column(
        database.String(26), database.ForeignKey("purchase_order_item.id", ondelete=FK_RESTRICT), nullable=True, index=True
    )
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT), nullable=False, index=True
    )
    qty_in_base_uom = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    receipt_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    receipt_base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    invoice_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    invoice_base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    price_variance_base = database.Column(ExactNumeric(precision=24, scale=8), nullable=False, default=0)
    exchange_variance_base = database.Column(ExactNumeric(precision=24, scale=8), nullable=False, default=0)
    transaction_currency = database.Column(database.String(10), nullable=False)
    base_currency = database.Column(database.String(10), nullable=False)
    receipt_exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    invoice_exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    status = database.Column(database.String(20), default="active", nullable=False, index=True)


class PurchaseCreditNoteAllocation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Aplicación auditable de una nota de crédito de proveedor por línea."""

    __tablename__ = "purchase_credit_note_allocation"
    credit_note_item_id = database.Column(
        database.String(26),
        database.ForeignKey(_PURCHASE_INVOICE_ITEM_ID_FK, ondelete=FK_RESTRICT),
        nullable=False,
        index=True,
    )
    invoice_item_id = database.Column(
        database.String(26),
        database.ForeignKey(_PURCHASE_INVOICE_ITEM_ID_FK, ondelete=FK_RESTRICT),
        nullable=False,
        index=True,
    )
    return_receipt_item_id = database.Column(
        database.String(26), database.ForeignKey(_PURCHASE_RECEIPT_ITEM_ID_FK, ondelete=FK_RESTRICT), nullable=True, index=True
    )
    company = database.Column(
        database.String(10), database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT), nullable=False, index=True
    )
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    base_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    allocation_type = database.Column(database.String(30), nullable=False)
    transaction_currency = database.Column(database.String(10), nullable=False)
    base_currency = database.Column(database.String(10), nullable=False)
    exchange_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=False)
    status = database.Column(database.String(20), default="active", nullable=False, index=True)


# <---------------------------------------------------------------------------------------------> #
# Exchange Revaluation — Revalorizacion de saldos en moneda extranjera.
# <---------------------------------------------------------------------------------------------> #
class ExchangeRevaluation(database.Model, DocBase):  # type: ignore[name-defined]
    """Revalorizacion de moneda extranjera."""

    __tablename__ = "exchange_revaluation"
    __table_args__ = (database.CheckConstraint("docstatus IN (0, 1, 2)", name="ck_exchange_revaluation_docstatus_vocab"),)
    year = database.Column(database.Integer(), nullable=True, index=True)
    month = database.Column(database.Integer(), nullable=True, index=True)
    run_date = database.Column(database.Date(), nullable=True, index=True)
    generated_journal = database.Column(database.Boolean(), default=False, nullable=False)
    target_account_id = database.Column(
        database.String(26), database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    currency = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    journal_entry_id = database.Column(database.String(26), nullable=True)
    reversal_journal_id = database.Column(database.String(26), nullable=True)
    voided_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    voided_at = database.Column(UTCDateTime(), nullable=True)
    void_reason = database.Column(database.Text(), nullable=True)
    processed_documents_count = database.Column(database.Integer(), default=0, nullable=False)
    affected_documents_count = database.Column(database.Integer(), default=0, nullable=False)
    total_gain = database.Column(ExactNumeric(precision=24, scale=8), default=0, nullable=False)
    total_loss = database.Column(ExactNumeric(precision=24, scale=8), default=0, nullable=False)


class ExchangeRevaluationItem(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de revalorizacion de moneda extranjera."""

    __tablename__ = "exchange_revaluation_item"
    revaluation_id = database.Column(
        database.String(26),
        database.ForeignKey("exchange_revaluation.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    reference_type = database.Column(database.String(50), nullable=False)
    reference_id = database.Column(database.String(26), nullable=False, index=True)
    old_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    new_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    difference_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    source_document_type = database.Column(database.String(50), nullable=True, index=True)
    source_document_id = database.Column(database.String(26), nullable=True, index=True)
    source_document_no = database.Column(database.String(100), nullable=True, index=True)
    partner_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    partner_type = database.Column(database.String(20), nullable=True, index=True)
    account_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    ledger_id = database.Column(
        database.String(26), database.ForeignKey(BOOK_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True, index=True
    )
    original_currency_id = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    ledger_currency_id = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    open_amount_original = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    previous_ledger_balance = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    closing_rate = database.Column(ExactNumeric(precision=20, scale=9), nullable=True)
    revalued_balance = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    exchange_difference = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    journal_line_id = database.Column(
        database.String(26),
        database.ForeignKey(GL_ENTRY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    bank_account_id = database.Column(
        database.String(26),
        database.ForeignKey(BANK_ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )


# <---------------------------------------------------------------------------------------------> #
# Period Close — Cockpit de cierre contable mensual.
# <---------------------------------------------------------------------------------------------> #
class PeriodCloseRun(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Ejecucion de cierre de periodo."""

    __tablename__ = "period_close_run"
    __table_args__ = (database.UniqueConstraint("company", "period_id", name="uq_period_close_run_company_period"),)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    period_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNTING_PERIOD_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    # open, in_progress, closed
    run_status = database.Column(database.String(20), nullable=False)
    closed_by = database.Column(database.String(26), nullable=True)
    closed_at = database.Column(UTCDateTime(), nullable=True)


class PeriodCloseCheck(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Verificacion realizada durante el cierre de periodo."""

    __tablename__ = "period_close_check"
    close_run_id = database.Column(
        database.String(26),
        database.ForeignKey("period_close_run.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    check_type = database.Column(database.String(50), nullable=False)
    check_status = database.Column(database.String(20), nullable=False)
    message = database.Column(database.Text(), nullable=True)


# <---------------------------------------------------------------------------------------------> #
# Collaboration — Comentarios, Asignaciones y Workflows.
# <---------------------------------------------------------------------------------------------> #
# <---------------------------------------------------------------------------------------------> #
# File Attachments — Archivos adjuntos.
# <---------------------------------------------------------------------------------------------> #
class File(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Archivo adjunto al sistema."""

    __tablename__ = "file"
    file_name = database.Column(database.String(255), nullable=False)
    file_path = database.Column(database.String(500), nullable=True)
    blob_reference = database.Column(database.String(500), nullable=True)
    file_size = database.Column(database.Integer(), nullable=True)
    mime_type = database.Column(database.String(100), nullable=True)
    # Hash SHA-256 del contenido real, calculado al almacenar el archivo.
    # Es inmutable una vez persistido; queda NULL solo en archivos históricos.
    sha256 = database.Column(database.String(64), nullable=True, index=True)
    uploaded_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    remarks = database.Column(database.Text(), nullable=True)


class FileAttachment(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Relacion entre un archivo y cualquier registro del sistema."""

    __tablename__ = "file_attachment"
    file_id = database.Column(
        database.String(26),
        database.ForeignKey("file.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    reference_type = database.Column(database.String(50), nullable=False, index=True)
    reference_id = database.Column(database.String(26), nullable=False, index=True)


# <---------------------------------------------------------------------------------------------> #
# Audit Log — Auditoria real de cambios en datos criticos.
# <---------------------------------------------------------------------------------------------> #
class AuditLog(database.Model):  # type: ignore[name-defined]
    """Log de auditoria inmutable de cambios en registros criticos."""

    __tablename__ = "audit_log"
    id = database.Column(
        database.String(26),
        primary_key=True,
        nullable=False,
        default=obtiene_texto_unico,
    )
    entity_type = database.Column(database.String(50), nullable=False, index=True)
    entity_id = database.Column(database.String(26), nullable=False, index=True)
    # insert, update, delete
    action = database.Column(database.String(20), nullable=False)
    before_data = database.Column(database.Text(), nullable=True)
    after_data = database.Column(database.Text(), nullable=True)
    user_id = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True, index=True
    )
    timestamp = database.Column(UTCDateTime(), default=utcnow, nullable=False)


class AuditTrail(database.Model):  # type: ignore[name-defined]
    """Bitácora centralizada e inmutable de eventos por documento."""

    __tablename__ = "audit_trail"
    __table_args__ = (
        database.Index(
            "ix_audit_trail_document_lookup",
            "document_type",
            "document_id",
            "timestamp",
        ),
        database.Index("ix_audit_trail_payload_hash", "payload_hash"),
        database.Index("ix_audit_trail_prev_hash", "prev_hash"),
    )
    id = database.Column(database.String(26), primary_key=True, nullable=False, default=obtiene_texto_unico)
    document_type = database.Column(database.String(80), nullable=False)
    document_id = database.Column(database.String(26), nullable=False)
    document_no = database.Column(database.String(100), nullable=True, index=True)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    action = database.Column(database.String(32), nullable=False, index=True)
    actor_user_id = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True, index=True
    )
    actor_name = database.Column(database.String(255), nullable=True)
    timestamp = database.Column(
        UTCDateTime(),
        default=utcnow,
        nullable=False,
    )
    before_json = database.Column(database.Text(), nullable=True)
    after_json = database.Column(database.Text(), nullable=True)
    changes_json = database.Column(database.Text(), nullable=True)
    comment = database.Column(database.Text(), nullable=True)
    source_module = database.Column(database.String(80), nullable=True, index=True)
    ip_address = database.Column(database.String(64), nullable=True)
    user_agent = database.Column(database.String(512), nullable=True)
    prev_hash = database.Column(database.String(64), nullable=True)
    payload_hash = database.Column(database.String(64), nullable=True)
    hash_version = database.Column(database.Integer(), nullable=True)
    # Banderas de canal derivadas del contexto confiable de ejecucion, nunca del
    # payload del cliente. Toda accion web o aprobacion humana de un borrador MCP
    # es (False, False); alta/edicion/borrador/solicitud via MCP es (True, False);
    # solo una autoaprobacion efectivamente ejecutada por MCP es (True, True).
    # Las filas historicas heredan False por el default aditivo y su hash v1/v2
    # no incluye estas columnas, por lo que la verificacion de cadena no cambia.
    mcp_transaction = database.Column(database.Boolean(), nullable=False, default=False, server_default=database.false())
    mcp_autoapprove = database.Column(database.Boolean(), nullable=False, default=False, server_default=database.false())


class AuditChainState(database.Model):  # type: ignore[name-defined]
    """Mutable chain-head pointer kept separately from immutable audit evidence."""

    __tablename__ = "audit_chain_state"
    id = database.Column(database.String(16), primary_key=True)
    head_hash = database.Column(database.String(64), nullable=True)


class EmailQueue(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Cola de correos electrónicos y registro de notificaciones del sistema."""

    __tablename__ = "email_queue"
    document_type = database.Column(database.String(80), nullable=True, index=True)
    document_id = database.Column(database.String(50), nullable=True, index=True)
    recipient = database.Column(database.String(255), nullable=False)
    subject = database.Column(database.String(255), nullable=False)
    body = database.Column(database.Text(), nullable=False)
    is_html = database.Column(database.Boolean(), nullable=False, default=False, server_default=database.false())
    status = database.Column(database.String(20), nullable=False, default="pending", index=True)
    error_message = database.Column(database.Text(), nullable=True)
    attempts = database.Column(database.Integer(), nullable=False, default=0)
    sent_at = database.Column(UTCDateTime(), nullable=True)


class DocumentTask(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Lightweight cloud task assigned to a document."""

    __tablename__ = "document_task"
    document_type = database.Column(database.String(80), nullable=False, index=True)
    document_id = database.Column(database.String(26), nullable=False, index=True)
    document_no = database.Column(database.String(100), nullable=True, index=True)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    title = database.Column(database.String(255), nullable=False)
    description = database.Column(database.Text(), nullable=True)
    assigned_by = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    assigned_to = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    status = database.Column(database.String(20), nullable=False, default="open", index=True)
    priority = database.Column(database.String(20), nullable=False, default="normal", index=True)
    due_date = database.Column(database.Date(), nullable=True, index=True)
    created_at = database.Column(UTCDateTime(), default=utcnow, nullable=False)
    updated_at = database.Column(
        UTCDateTime(),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )
    completed_at = database.Column(UTCDateTime(), nullable=True)


class Budget(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Encabezado de presupuesto."""

    __tablename__ = "budget"
    __table_args__ = (UniqueConstraint("company", "ledger_id", "fiscal_year_id", "budget_code", name="uq_budget_code"),)
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    ledger_id = database.Column(
        database.String(26),
        database.ForeignKey(BOOK_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    fiscal_year_id = database.Column(
        database.String(26),
        database.ForeignKey(FISCAL_YEAR_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    budget_code = database.Column(database.String(50), nullable=False, index=True)
    name = database.Column(database.String(100), nullable=False)
    description = database.Column(database.Text(), nullable=True)
    currency_id = database.Column(
        database.String(10), database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=False
    )
    status = database.Column(database.String(20), default="draft", nullable=False, index=True)

    approved_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    approved_at = database.Column(UTCDateTime(), nullable=True)
    closed_by = database.Column(
        database.String(26), database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE), nullable=True
    )
    closed_at = database.Column(UTCDateTime(), nullable=True)


class BudgetLine(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Linea de presupuesto normalizada."""

    __tablename__ = "budget_line"
    __table_args__ = (
        UniqueConstraint(
            "budget_id",
            "account_id",
            "cost_center_id",
            "period_id",
            "business_unit_id",
            "project_id",
            name="uq_budget_line",
        ),
    )
    budget_id = database.Column(
        database.String(26),
        database.ForeignKey("budget.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    account_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    cost_center_id = database.Column(
        database.String(26),
        database.ForeignKey("cost_center.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    business_unit_id = database.Column(
        database.String(26),
        database.ForeignKey(UNIT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    project_id = database.Column(
        database.String(26),
        database.ForeignKey(PROJECT_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    period_id = database.Column(
        database.String(26),
        database.ForeignKey(ACCOUNTING_PERIOD_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    description = database.Column(database.String(200), nullable=True)


class BudgetImport(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Lote de importación de presupuesto."""

    __tablename__ = "budget_import"
    budget_id = database.Column(
        database.String(26),
        database.ForeignKey("budget.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    filename = database.Column(database.String(255), nullable=False)
    # validated, imported, failed
    status = database.Column(database.String(20), default="validated", nullable=False)
    rows_read = database.Column(database.Integer(), default=0)
    rows_inserted = database.Column(database.Integer(), default=0)
    errors_count = database.Column(database.Integer(), default=0)


class BudgetImportLine(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Línea temporal de importación para previsualización."""

    __tablename__ = "budget_import_line"
    import_id = database.Column(
        database.String(26),
        database.ForeignKey("budget_import.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    row_index = database.Column(database.Integer(), nullable=False, default=0, index=True)
    account_id = database.Column(database.String(26), nullable=True)
    cost_center_id = database.Column(database.String(26), nullable=True)
    business_unit_id = database.Column(database.String(26), nullable=True)
    project_id = database.Column(database.String(26), nullable=True)
    period_id = database.Column(database.String(26), nullable=True)
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    description = database.Column(database.String(255), nullable=True)


class UserCompanyAccess(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Alcance de compañías asignado a un usuario interno.

    Los roles conservan los permisos globales por módulo y acción; esta tabla
    únicamente determina en qué compañías puede ejercerlos cada usuario.
    """

    __tablename__ = "user_company_access"
    __table_args__ = (UniqueConstraint("user_id", "company_code", name="uq_user_company_access"),)

    user_id = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    company_code = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )


class AuthSecretIssuanceLock(database.Model):  # type: ignore[name-defined]
    """Persistent row used to serialize credential issuance per account."""

    __tablename__ = "auth_secret_issuance_lock"

    user_id = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        primary_key=True,
    )


class RecognizedDevice(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Navegador o dispositivo reconocido para un usuario.

    Almacena una representación HMAC del token UUID4 entregado como cookie.
    El token original solo existe en el cliente y se valida contra esta tabla
    en cada inicio de sesión cuando la protección de orígenes está habilitada.
    """

    __tablename__ = "recognized_device"

    user_id = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    token = database.Column(database.String(36), nullable=False, unique=True, index=True)
    user_agent = database.Column(database.String(255), nullable=True)
    ip_address = database.Column(database.String(45), nullable=True)
    expires_at = database.Column(UTCDateTime(), nullable=False)


class OtpVerification(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Código OTP de un solo uso para verificación de dispositivo o recuperación.

    Cada registro almacena una representación HMAC del código de 6 dígitos,
    con un tiempo de vida corto (5 minutos por defecto) y un contador de
    intentos. Se marca como consumido tras una validación exitosa o al
    exceder el máximo de intentos permitidos.
    """

    __tablename__ = "otp_verification"

    user_id = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    code = database.Column(database.String(6), nullable=False)
    purpose = database.Column(database.String(30), nullable=False, default="device_verification")
    expires_at = database.Column(UTCDateTime(), nullable=False)
    attempts = database.Column(database.Integer(), nullable=False, default=0)
    consumed = database.Column(database.Boolean(), nullable=False, default=False)


class PasswordResetToken(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Token de un solo uso para recuperación de contraseña por email.

    El token generado criptográficamente tiene un TTL de 1 hora. La base de
    datos conserva solo un HMAC hexadecimal para poder validarlo sin almacenar
    el secreto que se entrega en el enlace.
    """

    __tablename__ = "password_reset_token"

    user_id = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    token = database.Column(database.String(64), nullable=False, unique=True, index=True)
    expires_at = database.Column(UTCDateTime(), nullable=False)
    consumed = database.Column(database.Boolean(), nullable=False, default=False)


def _get_hierarchy_descendants(node_instance, model_class) -> list:
    """Devuelve la lista plana de descendientes de un nodo jerárquico."""
    if not node_instance.id:
        return []
    if hasattr(node_instance, "entity") and getattr(node_instance, "entity", None) is not None:
        query = database.select(model_class).filter_by(entity=node_instance.entity)
    elif hasattr(node_instance, "company") and getattr(node_instance, "company", None) is not None:
        query = database.select(model_class).filter_by(company=node_instance.company)
    else:
        query = database.select(model_class)
    all_nodes = database.session.execute(query).scalars().all()
    children_map: dict[str, list] = {}
    for node in all_nodes:
        if node.parent_id:
            children_map.setdefault(node.parent_id, []).append(node)
    res = []
    stack = list(children_map.get(node_instance.id, []))
    visited = set()
    while stack:
        curr = stack.pop()
        if curr.id in visited:
            continue
        visited.add(curr.id)
        res.append(curr)
        stack.extend(children_map.get(curr.id, []))
    return res


def _has_restricting_foreign_key_reference(connection, target_column, value: str) -> bool:
    """Detect persisted rows behind any declared RESTRICT foreign key."""
    target_table = target_column.table
    references = []
    for table in database.metadata.tables.values():
        for constraint in table.foreign_key_constraints:
            if (constraint.ondelete or "RESTRICT").upper().replace("_", " ") not in {"RESTRICT", "NO ACTION"}:
                continue

            elements = list(constraint.elements)
            if not any(
                element.column.table is target_table and element.column.name == target_column.name for element in elements
            ):
                continue

            if len(elements) == 1:
                reference_query = select(1).select_from(table).where(elements[0].parent == value)
            else:
                target_alias = target_table.alias()
                join_condition = and_(*(element.parent == target_alias.c[element.column.name] for element in elements))
                reference_query = (
                    select(1)
                    .select_from(table.join(target_alias, join_condition))
                    .where(target_alias.c[target_column.name] == value)
                )
            references.append(reference_query.exists())
    if not references:
        return False
    return connection.execute(select(1).where(or_(*references)).limit(1)).first() is not None


def _item_has_usage(connection, item_code: str) -> bool:
    """Detecta si un item ya tiene registros transaccionales o de stock."""
    usage_tables = (
        StockLedgerEntry.__table__,
        StockEntryItem.__table__,
        PurchaseOrderItem.__table__,
        PurchaseReceiptItem.__table__,
        PurchaseInvoiceItem.__table__,
        SalesOrderItem.__table__,
        DeliveryNoteItem.__table__,
        SalesInvoiceItem.__table__,
        PurchaseQuotationAwardItem.__table__,
        PurchaseRequestItem.__table__,
        PurchaseQuotationItem.__table__,
        SupplierQuotationItem.__table__,
        SalesRequestItem.__table__,
        SalesQuotationItem.__table__,
        ImportLandedCostItem.__table__,
    )
    for table in usage_tables:
        if "item_code" not in table.c:
            continue
        statement = select(1).select_from(table).where(table.c.item_code == item_code).limit(1)
        if connection.execute(statement).first():
            return True
    return False


def _party_has_unconstrained_usage(connection, party_id: str) -> bool:
    """Detect persisted business references to a party without declared foreign keys."""
    reference_tables = (PaymentReference.__table__, RecurringJournalItem.__table__)
    for table in reference_tables:
        statement = select(1).select_from(table).where(table.c.party_id == party_id).limit(1)
        if connection.execute(statement).first():
            return True
    return False


@event.listens_for(Item, "before_update", propagate=True)
def _lock_item_default_uom_after_usage(_mapper, connection, target) -> None:
    """Impide modificar la UOM base de un item con uso transaccional."""
    state = inspect(target)
    if not state.attrs.default_uom.history.has_changes():
        return
    if not target.code or not _item_has_usage(connection, str(target.code)):
        return
    raise ValueError(_("La unidad predeterminada no se puede cambiar cuando el item ya tiene registros."))


@event.listens_for(Item, "before_delete", propagate=True)
def _lock_item_delete_after_usage(_mapper, connection, target) -> None:
    """Impide eliminar físicamente un item si ya tiene uso transaccional."""
    from cacao_accounting.exceptions import IntegrityError

    if target.code and (
        _item_has_usage(connection, str(target.code))
        or _has_restricting_foreign_key_reference(connection, Item.__table__.c.code, str(target.code))
    ):
        raise IntegrityError(
            _(
                "El artículo cuenta con transacciones activas en el sistema y no puede ser eliminado físicamente. "
                "Se sugiere en su lugar su inactivación o bloqueo."
            )
        )


@event.listens_for(Warehouse, "before_delete", propagate=True)
def _lock_warehouse_delete_after_usage(_mapper, connection, target) -> None:
    """Impide eliminar físicamente una bodega si ya tiene uso transaccional."""
    from cacao_accounting.exceptions import IntegrityError

    if target.code and _has_restricting_foreign_key_reference(connection, Warehouse.__table__.c.code, str(target.code)):
        raise IntegrityError(
            _(
                "La bodega cuenta con transacciones activas en el sistema y no puede ser eliminada físicamente. "
                "Se sugiere en su lugar su inactivación o bloqueo."
            )
        )


@event.listens_for(Party, "before_delete", propagate=True)
def _lock_party_delete_after_usage(_mapper, connection, target) -> None:
    """Impide eliminar físicamente un tercero (cliente/proveedor) si ya tiene uso transaccional."""
    from cacao_accounting.exceptions import IntegrityError

    if target.id and (
        _has_restricting_foreign_key_reference(connection, Party.__table__.c.id, str(target.id))
        or _party_has_unconstrained_usage(connection, str(target.id))
    ):
        raise IntegrityError(
            _(
                "El cliente/proveedor cuenta con transacciones activas en el sistema y no puede ser eliminado físicamente. "
                "Se sugiere en su lugar su inactivación o bloqueo."
            )
        )


# <---------------------------------------------------------------------------------------------> #
# Cash Flow Forecast — Pronóstico de Flujo de Caja
# <---------------------------------------------------------------------------------------------> #
class CashForecast(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Representa una versión del presupuesto / pronóstico de caja."""

    __tablename__ = "cash_forecast"
    __table_args__ = (UniqueConstraint("company", "fiscal_year_id", "version", name="uq_cash_forecast_version"),)

    version = database.Column(database.String(50), nullable=False)
    description = database.Column(database.String(200), nullable=True)
    fiscal_year_id = database.Column(
        database.String(26),
        database.ForeignKey(FISCAL_YEAR_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    periodicity = database.Column(database.String(20), nullable=False)  # weekly, monthly
    approved_by = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
    )
    approved_at = database.Column(UTCDateTime(), nullable=True)


class CashForecastEntry(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Detalle de cada movimiento proyectado manualmente."""

    __tablename__ = "cash_forecast_entry"

    forecast_id = database.Column(
        database.String(26),
        database.ForeignKey("cash_forecast.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    type = database.Column(database.String(20), nullable=False)  # Income, Expense
    concept = database.Column(database.String(100), nullable=False)
    currency = database.Column(
        database.String(10),
        database.ForeignKey(CURRENCY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
    )
    amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False)
    estimated_date = database.Column(database.Date(), nullable=False)
    notes = database.Column(database.Text(), nullable=True)


class ApprovalMatrix(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Matriz de aprobación de documentos configurada por compañía."""

    __tablename__ = "approval_matrix"

    company_id = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    document_type = database.Column(database.String(50), nullable=False, index=True)
    role_id = database.Column(
        database.String(26),
        database.ForeignKey(ROLES_ID_COLUMN, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    user_id = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    min_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=False, default=0)
    max_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    approval_level = database.Column(database.Integer(), nullable=False, default=1)
    enabled = database.Column(database.Boolean(), default=True, nullable=False)


class ApprovalRequest(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Solicitud de aprobación para un documento transaccional."""

    __tablename__ = "approval_request"
    __table_args__ = (
        Index(
            "uq_approval_pending_review",
            "document_type",
            "document_id",
            "company_id",
            unique=True,
            sqlite_where=text("status = 'Pending Approval'"),
            postgresql_where=text("status = 'Pending Approval'"),
        ).ddl_if(dialect=DDL_DIALECTS),
    )

    document_type = database.Column(database.String(50), nullable=False, index=True)
    document_id = database.Column(database.String(26), nullable=False, index=True)
    company_id = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    requested_by = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    current_level = database.Column(database.Integer(), nullable=False, default=1)
    required_level = database.Column(database.Integer(), nullable=False, default=1)
    status = database.Column(database.String(50), nullable=False, default="Pending Approval")
    created_at = database.Column(UTCDateTime(), default=utcnow, nullable=False)
    cancellation_date = database.Column(database.Date(), nullable=True)
    cancellation_reason = database.Column(database.Text(), nullable=True)
    policy_snapshot = database.Column(database.JSON(), nullable=True)
    review_payload = database.Column(database.JSON(), nullable=True)


class ApprovalAction(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Registro de acciones tomadas sobre una solicitud de aprobación."""

    __tablename__ = "approval_action"

    approval_request_id = database.Column(
        database.String(26),
        database.ForeignKey("approval_request.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    approved_by = database.Column(
        database.String(26),
        database.ForeignKey(USER_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    role_id = database.Column(
        database.String(26),
        database.ForeignKey(ROLES_ID_COLUMN, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    rule_id = database.Column(
        database.String(26),
        database.ForeignKey("approval_matrix.id", ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=True,
        index=True,
    )
    limit_allowed = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    document_amount = database.Column(ExactNumeric(precision=24, scale=8), nullable=True)
    action = database.Column(database.String(50), nullable=False)  # "approve", "reject"
    comments = database.Column(database.Text(), nullable=True)
    level = database.Column(database.Integer(), nullable=True)
    created_at = database.Column(UTCDateTime(), default=utcnow, nullable=False)


class BalanceConfirmation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Representa la solicitud de confirmación de saldo externa."""

    __tablename__ = "balance_confirmation"

    company = database.Column(
        database.String(10),
        database.ForeignKey(ENTITY_CODE, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    document_no = database.Column(database.String(100), nullable=True, index=True)
    document_type = database.Column(database.String(50), default="balance_confirmation", nullable=False)
    party_type = database.Column(database.String(20), nullable=False)  # customer | supplier
    party_id = database.Column(
        database.String(26),
        database.ForeignKey(PARTY_ID, ondelete=FK_RESTRICT, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    cutoff_date = database.Column(database.Date(), nullable=False)
    status = database.Column(database.String(50), default="draft", nullable=False, index=True)

    sent_at = database.Column(UTCDateTime(), nullable=True)
    viewed_at = database.Column(UTCDateTime(), nullable=True)
    responded_at = database.Column(UTCDateTime(), nullable=True)
    cancelled_at = database.Column(UTCDateTime(), nullable=True)
    expires_at = database.Column(UTCDateTime(), nullable=True)

    snapshot_json = database.Column(database.Text(), nullable=True)
    snapshot_hash = database.Column(database.String(64), nullable=True)

    response_type = database.Column(database.String(50), nullable=True)  # confirmed | disputed
    response_comment = database.Column(database.Text(), nullable=True)

    respondent_first_name = database.Column(database.String(100), nullable=True)
    respondent_last_name = database.Column(database.String(100), nullable=True)
    respondent_email = database.Column(database.String(150), nullable=True)
    respondent_ip = database.Column(database.String(64), nullable=True)
    respondent_user_agent = database.Column(database.String(512), nullable=True)


class BalanceConfirmationInvitation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Representa cada destinatario autorizado para responder la confirmación."""

    __tablename__ = "balance_confirmation_invitation"
    __table_args__ = (UniqueConstraint("balance_confirmation_id", "email", name="uq_balance_confirmation_invitation"),)

    balance_confirmation_id = database.Column(
        database.String(26),
        database.ForeignKey("balance_confirmation.id", ondelete=FK_CASCADE, onupdate=FK_CASCADE),
        nullable=False,
        index=True,
    )
    email = database.Column(database.String(150), nullable=False)
    token_hash = database.Column(database.String(64), nullable=False, index=True)
    verification_code_hash = database.Column(database.String(64), nullable=False)
    status = database.Column(database.String(50), default="pending", nullable=False)

    sent_at = database.Column(UTCDateTime(), nullable=True)
    verified_at = database.Column(UTCDateTime(), nullable=True)
    last_access_at = database.Column(UTCDateTime(), nullable=True)
    failed_attempts = database.Column(database.Integer(), default=0, nullable=False)
    expires_at = database.Column(UTCDateTime(), nullable=True)


# Issue #759: las tablas de evidencia pura que nunca se mutan en los flujos
# actuales llevan la misma garantia append-only que GLEntry/StockLedgerEntry.
event.listens_for(ExchangeRevaluationItem, "before_update")(_reject_ledger_mutation)
event.listens_for(ExchangeRevaluationItem, "before_delete")(_reject_ledger_delete)
event.listens_for(PurchaseEconomicEvent, "before_update")(_reject_ledger_mutation)
event.listens_for(PurchaseEconomicEvent, "before_delete")(_reject_ledger_delete)
event.listens_for(DocumentTransition, "before_update")(_reject_ledger_mutation)
event.listens_for(DocumentTransition, "before_delete")(_reject_ledger_delete)
event.listens_for(AuditLog, "before_update")(_reject_ledger_mutation)
event.listens_for(AuditLog, "before_delete")(_reject_ledger_delete)
event.listens_for(ExternalCounterAuditLog, "before_update")(_reject_ledger_mutation)
event.listens_for(ExternalCounterAuditLog, "before_delete")(_reject_ledger_delete)


@event.listens_for(File, "before_update")
def _reject_file_hash_mutation(mapper, connection, target) -> None:  # noqa: ARG001
    """Impide reescribir el SHA-256 una vez persistido un archivo.

    El hash es la evidencia de integridad del contenido almacenado. Un archivo
    histórico puede pasar de ``NULL`` a un valor calculado por un backfill
    controlado, pero un hash ya persistido no cambia ni se borra.
    """
    history = inspect(target).attrs["sha256"].history
    if history.has_changes() and history.deleted and history.deleted[0] is not None:
        raise ValueError(_("El hash SHA-256 de un archivo almacenado es inmutable."))
