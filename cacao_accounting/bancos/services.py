# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Caja y Bancos."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from decimal import Decimal

import json

from typing import Any, Sequence, TypedDict, cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from flask import Blueprint, flash, redirect, request, url_for
from flask_login import current_user

from cacao_accounting.exceptions import flash_error
from cacao_accounting.currency_precision import (
    CurrencyPrecisionError,
    currency_amount_exceeds,
    currency_decimals as configured_currency_decimals,
    quantize_currency_amount,
)
from cacao_accounting.numbers import coerce_decimal, quantize_exchange_rate
from cacao_accounting.default_scope import lock_default_scope

from cacao_accounting.bancos.reconciliation_service import (
    BankReconciliationError,
    find_bank_reconciliation_candidates,
)

from cacao_accounting.bancos.statement_service import (
    BankStatementError,
    create_bank_difference_journal,
)

from cacao_accounting.database import (
    BankAccount,
    Accounts,
    Bank,
    BankAccountNumberingConfig,
    BankTransaction,
    Book,
    ComprobanteContable,
    CostCenter,
    Currency,
    DocumentRelation,
    Entity,
    ExternalCounter,
    GLEntry,
    NamingSeries,
    Party,
    PaymentEntry,
    PaymentExternalReference,
    PaymentReference,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashReconciliation,
    PettyCashReplenishment,
    PettyCashReplenishmentExpense,
    PettyCashVoucher,
    Project,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseReconciliation,
    Reconciliation,
    ReconciliationItem,
    SalesOrder,
    SalesInvoice,
    SeriesExternalCounterMap,
    Unit,
    User,
    database,
)

from cacao_accounting.auth.permisos import Permisos

from cacao_accounting.database.helpers import get_active_naming_series

from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

from cacao_accounting.contabilidad.posting_service import PostingError

from cacao_accounting.document_flow import create_document_relation, revert_relations_for_target
from cacao_accounting.document_flow.payment import register_payment_cancellation_hook


from cacao_accounting.document_flow.registry import normalize_doctype


from cacao_accounting.document_flow.service import refresh_outstanding_amount_cache

from cacao_accounting.i18n import _
from cacao_accounting.document_identifiers import (
    IdentifierConfigurationError,
    PAYMENT_TYPE_TO_ENTITY_TYPE,
    assign_document_identifier,
    parse_posting_date,
)

from cacao_accounting.decorators import exige_acceso_compania

from cacao_accounting.fiscal_persistence_service import load_document_fiscal_lines, persist_document_fiscal_snapshot

from cacao_accounting.list_filters import apply_list_filters, apply_period_filter, attach_period_picker, require_period_company

from cacao_accounting.ledger_queries import primary_ledger_id


from cacao_accounting.database.utc import utcnow

LA_CUENTA_BANCARIA_SELECCIONADA_NO_TIENE_MONEDA_ = "La cuenta bancaria seleccionada no tiene moneda configurada."
LA_ESTRUCTURA_DEL_PAGO_NO_ES_VALIDA = "La estructura del pago no es válida."
YA_EXISTE_UNA_CAJA_CHICA_CON_ESE_NOMBRE_EN_LA_CO = "Ya existe una caja chica con ese nombre en la compañía."
YA_EXISTE_UNA_CONCILIACION_PARA_ESA_CAJA_Y_FECHA = "Ya existe una conciliación para esa caja y fecha."


bancos = Blueprint("bancos", __name__, template_folder="templates")

BANCOS_TRANSACCION_LISTA_HTML = "bancos/transaccion_lista.html"

BANCOS_BANCO_CUENTA_NUEVO_HTML = "bancos/banco_cuenta_nuevo.html"

BANCOS_PAGO_LISTA_HTML = "bancos/pago_lista.html"

BANCOS_BANCOS_PAGO = "bancos.bancos_pago"

BANCOS_CONCILIACION_ENDPOINT = "bancos.bancos_conciliacion_bancaria"

COMPRAS_FACTURA_COMPRA_ROUTE = "compras.compras_factura_compra"

VENTAS_FACTURA_VENTA_ROUTE = "ventas.ventas_factura_venta"

LABEL_FACTURA_COMPRA = "Factura de Compra"

LABEL_FACTURA_VENTA = "Factura de Venta"

PAYMENT_TYPES = ("pay", "receive", "internal_transfer", "debit_note", "credit_note")

# Tipos de movimiento que pueden emitir un cheque propio de la compañía.
# ``receive`` queda fuera porque un cheque recibido de un tercero no consume la
# chequera de la empresa.
CHECKBOOK_PAYMENT_TYPES = frozenset({"pay", "debit_note", "credit_note"})

# #2535: contrato unico entre las acciones del flujo documental y los
# parametros que el formulario de pago realmente lee.
PAYMENT_SOURCE_PARAMS = (
    "from_purchase_invoice",
    "from_sales_invoice",
    "from_purchase_order",
    "from_sales_order",
    "from_purchase_credit_note",
    "from_purchase_debit_note",
    "from_sales_credit_note",
    "from_sales_debit_note",
    "from_sales_return",
)


def currency_decimals(currency_code: str | None) -> int:
    """Devuelve los decimales configurados para una moneda, limitados a 8.

    Sin precisión configurada la operación se bloquea (#2534), como en el
    resto de los caminos de posting: nunca se asume una escala de dos
    decimales para una moneda no configurada.
    """
    return configured_currency_decimals(currency_code)


def _safe_bank_reconciliation_candidates(transaction: BankTransaction) -> list[Any]:
    """Obtiene sugerencias sin romper el panel por datos bancarios históricos inválidos."""
    try:
        return find_bank_reconciliation_candidates(transaction.id)
    except BankReconciliationError:
        return []


class PaymentPayload(TypedDict, total=False):
    """Normalized payload for the payment form."""

    payment_type: str | None
    company: str | None
    bank_account_id: str | None
    posting_date: str | None
    paid_amount: object | None
    received_amount: object | None
    party_id: str | None
    party_type: str | None
    naming_series_id: str | None
    external_counter_id: str | None
    external_number: str | None
    target_bank_account_id: str | None
    mode_of_payment: str | None
    cost_center_code: str | None
    unit_code: str | None
    project_code: str | None
    paid_from_account_id: str | None
    paid_to_account_id: str | None
    reference_date: str | None
    party_name: str | None
    reference_no: str | None
    external_reference: str | None
    currency: str | None
    remarks: str | None
    lines: list[dict[str, object]] | None
    advance_mode: bool | None
    tax_lines: object | None
    tax_summary: object | None


def latest_payment_external_reference(payment_id: str) -> PaymentExternalReference | None:
    """Return the current immutable external-reference version for a payment."""
    return database.session.execute(
        database.select(PaymentExternalReference)
        .filter_by(payment_id=payment_id)
        .order_by(PaymentExternalReference.version.desc())
        .limit(1)
    ).scalar_one_or_none()


def list_payment_external_reference_versions(payment_id: str) -> list[PaymentExternalReference]:
    """List a payment's external-reference versions in chronological order."""
    return list(
        database.session.execute(
            database.select(PaymentExternalReference)
            .filter_by(payment_id=payment_id)
            .order_by(PaymentExternalReference.version)
        ).scalars()
    )


def set_initial_payment_external_reference(
    payment: PaymentEntry,
    external_reference: str | None,
    actor_id: str | None,
) -> PaymentExternalReference | None:
    """Set a draft payment's initial external reference without rewriting history.

    An absent optional value is intentionally a no-op, allowing callers such as
    the payment-entry API to share this function without branching.
    """
    value = _normalized_payment_external_reference(external_reference)
    if not value:
        return None

    locked_payment = _lock_payment_for_external_reference(payment)
    if locked_payment.docstatus != 0:
        raise ValueError(_("La referencia inicial solo puede agregarse a un pago en borrador."))
    latest = latest_payment_external_reference(locked_payment.id)
    if latest:
        return latest
    return _append_payment_external_reference(locked_payment, value, actor_id, version=1)


def add_approved_payment_external_reference(
    payment: PaymentEntry,
    external_reference: str | None,
    actor_id: str | None,
) -> PaymentExternalReference | None:
    """Append a new external-reference version to an approved payment."""
    value = _normalized_payment_external_reference(external_reference)
    if not value:
        return None

    locked_payment = _lock_payment_for_external_reference(payment)
    if locked_payment.docstatus != 1:
        raise ValueError(_("Solo se puede agregar una referencia a un pago aprobado."))
    latest = latest_payment_external_reference(locked_payment.id)
    if latest and latest.external_reference == value:
        return latest
    next_version = latest.version + 1 if latest else 1
    return _append_payment_external_reference(locked_payment, value, actor_id, version=next_version)


def _normalized_payment_external_reference(external_reference: str | None) -> str:
    """Normalize and validate an optional reference before persistence."""
    value = str(external_reference or "").strip()
    if len(value) > 250:
        raise ValueError(_("La referencia externa no puede exceder 250 caracteres."))
    return value


def _lock_payment_for_external_reference(payment: PaymentEntry) -> PaymentEntry:
    """Reload and lock the payment before assigning a version number."""
    locked_payment = database.session.execute(
        database.select(PaymentEntry)
        .where(PaymentEntry.id == payment.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked_payment is None:
        raise ValueError(_("No se encontró el pago indicado."))
    return locked_payment


def _append_payment_external_reference(
    payment: PaymentEntry,
    external_reference: str,
    actor_id: str | None,
    *,
    version: int,
) -> PaymentExternalReference:
    """Add an immutable, attributed version to the caller's transaction."""
    author_id = str(actor_id or "").strip()
    author = database.session.get(User, author_id) if author_id else None
    if author is None or not author.active:
        raise ValueError(_("La solicitud requiere un usuario activo identificado."))
    reference = PaymentExternalReference(
        payment_id=payment.id,
        version=version,
        external_reference=external_reference,
        created_by=author_id,
    )
    from cacao_accounting.internal_control_service import payment_external_reference_insert

    with payment_external_reference_insert(reference, payment):
        database.session.add(reference)
        database.session.flush()
    return reference


def _series_choices(entity_type: str, company: str | None) -> list[tuple[str, str]]:
    """Construye las opciones de series activas para un doctype y compania."""
    if not company:
        return [("", "")]

    return [("", "")] + [
        (str(series.id), f"{series.name} ({series.prefix_template})")
        for series in get_active_naming_series(entity_type=entity_type, company=company)
    ]


def _validate_naming_series_default(
    *,
    company: str | None,
    naming_series_id: str,
    entity_type: str,
    error_prefix: str,
    entity_type_error: str,
) -> str:
    """Valida una serie predeterminada reutilizando el mismo patrón de negocio."""
    series = database.session.get(NamingSeries, naming_series_id)
    if not series or not series.is_active:
        raise IdentifierConfigurationError(
            _("%(error_prefix)s seleccionada no existe o está inactiva.") % {"error_prefix": error_prefix}
        )
    if series.entity_type != entity_type:
        raise IdentifierConfigurationError(entity_type_error)
    if series.company not in (None, company):
        raise IdentifierConfigurationError(
            _("%(error_prefix)s no pertenece a la compañía indicada.") % {"error_prefix": error_prefix}
        )
    return naming_series_id


def _validate_payment_series_default(
    *,
    company: str | None,
    naming_series_id: str,
) -> str:
    """Valida la serie interna predeterminada para pagos."""
    return _validate_naming_series_default(
        company=company,
        naming_series_id=naming_series_id,
        entity_type="payment_entry",
        error_prefix="La serie interna",
        entity_type_error="La serie interna debe ser para pagos.",
    )


def _validate_checkbook_default(
    *,
    company: str | None,
    external_counter_id: str,
) -> str:
    """Valida la chequera predeterminada para pagos."""
    counter = database.session.get(ExternalCounter, external_counter_id)
    if not counter or not counter.is_active:
        raise IdentifierConfigurationError(_("La chequera seleccionada no existe o está inactiva."))
    if counter.counter_type != "checkbook":
        raise IdentifierConfigurationError(_("El contador externo seleccionado debe ser una chequera."))
    if counter.company != company:
        raise IdentifierConfigurationError(_("La chequera no pertenece a la compañía indicada."))
    return external_counter_id


def _validate_bank_account_numbering_defaults(
    *,
    company: str | None,
    naming_series_id: str | None,
    external_counter_id: str | None,
) -> tuple[str | None, str | None]:
    """Valida la serie de pagos y chequera predeterminadas de una cuenta bancaria."""
    if naming_series_id:
        naming_series_id = _validate_payment_series_default(company=company, naming_series_id=naming_series_id)

    if external_counter_id:
        external_counter_id = _validate_checkbook_default(company=company, external_counter_id=external_counter_id)

    return naming_series_id, external_counter_id


def _validate_bank_account_bank_reference(*, bank_id: str | None, account_kind: str) -> None:
    """Valida el banco de una cuenta bancaria; la caja puede no tener banco."""
    if account_kind not in {"bank", "cash"}:
        raise IdentifierConfigurationError(_("El tipo de cuenta no es válido."))
    if not bank_id:
        if account_kind == "bank":
            raise IdentifierConfigurationError(_("Seleccione un banco activo."))
        return
    bank = database.session.get(Bank, bank_id)
    if not bank or not bank.is_active:
        if account_kind == "cash":
            raise IdentifierConfigurationError(_("Seleccione un banco activo o deje el campo vacío para una caja."))
        raise IdentifierConfigurationError(_("Seleccione un banco activo."))


def _validate_bank_account_currency_reference(currency: str | None) -> None:
    """Exige una moneda activa para la cuenta bancaria/caja."""
    if not currency:
        raise IdentifierConfigurationError(_("La moneda es obligatoria."))
    moneda = database.session.execute(database.select(Currency).filter_by(code=currency)).scalar_one_or_none()
    if not moneda or not moneda.active:
        raise IdentifierConfigurationError(_("La moneda seleccionada no está activa."))


def _validate_bank_account_gl_reference(
    *, company: str | None, currency: str | None, gl_account_id: str | None, account_kind: str
) -> None:
    """Valida la cuenta contable asociada y su tipo banco/caja."""
    if not gl_account_id:
        return
    account = database.session.execute(
        database.select(Accounts)
        .where(Accounts.id == gl_account_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    expected_type = "cash" if account_kind == "cash" else "bank"
    if (
        not account
        or account.entity != company
        or account.account_type != expected_type
        or not account.active
        or not account.enabled
        or account.group
    ):
        if account_kind == "cash":
            raise IdentifierConfigurationError(
                _("Seleccione una cuenta contable de tipo caja, activa y habilitada, para la compañía indicada.")
            )
        raise IdentifierConfigurationError(
            _("Seleccione una cuenta contable de tipo banco, activa y habilitada, para la compañía indicada.")
        )
    if not account.currency or account.currency != currency:
        raise IdentifierConfigurationError(
            _("La moneda de la cuenta bancaria debe coincidir con la moneda de su cuenta contable GL.")
        )


def _optional_text(value: str | None) -> str | None:
    """Normaliza un campo opcional: vacío o solo espacios equivale a ausente."""
    cleaned = (value or "").strip()
    return cleaned or None


def _validate_bank_account_references(
    *,
    company: str | None,
    bank_id: str | None,
    currency: str | None,
    gl_account_id: str | None,
    account_kind: str = "bank",
) -> None:
    """Verifica que las referencias de una cuenta bancaria/caja estén vigentes.

    Las choices del formulario solo ofrecen registros activos; esta guardia
    cubre además la desactivación concurrente entre el GET y el POST.
    """
    _validate_bank_account_bank_reference(bank_id=bank_id, account_kind=account_kind)
    _validate_bank_account_currency_reference(currency)
    _validate_bank_account_gl_reference(
        company=company,
        currency=currency,
        gl_account_id=gl_account_id,
        account_kind=account_kind,
    )


def _ensure_bank_account_counter_mapping(bank_account: BankAccount) -> None:
    """Vincula la serie compartida con la chequera usando la cuenta como contexto."""
    if not bank_account.default_naming_series_id or not bank_account.default_external_counter_id:
        return

    condition_json = json.dumps({"bank_account_id": bank_account.id}, sort_keys=True)
    existing = database.session.execute(
        database.select(SeriesExternalCounterMap).filter_by(
            naming_series_id=bank_account.default_naming_series_id,
            external_counter_id=bank_account.default_external_counter_id,
            condition_json=condition_json,
        )
    ).scalar_one_or_none()
    if existing:
        return

    database.session.add(
        SeriesExternalCounterMap(
            naming_series_id=bank_account.default_naming_series_id,
            external_counter_id=bank_account.default_external_counter_id,
            priority=0,
            condition_json=condition_json,
        )
    )


def _payment_numbering_defaults(bank_account_id: str | None) -> tuple[str | None, str | None]:
    """Devuelve serie y chequera predeterminadas de la cuenta bancaria."""
    if not bank_account_id:
        return None, None

    bank_account = database.session.get(BankAccount, bank_account_id)
    if not bank_account:
        return None, None

    return bank_account.default_naming_series_id, bank_account.default_external_counter_id


def _lookup_series_name(naming_series_id: str | None) -> str | None:
    """Retorna el nombre de una naming series."""
    if not naming_series_id:
        return None
    series = database.session.get(NamingSeries, naming_series_id)
    return series.name if series else None


def _lookup_counter_name(external_counter_id: str | None) -> str | None:
    """Retorna el nombre de un contador externo."""
    if not external_counter_id:
        return None
    counter = database.session.get(ExternalCounter, external_counter_id)
    return counter.name if counter else None


def _payment_type_to_entity_type(payment_type: str) -> str:
    """Retorna el entity_type de NamingSeries para un tipo de transaccion bancaria."""
    return PAYMENT_TYPE_TO_ENTITY_TYPE.get(payment_type, "payment_entry")


def _compatible_default_payment_series(naming_series_id: str | None, payment_type: str) -> str | None:
    """Ignora defaults con entity_type incompatible sin ocultar otras invalidaciones."""
    if not naming_series_id:
        return None
    series = database.session.get(NamingSeries, naming_series_id)
    if series is not None and series.entity_type != _payment_type_to_entity_type(payment_type):
        return None
    return naming_series_id


def _ensure_bank_account_numbering_config(bank_account: BankAccount) -> None:
    """Crea configuraciones predeterminadas de numeracion para cada tipo de transaccion.

    Usa los defaults legacy (default_naming_series_id, default_external_counter_id)
    como valores iniciales para todos los tipos de transaccion.
    """
    for payment_type in PAYMENT_TYPES:
        existing = database.session.execute(
            database.select(BankAccountNumberingConfig).filter_by(
                bank_account_id=bank_account.id,
                payment_type=payment_type,
            )
        ).scalar_one_or_none()
        if existing:
            continue
        naming_series_id = _compatible_default_payment_series(bank_account.default_naming_series_id, payment_type)
        use_external = payment_type in ("pay", "receive")
        config = BankAccountNumberingConfig(
            bank_account_id=bank_account.id,
            payment_type=payment_type,
            naming_series_id=naming_series_id,
            use_external_counter=use_external,
            external_counter_id=bank_account.default_external_counter_id if use_external else None,
        )
        database.session.add(config)


def petty_cash_accounts(company: str) -> list[PettyCashAccount]:
    """Lista las cajas chicas de una compania, la predeterminada primero."""
    return list(
        database.session.execute(
            database.select(PettyCashAccount)
            .filter_by(company=company)
            .order_by(PettyCashAccount.is_default.desc(), PettyCashAccount.name)
        ).scalars()
    )


def petty_cash_ledger_balance(petty_cash: PettyCashAccount, as_of_date: date | None = None) -> Decimal:
    """Devuelve el saldo contable de una caja chica derivado del GL a una fecha.

    El saldo no se almacena; se calcula como ``SUM(debit - credit)`` sobre la
    cuenta contable asociada (patrón de partida doble), sobre el libro activo
    protagonista de lectura: el poste contable publica una fila ``GLEntry`` por
    cada libro activo, de modo que no filtrar por libro consolidaría el saldo
    multiplicado por la cantidad de libros. Cuando se indica una fecha de
    corte, excluye movimientos posteriores para conservar la consistencia
    histórica de conciliaciones y reportes.
    """
    if not petty_cash.account_id:
        return Decimal("0")
    cancelled_source = aliased(GLEntry)
    same_period_cancellation = database.exists(
        database.select(cancelled_source.id).where(
            cancelled_source.id == GLEntry.reversal_of,
            cancelled_source.is_cancelled.is_(True),
        )
    )
    query = database.select(database.func.coalesce(database.func.sum(GLEntry.debit - GLEntry.credit), 0)).where(
        GLEntry.account_id == petty_cash.account_id,
        GLEntry.company == petty_cash.company,
        GLEntry.is_cancelled.is_(False),
        database.or_(GLEntry.is_reversal.is_(False), ~same_period_cancellation),
    )
    ledger_id = primary_ledger_id(str(petty_cash.company))
    if ledger_id:
        query = query.where(GLEntry.ledger_id == ledger_id)
    if as_of_date is not None:
        query = query.filter(GLEntry.posting_date <= as_of_date)
    result = database.session.execute(query).scalar()
    return Decimal(str(result or 0))


def petty_cash_open_vouchers_total(petty_cash: PettyCashAccount, as_of_date=None) -> Decimal:
    """Calcula el efectivo comprometido en vales entregados al corte indicado.

    El estado actual del vale no basta para reconstruir un corte histórico:
    un vale puede estar liquidado o cancelado hoy y haber seguido abierto en
    la fecha consultada. Se usan la fecha efectiva de entrega
    (``delivered_on``), la fecha del gasto que lo liquida y la marca de
    cancelación auditada. Las filas heredadas sin ``delivered_on`` conservan
    ``posting_date`` como evidencia de entrega.
    """
    query = database.select(database.func.coalesce(database.func.sum(PettyCashVoucher.amount), 0)).where(
        PettyCashVoucher.petty_cash_id == petty_cash.id
    )
    if as_of_date is not None:
        # Frontera UTC explícita del corte de reporte; la fecha civil de
        # posteo no se convierte (#2599).
        cutoff_start = datetime.combine(as_of_date + timedelta(days=1), time.min, tzinfo=timezone.utc)
        settled_expense_after_cutoff = database.exists(
            database.select(PettyCashExpense.id).where(
                PettyCashExpense.id == PettyCashVoucher.expense_id,
                PettyCashExpense.voucher_id == PettyCashVoucher.id,
                PettyCashExpense.posting_date > as_of_date,
            )
        )
        delivered_at_or_before_cutoff = (
            database.func.coalesce(PettyCashVoucher.delivered_on, PettyCashVoucher.posting_date) <= as_of_date
        )
        query = query.where(
            delivered_at_or_before_cutoff,
            database.or_(
                PettyCashVoucher.voucher_status == "entregado",
                database.and_(PettyCashVoucher.voucher_status == "liquidado", settled_expense_after_cutoff),
                database.and_(
                    PettyCashVoucher.voucher_status == "cancelado",
                    PettyCashVoucher.delivered_on.is_not(None),
                    PettyCashVoucher.delivered_on <= as_of_date,
                    PettyCashVoucher.cancelled_at.is_not(None),
                    PettyCashVoucher.cancelled_at >= cutoff_start,
                ),
            ),
        )
    else:
        query = query.where(PettyCashVoucher.voucher_status == "entregado")
    result = database.session.execute(query).scalar()
    return Decimal(str(result or 0))


def _petty_cash_expense_reserved(as_of_date=None):
    """Condición SQL: una reposición activa reserva el gasto al corte.

    La asociación append-only no tiene fecha propia; su efecto se reconoce en
    la fecha de la reposición. Las solicitudes anuladas conservan la relación
    histórica, pero liberan el gasto; un corte anterior a la solicitud lo
    mantiene pendiente (#1987, #1232).
    """
    link_exists = (
        database.select(PettyCashReplenishmentExpense.id)
        .join(
            PettyCashReplenishment,
            PettyCashReplenishment.id == PettyCashReplenishmentExpense.petty_cash_replenishment_id,
        )
        .where(
            PettyCashReplenishmentExpense.petty_cash_expense_id == PettyCashExpense.id,
            PettyCashReplenishment.status != "cancelado",
        )
    )
    legacy_query = database.select(PettyCashReplenishment.id).where(
        PettyCashReplenishment.id == PettyCashExpense.replenishment_id,
        PettyCashReplenishment.status != "cancelado",
    )
    if as_of_date is not None:
        cutoff = database.func.coalesce(PettyCashReplenishment.posting_date, PettyCashReplenishment.request_date) <= as_of_date
        link_exists = link_exists.where(cutoff)
        legacy_query = legacy_query.where(cutoff)
    return database.or_(link_exists.exists(), legacy_query.exists())


def petty_cash_pending_replenishment_total(petty_cash: PettyCashAccount, as_of_date=None) -> Decimal:
    """Calcula los gastos posteados aun no incluidos en una reposicion."""
    query = database.select(
        database.func.coalesce(
            database.func.sum(database.func.coalesce(PettyCashExpense.net_cash_amount, PettyCashExpense.amount)), 0
        )
    ).filter(
        PettyCashExpense.petty_cash_id == petty_cash.id,
        PettyCashExpense.docstatus == 1,
        ~_petty_cash_expense_reserved(as_of_date),
    )
    if as_of_date is not None:
        query = query.filter(PettyCashExpense.posting_date <= as_of_date)
    result = database.session.execute(query).scalar()
    return Decimal(str(result or 0))


def _validate_petty_cash_account(company: str, account_id: str | None) -> Accounts | None:
    """Valida que la cuenta contable exista, pertenezca a la compania y sea de tipo petty_cash."""
    if not account_id:
        raise ValueError(_("La caja chica requiere una cuenta contable asignada."))
    account = database.session.get(Accounts, account_id)
    if not account or account.entity != company:
        raise ValueError(_("La cuenta contable seleccionada no existe para la compañía."))
    if account.group or account.active is False or account.enabled is False:
        raise ValueError(_("La cuenta contable seleccionada no está activa o es una cuenta agrupadora."))
    if (account.account_type or "").strip() != "petty_cash":
        raise ValueError(_("La cuenta contable debe ser de tipo Caja Chica (petty_cash)."))
    return account


def _company_currency(company: str) -> str:
    """Obtiene la moneda funcional de una compania y valida su existencia."""
    entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
    if not entity or not entity.currency:
        raise ValueError(_("La compañía seleccionada no tiene moneda funcional configurada."))
    currency = database.session.execute(database.select(Currency).filter_by(code=entity.currency)).scalar_one_or_none()
    if not currency or currency.active is False:
        raise ValueError(_("La moneda funcional de la compañía no esta activa."))
    return str(entity.currency)


def petty_cash_fund_currency(fund: PettyCashAccount) -> str:
    """Devuelve la moneda efectiva con la que se registra el fondo.

    Es la misma resolución que usa ``create_petty_cash_reconciliation``: la
    moneda explícita del fondo o, en su defecto, la funcional de la compañía
    (#2341).
    """
    return str(fund.currency or _company_currency(fund.company))


def _validate_petty_cash_currency(company: str, currency: str | None, account: Accounts) -> str:
    """Valida y normaliza la moneda de una caja chica."""
    selected = currency or account.currency or _company_currency(company)
    currency_record = database.session.execute(database.select(Currency).filter_by(code=selected)).scalar_one_or_none()
    if not currency_record or currency_record.active is False:
        raise ValueError(_("La moneda seleccionada no existe o no esta activa."))
    if account.currency and account.currency != selected:
        raise ValueError(_("La moneda de la caja chica debe coincidir con la moneda de su cuenta contable."))
    return str(selected)


def _validate_petty_cash_custodian(custodian_id: str | None) -> None:
    """Valida que el responsable exista y tenga acceso al modulo de bancos."""
    if not custodian_id:
        return
    custodian = database.session.get(User, custodian_id)
    if not custodian:
        raise ValueError(_("El responsable seleccionado no existe."))
    permisos_usuario = Permisos(usuario=custodian.id, modulo=obtener_id_modulo_por_nombre("cash"))
    if not (permisos_usuario.autorizado or permisos_usuario.administrador):
        raise ValueError(_("El responsable debe tener acceso al módulo de Caja y Bancos."))


def create_petty_cash_account(
    *,
    company: str,
    account_id: str,
    name: str,
    currency: str | None,
    custodian_id: str | None,
    float_amount: Decimal = Decimal("0"),
    overdraft_limit: Decimal = Decimal("0"),
    is_default: bool = False,
    is_active: bool = True,
    notes: str | None = None,
    _commit: bool = True,
) -> PettyCashAccount:
    """Crea una caja chica validando cuenta contable y responsable."""
    if not name.strip():
        raise ValueError(_("El nombre de la caja chica es obligatorio."))
    if float_amount is None or float_amount < 0:
        raise ValueError(_("El fondo autorizado debe ser un importe no negativo."))
    if overdraft_limit is None or overdraft_limit < 0:
        raise ValueError(_("El límite de sobregiro debe ser un importe no negativo."))
    account = _validate_petty_cash_account(company, account_id)
    assert account is not None
    currency = _validate_petty_cash_currency(company, currency, account)
    _validate_petty_cash_custodian(custodian_id)

    existing = database.session.execute(
        database.select(PettyCashAccount).filter_by(company=company, name=name.strip())
    ).scalar_one_or_none()
    if existing:
        raise ValueError(_(YA_EXISTE_UNA_CAJA_CHICA_CON_ESE_NOMBRE_EN_LA_CO))

    if is_default:
        _clear_default_petty_cash(company)

    registro = PettyCashAccount(
        company=company,
        account_id=account_id,
        name=name.strip(),
        currency=currency,
        custodian_id=custodian_id,
        float_amount=float_amount,
        overdraft_limit=overdraft_limit,
        is_default=is_default,
        is_active=is_active,
        notes=notes,
    )
    database.session.add(registro)
    if _commit:
        database.session.commit()
    else:
        database.session.flush()
    return registro


def _petty_cash_name_exists(company: str, name: str, exclude_id: str) -> bool:
    """Indica si otra caja de la compañía ya usa el nombre indicado."""
    existing = database.session.execute(
        database.select(PettyCashAccount.id).filter(
            PettyCashAccount.company == company,
            PettyCashAccount.name == name,
            PettyCashAccount.id != exclude_id,
        )
    ).scalar_one_or_none()
    return existing is not None


def _is_petty_cash_name_conflict(error: IntegrityError) -> bool:
    """Reconoce solo la unicidad de nombre sin ocultar otros errores."""
    original = getattr(error, "orig", error)
    diagnostic = getattr(original, "diag", None)
    constraint_name = getattr(diagnostic, "constraint_name", None)
    if constraint_name is not None:
        return constraint_name == "uq_petty_cash_account"
    message = str(original).lower()
    return (
        "unique constraint failed: petty_cash_account.company, petty_cash_account.name" in message
        or 'duplicate key value violates unique constraint "uq_petty_cash_account"' in message
        or "for key 'uq_petty_cash_account'" in message
        or "for key 'petty_cash_account.uq_petty_cash_account'" in message
    )


def _validate_petty_cash_name(petty_cash: PettyCashAccount, name: str | None) -> str | None:
    """Valida el nombre editable y lo devuelve normalizado sin mutar el fondo."""
    if name is None:
        return None
    normalized_name = name.strip()
    if not normalized_name:
        raise ValueError(_("El nombre de la caja chica es obligatorio."))
    if _petty_cash_name_exists(petty_cash.company, normalized_name, petty_cash.id):
        raise ValueError(_(YA_EXISTE_UNA_CAJA_CHICA_CON_ESE_NOMBRE_EN_LA_CO))
    return normalized_name


def _petty_cash_has_ledger_history(petty_cash: PettyCashAccount) -> bool:
    """Indica si el fondo ya tiene movimientos que dependen de su cuenta GL."""
    if petty_cash_ledger_balance(petty_cash) != 0:
        return True
    for model in (PettyCashExpense, PettyCashVoucher, PettyCashReplenishment):
        exists = database.session.execute(
            database.select(model.id).where(model.petty_cash_id == petty_cash.id).limit(1)
        ).scalar_one_or_none()
        if exists is not None:
            return True
    return False


def _ensure_petty_cash_account_change_is_safe(petty_cash: PettyCashAccount, account_id: str | None) -> None:
    """Impide mover un fondo con historial a otra cuenta contable."""
    if not account_id or account_id == petty_cash.account_id:
        return
    if _petty_cash_has_ledger_history(petty_cash):
        raise ValueError(
            _("No se puede cambiar la cuenta de una caja chica con movimientos registrados; cree un nuevo fondo.")
        )


def _validate_petty_cash_edit_amounts(float_amount: Decimal | None, overdraft_limit: Decimal | None) -> None:
    """Reject negative authorized float or overdraft values."""
    if float_amount is not None and float_amount < 0:
        raise ValueError(_("El fondo autorizado debe ser un importe no negativo."))
    if overdraft_limit is not None and overdraft_limit < 0:
        raise ValueError(_("El límite de sobregiro debe ser un importe no negativo."))


def _require_petty_cash_handover_count(petty_cash: PettyCashAccount) -> None:
    """Exige un arqueo conciliado del día para entregar la caja a otro custodio."""
    reconciliation = database.session.execute(
        database.select(PettyCashReconciliation.id).where(
            PettyCashReconciliation.company == petty_cash.company,
            PettyCashReconciliation.petty_cash_id == petty_cash.id,
            PettyCashReconciliation.reconciliation_date == date.today(),
            PettyCashReconciliation.status == "conciliado",
            PettyCashReconciliation.docstatus == 1,
        )
    ).scalar_one_or_none()
    if reconciliation is None:
        raise ValueError(
            _("El cambio de custodio requiere una conciliación aprobada de la caja chica para la fecha de entrega.")
        )


def _resolve_petty_cash_edit_account(petty_cash: PettyCashAccount, account_id: str | None) -> Accounts | None:
    """Resuelve y valida la cuenta contable editada de la caja chica."""
    if account_id:
        return _validate_petty_cash_account(petty_cash.company, account_id)
    return database.session.get(Accounts, petty_cash.account_id)


def _validate_petty_cash_edit_currency(
    petty_cash: PettyCashAccount, account: Accounts | None, currency: str | None
) -> str | None:
    """Valida la moneda resultante de la edición."""
    if account is None:
        if currency is not None:
            raise ValueError(_("La caja chica no tiene una cuenta contable valida."))
        return None
    return _validate_petty_cash_currency(
        petty_cash.company,
        currency or petty_cash.currency,
        account,
    )


def _validate_petty_cash_custodian_change(petty_cash: PettyCashAccount, custodian_id: str | None) -> str | None:
    """Valida un cambio de custodio y devuelve el custodio anterior."""
    previous_custodian = petty_cash.custodian_id
    if custodian_id is not None and custodian_id != previous_custodian:
        _validate_petty_cash_custodian(custodian_id)
        _require_petty_cash_handover_count(petty_cash)
    return previous_custodian


def _apply_petty_cash_edit_fields(
    petty_cash: PettyCashAccount,
    *,
    normalized_name: str | None,
    account_id: str | None,
    float_amount: Decimal | None,
    overdraft_limit: Decimal | None,
    currency: str | None,
    validated_currency: str | None,
    custodian_id: str | None,
    notes: str | None,
    actor_id: str | None,
) -> None:
    """Aplica los campos validados al fondo."""
    if normalized_name is not None:
        petty_cash.name = normalized_name
    if account_id:
        petty_cash.account_id = account_id
    if float_amount is not None:
        petty_cash.float_amount = float_amount
    if overdraft_limit is not None:
        petty_cash.overdraft_limit = overdraft_limit
    if currency is not None:
        assert validated_currency is not None
        petty_cash.currency = validated_currency
    if custodian_id is not None:
        petty_cash.custodian_id = custodian_id or None
    if notes is not None:
        petty_cash.notes = notes
    if actor_id:
        petty_cash.modified_by = actor_id


def _audit_petty_cash_custodian_change(petty_cash: PettyCashAccount, previous_custodian: str | None) -> None:
    """Registra el cambio de custodio con el arqueo aprobado."""
    if petty_cash.custodian_id == previous_custodian:
        return
    from cacao_accounting.audit_trail_service import log_update

    log_update(
        petty_cash,
        before={"custodian_id": previous_custodian},
        after={"custodian_id": petty_cash.custodian_id},
        comment=_("Cambio de custodio con arqueo aprobado."),
    )


def _flush_petty_cash_edit(petty_cash: PettyCashAccount, *, _commit: bool) -> None:
    """Persistir el fondo y traducir el conflicto de nombre."""
    try:
        database.session.flush()
        if _commit:
            database.session.commit()
    except IntegrityError as exc:
        if _commit:
            database.session.rollback()
        if _is_petty_cash_name_conflict(exc):
            raise ValueError(_(YA_EXISTE_UNA_CAJA_CHICA_CON_ESE_NOMBRE_EN_LA_CO)) from exc
        raise


def update_petty_cash_account(
    petty_cash: PettyCashAccount,
    *,
    name: str | None = None,
    account_id: str | None = None,
    currency: str | None = None,
    custodian_id: str | None = None,
    float_amount: Decimal | None = None,
    overdraft_limit: Decimal | None = None,
    notes: str | None = None,
    actor_id: str | None = None,
    _commit: bool = True,
) -> PettyCashAccount:
    """Actualiza los campos editables de una caja chica."""
    _ensure_petty_cash_account_change_is_safe(petty_cash, account_id)
    account = _resolve_petty_cash_edit_account(petty_cash, account_id)
    normalized_name = _validate_petty_cash_name(petty_cash, name)
    _validate_petty_cash_edit_amounts(float_amount, overdraft_limit)
    validated_currency = _validate_petty_cash_edit_currency(petty_cash, account, currency)
    previous_custodian = _validate_petty_cash_custodian_change(petty_cash, custodian_id)
    _apply_petty_cash_edit_fields(
        petty_cash,
        normalized_name=normalized_name,
        account_id=account_id,
        float_amount=float_amount,
        overdraft_limit=overdraft_limit,
        currency=currency,
        validated_currency=validated_currency,
        custodian_id=custodian_id,
        notes=notes,
        actor_id=actor_id,
    )
    _audit_petty_cash_custodian_change(petty_cash, previous_custodian)
    _flush_petty_cash_edit(petty_cash, _commit=_commit)
    return petty_cash


def set_petty_cash_default(petty_cash: PettyCashAccount, *, _commit: bool = True) -> None:
    """Marca una caja chica como predeterminada (unica por compania)."""
    lock_default_scope("petty_cash_account", petty_cash.company)
    _clear_default_petty_cash(petty_cash.company)
    petty_cash.is_default = True
    if _commit:
        database.session.commit()
    else:
        database.session.flush()


def _clear_default_petty_cash(company: str) -> None:
    """Quita la marca de predeterminada a las demas cajas de la compania."""
    lock_default_scope("petty_cash_account", company)
    defaults = database.session.execute(
        database.select(PettyCashAccount)
        .filter_by(company=company, is_default=True)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars()
    for registro in defaults:
        registro.is_default = False
    database.session.flush()


def toggle_petty_cash_active(petty_cash: PettyCashAccount, *, _commit: bool = True) -> None:
    """Alterna el estado activo/inactivo sin borrar vales ni su historial."""
    petty_cash.is_active = not petty_cash.is_active
    if _commit:
        database.session.commit()
    else:
        database.session.flush()


def create_default_petty_cash(company: str, custodian_id: str | None = None) -> PettyCashAccount | None:
    """Crea la caja chica predeterminada durante el setup inicial.

    La asocia a la primera cuenta contable de tipo ``petty_cash`` del catalogo
    de la compania y la asigna a un responsable (por defecto el usuario
    administrador). Es idempotente: si la compania ya tiene una caja chica
    predeterminada, no crea otra.
    """
    lock_default_scope("petty_cash_account", company)
    existing = database.session.execute(
        database.select(PettyCashAccount)
        .filter_by(company=company, is_default=True)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if existing:
        return existing

    primera_cuenta = (
        database.session.execute(
            database.select(Accounts)
            .filter_by(entity=company, account_type="petty_cash", group=False, active=True, enabled=True)
            .order_by(Accounts.code)
        )
        .scalars()
        .first()
    )
    if not primera_cuenta:
        return None

    if custodian_id is None:
        custodian_id = _resolve_default_petty_cash_custodian()

    registro = PettyCashAccount(
        company=company,
        account_id=str(primera_cuenta.id),
        name=primera_cuenta.name,
        currency=_validate_petty_cash_currency(company, primera_cuenta.currency, primera_cuenta),
        custodian_id=custodian_id,
        float_amount=Decimal("0"),
        is_default=True,
        is_active=True,
    )
    database.session.add(registro)
    database.session.commit()
    return registro


def _resolve_default_petty_cash_custodian() -> str | None:
    """Resuelve el responsable por defecto: el usuario en sesion, o el primer admin."""
    try:
        if current_user and current_user.is_authenticated:
            return str(current_user.id)
    except Exception:  # pragma: no cover - fuera de contexto de request
        pass
    administrador = (
        database.session.execute(database.select(User).filter_by(classification="admin", active=True).order_by(User.created))
        .scalars()
        .first()
    )
    return str(administrador.id) if administrador else None


# --------------------------------------------------------------------------------------------- #
# Vale de Caja Chica (Petty Cash Voucher)
# --------------------------------------------------------------------------------------------- #
def petty_cash_vouchers(company: str) -> list[PettyCashVoucher]:
    """Lista los vales de caja chica de una compania."""
    return list(
        database.session.execute(
            database.select(PettyCashVoucher).filter_by(company=company).order_by(PettyCashVoucher.posting_date.desc())
        ).scalars()
    )


def petty_cash_vouchers_for_fund(petty_cash_id: str) -> list[PettyCashVoucher]:
    """Lista los vales abiertos (entregados, no liquidados) de un fondo."""
    return list(
        database.session.execute(
            database.select(PettyCashVoucher)
            .filter_by(petty_cash_id=petty_cash_id, voucher_status="entregado")
            .order_by(PettyCashVoucher.posting_date)
        ).scalars()
    )


def _validate_petty_cash_fund(
    petty_cash_id: str, company: str | None = None, *, allow_inactive: bool = False
) -> PettyCashAccount:
    """Valida el fondo y permite inactividad solo en un flujo existente autorizado."""
    fund = database.session.get(PettyCashAccount, petty_cash_id)
    if not fund:
        raise ValueError(_("La caja chica seleccionada no existe."))
    if company and fund.company != company:
        raise ValueError(_("La caja chica seleccionada no pertenece a la compañía indicada."))
    if not fund.is_active and not allow_inactive:
        raise ValueError(_("La caja chica seleccionada no esta activa."))
    return fund


def _validate_petty_cash_dimensions(
    company: str,
    cost_center_code: str | None,
    unit_code: str | None,
    project_code: str | None,
) -> None:
    """Exige que las dimensiones analíticas pertenezcan a la compañía."""
    checks = (
        (CostCenter, cost_center_code, _("centro de costo")),
        (Unit, unit_code, _("unidad de negocio")),
        (Project, project_code, _("proyecto")),
    )
    for model, code, label in checks:
        if not code:
            continue
        exists = database.session.execute(database.select(model.id).filter_by(code=code, entity=company)).scalar_one_or_none()
        if exists is None:
            raise ValueError(_("La dimensión %(label)s no pertenece a la compañía del documento.") % {"label": label})


def create_petty_cash_voucher(
    *,
    company: str,
    petty_cash_id: str,
    posted_date,
    delivered_to: str | None,
    concept: str,
    amount: Decimal,
    cost_center_code: str | None = None,
    unit_code: str | None = None,
    project_code: str | None = None,
    comments: str | None = None,
    naming_series_id: str | None = None,
) -> PettyCashVoucher:
    """Crea un vale de caja chica en estado borrador (no postea al GL)."""
    fund = _validate_petty_cash_fund(petty_cash_id, company)
    if not concept.strip():
        raise ValueError(_("El concepto del vale es obligatorio."))
    if amount is None or amount <= 0:
        raise ValueError(_("El importe del vale debe ser mayor a cero."))
    _validate_petty_cash_dimensions(company, cost_center_code, unit_code, project_code)
    # #1992: honrar la serie elegida por el usuario; rechazarla si no es una
    # serie activa de vales de la compañía, sin consumir el contador default.
    if naming_series_id:
        _validate_naming_series_default(
            company=company,
            naming_series_id=naming_series_id,
            entity_type="petty_cash_voucher",
            error_prefix="La serie del vale",
            entity_type_error="La serie seleccionada debe ser para vales de caja chica.",
        )

    voucher = PettyCashVoucher(
        company=company,
        petty_cash_id=petty_cash_id,
        posting_date=posted_date,
        delivered_to=delivered_to or None,
        concept=concept.strip(),
        amount=amount,
        cost_center_code=cost_center_code or None,
        unit_code=unit_code or None,
        project_code=project_code or None,
        comments=comments or None,
        voucher_status="borrador",
        docstatus=0,
        transaction_currency=fund.currency or _company_currency(company),
        naming_series_id=naming_series_id,
    )
    database.session.add(voucher)
    database.session.flush()
    try:
        assign_document_identifier(
            document=voucher,
            entity_type="petty_cash_voucher",
            posting_date_raw=posted_date,
            naming_series_id=naming_series_id,
        )
    except IdentifierConfigurationError:  # pragma: no cover - numeracion opcional
        pass
    voucher.voucher_no = voucher.document_no or None
    database.session.commit()
    return voucher


def update_petty_cash_voucher(
    voucher: PettyCashVoucher,
    *,
    company: str,
    petty_cash_id: str,
    posted_date,
    delivered_to: str | None,
    concept: str,
    amount: Decimal,
    cost_center_code: str | None = None,
    unit_code: str | None = None,
    project_code: str | None = None,
    comments: str | None = None,
) -> PettyCashVoucher:
    """Actualiza un vale en borrador sin cambiar compañía ni numeración."""
    if (voucher.voucher_status or "borrador") != "borrador":
        raise ValueError(_("Solo se pueden editar vales en estado borrador."))
    if company != voucher.company:
        raise ValueError(_("No se puede cambiar la compañía del vale."))
    fund = _validate_petty_cash_fund(petty_cash_id, company)
    if not concept.strip():
        raise ValueError(_("El concepto del vale es obligatorio."))
    if amount is None or amount <= 0:
        raise ValueError(_("El importe del vale debe ser mayor a cero."))
    _validate_petty_cash_dimensions(company, cost_center_code, unit_code, project_code)
    voucher.petty_cash_id = petty_cash_id
    voucher.posting_date = posted_date
    voucher.delivered_to = delivered_to or None
    voucher.concept = concept.strip()
    voucher.amount = amount
    voucher.cost_center_code = cost_center_code or None
    voucher.unit_code = unit_code or None
    voucher.project_code = project_code or None
    voucher.comments = comments or None
    voucher.transaction_currency = fund.currency or _company_currency(company)
    database.session.commit()
    return voucher


_PETTY_CASH_VOUCHER_STATUS_FLOW = {
    "borrador": {"entregado", "cancelado"},
    "entregado": {"liquidado", "cancelado"},
    "liquidado": set(),
    "cancelado": set(),
}


def _validate_voucher_delivery_fund(voucher: PettyCashVoucher) -> None:
    """Revalida el fondo al entregar y revierte el bloqueo si quedó inactivo."""
    try:
        _validate_petty_cash_fund(voucher.petty_cash_id, voucher.company)
    except ValueError:
        database.session.rollback()
        raise


def set_petty_cash_voucher_status(voucher: PettyCashVoucher, new_status: str) -> PettyCashVoucher:
    """Transiciona el estado de un vale (borrador -> entregado -> liquidado | cancelado)."""
    new_status = (new_status or "").strip().lower()
    try:
        _begin_sqlite_write_transaction()
        voucher = cast(PettyCashVoucher, _lock_row_for_transition(PettyCashVoucher, voucher.id))
    except Exception:
        database.session.rollback()
        raise
    current = voucher.voucher_status or "borrador"
    allowed = _PETTY_CASH_VOUCHER_STATUS_FLOW.get(current, set())
    if new_status not in allowed:
        database.session.rollback()
        raise ValueError(
            _("Transición de estado no válida: %(current)s -> %(new_status)s") % {"current": current, "new_status": new_status}
        )
    if new_status == "entregado":
        _validate_voucher_delivery_fund(voucher)
    if new_status == "liquidado":
        expense = database.session.get(PettyCashExpense, voucher.expense_id) if voucher.expense_id else None
        if expense is None or expense.voucher_id != voucher.id or expense.docstatus != 1 or not expense.journal_id:
            database.session.rollback()
            raise ValueError(_("Un vale solo puede liquidarse mediante un gasto contabilizado."))
        journal = database.session.get(ComprobanteContable, expense.journal_id)
        has_active_gl = database.session.execute(
            database.select(GLEntry.id)
            .where(
                GLEntry.voucher_type == "journal_entry",
                GLEntry.voucher_id == expense.journal_id,
                GLEntry.is_cancelled.is_(False),
            )
            .limit(1)
        ).scalar_one_or_none()
        if journal is None or journal.status != "submitted" or not has_active_gl:
            database.session.rollback()
            raise ValueError(_("Un vale solo puede liquidarse mediante un gasto con asiento GL activo."))
    if new_status == "cancelado" and voucher.expense_id:
        expense = database.session.get(PettyCashExpense, voucher.expense_id)
        if expense and expense.docstatus == 1:
            database.session.rollback()
            raise ValueError(_("No se puede cancelar un vale con un gasto contabilizado activo."))
    _persist_petty_cash_voucher_transition(voucher, new_status, current)
    return voucher


def _persist_petty_cash_voucher_transition(voucher: PettyCashVoucher, new_status: str, current: str) -> None:
    """Persist a voucher transition under its narrow ICFR scope."""
    try:
        if new_status == "cancelado":
            from cacao_accounting.internal_control_service import petty_cash_voucher_cancellation

            with petty_cash_voucher_cancellation(voucher):
                voucher.voucher_status = new_status
                _apply_voucher_status_effects(voucher, new_status, current)
                database.session.commit()
            return
        voucher.voucher_status = new_status
        _apply_voucher_status_effects(voucher, new_status, current)
        database.session.commit()
    except Exception:
        database.session.rollback()
        raise


def _apply_voucher_status_effects(voucher: PettyCashVoucher, new_status: str, previous_status: str) -> None:
    """Registra el estado documental y la evidencia auditable de la transición.

    La fecha efectiva de entrega permite reconstruir el saldo histórico
    (#1830). Si el vale vuelve a entregado tras anular su gasto, conserva la
    entrega original.
    """
    if new_status == "cancelado":
        if previous_status == "entregado":
            voucher.delivered_on = voucher.delivered_on or voucher.posting_date
        voucher.docstatus = 2
        voucher.cancelled_at = utcnow()
    elif new_status == "entregado":
        voucher.docstatus = 1
        voucher.delivered_on = voucher.delivered_on or date.today()


# --------------------------------------------------------------------------------------------- #
# Gasto de Caja Chica (Petty Cash Expense)
# --------------------------------------------------------------------------------------------- #
def petty_cash_expenses(company: str) -> list[PettyCashExpense]:
    """Lista los gastos de caja chica de una compania."""
    return list(
        database.session.execute(
            database.select(PettyCashExpense).filter_by(company=company).order_by(PettyCashExpense.posting_date.desc())
        ).scalars()
    )


def _petty_cash_gl_account_code(petty_cash: PettyCashAccount) -> str:
    """Devuelve el codigo de la cuenta contable asociada al fondo de caja chica."""
    if not petty_cash.account_id:
        raise ValueError(_("La caja chica no tiene una cuenta contable asignada."))
    account = database.session.get(Accounts, petty_cash.account_id)
    if not account:
        raise ValueError(_("La cuenta contable de la caja chica no existe."))
    return account.code


def _validate_petty_cash_expense_account(company: str, code: str) -> Accounts:
    """Valida la cuenta que recibira el cargo del gasto de caja chica."""
    account = database.session.execute(database.select(Accounts).filter_by(entity=company, code=code)).scalar_one_or_none()
    if not account or account.group or account.active is False or account.enabled is False:
        raise ValueError(_("La cuenta de gasto seleccionada no es valida."))
    if account.account_type in {"bank", "cash", "petty_cash", "receivable", "payable"}:
        raise ValueError(_("La cuenta seleccionada no puede recibir un gasto de caja chica."))
    return account


def _active_book(company: str):
    """Devuelve el libro contable primario/activo de la compania."""
    from cacao_accounting.database import Book

    book = (
        database.session.execute(
            database.select(Book).filter_by(entity=company, status="activo").order_by(Book.is_primary.desc(), Book.code)
        )
        .scalars()
        .first()
    )
    return book


@dataclass(frozen=True)
class PettyCashExpenseLine:
    """Línea contable de una rendición de vale de caja chica."""

    expense_account_code: str
    amount: Decimal
    cost_center_code: str
    remarks: str | None = None


@dataclass(frozen=True)
class PettyCashExpenseTaxLineInput:
    """Línea fiscal capturada en un gasto de caja chica."""

    concept: str
    base_amount: Decimal
    rate: Decimal
    account_id: str
    is_included: bool = False
    is_exempt: bool = False
    tax_rule_id: str | None = None


def _petty_cash_expense_journal_lines(
    *,
    company: str,
    petty_cash: PettyCashAccount,
    expense_account_code: str,
    concept: str,
    amount: Decimal,
    cost_center_code: str,
    expense_lines: Sequence[PettyCashExpenseLine] | None,
    transaction_currency: str | None = None,
    exchange_rate: Decimal = Decimal("1"),
    fund_amount: Decimal | None = None,
) -> list[dict[str, Any]]:
    """Construye las líneas del asiento de gasto o de una rendición consolidada."""
    petty_cash_account_code = _petty_cash_gl_account_code(petty_cash)
    if not expense_lines:
        _validate_petty_cash_expense_account(company, expense_account_code)
        return [
            {
                "order": 1,
                "account": expense_account_code,
                "cost_center": cost_center_code,
                "debit": str(amount),
                "credit": "",
                "currency": transaction_currency or petty_cash.currency,
                "exchange_rate": str(exchange_rate),
                "remarks": concept,
            },
            {
                "order": 2,
                "account": petty_cash_account_code,
                "debit": "",
                "credit": str(fund_amount if fund_amount is not None else amount),
                "currency": petty_cash.currency,
                "exchange_rate": "1",
                "remarks": "Caja chica",
            },
        ]
    total = sum((line.amount for line in expense_lines), Decimal("0"))
    if total != amount:
        raise ValueError(_("El total de la rendición debe coincidir con el importe del gasto."))
    lines: list[dict[str, Any]] = []
    for order, expense_line in enumerate(expense_lines, start=1):
        if expense_line.amount <= 0:
            raise ValueError(_("Cada línea de la rendición debe tener un importe mayor que cero."))
        _validate_petty_cash_expense_account(company, expense_line.expense_account_code)
        lines.append(
            {
                "order": order,
                "account": expense_line.expense_account_code,
                "cost_center": expense_line.cost_center_code,
                "debit": str(expense_line.amount),
                "credit": "",
                "remarks": expense_line.remarks or concept,
            }
        )
    lines.append(
        {
            "order": len(lines) + 1,
            "account": petty_cash_account_code,
            "debit": "",
            "credit": str(total),
            "remarks": "Caja chica",
        }
    )
    return lines


def post_petty_cash_expense_journal(
    *,
    company: str,
    petty_cash: PettyCashAccount,
    expense_account_code: str,
    concept: str,
    amount: Decimal,
    cost_center_code: str,
    posted_date,
    actor_id: str | None = None,
    reference: str | None = None,
    commit: bool = True,
    expense_lines: Sequence[PettyCashExpenseLine] | None = None,
    withholding_account_id: str | None = None,
    withholding_amount: Decimal = Decimal("0"),
    net_cash_amount: Decimal | None = None,
    transaction_currency: str | None = None,
    exchange_rate: Decimal = Decimal("1"),
    fund_amount: Decimal | None = None,
    tax_lines: Sequence[PettyCashExpenseTaxLineInput] | None = None,
) -> "ComprobanteContable":
    """Genera y postea el asiento, permitiendo integrarlo en una transacción mayor.

    ``expense_lines`` permite que una rendición consolide varias líneas de gasto
    en un solo comprobante; sin ellas se conserva el asiento simple histórico.
    """
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, create_journal_draft, submit_journal

    if not _active_book(company):
        raise ValueError(_("La compañía no tiene un libro contable activo para postear el gasto."))

    if tax_lines:
        journal_lines = _petty_cash_tax_journal_lines(
            company, petty_cash, amount, expense_account_code, cost_center_code, tax_lines
        )
        journal_lines.append(
            {
                "order": len(journal_lines) + 1,
                "account": _petty_cash_gl_account_code(petty_cash),
                "debit": "",
                "credit": str(amount),
                "exchange_rate": "1",
                "remarks": "Caja chica",
            }
        )
    else:
        journal_lines = _petty_cash_expense_journal_lines(
            company=company,
            petty_cash=petty_cash,
            expense_account_code=expense_account_code,
            concept=concept,
            amount=amount,
            cost_center_code=cost_center_code,
            expense_lines=expense_lines,
            transaction_currency=transaction_currency,
            exchange_rate=exchange_rate,
            fund_amount=fund_amount,
        )
    if withholding_amount > 0:
        if not withholding_account_id:
            raise ValueError(_("La retención requiere una cuenta de pasivo fiscal."))
        net_cash = net_cash_amount if net_cash_amount is not None else amount - withholding_amount
        for line in journal_lines:
            if line["account"] == _petty_cash_gl_account_code(petty_cash) and line.get("credit"):
                line["credit"] = str(net_cash)
        journal_lines.append(
            {
                "order": len(journal_lines) + 1,
                "account": database.session.get(Accounts, withholding_account_id).code,
                "debit": "",
                "credit": str(withholding_amount),
                "currency": petty_cash.currency,
                "exchange_rate": "1",
                "remarks": "Retención fiscal",
            }
        )
    journal_currency = petty_cash.currency or _company_currency(company)

    payload = {
        "company": company,
        "posting_date": posted_date.isoformat() if hasattr(posted_date, "isoformat") else str(posted_date),
        "reference": reference or "",
        "memo": f"{concept} (Caja Chica)",
        "transaction_currency": journal_currency,
        "lines": journal_lines,
    }
    try:
        journal = create_journal_draft(payload, user_id=actor_id or "", commit=commit)
        submit_journal(journal.id, user_id=actor_id or "", commit=commit)
    except JournalValidationError as exc:
        raise ValueError(str(exc)) from exc
    return journal


def _validate_petty_cash_expense_precision(amount: Decimal, fund: PettyCashAccount, currency_code: str | None = None) -> None:
    """Rechaza importes con más decimales que los configurados para la moneda (#2090)."""
    currency_code = currency_code or fund.currency or _company_currency(str(fund.company))
    decimals = currency_decimals(currency_code)
    # normalize() respeta la precisión del contexto Decimal (28 dígitos por
    # defecto) y puede redondear la cola antes de contarla. coerce_decimal()
    # cuenta los dígitos fraccionarios reales sin alterar el importe.
    coerce_decimal(amount, "amount", max_fractional_digits=decimals)


def _validate_petty_cash_voucher_expense(voucher: PettyCashVoucher | None, amount: Decimal, beneficiary: str | None) -> None:
    """Valida que el gasto conserve el importe y el titular del vale."""
    if voucher is None:
        return
    if amount > Decimal(str(voucher.amount or 0)):
        raise ValueError(_("El importe del gasto no puede exceder el importe del vale."))
    voucher_beneficiary = " ".join((voucher.delivered_to or "").split()).casefold()
    expense_beneficiary = " ".join((beneficiary or "").split()).casefold()
    if expense_beneficiary != voucher_beneficiary:
        raise ValueError(_("El beneficiario del gasto debe coincidir con el titular indicado en el vale."))


def _petty_cash_available_cash(fund: PettyCashAccount, as_of_date: date, voucher: PettyCashVoucher | None) -> Decimal:
    """Efectivo disponible del fondo a la fecha, incluyendo el vale que se liquida."""
    ledger = petty_cash_ledger_balance(fund, as_of_date)
    available = _petty_cash_ledger_balance_in_fund_currency(fund, ledger, as_of_date)
    available -= petty_cash_open_vouchers_total(fund, as_of_date)
    if voucher is not None:
        available += Decimal(str(voucher.amount or 0))
    return available


def _validate_petty_cash_overdraft(
    *,
    fund: PettyCashAccount,
    company: str,
    amount: Decimal,
    posted_date: date,
    voucher: PettyCashVoucher | None,
    overdraft_reason: str | None,
    actor_id: str | None,
) -> str | None:
    """Autoriza un sobregiro dentro del límite configurado y devuelve al aprobador."""
    available = _petty_cash_available_cash(fund, posted_date, voucher)
    shortfall = amount - available
    if shortfall <= 0:
        return None
    limit = Decimal(str(fund.overdraft_limit or 0))
    if limit <= 0 or shortfall > limit:
        raise ValueError(_("El gasto excede el efectivo disponible y el límite de sobregiro del fondo."))
    reason = (overdraft_reason or "").strip()
    if not reason:
        raise ValueError(_("El sobregiro requiere una justificación."))
    from cacao_accounting.approval_policy import authorized, is_admin
    from cacao_accounting.database import User

    actor = database.session.get(User, actor_id) if actor_id else None
    if actor is None or not (authorized(actor, company, "cash", action="approve") or is_admin(actor)):
        raise ValueError(_("El sobregiro requiere autorización de un usuario con permiso de aprobación de caja."))
    return str(actor.id)


@dataclass(frozen=True)
class PettyCashExpenseDetails:
    """Datos opcionales de un gasto de caja chica."""

    beneficiary: str | None = None
    unit_code: str | None = None
    project_code: str | None = None
    posted_date: date | None = None
    voucher_id: str | None = None
    remarks: str | None = None
    actor_id: str | None = None
    naming_series_id: str | None = None
    allow_inactive_fund: bool = False
    overdraft_reason: str | None = None
    expense_lines: tuple[PettyCashExpenseLine, ...] = ()
    remainder_confirmed_by: str | None = None
    remainder_confirmed_at: date | None = None
    withholding_tax_rule_id: str | None = None
    transaction_currency: str | None = None
    exchange_rate: Decimal | None = None
    tax_lines: tuple[PettyCashExpenseTaxLineInput, ...] = ()


def _resolve_petty_cash_tax_account(company: str, account_ref: str) -> Accounts:
    """Resuelve y valida la cuenta fiscal de una línea del gasto."""
    account = (
        database.session.get(Accounts, account_ref)
        or database.session.execute(database.select(Accounts).filter_by(entity=company, code=account_ref)).scalar_one_or_none()
    )
    if account is None or account.entity != company or not account.active or not account.enabled or account.group:
        raise ValueError(_("La cuenta fiscal de la línea no es válida para la compañía."))
    return account


def _petty_cash_tax_line_amounts(
    tax_line: PettyCashExpenseTaxLineInput,
    currency: str,
) -> tuple[Decimal, Decimal, Decimal]:
    """Calcula base imponible, tasa aplicada e impuesto de una línea fiscal."""
    base = quantize_currency_amount(tax_line.base_amount or 0, currency)
    rate = Decimal("0") if tax_line.is_exempt else Decimal(str(tax_line.rate or 0))
    if base <= 0 or rate < 0:
        raise ValueError(_("La base y la tasa de la línea fiscal deben ser válidas."))
    if tax_line.is_exempt:
        return base, rate, Decimal("0")
    if tax_line.is_included:
        tax = quantize_currency_amount(base * rate / (Decimal("100") + rate), currency)
        return base - tax, rate, tax
    return base, rate, quantize_currency_amount(base * rate / Decimal("100"), currency)


def _petty_cash_tax_journal_lines(
    company: str,
    fund: PettyCashAccount,
    amount: Decimal,
    expense_account_code: str,
    cost_center_code: str,
    tax_lines: Sequence[PettyCashExpenseTaxLineInput],
) -> list[dict[str, Any]]:
    """Descompone IVA incluido o exento en líneas de gasto e impuesto."""
    currency = fund.currency or _company_currency(company)
    expense_total = Decimal("0")
    tax_total = Decimal("0")
    lines: list[dict[str, Any]] = []
    for order, tax_line in enumerate(tax_lines, start=1):
        account = _resolve_petty_cash_tax_account(company, tax_line.account_id)
        base, _rate, tax = _petty_cash_tax_line_amounts(tax_line, currency)
        lines.append(
            {
                "order": order,
                "account": expense_account_code,
                "cost_center": cost_center_code,
                "debit": str(base),
                "credit": "",
                "remarks": tax_line.concept,
            }
        )
        expense_total += base
        if tax > 0:
            lines.append(
                {
                    "order": order,
                    "account": account.code,
                    "debit": str(tax),
                    "credit": "",
                    "remarks": tax_line.concept,
                }
            )
            tax_total += tax
    if expense_total + tax_total != amount:
        raise ValueError(_("Las líneas fiscales deben cuadrar con el importe del gasto."))
    return lines


def _petty_cash_expense_currency(
    company: str,
    fund: PettyCashAccount,
    amount: Decimal,
    details: PettyCashExpenseDetails,
    posted_date: date,
) -> tuple[str, Decimal, Decimal]:
    """Resuelve moneda del gasto, tasa aplicada y equivalente en moneda del fondo."""
    fund_currency = fund.currency or _company_currency(company)
    transaction_currency = details.transaction_currency or fund_currency
    if transaction_currency == fund_currency:
        return fund_currency, Decimal("1"), amount
    currency = database.session.execute(database.select(Currency).filter_by(code=transaction_currency)).scalar_one_or_none()
    if currency is None or currency.active is False:
        raise ValueError(_("La moneda del gasto no existe o no está activa."))
    from cacao_accounting.document_flow.currency_resolver import resolve_conversion_rate

    rate = details.exchange_rate or resolve_conversion_rate(transaction_currency, fund_currency, posted_date)
    if rate is None or rate <= 0:
        raise ValueError(_("La tasa de cambio del gasto debe ser mayor que cero."))
    return transaction_currency, rate, quantize_currency_amount(amount * rate, fund_currency)


def _petty_cash_withholding(
    company: str,
    fund: PettyCashAccount,
    amount: Decimal,
    rule_id: str | None,
) -> tuple[Decimal, Decimal, str | None, str | None]:
    """Resuelve base, retención, efectivo neto y cuenta del pasivo fiscal."""
    if not rule_id:
        return Decimal("0"), amount, None, None
    from cacao_accounting.database import TaxRule

    rule = database.session.get(TaxRule, rule_id)
    if rule is None or rule.company != company or rule.tax_type != "withholding" or not rule.is_active:
        raise ValueError(_("La regla de retención seleccionada no está vigente para la compañía."))
    account = database.session.get(Accounts, rule.account_id) if rule.account_id else None
    if account is None or account.entity != company or not account.active or not account.enabled or account.group:
        raise ValueError(_("La retención requiere una cuenta de pasivo fiscal activa y de detalle."))
    rate = Decimal(str(rule.rate or 0))
    withheld = quantize_currency_amount(amount * rate / Decimal("100"), fund.currency or _company_currency(company))
    net = amount - withheld
    if withheld <= 0 or net <= 0:
        raise ValueError(_("La retención debe ser mayor que cero y menor que el importe del gasto."))
    return withheld, net, str(account.id), str(rule.id)


@dataclass(frozen=True)
class _PettyCashExpensePostingData:
    """Valores validados que alimentan el posteo contable de un gasto."""

    fund: PettyCashAccount
    voucher: PettyCashVoucher | None
    rendition_lines: tuple[PettyCashExpenseLine, ...]
    expense_account_code: str
    cost_center_code: str
    posted_date: date
    overdraft_authorized_by: str | None
    withholding_amount: Decimal
    net_cash_amount: Decimal
    withholding_account_id: str | None
    withholding_tax_rule_id: str | None
    transaction_currency: str
    exchange_rate: Decimal


def _validate_petty_cash_expense_posting(
    *,
    company: str,
    petty_cash_id: str,
    expense_account_code: str,
    concept: str,
    amount: Decimal,
    cost_center_code: str,
    details: PettyCashExpenseDetails,
) -> _PettyCashExpensePostingData:
    """Valida un gasto completo contra las reglas vigentes antes de contabilizarlo."""
    from cacao_accounting.approval_preflight import ensure_approval_flow_supported

    posted_date = details.posted_date or date.today()
    ensure_approval_flow_supported(company)
    fund = _validate_petty_cash_fund(
        petty_cash_id, company, allow_inactive=details.allow_inactive_fund and details.voucher_id is not None
    )
    fund = database.session.execute(
        database.select(PettyCashAccount).where(PettyCashAccount.id == fund.id).with_for_update()
    ).scalar_one()
    transaction_currency, exchange_rate, fund_amount = _petty_cash_expense_currency(
        company, fund, amount, details, posted_date
    )
    _validate_petty_cash_expense_precision(amount, fund, transaction_currency)
    fund_currency = fund.currency or _company_currency(company)
    if details.withholding_tax_rule_id and transaction_currency != fund_currency:
        raise ValueError(_("La retención no se puede combinar con un gasto en otra moneda."))
    withheld, net_cash, withholding_account_id, withholding_rule_id = _petty_cash_withholding(
        company, fund, fund_amount, details.withholding_tax_rule_id
    )
    rendition_lines, expense_account_code, cost_center_code = _validate_expense_or_rendition_lines(
        company=company,
        concept=concept,
        amount=amount,
        expense_account_code=expense_account_code,
        cost_center_code=cost_center_code,
        details=details,
    )
    if rendition_lines and transaction_currency != fund_currency:
        raise ValueError(_("La rendición multilínea no admite una moneda distinta a la del fondo."))
    if details.tax_lines and transaction_currency != fund_currency:
        raise ValueError(_("Las líneas fiscales no se pueden combinar con un gasto en otra moneda."))
    if details.tax_lines and rendition_lines:
        raise ValueError(_("Las líneas fiscales no se pueden combinar con una rendición multilínea."))
    voucher = _lock_petty_cash_voucher_for_expense(
        details=details,
        company=company,
        petty_cash_id=petty_cash_id,
        amount=net_cash,
        rendition_lines=rendition_lines,
    )
    overdraft_authorized_by = _validate_petty_cash_overdraft(
        fund=fund,
        company=company,
        amount=net_cash,
        posted_date=posted_date,
        voucher=voucher,
        overdraft_reason=details.overdraft_reason,
        actor_id=details.actor_id,
    )
    _validate_expense_naming_series(company, details.naming_series_id)
    return _PettyCashExpensePostingData(
        fund=fund,
        voucher=voucher,
        rendition_lines=rendition_lines,
        expense_account_code=expense_account_code,
        cost_center_code=cost_center_code,
        posted_date=posted_date,
        overdraft_authorized_by=overdraft_authorized_by,
        withholding_amount=withheld,
        net_cash_amount=net_cash,
        withholding_account_id=withholding_account_id,
        withholding_tax_rule_id=withholding_rule_id,
        transaction_currency=transaction_currency,
        exchange_rate=exchange_rate,
    )


def create_petty_cash_expense(
    *,
    company: str,
    petty_cash_id: str,
    expense_account_code: str,
    concept: str,
    amount: Decimal,
    cost_center_code: str,
    details: PettyCashExpenseDetails | None = None,
) -> PettyCashExpense:
    """Crea y postea un gasto; solo el flujo de vale puede usar un fondo inactivo."""
    details = details or PettyCashExpenseDetails()
    posting = _validate_petty_cash_expense_posting(
        company=company,
        petty_cash_id=petty_cash_id,
        expense_account_code=expense_account_code,
        concept=concept,
        amount=amount,
        cost_center_code=cost_center_code,
        details=details,
    )
    try:
        return _persist_petty_cash_expense(
            company=company,
            petty_cash_id=petty_cash_id,
            fund=posting.fund,
            details=details,
            voucher=posting.voucher,
            rendition_lines=posting.rendition_lines,
            expense_account_code=posting.expense_account_code,
            cost_center_code=posting.cost_center_code,
            concept=concept,
            amount=amount,
            posted_date=posting.posted_date,
            overdraft_authorized_by=posting.overdraft_authorized_by,
            withholding_amount=posting.withholding_amount,
            net_cash_amount=posting.net_cash_amount,
            withholding_account_id=posting.withholding_account_id,
            withholding_tax_rule_id=posting.withholding_tax_rule_id,
            transaction_currency=posting.transaction_currency,
            exchange_rate=posting.exchange_rate,
            fund_amount=posting.net_cash_amount,
            tax_lines=details.tax_lines,
        )
    except Exception:
        database.session.rollback()
        raise


def _validate_expense_or_rendition_lines(
    *,
    company: str,
    concept: str,
    amount: Decimal,
    expense_account_code: str,
    cost_center_code: str,
    details: PettyCashExpenseDetails,
) -> tuple[tuple[PettyCashExpenseLine, ...], str, str]:
    """Valida una rendición multilínea o el gasto simple histórico."""
    rendition_lines = tuple(details.expense_lines)
    if not rendition_lines:
        _validate_petty_cash_expense_request(
            company=company,
            expense_account_code=expense_account_code,
            concept=concept,
            amount=amount,
            cost_center_code=cost_center_code,
            unit_code=details.unit_code,
            project_code=details.project_code,
        )
        return rendition_lines, expense_account_code, cost_center_code
    if details.voucher_id is None:
        raise ValueError(_("La rendición requiere un vale de origen."))
    if sum((line.amount for line in rendition_lines), Decimal("0")) != amount:
        raise ValueError(_("El total de la rendición debe coincidir con el importe del gasto."))
    for rendition_line in rendition_lines:
        _validate_petty_cash_expense_request(
            company=company,
            expense_account_code=rendition_line.expense_account_code,
            concept=concept,
            amount=rendition_line.amount,
            cost_center_code=rendition_line.cost_center_code,
            unit_code=details.unit_code,
            project_code=details.project_code,
        )
    return rendition_lines, rendition_lines[0].expense_account_code, rendition_lines[0].cost_center_code


def _lock_petty_cash_voucher_for_expense(
    *,
    details: PettyCashExpenseDetails,
    company: str,
    petty_cash_id: str,
    amount: Decimal,
    rendition_lines: tuple[PettyCashExpenseLine, ...],
) -> PettyCashVoucher | None:
    """Bloquea el vale y exige confirmar el remanente antes de liquidarlo."""
    try:
        voucher = _lock_and_validate_petty_cash_voucher(details.voucher_id, company, petty_cash_id)
        _validate_petty_cash_voucher_expense(voucher, amount, details.beneficiary)
        if voucher is not None and rendition_lines:
            remainder = Decimal(str(voucher.amount or 0)) - amount
            if remainder > 0 and not details.remainder_confirmed_by:
                raise ValueError(_("Confirme la devolución del remanente del vale antes de liquidarlo."))
        return voucher
    except Exception:
        database.session.rollback()
        raise


def _validate_expense_naming_series(company: str, naming_series_id: str | None) -> None:
    """Rechaza una serie ajena o inactiva sin consumir el contador default."""
    if not naming_series_id:
        return
    _validate_naming_series_default(
        company=company,
        naming_series_id=naming_series_id,
        entity_type="petty_cash_expense",
        error_prefix="La serie del gasto",
        entity_type_error="La serie seleccionada debe ser para gastos de caja chica.",
    )


def _rendition_remarks(
    details: PettyCashExpenseDetails,
    voucher: PettyCashVoucher | None,
    rendition_lines: tuple[PettyCashExpenseLine, ...],
    amount: Decimal,
    fund: PettyCashAccount,
    company: str,
    posted_date: date,
) -> str | None:
    """Agrega a las observaciones la trazabilidad del remanente confirmado."""
    remarks = details.remarks
    if voucher is None or not rendition_lines:
        return remarks
    remainder = Decimal(str(voucher.amount or 0)) - amount
    if remainder <= 0:
        return remarks
    confirmed_user = database.session.get(User, details.remainder_confirmed_by) if details.remainder_confirmed_by else None
    confirmed_label = (
        (confirmed_user.name or confirmed_user.user) if confirmed_user is not None else (details.remainder_confirmed_by or "")
    )
    trace = _("Rendición del vale %(voucher)s: remanente %(remainder)s confirmado por %(user)s el %(date)s.") % {
        "voucher": voucher.document_no or voucher.id,
        "remainder": quantize_currency_amount(remainder, fund.currency or _company_currency(company)),
        "user": confirmed_label,
        "date": details.remainder_confirmed_at or posted_date,
    }
    return f"{remarks}\n{trace}" if remarks else trace


def _save_petty_cash_expense_record(
    *,
    company: str,
    petty_cash_id: str,
    fund: PettyCashAccount,
    details: PettyCashExpenseDetails,
    expense: PettyCashExpense | None,
    expense_account_code: str,
    cost_center_code: str,
    concept: str,
    amount: Decimal,
    posted_date: date,
    remarks: str | None,
    overdraft_authorized_by: str | None,
    withholding_amount: Decimal,
    net_cash_amount: Decimal | None,
    withholding_account_id: str | None,
    withholding_tax_rule_id: str | None,
    transaction_currency: str | None,
    exchange_rate: Decimal,
    journal_id: str,
) -> PettyCashExpense:
    """Crea o actualiza el gasto antes de asignar su identificador documental."""
    if expense is None:
        expense = PettyCashExpense(
            company=company,
            petty_cash_id=petty_cash_id,
            voucher_id=details.voucher_id or None,
            beneficiary=details.beneficiary or None,
            concept=concept.strip(),
            expense_account_code=expense_account_code,
            amount=amount,
            taxable_base=amount if withholding_amount > 0 else None,
            withholding_amount=withholding_amount,
            net_cash_amount=net_cash_amount,
            withholding_account_id=withholding_account_id,
            withholding_tax_rule_id=withholding_tax_rule_id,
            cost_center_code=cost_center_code or None,
            unit_code=details.unit_code or None,
            project_code=details.project_code or None,
            remarks=remarks,
            overdraft_reason=(details.overdraft_reason or "").strip() or None,
            overdraft_authorized_by=overdraft_authorized_by,
            posting_date=posted_date,
            transaction_currency=transaction_currency or fund.currency or _company_currency(company),
            base_currency=fund.currency or _company_currency(company),
            exchange_rate=exchange_rate,
            journal_id=journal_id,
            docstatus=0,
            naming_series_id=details.naming_series_id,
        )
        database.session.add(expense)
        return expense
    expense.posting_date = posted_date
    expense.remarks = remarks
    expense.overdraft_authorized_by = overdraft_authorized_by
    expense.journal_id = journal_id
    expense.net_cash_amount = net_cash_amount
    expense.withholding_amount = withholding_amount
    expense.taxable_base = amount if withholding_amount > 0 else None
    expense.withholding_account_id = withholding_account_id
    expense.withholding_tax_rule_id = withholding_tax_rule_id
    return expense


def _persist_petty_cash_expense_tax_lines(
    expense: PettyCashExpense,
    company: str,
    fund: PettyCashAccount,
    tax_lines: Sequence[PettyCashExpenseTaxLineInput],
) -> None:
    """Persist the decomposed tax detail of a petty cash expense."""
    from cacao_accounting.database import PettyCashExpenseTaxLine

    currency = fund.currency or _company_currency(company)
    for tax_line in tax_lines:
        base, rate, tax = _petty_cash_tax_line_amounts(tax_line, currency)
        tax_account = _resolve_petty_cash_tax_account(company, tax_line.account_id)
        database.session.add(
            PettyCashExpenseTaxLine(
                expense_id=expense.id,
                tax_rule_id=tax_line.tax_rule_id,
                concept=tax_line.concept,
                base_amount=base,
                rate=rate,
                amount=tax,
                account_id=tax_account.id,
                is_included=tax_line.is_included,
                is_exempt=tax_line.is_exempt,
            )
        )


def _persist_petty_cash_expense(
    *,
    company: str,
    petty_cash_id: str,
    fund: PettyCashAccount,
    details: PettyCashExpenseDetails,
    voucher: PettyCashVoucher | None,
    rendition_lines: tuple[PettyCashExpenseLine, ...],
    expense_account_code: str,
    cost_center_code: str,
    concept: str,
    amount: Decimal,
    posted_date: date,
    overdraft_authorized_by: str | None,
    withholding_amount: Decimal = Decimal("0"),
    net_cash_amount: Decimal | None = None,
    withholding_account_id: str | None = None,
    withholding_tax_rule_id: str | None = None,
    transaction_currency: str | None = None,
    exchange_rate: Decimal = Decimal("1"),
    fund_amount: Decimal | None = None,
    tax_lines: Sequence[PettyCashExpenseTaxLineInput] | None = None,
    expense: PettyCashExpense | None = None,
    persist_tax_lines: bool = True,
) -> PettyCashExpense:
    """Postea el asiento y persiste el gasto consolidado con su vale."""
    journal = post_petty_cash_expense_journal(
        company=company,
        petty_cash=fund,
        expense_account_code=expense_account_code,
        concept=concept,
        amount=amount,
        cost_center_code=cost_center_code,
        posted_date=posted_date,
        actor_id=details.actor_id,
        reference="",
        commit=False,
        expense_lines=rendition_lines or None,
        withholding_account_id=withholding_account_id,
        withholding_amount=withholding_amount,
        net_cash_amount=net_cash_amount,
        transaction_currency=transaction_currency,
        exchange_rate=exchange_rate,
        fund_amount=fund_amount,
        tax_lines=tax_lines,
    )
    remarks = _rendition_remarks(details, voucher, rendition_lines, amount, fund, company, posted_date)
    expense = _save_petty_cash_expense_record(
        company=company,
        petty_cash_id=petty_cash_id,
        fund=fund,
        details=details,
        expense=expense,
        expense_account_code=expense_account_code,
        cost_center_code=cost_center_code,
        concept=concept,
        amount=amount,
        posted_date=posted_date,
        remarks=remarks,
        overdraft_authorized_by=overdraft_authorized_by,
        withholding_amount=withholding_amount,
        net_cash_amount=net_cash_amount,
        withholding_account_id=withholding_account_id,
        withholding_tax_rule_id=withholding_tax_rule_id,
        transaction_currency=transaction_currency,
        exchange_rate=exchange_rate,
        journal_id=str(journal.id),
    )
    database.session.flush()
    if tax_lines and persist_tax_lines:
        _persist_petty_cash_expense_tax_lines(expense, company, fund, tax_lines)
    try:
        assign_document_identifier(
            document=expense,
            entity_type="petty_cash_expense",
            posting_date_raw=posted_date,
            naming_series_id=details.naming_series_id,
        )
    except IdentifierConfigurationError:  # pragma: no cover - numeracion opcional
        pass
    # Assign the immutable identifier while the expense is still a draft.
    # The journal is posted in this same transaction; mark the subledger
    # document posted only after its numbering fields are finalized.
    expense.docstatus = 1
    if voucher is None:
        database.session.commit()
        return expense
    from cacao_accounting.internal_control_service import petty_cash_voucher_liquidation

    with petty_cash_voucher_liquidation(voucher):
        voucher.voucher_status = "liquidado"
        voucher.expense_id = expense.id
        database.session.commit()
    return expense


@dataclass(frozen=True)
class _PettyCashExpenseDraftData:
    """Valores validados de un gasto directo en borrador."""

    fund: PettyCashAccount
    posted_date: date
    transaction_currency: str
    exchange_rate: Decimal
    withholding_amount: Decimal
    net_cash_amount: Decimal
    withholding_account_id: str | None
    withholding_tax_rule_id: str | None


def _validate_petty_cash_expense_draft(
    *,
    company: str,
    petty_cash_id: str,
    expense_account_code: str,
    concept: str,
    amount: Decimal,
    cost_center_code: str,
    details: PettyCashExpenseDetails,
) -> _PettyCashExpenseDraftData:
    """Valida los datos persistibles de un borrador de gasto directo."""
    if details.expense_lines:
        raise ValueError(_("La rendición multilínea se registra desde la rendición del vale."))
    posted_date = details.posted_date or date.today()
    fund = _validate_petty_cash_fund(petty_cash_id, company)
    _validate_petty_cash_expense_request(
        company=company,
        expense_account_code=expense_account_code,
        concept=concept,
        amount=amount,
        cost_center_code=cost_center_code,
        unit_code=details.unit_code,
        project_code=details.project_code,
    )
    transaction_currency, exchange_rate, fund_amount = _petty_cash_expense_currency(
        company, fund, amount, details, posted_date
    )
    _validate_petty_cash_expense_precision(amount, fund, transaction_currency)
    fund_currency = fund.currency or _company_currency(company)
    if details.withholding_tax_rule_id and transaction_currency != fund_currency:
        raise ValueError(_("La retención no se puede combinar con un gasto en otra moneda."))
    withheld, net_cash, withholding_account_id, withholding_rule_id = _petty_cash_withholding(
        company, fund, fund_amount, details.withholding_tax_rule_id
    )
    if details.tax_lines and transaction_currency != fund_currency:
        raise ValueError(_("Las líneas fiscales no se pueden combinar con un gasto en otra moneda."))
    for tax_line in details.tax_lines:
        _petty_cash_tax_line_amounts(tax_line, fund_currency)
        _resolve_petty_cash_tax_account(company, tax_line.account_id)
    _validate_expense_naming_series(company, details.naming_series_id)
    if details.voucher_id:
        voucher = database.session.get(PettyCashVoucher, details.voucher_id)
        if voucher is None or voucher.company != company or voucher.petty_cash_id != petty_cash_id:
            raise ValueError(_("El vale origen no pertenece a la caja chica seleccionada."))
    return _PettyCashExpenseDraftData(
        fund=fund,
        posted_date=posted_date,
        transaction_currency=transaction_currency,
        exchange_rate=exchange_rate,
        withholding_amount=withheld,
        net_cash_amount=net_cash,
        withholding_account_id=withholding_account_id,
        withholding_tax_rule_id=withholding_rule_id,
    )


def _replace_petty_cash_expense_tax_lines(
    expense: PettyCashExpense,
    company: str,
    fund: PettyCashAccount,
    tax_lines: Sequence[PettyCashExpenseTaxLineInput],
) -> None:
    """Reemplaza el detalle fiscal mutable de un gasto en borrador."""
    from cacao_accounting.database import PettyCashExpenseTaxLine

    database.session.execute(database.delete(PettyCashExpenseTaxLine).where(PettyCashExpenseTaxLine.expense_id == expense.id))
    database.session.flush()
    if tax_lines:
        _persist_petty_cash_expense_tax_lines(expense, company, fund, tax_lines)


def _petty_cash_tax_lines_from_expense(expense_id: str) -> tuple[PettyCashExpenseTaxLineInput, ...]:
    """Recupera las líneas fiscales persistidas de un gasto en borrador."""
    from cacao_accounting.database import PettyCashExpenseTaxLine

    rows = (
        database.session.execute(
            database.select(PettyCashExpenseTaxLine)
            .where(PettyCashExpenseTaxLine.expense_id == expense_id)
            .order_by(PettyCashExpenseTaxLine.created, PettyCashExpenseTaxLine.id)
        )
        .scalars()
        .all()
    )
    result: list[PettyCashExpenseTaxLineInput] = []
    for row in rows:
        base_amount = Decimal(str(row.base_amount or 0))
        if row.is_included and not row.is_exempt:
            # El detalle persistido guarda la base neta; el posteo recibe la
            # base bruta (IVA incluido) para volver a descomponerla igual.
            base_amount += Decimal(str(row.amount or 0))
        result.append(
            PettyCashExpenseTaxLineInput(
                concept=row.concept,
                base_amount=base_amount,
                rate=Decimal(str(row.rate or 0)),
                account_id=str(row.account_id or ""),
                is_included=bool(row.is_included),
                is_exempt=bool(row.is_exempt),
            )
        )
    return tuple(result)


def _load_editable_petty_cash_expense_draft(expense_id: str, company: str) -> PettyCashExpense:
    """Bloquea y valida un gasto directo editable en estado borrador."""
    existing = cast(PettyCashExpense, _lock_row_for_transition(PettyCashExpense, expense_id))
    if existing.docstatus != 0:
        raise ValueError(_("Solo se puede editar un gasto en estado borrador."))
    if _parse_rendition_draft(existing) is not None:
        raise ValueError(_("El borrador de rendición se edita desde la rendición del vale."))
    if existing.journal_id:
        raise ValueError(_("El borrador ya tiene un comprobante contable asociado."))
    if existing.company and existing.company != company:
        raise ValueError(_("No se puede cambiar la compañía del gasto."))
    return existing


def _apply_petty_cash_expense_draft_fields(
    expense: PettyCashExpense,
    *,
    company: str,
    expense_account_code: str,
    concept: str,
    amount: Decimal,
    cost_center_code: str,
    details: PettyCashExpenseDetails,
    validated: _PettyCashExpenseDraftData,
) -> None:
    """Copia al borrador los campos validados sin generar evidencia contable."""
    expense.voucher_id = details.voucher_id or None
    expense.beneficiary = details.beneficiary or None
    expense.concept = concept.strip()
    expense.expense_account_code = expense_account_code
    expense.amount = amount
    expense.cost_center_code = cost_center_code or None
    expense.unit_code = details.unit_code or None
    expense.project_code = details.project_code or None
    expense.remarks = details.remarks
    expense.overdraft_reason = (details.overdraft_reason or "").strip() or None
    expense.overdraft_authorized_by = None
    expense.posting_date = validated.posted_date
    expense.transaction_currency = validated.transaction_currency
    expense.base_currency = validated.fund.currency or _company_currency(company)
    expense.exchange_rate = validated.exchange_rate
    expense.naming_series_id = details.naming_series_id
    expense.taxable_base = amount if validated.withholding_amount > 0 else None
    expense.withholding_amount = validated.withholding_amount
    expense.net_cash_amount = validated.net_cash_amount
    expense.withholding_account_id = validated.withholding_account_id
    expense.withholding_tax_rule_id = validated.withholding_tax_rule_id
    expense.modified_by = details.actor_id


def save_petty_cash_expense_draft(
    *,
    company: str,
    petty_cash_id: str,
    expense_account_code: str,
    concept: str,
    amount: Decimal,
    cost_center_code: str,
    details: PettyCashExpenseDetails | None = None,
    expense_id: str | None = None,
    commit: bool = True,
) -> PettyCashExpense:
    """Guarda o actualiza un gasto en borrador sin generar GL ni mover la caja.

    La validación de período abierto, disponibilidad de efectivo/sobregiro y
    bloqueo del vale se difiere hasta ``post_petty_cash_expense_draft`` para
    que el borrador sea editable sin efectos contables.
    """
    details = details or PettyCashExpenseDetails()
    if (details.remarks or "").startswith(_RENDITION_REMARKS_PREFIX):
        raise ValueError(_("Las observaciones del gasto usan un prefijo reservado."))
    try:
        _begin_sqlite_write_transaction()
        existing = _load_editable_petty_cash_expense_draft(expense_id, company) if expense_id else None
        validated = _validate_petty_cash_expense_draft(
            company=company,
            petty_cash_id=petty_cash_id,
            expense_account_code=expense_account_code,
            concept=concept,
            amount=amount,
            cost_center_code=cost_center_code,
            details=details,
        )
        expense = existing or PettyCashExpense(
            company=company,
            petty_cash_id=petty_cash_id,
            journal_id=None,
            docstatus=0,
            created_by=details.actor_id,
            modified_by=details.actor_id,
        )
        _apply_petty_cash_expense_draft_fields(
            expense,
            company=company,
            expense_account_code=expense_account_code,
            concept=concept,
            amount=amount,
            cost_center_code=cost_center_code,
            details=details,
            validated=validated,
        )
        if existing is None:
            database.session.add(expense)
        database.session.flush()
        _replace_petty_cash_expense_tax_lines(expense, company, validated.fund, details.tax_lines)
        if commit:
            database.session.commit()
        else:
            database.session.flush()
        return expense
    except Exception:
        database.session.rollback()
        raise


def post_petty_cash_expense_draft(expense_id: str, *, actor_id: str | None = None) -> PettyCashExpense:
    """Contabiliza un gasto directo en borrador exactamente una vez.

    Repite las validaciones completas (período abierto, cuentas, impuestos,
    sobregiro y vale) dentro de la misma transacción del asiento; si algo
    falla no queda GL, numeración ni cambio de estado.
    """
    try:
        _begin_sqlite_write_transaction()
        expense = cast(PettyCashExpense, _lock_row_for_transition(PettyCashExpense, expense_id))
        if expense.docstatus != 0:
            raise ValueError(_("Solo se puede contabilizar un gasto en borrador."))
        if _parse_rendition_draft(expense) is not None:
            raise ValueError(_("El borrador de rendición se contabiliza desde la rendición del vale."))
        if expense.journal_id:
            raise ValueError(_("El borrador ya tiene un comprobante contable asociado."))
        tax_lines = _petty_cash_tax_lines_from_expense(str(expense.id))
        details = PettyCashExpenseDetails(
            beneficiary=expense.beneficiary,
            unit_code=expense.unit_code,
            project_code=expense.project_code,
            posted_date=expense.posting_date,
            voucher_id=expense.voucher_id,
            remarks=expense.remarks,
            actor_id=actor_id,
            naming_series_id=expense.naming_series_id,
            overdraft_reason=expense.overdraft_reason,
            withholding_tax_rule_id=expense.withholding_tax_rule_id,
            transaction_currency=expense.transaction_currency,
            exchange_rate=Decimal(str(expense.exchange_rate)) if expense.exchange_rate is not None else None,
            tax_lines=tax_lines,
        )
        amount = Decimal(str(expense.amount or 0))
        posting = _validate_petty_cash_expense_posting(
            company=str(expense.company or ""),
            petty_cash_id=str(expense.petty_cash_id or ""),
            expense_account_code=expense.expense_account_code,
            concept=expense.concept,
            amount=amount,
            cost_center_code=expense.cost_center_code or "",
            details=details,
        )
        expense.modified_by = actor_id
        return _persist_petty_cash_expense(
            company=str(expense.company or ""),
            petty_cash_id=str(expense.petty_cash_id or ""),
            fund=posting.fund,
            details=details,
            voucher=posting.voucher,
            rendition_lines=posting.rendition_lines,
            expense_account_code=posting.expense_account_code,
            cost_center_code=posting.cost_center_code,
            concept=expense.concept,
            amount=amount,
            posted_date=posting.posted_date,
            overdraft_authorized_by=posting.overdraft_authorized_by,
            withholding_amount=posting.withholding_amount,
            net_cash_amount=posting.net_cash_amount,
            withholding_account_id=posting.withholding_account_id,
            withholding_tax_rule_id=posting.withholding_tax_rule_id,
            transaction_currency=posting.transaction_currency,
            exchange_rate=posting.exchange_rate,
            fund_amount=posting.net_cash_amount,
            tax_lines=tax_lines,
            expense=expense,
            persist_tax_lines=False,
        )
    except Exception:
        database.session.rollback()
        raise


_RENDITION_REMARKS_PREFIX = "petty-cash-rendition:"


@dataclass(frozen=True)
class PettyCashRenditionDraft:
    """Borrador reabrible de rendición de un vale."""

    expense_id: str
    voucher_id: str
    lines: tuple[PettyCashExpenseLine, ...]
    remainder_confirmed_by: str | None
    remainder_confirmed_at: date | None
    remarks: str | None
    posting_date: date | None = None


def _serialize_rendition_draft(
    lines: Sequence[PettyCashExpenseLine],
    remainder_confirmed_by: str | None,
    remainder_confirmed_at: date | None,
    remarks: str | None,
) -> str:
    """Serializa el borrador en el campo de observaciones del gasto."""
    payload = {
        "lines": [
            {
                "expense_account_code": line.expense_account_code,
                "amount": str(line.amount),
                "cost_center_code": line.cost_center_code,
                "remarks": line.remarks,
            }
            for line in lines
        ],
        "remainder_confirmed_by": remainder_confirmed_by,
        "remainder_confirmed_at": remainder_confirmed_at.isoformat() if remainder_confirmed_at else None,
        "remarks": remarks,
    }
    return _RENDITION_REMARKS_PREFIX + json.dumps(payload, ensure_ascii=False)


def _parse_rendition_draft(expense: PettyCashExpense) -> PettyCashRenditionDraft | None:
    """Lee un borrador serializado; devuelve None si la fila no lo es."""
    raw = str(expense.remarks or "")
    if not raw.startswith(_RENDITION_REMARKS_PREFIX):
        return None
    payload = json.loads(raw[len(_RENDITION_REMARKS_PREFIX) :])
    return PettyCashRenditionDraft(
        expense_id=str(expense.id),
        voucher_id=str(expense.voucher_id or ""),
        lines=tuple(
            PettyCashExpenseLine(
                expense_account_code=str(line["expense_account_code"]),
                amount=Decimal(str(line["amount"])),
                cost_center_code=str(line["cost_center_code"]),
                remarks=line.get("remarks"),
            )
            for line in payload.get("lines", [])
        ),
        remainder_confirmed_by=payload.get("remainder_confirmed_by"),
        remainder_confirmed_at=(
            date.fromisoformat(payload["remainder_confirmed_at"]) if payload.get("remainder_confirmed_at") else None
        ),
        remarks=payload.get("remarks"),
        posting_date=expense.posting_date,
    )


def _is_rendition_draft_expense_query() -> Any:
    """Condición SQL que identifica un borrador de rendición serializado."""
    return PettyCashExpense.remarks.like(f"{_RENDITION_REMARKS_PREFIX}%")


def get_petty_cash_rendition_draft(voucher_id: str) -> PettyCashRenditionDraft | None:
    """Recupera el borrador de rendición vigente de un vale."""
    expense = database.session.execute(
        database.select(PettyCashExpense)
        .where(
            PettyCashExpense.voucher_id == voucher_id,
            PettyCashExpense.docstatus == 0,
            _is_rendition_draft_expense_query(),
        )
        .order_by(PettyCashExpense.created.desc())
        .limit(1)
    ).scalar_one_or_none()
    return _parse_rendition_draft(expense) if expense is not None else None


def save_petty_cash_rendition_draft(
    *,
    voucher_id: str,
    lines: Sequence[PettyCashExpenseLine],
    remainder_confirmed_by: str | None = None,
    remainder_confirmed_at: date | None = None,
    remarks: str | None = None,
    actor_id: str | None = None,
    posting_date: date | None = None,
) -> PettyCashRenditionDraft:
    """Guarda o actualiza el borrador multilínea sin liquidar el vale.

    ``posting_date`` conserva la fecha elegida por el usuario; si se omite al
    actualizar se mantiene la fecha existente y al crear se usa la fecha actual.
    """
    try:
        _begin_sqlite_write_transaction()
        voucher = cast(PettyCashVoucher, _lock_row_for_transition(PettyCashVoucher, voucher_id))
        if (voucher.voucher_status or "borrador") != "entregado" or voucher.expense_id:
            raise ValueError(_("El vale origen no esta disponible para rendir."))
        fund = _validate_petty_cash_fund(voucher.petty_cash_id, voucher.company or "")
        rendition_lines = tuple(lines)
        if not rendition_lines:
            raise ValueError(_("La rendición requiere al menos una línea."))
        total = Decimal("0")
        for line in rendition_lines:
            _validate_petty_cash_expense_request(
                company=voucher.company or "",
                expense_account_code=line.expense_account_code,
                concept=voucher.concept or _("Rendición de vale"),
                amount=line.amount,
                cost_center_code=line.cost_center_code,
                unit_code=voucher.unit_code,
                project_code=voucher.project_code,
            )
            total += line.amount
        if total > Decimal(str(voucher.amount or 0)):
            raise ValueError(_("El importe de la rendición no puede exceder el importe del vale."))
        expense = database.session.execute(
            database.select(PettyCashExpense)
            .where(
                PettyCashExpense.voucher_id == voucher.id,
                PettyCashExpense.docstatus == 0,
                _is_rendition_draft_expense_query(),
            )
            .order_by(PettyCashExpense.created.desc())
            .limit(1)
            .with_for_update()
        ).scalar_one_or_none()
        if expense is None:
            expense = PettyCashExpense(
                company=voucher.company,
                petty_cash_id=voucher.petty_cash_id,
                voucher_id=voucher.id,
                beneficiary=voucher.delivered_to,
                concept=voucher.concept or _("Rendición de vale"),
                expense_account_code=rendition_lines[0].expense_account_code,
                amount=total,
                cost_center_code=rendition_lines[0].cost_center_code,
                posting_date=posting_date or date.today(),
                transaction_currency=fund.currency or _company_currency(str(voucher.company)),
                docstatus=0,
                created_by=actor_id,
                modified_by=actor_id,
            )
            database.session.add(expense)
            database.session.flush()
        else:
            expense.amount = total
            expense.expense_account_code = rendition_lines[0].expense_account_code
            expense.cost_center_code = rendition_lines[0].cost_center_code
            if posting_date is not None:
                expense.posting_date = posting_date
            expense.modified_by = actor_id
        expense.remarks = _serialize_rendition_draft(rendition_lines, remainder_confirmed_by, remainder_confirmed_at, remarks)
        database.session.commit()
    except Exception:
        database.session.rollback()
        raise
    draft = _parse_rendition_draft(expense)
    assert draft is not None
    return draft


def post_petty_cash_rendition_draft(expense_id: str, *, actor_id: str | None = None) -> PettyCashExpense:
    """Contabiliza el borrador de rendición y liquida su vale una sola vez."""
    try:
        _begin_sqlite_write_transaction()
        expense = cast(PettyCashExpense, _lock_row_for_transition(PettyCashExpense, expense_id))
        if expense.docstatus != 0:
            raise ValueError(_("Solo se puede contabilizar una rendición en borrador."))
        draft = _parse_rendition_draft(expense)
        if draft is None:
            raise ValueError(_("El borrador de rendición no es válido."))
        company = str(expense.company or "")
        petty_cash_id = str(expense.petty_cash_id or "")
        fund = _validate_petty_cash_fund(petty_cash_id, company)
        fund = database.session.execute(
            database.select(PettyCashAccount).where(PettyCashAccount.id == fund.id).with_for_update()
        ).scalar_one()
        voucher = _lock_petty_cash_voucher_for_expense(
            details=PettyCashExpenseDetails(
                voucher_id=draft.voucher_id,
                expense_lines=draft.lines,
                beneficiary=expense.beneficiary,
                remainder_confirmed_by=draft.remainder_confirmed_by,
                remainder_confirmed_at=draft.remainder_confirmed_at,
            ),
            company=company,
            petty_cash_id=petty_cash_id,
            amount=Decimal(str(expense.amount or 0)),
            rendition_lines=draft.lines,
        )
        posted_date = expense.posting_date or date.today()
        overdraft_authorized_by = _validate_petty_cash_overdraft(
            fund=fund,
            company=company,
            amount=Decimal(str(expense.amount or 0)),
            posted_date=posted_date,
            voucher=voucher,
            overdraft_reason=expense.overdraft_reason,
            actor_id=actor_id,
        )
        details = PettyCashExpenseDetails(
            beneficiary=voucher.delivered_to if voucher else expense.beneficiary,
            posted_date=posted_date,
            voucher_id=draft.voucher_id,
            remarks=draft.remarks,
            actor_id=actor_id,
            expense_lines=draft.lines,
            remainder_confirmed_by=draft.remainder_confirmed_by,
            remainder_confirmed_at=draft.remainder_confirmed_at,
        )
        return _persist_petty_cash_expense(
            company=company,
            petty_cash_id=petty_cash_id,
            fund=fund,
            details=details,
            voucher=voucher,
            rendition_lines=draft.lines,
            expense_account_code=draft.lines[0].expense_account_code,
            cost_center_code=draft.lines[0].cost_center_code,
            concept=expense.concept,
            amount=Decimal(str(expense.amount or 0)),
            posted_date=posted_date,
            overdraft_authorized_by=overdraft_authorized_by,
            expense=expense,
        )
    except Exception:
        database.session.rollback()
        raise


def _validate_petty_cash_expense_request(
    *,
    company: str,
    expense_account_code: str,
    concept: str,
    amount: Decimal,
    cost_center_code: str,
    unit_code: str | None,
    project_code: str | None,
) -> None:
    """Validate required expense fields, company dimensions, and posting account."""
    if not concept.strip():
        raise ValueError(_("El concepto del gasto es obligatorio."))
    if amount is None or amount <= 0:
        raise ValueError(_("El importe del gasto debe ser mayor a cero."))
    if not cost_center_code:
        raise ValueError(_("El gasto de caja chica requiere un centro de costo."))
    _validate_petty_cash_dimensions(company, cost_center_code, unit_code, project_code)
    _validate_petty_cash_expense_account(company, expense_account_code)


def _lock_and_validate_petty_cash_voucher(voucher_id: str | None, company: str, petty_cash_id: str) -> PettyCashVoucher | None:
    """Lock a delivered voucher and ensure it belongs to the selected fund."""
    if not voucher_id:
        return None
    try:
        _begin_sqlite_write_transaction()
        voucher = cast(PettyCashVoucher, _lock_row_for_transition(PettyCashVoucher, voucher_id))
        if voucher.company != company or voucher.petty_cash_id != petty_cash_id:
            raise ValueError(_("El vale origen no pertenece a la caja chica seleccionada."))
        if voucher.voucher_status != "entregado" or voucher.expense_id:
            raise ValueError(_("El vale origen no esta disponible para liquidarse."))
        return voucher
    except Exception:
        database.session.rollback()
        raise


def create_petty_cash_expense_from_voucher(
    voucher: PettyCashVoucher,
    *,
    expense_account_code: str,
    cost_center_code: str,
    posted_date=None,
    remarks: str | None = None,
    actor_id: str | None = None,
) -> PettyCashExpense:
    """Liquida un vale entregado convirtiendolo en gasto y posteando al GL."""
    try:
        voucher = cast(PettyCashVoucher, _lock_row_for_transition(PettyCashVoucher, voucher.id))
        if (voucher.voucher_status or "borrador") != "entregado":
            raise ValueError(_("Solo se puede liquidar un vale en estado entregado."))
        if voucher.expense_id:
            raise ValueError(_("El vale ya fue liquidado."))
    except Exception:
        database.session.rollback()
        raise
    try:
        expense = create_petty_cash_expense(
            company=voucher.company or "",
            petty_cash_id=voucher.petty_cash_id,
            expense_account_code=expense_account_code,
            concept=voucher.concept or "",
            amount=voucher.amount,
            cost_center_code=cost_center_code,
            details=PettyCashExpenseDetails(
                beneficiary=voucher.delivered_to or None,
                unit_code=voucher.unit_code,
                project_code=voucher.project_code,
                posted_date=posted_date,
                voucher_id=voucher.id,
                remarks=remarks or voucher.comments or None,
                actor_id=actor_id,
                allow_inactive_fund=True,
            ),
        )
    except Exception:
        database.session.rollback()
        raise
    return expense


def _petty_cash_replenishment_for_expense(expense: PettyCashExpense) -> PettyCashReplenishment | None:
    """Resolve an active legacy or append-only replenishment for one expense."""
    if expense.replenishment_id:
        legacy = database.session.get(PettyCashReplenishment, expense.replenishment_id)
        if legacy and legacy.status != "cancelado":
            return legacy
    replenishment_id = database.session.execute(
        database.select(PettyCashReplenishmentExpense.petty_cash_replenishment_id)
        .join(
            PettyCashReplenishment,
            PettyCashReplenishment.id == PettyCashReplenishmentExpense.petty_cash_replenishment_id,
        )
        .where(PettyCashReplenishmentExpense.petty_cash_expense_id == expense.id)
        .where(PettyCashReplenishment.status != "cancelado")
        .limit(1)
    ).scalar_one_or_none()
    return database.session.get(PettyCashReplenishment, replenishment_id) if replenishment_id else None


def _validate_petty_cash_expense_cancellation_period(
    company: str,
    posted_date: date | None,
    cancellation_date: date | None,
) -> date | None:
    """Exige período abierto y habilitado para la fecha del gasto y su anulación."""
    from cacao_accounting.document_identifiers import (
        resolve_accounting_period,
        validate_accounting_period,
    )

    if posted_date is None:
        return cancellation_date
    effective_date = cancellation_date or posted_date
    validate_accounting_period(company, posted_date)
    validate_accounting_period(company, effective_date)
    if resolve_accounting_period(company, posted_date).id != resolve_accounting_period(company, effective_date).id:
        raise ValueError(_("La anulación de un gasto solo se permite en el mismo periodo contable."))
    return effective_date


def cancel_petty_cash_expense(
    expense,
    *,
    reason: str | None = None,
    actor_id: str | None = None,
    cancellation_date=None,
):
    """Anula un gasto de caja chica, revirtiendo su asiento contable (append-only)."""
    from cacao_accounting.audit_trail_service import log_cancel
    from cacao_accounting.contabilidad.journal_service import cancel_submitted_journal

    try:
        _begin_sqlite_write_transaction()
        expense = cast(PettyCashExpense, _lock_row_for_transition(PettyCashExpense, expense.id))
        if expense.docstatus != 1:
            raise ValueError(_("Solo se puede anular un gasto ya posteado."))
        replenishment = _petty_cash_replenishment_for_expense(expense)
        if replenishment:
            if replenishment.status == "reembolsado":
                raise ValueError(_("No se puede anular un gasto después de reponer la Caja Chica."))
            raise ValueError(_("No se puede anular un gasto reservado en una reposición de Caja Chica."))
        effective_date = _validate_petty_cash_expense_cancellation_period(
            str(expense.company or ""),
            expense.posting_date,
            cancellation_date,
        )
        journal = database.session.get(ComprobanteContable, expense.journal_id) if expense.journal_id else None
        if journal is None:
            raise ValueError(_("No se puede anular un gasto posteado sin un comprobante contable asociado."))
        # RELEASE of an outermost SQLite SAVEPOINT commits immediately.
        # This transaction must also contain the subledger update below.
        cancel_submitted_journal(
            str(journal.id),
            user_id=actor_id,
            reason=reason or "Anulacion de gasto de caja chica",
            cancellation_date=effective_date,
            commit=False,
        )
        expense.docstatus = 2
        expense.cancel_reason = reason or None
        expense.cancelled_at = utcnow()
        expense.cancelled_by = actor_id
        if expense.voucher_id:
            voucher = database.session.get(PettyCashVoucher, expense.voucher_id)
            if voucher is not None and voucher.expense_id == expense.id:
                voucher.voucher_status = "entregado"
                voucher.expense_id = None
        log_cancel(expense)
        database.session.commit()
        return expense
    except Exception:
        database.session.rollback()
        raise


# --------------------------------------------------------------------------------------------- #
# Conciliacion y reposicion de Caja Chica
# --------------------------------------------------------------------------------------------- #
def _petty_cash_reconciliation_derived_values(fund, as_of_date) -> dict[str, Decimal]:
    """Calcula los campos derivados de una conciliacion para una fecha de corte.

    ``ledger_balance`` refleja el saldo contable del fondo y ya incluye el
    crédito ``Cr Caja Chica`` de cada gasto postea (`Dr Gasto / Cr Caja
    Chica` es el único camino que produce gastos con ``docstatus=1``). Por
    eso el efectivo esperado en caja es ``ledger_balance - open_vouchers``:
    los vales entregados (aún sin asiento) salen físicamente de la caja,
    los gastos poster ya salieron por el GL. Volver a sumar
    ``pending_expenses`` duplicaría la descarga del gasto y fabricaría un
    faltante fantasma en cajas físicamente cuadradas.

    El GL vive en la moneda del libro primario y los vales en la moneda del
    fondo; el saldo contable se convierte a la moneda del fondo antes de
    restarlo (#1886).
    """
    ledger_balance = petty_cash_ledger_balance(fund, as_of_date=as_of_date)
    ledger_balance = _petty_cash_ledger_balance_in_fund_currency(fund, ledger_balance, as_of_date)
    open_vouchers = petty_cash_open_vouchers_total(fund, as_of_date)
    pending_expenses = petty_cash_pending_replenishment_total(fund, as_of_date)
    expected_cash = ledger_balance - open_vouchers
    return {
        "ledger_balance": ledger_balance,
        "open_vouchers": open_vouchers,
        "pending_expenses": pending_expenses,
        "expected_cash": expected_cash,
    }


def _petty_cash_ledger_balance_in_fund_currency(
    fund: PettyCashAccount,
    ledger_balance: Decimal,
    as_of_date: date | None,
) -> Decimal:
    """Convierte el saldo del libro primario a la moneda del fondo.

    Sin tasa disponible se bloquea la conciliación en lugar de restar
    importes de monedas distintas.
    """
    fund_currency = str(fund.currency or _company_currency(str(fund.company)))
    ledger_id = primary_ledger_id(str(fund.company))
    ledger = database.session.get(Book, ledger_id) if ledger_id else None
    if ledger is None:
        raise PostingError(_("No existe un libro contable activo para la compañía %(company)s.") % {"company": fund.company})
    if not ledger.currency:
        raise PostingError(
            _("El libro contable %(ledger_code)s requiere una moneda funcional configurada.") % {"ledger_code": ledger.code}
        )
    ledger_currency = str(ledger.currency)
    if ledger_currency == fund_currency:
        return ledger_balance
    from cacao_accounting.document_flow.currency_resolver import (
        CurrencyResolverError,
        convert_currency_amount,
    )

    try:
        converted = convert_currency_amount(ledger_balance, ledger_currency, fund_currency, as_of_date or date.today())
    except CurrencyResolverError as exc:
        raise PostingError(str(exc)) from exc
    return quantize_currency_amount(converted, fund_currency)


def petty_cash_ledger_balance_in_fund_currency(petty_cash: PettyCashAccount, as_of_date: date | None = None) -> Decimal | None:
    """Devuelve el saldo GL expresado en la moneda del fondo.

    Sin tasa disponible o sin libro activo protagonista devuelve ``None`` para
    que la presentaci?n informe el faltante en lugar de fallar o inventar saldo.
    """
    from cacao_accounting.ledger_queries import PrimaryLedgerUnavailableError

    try:
        ledger_balance = petty_cash_ledger_balance(petty_cash, as_of_date)
        return _petty_cash_ledger_balance_in_fund_currency(petty_cash, ledger_balance, as_of_date)
    except (PostingError, PrimaryLedgerUnavailableError, CurrencyPrecisionError):
        return None


def _existing_petty_cash_reconciliation(
    company: str, petty_cash_id: str, reconciliation_date
) -> PettyCashReconciliation | None:
    """Devuelve la conciliación existente para caja y fecha, si la hay."""
    return database.session.execute(
        database.select(PettyCashReconciliation).filter_by(
            company=company, petty_cash_id=petty_cash_id, reconciliation_date=reconciliation_date
        )
    ).scalar_one_or_none()


def _save_petty_cash_denominations(
    reconciliation: PettyCashReconciliation,
    denominations: Sequence[tuple[Decimal, int]] | None,
    currency: str,
) -> None:
    """Reemplaza el desglose del arqueo validando que sume el efectivo contado."""
    if denominations is None:
        return
    from cacao_accounting.database import PettyCashReconciliationDenomination

    database.session.execute(
        database.delete(PettyCashReconciliationDenomination).where(
            PettyCashReconciliationDenomination.reconciliation_id == reconciliation.id
        )
    )
    if not denominations:
        return
    total = Decimal("0")
    seen: set[Decimal] = set()
    for raw_value, raw_quantity in denominations:
        value = Decimal(str(raw_value or 0))
        quantity = int(raw_quantity or 0)
        if quantity <= 0:
            continue
        if value <= 0 or value in seen:
            raise ValueError(_("Las denominaciones deben ser positivas y no repetirse."))
        seen.add(value)
        amount = quantize_currency_amount(value * quantity, currency)
        total += amount
        database.session.add(
            PettyCashReconciliationDenomination(
                reconciliation_id=reconciliation.id,
                denomination=value,
                quantity=quantity,
                amount=amount,
            )
        )
    if total != Decimal(str(reconciliation.counted_cash or 0)):
        raise ValueError(_("El desglose de denominaciones debe sumar el efectivo contado."))


def create_petty_cash_reconciliation(
    *,
    company: str,
    petty_cash_id: str,
    reconciliation_date,
    counted_cash: Decimal,
    explanation: str | None = None,
    denominations: Sequence[tuple[Decimal, int]] | None = None,
) -> PettyCashReconciliation:
    """Crea una conciliacion en borrador sin generar asientos contables."""
    fund = _validate_petty_cash_fund(petty_cash_id, company)
    if counted_cash is None or counted_cash < 0:
        raise ValueError(_("El efectivo contado debe ser un importe no negativo."))
    lock_default_scope("petty_cash_reconciliation", company, petty_cash_id, str(reconciliation_date))
    duplicate = _existing_petty_cash_reconciliation(company, petty_cash_id, reconciliation_date)
    if duplicate:
        raise ValueError(_(YA_EXISTE_UNA_CONCILIACION_PARA_ESA_CAJA_Y_FECHA))
    derived = _petty_cash_reconciliation_derived_values(fund, reconciliation_date)
    open_vouchers = derived["open_vouchers"]
    expected_cash = derived["expected_cash"]
    currency = fund.currency or _company_currency(company)
    # Los importes del conteo manual se persisten en Numeric(20, 8): se ajustan
    # a la precisión de la moneda del fondo antes de derivar explicado/diferencia.
    counted_cash = quantize_currency_amount(counted_cash, currency)
    explained_amount = quantize_currency_amount(counted_cash + open_vouchers, currency)
    reconciliation = PettyCashReconciliation(
        company=company,
        petty_cash_id=petty_cash_id,
        posting_date=reconciliation_date,
        reconciliation_date=reconciliation_date,
        ledger_balance=derived["ledger_balance"],
        open_vouchers=open_vouchers,
        expected_cash=expected_cash,
        counted_cash=counted_cash,
        explained_amount=explained_amount,
        difference=quantize_currency_amount(counted_cash - expected_cash, currency),
        explanation=explanation or None,
        status="borrador",
        docstatus=0,
        transaction_currency=currency,
    )
    try:
        database.session.add(reconciliation)
        database.session.flush()
        try:
            assign_document_identifier(
                document=reconciliation,
                entity_type="petty_cash_reconciliation",
                posting_date_raw=reconciliation_date,
                naming_series_id=None,
            )
        except IdentifierConfigurationError:  # pragma: no cover - numeracion opcional
            pass
        try:
            _save_petty_cash_denominations(reconciliation, denominations, currency)
        except ValueError:
            database.session.rollback()
            raise
        database.session.commit()
    except IntegrityError as exc:
        database.session.rollback()
        raise ValueError(_(YA_EXISTE_UNA_CONCILIACION_PARA_ESA_CAJA_Y_FECHA)) from exc
    return reconciliation


def update_petty_cash_reconciliation(
    *,
    reconciliation: PettyCashReconciliation,
    reconciliation_date,
    counted_cash: Decimal,
    explanation: str | None = None,
    denominations: Sequence[tuple[Decimal, int]] | None = None,
) -> PettyCashReconciliation:
    """Actualiza un borrador de conciliacion recomputando sus campos derivados.

    La edicion recalcula saldo de GL, vales abiertos, gastos pendientes, efectivo
    esperado, importe explicado y diferencia para la nueva fecha y conteo antes
    del commit, evitando que un borrador conserve cifras desactualizadas.
    """
    if reconciliation.status != "borrador":
        raise ValueError(_("Solo se puede editar una conciliación en borrador."))
    if counted_cash is None or counted_cash < 0:
        raise ValueError(_("El efectivo contado debe ser un importe no negativo."))
    fund = _validate_petty_cash_fund(reconciliation.petty_cash_id, reconciliation.company)
    duplicate = database.session.execute(
        database.select(PettyCashReconciliation).filter(
            PettyCashReconciliation.company == reconciliation.company,
            PettyCashReconciliation.petty_cash_id == reconciliation.petty_cash_id,
            PettyCashReconciliation.reconciliation_date == reconciliation_date,
            PettyCashReconciliation.id != reconciliation.id,
        )
    ).scalar_one_or_none()
    if duplicate:
        raise ValueError(_(YA_EXISTE_UNA_CONCILIACION_PARA_ESA_CAJA_Y_FECHA))
    derived = _petty_cash_reconciliation_derived_values(fund, reconciliation_date)
    open_vouchers = derived["open_vouchers"]
    expected_cash = derived["expected_cash"]
    explained_amount = counted_cash + open_vouchers
    reconciliation.posting_date = reconciliation_date
    reconciliation.reconciliation_date = reconciliation_date
    reconciliation.ledger_balance = derived["ledger_balance"]
    reconciliation.open_vouchers = open_vouchers
    reconciliation.expected_cash = expected_cash
    reconciliation.counted_cash = counted_cash
    reconciliation.explained_amount = explained_amount
    reconciliation.difference = counted_cash - expected_cash
    reconciliation.explanation = explanation or None
    try:
        _save_petty_cash_denominations(
            reconciliation,
            denominations,
            reconciliation.transaction_currency or fund.currency or _company_currency(str(fund.company)),
        )
    except ValueError:
        database.session.rollback()
        raise
    database.session.commit()
    return reconciliation


def _lock_row_for_transition(model: Any, record_id: str) -> Any:
    """Bloquea y refresca una fila persistida antes de validar su transicion de estado.

    Aplica el mismo patron de ``_lock_document_for_transition`` (posting_service):
    en PostgreSQL ``FOR UPDATE`` serializa escritores concurrentes; SQLite
    ignora la clausula y conserva la semantica de un usuario en modo desktop.
    ``populate_existing`` obliga a reflcar la fila comprometida para que la
    guardia posterior sea una transicion condicional real y no lea el estado
    obsoleto de una instancia ya presente en el identity map.
    """
    locked = database.session.execute(
        database.select(model).where(model.id == record_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked is None:
        raise ValueError(_("El documento no existe."))
    return locked


def _authorize_petty_cash_replenishment(
    replenishment: PettyCashReplenishment,
    actor_id: str | None,
) -> None:
    """Require company approval authority and configured separation of duties."""
    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.approval_policy import authorized
    from cacao_accounting.database import User

    company = replenishment.company or ""
    actor = database.session.get(User, actor_id) if actor_id else None
    if not actor or not authorized(actor, company, "cash", action="approve"):
        raise ValueError(_("Se requiere autorización de Caja Chica para aprobar el movimiento."))

    if not ApprovalEngine.requires_different_approver(company):
        return
    if not replenishment.requested_by:
        raise ValueError(_("La solicitud no identifica quién la preparó para aplicar la separación de funciones."))
    if str(replenishment.requested_by) == str(actor.id):
        raise ValueError(_("El movimiento requiere aprobación de una persona distinta de quien lo solicitó."))


def _begin_sqlite_write_transaction() -> None:
    """Reserve SQLite's writer before a serialized cash transition reads state."""
    if database.engine.dialect.name == "sqlite":
        connection = database.session.connection()
        raw_connection = connection.connection.driver_connection
        if raw_connection is not None and not raw_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")


def reconcile_petty_cash(reconciliation: PettyCashReconciliation, *, actor_id: str | None = None):
    """Confirma una conciliación recalculando sus cifras al corte."""
    reconciliation = cast(PettyCashReconciliation, _lock_row_for_transition(PettyCashReconciliation, reconciliation.id))
    if reconciliation.status != "borrador":
        raise ValueError(_("Solo se puede conciliar un documento en borrador."))
    # #1230: los movimientos pueden cambiar desde que se creó el borrador; se
    # recalculan los derivados al corte antes de fijar la conciliación.
    fund = _validate_petty_cash_fund(reconciliation.petty_cash_id, reconciliation.company)
    derived = _petty_cash_reconciliation_derived_values(fund, reconciliation.reconciliation_date)
    open_vouchers = derived["open_vouchers"]
    expected_cash = derived["expected_cash"]
    counted_cash = Decimal(str(reconciliation.counted_cash or 0))
    reconciliation.ledger_balance = derived["ledger_balance"]
    reconciliation.open_vouchers = open_vouchers
    reconciliation.expected_cash = expected_cash
    reconciliation.explained_amount = counted_cash + open_vouchers
    reconciliation.difference = counted_cash - expected_cash
    if reconciliation.difference and not (reconciliation.explanation or "").strip():
        raise ValueError(_("Una diferencia de caja requiere una explicacion."))
    reconciliation.status = "conciliado"
    reconciliation.docstatus = 1
    reconciliation.reconciled_by = actor_id
    database.session.commit()
    return reconciliation


def post_petty_cash_reconciliation_adjustment(
    reconciliation: PettyCashReconciliation,
    *,
    adjustment_account_code: str,
    cost_center_code: str | None = None,
    actor_id: str | None = None,
) -> ComprobanteContable:
    """Postea un ajuste y revierte la transacción ante cualquier error."""
    try:
        _begin_sqlite_write_transaction()
        locked_reconciliation = cast(
            PettyCashReconciliation, _lock_row_for_transition(PettyCashReconciliation, reconciliation.id)
        )
        return _post_locked_petty_cash_reconciliation_adjustment(
            locked_reconciliation,
            adjustment_account_code=adjustment_account_code,
            cost_center_code=cost_center_code,
            actor_id=actor_id,
        )
    except Exception:
        database.session.rollback()
        raise


def _post_locked_petty_cash_reconciliation_adjustment(
    reconciliation: PettyCashReconciliation,
    *,
    adjustment_account_code: str,
    cost_center_code: str | None = None,
    actor_id: str | None = None,
) -> ComprobanteContable:
    """Registra explicitamente el sobrante o faltante de una conciliacion."""
    if reconciliation.status != "conciliado":
        raise ValueError(_("La conciliación debe estar conciliada antes de registrar el ajuste."))
    if not reconciliation.difference:
        raise ValueError(_("La conciliación no tiene diferencia que ajustar."))
    if reconciliation.adjustment_journal_id:
        raise ValueError(_("La diferencia de esta conciliación ya fue ajustada."))
    account = _validate_petty_cash_expense_account(reconciliation.company or "", adjustment_account_code)
    if not account.code:
        raise ValueError(_("La cuenta de ajuste seleccionada no es valida."))
    petty_cash = _validate_petty_cash_fund(reconciliation.petty_cash_id, reconciliation.company)
    petty_cash_code = _petty_cash_gl_account_code(petty_cash)
    amount = abs(Decimal(str(reconciliation.difference)))
    if reconciliation.difference > 0:
        debit_code, credit_code = petty_cash_code, adjustment_account_code
    else:
        debit_code, credit_code = adjustment_account_code, petty_cash_code
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, create_journal_draft, submit_journal

    payload = {
        "company": reconciliation.company,
        "posting_date": reconciliation.reconciliation_date.isoformat(),
        "reference": reconciliation.document_no or "",
        "memo": "Ajuste de diferencia de Caja Chica",
        "transaction_currency": petty_cash.currency or _company_currency(reconciliation.company or ""),
        "lines": [
            {
                "order": 1,
                "account": debit_code,
                "cost_center": cost_center_code or "",
                "debit": str(amount),
                "credit": "",
                "remarks": "Diferencia de Caja Chica",
            },
            {
                "order": 2,
                "account": credit_code,
                "cost_center": cost_center_code or "",
                "debit": "",
                "credit": str(amount),
                "remarks": "Diferencia de Caja Chica",
            },
        ],
    }
    try:
        journal = create_journal_draft(payload, user_id=actor_id or "", commit=False)
        submit_journal(journal.id, commit=False, user_id=actor_id or "")
        # Reserva condicional: solo el primer escritor publica el ajuste.
        from cacao_accounting.internal_control_service import petty_cash_reconciliation_adjustment

        with petty_cash_reconciliation_adjustment(reconciliation, str(journal.id), str(account.id)):
            resultado = database.session.execute(
                database.update(PettyCashReconciliation)
                .where(
                    PettyCashReconciliation.id == reconciliation.id,
                    PettyCashReconciliation.adjustment_journal_id.is_(None),
                )
                .values(adjustment_account_id=account.id, adjustment_journal_id=str(journal.id))
            )
        actualizado = int(getattr(resultado, "rowcount", 0) or 0)
        if actualizado != 1:
            database.session.rollback()
            raise ValueError(_("La diferencia de esta conciliación ya fue ajustada."))
        database.session.commit()
    except JournalValidationError as exc:
        database.session.rollback()
        raise ValueError(str(exc)) from exc
    except ValueError:
        database.session.rollback()
        raise
    except Exception:
        database.session.rollback()
        raise
    return journal


def petty_cash_replenishment_expenses(replenishment: PettyCashReplenishment) -> list[PettyCashExpense]:
    """Lista los gastos posteados asociados a una solicitud de reposicion."""
    relation_exists = (
        database.select(PettyCashReplenishmentExpense.id)
        .where(
            PettyCashReplenishmentExpense.petty_cash_expense_id == PettyCashExpense.id,
            PettyCashReplenishmentExpense.petty_cash_replenishment_id == replenishment.id,
        )
        .exists()
    )
    return list(
        database.session.execute(
            database.select(PettyCashExpense)
            .where(
                PettyCashExpense.petty_cash_id == replenishment.petty_cash_id,
                PettyCashExpense.docstatus == 1,
                database.or_(PettyCashExpense.replenishment_id == replenishment.id, relation_exists),
            )
            .order_by(PettyCashExpense.posting_date, PettyCashExpense.document_no)
        ).scalars()
    )


def _petty_cash_fund_in_cash_scope(petty_cash_id: str) -> bool:
    """Indica si el fondo pertenece al alcance de Caja del usuario actual.

    El servicio es reutilizable fuera de la ruta de reposición (#1322), por lo
    que el alcance se valida también aquí. Fuera de una sesión autenticada
    (scripts o tareas internas) no se restringe.
    """
    try:
        authenticated = bool(current_user and current_user.is_authenticated)
    except Exception:  # pragma: no cover - fuera de request context
        return True
    if not authenticated:
        return True
    fund = database.session.get(PettyCashAccount, petty_cash_id)
    if fund is None:
        return False
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("cash"), usuario=current_user.id)
    return bool(permissions.consultar and permissions.tiene_acceso_compania(fund.company))


def petty_cash_expenses_available_for_replenishment(petty_cash_id: str, as_of_date=None) -> list[PettyCashExpense]:
    """Lista gastos posteados que aun no han sido incluidos en una reposicion.

    Un fondo fuera del alcance de Caja devuelve una lista vacía, igual que la
    ruta de reposición rechaza el identificador antes de renderizar los gastos.
    """
    if not _petty_cash_fund_in_cash_scope(petty_cash_id):
        return []
    query = database.select(PettyCashExpense).where(
        PettyCashExpense.petty_cash_id == petty_cash_id,
        PettyCashExpense.docstatus == 1,
        ~_petty_cash_expense_reserved(as_of_date),
    )
    if as_of_date is not None:
        query = query.filter(PettyCashExpense.posting_date <= as_of_date)
    return list(
        database.session.execute(query.order_by(PettyCashExpense.posting_date, PettyCashExpense.document_no)).scalars()
    )


def _validate_petty_cash_cycle(fund: PettyCashAccount, transaction_type: str) -> None:
    """Prevent duplicate pending boundary movements and invalid open/close order."""
    pending = database.session.execute(
        database.select(PettyCashReplenishment.id)
        .where(
            PettyCashReplenishment.petty_cash_id == fund.id,
            PettyCashReplenishment.transaction_type.in_(("opening", "closing")),
            PettyCashReplenishment.status.in_(("borrador", "solicitado", "aprobado")),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if pending is not None:
        raise ValueError(_("La caja chica ya tiene una apertura o cierre pendiente."))
    if transaction_type in {"opening", "closing"}:
        pending_replenishment = database.session.execute(
            database.select(PettyCashReplenishment.id)
            .where(
                PettyCashReplenishment.petty_cash_id == fund.id,
                PettyCashReplenishment.transaction_type == "replenishment",
                PettyCashReplenishment.status.in_(("borrador", "solicitado", "aprobado")),
            )
            .with_for_update()
        ).scalar_one_or_none()
        if pending_replenishment is not None:
            raise ValueError(_("Complete o cancele los reembolsos pendientes antes de abrir o cerrar la caja."))
    latest = database.session.execute(
        database.select(PettyCashReplenishment)
        .where(
            PettyCashReplenishment.petty_cash_id == fund.id,
            PettyCashReplenishment.transaction_type.in_(("opening", "closing")),
            PettyCashReplenishment.status.in_(("abierto", "cerrado")),
        )
        .order_by(PettyCashReplenishment.request_date.desc(), PettyCashReplenishment.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if transaction_type == "opening" and latest is not None and latest.transaction_type != "closing":
        raise ValueError(_("La caja chica ya tiene una apertura vigente."))
    if transaction_type == "closing" and latest is not None and latest.transaction_type != "opening":
        raise ValueError(_("La caja chica no tiene una apertura vigente para cerrar."))


def _validate_petty_cash_replenishment_expenses(
    ids: list[str], company: str, petty_cash_id: str, request_date: date
) -> list[PettyCashExpense]:
    """Lock and validate expense evidence reserved by a replenishment request."""
    if not ids:
        raise ValueError(_("Seleccione al menos un gasto para reponer."))
    expenses = list(
        database.session.execute(
            database.select(PettyCashExpense)
            .filter(PettyCashExpense.id.in_(ids))
            .order_by(PettyCashExpense.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )
    associated_ids = set(
        database.session.execute(
            database.select(PettyCashReplenishmentExpense.petty_cash_expense_id)
            .join(
                PettyCashReplenishment,
                PettyCashReplenishment.id == PettyCashReplenishmentExpense.petty_cash_replenishment_id,
            )
            .where(
                PettyCashReplenishmentExpense.petty_cash_expense_id.in_(ids),
                PettyCashReplenishment.status != "cancelado",
            )
            .with_for_update()
        ).scalars()
    )
    legacy_associated_ids = set(
        database.session.execute(
            database.select(PettyCashExpense.id)
            .join(PettyCashReplenishment, PettyCashReplenishment.id == PettyCashExpense.replenishment_id)
            .where(PettyCashExpense.id.in_(ids), PettyCashReplenishment.status != "cancelado")
            .with_for_update()
        ).scalars()
    )
    if len(expenses) != len(ids) or any(
        expense.company != company
        or expense.petty_cash_id != petty_cash_id
        or expense.docstatus != 1
        or expense.id in associated_ids
        or expense.id in legacy_associated_ids
        for expense in expenses
    ):
        raise ValueError(_("Uno o más gastos no están disponibles para reposición."))
    if any(expense.posting_date and expense.posting_date > request_date for expense in expenses):
        raise ValueError(_("La fecha de la reposición no puede ser anterior a la fecha del gasto."))
    return expenses


def _petty_cash_boundary_amount(fund: PettyCashAccount, transaction_type: str, request_date: date) -> Decimal:
    """Resolve the opening float or reconciled cash amount for a fund boundary movement."""
    if transaction_type == "opening":
        amount = Decimal(str(fund.float_amount or 0))
        if amount <= 0:
            raise ValueError(_("El importe autorizado de la caja chica debe ser mayor a cero para abrirla."))
        return amount
    reconciliation = database.session.execute(
        database.select(PettyCashReconciliation)
        .where(
            PettyCashReconciliation.petty_cash_id == fund.id,
            PettyCashReconciliation.company == fund.company,
            PettyCashReconciliation.reconciliation_date == request_date,
            PettyCashReconciliation.status == "conciliado",
            PettyCashReconciliation.docstatus == 1,
        )
        .order_by(PettyCashReconciliation.id.desc())
        .limit(1)
        .with_for_update()
    ).scalar_one_or_none()
    if reconciliation is None:
        raise ValueError(_("El cierre requiere una conciliación aprobada en la fecha del cierre."))
    current = _petty_cash_reconciliation_derived_values(fund, request_date)
    amount = Decimal(str(reconciliation.counted_cash or 0))
    if current["open_vouchers"] != 0:
        raise ValueError(_("Liquide o cancele los vales abiertos antes de cerrar la caja chica."))
    if amount <= 0 or amount != current["expected_cash"]:
        raise ValueError(_("La conciliación vigente debe cuadrar con el efectivo contado antes del cierre."))
    if current["pending_expenses"] != 0:
        raise ValueError(_("Complete o cancele los gastos pendientes antes de cerrar la caja chica."))
    return amount


def _petty_cash_fund_increase(
    fund: PettyCashAccount,
    selected_expenses_total: Decimal,
    request_date: date,
) -> Decimal:
    """Calcula el incremento permanente necesario para llegar al fondo autorizado.

    El saldo del fondo se mide como efectivo esperado más vales abiertos, que
    es exactamente el ``ledger_balance``: el vale entregado sigue formando
    parte del fondo y no es un déficit que deba reponerse (#2808). Se
    descuentan los gastos seleccionados y las solicitudes de reposición aún
    vigentes para no reponer dos veces el mismo importe. Si el incremento se
    paga con gastos pendientes sin seleccionar, esos gastos podrían reponerse
    después otra vez, por lo que se exige seleccionarlos todos.
    """
    from cacao_accounting.ledger_queries import PrimaryLedgerUnavailableError

    try:
        derived = _petty_cash_reconciliation_derived_values(fund, request_date)
    except PrimaryLedgerUnavailableError:
        # Sin libro activo no hay saldo contable que comparar; se conserva el
        # comportamiento histórico de registrar únicamente los gastos elegidos.
        return Decimal("0")
    pending_replenishments = Decimal(
        str(
            database.session.execute(
                database.select(database.func.coalesce(database.func.sum(PettyCashReplenishment.amount), 0)).where(
                    PettyCashReplenishment.petty_cash_id == fund.id,
                    PettyCashReplenishment.status.in_(("borrador", "solicitado", "aprobado")),
                )
            ).scalar()
            or 0
        )
    )
    available = (
        Decimal(str(fund.float_amount or 0)) - derived["ledger_balance"] - selected_expenses_total - pending_replenishments
    )
    if available <= 0:
        return Decimal("0")
    if derived["pending_expenses"] > selected_expenses_total:
        raise ValueError(_("Seleccione todos los gastos pendientes antes de incrementar el fondo."))
    return quantize_currency_amount(available, petty_cash_fund_currency(fund))


def _petty_cash_movement_amount(
    fund: PettyCashAccount,
    transaction_type: str,
    ids: list[str],
    company: str,
    petty_cash_id: str,
    request_date: date,
) -> tuple[list[PettyCashExpense], Decimal]:
    """Resuelve los gastos vinculados y el importe de una reposición o frontera."""
    if transaction_type == "replenishment":
        expenses = _validate_petty_cash_replenishment_expenses(ids, company, petty_cash_id, request_date) if ids else []
        selected_total = sum(
            (
                Decimal(str(expense.net_cash_amount if expense.net_cash_amount is not None else expense.amount or 0))
                for expense in expenses
            ),
            Decimal("0"),
        )
        fund_increase = _petty_cash_fund_increase(fund, selected_total, request_date)
        if not expenses and fund_increase <= 0:
            raise ValueError(_("Seleccione al menos un gasto para reponer."))
        return expenses, selected_total + fund_increase
    if ids:
        raise ValueError(_("La apertura y el cierre no pueden incluir gastos de reposición."))
    return [], _petty_cash_boundary_amount(fund, transaction_type, request_date)


def create_petty_cash_replenishment(
    *,
    company: str,
    petty_cash_id: str,
    expense_ids: list[str],
    request_date,
    transaction_type: str = "replenishment",
    notes: str | None = None,
    actor_id: str | None = None,
    naming_series_id: str | None = None,
) -> PettyCashReplenishment:
    """Create a bank-funded petty-cash opening, replenishment, or closing request."""
    if transaction_type not in {"opening", "replenishment", "closing"}:
        raise ValueError(_("El tipo de transacción de caja chica no es válido."))
    request_date = parse_posting_date(request_date)
    _begin_sqlite_write_transaction()
    fund = database.session.execute(
        database.select(PettyCashAccount).where(PettyCashAccount.id == petty_cash_id).with_for_update()
    ).scalar_one_or_none()
    if fund is None or fund.company != company:
        raise ValueError(_("La caja chica seleccionada no pertenece a la compañía indicada."))
    if not fund.is_active and transaction_type != "opening":
        raise ValueError(_("La caja chica seleccionada no está activa."))
    _validate_petty_cash_cycle(fund, transaction_type)
    # #1992: validar la serie elegida antes de otras comprobaciones, para
    # rechazar una serie ajena/inactiva con su propio error.
    if naming_series_id:
        _validate_naming_series_default(
            company=company,
            naming_series_id=naming_series_id,
            entity_type="petty_cash_replenishment",
            error_prefix="La serie de la reposición",
            entity_type_error="La serie seleccionada debe ser para reposiciones de caja chica.",
        )
    ids = list(dict.fromkeys(str(item) for item in expense_ids if item))
    expenses, amount = _petty_cash_movement_amount(fund, transaction_type, ids, company, petty_cash_id, request_date)
    replenishment = PettyCashReplenishment(
        company=company,
        petty_cash_id=petty_cash_id,
        transaction_type=transaction_type,
        request_date=request_date,
        posting_date=request_date,
        amount=amount,
        notes=notes or None,
        requested_by=actor_id,
        status="borrador",
        docstatus=0,
        transaction_currency=fund.currency or _company_currency(company),
        naming_series_id=naming_series_id,
    )
    try:
        database.session.add(replenishment)
        database.session.flush()
        associations = [
            PettyCashReplenishmentExpense(
                company=company,
                petty_cash_replenishment_id=replenishment.id,
                petty_cash_expense_id=expense.id,
            )
            for expense in expenses
        ]
        if associations:
            from cacao_accounting.internal_control_service import petty_cash_replenishment_association

            with petty_cash_replenishment_association(*associations):
                database.session.add_all(associations)
                database.session.flush()
        try:
            assign_document_identifier(
                document=replenishment,
                entity_type="petty_cash_replenishment",
                posting_date_raw=request_date,
                naming_series_id=naming_series_id,
            )
        except IdentifierConfigurationError:  # pragma: no cover - numeracion opcional
            pass
        database.session.commit()
    except Exception:
        database.session.rollback()
        raise
    return replenishment


def set_petty_cash_replenishment_status(
    replenishment: PettyCashReplenishment, new_status: str, *, actor_id: str | None = None
) -> PettyCashReplenishment:
    """Advance or cancel a petty-cash movement without changing posted expenses."""
    _begin_sqlite_write_transaction()
    replenishment = cast(PettyCashReplenishment, _lock_row_for_transition(PettyCashReplenishment, replenishment.id))
    current = replenishment.status or "borrador"
    transitions = {"borrador": {"solicitado", "cancelado"}, "solicitado": {"aprobado"}}
    if new_status not in transitions.get(current, set()):
        message = (
            _("Transición de reposición no válida: %(current)s -> %(new_status)s")
            if (replenishment.transaction_type or "replenishment") == "replenishment"
            else _("Transición de caja chica no válida: %(current)s -> %(new_status)s")
        )
        raise ValueError(message % {"current": current, "new_status": new_status})
    if new_status == "aprobado":
        _authorize_petty_cash_replenishment(replenishment, actor_id)
    if new_status == "cancelado":
        database.session.execute(
            database.select(PettyCashExpense.id)
            .outerjoin(
                PettyCashReplenishmentExpense,
                PettyCashReplenishmentExpense.petty_cash_expense_id == PettyCashExpense.id,
            )
            .where(
                database.or_(
                    PettyCashExpense.replenishment_id == replenishment.id,
                    PettyCashReplenishmentExpense.petty_cash_replenishment_id == replenishment.id,
                )
            )
            .order_by(PettyCashExpense.id)
            .with_for_update()
        ).scalars().all()
    from cacao_accounting.internal_control_service import petty_cash_replenishment_transition

    with petty_cash_replenishment_transition(replenishment):
        replenishment.status = new_status
        if new_status == "solicitado":
            replenishment.docstatus = 1
        elif new_status == "aprobado":
            replenishment.approved_by = actor_id
        elif new_status == "cancelado":
            replenishment.cancelled_by = actor_id
        database.session.commit()
    return replenishment


def _petty_cash_replenishment_bank_amount(
    fund_amount: Decimal,
    fund_currency: str,
    bank_currency: str,
    base_currency: str | None,
    posting_date,
) -> tuple[Decimal, Decimal]:
    """Convierte el importe del fondo a la moneda del banco y su tasa a la base."""
    from cacao_accounting.document_flow.currency_resolver import (
        CurrencyResolverError,
        convert_currency_amount_via_base,
        resolve_conversion_rate,
    )

    if not base_currency:
        raise ValueError(_("La compañía no tiene una moneda funcional configurada."))
    if not bank_currency:
        raise ValueError(_(LA_CUENTA_BANCARIA_SELECCIONADA_NO_TIENE_MONEDA_))
    try:
        bank_rate = (
            resolve_conversion_rate(bank_currency, base_currency, posting_date)
            if bank_currency != base_currency
            else Decimal("1")
        )
        converted_amount = convert_currency_amount_via_base(
            fund_amount,
            fund_currency,
            bank_currency,
            base_currency,
            posting_date,
        )
    except CurrencyResolverError as exc:
        raise ValueError(str(exc)) from exc
    try:
        bank_amount = quantize_currency_amount(converted_amount, bank_currency)
    except CurrencyPrecisionError as exc:
        raise ValueError(_("La moneda del banco requiere precisión decimal configurada.")) from exc
    return bank_amount, bank_rate


def _validate_petty_cash_bank_target(
    replenishment: PettyCashReplenishment,
    transaction_type: str,
    bank_account_id: str,
    valuation_date: date | None = None,
) -> tuple[PettyCashAccount, BankAccount, Decimal, Decimal, str | None]:
    """Validate the fund and bank, then resolve the amount in bank currency."""
    fund = _validate_petty_cash_fund(
        replenishment.petty_cash_id,
        replenishment.company,
        allow_inactive=transaction_type == "opening",
    )
    if transaction_type == "closing":
        if not fund.is_active:
            raise ValueError(_("La caja chica ya está cerrada."))
        closing_amount = _petty_cash_boundary_amount(fund, transaction_type, replenishment.request_date)
        if Decimal(str(replenishment.amount or 0)) != closing_amount:
            raise ValueError(_("El efectivo conciliado cambió; vuelva a crear la solicitud de cierre."))
    bank = database.session.get(BankAccount, bank_account_id)
    if not bank or bank.company != replenishment.company or not bank.is_active:
        raise ValueError(_("La cuenta bancaria seleccionada no es valida para la compañía."))
    fund_currency = fund.currency or _company_currency(replenishment.company or "")
    if not bank.currency:
        raise ValueError(_(LA_CUENTA_BANCARIA_SELECCIONADA_NO_TIENE_MONEDA_))
    bank_gl_account = database.session.get(Accounts, bank.gl_account_id) if bank.gl_account_id else None
    if not bank_gl_account:
        raise ValueError(_("La cuenta bancaria no tiene cuenta contable asociada."))
    base_currency = _payment_base_currency(replenishment.company)
    bank_amount, exchange_rate = _petty_cash_replenishment_bank_amount(
        replenishment.amount,
        fund_currency,
        bank.currency,
        base_currency,
        valuation_date or replenishment.request_date,
    )
    return fund, bank, bank_amount, exchange_rate, base_currency


def _normalize_petty_cash_payment_mode(mode_of_payment: str | None) -> str:
    """Normaliza la forma de pago de un movimiento bancario de caja chica.

    Conserva ``transferencia`` como valor histórico por defecto y acepta los
    alias ``transfer``, ``cheque`` y ``check``. Cualquier otro valor se rechaza
    para no registrar un medio de pago no operativo.
    """
    raw = (mode_of_payment or "").strip().lower()
    if raw in {"", "transferencia", "transfer"}:
        return "transferencia"
    if raw in {"cheque", "check"}:
        return "check"
    raise ValueError(_("La forma de pago seleccionada no es válida."))


def _resolve_petty_cash_payment_numbering(
    payment: PaymentEntry,
    payment_mode: str,
    *,
    external_counter_id: str | None,
    external_number: str | None,
    naming_series_id: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Resuelve serie, chequera y número de cheque de un movimiento de caja chica."""
    resolved_series_id, resolved_counter_id = _resolve_payment_numbering(
        {
            "naming_series_id": (str(naming_series_id or "").strip()) or None,
            "external_counter_id": (str(external_counter_id or "").strip()) or None,
        },
        payment,
        payment_mode,
    )
    if payment_mode != "check":
        return resolved_series_id, None, None
    if not resolved_counter_id:
        raise ValueError(_("Seleccione una chequera activa para emitir el cheque de caja chica."))
    resolved_number = (str(external_number or "").strip()) or None
    return resolved_series_id, resolved_counter_id, resolved_number


def _build_petty_cash_bank_payment(
    replenishment: PettyCashReplenishment,
    fund: PettyCashAccount,
    bank: BankAccount,
    bank_amount: Decimal,
    exchange_rate: Decimal,
    base_currency: str | None,
    transaction_type: str,
    posting_date: date,
    payment_mode: str,
) -> PaymentEntry:
    """Construye la nota bancaria (débito/crédito) del movimiento de caja chica."""
    is_closing = transaction_type == "closing"
    payment_type = "credit_note" if is_closing else "debit_note"
    payment = PaymentEntry(
        payment_type=payment_type,
        company=replenishment.company,
        bank_account_id=bank.id,
        currency=bank.currency,
        transaction_currency=bank.currency,
        base_currency=base_currency,
        exchange_rate=quantize_exchange_rate(exchange_rate) if exchange_rate else exchange_rate,
        paid_amount=Decimal("0") if is_closing else bank_amount,
        received_amount=bank_amount if is_closing else Decimal("0"),
        unallocated_amount=bank_amount,
        paid_from_account_id=fund.account_id if is_closing else None,
        paid_to_account_id=None if is_closing else fund.account_id,
        posting_date=posting_date,
        reference_no=replenishment.document_no,
        mode_of_payment=payment_mode,
        remarks={
            "opening": _("Apertura de Caja Chica"),
            "replenishment": _("Reposición de Caja Chica"),
            "closing": _("Cierre de Caja Chica"),
        }[transaction_type],
        docstatus=0,
    )
    from cacao_accounting.document_flow.payment import update_payment_amounts

    update_payment_amounts(payment, payment_type, bank_amount)
    return payment


def _apply_petty_cash_treasury_offset(
    payment: PaymentEntry,
    fund: PettyCashAccount,
    replenishment: PettyCashReplenishment,
) -> None:
    """Fija el importe documental exacto del fondo cuando ambos usan su moneda."""
    fund_account = database.session.get(Accounts, fund.account_id) if fund.account_id else None
    uses_fund_currency = (
        (not fund_account.currency or fund_account.currency == fund.currency) if fund_account is not None else False
    )
    if payment.payment_type == "debit_note" and fund.currency and fund_account is not None and uses_fund_currency:
        # La caja chica debe recibir el importe documental exacto; el residuo de
        # cuantización entre banco y fondo se contabiliza como redondeo.
        setattr(payment, "_treasury_offset_amount", Decimal(str(replenishment.amount or 0)))


def _create_petty_cash_bank_payment(
    replenishment: PettyCashReplenishment,
    fund: PettyCashAccount,
    bank: BankAccount,
    bank_amount: Decimal,
    exchange_rate: Decimal,
    base_currency: str | None,
    transaction_type: str,
    disbursement_date: date | None = None,
    *,
    mode_of_payment: str | None = None,
    external_counter_id: str | None = None,
    external_number: str | None = None,
    naming_series_id: str | None = None,
) -> PaymentEntry:
    """Create and post the bank debit/credit note for a petty-cash movement.

    El movimiento puede fondearse por transferencia (valor histórico) o por
    cheque; en este último caso se resuelven y validan la chequera y el número
    de cheque con las mismas reglas de numeración bancaria (#2807).
    """
    is_closing = transaction_type == "closing"
    payment_mode = _normalize_petty_cash_payment_mode(mode_of_payment)
    payment = _build_petty_cash_bank_payment(
        replenishment,
        fund,
        bank,
        bank_amount,
        exchange_rate,
        base_currency,
        transaction_type,
        disbursement_date or replenishment.request_date,
        payment_mode,
    )
    resolved_series_id, resolved_counter_id, resolved_number = _resolve_petty_cash_payment_numbering(
        payment,
        payment_mode,
        external_counter_id=external_counter_id,
        external_number=external_number,
        naming_series_id=naming_series_id,
    )
    _apply_petty_cash_treasury_offset(payment, fund, replenishment)
    from cacao_accounting.contabilidad.posting_service import submit_document

    try:
        database.session.add(payment)
        database.session.flush()
        assign_document_identifier(
            document=payment,
            entity_type="bank_credit_note" if is_closing else "bank_debit_note",
            posting_date_raw=payment.posting_date,
            naming_series_id=resolved_series_id,
            external_counter_id=resolved_counter_id,
            external_number=resolved_number,
            external_context=_payment_identifier_context(payment, payment_mode),
        )
        submit_document(payment)
    except Exception as exc:
        database.session.rollback()
        if isinstance(exc, ValueError):
            raise
        raise ValueError(str(exc)) from exc
    return payment


def replenish_petty_cash(
    replenishment: PettyCashReplenishment,
    *,
    bank_account_id: str,
    actor_id: str | None = None,
    disbursement_date: date | None = None,
    mode_of_payment: str | None = None,
    external_counter_id: str | None = None,
    external_number: str | None = None,
    naming_series_id: str | None = None,
) -> PettyCashReplenishment:
    """Post the bank movement for an approved petty-cash boundary or replenishment.

    ``mode_of_payment`` acepta transferencia (predeterminada) o cheque. Para
    cheque se validan la chequera y el número de cheque; todo el movimiento es
    atómico: un error de numeración deja la solicitud aprobada sin pago, GL ni
    cambio en el fondo (#2807).
    """
    _begin_sqlite_write_transaction()
    replenishment = cast(PettyCashReplenishment, _lock_row_for_transition(PettyCashReplenishment, replenishment.id))
    transaction_type = str(replenishment.transaction_type or "replenishment")
    if replenishment.status != "aprobado":
        message = (
            _("Solo se puede reponer una solicitud aprobada.")
            if transaction_type == "replenishment"
            else _("Solo se puede registrar un movimiento de una solicitud aprobada.")
        )
        raise ValueError(message)
    if replenishment.bank_debit_note_id:
        message = (
            _("La solicitud ya fue reembolsada.")
            if transaction_type == "replenishment"
            else _("La solicitud ya tiene un movimiento bancario registrado.")
        )
        raise ValueError(message)
    if transaction_type not in {"opening", "replenishment", "closing"}:
        raise ValueError(_("El tipo de transacción de caja chica no es válido."))
    fund, bank, bank_amount, exchange_rate, base_currency = _validate_petty_cash_bank_target(
        replenishment,
        transaction_type,
        bank_account_id,
        valuation_date=disbursement_date or replenishment.request_date,
    )
    try:
        payment = _create_petty_cash_bank_payment(
            replenishment,
            fund,
            bank,
            bank_amount,
            exchange_rate,
            base_currency,
            transaction_type,
            disbursement_date,
            mode_of_payment=mode_of_payment,
            external_counter_id=external_counter_id,
            external_number=external_number,
            naming_series_id=naming_series_id,
        )
        from cacao_accounting.internal_control_service import petty_cash_replenishment_settlement

        is_closing = transaction_type == "closing"
        with petty_cash_replenishment_settlement(replenishment):
            replenishment.bank_account_id = bank.id
            replenishment.bank_debit_note_id = str(payment.id)
            replenishment.status = {"opening": "abierto", "replenishment": "reembolsado", "closing": "cerrado"}[
                transaction_type
            ]
            replenishment.replenished_by = actor_id
            if transaction_type == "opening":
                fund.is_active = True
            elif is_closing:
                fund.is_active = False
            database.session.commit()
    except Exception:
        database.session.rollback()
        raise
    return replenishment


def _resolve_bank_account_numbering_config(
    bank_account_id: str | None,
    payment_type: str | None,
) -> BankAccountNumberingConfig | None:
    """Resuelve la configuracion de numeracion para una cuenta y tipo de transaccion."""
    if not bank_account_id or not payment_type:
        return None
    return database.session.execute(
        database.select(BankAccountNumberingConfig).filter_by(
            bank_account_id=bank_account_id,
            payment_type=payment_type,
        )
    ).scalar_one_or_none()


def _warn_duplicate_payment(payment):
    """CAS-20: Alerta si existe un pago similar al mismo proveedor/cliente en ±3 días.

    Regla de negocio: solo se emite advertencia (flash warning), no se detiene
    el registro del pago. El usuario decide si confirma o cancela.
    """
    payment_type = str(payment.payment_type or "").lower()
    if payment_type == "internal_transfer":
        return
    is_outflow = payment_type in {"pay", "debit_note"}
    amount_column = PaymentEntry.paid_amount if is_outflow else PaymentEntry.received_amount
    amount = payment.paid_amount if is_outflow else payment.received_amount
    if not amount or amount <= 0:
        return
    from flask import has_request_context

    window_start = (payment.posting_date or date.today()) - timedelta(days=3)
    window_end = (payment.posting_date or date.today()) + timedelta(days=3)
    matches = (
        database.session.execute(
            database.select(PaymentEntry).filter(
                PaymentEntry.id != payment.id,
                PaymentEntry.company == payment.company,
                PaymentEntry.party_id == payment.party_id,
                PaymentEntry.docstatus == 1,
                PaymentEntry.posting_date >= window_start,
                PaymentEntry.posting_date <= window_end,
                PaymentEntry.payment_type.in_({"pay", "debit_note"} if is_outflow else {"receive", "credit_note"}),
                amount_column == amount,
                PaymentEntry.currency == payment.currency,
            )
        )
        .scalars()
        .all()
    )
    if matches and has_request_context():
        flash(
            "Ya existe un pago similar ({0}) al mismo proveedor/cliente en las ultimas dias. "
            "Verifique que no sea un pago duplicado.".format(matches[0].document_no or matches[0].id),
            "warning",
        )


def _cash_company_scope() -> tuple[bool, list[str]]:
    """Resuelve el alcance de caja como ``(sin_filtro, compañías_autorizadas)``.

    ``sin_filtro`` solo es verdadero para el administrador en Desktop, que
    conserva alcance global sobre la única compañía del despliegue.
    """
    from cacao_accounting.runtime_mode import is_desktop_mode

    module_id = obtener_id_modulo_por_nombre("cash")
    permissions = Permisos(modulo=module_id, usuario=current_user.id)
    sin_filtro = bool(permissions.administrador and is_desktop_mode())
    companies = list(permissions.obtener_companias_autorizadas()) if permissions.consultar else []
    return sin_filtro, companies


def _cash_authorized_companies() -> list[str]:
    """Return companies the current user may consult in cash management."""
    return _cash_company_scope()[1]


def _apply_cash_company_scope(base_query: Any, model: Any) -> Any:
    """Apply explicit or authorized company scope to a cash list query."""
    from cacao_accounting.runtime_mode import is_desktop_mode

    admin_global = getattr(current_user, "classification", None) == "admin" and is_desktop_mode()
    if hasattr(model, "company"):
        company = request.args.get("company")
        if company:
            exige_acceso_compania("cash", company, "consultar")
            return base_query.filter(model.company == company)
        if admin_global:
            return base_query
        companies = _cash_authorized_companies()
        if not companies:
            return base_query.where(database.false())
        return base_query.where(model.company.in_(companies))
    if hasattr(model, "bank_account_id"):
        # #1320: la compañía del movimiento bancario vive en la cuenta; el
        # alcance se resuelve por la cuenta en lugar de devolver la consulta
        # sin restricción.
        from cacao_accounting.database import BankAccount

        company_arg = request.args.get("company")
        if company_arg:
            exige_acceso_compania("cash", company_arg, "consultar")
            return base_query.where(
                model.bank_account_id.in_(database.select(BankAccount.id).where(BankAccount.company == company_arg))
            )
        if admin_global:
            return base_query
        companies = _cash_authorized_companies()
        if not companies:
            return base_query.where(database.false())
        return base_query.where(
            model.bank_account_id.in_(database.select(BankAccount.id).where(BankAccount.company.in_(companies)))
        )
    return base_query


def _cash_period_company() -> str | None:
    """Resolve the sole authorized company used by cash period filters."""
    from cacao_accounting.runtime_mode import is_desktop_mode

    period_company: str | None = request.args.get("company")
    if period_company:
        return period_company
    if getattr(current_user, "classification", None) == "admin" and is_desktop_mode():
        return None
    companies = _cash_authorized_companies()
    return companies[0] if len(companies) == 1 else period_company


def _apply_cash_period_scope(base_query: Any, model: Any) -> Any:
    """Apply accounting period filters when the cash model supports posting dates."""
    if not hasattr(model, "posting_date"):
        return base_query
    period_from = request.args.get("accounting_period_from") or request.args.get("period_from")
    period_to = request.args.get("accounting_period_to") or request.args.get("period_to")
    period_company = _cash_period_company()
    if not (period_from or period_to or period_company):
        return base_query
    return apply_period_filter(
        base_query,
        model,
        require_period_company(("cash",), current_user=current_user, default_company=period_company),
        period_from,
        period_to,
        default_when_missing=True,
    )


def _paginate_list(model, search_fields, query=None, *, include_status: bool = True):
    """Pagina un listado aplicando los filtros GET comunes."""
    base_query = query if query is not None else database.select(model)
    base_query = _apply_cash_company_scope(base_query, model)
    base_query = _apply_cash_period_scope(base_query, model)
    filtered_query = apply_list_filters(base_query, model, search_fields, include_status=include_status)
    paginated = database.paginate(
        filtered_query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    attach_period_picker(paginated, model, "cash", current_user=current_user)
    return paginated


def _bank_reconciliation_allocated_amount(transaction: BankTransaction) -> Decimal | None:
    """Get the amount allocated for a bank reconciliation match."""
    if transaction.deposit is not None and transaction.deposit > 0:
        return transaction.deposit
    return transaction.withdrawal


def _signed_bank_difference(transaction: BankTransaction, difference_amount: Decimal) -> Decimal:
    """Return the adjustment sign required by the bank transaction direction."""
    if transaction.deposit is not None and transaction.deposit > 0:
        return -abs(difference_amount)
    return abs(difference_amount)


def _submit_bank_difference_journal(
    reconciliation_id: str, transaction: BankTransaction, amount: Decimal, user_id: str
) -> Any:
    """Create and submit a bank difference journal without committing it."""
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, submit_journal

    try:
        journal = create_bank_difference_journal(
            reconciliation_id,
            amount,
            transaction_id=transaction.id,
            user_id=user_id,
        )
        from cacao_accounting.control_review_service import reviewed_bank_difference

        with reviewed_bank_difference(journal, transaction.id, amount, user_id):
            submit_journal(journal.id, commit=False, user_id=user_id)
    except (BankStatementError, JournalValidationError) as exc:
        raise BankReconciliationError(str(exc)) from exc
    return journal


def _bank_difference_gl_entry(transaction: BankTransaction, journal: Any) -> tuple[BankAccount, GLEntry]:
    """Resolve the bank account and posted GL line used by the adjustment."""
    bank_account = database.session.get(BankAccount, transaction.bank_account_id)
    if not bank_account or not bank_account.gl_account_id:
        raise BankReconciliationError(_("La transacción no tiene cuenta bancaria GL para registrar el ajuste."))
    ledger_id = primary_ledger_id(str(bank_account.company))
    bank_entry = database.session.execute(
        database.select(GLEntry)
        .filter_by(
            company=bank_account.company,
            voucher_type="journal_entry",
            voucher_id=journal.id,
            account_id=bank_account.gl_account_id,
            ledger_id=ledger_id,
            is_cancelled=False,
            is_reversal=False,
        )
        .limit(1)
    ).scalar_one_or_none()
    if bank_entry is None:
        raise BankReconciliationError(_("No se encontró la línea bancaria del ajuste contabilizado."))
    return bank_account, bank_entry


def _append_bank_difference_item(
    reconciliation_id: str,
    transaction: BankTransaction,
    difference_amount: Decimal,
    reconciliation_date: date,
    bank_entry: GLEntry,
    company: str,
) -> None:
    """Attach the posted bank adjustment to its reconciliation."""
    from cacao_accounting.bancos.reconciliation_service import _allocation_context

    context = _allocation_context(transaction, company, reconciliation_date)
    database.session.add(
        ReconciliationItem(
            reconciliation_id=reconciliation_id,
            reference_type="bank_transaction",
            reference_id=transaction.id,
            amount=difference_amount,
            allocated_amount=difference_amount,
            reconciliation_date=reconciliation_date,
            status="reconciled",
            source_type="bank_transaction",
            source_id=transaction.id,
            target_type="gl_entry",
            target_id=bank_entry.id,
            **context,
        )
    )


def _post_bank_difference_adjustment(
    reconciliation_id: str,
    transaction: BankTransaction,
    difference_amount: Decimal,
    user_id: str,
) -> None:
    """Post and attach a bank-difference journal to its reconciliation."""
    reconciliation = database.session.get(Reconciliation, reconciliation_id)
    reconciliation_date = reconciliation.recon_date if reconciliation is not None else date.today()
    journal = _submit_bank_difference_journal(
        reconciliation_id,
        transaction,
        _signed_bank_difference(transaction, difference_amount),
        user_id,
    )
    bank_account, bank_entry = _bank_difference_gl_entry(transaction, journal)
    _append_bank_difference_item(
        reconciliation_id,
        transaction,
        difference_amount,
        reconciliation_date,
        bank_entry,
        str(bank_account.company),
    )
    from cacao_accounting.internal_control_service import bank_reconciliation_transition

    try:
        with bank_reconciliation_transition(transaction):
            transaction.is_reconciled = True
            database.session.flush()
    except ValueError as exc:
        raise BankReconciliationError(str(exc)) from exc


def _validate_numbering_config_series(bank_account: BankAccount, payment_type: str, naming_series_id: str | None) -> None:
    """Valida que la serie exista, esté vigente y corresponda al tipo de pago."""
    if not naming_series_id:
        return
    series = database.session.get(NamingSeries, naming_series_id)
    if not series or series.company not in (None, bank_account.company):
        raise IdentifierConfigurationError(_("La serie de numeración no pertenece a la compañía de la cuenta bancaria."))
    if not series.is_active:
        raise IdentifierConfigurationError(_("La serie de numeración seleccionada no está activa."))
    if series.entity_type != PAYMENT_TYPE_TO_ENTITY_TYPE.get(payment_type, "payment_entry"):
        raise IdentifierConfigurationError(_("La serie de numeración no corresponde al tipo de pago."))


def _validate_numbering_config_counter(bank_account: BankAccount, external_counter_id: str | None) -> None:
    """Valida que el contador externo sea una chequera vigente de la compañía."""
    if not external_counter_id:
        return
    counter = database.session.get(ExternalCounter, external_counter_id)
    if not counter or counter.company != bank_account.company:
        raise IdentifierConfigurationError(_("La chequera no pertenece a la compañía de la cuenta bancaria."))
    if not counter.is_active:
        raise IdentifierConfigurationError(_("La chequera seleccionada no está activa."))
    if counter.counter_type != "checkbook":
        raise IdentifierConfigurationError(_("El contador externo seleccionado debe ser una chequera."))


def _validate_numbering_config_entry(
    bank_account: BankAccount, entry: Any
) -> tuple[dict[str, Any], str | None, str | None] | None:
    """Validate one bank numbering configuration entry."""
    if not isinstance(entry, dict):
        return None
    payment_type = entry.get("payment_type")
    if payment_type not in PAYMENT_TYPES:
        return None
    naming_series_id = entry.get("naming_series_id") or None
    external_counter_id = entry.get("external_counter_id") or None
    _validate_numbering_config_series(bank_account, payment_type, naming_series_id)
    if entry.get("use_external_counter"):
        _validate_numbering_config_counter(bank_account, external_counter_id)
    return entry, naming_series_id, external_counter_id


def _save_numbering_configs(bank_account: BankAccount) -> dict[str, str]:
    """Guarda las configuraciones de numeracion enviadas en el request JSON."""
    data = request.get_json(force=True) or {}
    configs = data.get("configs") if isinstance(data, dict) else None
    if not configs or not isinstance(configs, list):
        return {"status": "ok"}

    validated: list[tuple[dict[str, Any], str | None, str | None]] = []
    for entry in configs:
        result = _validate_numbering_config_entry(bank_account, entry)
        if result is not None:
            validated.append(result)

    for entry, naming_series_id, external_counter_id in validated:
        payment_type = entry["payment_type"]
        config = _get_or_create_numbering_config(bank_account.id, payment_type)
        config.naming_series_id = naming_series_id
        config.use_external_counter = bool(entry.get("use_external_counter"))
        config.external_counter_id = external_counter_id if config.use_external_counter else None

    database.session.commit()
    return {"status": "ok"}


def _get_or_create_numbering_config(bank_account_id: str, payment_type: str) -> BankAccountNumberingConfig:
    """Obtiene o crea una configuracion de numeracion para un tipo de pago."""
    config = database.session.execute(
        database.select(BankAccountNumberingConfig).filter_by(
            bank_account_id=bank_account_id,
            payment_type=payment_type,
        )
    ).scalar_one_or_none()
    if not config:
        config = BankAccountNumberingConfig(bank_account_id=bank_account_id, payment_type=payment_type)
        database.session.add(config)
    return config


def _build_numbering_config_response(bank_account: BankAccount) -> dict[str, list[dict[str, Any]]]:
    """Construye la respuesta GET con configuraciones de numeracion por tipo de pago."""
    from cacao_accounting.document_identifiers import PAYMENT_TYPE_TO_ENTITY_TYPE as ENTITY_MAP

    configs = (
        database.session.execute(
            database.select(BankAccountNumberingConfig)
            .filter_by(bank_account_id=bank_account.id)
            .order_by(BankAccountNumberingConfig.payment_type)
        )
        .scalars()
        .all()
    )

    return {"configs": [_build_single_config_entry(pt, list(configs), ENTITY_MAP) for pt in PAYMENT_TYPES]}


def _build_single_config_entry(
    payment_type: str,
    configs: list[BankAccountNumberingConfig],
    entity_map: dict[str, str],
) -> dict[str, Any]:
    """Construye un diccionario de configuracion para un tipo de pago."""
    cfg = next((c for c in configs if c.payment_type == payment_type), None)
    entity_type = entity_map.get(payment_type, "payment_entry")
    if cfg:
        return {
            "payment_type": cfg.payment_type,
            "naming_series_id": cfg.naming_series_id,
            "use_external_counter": cfg.use_external_counter,
            "external_counter_id": cfg.external_counter_id,
            "entity_type": entity_type,
        }
    return {
        "payment_type": payment_type,
        "naming_series_id": None,
        "use_external_counter": payment_type in ("pay", "receive"),
        "external_counter_id": None,
        "entity_type": entity_type,
    }


def _form_decimal(field_name: str, default: str = "0") -> Decimal:
    """Convierte un valor finito de formulario a Decimal o falla de forma controlada."""
    value = request.form.get(field_name)
    raw = value if value not in (None, "") else default
    return coerce_decimal(raw, field_name)


def _payment_reference_lines_from_form() -> list[dict]:
    """Construye las líneas de referencia desde el formulario HTTP."""
    lines: list[dict] = []
    index = 0
    while request.form.get(f"reference_id_{index}"):
        lines.append(
            {
                "reference_type": request.form.get(f"reference_type_{index}", ""),
                "reference_id": request.form.get(f"reference_id_{index}", ""),
                "allocated_amount": _form_decimal(f"allocated_amount_{index}", "0"),
            }
        )
        index += 1
    return lines


def _load_payment_reference_document(reference_type: str, reference_id: str, flow_source_type: str) -> Any:
    """Obtiene el documento real referenciado para el pago con bloqueo de fila."""
    del flow_source_type
    from cacao_accounting.document_flow.payment import payment_reference_model

    model = payment_reference_model(reference_type)
    document = database.session.get(model, reference_id, with_for_update=True)
    if not document:
        raise ValueError(_("Documento referenciado no existe."))
    return document


def _block_disputed_purchase_reconciliation(document: Any) -> None:
    """Impide pagar una factura de compra con conciliación en disputa.

    El matching 2-way/3-way solo informa pero no detiene si la conciliación
    se creó manualmente después del posting del documento; este guard cubre
    ese caso frío y mantiene el control fail-closed de S2P: sin conciliación
    en acuerdo no hay pago.
    """
    if not isinstance(document, PurchaseInvoice):
        return
    if getattr(document, "document_type", None) not in (None, "purchase_invoice"):
        return
    disputed = database.session.execute(
        database.select(PurchaseReconciliation.id).filter_by(purchase_invoice_id=document.id, status="disputed").limit(1)
    ).scalar_one_or_none()
    if disputed:
        from werkzeug.exceptions import Conflict

        raise Conflict(_("La factura tiene conciliación en disputa; resuelva el matching antes del pago."))


def _validate_payment_reference_document(
    *,
    payment: PaymentEntry,
    document: Any,
    flow_source_type: str,
) -> None:
    """Valida compañía, tercero, estado y moneda del documento referenciado.

    CAS-03: Se valida que la moneda del pago coincida con la moneda del documento
    referenciado para evitar inconsistencias contables en pagos multimoneda.
    """
    if getattr(document, "docstatus", 0) != 1:
        raise ValueError(_("El documento referenciado debe estar aprobado."))
    _block_disputed_purchase_reconciliation(document)
    if not payment.company or not document.company or payment.company != document.company:
        from werkzeug.exceptions import Conflict

        raise Conflict(_("El documento referenciado no pertenece a la misma compañía."))
    expected_party_type, expected_party_id = _reference_party_info(document)
    if payment.party_type and payment.party_type != expected_party_type:
        from werkzeug.exceptions import Conflict

        raise Conflict(_("El tercero del pago no es compatible con el documento referenciado."))
    if payment.party_id and expected_party_id and payment.party_id != expected_party_id:
        from werkzeug.exceptions import Conflict

        raise Conflict(_("El tercero del pago no coincide con el documento referenciado."))
    from cacao_accounting.document_flow.payment import _payment_type_matches_source

    if not _payment_type_matches_source(str(payment.payment_type or ""), flow_source_type):
        raise ValueError(_("El tipo de pago no corresponde con el tipo de nota referenciada."))
    document_currency = getattr(document, "transaction_currency", None) or getattr(document, "currency", None)
    _validate_document_payment_exchange_rate(document, document_currency)


def _validate_document_payment_exchange_rate(document: Any, document_currency: str | None) -> None:
    """Require a valid historical rate before settling a foreign document."""
    company = getattr(document, "company", None)
    entity = (
        database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none() if company else None
    )
    company_currency = getattr(entity, "currency", None)
    if not document_currency or not company_currency or document_currency == company_currency:
        return
    exchange_rate = getattr(document, "exchange_rate", None)
    if exchange_rate is None or Decimal(str(exchange_rate)) <= 0:
        raise ValueError(_("El documento referenciado no tiene un tipo de cambio válido para su moneda de transacción."))


def historical_conversion_rate(origin: str, destination: str, at_date: Any) -> Decimal:
    """Resuelve una tasa histórica mediante el Currency Resolver canónico."""
    from cacao_accounting.document_flow.currency_resolver import resolve_conversion_rate

    return resolve_conversion_rate(origin, destination, at_date)


def _payment_reference_rate(
    currency: str,
    company_currency: str,
    declared_rate: object,
    allocation_date: date,
) -> Decimal:
    """Obtiene la tasa hacia la moneda de la compañía para una referencia."""
    rate = Decimal(str(declared_rate or "0"))
    if currency == company_currency:
        return Decimal("1")
    if rate <= 0:
        return historical_conversion_rate(currency, company_currency, allocation_date)
    return rate


def _payment_reference_currency_context(
    payment: PaymentEntry,
    document: Any,
) -> tuple[str, str, str, date, Decimal, Decimal]:
    """Resuelve monedas, fecha de aplicación y tasas base de una referencia."""
    document_currency = str(getattr(document, "transaction_currency", None) or "")
    payment_currency = str(payment.currency or "")
    allocation_date = payment.posting_date or date.today()
    company_entity = database.session.execute(database.select(Entity).filter_by(code=payment.company)).scalar_one_or_none()
    company_currency = str(getattr(company_entity, "currency", None) or "")
    if not document_currency or not payment_currency or not company_currency:
        raise ValueError(_("La moneda del pago es obligatoria."))
    document_rate = _payment_reference_rate(
        document_currency,
        company_currency,
        getattr(document, "exchange_rate", None),
        allocation_date,
    )
    payment_rate = _payment_reference_rate(
        payment_currency,
        company_currency,
        getattr(payment, "exchange_rate", None),
        allocation_date,
    )
    return document_currency, payment_currency, company_currency, allocation_date, document_rate, payment_rate


def _build_payment_reference(
    *,
    payment: PaymentEntry,
    line: dict,
    document: Any,
    reference_id: str,
    reference_type: str,
    flow_source_type: str,
    allocated: Decimal,
    outstanding: Decimal,
) -> PaymentReference:
    """Construye la referencia persistible para una línea validada."""
    (
        document_currency,
        payment_currency,
        base_currency,
        allocation_date,
        document_rate,
        payment_rate,
    ) = _payment_reference_currency_context(payment, document)
    if document_rate <= 0 or payment_rate <= 0:
        raise ValueError(_("No existe una tasa de cambio positiva para aplicar el documento."))
    from cacao_accounting.accounting_engine.settlement.engine import PaymentReferenceOptions, SettlementEngine

    adjustment = coerce_decimal(line.get("gain_loss_amount") or "0", "diferencia de cambio")
    amounts = SettlementEngine().calculate_payment_reference(
        allocated=allocated,
        discount=coerce_decimal(line.get("discount_amount") or "0", "descuento", non_negative=True, max_fractional_digits=8),
        adjustment=adjustment,
        difference=coerce_decimal(line.get("difference_amount") or adjustment or "0", "diferencia"),
        options=PaymentReferenceOptions(
            document_currency=document_currency,
            payment_currency=payment_currency,
            base_currency=base_currency,
            document_rate=document_rate,
            payment_rate=payment_rate,
            cross_rate=historical_conversion_rate(document_currency, payment_currency, allocation_date),
            declared_cross_rate=coerce_decimal(line.get("payment_exchange_rate") or "0", "tasa de cambio"),
        ),
    )
    reference_date = _payment_reference_date(document)
    outstanding_after = outstanding - allocated
    physical_reference_type = _physical_reference_type(reference_type, flow_source_type)
    party_type, party_id = _reference_party_info(document)
    return PaymentReference(
        payment_id=payment.id,
        reference_type=physical_reference_type,
        flow_source_type=flow_source_type,
        reference_id=reference_id,
        reference_document_no=getattr(document, "document_no", None) or reference_id,
        reference_date=reference_date,
        party_type=party_type,
        party_id=party_id,
        company=getattr(document, "company", None),
        currency=document_currency,
        total_amount=document.grand_total,
        outstanding_amount=outstanding,
        outstanding_amount_after=outstanding_after,
        allocated_amount=allocated,
        payment_currency=payment_currency,
        payment_amount=amounts.payment_amount,
        payment_exchange_rate=quantize_exchange_rate(amounts.cross_rate),
        base_allocated_amount=amounts.base.allocated,
        base_payment_amount=amounts.base.payment,
        fx_difference_amount=amounts.base.exchange_difference,
        exchange_rate=quantize_exchange_rate(document_rate) if document_rate else document_rate,
        difference_amount=amounts.difference,
        allocation_date=allocation_date,
        discount_amount=amounts.discount,
        gain_loss_amount=amounts.adjustment,
        notes=line.get("notes"),
    )


def _validate_payment_reference_line(
    *,
    payment: PaymentEntry,
    line: dict,
    allow_order_references: bool,
    processed_keys: set[tuple[str, str]],
) -> tuple[str, str, str, Decimal, Decimal]:
    """Valida una línea de referencia y devuelve sus valores normalizados."""
    del payment
    reference_type = line.get("reference_type", "")
    reference_id = line.get("reference_id", "")
    allocated = coerce_decimal(line.get("allocated_amount", "0"), "monto asignado", max_fractional_digits=8)
    discount = coerce_decimal(line.get("discount_amount") or "0", "descuento", non_negative=True, max_fractional_digits=8)
    gain_loss = coerce_decimal(line.get("gain_loss_amount") or "0", "diferencia de cambio")
    requested_flow_source_type = str(line.get("flow_source_type") or reference_type)
    reference_key = (_physical_reference_type(reference_type, requested_flow_source_type), reference_id)
    if reference_key in processed_keys:
        from werkzeug.exceptions import Conflict

        raise Conflict(_("No se puede aplicar la misma factura dos veces en un pago."))
    if allocated <= 0:
        if allocated < 0:
            from werkzeug.exceptions import Conflict

            raise Conflict(_("El monto asignado no puede ser negativo."))
        processed_keys.add(reference_key)
        return reference_type, reference_id, requested_flow_source_type, allocated, Decimal("0")
    if discount + gain_loss >= allocated:
        raise ValueError(
            _("El descuento + diferencia de cambio ({0}) no puede ser igual o mayor al monto asignado ({1}).").format(
                discount + gain_loss, allocated
            )
        )
    if normalize_doctype(requested_flow_source_type) in ("purchase_order", "sales_order") and not allow_order_references:
        raise ValueError(_("Las órdenes solo pueden referenciarse en flujo de anticipo."))
    processed_keys.add(reference_key)
    return reference_type, reference_id, requested_flow_source_type, allocated, allocated


def _append_payment_source_row(
    rows: list[dict],
    *,
    document: Any | None,
    reference_type: str,
    label: str,
    url_route: str,
    url_param_name: str,
    flow_source_type: str | None = None,
    document_type: str | None = None,
) -> None:
    """Agrega una fila de origen cuando el documento existe y cumple el filtro."""
    if not document:
        return
    if document_type and getattr(document, "document_type", None) != document_type:
        return
    row = {
        "reference_type": reference_type,
        "label": label,
        "document": document,
        "url": url_for(url_route, **{url_param_name: document.id}),
    }
    if flow_source_type:
        row["flow_source_type"] = flow_source_type
    rows.append(row)


def _payment_source_rows(
    purchase_invoice_ids: list[str],
    sales_invoice_ids: list[str],
    purchase_order_ids: list[str],
    sales_order_ids: list[str],
    purchase_credit_note_ids: list[str],
    purchase_debit_note_ids: list[str],
    sales_credit_note_ids: list[str],
    sales_debit_note_ids: list[str],
    sales_return_ids: list[str] | None = None,
) -> list[dict]:
    """Construye las filas origen para el formulario de pago."""
    rows: list[dict[str, Any]] = []
    for reference_type, reference_id in _payment_source_pairs(
        purchase_invoice_ids,
        sales_invoice_ids,
        purchase_order_ids,
        sales_order_ids,
        purchase_credit_note_ids,
        purchase_debit_note_ids,
        sales_credit_note_ids,
        sales_debit_note_ids,
        sales_return_ids or [],
    ):
        _append_payment_source_row(rows, **_payment_source_descriptor(reference_type, reference_id))
    return rows


def _payment_source_pairs(
    purchase_invoice_ids: list[str],
    sales_invoice_ids: list[str],
    purchase_order_ids: list[str],
    sales_order_ids: list[str],
    purchase_credit_note_ids: list[str],
    purchase_debit_note_ids: list[str],
    sales_credit_note_ids: list[str],
    sales_debit_note_ids: list[str],
    sales_return_ids: list[str] | None = None,
) -> list[tuple[str, str]]:
    """Aplana los orígenes de pago preservando el orden de entrada."""
    pairs: list[tuple[str, str]] = []
    pairs.extend(("purchase_invoice", invoice_id) for invoice_id in purchase_invoice_ids)
    pairs.extend(("sales_invoice", invoice_id) for invoice_id in sales_invoice_ids)
    pairs.extend(("purchase_order", order_id) for order_id in purchase_order_ids)
    pairs.extend(("sales_order", order_id) for order_id in sales_order_ids)
    pairs.extend(("purchase_credit_note", invoice_id) for invoice_id in purchase_credit_note_ids)
    pairs.extend(("purchase_debit_note", invoice_id) for invoice_id in purchase_debit_note_ids)
    pairs.extend(("sales_credit_note", invoice_id) for invoice_id in sales_credit_note_ids)
    pairs.extend(("sales_debit_note", invoice_id) for invoice_id in sales_debit_note_ids)
    pairs.extend(("sales_return", return_id) for return_id in sales_return_ids or [])
    return pairs


def _payment_source_descriptor(reference_type: str, reference_id: str) -> dict[str, Any]:
    """Devuelve el descriptor completo para una fila de origen de pago."""
    match reference_type:
        case "purchase_invoice":
            return {
                "document": database.session.get(PurchaseInvoice, reference_id),
                "reference_type": "purchase_invoice",
                "label": LABEL_FACTURA_COMPRA,
                "url_route": COMPRAS_FACTURA_COMPRA_ROUTE,
                "url_param_name": "invoice_id",
            }
        case "sales_invoice":
            return {
                "document": database.session.get(SalesInvoice, reference_id),
                "reference_type": "sales_invoice",
                "label": LABEL_FACTURA_VENTA,
                "url_route": VENTAS_FACTURA_VENTA_ROUTE,
                "url_param_name": "invoice_id",
            }
        case "purchase_order":
            return {
                "document": database.session.get(PurchaseOrder, reference_id),
                "reference_type": "purchase_order",
                "label": _("Orden de Compra"),
                "url_route": "compras.compras_orden_compra",
                "url_param_name": "order_id",
            }
        case "sales_order":
            return {
                "document": database.session.get(SalesOrder, reference_id),
                "reference_type": "sales_order",
                "label": _("Orden de Venta"),
                "url_route": "ventas.ventas_orden_venta",
                "url_param_name": "order_id",
            }
        case "purchase_credit_note":
            return {
                "document": database.session.get(PurchaseInvoice, reference_id),
                "reference_type": "purchase_invoice",
                "label": _("Nota de Crédito de Compra"),
                "url_route": COMPRAS_FACTURA_COMPRA_ROUTE,
                "url_param_name": "invoice_id",
                "flow_source_type": "purchase_credit_note",
                "document_type": "purchase_credit_note",
            }
        case "purchase_debit_note":
            return {
                "document": database.session.get(PurchaseInvoice, reference_id),
                "reference_type": "purchase_invoice",
                "label": _("Nota de Débito de Compra"),
                "url_route": COMPRAS_FACTURA_COMPRA_ROUTE,
                "url_param_name": "invoice_id",
                "flow_source_type": "purchase_debit_note",
                "document_type": "purchase_debit_note",
            }
        case "sales_credit_note":
            return {
                "document": database.session.get(SalesInvoice, reference_id),
                "reference_type": "sales_invoice",
                "label": _("Nota de Crédito de Venta"),
                "url_route": VENTAS_FACTURA_VENTA_ROUTE,
                "url_param_name": "invoice_id",
                "flow_source_type": "sales_credit_note",
                "document_type": "sales_credit_note",
            }
        case "sales_return":
            return {
                "document": database.session.get(SalesInvoice, reference_id),
                "reference_type": "sales_invoice",
                "label": _("Devolución de Venta"),
                "url_route": VENTAS_FACTURA_VENTA_ROUTE,
                "url_param_name": "invoice_id",
                "flow_source_type": "sales_return",
                "document_type": "sales_return",
            }
        case "sales_debit_note":
            return {
                "document": database.session.get(SalesInvoice, reference_id),
                "reference_type": "sales_invoice",
                "label": _("Nota de Débito de Venta"),
                "url_route": VENTAS_FACTURA_VENTA_ROUTE,
                "url_param_name": "invoice_id",
                "flow_source_type": "sales_debit_note",
                "document_type": "sales_debit_note",
            }
        case _:
            raise ValueError(_("Tipo de referencia de pago no soportado."))


def _reference_party_info(document: Any) -> tuple[str, str | None]:
    """Devuelve el tipo e id de tercero esperado para un documento AR/AP."""
    raw_type = normalize_doctype(str(getattr(document, "document_type", None) or getattr(document, "__tablename__", "")))
    if raw_type.startswith("purchase_"):
        return "supplier", getattr(document, "supplier_id", None)
    return "customer", getattr(document, "customer_id", None)


def _payment_reference_date(document: object) -> date | None:
    """Devuelve la fecha representativa para snapshot de referencia de pago."""
    raw_date = (
        getattr(document, "posting_date", None)
        or getattr(document, "bill_date", None)
        or getattr(document, "transaction_date", None)
        or getattr(document, "due_date", None)
    )
    return raw_date if isinstance(raw_date, date) else None


def _flow_source_type(reference_type: str, document: object, line: dict) -> str:
    """Resuelve el tipo lógico de origen que debe conservarse en trazabilidad."""
    explicit = str(line.get("flow_source_type") or "").strip().lower()
    document_type = normalize_doctype(str(getattr(document, "document_type", None) or reference_type))
    legacy_aliases = {
        "purchase_invoice": {"purchase_invoice", "purchase_credit_note", "purchase_debit_note"},
        "sales_invoice": {"sales_invoice", "sales_credit_note", "sales_debit_note", "sales_return"},
    }
    equivalent = legacy_aliases.get(document_type, {document_type})
    if explicit and normalize_doctype(explicit) not in equivalent:
        raise ValueError(_("El tipo de flujo no coincide con el tipo documental referenciado."))
    return document_type


def _physical_reference_type(reference_type: str, flow_source_type: str) -> str:
    """Normaliza el tipo físico que apunta a la tabla real referenciada."""
    source_key = normalize_doctype(flow_source_type or reference_type)
    if source_key in {"purchase_credit_note", "purchase_debit_note"}:
        return "purchase_invoice"
    if source_key in {"sales_credit_note", "sales_debit_note", "sales_return"}:
        return "sales_invoice"
    return normalize_doctype(reference_type)


def _save_payment_references(
    payment: PaymentEntry,
    lines: list[dict] | None = None,
    *,
    allow_order_references: bool = False,
) -> dict[str, Decimal]:
    """Guarda referencias de pago y actualiza saldos vivos de facturas."""
    if lines is None:
        lines = _payment_reference_lines_from_form()

    totals = _payment_reference_totals()
    processed_keys: set[tuple[str, str]] = set()
    for line in lines:
        totals = _process_payment_reference_line(
            payment=payment,
            line=line,
            totals=totals,
            allow_order_references=allow_order_references,
            processed_keys=processed_keys,
        )
    return totals


def _payment_reference_totals() -> dict[str, Decimal]:
    """Inicializa el acumulador de totales de referencias de pago."""
    return {
        "allocated": Decimal("0"),
        "payment_amount": Decimal("0"),
        "discount": Decimal("0"),
        "gain_loss": Decimal("0"),
    }


def _process_payment_reference_line(
    *,
    payment: PaymentEntry,
    line: dict,
    totals: dict[str, Decimal],
    allow_order_references: bool,
    processed_keys: set[tuple[str, str]],
) -> dict[str, Decimal]:
    """Valida una línea de referencia y la aplica cuando corresponde."""
    reference_type, reference_id, requested_flow_source_type, allocated, applied_amount = _validate_payment_reference_line(
        payment=payment,
        line=line,
        allow_order_references=allow_order_references,
        processed_keys=processed_keys,
    )
    if applied_amount <= 0:
        return totals
    return _apply_payment_reference_line(
        payment=payment,
        line=line,
        reference_type=reference_type,
        reference_id=reference_id,
        requested_flow_source_type=requested_flow_source_type,
        allocated=allocated,
        totals=totals,
    )


def _apply_payment_reference_line(
    *,
    payment: PaymentEntry,
    line: dict,
    reference_type: str,
    reference_id: str,
    requested_flow_source_type: str,
    allocated: Decimal,
    totals: dict[str, Decimal],
) -> dict[str, Decimal]:
    """Aplica una linea de referencia de pago y acumula totales."""
    document = _load_payment_reference_document(reference_type, reference_id, requested_flow_source_type)
    document = cast(PurchaseInvoice | SalesInvoice | PurchaseOrder | SalesOrder, document)
    flow_source_type = _flow_source_type(reference_type, document, line)
    _validate_payment_reference_document(payment=payment, document=document, flow_source_type=flow_source_type)
    from cacao_accounting.document_flow.payment import payment_discount_limit, payment_reference_outstanding

    outstanding = payment_reference_outstanding(document, flow_source_type)
    if outstanding <= 0:
        raise ValueError(
            _("El documento {0} no tiene saldo pendiente (Saldo: {1}).").format(
                getattr(document, "document_no", reference_id), outstanding
            )
        )
    if currency_amount_exceeds(allocated, outstanding, getattr(document, "transaction_currency", None)):
        raise ValueError(
            _("El monto aplicado ({0}) no puede ser mayor al saldo pendiente ({1}) del documento {2}.").format(
                allocated, outstanding, getattr(document, "document_no", reference_id)
            )
        )
    discount = coerce_decimal(line.get("discount_amount") or "0", "descuento", non_negative=True, max_fractional_digits=8)
    if discount > 0 and currency_amount_exceeds(
        discount, payment_discount_limit(payment, document, allocated), getattr(document, "transaction_currency", None)
    ):
        raise ValueError(_("El descuento por pronto pago no está permitido para esta fecha o importe."))
    reference = _build_payment_reference(
        payment=payment,
        line=line,
        document=document,
        reference_id=reference_id,
        reference_type=reference_type,
        flow_source_type=flow_source_type,
        allocated=allocated,
        outstanding=outstanding,
    )
    database.session.add(reference)
    database.session.flush()
    create_document_relation(
        source_type=flow_source_type,
        source_id=reference_id,
        source_item_id=None,
        target_type="payment_entry",
        target_id=payment.id,
        target_item_id=reference.id,
        qty=Decimal("1"),
        uom=None,
        rate=allocated,
        amount=allocated,
    )
    if flow_source_type not in {"purchase_order", "sales_order"} and getattr(payment, "docstatus", 0) == 1:
        document.outstanding_amount = reference.outstanding_amount_after
        base_outstanding = document.outstanding_amount * (Decimal(str(getattr(document, "exchange_rate", None) or 1)))
        base_currency = getattr(document, "base_currency", None) or getattr(document, "currency", None)
        document.base_outstanding_amount = (
            quantize_currency_amount(base_outstanding, str(base_currency)) if base_currency else base_outstanding
        )
    totals["allocated"] += allocated
    totals["payment_amount"] += Decimal(str(reference.payment_amount or "0"))
    totals["discount"] += reference.discount_amount
    totals["gain_loss"] += reference.gain_loss_amount
    return totals


def _refresh_payment_reference_document(reference_type: str, reference_id: str) -> None:
    """Actualiza el cache de saldo pendiente para documentos referenciados."""
    match reference_type:
        case "purchase_invoice" | "purchase_credit_note" | "purchase_debit_note":
            model = PurchaseInvoice
        case "sales_invoice" | "sales_credit_note" | "sales_return" | "sales_debit_note":
            model = SalesInvoice
        case "purchase_order":
            model = PurchaseOrder
        case "sales_order":
            model = SalesOrder
        case _:
            return
    document = database.session.get(model, reference_id)
    if document:
        refresh_outstanding_amount_cache(document)


def _resolve_payment_numbering(
    payload: PaymentPayload,
    payment: PaymentEntry,
    mode_of_payment: str,
) -> tuple[str | None, str | None]:
    """Resolve naming_series_id and external_counter_id for a payment."""
    payment_type = payment.payment_type or "pay"
    config = _resolve_bank_account_numbering_config(payment.bank_account_id, payment_type)
    naming_series_id = _resolve_payment_naming_series(payload, payment, config)
    external_counter_id = _resolve_payment_checkbook(payload, payment, mode_of_payment, naming_series_id, config)
    return naming_series_id, external_counter_id


def _resolve_payment_naming_series(
    payload: PaymentPayload,
    payment: PaymentEntry,
    config: BankAccountNumberingConfig | None,
) -> str | None:
    """Resolve the effective naming series without consuming numbering."""
    payment_type = payment.payment_type or "pay"
    naming_series_id = (str(payload.get("naming_series_id") or "").strip()) or None
    if naming_series_id is not None:
        return naming_series_id
    if config and config.naming_series_id:
        naming_series_id = _compatible_default_payment_series(config.naming_series_id, payment_type)
    if naming_series_id is None:
        legacy_series_id, _legacy_counter_id = _payment_numbering_defaults(payment.bank_account_id)
        naming_series_id = _compatible_default_payment_series(legacy_series_id, payment_type)
    return naming_series_id


def _resolve_payment_checkbook(
    payload: PaymentPayload,
    payment: PaymentEntry,
    mode_of_payment: str,
    naming_series_id: str | None,
    config: BankAccountNumberingConfig | None,
) -> str | None:
    """Resolve and validate a checkbook for payments that issue company checks."""
    payment_type = str(payment.payment_type or "pay")
    if mode_of_payment != "check" or payment_type not in CHECKBOOK_PAYMENT_TYPES:
        return None
    external_counter_id = (str(payload.get("external_counter_id") or "").strip()) or None
    explicit = external_counter_id is not None
    if external_counter_id is None and config and config.use_external_counter:
        external_counter_id = config.external_counter_id
    if external_counter_id is None:
        _legacy_series_id, legacy_counter_id = _payment_numbering_defaults(payment.bank_account_id)
        external_counter_id = legacy_counter_id
    if external_counter_id:
        _validate_payment_checkbook(
            counter_id=external_counter_id,
            company=str(getattr(payment, "company", "") or ""),
            bank_account_id=payment.bank_account_id,
            naming_series_id=naming_series_id,
            party_type=getattr(payment, "party_type", None),
            config=config,
            payment_type=payment_type,
            strict=explicit and getattr(payment, "company", None) is not None,
        )
    return external_counter_id


def _payment_counter_conditions_match(mapping: SeriesExternalCounterMap, context: dict[str, str]) -> bool:
    """Evalúa las condiciones JSON de un mapeo serie-contador."""
    try:
        conditions = json.loads(mapping.condition_json) if mapping.condition_json else {}
    except ValueError:
        return False
    return isinstance(conditions, dict) and all(context.get(key) == value for key, value in conditions.items())


def _payment_checkbook_mapping_matches(
    *,
    counter_id: str,
    naming_series_id: str,
    bank_account_id: str | None,
    party_type: str | None,
    payment_type: str = "pay",
) -> bool:
    """Busca un mapeo serie-contador compatible con el contexto de cheque."""
    mappings = database.session.execute(
        database.select(SeriesExternalCounterMap).filter_by(
            naming_series_id=naming_series_id,
            external_counter_id=counter_id,
        )
    ).scalars()
    contexts = [
        {
            "payment_method": "check",
            "mode_of_payment": "check",
            "payment_type": payment_type,
            "party_type": party_type or "",
            "bank_account_id": bank_account_id or "",
        }
    ]
    if payment_type != "pay":
        # Compatibilidad con mapeos creados para pagos por cheque (#2807):
        # la chequera de la compañía puede reutilizarse en notas bancarias,
        # pero nunca en un cheque recibido (que ni siquiera llega aquí).
        contexts.append({**contexts[0], "payment_type": "pay"})
    return any(_payment_counter_conditions_match(mapping, context) for mapping in mappings for context in contexts)


def _validate_configured_payment_checkbook(
    config: BankAccountNumberingConfig | None,
    counter_id: str,
) -> bool:
    """Aplica la configuración explícita de chequera de la cuenta."""
    if config is None:
        return False
    if not config.use_external_counter:
        raise ValueError(_("La cuenta configurada no permite chequeras para este pago."))
    if config.external_counter_id != counter_id:
        raise ValueError(_("La chequera seleccionada no corresponde a la configuración de la cuenta."))
    return True


def _checkbook_matches_config_or_default(
    *,
    config: BankAccountNumberingConfig | None,
    bank_account_id: str | None,
    counter_id: str,
    payment_type: str,
) -> bool:
    """Indica si la chequera es la configurada o la predeterminada de la cuenta."""
    if config is not None and (config.use_external_counter or payment_type == "pay"):
        return _validate_configured_payment_checkbook(config, counter_id)
    bank_account = database.session.get(BankAccount, bank_account_id) if bank_account_id else None
    return bool(bank_account and bank_account.default_external_counter_id == counter_id)


def _validate_payment_checkbook(
    *,
    counter_id: str,
    company: str,
    bank_account_id: str | None,
    naming_series_id: str | None,
    party_type: str | None,
    config: BankAccountNumberingConfig | None,
    payment_type: str = "pay",
    strict: bool = False,
) -> None:
    """Require a compatible active checkbook for an issued check."""
    from flask import has_app_context

    if not has_app_context():
        return
    counter = database.session.get(ExternalCounter, counter_id)
    if counter is None:
        if strict:
            raise ValueError(_("La chequera seleccionada no está activa o no corresponde a la compañía."))
        return
    if not company and bank_account_id:
        bank_account = database.session.get(BankAccount, bank_account_id)
        company = str(bank_account.company) if bank_account else ""
    if not counter.is_active or counter.counter_type != "checkbook" or (company and counter.company != company):
        raise ValueError(_("La chequera seleccionada no está activa o no corresponde a la compañía."))
    if _checkbook_matches_config_or_default(
        config=config,
        bank_account_id=bank_account_id,
        counter_id=counter_id,
        payment_type=payment_type,
    ):
        return
    if not naming_series_id:
        raise ValueError(_("La chequera seleccionada no está asociada con una serie compatible."))
    if _payment_checkbook_mapping_matches(
        counter_id=counter_id,
        naming_series_id=naming_series_id,
        bank_account_id=bank_account_id,
        party_type=party_type,
        payment_type=payment_type,
    ):
        return
    raise ValueError(_("La chequera seleccionada no está asociada con una serie compatible."))


def _finalize_and_commit_payment(
    payment: PaymentEntry,
    payload: PaymentPayload,
    amount: Decimal,
) -> Any:
    """Compatibilidad web: finaliza, confirma y redirige el pago.

    Conserva el contrato usado por consumidores y pruebas previas del flujo
    web; la lógica transaccional vive en ``collection_service``.
    """
    from cacao_accounting.bancos.collection_service import _finalize_payment

    actor_id = str(current_user.id) if current_user.is_authenticated else None
    _finalize_payment(payment, payload, amount, actor_id=actor_id)
    database.session.commit()
    flash(_("Pago registrado correctamente."), "success")
    return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment.id))


def _create_payment_from_request():
    """Create a payment from the submitted request payload via the public service."""
    from werkzeug.exceptions import HTTPException

    from cacao_accounting.bancos.collection_service import CollectionConflictError, create_payment

    try:
        payload = _payment_payload_from_request()
        actor_id = str(current_user.id) if current_user.is_authenticated else ""
        actor_name = str(getattr(current_user, "name", "") or getattr(current_user, "user", "") or actor_id)
        payment = create_payment(
            payload,
            actor_id=actor_id,
            actor_name=actor_name,
            authorization="cash",
            post=False,
        )
        database.session.commit()
        flash(_("Pago registrado correctamente."), "success")
        return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment.id))
    except HTTPException:
        database.session.rollback()
        raise
    except CollectionConflictError as exc:
        database.session.rollback()
        from werkzeug.exceptions import Conflict

        raise Conflict(str(exc)) from exc
    except PermissionError:
        database.session.rollback()
        from flask import abort

        abort(403)
    except (ValueError, ArithmeticError) as exc:
        database.session.rollback()
        flash_error(exc)
    except Exception:
        database.session.rollback()
        raise
    return None


def _edit_payment_from_request(payment: PaymentEntry):
    """Update a draft payment from the submitted payload."""
    from werkzeug.exceptions import HTTPException

    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.audit_trail_service import log_update
    from cacao_accounting.document_versioning import check_document_version

    try:
        if not check_document_version(payment, request.form.get("version")):
            return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment.id))
        ApprovalEngine.ensure_document_editable(payment)
        if payment.docstatus != 0:
            raise ValueError(_("Solo se puede editar un pago en borrador."))
        payload = _payment_payload_from_request()
        before = _payment_audit_snapshot(payment)
        _apply_payment_payload_to_existing(payment, payload)
        after = _payment_audit_snapshot(payment)
        log_update(payment, before=before, after=after)
        database.session.commit()
        flash(_("Pago actualizado correctamente."), "success")
        return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment.id))
    except HTTPException:
        database.session.rollback()
        raise
    except (ValueError, ArithmeticError) as exc:
        database.session.rollback()
        flash_error(exc)
    except Exception:
        database.session.rollback()
        raise
    return None


def _payment_audit_snapshot(payment: PaymentEntry) -> dict[str, Any]:
    """Capture the persisted payment columns before and after an edit."""
    return {column.name: getattr(payment, column.name) for column in payment.__table__.columns}


def payment_edit_initial(payment: PaymentEntry) -> dict[str, Any]:
    """Build the form's initial state from a persisted draft payment."""
    external_reference = latest_payment_external_reference(payment.id)
    return {
        **_payment_edit_header(payment),
        "paid_amount": str(_payment_form_amount(payment) or 0),
        "external_reference": external_reference.external_reference if external_reference else "",
        "advance_mode": bool(payment.is_advance),
        "lines": [_payment_edit_line(reference) for reference in _draft_payment_references(payment.id)],
    }


def _payment_form_amount(payment: PaymentEntry) -> Decimal | None:
    """Return the amount shown by the payment form for its direction."""
    if payment.payment_type in {"pay", "debit_note", "internal_transfer"}:
        return payment.paid_amount
    return payment.received_amount


def _iso_date(value: Any) -> str:
    """Serialize an optional date for the form."""
    return value.isoformat() if value else ""


def _payment_edit_header(payment: PaymentEntry) -> dict[str, Any]:
    """Map the persisted payment header to the form's initial keys."""
    return {
        "payment_type": payment.payment_type,
        "posting_date": _iso_date(payment.posting_date),
        "mode_of_payment": payment.mode_of_payment or "transfer",
        "company": payment.company or "",
        "flow_locked": True,
        "party_type": payment.party_type or "",
        "party_id": payment.party_id or "",
        "party_name": payment.party_name or "",
        "bank_account_id": payment.bank_account_id or "",
        "target_bank_account_id": payment.target_bank_account_id or "",
        "paid_from_account_id": payment.paid_from_account_id or "",
        "paid_to_account_id": payment.paid_to_account_id or "",
        "currency": payment.currency or "",
        "reference_no": payment.reference_no or "",
        "reference_date": _iso_date(payment.reference_date),
        "external_counter_id": payment.external_counter_id or "",
        "external_number": payment.external_number or "",
        "cost_center_code": payment.cost_center_code or "",
        "unit_code": payment.unit_code or "",
        "project_code": payment.project_code or "",
        "remarks": payment.remarks or "",
        "naming_series_id": payment.naming_series_id or "",
    }


def _draft_payment_references(payment_id: str) -> list[PaymentReference]:
    """Return the provisional references persisted for a draft payment."""
    return list(database.session.execute(database.select(PaymentReference).filter_by(payment_id=payment_id)).scalars())


def _payment_edit_line(reference: PaymentReference) -> dict[str, str]:
    """Map a persisted reference to the shape expected by the payment form."""
    return {
        "reference_type": reference.reference_type,
        "reference_id": reference.reference_id,
        "flow_source_type": reference.flow_source_type or reference.reference_type,
        "reference_label": reference.flow_source_type or reference.reference_type,
        "document_no": reference.reference_document_no or reference.reference_id,
        "reference_date": reference.reference_date.isoformat() if reference.reference_date else "",
        "currency": reference.currency or "",
        "total_amount": str(reference.total_amount or 0),
        "outstanding_amount": str(reference.outstanding_amount or 0),
        "allocated_amount": str(reference.allocated_amount or 0),
        "payment_amount": str(reference.payment_amount or 0),
        "payment_exchange_rate": str(reference.payment_exchange_rate or 1),
        "discount_amount": str(reference.discount_amount or 0),
        "gain_loss_amount": str(reference.gain_loss_amount or 0),
        "notes": reference.notes or "",
    }


def _apply_payment_payload_to_existing(payment: PaymentEntry, payload: PaymentPayload) -> None:
    """Validate the payload and apply it to an existing draft payment."""
    values = _validated_payment_edit_values(payment, payload)
    _assign_payment_edit_values(payment, payload, values)
    _persist_payment_edit_values(payment, payload, values)


def _validated_payment_edit_values(payment: PaymentEntry, payload: PaymentPayload) -> dict[str, Any]:
    """Validate the header and accounts of a draft payment edit."""
    from cacao_accounting.document_flow.payment import validate_payment_header

    payment_type = _validated_payment_type(payload.get("payment_type"))
    company = cast(str | None, payload.get("company"))
    if not company:
        raise ValueError(_("La compañía es obligatoria."))
    if company != payment.company:
        raise ValueError(_("La compañía de un documento existente no puede cambiarse."))
    _assert_payment_external_reference_unchanged(payment, payload)
    exige_acceso_compania("cash", company, "editar", allow_unauthenticated=True)

    bank_account_id = cast(str | None, payload.get("bank_account_id"))
    target_bank_account_id = cast(str | None, payload.get("target_bank_account_id"))
    amount = Decimal(str(payload.get("paid_amount") or "0"))
    mode_of_payment = _normalized_payment_mode(payload)
    currency = cast(str | None, payload.get("currency"))
    validate_payment_header(
        payment_type=payment_type,
        company=company,
        bank_account_id=bank_account_id,
        posting_date_raw=payload.get("posting_date"),
        amount=amount,
        party_type=payload.get("party_type"),
        party_id=payload.get("party_id"),
        mode_of_payment=mode_of_payment,
        currency=currency,
        target_bank_account_id=target_bank_account_id,
        allow_zero_amount=_allows_fully_withheld_payment(payload, amount),
    )
    paid_from_account_id, paid_to_account_id = _resolve_gl_accounts(
        payload,
        payment_type,
        bank_account_id,
        target_bank_account_id,
    )
    _validate_payment_gl_accounts(
        company=company,
        payment_type=payment_type,
        bank_account_id=bank_account_id,
        target_bank_account_id=target_bank_account_id,
        paid_from_account_id=paid_from_account_id,
        paid_to_account_id=paid_to_account_id,
    )
    return {
        "payment_type": payment_type,
        "company": company,
        "bank_account_id": bank_account_id,
        "target_bank_account_id": target_bank_account_id,
        "amount": amount,
        "mode_of_payment": mode_of_payment,
        "paid_from_account_id": paid_from_account_id,
        "paid_to_account_id": paid_to_account_id,
        "payment_currency": _get_payment_currency(currency, bank_account_id),
        "target_bank": database.session.get(BankAccount, target_bank_account_id) if target_bank_account_id else None,
        "party": database.session.get(Party, payload.get("party_id")) if payload.get("party_id") else None,
    }


def _normalized_payment_mode(payload: PaymentPayload) -> str:
    """Normalize the payment method accepted by the header validators."""
    mode_of_payment = str(payload.get("mode_of_payment") or "transfer").strip().lower()
    return "transfer" if mode_of_payment == "transferencia" else mode_of_payment


def _assert_payment_external_reference_unchanged(payment: PaymentEntry, payload: PaymentPayload) -> None:
    """Reject rewrites of the immutable initial external reference."""
    requested = str(payload.get("external_reference") or "").strip()
    latest = latest_payment_external_reference(payment.id)
    current = latest.external_reference if latest else ""
    if requested and requested != current:
        raise ValueError(_("La referencia externa no puede modificarse al editar un pago en borrador."))


def _assign_payment_edit_values(
    payment: PaymentEntry,
    payload: PaymentPayload,
    values: dict[str, Any],
) -> None:
    """Copy the validated header values onto the draft payment."""
    party = values["party"]
    payment.payment_type = values["payment_type"]
    payment.bank_account_id = values["bank_account_id"]
    payment.target_bank_account_id = values["target_bank_account_id"]
    payment.currency = values["payment_currency"]
    payment.transaction_currency = values["payment_currency"]
    payment.base_currency = _payment_base_currency(values["company"])
    payment.exchange_rate = _resolve_payment_exchange_rate(payload, values["payment_currency"], values["company"])
    payment.posting_date = _parse_payment_date(payload)
    payment.party_type = cast(str | None, payload.get("party_type"))
    payment.party_id = cast(str | None, payload.get("party_id"))
    payment.party_name = str((party.fiscal_name or party.name) if party else "") or None
    payment.paid_from_account_id = values["paid_from_account_id"]
    payment.paid_to_account_id = values["paid_to_account_id"]
    payment.cost_center_code = cast(str | None, payload.get("cost_center_code"))
    payment.unit_code = cast(str | None, payload.get("unit_code"))
    payment.project_code = cast(str | None, payload.get("project_code"))
    payment.reference_no = cast(str | None, payload.get("reference_no"))
    payment.reference_date = _parse_reference_date(payload.get("reference_date"))
    payment.mode_of_payment = values["mode_of_payment"]
    payment.remarks = cast(str | None, payload.get("remarks"))
    payment.is_advance = bool(payload.get("advance_mode"))


def _persist_payment_edit_values(
    payment: PaymentEntry,
    payload: PaymentPayload,
    values: dict[str, Any],
) -> None:
    """Recalculate amounts, references and fiscal snapshot for the edit."""
    from cacao_accounting.document_flow.payment import (
        mark_payment_as_advance_if_unallocated,
        update_payment_amounts,
    )
    from cacao_accounting.document_flow.service import compute_payment_unallocated_amount

    payment.paid_amount = Decimal("0")
    payment.received_amount = Decimal("0")
    payment.base_paid_amount = Decimal("0")
    payment.base_received_amount = Decimal("0")
    amount = values["amount"]
    update_payment_amounts(payment, values["payment_type"], amount)
    _apply_internal_transfer_amounts(payment, payload, values["payment_type"], amount, values["target_bank"])

    ref_totals = _replace_draft_payment_references(payment, payload)
    payment.unallocated_amount = compute_payment_unallocated_amount(payment)
    mark_payment_as_advance_if_unallocated(payment, payment.unallocated_amount)
    persist_document_fiscal_snapshot(
        company=str(payment.company or ""),
        document_type="payment_entry",
        document_id=payment.id,
        currency=payment.currency,
        tax_lines=payload.get("tax_lines"),
        tax_summary=payload.get("tax_summary"),
        server_subtotal=ref_totals["payment_amount"],
        document=payment,
    )
    _validate_payment_reference_totals(amount, ref_totals, _payment_withholding_total(payment.id))


def _replace_draft_payment_references(payment: PaymentEntry, payload: PaymentPayload) -> dict[str, Decimal]:
    """Replace the provisional allocations of a draft payment.

    Un borrador no ha generado asientos GL ni movimientos AR/AP: sus
    referencias son provisionales. Las relaciones documentales se revierten
    con ``draft_edited`` (append-only) y las referencias provisionales se
    recrean desde el payload; las referencias de documentos aprobados nunca
    pasan por este camino.
    """
    from cacao_accounting.document_flow.service import refresh_source_caches_for_target

    existing = _draft_payment_references(payment.id)
    if "lines" not in payload:
        return _payment_reference_totals_from(existing)
    revert_relations_for_target("payment_entry", payment.id, reason="draft_edited")
    refresh_source_caches_for_target("payment_entry", payment.id)
    for reference in existing:
        database.session.delete(reference)
    database.session.flush()
    return _save_payment_references(
        payment,
        payload.get("lines") or [],
        allow_order_references=bool(payload.get("advance_mode")),
    )


def _payment_reference_totals_from(references: list[PaymentReference]) -> dict[str, Decimal]:
    """Sum the persisted reference amounts without reallocating them."""
    totals = _payment_reference_totals()
    for reference in references:
        totals["allocated"] += Decimal(str(reference.allocated_amount or 0))
        totals["payment_amount"] += Decimal(str(reference.payment_amount or 0))
        totals["discount"] += Decimal(str(reference.discount_amount or 0))
        totals["gain_loss"] += Decimal(str(reference.gain_loss_amount or 0))
    return totals


def _payment_payload_from_request() -> PaymentPayload:
    """Return the payment payload from the request body or form fields."""
    payload_raw = request.form.get("payment_payload")
    if payload_raw:
        payload = _validate_payment_payload_structure(json.loads(payload_raw))
        if not payload.get("reference_no") and payload.get("external_number"):
            # Compatibilidad con el nombre anterior del campo: la referencia
            # informativa siempre se persiste en ``reference_no``.
            payload["reference_no"] = payload["external_number"]
        return payload
    return {
        "payment_type": request.form.get("payment_type"),
        "company": request.form.get("company"),
        "bank_account_id": request.form.get("bank_account_id"),
        "posting_date": request.form.get("posting_date"),
        "paid_amount": request.form.get("paid_amount") or request.form.get("received_amount"),
        "party_id": request.form.get("party_id"),
        "party_type": request.form.get("party_type"),
        "naming_series_id": request.form.get("naming_series"),
        "external_counter_id": request.form.get("external_counter_id"),
        "reference_no": request.form.get("reference_no") or request.form.get("external_number"),
        "external_reference": request.form.get("external_reference"),
        "currency": request.form.get("currency"),
        "target_bank_account_id": request.form.get("target_bank_account_id"),
        "mode_of_payment": request.form.get("mode_of_payment"),
        "cost_center_code": request.form.get("cost_center_code"),
        "unit_code": request.form.get("unit_code"),
        "project_code": request.form.get("project_code"),
    }


def _validate_payment_payload_structure(payload: Any) -> PaymentPayload:
    """Validate JSON container and string field types before payment processing."""
    if not isinstance(payload, dict):
        raise ValueError(_(LA_ESTRUCTURA_DEL_PAGO_NO_ES_VALIDA))

    string_fields = (
        "payment_type",
        "company",
        "bank_account_id",
        "posting_date",
        "party_id",
        "party_type",
        "naming_series_id",
        "external_counter_id",
        "external_number",
        "target_bank_account_id",
        "mode_of_payment",
        "cost_center_code",
        "unit_code",
        "project_code",
        "paid_from_account_id",
        "paid_to_account_id",
        "reference_date",
        "party_name",
        "reference_no",
        "external_reference",
        "currency",
        "remarks",
    )
    if any(payload.get(field) is not None and not isinstance(payload[field], str) for field in string_fields):
        raise ValueError(_(LA_ESTRUCTURA_DEL_PAGO_NO_ES_VALIDA))
    advance_mode = payload.get("advance_mode")
    if advance_mode is not None and not isinstance(advance_mode, bool):
        raise ValueError(_(LA_ESTRUCTURA_DEL_PAGO_NO_ES_VALIDA))

    lines = payload.get("lines")
    if lines is not None and (not isinstance(lines, list) or any(not isinstance(line, dict) for line in lines)):
        raise ValueError(_(LA_ESTRUCTURA_DEL_PAGO_NO_ES_VALIDA))
    line_string_fields = ("reference_id", "flow_source_type", "notes")
    for line in lines or []:
        if "reference_type" in line and not isinstance(line["reference_type"], str):
            raise ValueError(_(LA_ESTRUCTURA_DEL_PAGO_NO_ES_VALIDA))
        if any(line.get(field) is not None and not isinstance(line[field], str) for field in line_string_fields):
            raise ValueError(_(LA_ESTRUCTURA_DEL_PAGO_NO_ES_VALIDA))
    return cast(PaymentPayload, payload)


def _resolve_payment_exchange_rate(payload: PaymentPayload, payment_currency: str, company: str | None) -> Decimal:
    """Determine the exchange rate for a payment."""
    company_entity = database.session.execute(database.select(Entity).filter(Entity.code == company)).scalars().first()
    company_currency = company_entity.currency if company_entity else None
    posting_date_raw = payload.get("posting_date")
    if company_currency and payment_currency != company_currency and posting_date_raw:
        return quantize_exchange_rate(historical_conversion_rate(payment_currency, company_currency, posting_date_raw))
    return Decimal("1")


def _apply_internal_transfer_amounts(
    payment: PaymentEntry, payload: PaymentPayload, payment_type: str, amount: Decimal, target_bank: BankAccount | None
) -> None:
    """Apply multi-currency adjustments for internal transfers."""
    if payment_type != "internal_transfer" or not (target_bank and target_bank.currency):
        return
    source_currency = str(payment.currency or "")
    target_currency = str(target_bank.currency)
    posting_date = payment.posting_date or _parse_payment_date(payload)
    from cacao_accounting.accounting_engine.settlement.engine import SettlementEngine

    payment.received_amount = SettlementEngine().transfer_received_amount(
        amount, source_currency, target_currency, posting_date
    )
    payment.base_received_amount = None


def _validated_payment_type(value: Any) -> str:
    """Valida el tipo de pago admitido y normaliza a minúsculas.

    El flujo normal de creación no debe persistir un borrador con un tipo sin
    dirección contable; ``post_payment_entry`` lo rechazaría después (#1497).
    """
    payment_type = str(value or "receive").strip().lower()
    if payment_type not in PAYMENT_TYPES:
        raise ValueError(_("El tipo de pago '%(payment_type)s' no es válido.") % {"payment_type": payment_type})
    return payment_type


def _build_payment_from_payload(payload: PaymentPayload) -> tuple[PaymentEntry, Decimal, str]:
    """Build a PaymentEntry from the normalized payload."""
    payment_type = _validated_payment_type(payload.get("payment_type"))
    company = cast(str | None, payload.get("company"))
    bank_account_id = cast(str | None, payload.get("bank_account_id"))
    amount = coerce_decimal(payload.get("paid_amount") or "0", _("monto del pago"), non_negative=True, max_fractional_digits=8)
    target_bank_account_id = cast(str | None, payload.get("target_bank_account_id"))
    mode_of_payment = str(payload.get("mode_of_payment") or "transfer").strip().lower()
    if mode_of_payment == "transferencia":
        mode_of_payment = "transfer"
    currency = cast(str | None, payload.get("currency"))

    # La compañía enviada por el cliente no es una autorización.  Bloquear
    # antes de validar/persistir para no filtrar validaciones a usuarios sin acceso.
    if not company:
        raise ValueError(_("La compañía es obligatoria."))

    from cacao_accounting.document_flow.payment import validate_payment_header

    validate_payment_header(
        payment_type=payment_type,
        company=company,
        bank_account_id=bank_account_id,
        posting_date_raw=payload.get("posting_date"),
        amount=amount,
        party_type=payload.get("party_type"),
        party_id=payload.get("party_id"),
        mode_of_payment=mode_of_payment,
        currency=currency,
        target_bank_account_id=target_bank_account_id,
        allow_zero_amount=_allows_fully_withheld_payment(payload, amount),
    )

    paid_from_account_id, paid_to_account_id = _resolve_gl_accounts(
        payload,
        payment_type,
        bank_account_id,
        target_bank_account_id,
    )
    _validate_payment_gl_accounts(
        company=str(company),
        payment_type=payment_type,
        bank_account_id=bank_account_id,
        target_bank_account_id=target_bank_account_id,
        paid_from_account_id=paid_from_account_id,
        paid_to_account_id=paid_to_account_id,
    )
    reference_date = _parse_reference_date(payload.get("reference_date"))
    payment_currency = _get_payment_currency(currency, bank_account_id)
    target_bank = database.session.get(BankAccount, target_bank_account_id) if target_bank_account_id else None

    exchange_rate = _resolve_payment_exchange_rate(payload, payment_currency, company)
    base_currency = _payment_base_currency(company)
    payment = _create_payment_entry(
        payload=payload,
        payment_type=payment_type,
        company=company,
        bank_account_id=bank_account_id,
        target_bank_account_id=target_bank_account_id,
        amount=amount,
        payment_currency=payment_currency,
        reference_date=reference_date,
        mode_of_payment=mode_of_payment,
        paid_from_account_id=paid_from_account_id,
        paid_to_account_id=paid_to_account_id,
        exchange_rate=exchange_rate,
        base_currency=base_currency,
    )
    from cacao_accounting.document_flow.payment import update_payment_amounts

    update_payment_amounts(payment, payment_type, amount)
    _apply_internal_transfer_amounts(payment, payload, payment_type, amount, target_bank)
    database.session.add(payment)
    database.session.flush()
    return payment, amount, mode_of_payment


def _resolve_gl_accounts(
    payload: PaymentPayload,
    payment_type: str,
    bank_account_id: str | None,
    target_bank_account_id: str | None,
) -> tuple[str | None, str | None]:
    """Resolve payment GL legs from the selected bank or cash account."""
    if payment_type in {"pay", "receive"}:
        return _resolve_operational_payment_gl_accounts(payment_type, bank_account_id)
    if payment_type in {"debit_note", "credit_note"}:
        return _resolve_bank_note_gl_accounts(payload, payment_type, bank_account_id)
    return _resolve_internal_transfer_gl_accounts(
        payload,
        bank_account_id,
        target_bank_account_id,
    )


def _resolve_bank_note_gl_accounts(
    payload: PaymentPayload, payment_type: str, bank_account_id: str | None
) -> tuple[str | None, str | None]:
    """Resuelve las patas GL de una nota bancaria: banco y contrapartida.

    La nota usa una sola cuenta bancaria: en el débito el banco es el origen
    del pago y en el crédito es el destino del depósito. La contrapartida llega
    en el campo opuesto del formulario; un valor vacío se normaliza a NULL y
    nunca se persiste como '' (violaría la FK de cuentas).
    """
    bank_account = database.session.get(BankAccount, bank_account_id) if bank_account_id else None
    bank_gl_account_id = bank_account.gl_account_id if bank_account else None
    if payment_type == "debit_note":
        return bank_gl_account_id, _optional_account_id(payload.get("paid_to_account_id"))
    return _optional_account_id(payload.get("paid_from_account_id")), bank_gl_account_id


def _optional_account_id(value: Any) -> str | None:
    """Normaliza un ID de cuenta opcional: vacío se persiste como NULL, no como ''."""
    account_id = str(value or "").strip()
    return account_id or None


def _resolve_operational_payment_gl_accounts(
    payment_type: str,
    bank_account_id: str | None,
) -> tuple[str | None, str | None]:
    """Resolve the treasury leg for pay and receive payments from the selected account."""
    bank_account = database.session.get(BankAccount, bank_account_id) if bank_account_id else None
    account_id = bank_account.gl_account_id if bank_account else None
    if payment_type == "pay":
        return account_id, None
    return None, account_id


def _resolve_internal_transfer_gl_accounts(
    payload: PaymentPayload,
    bank_account_id: str | None,
    target_bank_account_id: str | None,
) -> tuple[str | None, str | None]:
    """Resolve GL legs from the source and target bank accounts."""
    paid_from_account_id = payload.get("paid_from_account_id")
    paid_to_account_id = payload.get("paid_to_account_id")
    source_bank = database.session.get(BankAccount, bank_account_id) if bank_account_id else None
    target_bank = database.session.get(BankAccount, target_bank_account_id) if target_bank_account_id else None
    if source_bank and not paid_from_account_id:
        paid_from_account_id = source_bank.gl_account_id
    if target_bank and not paid_to_account_id:
        paid_to_account_id = target_bank.gl_account_id
    return _optional_account_id(paid_from_account_id), _optional_account_id(paid_to_account_id)


def _validate_payment_gl_accounts(
    *,
    company: str,
    payment_type: str,
    bank_account_id: str | None,
    target_bank_account_id: str | None,
    paid_from_account_id: str | None,
    paid_to_account_id: str | None,
) -> None:
    """Ensure explicit payment accounts belong to the payment company."""
    for account_id in (paid_from_account_id, paid_to_account_id):
        if not account_id:
            continue
        account = database.session.get(Accounts, account_id)
        if account is None or account.entity != company:
            raise ValueError(_("La cuenta GL del pago debe pertenecer a la compañía del documento."))
        if not account.active or not account.enabled or account.group:
            raise ValueError(_("La cuenta GL del pago debe estar activa, habilitada y ser una cuenta hoja."))

    if payment_type != "internal_transfer":
        return
    source_bank = database.session.get(BankAccount, bank_account_id) if bank_account_id else None
    target_bank = database.session.get(BankAccount, target_bank_account_id) if target_bank_account_id else None
    if source_bank and source_bank.gl_account_id != paid_from_account_id:
        raise ValueError(_("La cuenta GL de origen debe coincidir con la cuenta bancaria de origen."))
    if target_bank and target_bank.gl_account_id != paid_to_account_id:
        raise ValueError(_("La cuenta GL destino debe coincidir con la cuenta bancaria destino."))


def _parse_reference_date(reference_date_raw: str | None) -> date | None:
    """Parse reference date from ISO string."""
    if reference_date_raw:
        return date.fromisoformat(reference_date_raw)
    return None


def _parse_payment_date(payload: PaymentPayload) -> date:
    """Resuelve la fecha de contabilización del pago desde el payload o la fecha actual."""
    raw = str(payload.get("posting_date") or "")
    if raw:
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    return date.today()


def _get_payment_currency(currency: str | None, bank_account_id: str | None) -> str:
    """Return the explicitly selected active payment currency.

    La moneda del pago debe estar definida desde el formulario y coincidir con
    la cuenta seleccionada; no se infiere de la cuenta ni se acepta vacía.
    """
    if not currency:
        raise ValueError(_("La moneda del pago es obligatoria."))
    from cacao_accounting.document_flow.payment import validate_payment_currency

    validate_payment_currency(currency)
    bank_account = database.session.get(BankAccount, bank_account_id) if bank_account_id else None
    if bank_account and bank_account.currency and bank_account.currency != currency:
        raise ValueError(_("La moneda seleccionada no coincide con la moneda de la cuenta."))
    return currency


def _payment_base_currency(company: str | None) -> str | None:
    """Return the company functional currency snapshot for a payment."""
    if not company:
        return None
    company_entity = database.session.execute(database.select(Entity).filter(Entity.code == company)).scalars().first()
    return str(company_entity.currency) if company_entity and company_entity.currency else None


def _create_payment_entry(
    payload: PaymentPayload,
    payment_type: str,
    company: str | None,
    bank_account_id: str | None,
    target_bank_account_id: str | None,
    amount: Decimal,
    payment_currency: str,
    reference_date: date | None,
    mode_of_payment: str,
    paid_from_account_id: str | None,
    paid_to_account_id: str | None,
    exchange_rate: Decimal | None = None,
    base_currency: str | None = None,
) -> PaymentEntry:
    """Create a PaymentEntry object from payload data."""
    party = database.session.get(Party, payload.get("party_id")) if payload.get("party_id") else None
    party_name = str((party.fiscal_name or party.name) if party else "") or None
    return PaymentEntry(
        payment_type=payment_type,
        company=company,
        bank_account_id=bank_account_id,
        target_bank_account_id=target_bank_account_id,
        currency=payment_currency,
        transaction_currency=payment_currency,
        base_currency=base_currency,
        exchange_rate=exchange_rate,
        paid_amount=amount if payment_type in ("pay", "debit_note", "internal_transfer") else Decimal("0"),
        received_amount=amount if payment_type in ("receive", "credit_note", "internal_transfer") else Decimal("0"),
        unallocated_amount=amount,
        party_type=cast(str | None, payload.get("party_type")),
        party_id=cast(str | None, payload.get("party_id")),
        party_name=party_name,
        paid_from_account_id=paid_from_account_id,
        paid_to_account_id=paid_to_account_id,
        cost_center_code=cast(str | None, payload.get("cost_center_code")),
        unit_code=cast(str | None, payload.get("unit_code")),
        project_code=cast(str | None, payload.get("project_code")),
        reference_no=cast(str | None, payload.get("reference_no")),
        reference_date=reference_date,
        mode_of_payment=mode_of_payment,
        remarks=cast(str | None, payload.get("remarks")),
        is_advance=bool(payload.get("advance_mode")),
        docstatus=0,
    )


def _payment_identifier_context(payment: PaymentEntry, mode_of_payment: str) -> dict[str, Any]:
    """Build the external context for payment numbering."""
    context = {
        "payment_type": payment.payment_type,
        "mode_of_payment": mode_of_payment,
        "disable_external_counter": not (mode_of_payment == "check" and payment.payment_type in CHECKBOOK_PAYMENT_TYPES),
    }
    if mode_of_payment == "check":
        context["bank_account_id"] = str(payment.bank_account_id or "")
    return context


def _validate_payment_reference_totals(
    amount: Decimal, ref_totals: dict[str, Decimal], withholding_total: Decimal = Decimal("0")
) -> None:
    """Validate the totals assigned to payment references."""
    allocated = ref_totals["allocated"]
    payment_amount = ref_totals.get("payment_amount", allocated)
    if payment_amount > amount + withholding_total:
        raise ValueError(_("El monto aplicado no puede ser mayor al monto total del pago."))


def _allows_fully_withheld_payment(payload: PaymentPayload, amount: Decimal) -> bool:
    """Allow zero cash only for a pay/receive entry settling a reference."""
    if amount != 0 or payload.get("payment_type") not in {"pay", "receive"}:
        return False
    return any(Decimal(str(line.get("allocated_amount") or "0")) > 0 for line in payload.get("lines") or [])


def _payment_withholding_total(payment_id: str) -> Decimal:
    """Return the canonical withholding total persisted for a payment."""
    return sum(
        (
            Decimal(str(line.amount or "0"))
            for line in load_document_fiscal_lines("payment_entry", payment_id)
            if line.tax_type == "withholding"
        ),
        Decimal("0"),
    )


def _payment_source_rows_from_request() -> list[dict[str, object]]:
    """Carga los orígenes del pago desde el formulario o, en un reenvío, la URL.

    El formulario manda cuando trae sus propios orígenes. Si el reenvío llega
    sin ellos (p. ej. un payload vacío), se usan los de la URL con la que se
    abrió el formulario para rehidratar el pago desde su factura (#2605).
    """
    source_values = request.args if request.method == "GET" else request.form
    if request.method != "GET" and not any(source_values.getlist(param) for param in PAYMENT_SOURCE_PARAMS):
        source_values = request.args
    return _payment_source_rows(
        source_values.getlist("from_purchase_invoice"),
        source_values.getlist("from_sales_invoice"),
        source_values.getlist("from_purchase_order"),
        source_values.getlist("from_sales_order"),
        source_values.getlist("from_purchase_credit_note"),
        source_values.getlist("from_purchase_debit_note"),
        source_values.getlist("from_sales_credit_note"),
        source_values.getlist("from_sales_debit_note"),
        source_values.getlist("from_sales_return"),
    )


def _reopen_petty_cash_replenishment_for_cancelled_payment(payment: PaymentEntry) -> None:
    """Devuelve la reposición a aprobada si su nota bancaria fue anulada."""
    replenishment = database.session.execute(
        database.select(PettyCashReplenishment)
        .where(PettyCashReplenishment.bank_debit_note_id == payment.id)
        .with_for_update()
    ).scalar_one_or_none()
    if replenishment is None or replenishment.status not in {"reembolsado", "abierto", "cerrado"}:
        return
    from cacao_accounting.internal_control_service import petty_cash_replenishment_settlement

    with petty_cash_replenishment_settlement(replenishment):
        replenishment.status = "aprobado"
        replenishment.bank_account_id = None
        replenishment.bank_debit_note_id = None
        replenishment.replenished_by = None
        # El flush debe ocurrir dentro del contexto que autoriza la transición:
        # el guard de inmutabilidad evalúa los cambios al vaciar la sesión y el
        # commit del llamador ya no tendría la autorización activa.
        database.session.flush()


def _apply_payment_cancellation_hooks(payment: PaymentEntry) -> None:
    """Revert payment relations and bank reconciliation links atomically."""
    _cancel_advance_settlement_journals(payment)
    _reopen_petty_cash_replenishment_for_cancelled_payment(payment)
    payment.unallocated_amount = Decimal("0")
    revert_relations_for_target("payment_entry", payment.id, reason="payment_cancelled")
    # #1228: el pago puede participar en varias partidas del mismo movimiento;
    # se descubren por ReconciliationItem y no solo por payment_entry_id.
    affected_transaction_ids = set(
        database.session.execute(
            database.select(ReconciliationItem.source_id).where(
                ReconciliationItem.source_type == "bank_transaction",
                ReconciliationItem.target_type == "payment_entry",
                ReconciliationItem.target_id == payment.id,
                ReconciliationItem.status != "cancelled",
            )
        ).scalars()
    )
    affected_transaction_ids.update(
        database.session.execute(database.select(BankTransaction.id).filter_by(payment_entry_id=payment.id)).scalars()
    )
    from cacao_accounting.internal_control_service import bank_reconciliation_transition

    database.session.execute(
        database.update(ReconciliationItem)
        .where(
            ReconciliationItem.target_type == "payment_entry",
            ReconciliationItem.target_id == payment.id,
            ReconciliationItem.status != "cancelled",
        )
        .values(status="cancelled")
    )
    database.session.flush()
    transactions = [
        transaction
        for transaction_id in affected_transaction_ids
        if (transaction := database.session.get(BankTransaction, transaction_id, with_for_update=True)) is not None
    ]
    with bank_reconciliation_transition(*transactions):
        for transaction in transactions:
            _refresh_bank_transaction_reconciliation(transaction)
        database.session.flush()
    references = database.session.execute(database.select(PaymentReference).filter_by(payment_id=payment.id)).scalars().all()
    affected_docs = {
        (reference.flow_source_type or reference.reference_type, reference.reference_id)
        for reference in references
        if (reference.flow_source_type or reference.reference_type) and reference.reference_id
    }
    for reference_type, reference_id in affected_docs:
        _refresh_payment_reference_document(reference_type, reference_id)


def _cancel_advance_settlement_journals(payment: PaymentEntry) -> None:
    """Cancel automatic GL nettings that depend on the cancelled payment."""
    from cacao_accounting.contabilidad.journal_service import cancel_submitted_journal

    relations = database.session.scalars(
        database.select(DocumentRelation).where(
            DocumentRelation.source_type == "payment_entry",
            DocumentRelation.source_id == str(payment.id),
            DocumentRelation.target_type == "journal_entry",
            DocumentRelation.relation_type == "advance_settlement",
            DocumentRelation.status == "active",
        )
    ).all()
    for relation in relations:
        journal = database.session.get(ComprobanteContable, relation.target_id, with_for_update=True)
        if journal is None or journal.status != "submitted":
            continue
        cancel_submitted_journal(
            str(journal.id),
            user_id=payment.cancelled_by,
            reason=f"Cancelación del anticipo {payment.document_no or payment.id}",
            commit=False,
        )


def _refresh_bank_transaction_reconciliation(transaction: BankTransaction) -> None:
    """Deriva is_reconciled y payment_entry_id de las partidas activas restantes."""
    remaining = database.session.execute(
        database.select(
            database.func.coalesce(
                database.func.sum(database.func.coalesce(ReconciliationItem.allocated_amount, ReconciliationItem.amount)),
                Decimal("0"),
            )
        ).where(
            ReconciliationItem.source_type == "bank_transaction",
            ReconciliationItem.source_id == transaction.id,
            ReconciliationItem.status != "cancelled",
        )
    ).scalar_one()
    amount = abs(Decimal(str(transaction.deposit or 0))) + abs(Decimal(str(transaction.withdrawal or 0)))
    transaction.is_reconciled = bool(amount > 0 and Decimal(str(remaining or 0)) >= amount)
    transaction.payment_entry_id = database.session.execute(
        database.select(ReconciliationItem.target_id)
        .where(
            ReconciliationItem.source_type == "bank_transaction",
            ReconciliationItem.source_id == transaction.id,
            ReconciliationItem.target_type == "payment_entry",
            ReconciliationItem.status != "cancelled",
        )
        .order_by(ReconciliationItem.created, ReconciliationItem.id)
        .limit(1)
    ).scalar_one_or_none()


# El dominio de pagos ejecuta los hooks registrados al cancelar un pago; Bancos
# aporta la limpieza de conciliaciones y relaciones sin que el core lo importe.
register_payment_cancellation_hook(_apply_payment_cancellation_hooks)


def create_payment(
    payload,
    *,
    actor_id: str,
    actor_name: str | None = None,
    authorization: str = "cash",
    post: bool = False,
    idempotency_key: str | None = None,
    destination_account_id: str | None = None,
    mode_of_payment_code: str | None = None,
):
    """Publica el servicio de creación de pagos sin dependencia HTTP."""
    from cacao_accounting.bancos.collection_service import create_payment as _create_payment

    return _create_payment(
        payload,
        actor_id=actor_id,
        actor_name=actor_name,
        authorization=authorization,
        post=post,
        idempotency_key=idempotency_key,
        destination_account_id=destination_account_id,
        mode_of_payment_code=mode_of_payment_code,
    )


def submit_payment(
    payment: PaymentEntry,
    *,
    actor_id: str,
    actor_name: str | None = None,
    authorization: str = "cash",
):
    """Publica el servicio de posteo de pagos sin dependencia HTTP."""
    from cacao_accounting.bancos.collection_service import submit_payment as _submit_payment

    return _submit_payment(
        payment,
        actor_id=actor_id,
        actor_name=actor_name,
        authorization=authorization,
    )


def create_customer_collection(
    *,
    company: str,
    actor_id: str,
    bank_account_id: str,
    currency: str,
    amount,
    invoice_id: str,
    reference_no: str | None = None,
    reference: str | None = None,
    external_reference: str | None = None,
    posting_date=None,
    mode_of_payment: str | None = None,
    mode_of_payment_code: str | None = None,
    destination_account_id: str | None = None,
    remarks: str | None = None,
    actor_name: str | None = None,
    authorization: str = "cash",
    idempotency_key: str | None = None,
    allocated_amount=None,
):
    """Publica el servicio de cobro de facturas sobre cuenta bancaria/caja."""
    from cacao_accounting.bancos.collection_service import create_customer_collection as _create_collection

    return _create_collection(
        company=company,
        actor_id=actor_id,
        bank_account_id=bank_account_id,
        currency=currency,
        amount=amount,
        invoice_id=invoice_id,
        reference_no=reference_no,
        reference=reference,
        external_reference=external_reference,
        posting_date=posting_date,
        mode_of_payment=mode_of_payment,
        mode_of_payment_code=mode_of_payment_code,
        destination_account_id=destination_account_id,
        remarks=remarks,
        actor_name=actor_name,
        authorization=authorization,
        idempotency_key=idempotency_key,
        allocated_amount=allocated_amount,
    )
