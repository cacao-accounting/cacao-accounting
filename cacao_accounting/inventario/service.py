# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de inventario para UOM, lote/serial y reconstruccion de bins."""

from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal, InvalidOperation
from datetime import date
from typing import Any, Mapping, Sequence

from flask_login import current_user
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError

from cacao_accounting.database import (
    Accounts,
    Batch,
    CostCenter,
    Currency,
    Entity,
    ImportLandedCost,
    ImportLandedCostItem,
    Item,
    ItemAccount,
    ItemCategory,
    ItemUOMConversion,
    PurchaseInvoiceItem,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseQuotation,
    PurchaseQuotationItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseRequest,
    PurchaseRequestItem,
    SalesInvoiceItem,
    SalesInvoice,
    SalesOrder,
    SalesOrderItem,
    SalesQuotation,
    SalesQuotationItem,
    SalesRequest,
    SalesRequestItem,
    SerialNumber,
    StockBin,
    StockLedgerEntry,
    StockValuationLayer,
    StockEntryItem,
    StockEntry,
    SupplierQuotation,
    SupplierQuotationItem,
    DeliveryNote,
    DeliveryNoteItem,
    database,
    UOM,
    Warehouse,
    obtiene_texto_unico,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.runtime_mode import is_desktop_mode

from cacao_accounting.master_data_authorization import require_master_action, require_master_company_action


from cacao_accounting.i18n import _
from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.numbers import MAX_CURRENCY_DECIMALS, coerce_decimal, format_decimal_plain, quantize_scale

EL_NUMERO_DE_SERIE_YA_ESTA_REGISTRADO_PARA_OTRO_ = "El número de serie ya está registrado para otro artículo."


class InventoryServiceError(ValueError):
    """Error controlado de servicios de inventario."""


class InsufficientStockError(InventoryServiceError):
    """Error estable cuando una operación no puede reservar existencias."""

    code = "insufficient_stock"

    def __init__(self, item_code: str, warehouse: str, available: Decimal, required: Decimal) -> None:
        """Conserva datos estructurados para que una integración clasifique el rechazo."""
        self.item_code = item_code
        self.warehouse = warehouse
        self.available = available
        self.required = required
        message = _(
            "Stock insuficiente para %(item_code)s en %(warehouse)s: disponible %(available)s, requerido %(required)s."
        ) % {
            "item_code": item_code,
            "warehouse": warehouse,
            "available": format_decimal_plain(available),
            "required": format_decimal_plain(required),
        }
        super().__init__(message)


def validate_stock_reconciliation_line_keys(
    company: str | None, lines: Sequence[tuple[str | None, str | None] | tuple[str | None, str | None, str | None]]
) -> None:
    """Rechaza saldos repetidos de artículo, bodega y dimensión de lote/serial."""
    seen: set[tuple[str, str, str, str]] = set()
    for raw_line in lines:
        item_code, warehouse = raw_line[0], raw_line[1]
        dimension = raw_line[2] if len(raw_line) > 2 else None
        normalized_item = str(item_code or "").strip()
        normalized_warehouse = str(warehouse or "").strip()
        if not normalized_item or not normalized_warehouse:
            continue
        key = (
            str(company or "").strip(),
            normalized_item,
            normalized_warehouse,
            str(dimension or "").strip(),
        )
        if key in seen:
            raise InventoryServiceError(_("La conciliación no puede repetir el mismo artículo y bodega."))
        seen.add(key)


def validate_default_warehouse(warehouse_code: str | None, action: str = "crear") -> None:
    """Validate the default warehouse and the user's company access."""
    if not warehouse_code:
        return
    warehouse = database.session.execute(select(Warehouse).filter_by(code=warehouse_code)).scalar_one_or_none()
    if warehouse is None:
        raise InventoryServiceError(_("La bodega predeterminada no existe."))
    if not warehouse.is_active:
        raise InventoryServiceError(_("La bodega predeterminada está inactiva."))
    require_master_company_action("inventory", action, [warehouse.company])


@dataclass(frozen=True)
class ItemUOMRow:
    """Fila de conversion de UOM para un item."""

    uom_code: str
    conversion_factor: Decimal


@dataclass(frozen=True)
class ItemAccountRow:
    """Fila de cuenta contable por compania para un item."""

    company: str
    expense_account_id: str | None
    cost_center_code: str | None = None
    income_account_id: str | None = None
    cogs_account_id: str | None = None
    stock_adjustment_account_id: str | None = None
    stock_adjustment_provided: bool = True


@dataclass(frozen=True)
class ItemParams:
    """Parametros para crear o actualizar un item de inventario."""

    name: str
    description: str | None = None
    item_type: str = "goods"
    is_stock_item: bool = False
    is_purchase_item: bool = True
    is_sale_item: bool = True
    item_category_id: str | None = None
    default_uom: str = ""
    purchase_uom: str | None = None
    sale_uom: str | None = None
    weight: Decimal | None = None
    weight_uom: str | None = None
    volume: Decimal | None = None
    volume_uom: str | None = None
    default_warehouse_id: str | None = None
    default_supplier_id: str | None = None
    allow_negative_stock: bool = False
    min_stock_qty: Decimal | None = None
    max_stock_qty: Decimal | None = None
    reorder_level: Decimal | None = None
    standard_rate: Decimal | None = None
    last_purchase_rate: Decimal | None = None
    currency: str | None = None
    brand: str | None = None
    model_name: str | None = None
    barcode: str | None = None
    has_batch: bool = False
    has_serial_no: bool = False
    has_expiry_date: bool = False
    uom_rows: list[ItemUOMRow] | None = None
    account_rows: list[ItemAccountRow] | None = None


def _decimal_value(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError) as exc:
        raise InventoryServiceError(_("La conversion UOM debe ser un numero valido.")) from exc


def _positive_uom_factor(value: Any) -> Decimal:
    """Validate a positive UOM factor within the storage column's precision."""
    try:
        factor = coerce_decimal(value, "factor de conversión UOM", positive=True, max_fractional_digits=9)
    except ValueError as exc:
        raise InventoryServiceError(str(exc)) from exc
    if factor.adjusted() > 10:
        raise InventoryServiceError(_("El factor de conversión excede la precisión admitida por la base de datos."))
    return factor


@dataclass(frozen=True)
class BatchParams:
    """Parametros para crear un lote de inventario."""

    item_code: str
    batch_no: str
    expiry_date: date | None = None
    manufacturing_date: date | None = None
    description: str | None = None
    is_active: bool = True


def validate_batch_params(params: BatchParams) -> Item:
    """Valida que un lote nuevo sea consistente con el maestro de items.

    Reglas alineadas con el motor de posteo (:func:`validate_batch_serial`):
    solo items inventariables con control de lote admiten lotes, el numero de
    lote es unico por item y los items con control de vencimiento exigen fecha
    de vencimiento al crear el lote.
    """
    batch_no = (params.batch_no or "").strip()
    item = database.session.execute(select(Item).filter_by(code=params.item_code)).scalar_one_or_none()
    if item is None:
        raise InventoryServiceError(_("El item '%(item_code)s' no existe.") % {"item_code": params.item_code})
    if not item.is_stock_item or not (item.has_batch or item.has_expiry_date):
        raise InventoryServiceError(_("Solo los artículos de inventario con control de lote admiten lotes."))
    if not batch_no:
        raise InventoryServiceError(_("El número de lote es obligatorio."))
    existing = database.session.execute(select(Batch).filter_by(item_code=item.code, batch_no=batch_no)).scalar_one_or_none()
    if existing is not None:
        raise InventoryServiceError(
            _("El lote '%(batch_no)s' ya existe para el item %(item_code)s.") % {"batch_no": batch_no, "item_code": item.code}
        )
    if item.has_expiry_date and params.expiry_date is None:
        raise InventoryServiceError(_("El item controla vencimiento: el lote requiere fecha de vencimiento."))
    if params.manufacturing_date and params.expiry_date and params.expiry_date < params.manufacturing_date:
        raise InventoryServiceError(_("La fecha de vencimiento no puede ser anterior a la fecha de fabricación."))
    return item


def create_batch(params: BatchParams) -> Batch:
    """Crea un lote de inventario validado contra el maestro de items."""
    from cacao_accounting.audit_trail_service import log_create
    from cacao_accounting.master_data_authorization import require_master_action

    require_master_action("inventory", "crear")
    validate_batch_params(params)
    batch = Batch(
        item_code=params.item_code,
        batch_no=(params.batch_no or "").strip(),
        expiry_date=params.expiry_date,
        manufacturing_date=params.manufacturing_date,
        description=params.description,
        is_active=params.is_active,
    )
    database.session.add(batch)
    try:
        database.session.flush()
    except IntegrityError as exc:
        # Dos validaciones pueden observar el mismo par (item, lote) antes de
        # insertar; la restricción única decide el ganador. La solicitud
        # perdedora debe revertir y responder un conflicto de negocio (#2173).
        database.session.rollback()
        raise InventoryServiceError(
            _("El lote '%(batch_no)s' ya existe para el item %(item_code)s.")
            % {"batch_no": batch.batch_no, "item_code": batch.item_code}
        ) from exc
    log_create(batch)
    return batch


def batch_balance_rows(batch_id: str, companies: list[str] | None = None) -> list[dict[str, Any]]:
    """Devuelve el saldo de un lote por bodega desde el ledger f?sico."""
    from cacao_accounting.ledger_queries import exclude_cancelled_stock_entries

    query = select(
        StockLedgerEntry.warehouse,
        func.coalesce(func.sum(StockLedgerEntry.qty_change), 0),
        func.coalesce(func.sum(StockLedgerEntry.stock_value_difference), 0),
    ).where(StockLedgerEntry.batch_id == batch_id)
    if companies is not None:
        query = query.where(StockLedgerEntry.company.in_(companies)) if companies else query.where(database.false())
    rows = database.session.execute(exclude_cancelled_stock_entries(query).group_by(StockLedgerEntry.warehouse)).all()
    return [
        {"warehouse": warehouse, "balance_qty": _decimal_value(qty), "stock_value": _decimal_value(value)}
        for warehouse, qty, value in rows
    ]


def get_batch_qty(batch_id: str, warehouse: str, company: str | None = None) -> Decimal:
    """Saldo de lote en bodega desde SLE activo (excluye anulaciones)."""
    from cacao_accounting.ledger_queries import exclude_cancelled_stock_entries

    query = select(func.coalesce(func.sum(StockLedgerEntry.qty_change), 0)).where(
        StockLedgerEntry.batch_id == batch_id,
        StockLedgerEntry.warehouse == warehouse,
    )
    if company:
        query = query.where(StockLedgerEntry.company == company)
    return _decimal_value(database.session.execute(exclude_cancelled_stock_entries(query)).scalar_one())


def _factor_conversion_uom(factor: Decimal) -> Decimal:
    """Guarda común de conversión UOM: el factor debe ser positivo y finito.

    Un factor cero anula cantidades y un factor negativo invierte el signo
    del saldo; la misma guarda aplica a la conversión directa y a la
    inversa porque los registros pueden venir de migración o API.
    """
    if not factor.is_finite() or factor <= 0:
        raise InventoryServiceError(_("La conversión de UOM requiere un factor positivo."))
    return factor


def convert_item_qty(item_code: str, qty: Decimal, from_uom: str, to_uom: str) -> Decimal:
    """Convierte cantidad de un item entre UOM configuradas."""
    qty = _decimal_value(qty)
    if not qty.is_finite():
        raise InventoryServiceError(_("La cantidad a convertir debe ser finita."))
    if from_uom == to_uom:
        return qty
    conversion = (
        database.session.execute(select(ItemUOMConversion).filter_by(item_code=item_code, from_uom=from_uom, to_uom=to_uom))
        .scalars()
        .first()
    )
    if conversion:
        factor = _factor_conversion_uom(_decimal_value(conversion.conversion_factor))
        return _finite_conversion_result(qty * factor)
    inverse = (
        database.session.execute(select(ItemUOMConversion).filter_by(item_code=item_code, from_uom=to_uom, to_uom=from_uom))
        .scalars()
        .first()
    )
    if inverse:
        factor = _factor_conversion_uom(_decimal_value(inverse.conversion_factor))
        return _finite_conversion_result(qty / factor)
    raise InventoryServiceError(_("No existe conversion UOM para el item."))


def _finite_conversion_result(value: Decimal) -> Decimal:
    """Rechaza un resultado no finito y lo ajusta a la escala 9 de la cantidad."""
    if not value.is_finite():
        raise InventoryServiceError(_("La cantidad convertida debe ser finita."))
    return quantize_scale(value, 9)


def item_qty_in_base_uom(item_code: str | None, quantity: Any, uom: str | None) -> Decimal:
    """Normaliza una cantidad a la UOM base del artículo.

    Centraliza la conversión de cantidades documentales a la unidad base. Si
    falta la conversión necesaria o el artículo no tiene UOM base, rechaza el
    cálculo: conservar la cantidad cruda permitiría eludir los límites de
    recepción o facturación parcial.

    Args:
        item_code: Código del artículo.
        quantity: Cantidad en la UOM de presentación.
        uom: UOM en que se expresa la cantidad.

    Returns:
        Cantidad equivalente en la UOM base del artículo.

    Raises:
        InventoryServiceError: Si la cantidad no es finita, el artículo no
            existe o no tiene UOM base, o no hay conversión configurada.
    """
    qty = _decimal_value(quantity)
    if not qty.is_finite():
        raise InventoryServiceError(_("La cantidad debe ser finita para calcular la UOM base."))
    if not item_code:
        raise InventoryServiceError(_("La línea requiere un artículo para determinar su UOM base."))
    # Lectura fresca bajo lock compatible con el FK de las líneas: en
    # PostgreSQL FOR KEY SHARE choca con el SELECT FOR UPDATE de la edicion
    # del articulo, de modo que el cambio de base y el calculo de cantidades
    # base quedan serializados (evita lines documentales con semantica de la
    # base anterior #2832). En SQLite es no-op: el escritor unico cubre el
    # caso y la revalidacion post-flush de la edicion es la red.
    item = database.session.execute(
        select(Item).filter_by(code=item_code).with_for_update(key_share=True).execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if item is None or not item.default_uom:
        raise InventoryServiceError(
            _("El artículo %(item_code)s no existe o no tiene UOM base configurada.") % {"item_code": item_code}
        )
    base_uom = item.default_uom
    from_uom = uom or base_uom
    if not qty:
        return qty
    if base_uom == from_uom:
        return qty
    try:
        return convert_item_qty(item_code, qty, from_uom, base_uom)
    except InventoryServiceError as exc:
        raise InventoryServiceError(
            _(
                "No se pudo convertir %(quantity)s %(from_uom)s a %(base_uom)s para el artículo %(item_code)s. "
                "Configure la conversión de UOM antes de relacionar las líneas."
            )
            % {"quantity": qty, "from_uom": from_uom, "base_uom": base_uom, "item_code": item_code}
        ) from exc


def _require_batch_line(line: Any, item: Item) -> Batch:
    """Devuelve el lote de la línea validando existencia, actividad y artículo."""
    batch_id = getattr(line, "batch_id", None)
    if not batch_id:
        raise InventoryServiceError(_("El item requiere lote."))
    batch = database.session.get(Batch, batch_id)
    if not batch or batch.item_code != item.code or not batch.is_active:
        raise InventoryServiceError(_("El lote no existe, esta inactivo o no pertenece al item."))
    return batch


def validate_batch_item_ownership(line: Any, item: Item | None = None) -> None:
    """Rechaza un lote que no pertenezca al artículo de la línea (#1754).

    Aplica aunque el artículo no exija control de lote: un lote opcional enviado
    por el formulario debe existir, estar activo y corresponder al mismo
    ``item_code`` para no atribuir el movimiento a otro artículo.
    """
    if not getattr(line, "batch_id", None):
        return
    if item is None:
        item_code = getattr(line, "item_code", None)
        item = database.session.get(Item, item_code)
        if item is None and item_code:
            item = database.session.execute(select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if item is None:
        return
    _require_batch_line(line, item)


def _validate_batch(
    line, item, *, outgoing: bool = False, warehouse: str | None = None, posting_date: date | None = None
) -> None:
    batch = _require_batch_line(line, item)
    batch_id = batch.id
    if outgoing:
        if not warehouse:
            raise InventoryServiceError(_("La salida por lote requiere bodega."))
        # Serializa la validación con la posterior actualización del bin en el
        # posting. Sin este bloqueo dos transacciones podían observar el mismo
        # saldo de lote y consumirlo simultáneamente.
        database.session.execute(
            select(StockBin.id)
            .where(
                StockBin.item_code == item.code,
                StockBin.warehouse == warehouse,
            )
            .with_for_update()
        ).first()
        conditions = [
            StockLedgerEntry.item_code == item.code,
            StockLedgerEntry.batch_id == batch_id,
            StockLedgerEntry.warehouse == warehouse,
            StockLedgerEntry.is_cancelled.is_(False),
            StockLedgerEntry.is_reversal.is_(False),
        ]
        if posting_date is not None:
            conditions.append(StockLedgerEntry.posting_date <= posting_date)
        balance = database.session.execute(
            select(func.coalesce(func.sum(StockLedgerEntry.qty_change), 0)).where(*conditions)
        ).scalar_one()
        requested = Decimal(str(getattr(line, "qty", 0) or 0))
        line_uom = getattr(line, "uom", None)
        base_uom = getattr(item, "default_uom", None)
        if line_uom and base_uom and line_uom != base_uom:
            requested = convert_item_qty(item.code, requested, line_uom, base_uom)
        if Decimal(str(balance or 0)) < requested:
            raise InventoryServiceError(_("El lote no tiene saldo suficiente en la bodega de salida."))


def _validate_outgoing_serial(serial, warehouse) -> None:
    """Valida disponibilidad y bodega del serial que sale."""
    if not serial or serial.serial_status != "available":
        raise InventoryServiceError(_("El serial no esta disponible para salida."))
    if warehouse and serial.warehouse != warehouse:
        raise InventoryServiceError(_("El serial no se encuentra en la bodega de salida."))


def _validate_incoming_serial(serial, allow_transfer: bool, allow_return: bool) -> None:
    """Valida que un serial existente solo reingrese o se transfiera por la vía permitida."""
    if not serial:
        return
    if serial.serial_status == "cancelled":
        return
    if allow_return:
        if serial.serial_status != "delivered":
            raise InventoryServiceError(_("Solo se puede reingresar un serial entregado mediante una devolución."))
    elif not allow_transfer:
        raise InventoryServiceError(_("El serial ya existe y solo puede cambiar de bodega mediante una transferencia."))


def validate_serial_transition(
    serial: Any,
    item_code: str,
    *,
    outgoing: bool,
    warehouse: str | None = None,
    allow_transfer: bool = False,
    allow_return: bool = False,
) -> None:
    """Comparte la transición contextual de series entre posting y prevalidación."""
    if serial is not None and serial.item_code != item_code:
        raise InventoryServiceError(_(EL_NUMERO_DE_SERIE_YA_ESTA_REGISTRADO_PARA_OTRO_))
    if outgoing:
        _validate_outgoing_serial(serial, warehouse)
        return
    _validate_incoming_serial(serial, allow_transfer, allow_return)


def _claim_outgoing_serial(serial_no: str, item_code: str, warehouse: str | None) -> None:
    """Reserva el serial disponible dentro de la transacción de salida.

    La actualización condicional serializa la validación también en SQLite,
    donde ``SELECT FOR UPDATE`` no bloquea filas. El estado temporal solo vive
    dentro de la transacción; el posting lo reemplaza por ``delivered`` o hace
    rollback si falla.
    """
    query = update(SerialNumber).where(
        SerialNumber.serial_no == serial_no,
        SerialNumber.item_code == item_code,
        SerialNumber.serial_status == "available",
    )
    if warehouse:
        query = query.where(SerialNumber.warehouse == warehouse)
    try:
        result = database.session.execute(query.values(serial_status="posting").execution_options(synchronize_session="fetch"))
    except OperationalError as exc:
        if database.session.get_bind().dialect.name == "sqlite" and "locked" in str(exc).lower():
            raise InventoryServiceError(_("El serial está siendo procesado por otra salida.")) from exc
        raise
    if result.rowcount == 1:
        return

    serial = database.session.execute(
        select(SerialNumber).where(SerialNumber.serial_no == serial_no).execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if serial is not None and serial.item_code != item_code:
        raise InventoryServiceError(_(EL_NUMERO_DE_SERIE_YA_ESTA_REGISTRADO_PARA_OTRO_))
    _validate_outgoing_serial(serial, warehouse)


def _validate_serial(line, item, outgoing, warehouse=None, allow_transfer=False, allow_return=False):
    """Valida identificador, cantidad y transición permitida de un serial."""
    serial_no = getattr(line, "serial_no", None)
    if not serial_no:
        raise InventoryServiceError(_("El item requiere numero de serie."))
    raw_quantity = getattr(line, "qty_in_base_uom", None)
    if raw_quantity is None:
        raw_quantity = getattr(line, "qty", None)
    quantity = _decimal_value(raw_quantity) if raw_quantity is not None else Decimal("1")
    if quantity != Decimal("1"):
        raise InventoryServiceError(_("Cada linea de un item serializado debe mover exactamente una unidad."))
    if outgoing:
        _claim_outgoing_serial(serial_no, item.code, warehouse)
        return
    serial = database.session.execute(select(SerialNumber).filter_by(serial_no=serial_no)).scalar_one_or_none()
    validate_serial_transition(
        serial,
        item.code,
        outgoing=False,
        allow_transfer=allow_transfer,
        allow_return=allow_return,
    )


def validate_batch_serial(
    line: Any,
    *,
    outgoing: bool,
    warehouse: str | None = None,
    allow_transfer: bool = False,
    allow_return: bool = False,
    posting_date: date | None = None,
) -> None:
    """Valida obligatoriedad y disponibilidad de lote/serial en una linea."""
    item_code = getattr(line, "item_code", None)
    item = database.session.get(Item, item_code)
    if item is None and item_code:
        item = database.session.execute(select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if not item or not item.is_stock_item:
        return
    if item.has_batch or item.has_expiry_date:
        _validate_batch(line, item, outgoing=outgoing, warehouse=warehouse, posting_date=posting_date)
    else:
        validate_batch_item_ownership(line, item)
    if item.has_expiry_date:
        batch = database.session.get(Batch, getattr(line, "batch_id", None))
        if batch is None or batch.expiry_date is None:
            raise InventoryServiceError(_("El lote requiere una fecha de vencimiento."))
        line.expiry_date = batch.expiry_date
        if posting_date and batch.expiry_date <= posting_date:
            raise InventoryServiceError(_("El lote está vencido para la fecha de contabilización."))
    if item.has_serial_no:
        _validate_serial(line, item, outgoing, warehouse, allow_transfer, allow_return)


def validate_batch_serial_draft(lines: Sequence[Any]) -> None:
    """Valida que lineas con item controlado tengan lote/serial asignado.

    Esta validacion se ejecuta antes del submit para rechazar documentos
    incompletos con un mensaje accionable, en lugar de fallar durante el
    posting de stock cuando la correccion ya no es trivial.
    """
    for line in lines:
        item_code = getattr(line, "item_code", None)
        if not item_code:
            continue
        item = database.session.execute(select(Item).filter_by(code=item_code)).scalar_one_or_none()
        if not item or not item.is_stock_item:
            continue
        if (item.has_batch or item.has_expiry_date) and not getattr(line, "batch_id", None):
            raise ValueError(_("El item %(item)s requiere lote.") % {"item": item_code})
        _validate_draft_serial(line, item_code, item)


def _validate_draft_serial(line: Any, item_code: str, item: Any) -> None:
    """Valida serie presente y una unidad base en un borrador controlado."""
    if not item.has_serial_no:
        return
    if not getattr(line, "serial_no", None):
        raise ValueError(_("El item %(item)s requiere numero de serie.") % {"item": item_code})
    quantity = getattr(line, "qty_in_base_uom", None)
    if quantity is None:
        quantity = getattr(line, "qty", None)
    if _decimal_value(quantity) != Decimal("1"):
        raise ValueError(_("Cada linea de un item serializado debe mover exactamente una unidad."))


def _is_serial_number_unique_violation(error: IntegrityError) -> bool:
    """Identifica la colisión global de serial_number.serial_no sin ocultar otras violaciones."""
    original = error.orig
    diagnostic = getattr(original, "diag", None)
    constraint_name = getattr(diagnostic, "constraint_name", None)
    if constraint_name in {"serial_number_serial_no_key", "uq_serial_number_serial_no"}:
        return True

    message = str(original).lower()
    duplicate_marker = any(marker in message for marker in ("unique constraint failed", "duplicate key"))
    if duplicate_marker and "serial_number.serial_no" in message:
        return True

    return False


def update_serial_state(line: Any, *, outgoing: bool, warehouse: str | None, cancel_entry: bool = False) -> None:
    """Actualiza estado y bodega del serial despues del movimiento.

    ``cancel_entry`` distingue la reversa de una entrada de inventario de una
    salida comercial: una recepción anulada no es una entrega, así que el serial
    queda ``cancelled`` y puede volver a recibirse cuando no exista una entrada
    activa para él (#1177).
    """
    serial_no = getattr(line, "serial_no", None)
    if not serial_no:
        return
    item_code = getattr(line, "item_code", None)
    serial = database.session.execute(select(SerialNumber).filter_by(serial_no=serial_no)).scalar_one_or_none()
    if serial is not None and serial.item_code != item_code:
        raise InventoryServiceError(_(EL_NUMERO_DE_SERIE_YA_ESTA_REGISTRADO_PARA_OTRO_))
    if not serial:
        try:
            with database.session.begin_nested():
                serial = SerialNumber(
                    item_code=item_code,
                    serial_no=serial_no,
                    serial_status="available",
                    warehouse=warehouse,
                )
                database.session.add(serial)
                database.session.flush()
        except IntegrityError as exc:
            if not _is_serial_number_unique_violation(exc):
                raise
            raise InventoryServiceError(_(EL_NUMERO_DE_SERIE_YA_ESTA_REGISTRADO_PARA_OTRO_)) from exc
    if cancel_entry:
        serial.serial_status = "cancelled"
        serial.warehouse = None
        return
    serial.serial_status = "delivered" if outgoing else "available"
    serial.warehouse = None if outgoing else warehouse


def update_stock_valuation_layer_balances(
    layer: StockValuationLayer,
    *,
    remaining_qty: Decimal,
    remaining_stock_value: Decimal,
) -> StockValuationLayer:
    """Actualiza los saldos derivados de una capa dentro del servicio autorizado.

    La evidencia histórica de la capa (cantidad, tasa, costo y trazabilidad
    documental) no se modifica. Solo cambian los saldos corrientes, bajo el
    alcance explícito que distingue una actualización legítima de valoración de
    una reescritura directa del ORM.
    """
    from cacao_accounting.internal_control_service import stock_valuation_balance_transition

    with stock_valuation_balance_transition(layer):
        layer.remaining_qty = remaining_qty
        layer.remaining_stock_value = remaining_stock_value
        database.session.flush()
    return layer


def _inventory_editable_companies() -> set[str] | None:
    """Compañías cuyas filas contables de item puede editar el usuario.

    ``None`` significa sin restricción para el administrador Desktop.
    """
    from cacao_accounting.internal_control_service import current_audit_actor

    actor_id, _ = current_audit_actor()
    if not actor_id:
        return set()
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("inventory"), usuario=actor_id)
    if permissions.administrador and is_desktop_mode():
        return None
    if not permissions.editar:
        return set()
    return {str(company) for company in permissions.obtener_companias_autorizadas()}


def _uom_conversions_changed(item_code: str, rows: list[ItemUOMRow], default_uom: str) -> bool:
    """Detecta cambios en el mapa de conversiones de un artículo usado."""
    current = {
        (conversion.from_uom, conversion.to_uom): Decimal(str(conversion.conversion_factor))
        for conversion in database.session.execute(select(ItemUOMConversion).filter_by(item_code=item_code)).scalars()
    }
    proposed = {
        (row.uom_code, default_uom): Decimal(str(row.conversion_factor))
        for row in rows
        if row.uom_code and row.uom_code != default_uom
    }
    return current != proposed


def update_item_with_uoms(
    item_code: str,
    params: ItemParams | Mapping[str, Any],
) -> Item:
    """Actualiza un item existente junto con sus conversiones de UOM.

    ``ItemParams`` reemplaza las filas editables. Un mapping actualiza solo
    campos presentes y conserva las conversiones y cuentas omitidas.
    """
    from cacao_accounting.audit_trail_service import log_update

    require_master_action("inventory", "editar")
    item = database.session.execute(
        select(Item).filter_by(code=item_code).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if item is None:
        raise InventoryServiceError(_("El item '%(item_code)s' no existe.") % {"item_code": item_code})
    partial_fields = set(params) if isinstance(params, Mapping) else None
    if isinstance(params, Mapping):
        params = _partial_item_params(item, params)
    before = _item_audit_snapshot(item)
    _validate_item_form_fields(params)
    standard_rate = _validated_standard_rate(params.standard_rate)
    if not default_uom_change_allowed(item_code, params.default_uom):
        raise InventoryServiceError(_("No se puede cambiar la UOM base si el item tiene transacciones."))
    resolved_uom_rows = params.uom_rows or []
    resolved_account_rows = params.account_rows or []
    resolved_item_type = params.item_type or "goods"
    resolved_stock_flag = params.is_stock_item if resolved_item_type != "service" else False
    validate_item_uom_policy(params, item=item)
    validate_item_uom_rows(params.default_uom, resolved_uom_rows)
    base_changed = item.default_uom != params.default_uom
    if base_changed:
        _reject_reused_uom_conversions_on_base_change(item, resolved_uom_rows)
    resolved_purchase_uom, resolved_sale_uom = _resolved_item_operational_uoms(item, params)
    validate_item_operational_uoms(params.default_uom, resolved_purchase_uom, resolved_sale_uom, resolved_uom_rows)
    validate_default_warehouse(params.default_warehouse_id, action="editar")
    _validate_item_dimensions(params)
    conversions_changed = _validate_item_update_history(item, params, resolved_stock_flag, resolved_uom_rows, base_changed)
    update_accounts = partial_fields is None or bool(partial_fields & {"account_rows", "item_type", "is_stock_item"})
    if update_accounts:
        validate_item_account_rows(
            resolved_item_type,
            resolved_stock_flag,
            resolved_account_rows,
            action="editar",
        )
    _apply_item_update_fields(
        item,
        params,
        resolved_item_type,
        resolved_stock_flag,
        standard_rate,
        purchase_uom=resolved_purchase_uom,
        sale_uom=resolved_sale_uom,
        partial_fields=partial_fields,
    )
    database.session.flush()
    if partial_fields is None or "uom_rows" in partial_fields or base_changed:
        _reemplaza_conversiones_uom(item, resolved_uom_rows, params.default_uom)
    if update_accounts:
        _reemplaza_cuentas_contables(item, resolved_account_rows)
    if base_changed or conversions_changed:
        # El UPDATE del articulo ya se emitio y espera a cualquier escritura
        # de lineas concurrente (FK FOR KEY SHARE). Si un documento confirmo
        # uso despues de la comprobacion inicial y antes de este punto, la
        # revalidacion fresca lo ve y la edicion se descarta completa, en
        # lugar de reinterpretar ese uso contra la base nueva (#2832).
        if _item_has_records(item_code):
            raise InventoryServiceError(
                _("El artículo registró documentos durante la edición; el cambio de UOM se ha descartado.")
            )
    log_update(item, before=before, after=_item_audit_snapshot(item))
    return item


def _validate_item_update_history(
    item: Item, params: ItemParams, stock_flag: bool, uom_rows: list[ItemUOMRow], base_changed: bool
) -> bool:
    """Rechaza cambios incompatibles con el uso histórico del artículo."""
    records_before = _item_has_records(item.code)
    if base_changed and records_before:
        raise InventoryServiceError(
            _("El artículo registró documentos durante la edición; el cambio de UOM se ha descartado.")
        )
    if records_before and _controles_de_inventario_cambiaron(item, stock_flag, params):
        raise InventoryServiceError(_("No se pueden cambiar los controles de inventario después de usar el item."))
    conversions_changed = _uom_conversions_changed(item.code, uom_rows, params.default_uom)
    if records_before and conversions_changed:
        raise InventoryServiceError(_("No se pueden cambiar las conversiones de UOM si el item tiene documentos históricos."))
    return conversions_changed


def _apply_item_update_fields(
    item: Item,
    params: ItemParams,
    item_type: str,
    stock_flag: bool,
    standard_rate: Decimal | None,
    *,
    purchase_uom: str,
    sale_uom: str,
    partial_fields: set[str] | None,
) -> None:
    """Aplica los campos y conserva las unidades omitidas en edición parcial."""
    previous_purchase, previous_sale = item.purchase_uom, item.sale_uom
    _aplica_campos_item(item, params, item_type, stock_flag, standard_rate, purchase_uom=purchase_uom, sale_uom=sale_uom)
    if partial_fields is not None and "purchase_uom" not in partial_fields:
        item.purchase_uom = previous_purchase
    if partial_fields is not None and "sale_uom" not in partial_fields:
        item.sale_uom = previous_sale


def _partial_item_params(item: Item, changes: Mapping[str, Any]) -> ItemParams:
    """Completa una edición parcial con los datos actuales bajo bloqueo."""
    allowed = {field.name for field in fields(ItemParams)}
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(_("Seleccione una opción válida de la lista."))
    values = {name: getattr(item, name) for name in allowed - {"uom_rows", "account_rows"}}
    if "uom_rows" not in changes:
        values["uom_rows"] = [
            ItemUOMRow(uom_code=row.from_uom, conversion_factor=row.conversion_factor)
            for row in list_item_uom_conversions(item.code)
        ]
    if "account_rows" not in changes:
        editable = _inventory_editable_companies()
        values["account_rows"] = [
            ItemAccountRow(
                company=row.company,
                expense_account_id=row.expense_account_id,
                income_account_id=row.income_account_id,
                cogs_account_id=row.cogs_account_id,
                stock_adjustment_account_id=row.stock_adjustment_account_id,
                cost_center_code=row.cost_center_code,
            )
            for row in list_item_account_rows(item.code)
            if editable is None or row.company in editable
        ]
    values.update(changes)
    return ItemParams(**values)


def _validate_item_dimensions(params: ItemParams) -> None:
    """Valida peso y volumen opcionales con su unidad explícita."""
    for value, uom, label in (
        (params.weight, params.weight_uom, "peso"),
        (params.volume, params.volume_uom, "volumen"),
    ):
        if value is not None:
            try:
                value = coerce_decimal(value, label)
            except ValueError as exc:
                raise InventoryServiceError(str(exc)) from exc
        if value is not None and value < 0:
            raise InventoryServiceError(_("El %(label)s del artículo no puede ser negativo.") % {"label": label})
        if value and value > 0:
            if not uom:
                raise InventoryServiceError(_("El %(label)s requiere una unidad de medida.") % {"label": label})
            if database.session.execute(database.select(UOM).filter_by(code=uom)).scalar_one_or_none() is None:
                raise InventoryServiceError(_("La unidad de %(label)s no existe.") % {"label": label})


def _validate_item_form_fields(params: ItemParams) -> None:
    """Aplica al consumidor interno las restricciones del formulario de artículo."""
    if not isinstance(params.name, str) or not params.name.strip():
        raise InventoryServiceError(_("Este campo es obligatorio."))
    if params.item_type not in {"goods", "service"}:
        raise InventoryServiceError(_("Seleccione una opción válida de la lista."))
    if params.item_category_id:
        category = database.session.get(ItemCategory, params.item_category_id)
        if category is None or not category.is_active:
            raise InventoryServiceError(_("Seleccione una opción válida de la lista."))
    if params.currency:
        currency = database.session.execute(select(Currency).filter_by(code=params.currency, active=True)).scalar_one_or_none()
        if currency is None:
            raise InventoryServiceError(_("Seleccione una opción válida de la lista."))


def _validated_standard_rate(value: Decimal | None) -> Decimal | None:
    """Rechaza tarifas estándar negativas o con precisión no persistible."""
    if value is None:
        return None
    try:
        return coerce_decimal(value, "tarifa estándar", non_negative=True, max_fractional_digits=MAX_CURRENCY_DECIMALS)
    except ValueError as exc:
        raise InventoryServiceError(str(exc)) from exc


def _controles_de_inventario_cambiaron(item: Item, resolved_stock_flag: bool, params: ItemParams) -> bool:
    """Detecta si al menos un control de inventario cambia siendo el item ya usado."""
    return any(
        (
            item.is_stock_item != resolved_stock_flag,
            item.has_batch != params.has_batch,
            item.has_serial_no != params.has_serial_no,
            item.has_expiry_date != params.has_expiry_date,
        )
    )


def _aplica_campos_item(
    item: Item,
    params: ItemParams,
    resolved_item_type: str,
    resolved_stock_flag: bool,
    standard_rate: Decimal | None,
    *,
    purchase_uom: str,
    sale_uom: str,
) -> None:
    """Escribe los campos de maestro del item y refresca la sesión."""
    item.name = params.name
    item.description = params.description
    item.item_type = resolved_item_type
    item.is_stock_item = resolved_stock_flag
    item.is_purchase_item = params.is_purchase_item
    item.is_sale_item = params.is_sale_item
    item.item_category_id = params.item_category_id
    item.default_uom = params.default_uom
    item.purchase_uom = purchase_uom
    item.sale_uom = sale_uom
    item.weight = params.weight
    item.weight_uom = params.weight_uom
    item.volume = params.volume
    item.volume_uom = params.volume_uom
    item.default_warehouse_id = params.default_warehouse_id
    item.default_supplier_id = params.default_supplier_id
    item.allow_negative_stock = params.allow_negative_stock
    item.min_stock_qty = params.min_stock_qty
    item.max_stock_qty = params.max_stock_qty
    item.reorder_level = params.reorder_level
    item.standard_rate = standard_rate
    item.last_purchase_rate = params.last_purchase_rate
    item.currency = params.currency
    item.brand = params.brand
    item.model_name = params.model_name
    item.barcode = params.barcode
    item.has_batch = params.has_batch
    item.has_serial_no = params.has_serial_no
    item.has_expiry_date = params.has_expiry_date
    database.session.flush()


def _reemplaza_conversiones_uom(item: Item, resolved_uom_rows: list[ItemUOMRow], default_uom: str) -> None:
    """Sincroniza las conversiones UOM del item sin borrar y reinsertar las vigentes.

    Borrar e insertar la misma clave en un solo flush viola la restricción única
    ``item_uom_conversion(item_code, from_uom)`` porque el INSERT se ejecuta
    antes del DELETE (#2721). Las filas conservadas se actualizan en su lugar.
    """
    existentes = {
        conversion.from_uom: conversion
        for conversion in database.session.execute(select(ItemUOMConversion).filter_by(item_code=item.code)).scalars()
    }
    propuestas = {uom_row.uom_code: uom_row for uom_row in resolved_uom_rows if uom_row.uom_code}
    for from_uom, conversion in existentes.items():
        uom_row = propuestas.pop(from_uom, None)
        if uom_row is None:
            database.session.delete(conversion)
            continue
        conversion.to_uom = default_uom
        conversion.conversion_factor = uom_row.conversion_factor
    for from_uom, uom_row in propuestas.items():
        database.session.add(
            ItemUOMConversion(
                item_code=item.code,
                from_uom=from_uom,
                to_uom=default_uom,
                conversion_factor=uom_row.conversion_factor,
            )
        )


def _reemplaza_cuentas_contables(item: Item, resolved_account_rows: list[ItemAccountRow]) -> None:
    """Reemplaza la configuracion contable por compania (#1418/#1542).

    El reemplazo completo solo toca las filas de compañías editables por el
    usuario; las compañías ajenas se conservan intactas.
    """
    editable_companies = _inventory_editable_companies()
    persistidas = list(database.session.execute(select(ItemAccount).filter_by(item_code=item.code)).scalars())
    companies_editadas = _actualiza_cuentas_persistidas(persistidas, resolved_account_rows, editable_companies)
    _inserta_cuentas_nuevas(item, resolved_account_rows, editable_companies, companies_editadas)


def _actualiza_cuentas_persistidas(
    persistidas: list[ItemAccount],
    resolved_account_rows: list[ItemAccountRow],
    editable_companies: set[str] | None,
) -> set[str]:
    """Actualiza/borra filas persistidas editables; devuelve las compañías procesadas."""
    companies_editadas: set[str] = set()
    for old_account in persistidas:
        company_code = str(old_account.company)
        if editable_companies is not None and company_code not in editable_companies:
            continue
        target_row = next((row for row in resolved_account_rows if str(row.company or "").strip() == company_code), None)
        if target_row is not None:
            companies_editadas.add(company_code)
            old_account.expense_account_id = target_row.expense_account_id
            old_account.income_account_id = target_row.income_account_id
            old_account.cogs_account_id = target_row.cogs_account_id
            # Un formulario que no incluye la columna no debe borrar la cuenta
            # de ajuste existente (#1825).
            if target_row.stock_adjustment_provided:
                old_account.stock_adjustment_account_id = target_row.stock_adjustment_account_id
            old_account.cost_center_code = target_row.cost_center_code
        else:
            database.session.delete(old_account)
    return companies_editadas


def _inserta_cuentas_nuevas(
    item: Item,
    resolved_account_rows: list[ItemAccountRow],
    editable_companies: set[str] | None,
    companies_editadas: set[str],
) -> None:
    """Inserta filas contables nuevas de compañías dentro del alcance editable."""
    for account_row in resolved_account_rows:
        company_code = str(account_row.company or "").strip()
        if not company_code or company_code in companies_editadas:
            continue
        if editable_companies is not None and company_code not in editable_companies:
            continue
        database.session.add(
            ItemAccount(
                item_code=item.code,
                company=company_code,
                expense_account_id=account_row.expense_account_id,
                income_account_id=account_row.income_account_id,
                cogs_account_id=account_row.cogs_account_id,
                stock_adjustment_account_id=account_row.stock_adjustment_account_id,
                cost_center_code=account_row.cost_center_code,
            )
        )


def list_item_uom_conversions(item_code: str) -> list[ItemUOMConversion]:
    """Lista las conversiones UOM configuradas para un item."""
    query = select(ItemUOMConversion).filter_by(item_code=item_code).order_by(ItemUOMConversion.from_uom)
    return list(database.session.execute(query).scalars().all())


def transaction_form_item_catalog() -> list[dict[str, Any]]:
    """Catálogo de artículos para las grillas de transacción.

    Expone la UOM base, cada UOM con conversión configurada y sus factores,
    además de los flags de trazabilidad. Los formularios que solo enviaban
    ``code/name/uom`` reemplazaban la unidad comercial elegida por la base
    (#1624, #2721): una sola fuente evita que los catálogos diverjan.
    """
    items = database.session.execute(select(Item)).scalars().all()
    item_codes = [item.code for item in items]
    conversions = (
        database.session.execute(select(ItemUOMConversion).where(ItemUOMConversion.item_code.in_(item_codes))).scalars().all()
        if item_codes
        else []
    )
    conversions_by_item: dict[str, list[ItemUOMConversion]] = {}
    for conversion in conversions:
        conversions_by_item.setdefault(conversion.item_code, []).append(conversion)

    catalog: list[dict[str, Any]] = []
    for item in items:
        factors: dict[str, str] = {item.default_uom: "1"} if item.default_uom else {}
        for conversion in conversions_by_item.get(item.code, []):
            factors[conversion.from_uom] = str(conversion.conversion_factor)
        catalog.append(
            {
                "code": item.code,
                "name": item.name,
                "uom": item.default_uom,
                "allowed_uoms": list(factors),
                "uom_factors": factors,
                "has_batch": item.has_batch,
                "has_serial_no": item.has_serial_no,
                "has_expiry_date": item.has_expiry_date,
                "weight": str(item.weight) if item.weight is not None else None,
                "weight_uom": item.weight_uom,
                "volume": str(item.volume) if item.volume is not None else None,
                "volume_uom": item.volume_uom,
            }
        )
    return catalog


def parse_item_uom_rows(form: Mapping[str, Any]) -> list[ItemUOMRow]:
    """Convierte las filas UOM enviadas por formulario en objetos tipados."""
    codes = _request_values(form, "uom_code")
    factors = _request_values(form, "uom_conversion_factor")
    rows: list[ItemUOMRow] = []
    for index, code in enumerate(codes):
        factor = factors[index] if index < len(factors) else ""
        cleaned_code = str(code or "").strip()
        cleaned_factor = str(factor or "").strip()
        if not cleaned_code and not cleaned_factor:
            continue
        parsed_factor = _positive_uom_factor(_decimal_value(cleaned_factor))
        rows.append(ItemUOMRow(uom_code=cleaned_code, conversion_factor=parsed_factor))
    return rows


def validate_item_uom_policy(params: ItemParams, *, item: Item | None = None) -> None:
    """Rechaza UOM inexistentes o inactivas nuevas, preservando las históricas.

    Una UOM inactiva ya vinculada al artículo puede conservarse (y mostrarse) en
    edición, pero no puede seleccionarse para una configuración nueva.
    """
    codes = {
        code
        for code in (
            params.default_uom,
            params.purchase_uom,
            params.sale_uom,
            params.weight_uom,
            params.volume_uom,
        )
        if code
    }
    codes.update(row.uom_code for row in (params.uom_rows or []) if row.uom_code)
    if not codes:
        return

    existentes = {uom.code: uom for uom in database.session.execute(select(UOM).where(UOM.code.in_(codes))).scalars().all()}
    faltantes = codes - existentes.keys()
    if faltantes:
        raise InventoryServiceError(_("La unidad de medida %(uom)s no existe.") % {"uom": sorted(faltantes)[0]})

    permitidas: set[str] = set()
    if item is not None:
        permitidas = {
            code for code in (item.default_uom, item.purchase_uom, item.sale_uom, item.weight_uom, item.volume_uom) if code
        }
        permitidas.update(
            database.session.execute(select(ItemUOMConversion.from_uom).filter_by(item_code=item.code)).scalars().all()
        )
    inactivas = {code for code, uom in existentes.items() if not uom.is_active} - permitidas
    if inactivas:
        raise InventoryServiceError(
            _("La unidad de medida %(uom)s está inactiva y no puede usarse en una configuración nueva.")
            % {"uom": sorted(inactivas)[0]}
        )


def validate_item_uom_rows(default_uom: str, rows: list[ItemUOMRow]) -> None:
    """Valida que las conversiones UOM sean coherentes con la unidad base."""
    if not default_uom:
        raise InventoryServiceError(_("La unidad de medida predeterminada es obligatoria."))
    if database.session.execute(select(UOM).filter_by(code=default_uom)).scalar_one_or_none() is None:
        raise InventoryServiceError(_("La unidad de medida predeterminada no existe."))
    seen: set[str] = set()
    for row in rows:
        if not row.uom_code:
            raise InventoryServiceError(_("Todas las UOM adicionales deben tener una unidad seleccionada."))
        if row.uom_code == default_uom:
            raise InventoryServiceError(_("La UOM adicional no puede ser la misma unidad predeterminada."))
        if row.uom_code in seen:
            raise InventoryServiceError(_("No se puede repetir la misma UOM adicional."))
        if database.session.execute(select(UOM).filter_by(code=row.uom_code)).scalar_one_or_none() is None:
            raise InventoryServiceError(_("La UOM '%(uom_code)s' no existe.") % {"uom_code": row.uom_code})
        _positive_uom_factor(row.conversion_factor)
        seen.add(row.uom_code)


def _reject_reused_uom_conversions_on_base_change(item: Item, rows: list[ItemUOMRow]) -> None:
    """Impide reinterpretar conversiones existentes al cambiar la UOM base.

    El formulario reenvía las conversiones precargadas. Reutilizar el mismo
    factor contra una base distinta cambiaría silenciosamente su significado;
    el usuario debe actualizar explícitamente el factor o retirar la conversión.
    """
    proposed = {
        row.uom_code: Decimal(str(row.conversion_factor)) for row in rows if row.uom_code and row.conversion_factor is not None
    }
    existing = database.session.execute(select(ItemUOMConversion).filter_by(item_code=item.code)).scalars().all()
    for conversion in existing:
        factor = proposed.get(conversion.from_uom)
        if factor is not None and factor == Decimal(str(conversion.conversion_factor)):
            raise InventoryServiceError(
                _(
                    "Al cambiar la UOM base, actualice el factor de conversión de '%(uom_code)s'; "
                    "no puede reutilizar el factor anterior."
                )
                % {"uom_code": conversion.from_uom}
            )


def _resolved_operational_uoms(params: ItemParams) -> tuple[str, str]:
    """Completa las UOM de compra y venta con la unidad base cuando faltan.

    Un artículo sin UOM operativa explícita no puede comprar ni vender; usar la
    unidad base conserva el comportamiento del maestro y evita dejar campos
    nulos que los flujos posteriores debían compensar.
    """
    return params.purchase_uom or params.default_uom, params.sale_uom or params.default_uom


def _resolved_item_operational_uoms(item: Item, params: ItemParams) -> tuple[str, str]:
    """Resuelve las UOM operativas al editar, corrigiendo el primer ingreso.

    Las UOM operativas que heredaron la base anterior acompañan el cambio
    cuando aún no existen documentos ni movimientos. Las UOM distintas
    configuradas explícitamente se conservan y requieren su conversión.
    """
    purchase_uom, sale_uom = _resolved_operational_uoms(params)
    if item.default_uom == params.default_uom or _item_has_records(item.code):
        return purchase_uom, sale_uom
    if purchase_uom == item.default_uom:
        purchase_uom = params.default_uom
    if sale_uom == item.default_uom:
        sale_uom = params.default_uom
    return purchase_uom, sale_uom


def validate_item_operational_uoms(
    default_uom: str,
    purchase_uom: str | None,
    sale_uom: str | None,
    rows: list[ItemUOMRow],
) -> None:
    """Exige conversión para UOM de compra/venta distintas de la base (#1737).

    Una UOM operativa distinta de la predeterminada debe estar entre las
    conversiones del artículo; de lo contrario los flujos de compra/venta no
    podrán normalizarla a la cantidad base.
    """
    available = {row.uom_code for row in rows if row.uom_code}
    for label, uom in (("compra", purchase_uom), ("venta", sale_uom)):
        if not uom or uom == default_uom:
            continue
        if uom not in available:
            raise InventoryServiceError(
                _("La UOM de %(label)s '%(uom)s' requiere una conversión configurada.") % {"label": label, "uom": uom}
            )


def create_item_with_uoms(
    params: ItemParams,
    *,
    code: str | None = None,
) -> Item:
    """Crea un item junto con sus conversiones de UOM.

    Si ``code`` no se proporciona, se genera automaticamente mediante
    :func:`~cacao_accounting.database.helpers.generate_identifier`.
    """
    from cacao_accounting.audit_trail_service import log_create_snapshot

    require_master_action("inventory", "crear")
    _validate_item_form_fields(params)
    standard_rate = _validated_standard_rate(params.standard_rate)
    resolved_uom_rows = params.uom_rows or []
    resolved_account_rows = params.account_rows or []
    validate_item_uom_policy(params)
    validate_item_uom_rows(params.default_uom, resolved_uom_rows)
    resolved_purchase_uom, resolved_sale_uom = _resolved_operational_uoms(params)
    validate_item_operational_uoms(params.default_uom, resolved_purchase_uom, resolved_sale_uom, resolved_uom_rows)
    _validate_item_dimensions(params)
    resolved_item_type = params.item_type or "goods"
    resolved_stock_flag = params.is_stock_item if resolved_item_type != "service" else False
    validate_default_warehouse(params.default_warehouse_id, action="crear")
    validate_item_account_rows(
        resolved_item_type,
        resolved_stock_flag,
        resolved_account_rows,
        action="crear",
    )
    item_id = obtiene_texto_unico()
    if code is None:
        from cacao_accounting.document_identifiers import generate_entity_code

        code = generate_entity_code(entity_type="item", entity_id=item_id)
    item = Item(
        id=item_id,
        code=code,
        name=params.name,
        description=params.description,
        item_type=resolved_item_type,
        is_stock_item=resolved_stock_flag,
        is_purchase_item=params.is_purchase_item,
        is_sale_item=params.is_sale_item,
        item_category_id=params.item_category_id,
        default_uom=params.default_uom,
        purchase_uom=resolved_purchase_uom,
        sale_uom=resolved_sale_uom,
        weight=params.weight,
        weight_uom=params.weight_uom,
        volume=params.volume,
        volume_uom=params.volume_uom,
        default_warehouse_id=params.default_warehouse_id,
        default_supplier_id=params.default_supplier_id,
        allow_negative_stock=params.allow_negative_stock,
        min_stock_qty=params.min_stock_qty,
        max_stock_qty=params.max_stock_qty,
        reorder_level=params.reorder_level,
        standard_rate=standard_rate,
        last_purchase_rate=params.last_purchase_rate,
        currency=params.currency,
        brand=params.brand,
        model_name=params.model_name,
        barcode=params.barcode,
        has_batch=params.has_batch,
        has_serial_no=params.has_serial_no,
        has_expiry_date=params.has_expiry_date,
    )
    database.session.add(item)
    database.session.flush()
    for uom_row in resolved_uom_rows:
        database.session.add(
            ItemUOMConversion(
                item_code=item.code,
                from_uom=uom_row.uom_code,
                to_uom=params.default_uom,
                conversion_factor=uom_row.conversion_factor,
            )
        )
    for account_row in resolved_account_rows:
        database.session.add(
            ItemAccount(
                item_code=item.code,
                company=account_row.company,
                expense_account_id=account_row.expense_account_id,
                income_account_id=account_row.income_account_id,
                cogs_account_id=account_row.cogs_account_id,
                stock_adjustment_account_id=account_row.stock_adjustment_account_id,
                cost_center_code=account_row.cost_center_code,
            )
        )
    log_create_snapshot(item, _item_audit_snapshot(item))
    return item


def _item_audit_snapshot(item: Item) -> dict[str, Any]:
    """Captura el artículo y las filas asociadas dentro de la transacción."""
    snapshot = {column.name: getattr(item, column.name) for column in item.__table__.columns}
    for model, key, ordering in (
        (ItemUOMConversion, "uom_conversions", ItemUOMConversion.from_uom),
        (ItemAccount, "company_accounts", ItemAccount.company),
    ):
        rows = database.session.execute(database.select(model).filter_by(item_code=item.code).order_by(ordering)).scalars()
        snapshot[key] = [{column.name: getattr(row, column.name) for column in model.__table__.columns} for row in rows]
    return snapshot


def list_item_account_rows(item_code: str) -> list[ItemAccount]:
    """Lista la configuracion contable por compania de un item."""
    query = select(ItemAccount).filter_by(item_code=item_code).order_by(ItemAccount.company)
    return list(database.session.execute(query).scalars().all())


def _item_accounts_para(alcanze_editable: bool, item_code: str) -> list[ItemAccount]:
    """Acota las filas contables de un item al alcance del usuario actual.

    ``alcanze_editable=True`` exige además el permiso de edición (usado
    por el formulario para no exponer filas que su reenvío anularía).
    """
    try:
        autenticado = bool(current_user and current_user.is_authenticated)
    except Exception:  # pragma: no cover - fuera de request context
        return []
    if not autenticado:
        return []
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("inventory"), usuario=current_user.id)
    if permissions.administrador and is_desktop_mode():
        return list_item_account_rows(item_code)
    if alcanze_editable and not permissions.editar:
        return []
    if not permissions.consultar and not permissions.editar:
        return []
    autorizadas = {str(company) for company in permissions.obtener_companias_autorizadas()}
    return [row for row in list_item_account_rows(item_code) if str(row.company) in autorizadas]


def list_item_account_rows_visible(item_code: str) -> list[ItemAccount]:
    """Filas contables del item visibles por consulta para el usuario actual."""
    return _item_accounts_para(False, item_code)


def list_item_account_rows_editable(item_code: str) -> list[ItemAccount]:
    """Filas contables del item que el usuario puede editar."""
    return _item_accounts_para(True, item_code)


def parse_item_account_rows(form: Mapping[str, Any]) -> list[ItemAccountRow]:
    """Convierte filas contables por compania enviadas por formulario en objetos tipados."""
    companies = _request_values(form, "account_company")
    expense_accounts = _request_values(form, "expense_account_id")
    income_accounts = _request_values(form, "income_account_id")
    cogs_accounts = _request_values(form, "cogs_account_id")
    stock_adjustment_accounts = _request_values(form, "stock_adjustment_account_id")
    stock_adjustment_provided = "stock_adjustment_account_id" in form
    cost_centers = _request_values(form, "cost_center_code")
    rows: list[ItemAccountRow] = []
    for index, company in enumerate(companies):
        values = [
            _clean_row_value(values, index)
            for values in (expense_accounts, income_accounts, cogs_accounts, stock_adjustment_accounts, cost_centers)
        ]
        cleaned_company = str(company or "").strip()
        if not cleaned_company and not values[0] and not values[-1]:
            continue
        rows.append(
            ItemAccountRow(
                company=cleaned_company,
                expense_account_id=values[0],
                income_account_id=values[1],
                cogs_account_id=values[2],
                stock_adjustment_account_id=values[3],
                stock_adjustment_provided=stock_adjustment_provided,
                cost_center_code=values[4],
            )
        )
    return rows


def _clean_row_value(values: list[Any], index: int) -> str | None:
    """Obtiene y normaliza un valor de una columna repetible."""
    if index >= len(values):
        return None
    return str(values[index] or "").strip() or None


def validate_item_account_rows(
    item_type: str,
    is_stock_item: bool,
    rows: list[ItemAccountRow],
    *,
    action: str = "crear",
) -> None:
    """Valida la configuracion contable del item por compania."""
    requires_expense_by_company = item_type == "service" or not is_stock_item
    if requires_expense_by_company and not rows:
        raise InventoryServiceError(
            _("Los servicios y artículos no inventariables requieren cuenta de gasto predeterminada por compañia.")
        )

    seen_companies: set[str] = set()
    for row in rows:
        require_master_company_action("inventory", action, [row.company])
        _validate_single_item_account_row(row, requires_expense_by_company, seen_companies)
        seen_companies.add(row.company)


def _validate_single_item_account_row(row: ItemAccountRow, requires_expense: bool, seen_companies: set[str]) -> None:
    """Valida una fila contable individual del item."""
    if not row.company:
        raise InventoryServiceError(_("Cada fila contable del item debe indicar una compañia."))
    if row.company in seen_companies:
        raise InventoryServiceError(_("No se puede repetir la misma compañia en la configuración contable del item."))
    if database.session.execute(select(Entity).filter_by(code=row.company)).scalar_one_or_none() is None:
        raise InventoryServiceError(_("La compañia '%(company)s' no existe.") % {"company": row.company})
    for account_id, account_type, label in (
        (row.expense_account_id, "expense", "gasto"),
        (row.income_account_id, "income", "ingreso"),
        (row.cogs_account_id, "cogs", "costo de venta"),
        (row.stock_adjustment_account_id, "stock_adjustment", "ajuste de inventario"),
    ):
        _validate_item_account(row.company, account_id, account_type, label)
    _validate_cost_center(row.company, row.cost_center_code)
    if requires_expense and not row.expense_account_id:
        raise InventoryServiceError(
            _("Los servicios y artículos no inventariables requieren cuenta de gasto predeterminada por compañia.")
        )
    if requires_expense and not row.cost_center_code:
        raise InventoryServiceError(
            _("Los servicios y artículos no inventariables requieren centro de costo predeterminado por compañia.")
        )


def _validate_item_account(company: str, account_id: str | None, expected_type: str, label: str) -> None:
    """Valida que una cuenta exista, pertenezca a la compañia y coincida con el tipo esperado."""
    if not account_id:
        return
    account = database.session.get(Accounts, account_id)
    if account is None or account.entity != company:
        raise InventoryServiceError(_("La cuenta de %(label)s no pertenece a la compañia seleccionada.") % {"label": label})
    account_type = (account.account_type or "").strip().lower()
    expected_aliases = {
        "expense": {"expense", "cogs", "cost_of_goods_sold"},
        "income": {"income"},
        "cogs": {"cogs", "cost_of_goods_sold", "expense"},
        "inventory": {"inventory", "current_asset"},
        "stock_adjustment": {"expense", "income", "inventory_adjustment"},
    }[expected_type]
    if account_type not in expected_aliases:
        raise InventoryServiceError(
            _("La cuenta de %(label)s debe ser valida para %(label)s en la compañia.") % {"label": label}
        )


def _validate_cost_center(company: str, cost_center_code: str | None) -> None:
    """Valida que el centro de costo exista y pertenezca a la compañia."""
    if not cost_center_code:
        return
    cost_center = database.session.execute(
        select(CostCenter).filter_by(entity=company, code=cost_center_code, active=True, enabled=True)
    ).scalar_one_or_none()
    if cost_center is None:
        raise InventoryServiceError(_("El centro de costo no pertenece a la compañia seleccionada."))


def default_uom_change_allowed(item_code: str, new_default_uom: str) -> bool:
    """Indica si una nueva unidad base puede aplicarse al item."""
    if not item_code or not new_default_uom:
        return True
    current_item = database.session.execute(select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if not current_item:
        return True
    if current_item.default_uom == new_default_uom:
        return True
    return not _item_has_records(item_code)


def _item_has_records(item_code: str) -> bool:
    """Detect active stock usage or a positive migrated stock balance."""
    stock_statement = select(1).select_from(StockLedgerEntry).where(StockLedgerEntry.item_code == item_code).limit(1)
    if database.session.execute(stock_statement).first():
        return True

    bin_statement = (
        select(1)
        .select_from(StockBin)
        .where(
            StockBin.item_code == item_code,
            (StockBin.actual_qty > 0) | (StockBin.stock_value > 0),
        )
        .limit(1)
    )
    if database.session.execute(bin_statement).first():
        return True

    document_lines = (
        (StockEntryItem, StockEntry, "stock_entry_id"),
        (PurchaseOrderItem, PurchaseOrder, "purchase_order_id"),
        (PurchaseReceiptItem, PurchaseReceipt, "purchase_receipt_id"),
        (PurchaseInvoiceItem, PurchaseInvoice, "purchase_invoice_id"),
        (SalesOrderItem, SalesOrder, "sales_order_id"),
        (DeliveryNoteItem, DeliveryNote, "delivery_note_id"),
        (SalesInvoiceItem, SalesInvoice, "sales_invoice_id"),
        (PurchaseRequestItem, PurchaseRequest, "purchase_request_id"),
        (PurchaseQuotationItem, PurchaseQuotation, "purchase_quotation_id"),
        (SupplierQuotationItem, SupplierQuotation, "supplier_quotation_id"),
        (SalesRequestItem, SalesRequest, "sales_request_id"),
        (SalesQuotationItem, SalesQuotation, "sales_quotation_id"),
        (ImportLandedCostItem, ImportLandedCost, "import_landed_cost_id"),
    )
    for line_model, document_model, foreign_key in document_lines:
        line_table = line_model.__table__
        document_table = document_model.__table__
        line_reference = line_table.c.get(foreign_key)
        if line_reference is None:
            continue
        statement = (
            select(1)
            .select_from(line_table)
            .join(document_table, line_reference == document_table.c.id)
            .where(line_table.c.item_code == item_code)
            .limit(1)
        )
        if database.session.execute(statement).first():
            return True
    return False


def _request_values(form: Mapping[str, Any], key: str) -> list[Any]:
    """Obtiene una lista de valores desde un formulario o mapping multi-valor."""
    if hasattr(form, "getlist"):
        return list(form.getlist(key))  # type: ignore[attr-defined]
    value = form.get(key)
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]
