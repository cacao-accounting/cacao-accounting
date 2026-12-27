# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios para resolver series e identificadores documentales."""

from __future__ import annotations

import json
from datetime import date
from typing import cast

from cacao_accounting.database import (
    AccountingPeriod,
    ExternalCounter,
    ExternalCounterAuditLog,
    ExternalNumberUsage,
    FiscalYear,
    NamingSeries,
    Sequence,
    SeriesExternalCounterMap,
    SeriesSequenceMap,
    database,
)
from cacao_accounting.database.helpers import generate_identifier, get_active_naming_series
from cacao_accounting.default_scope import lock_default_scope
from sqlalchemy.exc import IntegrityError


from cacao_accounting.i18n import _


class IdentifierConfigurationError(ValueError):
    """Error controlado para configuraciones de series e identificadores."""


class ExternalNumberDuplicateError(IdentifierConfigurationError):
    """Error al intentar usar un numero externo ya registrado en el mismo contador."""


# Tipos de entidad bancaria — cada transacción bancaria tiene su propia serie.
BANK_PAYMENT_ENTITY_TYPES = ("bank_payment", "bank_receipt", "bank_transfer", "bank_debit_note", "bank_credit_note")

# Mapeo de payment_type a entity_type para la resolución de numeración.
PAYMENT_TYPE_TO_ENTITY_TYPE: dict[str, str] = {
    "pay": "bank_payment",
    "receive": "bank_receipt",
    "internal_transfer": "bank_transfer",
    "debit_note": "bank_debit_note",
    "credit_note": "bank_credit_note",
}

# -------------------------------------------------------------------------------------
# Parsing y validaciones de datos de entrada
# -------------------------------------------------------------------------------------


def parse_posting_date(posting_date_raw: date | str | None) -> date:
    """Normaliza la fecha contable para usarla en series y validaciones."""
    if isinstance(posting_date_raw, date):
        return posting_date_raw
    if not posting_date_raw:
        raise IdentifierConfigurationError(_("Debe indicar la fecha de contabilizacion."))

    try:
        return date.fromisoformat(str(posting_date_raw))
    except ValueError as exc:
        raise IdentifierConfigurationError(_("La fecha de contabilizacion es inválida.")) from exc


def validate_accounting_period(
    company: str | None,
    posting_date: date,
    allow_closing: bool = False,
    allow_fiscal_year_closing: bool = False,
) -> None:
    """Aplica el cierre contable y sus dos excepciones exclusivas de cierre.

    Compras, ventas, bancos e inventario deben postear con ``allow_closing=False`` y
    quedan bloqueados cuando el período está cerrado o deshabilitado, así como en
    un año fiscal cerrado. ``allow_closing=True`` desbloquea únicamente los
    períodos cerrados o deshabilitados para los comprobantes de cierre operativo.
    El asiento de cierre de año fiscal (``is_fiscal_year_closing``, creado
    exclusivamente por el servicio de cierre) usa ``allow_fiscal_year_closing=True``
    para numerar y postear dentro del propio año que cierra.
    """
    if not company:
        raise IdentifierConfigurationError(_("Debe indicar la compañía del documento."))

    closed_fiscal_year = database.session.execute(
        database.select(FiscalYear)
        .filter_by(entity=company, is_closed=True)
        .where(FiscalYear.year_start_date <= posting_date)
        .where(FiscalYear.year_end_date >= posting_date)
    ).scalar_one_or_none()

    if closed_fiscal_year and not allow_fiscal_year_closing:
        raise IdentifierConfigurationError(_("No puede registrar documentos en un año fiscal cerrado."))

    period = resolve_accounting_period(company, posting_date)

    if period and bool(period.is_closed) and not allow_closing:
        raise IdentifierConfigurationError(_("No puede registrar documentos en un periodo contable cerrado."))

    if period and not bool(period.enabled) and not allow_closing:
        raise IdentifierConfigurationError(_("No puede registrar documentos en un periodo contable deshabilitado."))


def resolve_accounting_period(company: str, posting_date: date) -> AccountingPeriod:
    """Resuelve el único período que cubre una fecha para la compañía.

    El período debe tener un año fiscal asociado, de la misma compañía, que
    cubra todo el rango del período (#1287). Sin ese vínculo la evidencia GL
    quedaría con ``fiscal_year_id`` nulo y la anulación posterior no podría
    resolver el período original.
    """
    periods = (
        database.session.execute(
            database.select(AccountingPeriod)
            .filter_by(entity=company)
            .where(AccountingPeriod.start <= posting_date)
            .where(AccountingPeriod.end >= posting_date)
            .order_by(AccountingPeriod.start.desc(), AccountingPeriod.id)
        )
        .scalars()
        .all()
    )
    if not periods:
        raise IdentifierConfigurationError(_("No existe un periodo contable configurado para la fecha indicada."))
    if len(periods) > 1:
        raise IdentifierConfigurationError(_("La fecha corresponde a más de un periodo contable."))
    period = periods[0]
    fiscal_year = database.session.get(FiscalYear, period.fiscal_year_id) if period.fiscal_year_id else None
    if (
        fiscal_year is None
        or fiscal_year.entity != company
        or fiscal_year.year_start_date > period.start
        or fiscal_year.year_end_date < period.end
    ):
        raise IdentifierConfigurationError(_("El periodo contable no tiene un año fiscal válido para la compañía."))
    return period


def enforce_single_default_series(entity_type: str, company: str | None, exclude_id: str | None = None) -> None:
    """Garantiza que solo exista una serie predeterminada activa por entity_type + company.

    Desmarca como predeterminadas las demas series para la misma combinacion
    entity_type + company antes de marcar la nueva como predeterminada.

    Args:
        entity_type: Tipo de entidad (ej: 'sales_invoice')
        company: Codigo de compania o None para series globales
        exclude_id: ID de la serie que se quiere mantener como predeterminada (se excluye del reset)
    """
    lock_default_scope("naming_series", entity_type, company)
    query = database.select(NamingSeries).filter(
        NamingSeries.entity_type == entity_type,
        NamingSeries.is_default.is_(True),
    )

    if company:
        query = query.filter(NamingSeries.company == company)
    else:
        query = query.filter(NamingSeries.company.is_(None))

    query = query.with_for_update().execution_options(populate_existing=True)
    existing_defaults = database.session.execute(query).scalars().all()
    for series in existing_defaults:
        if series.id != exclude_id:
            series.is_default = False

    database.session.flush()


# -------------------------------------------------------------------------------------
# Seleccion de series internas
# -------------------------------------------------------------------------------------


def _pick_naming_series(entity_type: str, company: str | None, naming_series_id: str | None) -> NamingSeries:
    """Selecciona la serie activa por doctype y compania.

    Orden de preferencia:
    1. Serie explicitamente solicitada (naming_series_id)
    2. Serie marcada como predeterminada para la compania
    3. Primera serie activa de la compania (orden alfabetico)
    4. Primera serie global activa
    5. Serie creada automaticamente por bootstrap
    """
    if naming_series_id:
        selected = database.session.get(NamingSeries, naming_series_id)
        if not selected or not selected.is_active:
            raise IdentifierConfigurationError(_("La serie seleccionada no existe o está inactiva."))
        if selected.entity_type != entity_type:
            raise IdentifierConfigurationError(_("La serie seleccionada no coincide con el tipo de documento."))
        if selected.company not in (None, company):
            raise IdentifierConfigurationError(_("La serie seleccionada no pertenece a la compañía indicada."))
        return selected

    candidates = get_active_naming_series(entity_type=entity_type, company=company)
    if not candidates:
        return _create_default_series(entity_type=entity_type, company=company)

    exact_company_matches = [series for series in candidates if series.company == company]
    company_defaults = [series for series in exact_company_matches if series.is_default]
    if company_defaults:
        return sorted(company_defaults, key=lambda row: row.name)[0]

    if exact_company_matches:
        return sorted(exact_company_matches, key=lambda row: row.name)[0]

    global_matches = [series for series in candidates if series.company is None]
    global_defaults = [series for series in global_matches if series.is_default]
    if global_defaults:
        return sorted(global_defaults, key=lambda row: row.name)[0]

    return sorted(global_matches, key=lambda row: row.name)[0]


def ensure_default_naming_series_for_company(company: str, entity_types: list[str] | None = None) -> None:
    """Crea las series predeterminadas para una compañia cuando no existen."""
    if entity_types is None:
        entity_types = [
            "journal_entry",
            "exchange_revaluation",
            "sales_invoice",
            "purchase_invoice",
            "import_landed_cost",
            "payment_entry",
            "stock_entry",
            "purchase_order",
            "purchase_receipt",
            "purchase_request",
            "purchase_quotation",
            "supplier_quotation",
            "purchase_request_comparison",
            "sales_order",
            "sales_request",
            "sales_quotation",
            "delivery_note",
            "bank_payment",
            "bank_receipt",
            "bank_transfer",
            "bank_debit_note",
            "bank_credit_note",
            "petty_cash_voucher",
            "petty_cash_expense",
            "petty_cash_reconciliation",
            "petty_cash_replenishment",
            "arap_settlement",
        ]
    for entity_type in entity_types:
        lock_default_scope("naming_series", entity_type, company)
        existing = _locked_default_series(entity_type, company)
        if existing:
            continue
        reusable = (
            database.session.execute(
                database.select(NamingSeries)
                .filter_by(entity_type=entity_type, company=company, is_active=True)
                .order_by(NamingSeries.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .first()
        )
        if reusable is not None:
            reusable.is_default = True
            _ensure_series_sequence(reusable)
            database.session.flush()
            continue
        _create_default_series(entity_type, company)


def ensure_global_naming_series(entity_types: list[str] | None = None) -> None:
    """Crea las series globales (company=None) para terceros e items.

    Estas series no pertenecen a ninguna compania en particular y se usan
    para entidades que no estan vinculadas a un documento con fecha contable
    (clientes, proveedores, articulos).
    """
    if entity_types is None:
        entity_types = ["customer", "supplier", "item"]
    for entity_type in entity_types:
        lock_default_scope("naming_series", entity_type, None)
        existing = _locked_default_series(entity_type, None)
        if existing:
            continue

        code = _default_entity_code(entity_type)
        reusable = (
            database.session.execute(
                database.select(NamingSeries)
                .filter_by(
                    entity_type=entity_type,
                    company=None,
                    name=f"Global-{code}",
                    is_active=True,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .first()
        )
        if reusable is not None:
            reusable.is_default = True
            _ensure_series_sequence(reusable)
            database.session.flush()
            continue

        padding = 6 if entity_type == "item" else 5
        prefix_template = f"{code}-"

        sequence = Sequence(
            name=f"Global {entity_type} sequence",
            current_value=0,
            increment=1,
            padding=padding,
            reset_policy="never",
        )
        database.session.add(sequence)
        database.session.flush()

        naming_series = NamingSeries(
            name=f"Global-{code}",
            entity_type=entity_type,
            company=None,
            prefix_template=prefix_template,
            is_active=True,
            is_default=True,
        )
        database.session.add(naming_series)
        database.session.flush()

        database.session.add(
            SeriesSequenceMap(
                naming_series_id=naming_series.id,
                sequence_id=sequence.id,
                priority=0,
                condition=None,
            )
        )
        database.session.flush()


def generate_entity_code(
    entity_type: str,
    entity_id: str,
    company: str | None = None,
    naming_series_id: str | None = None,
) -> str:
    """Genera un codigo secuencial para una entidad usando la naming series.

    Resuelve la naming series activa y su secuencia asociada, luego delega en
    :func:`generate_identifier` para producir el codigo final.

    Args:
        entity_type: Tipo de entidad (ej: 'customer', 'supplier', 'item')
        entity_id: ID del registro que recibira el codigo
        company: Codigo de compania (opcional, para series por compania)
        naming_series_id: ID de serie solicitada; si no se indica, se usa la
            serie predeterminada activa.

    Returns:
        Codigo generado. Ejemplo: 'CUSTM-00001'
    """
    naming_series = _pick_naming_series(
        entity_type=entity_type,
        company=company,
        naming_series_id=naming_series_id,
    )
    sequence_id = _pick_sequence_id(naming_series.id)
    return generate_identifier(
        entity_type=entity_type,
        entity_id=entity_id,
        posting_date=date.today(),
        company=company,
        naming_series_id=naming_series.id,
        sequence_id=sequence_id,
    )


def _default_entity_code(entity_type: str) -> str:
    """Devuelve abreviacion de doctype para prefijos de series."""
    map_codes = {
        "purchase_request": "PREQ",
        "purchase_quotation": "RFQ",
        "supplier_quotation": "SPQ",
        "purchase_request_comparison": "CMP",
        "purchase_order": "PO",
        "purchase_receipt": "PR",
        "purchase_invoice": "PI",
        "import_landed_cost": "ILC",
        "sales_order": "SO",
        "sales_request": "SR",
        "delivery_note": "DN",
        "sales_invoice": "SI",
        "sales_quotation": "SQ",
        "payment_entry": "PAY",
        "exchange_revaluation": "EXR",
        "stock_entry": "STE",
        "customer": "CUSTM",
        "supplier": "SUPLR",
        "item": "ITEM",
        "bank_payment": "BPAY",
        "bank_receipt": "BREC",
        "bank_transfer": "BTRF",
        "bank_debit_note": "BDBN",
        "bank_credit_note": "BCRN",
        "petty_cash_voucher": "PCV",
        "petty_cash_expense": "PCEXP",
        "petty_cash_reconciliation": "PCREC",
        "petty_cash_replenishment": "PCREP",
        "arap_settlement": "ARAPSET",
    }
    return map_codes.get(entity_type, entity_type[:3].upper())


def _locked_default_series(entity_type: str, company: str | None) -> NamingSeries | None:
    """Devuelve una sola serie predeterminada y normaliza duplicados heredados.

    La consulta bloquea todas las filas predeterminadas del ámbito. Si existen
    duplicados de versiones anteriores, conserva la primera por identificador
    y retira el flag a las demás para que las siguientes lecturas no fallen con
    ``MultipleResultsFound``.
    """
    rows = list(
        database.session.execute(
            database.select(NamingSeries)
            .filter_by(entity_type=entity_type, company=company, is_default=True)
            .order_by(NamingSeries.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    if not rows:
        return None
    keeper = rows[0]
    changed = False
    for row in rows[1:]:
        row.is_default = False
        changed = True
    if changed:
        database.session.flush()
    return keeper


def _ensure_series_sequence(series: NamingSeries) -> None:
    """Asegura que una serie reutilizable tenga al menos una secuencia mapeada."""
    mapping = (
        database.session.execute(database.select(SeriesSequenceMap).filter_by(naming_series_id=series.id)).scalars().first()
    )
    if mapping is not None:
        return
    sequence = Sequence(
        name=f"{series.name} sequence",
        current_value=0,
        increment=1,
        padding=6 if series.entity_type == "item" else 5,
        reset_policy="never",
    )
    database.session.add(sequence)
    database.session.flush()
    database.session.add(
        SeriesSequenceMap(
            naming_series_id=series.id,
            sequence_id=sequence.id,
            priority=0,
            condition=None,
        )
    )
    database.session.flush()


def _create_default_series(entity_type: str, company: str | None) -> NamingSeries:
    """Crea una serie y secuencia por defecto para compania + doctype.

    La serie creada automaticamente se marca como predeterminada (is_default=True)
    ya que es la primera y unica para esta combinacion.
    """
    lock_default_scope("naming_series", entity_type, company)
    existing = _locked_default_series(entity_type, company)
    if existing:
        if existing.is_active:
            return existing
        raise IdentifierConfigurationError(_("La serie seleccionada no existe o está inactiva."))

    code = _default_entity_code(entity_type)
    prefix_template = f"*COMP*-{code}-*YYYY*-*MM*-"
    sequence = Sequence(
        name=f"{company} {entity_type} sequence",
        current_value=0,
        increment=1,
        padding=5,
        reset_policy="monthly" if "*MM*" in prefix_template or "*MMM*" in prefix_template else "yearly",
    )
    database.session.add(sequence)
    database.session.flush()

    naming_series = NamingSeries(
        name=f"{company}-{code}",
        entity_type=entity_type,
        company=company,
        prefix_template=prefix_template,
        is_active=True,
        is_default=True,
    )
    database.session.add(naming_series)
    database.session.flush()

    database.session.add(
        SeriesSequenceMap(
            naming_series_id=naming_series.id,
            sequence_id=sequence.id,
            priority=0,
            condition=None,
        )
    )
    database.session.flush()
    return naming_series


def _pick_sequence_id(naming_series_id: str, context: dict | None = None) -> str:
    """Selecciona la secuencia aplicable de menor prioridad para la serie.

    Los mapeos pueden declarar una condición JSON (banco, método de pago u otra
    dimensión del documento). Se recorre por prioridad ascendente y se usa el
    primer mapeo cuya condición coincida con el contexto; un mapeo sin
    condición actúa como fallback.
    """
    mappings = (
        database.session.execute(
            database.select(SeriesSequenceMap)
            .filter_by(naming_series_id=naming_series_id)
            .order_by(SeriesSequenceMap.priority.asc(), SeriesSequenceMap.id.asc())
        )
        .scalars()
        .all()
    )
    for mapping in mappings:
        if _condition_matches(mapping.condition, context or {}):
            return mapping.sequence_id

    raise IdentifierConfigurationError(_("La serie seleccionada no tiene una secuencia asociada."))


# -------------------------------------------------------------------------------------
# Seleccion de contadores externos (GAP 4 & GAP 5)
# -------------------------------------------------------------------------------------


def _condition_matches(condition_json: str | None, context: dict) -> bool:
    """Evalua si condition_json es compatible con el contexto dado.

    Una condicion nula/vacia siempre coincide (es el contador predeterminado).
    Una condicion no nula solo coincide si TODOS sus pares clave:valor
    estan presentes en el contexto con el mismo valor.

    Args:
        condition_json: JSON serializado de condiciones (puede ser None)
        context: Diccionario de contexto del documento (payment_method, bank_account_id, etc.)

    Returns:
        True si la condicion aplica para el contexto dado.
    """
    if not condition_json:
        return True
    try:
        conditions = json.loads(condition_json)
    except ValueError:
        return False
    if not isinstance(conditions, dict):
        return False
    return all(context.get(k) == v for k, v in conditions.items())


def _resolve_external_counter(
    naming_series_id: str,
    context: dict | None = None,
    explicit_counter_id: str | None = None,
    company: str | None = None,
) -> ExternalCounter | None:
    """Resuelve el contador externo mas apropiado para una serie dada.

    Orden de resolucion:
    1. Si explicit_counter_id se provee, usarlo directamente (validando que exista y este activo).
    2. Buscar en SeriesExternalCounterMap para la serie, descartando los
       contadores que pertenezcan a otra compania antes de priorizar:
       a. Filtrar candidatos con condicion que coincida con el contexto.
       b. Priorizar por numero de condiciones coincidentes (mas especifico primero).
       c. Fallback: entry sin condicion (condition_json IS NULL).
    3. Si no hay mapeo elegible, retornar None (sin contador externo).

    Args:
        naming_series_id: ID de la NamingSeries activa
        context: Contexto del documento (payment_method, bank_account_id, etc.)
        explicit_counter_id: ID de ExternalCounter explicitamente seleccionado
        company: Compania del documento; los mapeos de otra compania no compiten

    Returns:
        ExternalCounter seleccionado o None si no aplica contador externo.
    """
    if explicit_counter_id:
        return _get_explicit_counter(explicit_counter_id)

    return _resolve_counter_from_mappings(naming_series_id, context, company)


def _get_explicit_counter(explicit_counter_id: str) -> ExternalCounter:
    """Obtiene un contador externo explícitamente seleccionado."""
    counter = database.session.get(ExternalCounter, explicit_counter_id)
    if not counter:
        raise IdentifierConfigurationError(_("El contador externo indicado no existe."))
    if not counter.is_active:
        raise IdentifierConfigurationError(_("El contador externo indicado está inactivo."))
    return counter


def _resolve_counter_from_mappings(
    naming_series_id: str, context: dict | None, company: str | None = None
) -> ExternalCounter | None:
    """Resuelve contador externo desde mapeos de serie de la compania."""
    ctx = context or {}

    mappings = (
        database.session.execute(
            database.select(SeriesExternalCounterMap)
            .filter_by(naming_series_id=naming_series_id)
            .order_by(SeriesExternalCounterMap.priority.asc())
        )
        .scalars()
        .all()
    )

    if not mappings:
        return None

    matched_with_condition, fallback = _collect_matching_counters(list(mappings), ctx, company)

    if matched_with_condition:
        best = sorted(matched_with_condition, key=lambda x: -x[1])[0][0]
        return database.session.get(ExternalCounter, best.external_counter_id)

    if fallback:
        return database.session.get(ExternalCounter, fallback.external_counter_id)

    return None


def _collect_matching_counters(
    mappings: "list | tuple", ctx: dict, company: str | None = None
) -> tuple[list[tuple[SeriesExternalCounterMap, int]], SeriesExternalCounterMap | None]:
    """Clasifica mapeos elegibles en candidatos con condición y fallback.

    Un mapeo solo compite cuando su contador está activo y pertenece a la
    compañía del documento. Así una regla ajena de mayor prioridad no desplaza
    ni bloquea el contador propio.
    """
    matched_with_condition: list[tuple[SeriesExternalCounterMap, int]] = []
    fallback: SeriesExternalCounterMap | None = None

    for mapping in mappings:
        if not mapping.external_counter_id:
            continue
        counter = database.session.get(ExternalCounter, mapping.external_counter_id)
        if not counter or not counter.is_active:
            continue
        if company is not None and counter.company != company:
            continue
        if not mapping.condition_json:
            if fallback is None:
                fallback = mapping
        elif _condition_matches(mapping.condition_json, ctx):
            num_conditions = _count_conditions(mapping.condition_json)
            matched_with_condition.append((mapping, num_conditions))

    return matched_with_condition, fallback


def _count_conditions(condition_json: str) -> int:
    """Cuenta el número de condiciones en un JSON."""
    try:
        return len(json.loads(condition_json))
    except ValueError:
        return 0


# -------------------------------------------------------------------------------------
# Asignacion de identificador completo (interno + externo)
# -------------------------------------------------------------------------------------


def assign_document_identifier(
    *,
    document: object,
    entity_type: str,
    posting_date_raw: date | str | None,
    naming_series_id: str | None,
    external_counter_id: str | None = None,
    external_number: str | None = None,
    external_context: dict | None = None,
    allow_closing: bool = False,
    allow_fiscal_year_closing: bool = False,
) -> None:
    """Asigna document_no, naming_series_id y (opcionalmente) external_number a un documento.

    La asignacion es irreversible para conservar consecutivos rigurosos: si el
    documento ya tiene `document_no`, esta funcion no renumera, no consume una
    nueva secuencia y no modifica numeracion interna o externa. Si el numero se
    genero con compania, fecha o serie incorrecta, el registro debe anularse y
    crearse uno nuevo.

    El flujo completo es:
    1. Validar y normalizar posting_date.
    2. Validar periodo contable no cerrado.
    3. Seleccionar NamingSeries activa.
    4. Generar identificador interno (document_no).
    5. Resolver contador externo si aplica (serie tiene mapeo o se indica explicitamente).
    6. Validar unicidad del numero externo.
    7. Persistir external_counter_id + external_number en el documento.
    8. Registrar uso en ExternalNumberUsage + actualizar last_used.

    Args:
        document: Objeto ORM con campos company, id, posting_date, document_no, etc.
        entity_type: Tipo de entidad (ej: 'payment_entry')
        posting_date_raw: Fecha de contabilizacion (date, str ISO o None)
        naming_series_id: ID de NamingSeries explicitamente seleccionada (o None para autoseleccion)
        external_counter_id: ID de ExternalCounter explicitamente seleccionado (o None)
        external_number: Numero externo fisico a usar (o None para usar el sugerido por el contador)
        external_context: Contexto adicional para seleccion contextual de contador (payment_method, etc.)
        allow_closing: Permite asignar identificador en periodos cerrados si es comprobante de cierre.
        allow_fiscal_year_closing: Exclusivo del asiento de cierre de año fiscal: permite
            asignar identificador dentro del propio año fiscal que se cierra.
    """
    if str(getattr(document, "document_no", "") or "").strip():
        return

    posting_date = parse_posting_date(posting_date_raw)
    company = getattr(document, "company", None)
    validate_accounting_period(
        company=company,
        posting_date=posting_date,
        allow_closing=allow_closing,
        allow_fiscal_year_closing=allow_fiscal_year_closing,
    )
    company_code = cast(str, company)

    # 1. Identificador interno
    naming_series = _pick_naming_series(
        entity_type=entity_type,
        company=company_code,
        naming_series_id=naming_series_id,
    )
    sequence_id = _pick_sequence_id(naming_series.id, external_context)
    # #1982: resolver y validar el contador antes de asignar el número interno;
    # una referencia inactiva no debe dejar document_no parcial.
    counter = None
    if not (external_context and external_context.get("disable_external_counter")):
        counter = _resolve_external_counter(
            naming_series_id=naming_series.id,
            context=external_context,
            explicit_counter_id=external_counter_id,
            company=company_code,
        )
    if counter and counter.company != company_code:
        raise IdentifierConfigurationError(_("El contador externo no pertenece a la compañía indicada."))

    # #2332: el rechazo determinista del número externo (prefijo o duplicado
    # conocido) ocurre antes de consumir la secuencia interna. La generación y
    # el registro del número se confirman o revierten juntos, de modo que una
    # carrera de unicidad tampoco deja document_no ni consumo parcial.
    external_value: str | None = None
    if counter is not None:
        external_value = external_number or counter.next_suggested_formatted
        _validate_external_number(counter, external_value)

    with database.session.begin_nested():
        identifier = generate_identifier(
            entity_type=entity_type,
            entity_id=getattr(document, "id"),
            posting_date=posting_date,
            company=company_code,
            naming_series_id=naming_series.id,
            sequence_id=sequence_id,
        )
        if counter is not None and external_value is not None:
            _register_external_number(
                counter=counter,
                external_number=external_value,
                entity_type=entity_type,
                entity_id=getattr(document, "id"),
            )

    setattr(document, "posting_date", posting_date)
    setattr(document, "naming_series_id", naming_series.id)
    setattr(document, "document_no", identifier)

    # 2. Identificador externo (opcional)
    if counter is not None and external_value is not None:
        setattr(document, "external_counter_id", counter.id)
        setattr(document, "external_number", external_value)


def _validate_and_register_external_number(
    *,
    counter: ExternalCounter,
    external_number: str,
    entity_type: str,
    entity_id: str,
) -> None:
    """Valida y registra el uso de un numero externo.

    Raises:
        ExternalNumberDuplicateError: Si el numero ya fue utilizado con este contador.
        IdentifierConfigurationError: Si el numero no respeta el prefijo del contador.
    """
    _validate_external_number(counter, external_number)
    _register_external_number(
        counter=counter,
        external_number=external_number,
        entity_type=entity_type,
        entity_id=entity_id,
    )


def _validate_external_number(counter: ExternalCounter, external_number: str) -> None:
    """Rechaza un número externo con prefijo inválido o ya registrado.

    No muta el contador, el documento ni la sesión: el llamador puede invocarlo
    antes de consumir la secuencia interna.

    Raises:
        ExternalNumberDuplicateError: Si el numero ya fue utilizado con este contador.
        IdentifierConfigurationError: Si el numero no respeta el prefijo del contador.
    """
    prefix = counter.prefix or ""
    if prefix and not external_number.startswith(prefix):
        raise IdentifierConfigurationError(
            _("El número externo debe comenzar con el prefijo '%(prefix)s'.") % {"prefix": prefix}
        )

    existing = database.session.execute(
        database.select(ExternalNumberUsage).filter_by(
            external_counter_id=counter.id,
            external_number=external_number,
        )
    ).scalar_one_or_none()

    if existing:
        raise ExternalNumberDuplicateError(
            _(
                "El número externo '%(external_number)s' ya fue utilizado en este contador "
                "por el documento %(entity_type)s/%(entity_id)s."
            )
            % {
                "external_number": external_number,
                "entity_type": existing.entity_type,
                "entity_id": existing.entity_id,
            }
        )


def _register_external_number(
    *,
    counter: ExternalCounter,
    external_number: str,
    entity_type: str,
    entity_id: str,
) -> None:
    """Registra el uso del número externo y actualiza la sugerencia.

    La escritura ocurre en un savepoint para que una colisión de unicidad
    concurrente revierta solo este registro y deje la sesión utilizable.

    Raises:
        ExternalNumberDuplicateError: Si otro proceso registró el mismo número.
    """
    prefix = counter.prefix or ""
    raw = external_number[len(prefix) :]
    try:
        sequence_value = int(raw)
    except ValueError:
        sequence_value = None

    usage = ExternalNumberUsage(
        external_counter_id=counter.id,
        external_number=external_number,
        entity_type=entity_type,
        entity_id=entity_id,
        sequence_value=sequence_value,
    )
    try:
        with database.session.begin_nested():
            database.session.add(usage)
            if sequence_value is not None:
                # #2371: actualiza last_used como máximo monotónico bajo la
                # propia fila. Un contador cargado antes de otra confirmación
                # no puede retroceder el valor ya persistido.
                database.session.execute(
                    database.update(ExternalCounter)
                    .where(
                        ExternalCounter.id == counter.id,
                        database.or_(
                            ExternalCounter.last_used.is_(None),
                            ExternalCounter.last_used < sequence_value,
                        ),
                    )
                    .values(last_used=sequence_value)
                    .execution_options(synchronize_session="fetch")
                )
                database.session.expire(counter, ["last_used"])
            database.session.flush()
    except IntegrityError as exc:
        raise ExternalNumberDuplicateError(
            _("El número externo '%(external_number)s' ya fue utilizado en este contador.")
            % {"external_number": external_number}
        ) from exc


# -------------------------------------------------------------------------------------
# External Counter Services (ajuste manual con auditoria)
# -------------------------------------------------------------------------------------


def adjust_external_counter(
    *,
    external_counter_id: str,
    new_last_used: int,
    reason: str,
    changed_by: str | None = None,
) -> None:
    """Ajusta el ultimo numero usado de un contador externo con auditoria obligatoria.

    Esta operacion exige un motivo explicito. Cada ajuste queda registrado
    en ExternalCounterAuditLog con el valor anterior, el nuevo valor, el usuario
    y la fecha del cambio.

    Args:
        external_counter_id: ID del ExternalCounter a ajustar
        new_last_used: Nuevo valor para last_used
        reason: Motivo obligatorio del ajuste (no puede estar vacio)
        changed_by: ID del usuario que realiza el ajuste

    Raises:
        IdentifierConfigurationError: Si el contador no existe, esta inactivo
                                      o el motivo esta vacio
    """
    if not reason or not reason.strip():
        raise IdentifierConfigurationError(_("Debe indicar el motivo del ajuste del contador externo."))
    if new_last_used < 0:
        raise IdentifierConfigurationError(_("El último número usado no puede ser negativo."))

    counter = database.session.get(ExternalCounter, external_counter_id)
    if not counter:
        raise IdentifierConfigurationError(_("El contador externo indicado no existe."))
    if not counter.is_active:
        raise IdentifierConfigurationError(_("El contador externo indicado está inactivo."))

    previous_value = counter.last_used or 0

    audit_entry = ExternalCounterAuditLog(
        external_counter_id=counter.id,
        previous_value=previous_value,
        new_value=new_last_used,
        reason=reason.strip(),
        changed_by=changed_by,
    )
    database.session.add(audit_entry)
    counter.last_used = new_last_used
    database.session.flush()
