# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio de conciliacion de recepciones de compra con facturas de proveedor.

Framework desacoplado de conciliacion de compras (process-first, event-driven).
Soporta matching 2-way (OC vs Factura) y 3-way (OC vs Recepcion vs Factura).
Los parametros son configurables por compania mediante PurchaseMatchingConfig.

Nota de diseño: la terminologia GR/IR (Goods Receipt / Invoice Receipt) es
propia de SAP y queda prohibida en este proyecto.  Se utiliza el termino
generico "Conciliacion de Compras" o "Purchase Reconciliation".
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Any, Sequence, cast

from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from cacao_accounting.database import (
    DocumentRelation,
    Item,
    ItemUOMConversion,
    PurchaseEconomicEvent,
    PurchaseCreditNoteAllocation,
    PurchaseInvoiceReceiptAllocation,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseMatchingConfig,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseReceiptReturnAllocation,
    PurchaseReconciliation,
    PurchaseReconciliationItem,
    database,
    obtiene_texto_unico,
)

from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.numbers import quantize_scale
from cacao_accounting.i18n import _

RECEIPT_LINE_NOT_FOUND_ERROR = "No existe linea de recepcion compatible para la linea de factura."


def _persist_allocation_rows(rows: Sequence[Any]) -> None:
    """Persist append-only allocations under the audited service scope."""
    if not rows:
        return
    from cacao_accounting.internal_control_service import flow_evidence_transition

    with flow_evidence_transition(*rows):
        for row in rows:
            database.session.add(row)
        database.session.flush()


# ---------------------------------------------------------------------------
# Enums publicos para estados y tipos
# ---------------------------------------------------------------------------


class MatchingType(str, Enum):
    """Tipo de matching de compras soportado."""

    TWO_WAY = "2-way"
    THREE_WAY = "3-way"


class MatchingResult(str, Enum):
    """Resultado de la evaluacion del motor de matching."""

    MATCH_OK = "MATCH_OK"
    MATCH_PARTIAL = "MATCH_PARTIAL"
    MATCH_FAILED = "MATCH_FAILED"


class ToleranceType(str, Enum):
    """Tipo de tolerancia: porcentaje o valor absoluto."""

    PERCENTAGE = "percentage"
    ABSOLUTE = "absolute"


class EventType(str, Enum):
    """Tipos de eventos economicos inmutables generados por el flujo de compras."""

    GOODS_RECEIVED = "GOODS_RECEIVED"
    INVOICE_RECEIVED = "INVOICE_RECEIVED"
    MATCH_COMPLETED = "MATCH_COMPLETED"
    MATCH_FAILED = "MATCH_FAILED"
    MATCH_CANCELLED = "MATCH_CANCELLED"
    GOODS_RECEIVED_CANCELLED = "GOODS_RECEIVED_CANCELLED"


# ---------------------------------------------------------------------------
# Excepciones
# ---------------------------------------------------------------------------


class PurchaseReconciliationError(ValueError):
    """Error controlado del motor de conciliacion de compras."""


# ---------------------------------------------------------------------------
# Dataclasses de resultado
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PurchaseReconciliationResult:
    """Resultado resumido de una conciliacion de compras."""

    reconciliation_id: str
    matched_qty: Decimal
    matched_amount: Decimal
    price_difference: Decimal
    status: str
    matching_result: str


@dataclass(frozen=True)
class PurchasePendingRow:
    """Fila pendiente de conciliacion de compras."""

    purchase_receipt_id: str
    purchase_receipt_item_id: str
    item_code: str
    warehouse: str | None
    uom: str | None
    pending_qty: Decimal
    pending_amount: Decimal
    status: str
    transaction_currency: str | None
    purchase_order_id: str | None
    purchase_order_document_no: str | None
    purchase_receipt_document_no: str | None
    supplier_id: str | None
    supplier_name: str | None
    posting_date: date | None
    pending_base_amount: Decimal | None = None
    base_currency: str | None = None


@dataclass
class _AggregatedLines:
    key: tuple[str, str | None, str | None]
    lines: list[Any] = field(default_factory=list)
    qty: Decimal = Decimal("0")
    amount: Decimal = Decimal("0")

    @property
    def rate(self) -> Decimal:
        if self.qty == 0:
            return Decimal("0")
        return self.amount / self.qty


@dataclass
class PurchaseReconciliationPanelGroup:
    """Grupo de conciliaciones para el panel colapsable por orden de compra."""

    purchase_order_id: str | None
    purchase_order_name: str
    reconciliations: list[PurchaseReconciliation] = field(default_factory=list)
    receipt_count: int = 0
    invoice_count: int = 0
    worst_status: str = "reconciled"


@dataclass(frozen=True)
class MatchingConfig:
    """Configuracion del motor de matching extraida de PurchaseMatchingConfig."""

    matching_type: str
    price_tolerance_type: str
    price_tolerance_value: Decimal
    qty_tolerance_type: str
    qty_tolerance_value: Decimal
    require_purchase_order: bool
    bridge_account_required: bool
    auto_reconcile: bool
    allow_price_difference: bool


@dataclass(frozen=True)
class _MatchingTotals:
    """Totales calculados antes de finalizar una conciliacion."""

    total_qty: Decimal
    total_amount: Decimal
    total_price_difference: Decimal
    total_amount_difference: Decimal
    total_invoiced_qty: Decimal
    total_reference_qty: Decimal
    price_tolerance_failed: bool


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------


def _decimal_value(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _line_qty(line: Any) -> Decimal:
    return _required_base_qty(line)


def _required_base_qty(line: Any) -> Decimal:
    """Read a persisted line quantity without interpreting its presentation UOM."""
    value = getattr(line, "qty_in_base_uom", None)
    if value is None:
        raise PurchaseReconciliationError(
            _("La línea %(item)s no tiene cantidad en la UOM base del artículo.") % {"item": getattr(line, "id", "")}
        )
    quantity = _decimal_value(value)
    if not quantity.is_finite():
        raise PurchaseReconciliationError(_("La cantidad en la UOM base debe ser finita."))
    return quantity


def _line_amount(line: Any) -> Decimal:
    raw_amount = getattr(line, "amount", None)
    if raw_amount is not None:
        return _decimal_value(raw_amount)
    return _line_qty(line) * _decimal_value(getattr(line, "rate", None) or getattr(line, "valuation_rate", None))


def _quantize_allocation_amount(amount: Decimal, currency: str | None) -> Decimal:
    """Cuantiza un importe de asignación a la escala configurada de su moneda.

    Fail-closed: sin moneda no hay contrato de precisión y el importe no debe
    persistirse sin cuantizar.
    """
    if not currency:
        raise PurchaseReconciliationError(_("La asignación requiere una moneda para cuantizar su importe."))
    return quantize_currency_amount(amount, str(currency))


def _line_rate(line: Any) -> Decimal:
    qty = _line_qty(line)
    if qty <= 0:
        raise PurchaseReconciliationError(_("La linea de conciliación requiere cantidad positiva."))
    # La tasa es un valor de cálculo: se conserva exacta para no acumular
    # error al recomponer (10.00 / 3 x 3). La cuantización ocurre al persistir.
    return _line_amount(line) / qty


def _pending_line_totals(lines: list[Any], *, order_mode: bool) -> tuple[Decimal, Decimal]:
    """Suma cantidad e importe de las líneas fuente que siguen pendientes (#1425).

    El promedio del grupo histórico completo (`_AggregatedLines.rate`) mezcla
    líneas ya consumidas con líneas disponibles. El matching debe comparar la
    factura contra las tarifas de las líneas que aún pueden asignarse.
    """
    pending_qty = Decimal("0")
    pending_amount = Decimal("0")
    for line in lines:
        matched_qty = _matched_qty_for_order_item(line.id) if order_mode else _matched_qty_for_receipt_item(line.id)
        available_qty = _line_qty(line) - matched_qty
        if available_qty <= 0:
            continue
        pending_qty += available_qty
        pending_amount += _line_rate(line) * available_qty
    return pending_qty, pending_amount


def _pending_line_rate(lines: list[Any], *, order_mode: bool) -> tuple[Decimal, Decimal, Decimal]:
    """Devuelve cantidad, importe y tarifa de referencia de las líneas pendientes."""
    pending_qty, pending_amount = _pending_line_totals(lines, order_mode=order_mode)
    if pending_qty <= 0:
        return pending_qty, pending_amount, Decimal("0")
    return pending_qty, pending_amount, pending_amount / pending_qty


def _apply_as_of_cutoff(query: Any, effective_date: Any, as_of_date: date | None) -> Any:
    """Restringe la consulta a la evidencia efectiva hasta la fecha de corte."""
    if as_of_date is None:
        return query
    return query.where(effective_date <= as_of_date)


def _reconciliation_effective_date() -> Any:
    """Fecha contable de una conciliacion de compras.

    ``matched_date`` se persiste al conciliar. Las filas historicas que no lo
    registraron usan como respaldo la fecha de la factura que origino el match.
    """
    return func.coalesce(PurchaseReconciliation.matched_date, PurchaseInvoice.posting_date)


def _reconciled_sum_for_receipt_item(receipt_item_id: str, column: Any, as_of_date: date | None) -> Decimal:
    """Suma evidencia de conciliacion aplicada hasta la fecha de corte."""
    query = (
        select(func.coalesce(func.sum(column), 0))
        .join(
            PurchaseReconciliation,
            PurchaseReconciliation.id == PurchaseReconciliationItem.purchase_reconciliation_id,
        )
        .join(
            PurchaseInvoiceItem,
            PurchaseInvoiceItem.id == PurchaseReconciliationItem.purchase_invoice_item_id,
        )
        .join(
            PurchaseInvoice,
            PurchaseInvoice.id == PurchaseInvoiceItem.purchase_invoice_id,
        )
        .where(
            PurchaseReconciliationItem.purchase_receipt_item_id == receipt_item_id,
            PurchaseReconciliationItem.status != "cancelled",
        )
    )
    return _decimal_value(
        database.session.execute(_apply_as_of_cutoff(query, _reconciliation_effective_date(), as_of_date)).scalar_one()
    )


def _allocated_sum_for_receipt_item(receipt_item_id: str, column: Any, as_of_date: date | None) -> Decimal:
    """Suma asignaciones factura/recepcion efectivas hasta la fecha de corte."""
    query = (
        select(func.coalesce(func.sum(column), 0))
        .join(
            PurchaseInvoiceItem,
            PurchaseInvoiceItem.id == PurchaseInvoiceReceiptAllocation.invoice_item_id,
        )
        .join(
            PurchaseInvoice,
            PurchaseInvoice.id == PurchaseInvoiceItem.purchase_invoice_id,
        )
        .where(
            PurchaseInvoiceReceiptAllocation.receipt_item_id == receipt_item_id,
            PurchaseInvoiceReceiptAllocation.status == "active",
        )
    )
    return _decimal_value(
        database.session.execute(_apply_as_of_cutoff(query, PurchaseInvoice.posting_date, as_of_date)).scalar_one()
    )


def get_purchase_receipt_for_update(receipt_id: str) -> PurchaseReceipt | None:
    """Relee una recepción bajo lock, refrescando entidades ya cargadas (#2283)."""
    return database.session.execute(
        select(PurchaseReceipt)
        .where(PurchaseReceipt.id == receipt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def get_active_return_allocations_for_update(original_receipt_item_id: str) -> list[PurchaseReceiptReturnAllocation]:
    """Devuelve bajo lock las devoluciones activas de una línea receptora (#2283)."""
    return list(
        database.session.execute(
            select(PurchaseReceiptReturnAllocation)
            .where(
                PurchaseReceiptReturnAllocation.original_receipt_item_id == original_receipt_item_id,
                PurchaseReceiptReturnAllocation.status == "active",
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )


def _returned_sum_for_receipt_item(receipt_item_id: str, column: Any, as_of_date: date | None) -> Decimal:
    """Suma devoluciones fisicas efectivas hasta la fecha de corte."""
    query = (
        select(func.coalesce(func.sum(column), 0))
        .join(
            PurchaseReceiptItem,
            PurchaseReceiptItem.id == PurchaseReceiptReturnAllocation.return_receipt_item_id,
        )
        .join(
            PurchaseReceipt,
            PurchaseReceipt.id == PurchaseReceiptItem.purchase_receipt_id,
        )
        .where(
            PurchaseReceiptReturnAllocation.original_receipt_item_id == receipt_item_id,
            PurchaseReceiptReturnAllocation.status == "active",
        )
    )
    return _decimal_value(
        database.session.execute(_apply_as_of_cutoff(query, PurchaseReceipt.posting_date, as_of_date)).scalar_one()
    )


def _matched_qty_for_receipt_item(receipt_item_id: str, as_of_date: date | None = None) -> Decimal:
    """Cantidad aplicada a una linea de recepcion, opcionalmente a una fecha."""
    matched = _reconciled_sum_for_receipt_item(receipt_item_id, PurchaseReconciliationItem.matched_qty, as_of_date)
    allocated = _allocated_sum_for_receipt_item(receipt_item_id, PurchaseInvoiceReceiptAllocation.qty_in_base_uom, as_of_date)
    returned = _returned_sum_for_receipt_item(receipt_item_id, PurchaseReceiptReturnAllocation.qty_in_base_uom, as_of_date)
    matched_value = allocated if allocated > 0 else matched
    return matched_value + returned


def _matched_amount_for_receipt_item(receipt_item_id: str, as_of_date: date | None = None) -> Decimal:
    """Devuelve el importe aplicado a una linea de recepcion, opcionalmente a una fecha."""
    matched = _reconciled_sum_for_receipt_item(receipt_item_id, PurchaseReconciliationItem.matched_amount, as_of_date)
    allocated = _allocated_sum_for_receipt_item(receipt_item_id, PurchaseInvoiceReceiptAllocation.receipt_amount, as_of_date)
    returned = _returned_sum_for_receipt_item(receipt_item_id, PurchaseReceiptReturnAllocation.amount, as_of_date)
    matched_value = allocated if allocated > 0 else matched
    return matched_value + returned


def _receipt_line_base_amount(item: PurchaseReceiptItem, receipt: PurchaseReceipt) -> Decimal:
    """Devuelve el importe base persistido para la línea de recepción."""
    base_currency = receipt.base_currency
    if not base_currency:
        raise PurchaseReconciliationError(_("La recepción requiere una moneda base explícita."))
    base_amount = getattr(item, "base_amount", None)
    if base_amount is not None:
        return _decimal_value(base_amount)

    transaction_currency = receipt.transaction_currency
    if not transaction_currency:
        raise PurchaseReconciliationError(_("La recepción requiere monedas explícitas para calcular el importe base."))
    exchange_rate = _decimal_value(receipt.exchange_rate)
    if exchange_rate == 0 and transaction_currency == base_currency:
        exchange_rate = Decimal("1")
    if exchange_rate <= 0:
        raise PurchaseReconciliationError(_("La recepción requiere un tipo de cambio positivo para calcular el importe base."))
    return quantize_currency_amount(_line_amount(item) * exchange_rate, base_currency)


def _pending_receipt_line_base_amount(receipt: PurchaseReceipt, item: PurchaseReceiptItem, as_of_date: date | None) -> Decimal:
    """Calcula el importe base pendiente con la evidencia disponible al corte."""
    base_amount = _receipt_line_base_amount(item, receipt)
    allocated_qty = _allocated_sum_for_receipt_item(item.id, PurchaseInvoiceReceiptAllocation.qty_in_base_uom, as_of_date)
    returned_base_amount = _returned_sum_for_receipt_item(item.id, PurchaseReceiptReturnAllocation.base_amount, as_of_date)
    if allocated_qty > 0:
        consumed_base_amount = _allocated_sum_for_receipt_item(
            item.id, PurchaseInvoiceReceiptAllocation.receipt_base_amount, as_of_date
        )
    else:
        matched_qty = _reconciled_sum_for_receipt_item(item.id, PurchaseReconciliationItem.matched_qty, as_of_date)
        line_qty = _line_qty(item)
        bounded_qty = min(max(matched_qty, Decimal("0")), line_qty)
        consumed_base_amount = (
            quantize_currency_amount(base_amount * bounded_qty / line_qty, receipt.base_currency)
            if line_qty > 0
            else Decimal("0")
        )
    return max(Decimal("0"), base_amount - consumed_base_amount - returned_base_amount)


def _build_purchase_pending_row(
    receipt: PurchaseReceipt,
    item: PurchaseReceiptItem,
    order_document_no: str | None,
    as_of_date: date | None,
    include_base_amounts: bool,
) -> PurchasePendingRow | None:
    """Construye una fila pendiente con importes nominales y base opcionales."""
    item_qty = _line_qty(item)
    item_amount = _line_amount(item)
    matched_qty = _matched_qty_for_receipt_item(item.id, as_of_date)
    matched_amount = _matched_amount_for_receipt_item(item.id, as_of_date)
    pending_qty = max(Decimal("0"), item_qty - matched_qty)
    pending_amount = max(Decimal("0"), item_amount - matched_amount)
    if pending_qty <= 0 and pending_amount <= 0:
        return None
    return PurchasePendingRow(
        purchase_receipt_id=receipt.id,
        purchase_receipt_item_id=item.id,
        item_code=item.item_code,
        warehouse=item.warehouse,
        uom=item.uom,
        pending_qty=pending_qty,
        pending_amount=pending_amount,
        status="partial" if pending_qty < item_qty else "open",
        transaction_currency=receipt.transaction_currency,
        purchase_order_id=receipt.purchase_order_id,
        purchase_order_document_no=order_document_no or receipt.purchase_order_id,
        purchase_receipt_document_no=receipt.document_no,
        supplier_id=receipt.supplier_id,
        supplier_name=receipt.supplier_name,
        posting_date=receipt.posting_date,
        pending_base_amount=(_pending_receipt_line_base_amount(receipt, item, as_of_date) if include_base_amounts else None),
        base_currency=receipt.base_currency if include_base_amounts else None,
    )


def _item_qty_in_base_uom(item: Any) -> Decimal:
    """Return the stored canonical base quantity for allocation limits."""
    return _required_base_qty(item)


def _allocated_invoice_qty(invoice_item_id: str) -> Decimal:
    """Return the active quantity already allocated from an invoice line."""
    consulta = select(PurchaseInvoiceReceiptAllocation.qty_in_base_uom).where(
        PurchaseInvoiceReceiptAllocation.invoice_item_id == invoice_item_id,
        PurchaseInvoiceReceiptAllocation.status == "active",
    )
    if database.engine.dialect.name != "sqlite":
        consulta = consulta.with_for_update()
    cantidades = database.session.execute(consulta).scalars().all()
    return sum((_decimal_value(cantidad) for cantidad in cantidades), Decimal("0"))


def _allocated_receipt_qty(receipt_item_id: str) -> Decimal:
    """Return active invoice allocation quantity for one receipt line."""
    value = database.session.execute(
        select(func.coalesce(func.sum(PurchaseInvoiceReceiptAllocation.qty_in_base_uom), 0)).where(
            PurchaseInvoiceReceiptAllocation.receipt_item_id == receipt_item_id,
            PurchaseInvoiceReceiptAllocation.status == "active",
        )
    ).scalar_one()
    returned = database.session.execute(
        select(func.coalesce(func.sum(PurchaseReceiptReturnAllocation.qty_in_base_uom), 0)).where(
            PurchaseReceiptReturnAllocation.original_receipt_item_id == receipt_item_id,
            PurchaseReceiptReturnAllocation.status == "active",
        )
    ).scalar_one()
    return _decimal_value(value) + _decimal_value(returned)


def _allocatable_invoices(receipt: PurchaseReceipt, invoice_id: str | None) -> list[PurchaseInvoice]:
    """Return the invoices eligible to allocate against a receipt."""
    if not invoice_id and not receipt.purchase_order_id:
        return []
    query = select(PurchaseInvoice).where(
        PurchaseInvoice.company == receipt.company,
        PurchaseInvoice.supplier_id == receipt.supplier_id,
        PurchaseInvoice.docstatus == 1,
        PurchaseInvoice.is_return.is_(False),
    )
    if invoice_id:
        query = query.where(PurchaseInvoice.id == invoice_id)
    else:
        query = query.where(
            PurchaseInvoice.purchase_order_id == receipt.purchase_order_id,
            PurchaseInvoice.posting_date <= receipt.posting_date,
        )
    return list(database.session.execute(query.order_by(PurchaseInvoice.posting_date, PurchaseInvoice.id)).scalars().all())


def _assert_same_transaction_currency(invoice: PurchaseInvoice, receipt: PurchaseReceipt) -> None:
    """Reject allocating an invoice and receipt issued in different currencies."""
    if invoice.transaction_currency and receipt.transaction_currency:
        if invoice.transaction_currency != receipt.transaction_currency:
            raise PurchaseReconciliationError(_("La factura y la recepción deben usar la misma moneda."))


def _receipt_item_allocatable_qty(receipt_item: PurchaseReceiptItem, remaining_invoice_qty: Decimal) -> Decimal | None:
    """Return the qty a receipt line can still allocate, or None if exhausted."""
    remaining_receipt_qty = _item_qty_in_base_uom(receipt_item) - _allocated_receipt_qty(receipt_item.id)
    if remaining_receipt_qty <= 0:
        return None
    return min(remaining_invoice_qty, remaining_receipt_qty)


def _build_invoice_receipt_allocation(
    receipt: PurchaseReceipt,
    invoice: PurchaseInvoice,
    receipt_item: PurchaseReceiptItem,
    invoice_item: PurchaseInvoiceItem,
    qty_base: Decimal,
) -> PurchaseInvoiceReceiptAllocation:
    """Build the append-only allocation row for a matched invoice/receipt line pair."""
    receipt_qty_base = _item_qty_in_base_uom(receipt_item)
    invoice_qty_base = _item_qty_in_base_uom(invoice_item)
    if receipt_qty_base <= 0 or invoice_qty_base <= 0:
        raise PurchaseReconciliationError(_("Las líneas de factura y recepción deben tener cantidad positiva."))
    transaction_currency = invoice.transaction_currency or receipt.transaction_currency or receipt.base_currency
    base_currency = invoice.base_currency or receipt.base_currency
    receipt_amount = _quantize_allocation_amount(
        _line_amount(receipt_item) * qty_base / receipt_qty_base,
        transaction_currency,
    )
    invoice_amount = _quantize_allocation_amount(
        _line_amount(invoice_item) * qty_base / invoice_qty_base,
        transaction_currency,
    )
    receipt_fx = _decimal_value(receipt.exchange_rate) or Decimal("1")
    invoice_fx = _decimal_value(invoice.exchange_rate) or Decimal("1")
    receipt_base_amount = _quantize_allocation_amount(receipt_amount * receipt_fx, base_currency)
    invoice_base_amount = _quantize_allocation_amount(invoice_amount * invoice_fx, base_currency)
    price_base = _quantize_allocation_amount((invoice_amount - receipt_amount) * invoice_fx, base_currency)
    exchange_base = invoice_base_amount - receipt_base_amount - price_base
    return PurchaseInvoiceReceiptAllocation(
        invoice_item_id=invoice_item.id,
        receipt_item_id=receipt_item.id,
        company=receipt.company,
        qty_in_base_uom=qty_base,
        receipt_amount=receipt_amount,
        receipt_base_amount=receipt_base_amount,
        invoice_amount=invoice_amount,
        invoice_base_amount=invoice_base_amount,
        price_variance_base=price_base,
        exchange_variance_base=exchange_base,
        transaction_currency=transaction_currency,
        base_currency=base_currency,
        receipt_exchange_rate=receipt_fx,
        invoice_exchange_rate=invoice_fx,
        status="active",
    )


def _active_receipt_item_for_invoice_line(
    receipt: PurchaseReceipt,
    invoice_item: PurchaseInvoiceItem,
    receipt_items: list[PurchaseReceiptItem],
) -> PurchaseReceiptItem | None:
    """Resuelve la línea de recepción vinculada a la línea de factura (#1426).

    La captura de la factura guarda ``source_item_id`` en ``DocumentRelation``.
    Cuando la recepción repite un artículo esa relación es la única identidad
    inequívoca; elegir por ``item_code`` podría consumir otra línea (con distinto
    costo, bodega o lote) de la que el usuario vinculó.
    """
    by_id = {item.id: item for item in receipt_items}
    linked_ids = {
        str(source_item_id)
        for source_item_id in database.session.execute(
            select(DocumentRelation.source_item_id).where(
                DocumentRelation.source_type == "purchase_receipt",
                DocumentRelation.source_id == receipt.id,
                DocumentRelation.target_type == "purchase_invoice",
                DocumentRelation.target_id == invoice_item.purchase_invoice_id,
                DocumentRelation.target_item_id == invoice_item.id,
                DocumentRelation.status == "active",
            )
        ).scalars()
        if source_item_id
    }
    if len(linked_ids) != 1:
        return None
    linked = by_id.get(linked_ids.pop())
    if linked is None or linked.item_code != invoice_item.item_code:
        return None
    return linked


def _invoice_item_has_other_receipt(invoice_item_id: str, receipt_id: str) -> bool:
    """Return whether the invoice line is linked to a different receipt."""
    return (
        database.session.execute(
            select(DocumentRelation.id).where(
                DocumentRelation.source_type == "purchase_receipt",
                DocumentRelation.target_type == "purchase_invoice",
                DocumentRelation.target_item_id == invoice_item_id,
                DocumentRelation.source_id != receipt_id,
                DocumentRelation.status == "active",
            )
        ).first()
        is not None
    )


def _allocate_invoice_lines(
    receipt: PurchaseReceipt,
    invoice: PurchaseInvoice,
    receipt_items: list[PurchaseReceiptItem],
) -> list[PurchaseInvoiceReceiptAllocation]:
    """Allocate every pending invoice line against the remaining receipt quantities."""
    allocations: list[PurchaseInvoiceReceiptAllocation] = []
    for invoice_item in _lock_invoice_items(invoice.id):
        remaining_invoice_qty = _item_qty_in_base_uom(invoice_item) - _allocated_invoice_qty(invoice_item.id)
        if remaining_invoice_qty <= 0:
            continue
        linked_item = _active_receipt_item_for_invoice_line(receipt, invoice_item, receipt_items)
        if linked_item is None and _invoice_item_has_other_receipt(invoice_item.id, receipt.id):
            # La línea pertenece a otra recepción del mismo documento consolidado.
            continue
        candidates = [linked_item] if linked_item is not None else receipt_items
        for receipt_item in candidates:
            if remaining_invoice_qty <= 0:
                break
            if receipt_item.item_code != invoice_item.item_code:
                continue
            qty_base = _receipt_item_allocatable_qty(receipt_item, remaining_invoice_qty)
            if qty_base is None:
                continue
            row = _build_invoice_receipt_allocation(receipt, invoice, receipt_item, invoice_item, qty_base)
            allocations.append(row)
            remaining_invoice_qty -= qty_base
    _persist_allocation_rows(allocations)
    return allocations


def allocate_purchase_invoice_receipt_lines(
    receipt_id: str,
    invoice_id: str | None = None,
) -> list[PurchaseInvoiceReceiptAllocation]:
    """Create deterministic line allocations for receipt/invoice compensation.

    A receipt may settle one or more invoices and a 2-way invoice may be
    settled by later receipts.  Allocation rows are never updated or deleted;
    cancellation marks the derived status and future allocations use only
    active rows.
    """
    receipt = database.session.get(PurchaseReceipt, receipt_id, with_for_update=True)
    if receipt is None or receipt.docstatus != 1 or receipt.is_return:
        return []
    invoices = _allocatable_invoices(receipt, invoice_id)
    receipt_items = _receipt_items(receipt.id)
    allocations: list[PurchaseInvoiceReceiptAllocation] = []
    for invoice in invoices:
        _assert_same_transaction_currency(invoice, receipt)
        from cacao_accounting.document_flow.service import lock_document_flow_document

        lock_document_flow_document("purchase_invoice", invoice.id)
        allocations.extend(_allocate_invoice_lines(receipt, invoice, receipt_items))
    database.session.flush()
    return allocations


def _return_original_item_from_relation(
    return_item: PurchaseReceiptItem,
    original: PurchaseReceipt,
) -> PurchaseReceiptItem | None:
    """Resuelve la línea original exacta mediante la relación de la devolución."""
    relation = database.session.execute(
        select(DocumentRelation).where(
            DocumentRelation.source_type == "purchase_receipt",
            DocumentRelation.source_id == original.id,
            DocumentRelation.target_type == "purchase_receipt",
            DocumentRelation.target_id == return_item.purchase_receipt_id,
            DocumentRelation.target_item_id == return_item.id,
            DocumentRelation.status == "active",
        )
    ).scalar_one_or_none()
    if relation is None or not relation.source_item_id:
        return None
    source_item = database.session.get(PurchaseReceiptItem, relation.source_item_id)
    if source_item is None or source_item.purchase_receipt_id != original.id:
        return None
    return source_item


def create_purchase_receipt_return_allocations(receipt_id: str) -> list[PurchaseReceiptReturnAllocation]:
    """Validate and persist physical return allocations against a receipt."""
    returned_receipt = database.session.get(PurchaseReceipt, receipt_id, with_for_update=True)
    if returned_receipt is None or not returned_receipt.is_return:
        return []
    if not returned_receipt.reversal_of:
        raise PurchaseReconciliationError(_("La devolución requiere una recepción original."))
    original = get_purchase_receipt_for_update(returned_receipt.reversal_of)
    if original is None or original.docstatus != 1:
        raise PurchaseReconciliationError(_("La recepción original debe estar aprobada."))
    if original.company != returned_receipt.company or original.supplier_id != returned_receipt.supplier_id:
        raise PurchaseReconciliationError(_("La devolución y la recepción original deben compartir compañía y proveedor."))
    original_items: dict[str, list[PurchaseReceiptItem]] = defaultdict(list)
    for item in _receipt_items(original.id):
        original_items[item.item_code].append(item)
    allocations: list[PurchaseReceiptReturnAllocation] = []
    for return_item in _receipt_items(returned_receipt.id):
        original_item = _return_original_item_from_relation(return_item, original)
        if original_item is None:
            original_candidates = original_items.get(return_item.item_code, [])
            if len(original_candidates) != 1:
                raise PurchaseReconciliationError(
                    _("La línea de devolución no corresponde de forma unívoca a la recepción original.")
                )
            original_item = original_candidates[0]
        qty = _decimal_value(return_item.qty)
        qty_in_base_uom = _item_qty_in_base_uom(return_item)
        already_returned = sum(
            (
                allocation.qty_in_base_uom or Decimal("0")
                for allocation in get_active_return_allocations_for_update(original_item.id)
            ),
            Decimal("0"),
        )
        if qty_in_base_uom + _decimal_value(already_returned) > _item_qty_in_base_uom(original_item):
            raise PurchaseReconciliationError(_("La devolución excede la cantidad recibida original."))
        receipt_fx = _decimal_value(returned_receipt.exchange_rate) or Decimal("1")
        return_transaction_currency = returned_receipt.transaction_currency or returned_receipt.base_currency
        return_amount = _quantize_allocation_amount(_line_amount(return_item), return_transaction_currency)
        row = PurchaseReceiptReturnAllocation(
            original_receipt_item_id=original_item.id,
            return_receipt_item_id=return_item.id,
            company=returned_receipt.company,
            qty=qty,
            qty_in_base_uom=qty_in_base_uom,
            amount=return_amount,
            base_amount=_quantize_allocation_amount(
                return_amount * receipt_fx,
                returned_receipt.base_currency,
            ),
            transaction_currency=return_transaction_currency,
            base_currency=returned_receipt.base_currency,
            exchange_rate=receipt_fx,
            status="active",
        )
        allocations.append(row)
    _persist_allocation_rows(allocations)
    return allocations


def _index_items_by_code(items: list[Any]) -> dict[str, list[Any]]:
    """Group document lines by item code preserving their original order."""
    indexed: dict[str, list[Any]] = defaultdict(list)
    for item in items:
        indexed[item.item_code].append(item)
    return indexed


def _load_credit_note_and_source(
    credit_note_id: str,
) -> tuple[PurchaseInvoice | None, PurchaseInvoice | None]:
    """Load and validate a credit note together with its source invoice."""
    note = database.session.get(PurchaseInvoice, credit_note_id, with_for_update=True)
    if note is None or note.docstatus != 1 or note.document_type != "purchase_credit_note":
        return None, None
    if not note.reversal_of:
        raise PurchaseReconciliationError(_("La nota de crédito requiere una factura origen."))
    source = database.session.get(PurchaseInvoice, note.reversal_of, with_for_update=True)
    if source is None or source.docstatus != 1:
        raise PurchaseReconciliationError(_("La factura origen de la nota de crédito debe estar aprobada."))
    if source.company != note.company or source.supplier_id != note.supplier_id:
        raise PurchaseReconciliationError(_("La nota y la factura origen deben compartir compañía y proveedor."))
    return note, source


def ensure_physical_return_is_approved(note: PurchaseInvoice) -> PurchaseReceipt | None:
    """Lock and validate the return receipt referenced by a physical credit note.

    La cancelación de la devolución actualiza su estado bajo el lock de fila.
    Esta lectura bloqueante debe ejecutarse antes de cualquier validación
    genérica del enlace documental para que el POST de la nota no confirme
    contra una devolución que dejó de estar aprobada entre la validación y el
    commit (#2355/#2421).
    """
    if note.credit_note_type != "physical_return" or not note.purchase_receipt_id:
        return None
    return_receipt = database.session.get(
        PurchaseReceipt,
        note.purchase_receipt_id,
        with_for_update=True,
        populate_existing=True,
    )
    if return_receipt is None or not return_receipt.is_return or return_receipt.docstatus != 1:
        raise PurchaseReconciliationError(_("La nota física requiere una devolución de recepción aprobada."))
    return return_receipt


def _physical_return_items_by_code(note: PurchaseInvoice) -> dict[str, list[Any]]:
    """Index the physical return lines, requiring a posted return when applicable."""
    return_receipt = ensure_physical_return_is_approved(note)
    if return_receipt is None:
        return {}
    return _index_items_by_code(_receipt_items(return_receipt.id))


def _existing_credit_note_allocation(note_item: PurchaseInvoiceItem) -> PurchaseCreditNoteAllocation | None:
    """Return the active allocation already recorded for a credit note line, if any."""
    return database.session.execute(
        select(PurchaseCreditNoteAllocation).where(
            PurchaseCreditNoteAllocation.credit_note_item_id == note_item.id,
            PurchaseCreditNoteAllocation.status == "active",
        )
    ).scalar_one_or_none()


def _linked_source_item(
    note_item: PurchaseInvoiceItem,
    source_id: str,
    target_type: str,
    source_by_code: dict[str, list[Any]],
) -> PurchaseInvoiceItem | None:
    """Resuelve la línea origen exacta desde la relación documental activa.

    La captura de la nota guarda ``source_item_id`` en ``DocumentRelation``;
    cuando la factura repite el código de artículo esa relación es la única
    identidad inequívoca (#1424).
    """
    source_item_ids = {
        str(source_item_id)
        for source_item_id in database.session.execute(
            select(DocumentRelation.source_item_id).where(
                DocumentRelation.source_type == "purchase_invoice",
                DocumentRelation.source_id == source_id,
                DocumentRelation.target_type == target_type,
                DocumentRelation.target_id == note_item.purchase_invoice_id,
                DocumentRelation.target_item_id == note_item.id,
                DocumentRelation.status == "active",
            )
        ).scalars()
        if source_item_id
    }
    if len(source_item_ids) != 1:
        return None
    linked = database.session.get(PurchaseInvoiceItem, source_item_ids.pop())
    if linked is None or linked.purchase_invoice_id != source_id:
        return None
    if not any(candidate.id == linked.id for candidate in source_by_code.get(linked.item_code, [])):
        return None
    return linked


def _single_source_item(
    note_item: PurchaseInvoiceItem,
    source_by_code: dict[str, list[Any]],
    source_id: str | None = None,
    target_type: str = "purchase_credit_note",
) -> PurchaseInvoiceItem:
    """Resuelve la línea origen, priorizando la relación documental (#1424)."""
    linked = _linked_source_item(note_item, source_id, target_type, source_by_code) if source_id else None
    if linked is not None:
        return linked
    candidates = source_by_code.get(note_item.item_code, [])
    if len(candidates) != 1:
        raise PurchaseReconciliationError(_("La línea de la nota debe corresponder a una única línea de la factura origen."))
    return candidates[0]


def _validate_credit_note_line_capacity(source_item: PurchaseInvoiceItem, amount: Decimal) -> None:
    """Reject a credit note line that exceeds the remaining source line amount."""
    allocated_amount = database.session.execute(
        select(func.coalesce(func.sum(PurchaseCreditNoteAllocation.amount), 0)).where(
            PurchaseCreditNoteAllocation.invoice_item_id == source_item.id,
            PurchaseCreditNoteAllocation.status == "active",
        )
    ).scalar_one()
    if _decimal_value(allocated_amount) + amount > _line_amount(source_item):
        raise PurchaseReconciliationError(_("La nota de crédito excede el importe de la línea de la factura origen."))


def _resolve_physical_return_item(
    note_item: PurchaseInvoiceItem, return_items_by_code: dict[str, list[Any]]
) -> PurchaseReceiptItem:
    """Resolve the unique return line matching a credit note line."""
    matching_returns = return_items_by_code.get(note_item.item_code, [])
    if len(matching_returns) != 1:
        raise PurchaseReconciliationError(_("La nota física debe corresponder a una única línea de devolución de recepción."))
    return matching_returns[0]


def _validate_physical_return_binding(
    note_item: PurchaseInvoiceItem,
    source_item: PurchaseInvoiceItem,
    return_item: PurchaseReceiptItem,
    amount: Decimal,
) -> None:
    """Validate the return line is actively linked to the source invoice line."""
    return_allocation = database.session.execute(
        select(PurchaseReceiptReturnAllocation).where(
            PurchaseReceiptReturnAllocation.return_receipt_item_id == return_item.id,
            PurchaseReceiptReturnAllocation.status == "active",
        )
    ).scalar_one_or_none()
    if return_allocation is None:
        raise PurchaseReconciliationError(_("La devolución física no tiene asignación de recepción activa."))
    invoice_allocation = database.session.execute(
        select(PurchaseInvoiceReceiptAllocation).where(
            PurchaseInvoiceReceiptAllocation.invoice_item_id == source_item.id,
            PurchaseInvoiceReceiptAllocation.receipt_item_id == return_allocation.original_receipt_item_id,
            PurchaseInvoiceReceiptAllocation.status == "active",
        )
    ).scalar_one_or_none()
    if invoice_allocation is None:
        raise PurchaseReconciliationError(_("La devolución física no está vinculada a la factura origen."))
    if _item_qty_in_base_uom(note_item) > _item_qty_in_base_uom(return_item):
        raise PurchaseReconciliationError(_("La nota física excede la cantidad de la devolución de recepción."))
    return_invoice_amount = database.session.execute(
        select(func.coalesce(func.sum(PurchaseInvoiceReceiptAllocation.invoice_amount), 0)).where(
            PurchaseInvoiceReceiptAllocation.invoice_item_id == source_item.id,
            PurchaseInvoiceReceiptAllocation.receipt_item_id == return_allocation.original_receipt_item_id,
            PurchaseInvoiceReceiptAllocation.status == "active",
        )
    ).scalar_one()
    source_qty = _item_qty_in_base_uom(source_item)
    if source_qty <= 0:
        raise PurchaseReconciliationError(_("La línea de factura origen no tiene cantidad válida."))
    max_credit_amount = _decimal_value(return_invoice_amount) * _item_qty_in_base_uom(note_item) / source_qty
    if amount > max_credit_amount:
        raise PurchaseReconciliationError(_("La nota física excede el importe correspondiente a la devolución."))
    previous_qty = database.session.execute(
        select(func.coalesce(func.sum(PurchaseInvoiceItem.qty_in_base_uom), 0))
        .join(
            PurchaseCreditNoteAllocation,
            PurchaseCreditNoteAllocation.credit_note_item_id == PurchaseInvoiceItem.id,
        )
        .where(
            PurchaseCreditNoteAllocation.return_receipt_item_id == return_item.id,
            PurchaseCreditNoteAllocation.status == "active",
            PurchaseCreditNoteAllocation.allocation_type == "physical_return",
        )
    ).scalar_one()
    if _decimal_value(previous_qty) + _item_qty_in_base_uom(note_item) > _item_qty_in_base_uom(return_item):
        raise PurchaseReconciliationError(_("La nota física excede la cantidad acumulada de la devolución."))


def _build_credit_note_allocation(
    note: PurchaseInvoice,
    note_item: PurchaseInvoiceItem,
    source_item: PurchaseInvoiceItem,
    return_item: PurchaseReceiptItem | None,
    amount: Decimal,
    physical_return: bool,
) -> PurchaseCreditNoteAllocation:
    """Build the immutable credit note application row."""
    exchange_rate = _decimal_value(note.exchange_rate) or Decimal("1")
    transaction_currency = note.transaction_currency or note.base_currency
    quantized_amount = _quantize_allocation_amount(amount, transaction_currency)
    return PurchaseCreditNoteAllocation(
        credit_note_item_id=note_item.id,
        invoice_item_id=source_item.id,
        return_receipt_item_id=return_item.id if return_item else None,
        company=note.company,
        amount=quantized_amount,
        base_amount=_quantize_allocation_amount(quantized_amount * exchange_rate, note.base_currency),
        allocation_type="physical_return" if physical_return else "commercial_adjustment",
        transaction_currency=transaction_currency,
        base_currency=note.base_currency,
        exchange_rate=exchange_rate,
        status="active",
    )


def create_purchase_credit_note_allocations(credit_note_id: str) -> list[PurchaseCreditNoteAllocation]:
    """Persist auditable applications of a supplier credit note.

    Commercial adjustments are applied against the source invoice lines. A
    physical-return credit note must additionally reference a posted physical
    return whose lines are already allocated to the source invoice. The AP
    relation remains the document-level source of outstanding balance; these
    rows provide the immutable line-level evidence for audit and GL routing.
    """
    note, source = _load_credit_note_and_source(credit_note_id)
    if note is None or source is None:
        return []
    source_by_code = _index_items_by_code(_invoice_items(source.id))
    physical_return = note.credit_note_type == "physical_return"
    return_items_by_code = _physical_return_items_by_code(note)
    allocations: list[PurchaseCreditNoteAllocation] = []
    for note_item in _invoice_items(note.id):
        existing = _existing_credit_note_allocation(note_item)
        if existing is not None:
            allocations.append(existing)
            continue
        source_item = _single_source_item(note_item, source_by_code, source.id, note.document_type)
        amount = _line_amount(note_item)
        _validate_credit_note_line_capacity(source_item, amount)
        return_item = None
        if physical_return:
            return_item = _resolve_physical_return_item(note_item, return_items_by_code)
            _validate_physical_return_binding(note_item, source_item, return_item, amount)
        row = _build_credit_note_allocation(note, note_item, source_item, return_item, amount, physical_return)
        allocations.append(row)
    _persist_allocation_rows(allocations)
    return allocations


def cancel_purchase_settlement_allocations(*, receipt_id: str | None = None, invoice_id: str | None = None) -> None:
    """Cancel derived allocation rows when an upstream document is cancelled."""
    if not receipt_id and not invoice_id:
        return
    receipt_item_ids = []
    invoice_item_ids = []
    if receipt_id:
        receipt_item_ids = [item.id for item in _receipt_items(receipt_id)]
    if invoice_id:
        invoice_item_ids = [item.id for item in _invoice_items(invoice_id)]
    query = select(PurchaseInvoiceReceiptAllocation).where(PurchaseInvoiceReceiptAllocation.status == "active")
    if receipt_item_ids:
        query = query.where(PurchaseInvoiceReceiptAllocation.receipt_item_id.in_(receipt_item_ids))
    if invoice_item_ids:
        query = query.where(PurchaseInvoiceReceiptAllocation.invoice_item_id.in_(invoice_item_ids))
    allocations = database.session.execute(query).scalars().all()
    return_allocations: Sequence[PurchaseReceiptReturnAllocation] = []
    if receipt_item_ids:
        return_query = select(PurchaseReceiptReturnAllocation).where(
            PurchaseReceiptReturnAllocation.return_receipt_item_id.in_(receipt_item_ids),
            PurchaseReceiptReturnAllocation.status == "active",
        )
        return_allocations = database.session.execute(return_query).scalars().all()
    credit_note_query = select(PurchaseCreditNoteAllocation).where(PurchaseCreditNoteAllocation.status == "active")
    credit_note_filters = []
    if invoice_item_ids:
        credit_note_filters.extend(
            [
                PurchaseCreditNoteAllocation.credit_note_item_id.in_(invoice_item_ids),
                PurchaseCreditNoteAllocation.invoice_item_id.in_(invoice_item_ids),
            ]
        )
    if receipt_item_ids:
        credit_note_filters.append(PurchaseCreditNoteAllocation.return_receipt_item_id.in_(receipt_item_ids))
    credit_note_allocations: Sequence[PurchaseCreditNoteAllocation] = []
    if credit_note_filters:
        credit_note_query = credit_note_query.where(or_(*credit_note_filters))
        credit_note_allocations = database.session.execute(credit_note_query).scalars().all()
    from cacao_accounting.internal_control_service import flow_evidence_transition

    with flow_evidence_transition(*allocations, *return_allocations, *credit_note_allocations):
        for row in allocations:
            row.status = "cancelled"
        for row in return_allocations:
            row.status = "cancelled"
        for row in credit_note_allocations:
            row.status = "cancelled"
        database.session.flush()


def cancel_purchase_credit_note_allocations(credit_note_id: str) -> None:
    """Cancel only line allocations owned by the cancelled credit note."""
    note_item_ids = [item.id for item in _invoice_items(credit_note_id)]
    if not note_item_ids:
        return
    allocations = (
        database.session.execute(
            select(PurchaseCreditNoteAllocation).where(
                PurchaseCreditNoteAllocation.credit_note_item_id.in_(note_item_ids),
                PurchaseCreditNoteAllocation.status == "active",
            )
        )
        .scalars()
        .all()
    )
    if not allocations:
        return
    from cacao_accounting.internal_control_service import flow_evidence_transition

    with flow_evidence_transition(*allocations):
        for allocation in allocations:
            allocation.status = "cancelled"
        database.session.flush()


def _matched_qty_for_order_item(order_item_id: str) -> Decimal:
    matched = database.session.execute(
        select(func.coalesce(func.sum(PurchaseReconciliationItem.matched_qty), 0))
        .filter_by(purchase_order_item_id=order_item_id)
        .where(PurchaseReconciliationItem.status != "cancelled")
    ).scalar_one()
    return _decimal_value(matched)


def _receipt_items(receipt_id: str) -> list[PurchaseReceiptItem]:
    return list(
        database.session.execute(select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt_id, is_superseded=False))
        .scalars()
        .all()
    )


def _lock_receipt_items(receipt_id: str) -> list[PurchaseReceiptItem]:
    """Carga y bloquea líneas de recepción durante un matching."""
    return list(
        database.session.execute(
            select(PurchaseReceiptItem)
            .where(PurchaseReceiptItem.purchase_receipt_id == receipt_id, PurchaseReceiptItem.is_superseded.is_(False))
            .with_for_update()
        )
        .scalars()
        .all()
    )


def _lock_invoice_items(invoice_id: str) -> list[PurchaseInvoiceItem]:
    """Carga y bloquea líneas de factura durante la asignación (#1689)."""
    return list(
        database.session.execute(
            select(PurchaseInvoiceItem)
            .where(PurchaseInvoiceItem.purchase_invoice_id == invoice_id, PurchaseInvoiceItem.is_superseded.is_(False))
            .with_for_update()
        )
        .scalars()
        .all()
    )


def _invoice_items(invoice_id: str) -> list[PurchaseInvoiceItem]:
    return list(
        database.session.execute(select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id, is_superseded=False))
        .scalars()
        .all()
    )


def _normalized_line_uom(line: Any) -> str | None:
    """Return the item base UOM after validating a commercial-UOM conversion."""
    item_code = str(getattr(line, "item_code", ""))
    uom = getattr(line, "uom", None)
    item = (
        database.session.get(Item, item_code)
        or database.session.execute(select(Item).filter_by(code=item_code)).scalar_one_or_none()
    )
    base_uom = getattr(item, "default_uom", None) if item else None
    if not base_uom:
        return uom
    if not uom:
        return base_uom
    if uom == base_uom:
        return base_uom
    conversion = database.session.execute(
        select(ItemUOMConversion.id).where(
            ItemUOMConversion.item_code == item_code,
            (
                ((ItemUOMConversion.from_uom == uom) & (ItemUOMConversion.to_uom == base_uom))
                | ((ItemUOMConversion.from_uom == base_uom) & (ItemUOMConversion.to_uom == uom))
            ),
        )
    ).scalar_one_or_none()
    if conversion is None:
        raise PurchaseReconciliationError(
            _("No existe conversión de UOM para el artículo %(item_code)s: %(uom)s -> %(base_uom)s.")
            % {"item_code": item_code, "uom": uom, "base_uom": base_uom}
        )
    return base_uom


def _line_key(line: Any) -> tuple[str, str | None, str | None]:
    """Build a matching key in the item's normalized base UOM."""
    return (
        str(getattr(line, "item_code", "")),
        _normalized_line_uom(line),
        getattr(line, "warehouse", None),
    )


def _compatible_group(groups: dict, line: Any) -> Any | None:
    """Find an exact warehouse group or a unique warehouse-agnostic match."""
    exact = groups.get(_line_key(line))
    if exact is not None:
        return exact
    item_code = str(getattr(line, "item_code", ""))
    uom = _normalized_line_uom(line)
    candidates = [group for key, group in groups.items() if key[:2] == (item_code, uom)]
    if len(candidates) == 1:
        candidate = candidates[0]
        line_warehouse = getattr(line, "warehouse", None)
        group_warehouse = candidate.key[2]
        if line_warehouse is None or group_warehouse is None:
            return candidate
    return None


def _aggregate_lines_by_item_and_uom(
    lines: list[Any],
) -> dict[tuple[str, str | None, str | None], _AggregatedLines]:
    aggregates: dict[tuple[str, str | None, str | None], _AggregatedLines] = {}
    for line in lines:
        key = _line_key(line)
        aggregate = aggregates.setdefault(key, _AggregatedLines(key=key))
        aggregate.lines.append(line)
        aggregate.qty += _line_qty(line)
        aggregate.amount += _line_amount(line)
    return aggregates


def _apply_config_snapshot(reconciliation: PurchaseReconciliation, config: MatchingConfig) -> None:
    reconciliation.price_tolerance_type = config.price_tolerance_type
    reconciliation.price_tolerance_value = config.price_tolerance_value
    reconciliation.qty_tolerance_type = config.qty_tolerance_type
    reconciliation.qty_tolerance_value = config.qty_tolerance_value


def _available_line_slices(
    lines: list[Any],
    invoice_qty: Decimal,
    *,
    order_mode: bool,
    consumed: dict[str, Decimal] | None = None,
) -> list[tuple[Any, Decimal]]:
    """Split an invoice quantity across every compatible source line with balance.

    Group-level matching may legitimately span several receipt or purchase
    order lines.  Persisting only the first line would make reconciliation
    detail disagree with its aggregate header.  ``consumed`` tracks slices
    already reserved in this transaction, because the new detail rows are not
    flushed yet.
    """
    remaining_qty = invoice_qty
    slices: list[tuple[Any, Decimal]] = []
    consumed = consumed if consumed is not None else {}
    for line in lines:
        line_qty = _line_qty(line)
        matched_qty = _matched_qty_for_order_item(line.id) if order_mode else _matched_qty_for_receipt_item(line.id)
        matched_qty += consumed.get(str(line.id), Decimal("0"))
        available_qty = max(Decimal("0"), line_qty - matched_qty)
        allocated_qty = min(remaining_qty, available_qty)
        if allocated_qty > 0:
            slices.append((line, allocated_qty))
            consumed[str(line.id)] = consumed.get(str(line.id), Decimal("0")) + allocated_qty
            remaining_qty -= allocated_qty
        if remaining_qty <= 0:
            break
    return slices


def _within_tolerance(difference: Decimal, reference: Decimal, tolerance_type: str, tolerance_value: Decimal) -> bool:
    """Evalua si una diferencia esta dentro de la tolerancia configurada.

    Nota: con tolerancia porcentual y referencia == 0, solo se acepta
    diferencia == 0 (no se puede calcular porcentaje sobre base cero).
    """
    if tolerance_value <= 0:
        return difference == 0
    match tolerance_type:
        case ToleranceType.PERCENTAGE:
            if reference == 0:
                # No se puede calcular % sobre base cero: solo acepta diferencia exacta
                return difference == 0
            return abs(difference / reference * 100) <= tolerance_value
        case _:
            return abs(difference) <= tolerance_value


# ---------------------------------------------------------------------------
# Servicio de configuracion de matching
# ---------------------------------------------------------------------------


def get_matching_config(company: str) -> MatchingConfig:
    """Devuelve la configuracion de matching para la compania dada.

    Si no existe configuracion, retorna los valores por defecto (modo estricto).
    """
    config = database.session.execute(select(PurchaseMatchingConfig).filter_by(company=company)).scalar_one_or_none()

    if config is None:
        return MatchingConfig(
            matching_type=MatchingType.THREE_WAY,
            price_tolerance_type=ToleranceType.PERCENTAGE,
            price_tolerance_value=Decimal("0"),
            qty_tolerance_type=ToleranceType.PERCENTAGE,
            qty_tolerance_value=Decimal("0"),
            require_purchase_order=True,
            bridge_account_required=True,
            auto_reconcile=True,
            allow_price_difference=False,
        )

    return MatchingConfig(
        matching_type=str(config.matching_type),
        price_tolerance_type=str(config.price_tolerance_type),
        price_tolerance_value=_decimal_value(config.price_tolerance_value),
        qty_tolerance_type=str(config.qty_tolerance_type),
        qty_tolerance_value=_decimal_value(config.qty_tolerance_value),
        require_purchase_order=bool(config.require_purchase_order),
        bridge_account_required=bool(config.bridge_account_required),
        auto_reconcile=bool(config.auto_reconcile),
        allow_price_difference=bool(config.allow_price_difference),
    )


def seed_matching_config_for_company(company: str) -> PurchaseMatchingConfig:
    """Crea la configuracion de matching en modo estricto para una compania nueva.

    El usuario puede relajar las tolerancias desde la pantalla de configuracion.
    """
    existing = database.session.execute(select(PurchaseMatchingConfig).filter_by(company=company)).scalar_one_or_none()
    if existing is not None:
        return existing

    config = PurchaseMatchingConfig(
        company=company,
        matching_type=MatchingType.THREE_WAY,
        price_tolerance_type=ToleranceType.PERCENTAGE,
        price_tolerance_value=Decimal("0"),
        qty_tolerance_type=ToleranceType.PERCENTAGE,
        qty_tolerance_value=Decimal("0"),
        require_purchase_order=True,
        bridge_account_required=True,
        auto_reconcile=True,
        allow_price_difference=False,
    )
    database.session.add(config)
    return config


# ---------------------------------------------------------------------------
# Motor de eventos economicos
# ---------------------------------------------------------------------------

_DOCUMENT_LEVEL_EVENTS = frozenset({EventType.GOODS_RECEIVED, EventType.INVOICE_RECEIVED})


def emit_economic_event(
    event_type: str,
    company: str,
    document_type: str,
    document_id: str,
    payload: dict[str, Any] | None = None,
) -> PurchaseEconomicEvent:
    """Emit an immutable economic event to the event log.

    Para eventos documentales (GOODS_RECEIVED, INVOICE_RECEIVED) se aplica
    idempotencia mediante una clave estable por documento y ciclo de posting.
    """
    idempotency_key = None
    if event_type in _DOCUMENT_LEVEL_EVENTS:
        idempotency_key = f"{event_type}:{document_type}:{document_id}:posting"
        database.session.flush()
        existing = (
            database.session.execute(
                select(PurchaseEconomicEvent).where(
                    or_(
                        PurchaseEconomicEvent.idempotency_key == idempotency_key,
                        (
                            PurchaseEconomicEvent.idempotency_key.is_(None)
                            & (PurchaseEconomicEvent.event_type == event_type)
                            & (PurchaseEconomicEvent.document_type == document_type)
                            & (PurchaseEconomicEvent.document_id == document_id)
                        ),
                    )
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            return existing
    event = PurchaseEconomicEvent(
        event_type=event_type,
        company=company,
        document_type=document_type,
        document_id=document_id,
        payload=json.dumps(payload or {}),
        idempotency_key=idempotency_key,
        processing_status="pending",
    )
    database.session.add(event)
    return event


def mark_event_processed(event: PurchaseEconomicEvent) -> None:
    """Compatibilidad legacy: los eventos economicos no se mutan desde el motor de matching."""
    del event


# ---------------------------------------------------------------------------
# Motor de matching principal
# ---------------------------------------------------------------------------


def _evaluate_matching_result(
    total_invoiced_qty: Decimal,
    total_reference_qty: Decimal,
    total_price_difference: Decimal,
    total_amount_difference: Decimal,
    total_reference_amount: Decimal,
    config: MatchingConfig,
    price_tolerance_failed: bool = False,
) -> MatchingResult:
    """Evalua el resultado del matching segun la configuracion de tolerancias."""
    qty_difference = total_invoiced_qty - total_reference_qty
    qty_ok = _within_tolerance(
        qty_difference,
        total_reference_qty,
        config.qty_tolerance_type,
        config.qty_tolerance_value,
    )
    price_ok = _within_tolerance(
        total_price_difference,
        total_reference_amount,
        config.price_tolerance_type,
        config.price_tolerance_value,
    )
    amount_ok = _within_tolerance(
        total_amount_difference,
        total_reference_amount,
        config.price_tolerance_type,
        config.price_tolerance_value,
    )

    # Facturar menos es válido sólo cuando también se factura menos cantidad.
    # A igualdad de cantidad, un importe menor es una subdeclaración y debe
    # respetar la tolerancia configurada.
    if total_amount_difference <= 0 and total_invoiced_qty < total_reference_qty:
        amount_ok = True

    if qty_difference > 0 and not qty_ok:
        return MatchingResult.MATCH_FAILED
    if config.allow_price_difference:
        # La configuración permite cerrar el matching aunque la tarifa no
        # coincida; la cantidad sigue siendo una restricción independiente.
        price_tolerance_failed = False
        price_ok = True
        amount_ok = True
    if price_tolerance_failed or not price_ok or not amount_ok:
        return MatchingResult.MATCH_FAILED
    if qty_difference != 0:
        return MatchingResult.MATCH_PARTIAL
    if qty_ok and price_ok and amount_ok:
        return MatchingResult.MATCH_OK
    return MatchingResult.MATCH_FAILED


def _derive_reconciliation_status(
    matching_result: MatchingResult,
    total_invoiced_qty: Decimal,
    total_reference_qty: Decimal,
) -> str:
    """Deriva el estado de conciliacion desde el resultado del matching."""
    match matching_result:
        case MatchingResult.MATCH_FAILED:
            return "disputed"
        case MatchingResult.MATCH_PARTIAL:
            return "partial"
        case _ if total_invoiced_qty < total_reference_qty:
            return "partial"
        case _:
            return "reconciled"


def _find_reconciliation_by_idempotency_key(idempotency_key: str) -> PurchaseReconciliation | None:
    """Devuelve una conciliacion activa registrada bajo una idempotency key.

    Permite que peticiones de retry, network retry o job replay retornen el
    resultado anterior sin crear un posting duplicado.
    """
    # La clave es única incluso para conciliaciones canceladas. Incluir la
    # fila cancelada permite responder un conflicto de negocio en lugar de
    # dejar que la restricción única produzca un IntegrityError sin traducir.
    return database.session.execute(
        select(PurchaseReconciliation).filter_by(idempotency_key=idempotency_key)
    ).scalar_one_or_none()


def _result_from_existing_reconciliation(reconciliation: PurchaseReconciliation) -> PurchaseReconciliationResult:
    """Reconstruye el resultado de una conciliacion previamente registrada.

    Suma los totales derivados de los items de conciliacion para devolver un
    ``PurchaseReconciliationResult`` consistente con la conciliacion original.
    """
    items = (
        database.session.execute(
            select(PurchaseReconciliationItem).filter_by(
                purchase_reconciliation_id=reconciliation.id,
            )
        )
        .scalars()
        .all()
    )
    total_qty = sum((_decimal_value(item.matched_qty) for item in items), Decimal("0"))
    total_amount = _decimal_value(reconciliation.matched_amount)
    total_price_difference = sum((_decimal_value(item.price_difference) for item in items), Decimal("0"))
    return PurchaseReconciliationResult(
        reconciliation_id=reconciliation.id,
        matched_qty=total_qty,
        matched_amount=total_amount,
        price_difference=total_price_difference,
        status=str(reconciliation.status),
        matching_result=_matching_result_from_status(reconciliation.status, total_qty),
    )


def _matching_result_from_status(status: str, total_qty: Decimal) -> str:
    """Deriva el matching_result desde el status almacenado en la conciliacion."""
    if status == "reconciled":
        return MatchingResult.MATCH_OK.value
    if status == "partial":
        return MatchingResult.MATCH_PARTIAL.value
    if status == "disputed":
        return MatchingResult.MATCH_FAILED.value
    return MatchingResult.MATCH_PARTIAL.value if total_qty > 0 else MatchingResult.MATCH_FAILED.value


def reconcile_purchase_invoice(
    purchase_invoice_id: str,
    idempotency_key: str | None = None,
) -> PurchaseReconciliationResult:
    """Concilia una factura de compra segun la configuracion de matching de la compania.

    - **3-way**: OC → Recepcion → Factura (requiere `purchase_receipt_id` en la factura).
    - **2-way**: OC → Factura (requiere `purchase_order_id` en la factura; valida cantidades contra la OC).

    En ambos casos respeta las tolerancias configuradas y emite eventos economicos.

    Si se proporciona ``idempotency_key``, la funcion primero busca una conciliacion
    activa registrada bajo esa clave y retorna su resultado (replay/idempotencia).
    Esto protege contra network retry, job replay y POST duplicado: el cliente puede
    reenviar la misma peticion con la misma clave y obtener el mismo resultado
    sin crear un posting duplicado.
    """
    # Lock the economic document before resolving the replay. En PostgreSQL el
    # segundo retry espera el lock y luego observa la conciliación ya creada,
    # devolviendo el mismo resultado en vez de un conflicto (#1076).
    invoice = database.session.get(PurchaseInvoice, purchase_invoice_id, with_for_update=True)
    if not invoice:
        raise PurchaseReconciliationError(_("La factura de compra no existe."))

    if idempotency_key is not None:
        existing = _find_reconciliation_by_idempotency_key(idempotency_key)
        if existing is not None:
            if existing.status == "cancelled":
                raise PurchaseReconciliationError(_("La clave de idempotencia pertenece a una conciliación cancelada."))
            if str(existing.purchase_invoice_id or "") != str(purchase_invoice_id):
                raise PurchaseReconciliationError(_("La clave de idempotencia ya pertenece a otra factura de compra."))
            return _result_from_existing_reconciliation(existing)

    duplicate = database.session.execute(
        select(PurchaseReconciliation.id)
        .filter_by(purchase_invoice_id=purchase_invoice_id)
        .where(PurchaseReconciliation.status != "cancelled")
        .limit(1)
    ).scalar_one_or_none()
    if duplicate:
        raise PurchaseReconciliationError(_("La factura de compra ya tiene una conciliación activa."))

    config = get_matching_config(str(invoice.company))

    if config.matching_type == MatchingType.TWO_WAY:
        result = _reconcile_two_way(invoice, config, idempotency_key=idempotency_key)
    else:
        result = _reconcile_three_way(invoice, config, idempotency_key=idempotency_key)
    database.session.flush()

    return result


# ---------------------------------------------------------------------------
# Implementaciones internas de matching
# ---------------------------------------------------------------------------


def _calculate_three_way_totals(
    receipt_groups: dict[Any, _AggregatedLines],
    invoice_groups: dict[Any, _AggregatedLines],
    config: MatchingConfig,
) -> _MatchingTotals:
    """Calculate quantity, amount and tolerance totals for a 3-way match."""
    totals = _MatchingTotals(
        total_qty=Decimal("0"),
        total_amount=Decimal("0"),
        total_price_difference=Decimal("0"),
        total_amount_difference=Decimal("0"),
        total_invoiced_qty=Decimal("0"),
        total_reference_qty=Decimal("0"),
        price_tolerance_failed=False,
    )
    for invoice_group in invoice_groups.values():
        receipt_group = _compatible_group(receipt_groups, invoice_group.lines[0])
        if receipt_group is None:
            raise PurchaseReconciliationError(RECEIPT_LINE_NOT_FOUND_ERROR)
        if invoice_group.qty <= 0:
            raise PurchaseReconciliationError(_("La cantidad facturada debe ser positiva."))
        pending_qty, _pending_amount, pending_rate = _pending_line_rate(receipt_group.lines, order_mode=False)
        reference_qty = min(invoice_group.qty, pending_qty)
        reference_amount = reference_qty * pending_rate
        matched_amount = quantize_scale(min(invoice_group.qty, reference_qty) * pending_rate, 8)
        price_difference = invoice_group.rate - pending_rate
        amount_difference = invoice_group.amount - reference_amount
        line_price_difference = quantize_scale(price_difference * min(invoice_group.qty, reference_qty), 8)
        tolerance_failed = reference_qty > 0 and not _within_tolerance(
            line_price_difference,
            reference_amount,
            config.price_tolerance_type,
            config.price_tolerance_value,
        )
        totals = _MatchingTotals(
            total_qty=totals.total_qty + min(invoice_group.qty, reference_qty),
            total_amount=totals.total_amount + matched_amount,
            total_price_difference=totals.total_price_difference + line_price_difference,
            total_amount_difference=totals.total_amount_difference + amount_difference,
            total_invoiced_qty=totals.total_invoiced_qty + invoice_group.qty,
            total_reference_qty=totals.total_reference_qty + reference_qty,
            price_tolerance_failed=totals.price_tolerance_failed or tolerance_failed,
        )
    return totals


def _persist_three_way_items(
    reconciliation: PurchaseReconciliation,
    invoice_items: list[PurchaseInvoiceItem],
    receipt_groups: dict[Any, _AggregatedLines],
) -> None:
    """Persist source-line allocations after a successful or partial 3-way match."""
    currency = database.session.get(PurchaseInvoice, invoice_items[0].purchase_invoice_id).transaction_currency
    items: list[PurchaseReconciliationItem] = []
    consumed: dict[str, Decimal] = {}
    for invoice_item in invoice_items:
        receipt_group = _compatible_group(receipt_groups, invoice_item)
        if receipt_group is None:
            raise PurchaseReconciliationError(RECEIPT_LINE_NOT_FOUND_ERROR)
        slices = _available_line_slices(receipt_group.lines, _line_qty(invoice_item), order_mode=False, consumed=consumed)
        if not slices:
            raise PurchaseReconciliationError(_("No queda cantidad pendiente en la recepción para la factura."))
        for receipt_item, matched_qty in slices:
            item = _three_way_reconciliation_item(
                reconciliation.id,
                receipt_item,
                invoice_item,
                matched_qty=matched_qty,
                currency=currency,
            )
            item.status = str(reconciliation.status)
            items.append(item)
    _align_detail_total(items, _decimal_value(reconciliation.matched_amount))
    database.session.add_all(items)


def _reconcile_three_way(
    invoice: PurchaseInvoice,
    config: MatchingConfig,
    *,
    idempotency_key: str | None = None,
) -> PurchaseReconciliationResult:
    """Match purchase receipts vs invoice validating received quantities."""
    receipts = _load_purchase_receipts_for_invoice(invoice)
    invoice_po_id = getattr(invoice, "purchase_order_id", None)
    receipt_po_ids = {str(receipt.purchase_order_id) for receipt in receipts if receipt.purchase_order_id}
    if config.require_purchase_order and not (invoice_po_id or receipt_po_ids):
        raise PurchaseReconciliationError(
            _("La configuración de la compañía requiere una orden de compra para la conciliación.")
        )
    if len(receipts) == 1 and invoice_po_id and receipt_po_ids and invoice_po_id not in receipt_po_ids:
        raise PurchaseReconciliationError(_("La factura y la recepción deben pertenecer a la misma orden de compra."))
    receipt_items: list[PurchaseReceiptItem] = []
    for receipt in receipts:
        receipt_items.extend(_lock_receipt_items(receipt.id))
    invoice_items = _invoice_items(invoice.id)
    if not receipt_items or not invoice_items:
        raise PurchaseReconciliationError(_("La conciliación 3-way requiere lineas de recepción y factura."))
    receipt_groups = _aggregate_lines_by_item_and_uom(receipt_items)
    invoice_groups = _aggregate_lines_by_item_and_uom(invoice_items)
    header_receipt_id = receipts[0].id if len(receipts) == 1 else None
    header_order_id = invoice_po_id or (next(iter(receipt_po_ids)) if len(receipt_po_ids) == 1 else None)

    reconciliation = PurchaseReconciliation(
        id=obtiene_texto_unico(),
        idempotency_key=idempotency_key,
        company=invoice.company,
        purchase_order_id=header_order_id,
        purchase_receipt_id=header_receipt_id,
        purchase_invoice_id=invoice.id,
        matching_type=MatchingType.THREE_WAY,
        matched_amount=Decimal("0"),
        matched_date=invoice.posting_date,
        status="pending_invoice",
    )
    _apply_config_snapshot(reconciliation, config)
    totals = _calculate_three_way_totals(receipt_groups, invoice_groups, config)
    result = _finalize_reconciliation(
        reconciliation,
        invoice,
        config,
        totals.total_qty,
        totals.total_amount,
        totals.total_price_difference,
        totals.total_amount_difference,
        totals.total_invoiced_qty,
        totals.total_reference_qty,
        receipt_id=header_receipt_id,
        price_tolerance_failed=totals.price_tolerance_failed,
    )
    # Inserta el encabezado con sus cifras finales, evitando un autoflush
    # durante la resolución de precisión monetaria y cualquier reescritura.
    database.session.add(reconciliation)
    if result.matching_result != MatchingResult.MATCH_FAILED.value:
        _persist_three_way_items(reconciliation, invoice_items, receipt_groups)
    return result


@dataclass
class _TwoWayTotals:
    """Accumulated 2-way matching figures."""

    total_qty: Decimal
    total_amount: Decimal
    total_price_difference: Decimal
    total_amount_difference: Decimal
    total_invoiced_qty: Decimal
    total_ordered_qty: Decimal
    price_tolerance_failed: bool


def _require_compatible_group(order_groups: dict[Any, Any], invoice_line: Any, key: Any) -> Any:
    """Return the compatible order group or raise a controlled error."""
    order_group = _compatible_group(order_groups, invoice_line)
    if order_group is None:
        item_code, _uom, _warehouse = key
        raise PurchaseReconciliationError(
            _("No existe línea de OC compatible para el ítem %(item_code)s.") % {"item_code": item_code}
        )
    return order_group


def _two_way_totals(invoice_groups: dict[Any, Any], order_groups: dict[Any, Any], config: MatchingConfig) -> _TwoWayTotals:
    """Accumulate the 2-way matched, variance and tolerance figures."""
    totals = _TwoWayTotals(
        total_qty=Decimal("0"),
        total_amount=Decimal("0"),
        total_price_difference=Decimal("0"),
        total_amount_difference=Decimal("0"),
        total_invoiced_qty=Decimal("0"),
        total_ordered_qty=Decimal("0"),
        price_tolerance_failed=False,
    )
    for key, invoice_group in invoice_groups.items():
        order_group = _require_compatible_group(order_groups, invoice_group.lines[0], key)
        if invoice_group.qty <= 0:
            raise PurchaseReconciliationError(_("La cantidad facturada debe ser positiva."))
        pending_qty, _pending_amount, pending_rate = _pending_line_rate(order_group.lines, order_mode=True)
        reference_qty = min(invoice_group.qty, pending_qty)
        reference_amount = reference_qty * pending_rate
        matched_amount = quantize_scale(min(invoice_group.qty, reference_qty) * pending_rate, 8)
        line_price_difference = quantize_scale((invoice_group.rate - pending_rate) * min(invoice_group.qty, reference_qty), 8)
        if reference_qty > 0 and not _within_tolerance(
            line_price_difference,
            reference_amount,
            config.price_tolerance_type,
            config.price_tolerance_value,
        ):
            totals.price_tolerance_failed = True

        totals.total_qty += min(invoice_group.qty, reference_qty)
        totals.total_amount += matched_amount
        totals.total_price_difference += line_price_difference
        totals.total_amount_difference += invoice_group.amount - reference_amount
        totals.total_invoiced_qty += invoice_group.qty
        totals.total_ordered_qty += reference_qty
    return totals


def _persist_two_way_items(
    reconciliation: PurchaseReconciliation,
    invoice_items: list[PurchaseInvoiceItem],
    order_groups: dict[Any, Any],
) -> None:
    """Persist matched slices between invoice lines and order lines."""
    currency = database.session.get(PurchaseInvoice, invoice_items[0].purchase_invoice_id).transaction_currency
    items: list[PurchaseReconciliationItem] = []
    consumed: dict[str, Decimal] = {}
    for invoice_item in invoice_items:
        order_group = _compatible_group(order_groups, invoice_item)
        if order_group is None:
            raise PurchaseReconciliationError(_("No existe linea de OC compatible para la linea de factura."))
        slices = _available_line_slices(order_group.lines, _line_qty(invoice_item), order_mode=True, consumed=consumed)
        if not slices:
            raise PurchaseReconciliationError(_("No queda cantidad pendiente en la orden de compra para la factura."))
        for order_item, matched_qty in slices:
            item = _two_way_reconciliation_item(
                reconciliation.id,
                order_item,
                invoice_item,
                matched_qty=matched_qty,
                currency=currency,
            )
            item.status = str(reconciliation.status)
            items.append(item)
    _align_detail_total(items, _decimal_value(reconciliation.matched_amount))
    database.session.add_all(items)


def _reconcile_two_way(
    invoice: PurchaseInvoice,
    config: MatchingConfig,
    *,
    idempotency_key: str | None = None,
) -> PurchaseReconciliationResult:
    """Match purchase order vs invoice without requiring a receipt."""
    purchase_order_id, _order = _load_purchase_order_for_invoice(invoice)
    order_items = _lock_purchase_order_items(purchase_order_id)
    invoice_items = _invoice_items(invoice.id)
    if not order_items or not invoice_items:
        raise PurchaseReconciliationError(_("La conciliación 2-way requiere lineas de OC y factura."))
    order_groups = _aggregate_lines_by_item_and_uom(order_items)
    invoice_groups = _aggregate_lines_by_item_and_uom(invoice_items)

    reconciliation = PurchaseReconciliation(
        id=obtiene_texto_unico(),
        idempotency_key=idempotency_key,
        company=invoice.company,
        purchase_order_id=purchase_order_id,
        purchase_receipt_id=None,
        purchase_invoice_id=invoice.id,
        matching_type=MatchingType.TWO_WAY,
        matched_amount=Decimal("0"),
        matched_date=invoice.posting_date,
        status="pending_invoice",
    )
    _apply_config_snapshot(reconciliation, config)
    totals = _two_way_totals(invoice_groups, order_groups, config)
    result = _finalize_reconciliation(
        reconciliation,
        invoice,
        config,
        totals.total_qty,
        totals.total_amount,
        totals.total_price_difference,
        totals.total_amount_difference,
        totals.total_invoiced_qty,
        totals.total_ordered_qty,
        receipt_id=None,
        price_tolerance_failed=totals.price_tolerance_failed,
    )
    # Inserta el encabezado con sus cifras finales, evitando autoflush parcial.
    database.session.add(reconciliation)
    if result.matching_result != MatchingResult.MATCH_FAILED.value:
        _persist_two_way_items(reconciliation, invoice_items, order_groups)
    return result


def _load_purchase_order_for_invoice(invoice: PurchaseInvoice) -> tuple[str, Any]:
    """Carga y valida la orden de compra asociada a una factura 2-way."""
    from cacao_accounting.database import PurchaseOrder

    purchase_order_id = getattr(invoice, "purchase_order_id", None)
    if not purchase_order_id:
        raise PurchaseReconciliationError(_("Matching 2-way requiere que la factura referencie una orden de compra."))
    order = database.session.get(PurchaseOrder, purchase_order_id)
    if not order:
        raise PurchaseReconciliationError(_("La orden de compra referenciada no existe."))
    if getattr(order, "company", None) != invoice.company:
        raise PurchaseReconciliationError(_("La factura y la orden de compra deben pertenecer a la misma compañía."))
    if getattr(order, "supplier_id", None) != getattr(invoice, "supplier_id", None):
        raise PurchaseReconciliationError(_("La factura y la orden de compra deben pertenecer al mismo proveedor."))
    if getattr(order, "docstatus", 0) != 1:
        raise PurchaseReconciliationError(_("La orden de compra debe estar aprobada para el matching 2-way."))
    if getattr(order, "transaction_currency", None) != getattr(invoice, "transaction_currency", None):
        raise PurchaseReconciliationError(_("La factura y la orden de compra deben estar en la misma moneda."))
    return purchase_order_id, order


def _load_purchase_receipts_for_invoice(invoice: PurchaseInvoice) -> list[PurchaseReceipt]:
    """Carga y valida las recepciones asociadas a una factura 3-way."""
    receipt_ids = {
        str(source_id)
        for source_id in database.session.execute(
            select(DocumentRelation.source_id).where(
                DocumentRelation.source_type == "purchase_receipt",
                DocumentRelation.target_type == "purchase_invoice",
                DocumentRelation.target_id == invoice.id,
                DocumentRelation.status == "active",
            )
        ).scalars()
        if source_id
    }
    if getattr(invoice, "purchase_receipt_id", None):
        receipt_ids.add(str(invoice.purchase_receipt_id))
    if not receipt_ids:
        raise PurchaseReconciliationError(_("Matching 3-way requiere que la factura referencie una recepción de compra."))
    receipts: list[PurchaseReceipt] = []
    for purchase_receipt_id in sorted(receipt_ids):
        receipt = database.session.get(PurchaseReceipt, purchase_receipt_id)
        if not receipt:
            raise PurchaseReconciliationError(_("La recepción de compra referenciada no existe."))
        if receipt.company != invoice.company:
            raise PurchaseReconciliationError(_("La factura y la recepción deben pertenecer a la misma compañía."))
        if getattr(receipt, "supplier_id", None) != getattr(invoice, "supplier_id", None):
            raise PurchaseReconciliationError(_("La factura y la recepción deben pertenecer al mismo proveedor."))
        if getattr(receipt, "docstatus", 0) != 1:
            raise PurchaseReconciliationError(_("La recepción de compra debe estar aprobada."))
        if getattr(receipt, "transaction_currency", None) != getattr(invoice, "transaction_currency", None):
            raise PurchaseReconciliationError(_("La factura y la recepción deben estar en la misma moneda."))
        receipts.append(receipt)
    return receipts


def _purchase_receipt_items(purchase_receipt_id: str) -> list[Any]:
    """Obtiene las lineas de la recepcion para matching 3-way."""
    return _receipt_items(purchase_receipt_id)


def _purchase_order_items(purchase_order_id: str) -> list[Any]:
    """Obtiene las lineas de la orden de compra para matching 2-way."""
    from cacao_accounting.database import PurchaseOrderItem

    return list(
        database.session.execute(select(PurchaseOrderItem).filter_by(purchase_order_id=purchase_order_id)).scalars().all()
    )


def _lock_purchase_order_items(purchase_order_id: str) -> list[Any]:
    """Carga y bloquea líneas de orden durante un matching."""
    from cacao_accounting.database import PurchaseOrderItem

    return list(
        database.session.execute(
            select(PurchaseOrderItem).where(PurchaseOrderItem.purchase_order_id == purchase_order_id).with_for_update()
        )
        .scalars()
        .all()
    )


def _aligned_detail_amounts(amounts: list[Decimal], header: Decimal) -> list[Decimal]:
    """Reparte la diferencia sin invertir el signo de un detalle.

    Redondear cada detalle por separado puede sumar un centavo menos que la
    cabecera (3 x 3.33 frente a 10.00). La diferencia se distribuye desde el
    final de forma que ninguna fila cambia de signo.
    """
    if not amounts:
        return amounts
    difference = header - sum(amounts, Decimal("0"))
    if difference == 0:
        return amounts
    aligned = list(amounts)
    current_total = sum(aligned, Decimal("0"))
    sign = Decimal("1") if header > 0 or (header == 0 and current_total >= 0) else Decimal("-1")
    if difference * sign > 0:
        candidate = next(
            (index for index in range(len(aligned) - 1, -1, -1) if aligned[index] == 0 or aligned[index] * sign > 0),
            None,
        )
        if candidate is None:
            raise PurchaseReconciliationError(
                _("No se pudo distribuir el residuo de redondeo sin cambiar el signo de una línea.")
            )
        aligned[candidate] += difference
        return aligned

    remaining = -difference * sign
    for index in range(len(aligned) - 1, -1, -1):
        amount = aligned[index]
        if amount * sign <= 0:
            continue
        adjustment = min(abs(amount), remaining)
        aligned[index] -= sign * adjustment
        remaining -= adjustment
        if remaining == 0:
            break
    if remaining > 0:
        raise PurchaseReconciliationError(_("No se pudo distribuir el residuo de redondeo sin cambiar el signo de una línea."))
    return aligned


def _align_detail_total(items: list[PurchaseReconciliationItem], header: Decimal) -> None:
    """Alinea objetos nuevos antes del INSERT para conservar evidencia append-only."""
    if not items:
        if header != 0:
            raise PurchaseReconciliationError(_("La conciliación no produjo líneas de detalle."))
        return
    amounts = [_decimal_value(item.matched_amount) for item in items]
    for item, amount in zip(items, _aligned_detail_amounts(amounts, header)):
        item.matched_amount = amount


def _detail_amount(value: Decimal, currency: str | None) -> Decimal:
    """Cuantiza un importe de detalle a la precisión de su moneda.

    La escala 8 de la columna queda como respaldo cuando no se conoce la
    moneda; con moneda, el importe recomuesto no conserva residuos como
    9.99999999 para 10.00 / 3 por tres unidades.
    """
    if currency:
        return _quantize_allocation_amount(value, currency)
    return quantize_scale(value, 8)


def _two_way_reconciliation_item(
    reconciliation_id: str,
    order_item: Any,
    invoice_item: PurchaseInvoiceItem,
    *,
    matched_qty: Decimal | None = None,
    currency: str | None = None,
) -> PurchaseReconciliationItem:
    """Construye el detalle de conciliacion para una linea 2-way."""
    invoice_qty = _line_qty(invoice_item)
    ordered_qty = _line_qty(order_item)
    order_rate = _line_rate(order_item)
    invoice_rate = _line_rate(invoice_item)
    pending_qty = max(Decimal("0"), ordered_qty - _matched_qty_for_order_item(order_item.id))
    matched_qty = min(invoice_qty, pending_qty) if matched_qty is None else min(matched_qty, pending_qty)
    matched_amount = _detail_amount(matched_qty * order_rate, currency)
    invoiced_amount = _detail_amount(matched_qty * invoice_rate, currency)
    price_difference = invoice_rate - order_rate
    return PurchaseReconciliationItem(
        purchase_reconciliation_id=reconciliation_id,
        purchase_order_item_id=order_item.id,
        purchase_receipt_item_id=None,
        purchase_invoice_item_id=invoice_item.id,
        item_code=invoice_item.item_code,
        warehouse=None,
        uom=invoice_item.uom,
        received_qty=ordered_qty,  # "received" = ordered in 2-way context
        invoiced_qty=matched_qty,
        matched_qty=matched_qty,
        received_amount=_detail_amount(matched_qty * order_rate, currency),
        invoiced_amount=invoiced_amount,
        matched_amount=matched_amount,
        price_difference=quantize_scale(price_difference, 8),
        status="reconciled",
    )


def _three_way_reconciliation_item(
    reconciliation_id: str,
    receipt_item: PurchaseReceiptItem,
    invoice_item: PurchaseInvoiceItem,
    *,
    matched_qty: Decimal | None = None,
    currency: str | None = None,
) -> PurchaseReconciliationItem:
    """Construye el detalle de conciliacion para una linea 3-way."""
    invoice_qty = _line_qty(invoice_item)
    receipt_qty = _line_qty(receipt_item)
    receipt_rate = _line_rate(receipt_item)
    invoice_rate = _line_rate(invoice_item)
    pending_qty = max(Decimal("0"), receipt_qty - _matched_qty_for_receipt_item(receipt_item.id))
    matched_qty = min(invoice_qty, pending_qty) if matched_qty is None else min(matched_qty, pending_qty)
    matched_amount = _detail_amount(matched_qty * receipt_rate, currency)
    invoiced_amount = _detail_amount(matched_qty * invoice_rate, currency)
    price_difference = invoice_rate - receipt_rate
    return PurchaseReconciliationItem(
        purchase_reconciliation_id=reconciliation_id,
        purchase_order_item_id=None,
        purchase_receipt_item_id=receipt_item.id,
        purchase_invoice_item_id=invoice_item.id,
        item_code=invoice_item.item_code,
        warehouse=receipt_item.warehouse,
        uom=invoice_item.uom,
        received_qty=receipt_qty,
        invoiced_qty=matched_qty,
        matched_qty=matched_qty,
        received_amount=_detail_amount(matched_qty * receipt_rate, currency),
        invoiced_amount=invoiced_amount,
        matched_amount=matched_amount,
        price_difference=quantize_scale(price_difference, 8),
        status="reconciled",
    )


def _finalize_reconciliation(
    reconciliation: PurchaseReconciliation,
    invoice: PurchaseInvoice,
    config: MatchingConfig,
    total_qty: Decimal,
    total_amount: Decimal,
    total_price_difference: Decimal,
    total_amount_difference: Decimal,
    total_invoiced_qty: Decimal,
    total_reference_qty: Decimal,
    receipt_id: str | None,
    price_tolerance_failed: bool = False,
) -> PurchaseReconciliationResult:
    """Evalua el resultado del matching y emite el evento economico correspondiente."""
    matching_result = _evaluate_matching_result(
        total_invoiced_qty,
        total_reference_qty,
        total_price_difference,
        total_amount_difference,
        total_amount,
        config,
        price_tolerance_failed=price_tolerance_failed,
    )

    reconciliation.status = _derive_reconciliation_status(matching_result, total_invoiced_qty, total_reference_qty)
    event_type = EventType.MATCH_FAILED if matching_result == MatchingResult.MATCH_FAILED else EventType.MATCH_COMPLETED
    matched_amount = (
        Decimal("0")
        if matching_result == MatchingResult.MATCH_FAILED
        else _detail_amount(total_amount, getattr(invoice, "transaction_currency", None))
    )
    reconciliation.matched_amount = matched_amount
    # Sin conciliacion aceptada no se persisten asignaciones a lineas fuente:
    # publicar la cantidad teorica haria que el encabezado no reconciliara con
    # el detalle almacenado (ni con el replay de idempotencia).
    matched_qty = total_qty if matching_result != MatchingResult.MATCH_FAILED else Decimal("0")

    emit_economic_event(
        event_type=event_type,
        company=str(invoice.company),
        document_type="purchase_reconciliation",
        document_id=reconciliation.id,
        payload={
            "purchase_invoice_id": invoice.id,
            "purchase_receipt_id": receipt_id,
            "purchase_order_id": reconciliation.purchase_order_id,
            "matched_qty": str(matched_qty),
            "matched_amount": str(matched_amount),
            "price_difference": str(total_price_difference),
            "amount_difference": str(total_amount_difference),
            "matching_result": matching_result.value,
            "matching_type": reconciliation.matching_type,
            "price_tolerance_type": config.price_tolerance_type,
            "price_tolerance_value": str(config.price_tolerance_value),
            "qty_tolerance_type": config.qty_tolerance_type,
            "qty_tolerance_value": str(config.qty_tolerance_value),
        },
    )

    return PurchaseReconciliationResult(
        reconciliation_id=reconciliation.id,
        matched_qty=matched_qty,
        matched_amount=matched_amount,
        price_difference=total_price_difference,
        status=str(reconciliation.status),
        matching_result=matching_result.value,
    )


def cancel_purchase_reconciliation(purchase_invoice_id: str) -> None:
    """Marca como canceladas las conciliaciones asociadas a una factura."""
    reconciliations = (
        database.session.execute(
            select(PurchaseReconciliation)
            .filter_by(purchase_invoice_id=purchase_invoice_id)
            .where(PurchaseReconciliation.status != "cancelled")
        )
        .scalars()
        .all()
    )
    items: Sequence[PurchaseReconciliationItem] = []
    if reconciliations:
        items = (
            database.session.execute(
                select(PurchaseReconciliationItem).where(
                    PurchaseReconciliationItem.purchase_reconciliation_id.in_([row.id for row in reconciliations])
                )
            )
            .scalars()
            .all()
        )
    items_by_reconciliation: dict[str, list[PurchaseReconciliationItem]] = defaultdict(list)
    for item in items:
        items_by_reconciliation[item.purchase_reconciliation_id].append(item)
    from cacao_accounting.internal_control_service import flow_evidence_transition

    with flow_evidence_transition(*reconciliations, *items):
        for reconciliation in reconciliations:
            reconciliation.status = "cancelled"
            for item in items_by_reconciliation[reconciliation.id]:
                item.status = "cancelled"

            emit_economic_event(
                event_type=EventType.MATCH_CANCELLED,
                company=str(reconciliation.company),
                document_type="purchase_reconciliation",
                document_id=reconciliation.id,
                payload={"purchase_invoice_id": purchase_invoice_id},
            )
        database.session.flush()


def get_purchase_reconciliation_pending(
    company: str, as_of_date: date | None = None, *, include_base_amounts: bool = False
) -> list[PurchasePendingRow]:
    """Devuelve saldos pendientes de conciliacion por linea de recepcion."""
    from cacao_accounting.database import PurchaseOrder

    query = (
        select(PurchaseReceipt, PurchaseReceiptItem, PurchaseOrder.document_no)
        .join(
            PurchaseReceiptItem,
            PurchaseReceiptItem.purchase_receipt_id == PurchaseReceipt.id,
        )
        .outerjoin(PurchaseOrder, PurchaseOrder.id == PurchaseReceipt.purchase_order_id)
        .filter(
            PurchaseReceipt.company == company,
            PurchaseReceipt.docstatus == 1,
            PurchaseReceipt.is_return.is_(False),
            PurchaseReceiptItem.is_superseded.is_(False),
        )
    )
    if as_of_date is not None:
        query = query.where(PurchaseReceipt.posting_date <= as_of_date)

    rows: list[PurchasePendingRow] = []
    for receipt, item, order_document_no in database.session.execute(query).all():
        pending_row = _build_purchase_pending_row(receipt, item, order_document_no, as_of_date, include_base_amounts)
        if pending_row is not None:
            rows.append(pending_row)
    return rows


def get_purchase_invoice_review_evidence(invoice_id: str, expected_company: str) -> dict[str, Any]:
    """Read invoice, order and receipt line evidence without persisting a match.

    The result is suitable for an LLM review or an approval page. It reports
    source values as stored by Cacao and identifies missing links separately
    from mismatches; it does not run the matching policy or approve a document.
    """
    from cacao_accounting.database import PurchaseOrder, PurchaseOrderItem

    invoice = database.session.get(PurchaseInvoice, invoice_id)
    if invoice is None or str(invoice.company) != str(expected_company):
        raise ValueError(_("La factura de compra no existe en la compañía indicada."))
    receipt = database.session.get(PurchaseReceipt, invoice.purchase_receipt_id) if invoice.purchase_receipt_id else None
    order_id = invoice.purchase_order_id or (receipt.purchase_order_id if receipt else None)
    order = database.session.get(PurchaseOrder, order_id) if order_id else None
    if receipt and (str(receipt.company) != str(expected_company) or receipt.is_return):
        raise ValueError(_("La recepción de la factura no es válida para la compañía indicada."))
    if order and str(order.company) != str(expected_company):
        raise ValueError(_("La orden de compra no pertenece a la compañía indicada."))

    invoice_lines = _invoice_items(invoice_id)
    receipt_lines = _receipt_items(str(receipt.id)) if receipt else []
    order_lines = (
        database.session.execute(select(PurchaseOrderItem).filter_by(purchase_order_id=order.id)).scalars().all()
        if order
        else []
    )
    invoice_receipt_links = (
        _purchase_evidence_links(
            source_type="purchase_receipt", source_id=str(receipt.id), target_type="purchase_invoice", target_id=invoice_id
        )
        if receipt
        else {}
    )
    receipt_order_links = (
        _purchase_evidence_links(
            source_type="purchase_order", source_id=str(order.id), target_type="purchase_receipt", target_id=str(receipt.id)
        )
        if order and receipt
        else {}
    )
    by_receipt_id = {str(line.id): line for line in receipt_lines}
    by_order_id = {str(line.id): line for line in order_lines}
    rows = [
        _purchase_invoice_review_line(line, invoice_receipt_links, receipt_order_links, by_receipt_id, by_order_id)
        for line in invoice_lines
    ]
    return {
        "invoice_id": str(invoice.id),
        "invoice_number": str(invoice.supplier_invoice_no or invoice.document_no or invoice.id),
        "company_id": str(invoice.company),
        "currency": invoice.transaction_currency,
        "purchase_order_id": str(order.id) if order else None,
        "purchase_receipt_id": str(receipt.id) if receipt else None,
        "status": _purchase_evidence_status(rows),
        "informational_only": True,
        "lines": rows,
    }


def _purchase_evidence_status(rows: list[dict[str, Any]]) -> str:
    """Summarize line evidence while preserving missing-source information."""
    if any(row["status"] == "missing" for row in rows):
        return "missing"
    if rows and all(row["status"] == "match" for row in rows):
        return "match"
    return "difference"


def _purchase_evidence_links(
    *, source_type: str, source_id: str, target_type: str, target_id: str
) -> dict[str, DocumentRelation]:
    """Load active source-to-target line links for one document pair."""
    links = database.session.execute(
        select(DocumentRelation).where(
            DocumentRelation.source_type == source_type,
            DocumentRelation.source_id == source_id,
            DocumentRelation.target_type == target_type,
            DocumentRelation.target_id == target_id,
            DocumentRelation.status == "active",
        )
    ).scalars()
    return {str(link.target_item_id): link for link in links}


def _purchase_invoice_review_line(
    invoice_line: PurchaseInvoiceItem,
    invoice_receipt_links: dict[str, DocumentRelation],
    receipt_order_links: dict[str, DocumentRelation],
    receipt_lines: dict[str, PurchaseReceiptItem],
    order_lines: dict[str, Any],
) -> dict[str, Any]:
    """Compare one invoice line with its explicitly linked source lines."""
    receipt_line, order_line = _purchase_invoice_review_sources(
        invoice_line, invoice_receipt_links, receipt_order_links, receipt_lines, order_lines
    )
    values = _purchase_invoice_review_values(invoice_line, receipt_line, order_line)
    statuses = _purchase_invoice_review_status(receipt_line, order_line, values)
    item = database.session.get(Item, str(invoice_line.item_code))
    return {
        "invoice_line_id": str(invoice_line.id),
        "item_code": str(invoice_line.item_code),
        "description": invoice_line.description or invoice_line.item_name,
        "quantity_uom": str(item.default_uom) if item and item.default_uom else None,
        **{key: value for key, value in values.items() if not key.startswith("_")},
        **statuses,
    }


def _purchase_invoice_review_sources(
    invoice_line: PurchaseInvoiceItem,
    invoice_receipt_links: dict[str, DocumentRelation],
    receipt_order_links: dict[str, DocumentRelation],
    receipt_lines: dict[str, PurchaseReceiptItem],
    order_lines: dict[str, Any],
) -> tuple[PurchaseReceiptItem | None, Any | None]:
    """Resolve the receipt and order lines linked to one invoice line."""
    receipt_link = invoice_receipt_links.get(str(invoice_line.id))
    receipt_line = receipt_lines.get(str(receipt_link.source_item_id)) if receipt_link else None
    order_link = receipt_order_links.get(str(receipt_line.id)) if receipt_line else None
    order_line = order_lines.get(str(order_link.source_item_id)) if order_link else None
    return receipt_line, order_line


def _purchase_invoice_review_values(
    invoice_line: PurchaseInvoiceItem, receipt_line: PurchaseReceiptItem | None, order_line: Any | None
) -> dict[str, Any]:
    """Serialize invoice, receipt and order quantities and unit prices."""
    return {
        **_purchase_review_quantities(invoice_line, receipt_line, order_line),
        **_purchase_review_amounts(invoice_line, receipt_line, order_line),
    }


def _purchase_review_quantities(
    invoice_line: PurchaseInvoiceItem, receipt_line: PurchaseReceiptItem | None, order_line: Any | None
) -> dict[str, Any]:
    """Return invoice, receipt and order quantities in base units."""
    invoice_qty = _decimal_value(invoice_line.qty_in_base_uom or invoice_line.qty)
    receipt_qty = _decimal_value(receipt_line.qty_in_base_uom or receipt_line.qty) if receipt_line else None
    order_qty = _decimal_value(order_line.qty_in_base_uom or order_line.qty) if order_line else None
    quantity_matches = receipt_qty is not None and invoice_qty <= receipt_qty
    return {
        "invoice_qty": str(invoice_qty),
        "received_qty": str(receipt_qty) if receipt_qty is not None else None,
        "ordered_qty": str(order_qty) if order_qty is not None else None,
        "_quantity_matches": quantity_matches,
    }


def _purchase_review_amounts(
    invoice_line: PurchaseInvoiceItem, receipt_line: PurchaseReceiptItem | None, order_line: Any | None
) -> dict[str, Any]:
    """Return invoice, receipt and order amounts and unit price comparisons."""
    invoice_qty = _decimal_value(invoice_line.qty_in_base_uom or invoice_line.qty)
    return {
        **_purchase_review_price_values(invoice_line, receipt_line, order_line),
        **_purchase_review_amount_values(invoice_line, receipt_line, order_line, invoice_qty),
    }


def _purchase_review_price_values(
    invoice_line: PurchaseInvoiceItem, receipt_line: PurchaseReceiptItem | None, order_line: Any | None
) -> dict[str, Any]:
    """Compare effective unit prices across source lines in base quantities."""
    invoice_rate = _effective_base_unit_rate(invoice_line)
    receipt_rate = _effective_base_unit_rate(receipt_line)
    order_rate = _effective_base_unit_rate(order_line)
    return {
        "invoice_rate": str(invoice_rate) if invoice_rate is not None else None,
        "received_rate": str(receipt_rate) if receipt_rate is not None else None,
        "ordered_rate": str(order_rate) if order_rate is not None else None,
        "_price_matches": _same_base_unit_price(invoice_line, receipt_line),
        "_price_missing": not _has_comparable_amount(invoice_line, receipt_line),
        "_order_price_matches": _same_base_unit_price(invoice_line, order_line),
        "_order_price_missing": not _has_comparable_amount(invoice_line, order_line),
    }


def _purchase_review_amount_values(
    invoice_line: PurchaseInvoiceItem,
    receipt_line: PurchaseReceiptItem | None,
    order_line: Any | None,
    invoice_qty: Decimal,
) -> dict[str, Any]:
    """Compare invoice amount with source amounts scaled to invoiced quantity."""
    invoice_amount = _decimal_value(invoice_line.amount) if invoice_line.amount is not None else None
    receipt_amount = _purchase_source_amount_for_qty(receipt_line, invoice_qty)
    order_amount = _purchase_source_amount_for_qty(order_line, invoice_qty)
    amount_matches = invoice_amount is not None and receipt_amount is not None and invoice_amount == receipt_amount
    order_amount_matches = invoice_amount is not None and order_amount is not None and invoice_amount == order_amount
    return {
        "invoice_amount": str(invoice_amount) if invoice_amount is not None else None,
        "received_amount": str(receipt_amount) if receipt_amount is not None else None,
        "ordered_amount": str(order_amount) if order_amount is not None else None,
        "_amount_matches": amount_matches,
        "_amount_missing": invoice_amount is None or receipt_amount is None,
        "_order_amount_matches": order_amount_matches,
        "_order_amount_missing": invoice_amount is None or order_amount is None,
    }


def _has_comparable_amount(invoice_line: Any, source_line: Any | None) -> bool:
    """Check that both source lines have positive quantities and amounts."""
    if source_line is None or invoice_line.amount is None or source_line.amount is None:
        return False
    invoice_qty = invoice_line.qty_in_base_uom if invoice_line.qty_in_base_uom is not None else invoice_line.qty
    source_qty = source_line.qty_in_base_uom if source_line.qty_in_base_uom is not None else source_line.qty
    return _decimal_value(invoice_qty) > 0 and _decimal_value(source_qty) > 0


def _effective_base_unit_rate(line: Any | None) -> Decimal | None:
    """Return the stored line amount divided by its base quantity, when known."""
    if line is None or line.amount is None:
        return None
    qty = line.qty_in_base_uom if line.qty_in_base_uom is not None else line.qty
    base_qty = _decimal_value(qty)
    if base_qty <= 0:
        return None
    return _decimal_value(line.amount) / base_qty


def _same_base_unit_price(invoice_line: Any, source_line: Any | None) -> bool:
    """Compare exact base-unit price using stored line amounts and quantities."""
    if not _has_comparable_amount(invoice_line, source_line):
        return False
    invoice_qty = _decimal_value(invoice_line.qty_in_base_uom or invoice_line.qty)
    source_qty = _decimal_value(source_line.qty_in_base_uom or source_line.qty)
    return _decimal_value(invoice_line.amount) * source_qty == _decimal_value(source_line.amount) * invoice_qty


def _purchase_source_amount_for_qty(source_line: Any | None, invoice_qty: Decimal) -> Decimal | None:
    """Scale a source line amount to the invoice's base quantity for comparison."""
    if source_line is None or source_line.amount is None:
        return None
    source_qty = source_line.qty_in_base_uom if source_line.qty_in_base_uom is not None else source_line.qty
    source_qty = _decimal_value(source_qty)
    if source_qty <= 0:
        return None
    return _decimal_value(source_line.amount) * invoice_qty / source_qty


def _purchase_invoice_review_status(
    receipt_line: PurchaseReceiptItem | None, order_line: Any | None, values: dict[str, Any]
) -> dict[str, str]:
    """Label missing links and quantity or price differences for one line."""
    statuses = {
        "quantity_status": _quantity_review_status(receipt_line, values),
        "price_status": _comparison_status(values, "_price"),
        "order_price_status": _comparison_status(values, "_order_price"),
        "amount_status": _comparison_status(values, "_amount"),
        "order_amount_status": _comparison_status(values, "_order_amount"),
    }
    return {**statuses, "status": _purchase_review_overall_status(order_line, statuses)}


def _quantity_review_status(receipt_line: PurchaseReceiptItem | None, values: dict[str, Any]) -> str:
    """Label the invoice quantity against its linked receipt quantity."""
    if receipt_line is None:
        return "missing"
    return "match" if values["_quantity_matches"] else "difference"


def _comparison_status(values: dict[str, Any], prefix: str) -> str:
    """Resolve match, difference or missing for one evidence comparison."""
    if values[f"{prefix}_missing"]:
        return "missing"
    return "match" if values[f"{prefix}_matches"] else "difference"


def _purchase_review_overall_status(order_line: Any | None, statuses: dict[str, str]) -> str:
    """Summarize all line checks, preserving missing evidence over an inferred match."""
    values = list(statuses.values())
    if order_line is None or "missing" in values:
        return "missing"
    return "difference" if "difference" in values else "match"


def get_purchase_source_document_details(document_type: str, document_id: str, expected_company: str) -> dict[str, Any]:
    """Read an approved purchase order or receipt and its source line values."""
    if document_type == "purchase_order":
        return _purchase_order_source_details(document_id, expected_company)
    if document_type == "purchase_receipt":
        return _purchase_receipt_source_details(document_id, expected_company)
    raise ValueError(_("El tipo de documento debe ser orden de compra o recepción."))


def _purchase_order_source_details(document_id: str, expected_company: str) -> dict[str, Any]:
    """Return a company-bound approved purchase order with its lines."""
    from cacao_accounting.database import PurchaseOrder, PurchaseOrderItem

    document = database.session.get(PurchaseOrder, document_id)
    document = _validate_purchase_source_document(document, expected_company, "orden de compra")
    lines = database.session.execute(select(PurchaseOrderItem).filter_by(purchase_order_id=document_id)).scalars().all()
    return _serialize_purchase_source_document(document, lines, "purchase_order")


def _purchase_receipt_source_details(document_id: str, expected_company: str) -> dict[str, Any]:
    """Return a company-bound approved purchase receipt with its lines."""
    document = database.session.get(PurchaseReceipt, document_id)
    document = _validate_purchase_source_document(document, expected_company, "recepción")
    if document.is_return:
        raise ValueError(_("No se exponen devoluciones como recepciones de compra."))
    lines = _receipt_items(document_id)
    return _serialize_purchase_source_document(document, lines, "purchase_receipt")


def _validate_purchase_source_document(document: Any, expected_company: str, label: str) -> Any:
    """Reject source documents that are missing, unapproved or outside company scope."""
    if document is None or str(document.company) != str(expected_company):
        raise ValueError(_("El %(document)s no existe en la compañía indicada.") % {"document": label})
    if int(document.docstatus or 0) != 1:
        raise ValueError(_("El %(document)s debe estar aprobado.") % {"document": label})
    return document


def _serialize_purchase_source_document(document: Any, lines: Sequence[Any], document_type: str) -> dict[str, Any]:
    """Serialize the approved source header and item lines for MCP review."""
    from cacao_accounting.database import Item

    item_codes = {str(line.item_code) for line in lines if line.item_code}
    items = database.session.execute(select(Item).where(Item.code.in_(item_codes))).scalars().all() if item_codes else []
    item_uoms = {str(item.code): item.default_uom for item in items}
    source_order = getattr(document, "purchase_order_id", None)
    return {
        "document_type": document_type,
        "document_id": str(document.id),
        "document_no": str(document.document_no or document.id),
        "company_id": str(document.company),
        "supplier_id": str(document.supplier_id or ""),
        "supplier_name": str(document.supplier_name or ""),
        "posting_date": document.posting_date.isoformat() if document.posting_date else None,
        "transaction_currency": document.transaction_currency,
        "purchase_order_id": str(source_order) if source_order else None,
        "lines": [_serialize_purchase_source_line(line, item_uoms.get(str(line.item_code))) for line in lines],
    }


def _serialize_purchase_source_line(line: Any, base_uom: str | None) -> dict[str, Any]:
    """Serialize order or receipt line quantities in their known base unit."""
    qty = line.qty_in_base_uom if line.qty_in_base_uom is not None else line.qty
    return {
        "line_id": str(line.id),
        "item_code": str(line.item_code),
        "description": line.description or line.item_name,
        "quantity": str(_decimal_value(qty)),
        "quantity_uom": base_uom,
        "document_uom": line.uom,
        "unit_rate": str(_decimal_value(line.rate)) if line.rate is not None else None,
        "amount": str(_decimal_value(line.amount)) if line.amount is not None else None,
        "warehouse": getattr(line, "warehouse", None),
    }


def _purchase_reconciliation_panel_document_maps(
    reconciliations: Sequence[PurchaseReconciliation],
) -> tuple[dict[str, str | None], dict[str, dict[str, str]]]:
    """Load display currencies and document numbers for panel relations."""
    from cacao_accounting.database import PurchaseOrder

    currencies_by_document: dict[str, str | None] = {}
    document_numbers: dict[str, dict[str, str]] = {}
    for model, foreign_key in (
        (PurchaseInvoice, "purchase_invoice_id"),
        (PurchaseReceipt, "purchase_receipt_id"),
        (PurchaseOrder, "purchase_order_id"),
    ):
        document_ids = {getattr(reconciliation, foreign_key) for reconciliation in reconciliations}
        document_ids.discard(None)
        if document_ids:
            document_rows = database.session.execute(
                select(model.id, model.transaction_currency, model.document_no).where(model.id.in_(document_ids))
            ).all()
            for document_id, currency, document_no in document_rows:
                currencies_by_document[str(document_id)] = currency
                document_numbers.setdefault(foreign_key, {})[str(document_id)] = str(document_no or document_id)
    return currencies_by_document, document_numbers


def _add_reconciliation_panel_display_values(
    reconciliations: Sequence[PurchaseReconciliation],
    currencies_by_document: dict[str, str | None],
    document_numbers: dict[str, dict[str, str]],
) -> None:
    """Attach readable identifiers while retaining relation IDs for links."""
    for reconciliation in reconciliations:
        document_id = (
            reconciliation.purchase_invoice_id or reconciliation.purchase_receipt_id or reconciliation.purchase_order_id
        )
        reconciliation.display_currency = currencies_by_document.get(document_id)
        reconciliation.purchase_receipt_display = document_numbers.get("purchase_receipt_id", {}).get(
            str(reconciliation.purchase_receipt_id), reconciliation.purchase_receipt_id
        )
        reconciliation.purchase_invoice_display = document_numbers.get("purchase_invoice_id", {}).get(
            str(reconciliation.purchase_invoice_id), reconciliation.purchase_invoice_id
        )


def get_purchase_reconciliation_panel_groups(company: str) -> list[PurchaseReconciliationPanelGroup]:
    """Devuelve conciliaciones activas agrupadas por orden de compra para la UI."""
    reconciliations = (
        database.session.execute(
            select(PurchaseReconciliation)
            .filter_by(company=company)
            .where(PurchaseReconciliation.status != "cancelled")
            .order_by(PurchaseReconciliation.matched_date.desc())
        )
        .scalars()
        .all()
    )
    currencies_by_document, document_numbers = _purchase_reconciliation_panel_document_maps(reconciliations)
    _add_reconciliation_panel_display_values(reconciliations, currencies_by_document, document_numbers)
    status_rank: dict[str, int] = {
        "disputed": 0,
        "partial": 1,
        "pending_receipt": 2,
        "pending_invoice": 3,
        "reconciled": 4,
    }

    groups: dict[str | None, PurchaseReconciliationPanelGroup] = {}
    receipt_ids_by_group: dict[str | None, set[str]] = defaultdict(set)
    invoice_ids_by_group: dict[str | None, set[str]] = defaultdict(set)

    for reconciliation in reconciliations:
        key = reconciliation.purchase_order_id
        group = groups.get(key)
        if group is None:
            group = PurchaseReconciliationPanelGroup(
                purchase_order_id=key,
                purchase_order_name=(
                    document_numbers.get("purchase_order_id", {}).get(str(key), str(key)) if key else "Sin Orden de Compra"
                ),
            )
            groups[key] = group

        group.reconciliations.append(reconciliation)
        if reconciliation.purchase_receipt_id:
            receipt_ids_by_group[key].add(reconciliation.purchase_receipt_id)
        if reconciliation.purchase_invoice_id:
            invoice_ids_by_group[key].add(reconciliation.purchase_invoice_id)
        if status_rank.get(str(reconciliation.status), 99) < status_rank.get(group.worst_status, 99):
            group.worst_status = str(reconciliation.status)

    return [
        PurchaseReconciliationPanelGroup(
            purchase_order_id=group.purchase_order_id,
            purchase_order_name=group.purchase_order_name,
            reconciliations=group.reconciliations,
            receipt_count=len(receipt_ids_by_group[key]),
            invoice_count=len(invoice_ids_by_group[key]),
            worst_status=group.worst_status,
        )
        for key, group in groups.items()
    ]


# ---------------------------------------------------------------------------
# Cancelacion de recepcion — evento inverso
# ---------------------------------------------------------------------------


def emit_goods_received_cancelled(purchase_receipt_id: str, company: str) -> None:
    """Emit a GOODS_RECEIVED_CANCELLED event when a receipt is cancelled."""
    affected = (
        database.session.execute(
            select(PurchaseReconciliation)
            .filter_by(purchase_receipt_id=purchase_receipt_id)
            .where(PurchaseReconciliation.status != "cancelled")
        )
        .scalars()
        .all()
    )
    items: Sequence[PurchaseReconciliationItem] = []
    if affected:
        items = (
            database.session.execute(
                select(PurchaseReconciliationItem).where(
                    PurchaseReconciliationItem.purchase_reconciliation_id.in_([row.id for row in affected])
                )
            )
            .scalars()
            .all()
        )
    items_by_reconciliation: dict[str, list[PurchaseReconciliationItem]] = defaultdict(list)
    for item in items:
        items_by_reconciliation[item.purchase_reconciliation_id].append(item)
    from cacao_accounting.internal_control_service import flow_evidence_transition

    with flow_evidence_transition(*affected, *items):
        for reconciliation in affected:
            reconciliation.status = "cancelled"
            for item in items_by_reconciliation[reconciliation.id]:
                item.status = "cancelled"
            emit_economic_event(
                event_type=EventType.MATCH_CANCELLED,
                company=company,
                document_type="purchase_reconciliation",
                document_id=reconciliation.id,
                payload={"reason": "purchase_receipt_cancelled", "purchase_receipt_id": purchase_receipt_id},
            )
        database.session.flush()

    emit_economic_event(
        event_type="GOODS_RECEIVED_CANCELLED",
        company=company,
        document_type="purchase_receipt",
        document_id=purchase_receipt_id,
        payload={"purchase_receipt_id": purchase_receipt_id},
    )


# ---------------------------------------------------------------------------
# Reconstruccion de estado desde eventos (criterio de aceptacion #3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReconciliationStateSnapshot:
    """Estado de una conciliacion reconstruido desde el log de eventos."""

    document_id: str
    document_type: str
    company: str
    current_status: str
    events: list[dict[str, Any]]


def reconstruct_reconciliation_state(company: str, document_id: str) -> ReconciliationStateSnapshot:
    """Reconstruye el estado de una conciliacion desde el log de eventos inmutable.

    Permite auditar y verificar que el estado actual de PurchaseReconciliation
    es coherente con la secuencia historica de eventos economicos.
    """
    events_raw = (
        database.session.execute(
            select(PurchaseEconomicEvent)
            .filter_by(company=company, document_id=document_id)
            .order_by(PurchaseEconomicEvent.id)  # ULID IDs are time-sortable
        )
        .scalars()
        .all()
    )

    import json as _json

    # Deduplicar eventos documentales: conservar solo la primera emisión de
    # GOODS_RECEIVED / INVOICE_RECEIVED por documento para tolerar datos
    # pre-existentes con duplicados.
    _doc_event_values = {e.value for e in _DOCUMENT_LEVEL_EVENTS}
    seen_document_events: set[str] = set()
    deduplicated: list[Any] = []
    for ev in events_raw:
        ev_type_val = ev.event_type.value if isinstance(ev.event_type, EventType) else str(ev.event_type)
        if ev_type_val in _doc_event_values:
            key = f"{ev_type_val}:{ev.document_id}"
            if key in seen_document_events:
                continue
            seen_document_events.add(key)
        deduplicated.append(ev)

    events_list: list[dict[str, Any]] = [
        {
            "id": ev.id,
            "event_type": ev.event_type.value if isinstance(ev.event_type, EventType) else str(ev.event_type),
            "document_type": ev.document_type,
            "document_id": ev.document_id,
            "payload": _json.loads(ev.payload) if ev.payload else {},
            "processing_status": ev.processing_status,
            "created_at": str(getattr(ev, "created_at", "")),
        }
        for ev in deduplicated
    ]

    # Derive current status by replaying events in order. Los eventos se
    # persisten como texto; normalizar el valor evita que el replay dependa de
    # comparar el enum con la cadena almacenada (#1363).
    derived_status = "unknown"
    for event_row in events_list:
        match event_row["event_type"]:
            case "MATCH_COMPLETED":
                payload = event_row.get("payload", {})
                derived_status = payload.get("matching_result", "reconciled")
                if derived_status == MatchingResult.MATCH_OK.value:
                    derived_status = "reconciled"
                elif derived_status == MatchingResult.MATCH_PARTIAL.value:
                    derived_status = "partial"
            case "MATCH_FAILED":
                derived_status = "disputed"
            case "MATCH_CANCELLED" | "GOODS_RECEIVED_CANCELLED":
                derived_status = "cancelled"

    return ReconciliationStateSnapshot(
        document_id=document_id,
        document_type="purchase_reconciliation",
        company=company,
        current_status=derived_status,
        events=events_list,
    )


def get_events_for_document(company: str, document_id: str) -> list[dict[str, Any]]:
    """Devuelve todos los eventos economicos de un documento ordenados cronologicamente."""
    snapshot = reconstruct_reconciliation_state(company, document_id)
    return snapshot.events


def get_purchase_order_status_report(company: str) -> list[dict[str, Any]]:
    """Retorna el estatus de las ordenes de compra aprobadas/activas para la compania."""
    from cacao_accounting.database import PurchaseOrder

    orders = (
        database.session.execute(
            select(PurchaseOrder)
            .execution_options(populate_existing=True)
            .options(selectinload(cast(Any, PurchaseOrder.items)))
            .filter_by(company=company, docstatus=1)
            .order_by(PurchaseOrder.posting_date.desc(), PurchaseOrder.id.desc())
        )
        .scalars()
        .all()
    )

    report_rows = []
    for order in orders:
        order_items = cast(list[Any], order.items)
        ordered_values = [
            _decimal_value(item.qty_in_base_uom if item.qty_in_base_uom is not None else item.qty) for item in order_items
        ]
        received_values = [_decimal_value(item.received_qty) for item in order_items]
        billed_values = [_decimal_value(item.billed_qty) for item in order_items]
        ordered_qty = sum(ordered_values, Decimal("0"))
        received_qty = sum(received_values, Decimal("0"))
        billed_qty = sum(billed_values, Decimal("0"))
        positive_order = [
            (ordered, received, billed)
            for ordered, received, billed in zip(ordered_values, received_values, billed_values)
            if ordered > 0
        ]

        # Receipt Status: cada línea se evalúa por separado en UOM base.
        if not positive_order:
            receipt_status = "Pendiente"
        elif all(received >= ordered for ordered, received, _billed in positive_order):
            receipt_status = "Completado"
        elif any(received > 0 for _ordered, received, _billed in positive_order):
            receipt_status = "Parcial"
        else:
            receipt_status = "Pendiente"

        # Billing Status
        if not positive_order:
            billing_status = "Pendiente"
        elif all(billed >= ordered for ordered, _received, billed in positive_order):
            billing_status = "Completado"
        elif any(billed > 0 for _ordered, _received, billed in positive_order):
            billing_status = "Parcial"
        else:
            billing_status = "Pendiente"

        report_rows.append(
            {
                "id": order.id,
                "document_no": order.document_no or order.id,
                "posting_date": order.posting_date,
                "supplier_id": order.supplier_id,
                "supplier_name": order.supplier_name or "",
                "grand_total": order.grand_total or Decimal("0"),
                "transaction_currency": order.transaction_currency,
                "ordered_qty": ordered_qty,
                "received_qty": received_qty,
                "billed_qty": billed_qty,
                "receipt_status": receipt_status,
                "billing_status": billing_status,
            }
        )

    return report_rows


def _resolve_po_number(purchase_order_id: str | None) -> str:
    """Resolve the document number from a purchase order ID."""
    from cacao_accounting.database import PurchaseOrder

    if not purchase_order_id:
        return ""
    po = database.session.get(PurchaseOrder, purchase_order_id)
    return po.document_no or po.id if po else ""


def _resolve_supplier_name(supplier_id: str | None, fallback_name: str | None) -> str:
    """Resolve supplier name, loading from Party if not provided."""
    from cacao_accounting.database import Party

    if fallback_name:
        return fallback_name
    if not supplier_id:
        return ""
    supp = database.session.get(Party, supplier_id)
    return supp.name if supp else ""


def get_unlinked_purchase_invoices(company: str) -> list[dict[str, Any]]:
    """Retorna las facturas de compra aprobadas que no tienen recepcion asociada."""
    from cacao_accounting.database import PurchaseInvoice

    invoices = (
        database.session.execute(
            select(PurchaseInvoice)
            .filter_by(company=company, docstatus=1, document_type="purchase_invoice")
            .where(PurchaseInvoice.purchase_receipt_id.is_(None))
            .order_by(PurchaseInvoice.posting_date.desc(), PurchaseInvoice.id.desc())
        )
        .scalars()
        .all()
    )

    report_rows = []
    for inv in invoices:
        report_rows.append(
            {
                "id": inv.id,
                "document_no": inv.document_no or inv.id,
                "posting_date": inv.posting_date,
                "supplier_id": inv.supplier_id,
                "supplier_name": _resolve_supplier_name(inv.supplier_id, inv.supplier_name),
                "grand_total": inv.grand_total or Decimal("0"),
                "transaction_currency": inv.transaction_currency,
                "purchase_order_id": inv.purchase_order_id,
                "purchase_order_no": _resolve_po_number(inv.purchase_order_id),
            }
        )

    return report_rows


def _aggregate_pending_by_receipt(
    pending_items: list[Any],
) -> dict[str, dict[str, Decimal]]:
    """Aggregate pending qty/amount by receipt ID."""
    pending_by_receipt: dict[str, dict[str, Decimal]] = {}
    for pending in pending_items:
        rec_id = pending.purchase_receipt_id
        if rec_id not in pending_by_receipt:
            pending_by_receipt[rec_id] = {
                "pending_qty": Decimal("0"),
                "pending_amount": Decimal("0"),
            }
        pending_by_receipt[rec_id]["pending_qty"] += pending.pending_qty
        pending_by_receipt[rec_id]["pending_amount"] += pending.pending_amount
    return pending_by_receipt


def get_unlinked_purchase_receipts_summary(company: str) -> list[dict[str, Any]]:
    """Retorna un resumen de recepciones de compra aprobadas que tienen cantidades pendientes de facturar."""
    from cacao_accounting.database import PurchaseReceipt

    pending_items = get_purchase_reconciliation_pending(company)
    pending_by_receipt = _aggregate_pending_by_receipt(pending_items)

    report_rows = []
    for rec_id, totals in pending_by_receipt.items():
        receipt = database.session.get(PurchaseReceipt, rec_id)
        if not receipt or receipt.docstatus != 1:
            continue

        report_rows.append(
            {
                "id": receipt.id,
                "document_no": receipt.document_no or receipt.id,
                "posting_date": receipt.posting_date,
                "supplier_id": receipt.supplier_id,
                "supplier_name": _resolve_supplier_name(receipt.supplier_id, receipt.supplier_name),
                "grand_total": receipt.grand_total or Decimal("0"),
                "purchase_order_id": receipt.purchase_order_id,
                "purchase_order_no": _resolve_po_number(receipt.purchase_order_id),
                "pending_qty": totals["pending_qty"],
                "pending_amount": totals["pending_amount"],
                "transaction_currency": receipt.transaction_currency,
            }
        )

    report_rows.sort(key=lambda x: (x["posting_date"] or date.min, x["id"]), reverse=True)
    return report_rows
