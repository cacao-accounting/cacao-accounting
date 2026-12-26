# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Ventas."""

from dataclasses import dataclass
from datetime import date

from decimal import Decimal
from decimal import InvalidOperation

from typing import Any, Mapping, NoReturn, Sequence, cast

from cacao_accounting.exceptions import flash_error
from cacao_accounting.cache import invalidate_cache
from cacao_accounting.document_versioning import check_document_version, commit_document_edit

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from flask_login import current_user

from cacao_accounting.database import (
    CompanyParty,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    Item,
    Party,
    PriceList,
    Roles,
    RolesUser,
    SalesInvoice,
    SalesInvoiceItem,
    SalesMatchingConfig,
    SalesOrder,
    SalesOrderItem,
    SalesQuotation,
    SalesQuotationItem,
    SalesRequest,
    SalesRequestItem,
    StockBin,
    TaxTemplate,
    UOM,
    Warehouse,
    database,
)

from sqlalchemy import exists, func, or_

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ulid import ULID

from cacao_accounting.database.helpers import get_active_naming_series

from cacao_accounting.contabilidad.posting_service import PostingError, cancel_document, submit_document

from cacao_accounting.document_identifiers import IdentifierConfigurationError, assign_document_identifier

from cacao_accounting.document_flow import (
    DocumentFlowError,
    assert_relation_same_party,
    create_document_relation,
    refresh_source_caches_for_target,
    require_line_relations,
    revert_relations_for_target,
)

from cacao_accounting.document_flow.context import company_currency, effective_currency, validate_immutable_header
from cacao_accounting.document_flow.registry import normalize_doctype
from cacao_accounting.document_flow.validation import validate_sales_invoice_document_type

from cacao_accounting.document_flow.repository import consumed_qty_for_source, next_relation_revision
from cacao_accounting.document_flow.service import lock_document_flow_document, qty_in_base_uom, source_qty_in_base_uom


from cacao_accounting.decorators import (  # noqa: F401
    exige_acceso_compania,
    exige_acceso_compania_cualquiera,
    modulo_activo,
    verifica_acceso as verifica_acceso,
    verifica_permiso,
)

from cacao_accounting.auth.permisos import Permisos

from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

from cacao_accounting.fiscal_persistence_service import (
    calculate_document_total_with_taxes,
    document_item_category_subtotals,
    persist_document_fiscal_snapshot,
)

from cacao_accounting.inventario.service import convert_item_qty
from cacao_accounting.inventario.service import InsufficientStockError
from cacao_accounting.inventario.service import transaction_form_item_catalog

from cacao_accounting.list_filters import apply_list_filters
from cacao_accounting.runtime_mode import is_desktop_mode

from cacao_accounting.tax_pricing_service import resolve_item_price_record

from cacao_accounting.party_settings import (
    draft_party_company_settings_rows,
    upsert_party_company_settings_rows,
)

from cacao_accounting.party_management import (  # noqa: F401
    apply_party_group,
    apply_party_profile,
    build_party_detail_context,
    companias_autorizadas_por_accion,
    create_party_address,
    create_party_contact,
    deactivate_party_address,
    deactivate_party_contact,
    generate_party_code,
    party_group_label,
    toggle_party_customer_role as toggle_party_customer_role,  # noqa: F401
    toggle_party_supplier_role,
    validated_party_name,
    validated_party_tax_id,
    PartyRoleToggleError,
    update_party_address,
    update_party_contact,
)
from cacao_accounting.database.utc import utcnow


from cacao_accounting.audit_trail_service import log_cancel, log_submit, log_update

from cacao_accounting.logistics import copy_logistics, logistics_values


from cacao_accounting.i18n import LazyText, _, _l

from cacao_accounting.numbers import coerce_decimal, quantize_exchange_rate, quantize_scale
from cacao_accounting.form_lines import form_line_items


@dataclass(frozen=True)
class SalesCatalogPrice:
    """Precio de catálogo convertido a la moneda transaccional del documento."""

    price: Decimal
    price_list: PriceList
    price_list_currency: str
    transaction_currency: str
    exchange_rate: Decimal


def _raise_posting_error(message: str) -> NoReturn:
    """Raise the posting error while keeping the dynamic import type-safe."""
    error_type = cast(type[PostingError], PostingError)
    raise error_type(message)


def _msg_item_repetido(item_code: str) -> str:
    """Mensaje para item repetido en el documento."""
    return _("El item %(item_code)s no puede repetirse en el documento.") % {"item_code": item_code}


def _msg_cantidad_item(item_code: str) -> str:
    """Mensaje para cantidad de item no positiva."""
    return _("La cantidad del item %(item_code)s debe ser mayor a cero.") % {"item_code": item_code}


def _validated_customer(customer_id: str | None, company: str | None) -> Party | None:
    """Exige cliente activo, con rol y vínculo vigente en la compañía."""
    if not customer_id:
        return None
    customer = database.session.get(Party, customer_id)
    if customer is None:
        raise ValueError(_("El tercero no existe."))
    if not customer.is_active or not customer.is_customer:
        raise ValueError(_("El tercero seleccionado no está habilitado como cliente."))
    membership = database.session.execute(
        database.select(CompanyParty.id).filter_by(party_id=customer_id, company=company, is_active=True)
    ).first()
    if membership is None:
        raise ValueError(_("El tercero no está habilitado para la compañía seleccionada."))
    return customer


def _validated_delivery_customer(customer_id: str | None, company: str | None) -> Party | None:
    """Valida cliente activo, con rol y vínculo vigente en la compañía."""
    return _validated_customer(customer_id, company)


def _validate_delivery_customer_source(registro: DeliveryNote, customer_id: str | None) -> None:
    """Exige que el cliente coincida con la orden o la nota de devolución."""
    source: DeliveryNote | SalesOrder | None = None
    if registro.reversal_of:
        source = database.session.get(DeliveryNote, registro.reversal_of)
    if source is None and registro.sales_order_id:
        source = database.session.get(SalesOrder, registro.sales_order_id)
    source_customer = getattr(source, "customer_id", None)
    if source_customer and source_customer != customer_id:
        raise ValueError(_("El cliente debe coincidir con el documento origen."))


def _require_positive_qty(item_code: str, qty: Decimal) -> None:
    """Rechaza cantidades no positivas antes de persistir una línea de venta."""
    if qty <= 0:
        raise DocumentFlowError(_msg_cantidad_item(item_code), 400)


def _require_sale_item(item_code: str) -> Item:
    """Devuelve el artículo y exige que esté activo y habilitado para venta."""
    item = _item_by_code(item_code)
    if not item:
        raise ValueError(_("El item %(item_code)s no existe.") % {"item_code": item_code})
    if not item.is_active or not item.is_sale_item:
        raise ValueError(_("El item %(item_code)s no está habilitado para venta.") % {"item_code": item_code})
    return item


def _validate_sales_items_eligible(document: Any, items: Sequence[Any]) -> None:
    """Exige artículos activos y vendibles al aprobar una venta ordinaria.

    Las devoluciones y notas de crédito/débito pueden referirse a una venta
    histórica cuyo artículo se deshabilitó después; su tratamiento se rige por
    la reversión del documento origen y no por la elegibilidad actual.
    """
    if getattr(document, "is_return", False) or getattr(document, "document_type", "") in {
        "sales_credit_note",
        "sales_return",
        "sales_debit_note",
    }:
        return
    for item in items:
        _require_sale_item(item.item_code)


ventas = Blueprint("ventas", __name__, template_folder="templates")

VENTAS_CLIENTE_NUEVO_TEMPLATE = "ventas/cliente_nuevo.html"

_ENDPOINT_CLIENTE = "ventas.ventas_cliente"

_ENDPOINT_PEDIDO_VENTA = "ventas.ventas_pedido_venta"

_ENDPOINT_COTIZACION = "ventas.ventas_cotizacion"

_ENDPOINT_ORDEN_VENTA = "ventas.ventas_orden_venta"

_ENDPOINT_ENTREGA = "ventas.ventas_entrega"

_ENDPOINT_FACTURA_VENTA = "ventas.ventas_factura_venta"

_FORMKEY_SALES_REQUEST = "sales.sales_request"

_FORMKEY_SALES_ORDER = "sales.sales_order"

_FORMKEY_SALES_QUOTATION = "sales.sales_quotation"

_FORMKEY_SALES_INVOICE = "sales.sales_invoice"

_FORMKEY_DELIVERY_NOTE = "sales.delivery_note"

_LABEL_PEDIDO_VENTA = _l("Pedido de Venta")

_LABEL_ORDEN_VENTA = _l("Orden de Venta")

DOCUMENT_COMPANY_IMMUTABLE_MSG = _l("La compañía de un documento existente no puede cambiarse.")

DOCUMENT_REQUIRES_LINE_MSG = _l("El documento requiere al menos una línea.")

SOLICITUD_CANCELACION_PENDIENTE_MSG = _l("Solicitud de cancelación enviada para aprobación (Pendiente de Cancelación).")

_IDEMPOTENCY_KEY_LENGTH_ERROR = _l("La clave de idempotencia debe contener entre 1 y 128 caracteres.")
_IDEMPOTENCY_KEY_REUSE_ERROR = _l("La clave de idempotencia ya se usó con datos distintos.")
_IDEMPOTENCY_CREATED_PREFIX = "created|"
_MUTUALLY_EXCLUSIVE_DISCOUNT_ERROR = _l("Indique descuento por porcentaje o por importe, no ambos.")


def _sales_logistics_values(source: Any = None, form: Any = None) -> dict[str, Any]:
    """Obtiene los datos logísticos comerciales desde un origen o formulario."""
    return logistics_values(source, form, terms_field="sales_terms")


def _copy_sales_logistics(target: Any, source: Any = None, form: Any = None) -> None:
    """Copia el snapshot logístico al documento comercial destino."""
    copy_logistics(target, source, form, terms_field="sales_terms")


def _sales_exchange_rate(company: str | None, posting_date: Any, transaction_currency: str | None) -> Decimal:
    """Resuelve la tasa de conversión de moneda transaccional a funcional."""
    rate = Decimal("1")
    base_currency = company_currency(company)
    if not company or not transaction_currency or not base_currency or transaction_currency == base_currency:
        return rate
    from cacao_accounting.contabilidad.posting import _lookup_exchange_rate

    # Una tasa faltante debe impedir el posting: usar 1:1 altera el libro
    # funcional y oculta una configuración cambiaria incompleta.
    exchange_rate = _lookup_exchange_rate(transaction_currency, base_currency, posting_date)
    if exchange_rate is None or Decimal(str(exchange_rate)) <= 0:
        raise ValueError(
            _("No existe tipo de cambio para %(transaction_currency)s -> %(base_currency)s en %(posting_date)s.")
            % {
                "transaction_currency": transaction_currency,
                "base_currency": base_currency,
                "posting_date": posting_date,
            }
        )
    return quantize_exchange_rate(Decimal(str(exchange_rate)))


def _set_sales_document_totals(document: Any, total: Decimal) -> None:
    """Calcula totales funcionales de un documento comercial de ventas."""
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency
    from cacao_accounting.numbers import coerce_decimal
    from cacao_accounting.currency_precision import quantize_currency_amount

    transaction_currency = getattr(document, "transaction_currency", None)
    if not transaction_currency:
        raise ValueError(_("El documento de ventas requiere una moneda transaccional explicita antes de recalcular totales."))
    base_currency_value = company_functional_currency(document.company)
    if not base_currency_value:
        raise ValueError(_("La compañía requiere una moneda funcional configurada."))
    document.transaction_currency = transaction_currency
    document.base_currency = base_currency_value
    document.exchange_rate = quantize_exchange_rate(
        _sales_exchange_rate(document.company, document.posting_date, transaction_currency)
    )
    total = quantize_currency_amount(coerce_decimal(total, "total"), transaction_currency)
    exchange_rate = coerce_decimal(document.exchange_rate, "tipo_cambio")
    document.total = total
    document.base_total = quantize_currency_amount(total * exchange_rate, base_currency_value)
    document.grand_total = total
    if hasattr(document, "base_grand_total"):
        document.base_grand_total = document.base_total


def _sales_invoice_currency_and_rate(
    company: str | None, posting_date: Any, source: Any | None, requested_currency: str | None
) -> tuple[str, str, Decimal]:
    """Resuelve moneda, moneda funcional y tasa, conservando la tasa del origen.

    Cuando hay un documento origen de Document Flow la moneda se hereda; si el
    usuario envia una moneda distinta se rechaza. Sin origen, se usa la moneda
    seleccionada por el usuario o, si falta, la moneda funcional de la compañía.
    """
    from cacao_accounting.document_flow.currency_resolver import resolve_transaction_currency

    resolved = resolve_transaction_currency(
        company=company,
        user_selection=requested_currency,
        sources=[source] if source is not None else None,
        context="documento de ventas",
    )
    source_rate = getattr(source, "exchange_rate", None) if source is not None else None
    if resolved.source == "source" and source_rate:
        exchange_rate = Decimal(str(source_rate))
    else:
        exchange_rate = _sales_exchange_rate(company, posting_date, resolved.transaction_currency)
    return resolved.transaction_currency, resolved.base_currency, exchange_rate


def _set_sales_invoice_totals(invoice: SalesInvoice, total: Decimal, grand_total: Decimal, source: Any | None = None) -> None:
    """Recalcula importes transaccionales y funcionales de una factura de venta."""
    requested_currency = getattr(invoice, "transaction_currency", None)
    transaction_currency, base_currency, exchange_rate = _sales_invoice_currency_and_rate(
        invoice.company, invoice.posting_date, source, requested_currency
    )
    from cacao_accounting.currency_precision import quantize_currency_amount

    invoice.transaction_currency = transaction_currency
    invoice.base_currency = base_currency
    invoice.exchange_rate = quantize_exchange_rate(exchange_rate)
    invoice.total = quantize_currency_amount(total, transaction_currency)
    invoice.base_total = quantize_currency_amount(invoice.total * exchange_rate, base_currency)
    invoice.grand_total = quantize_currency_amount(grand_total, transaction_currency)
    invoice.base_grand_total = quantize_currency_amount(invoice.grand_total * exchange_rate, base_currency)
    invoice.outstanding_amount = invoice.grand_total
    invoice.base_outstanding_amount = invoice.base_grand_total


def _parse_date(value: str | None) -> date | None:
    """Parsea una fecha en formato ISO."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _series_choices(entity_type: str, company: str | None) -> list[tuple[str, str]]:
    """Construye las opciones de series activas para un doctype y compania."""
    if not company:
        return [("", "")]

    return [("", "")] + [
        (str(series.id), f"{series.name} ({series.prefix_template})")
        for series in get_active_naming_series(entity_type=entity_type, company=company)
    ]


def _party_or_404(party_id: str, party_type: str) -> Party:
    """Obtiene un tercero por tipo o aborta."""
    del party_type
    party = database.session.execute(
        database.select(Party).filter_by(id=party_id).filter(Party.is_customer.is_(True))
    ).scalar_one_or_none()
    if not party:
        abort(404)
    return party


def _stock_bin_or_create(company: str, item_code: str, warehouse: str, for_update: bool = False) -> StockBin:
    """Obtiene o crea un StockBin para item/almacen/compania."""
    query = database.select(StockBin).filter_by(company=company, item_code=item_code, warehouse=warehouse)
    if for_update:
        query = query.with_for_update()
    bin_row = database.session.execute(query).scalar_one_or_none()
    if not bin_row:
        try:
            with database.session.begin_nested():
                bin_row = StockBin(
                    company=company,
                    item_code=item_code,
                    warehouse=warehouse,
                    actual_qty=Decimal("0"),
                    reserved_qty=Decimal("0"),
                    stock_value=Decimal("0"),
                )
                database.session.add(bin_row)
                database.session.flush()
        except IntegrityError:
            # Another transaction may have inserted the unique bin between
            # the SELECT and INSERT. The savepoint keeps the caller's outer
            # transaction usable while the committed row is locked/read.
            retry_query = database.select(StockBin).filter_by(company=company, item_code=item_code, warehouse=warehouse)
            if for_update:
                retry_query = retry_query.with_for_update()
            bin_row = database.session.execute(retry_query).scalar_one_or_none()
            if bin_row is None:
                raise
    return bin_row


def _require_sales_warehouse(company: str, warehouse_code: str) -> None:
    """Require an active warehouse that belongs to the sales document company."""
    warehouse = database.session.execute(database.select(Warehouse).filter_by(code=warehouse_code)).scalar_one_or_none()
    if warehouse is None or warehouse.company != company:
        _raise_posting_error(f"La bodega {warehouse_code} no pertenece a la compañía {company}.")
    if not warehouse.is_active:
        _raise_posting_error(f"La bodega {warehouse_code} está inactiva.")


def _resolve_item_warehouse(item: SalesOrderItem, item_obj: Item | None) -> str:
    """Resuelve el almacen para un item de orden de venta, creando si es necesario."""
    warehouse = item.warehouse
    if warehouse:
        return warehouse
    if not item_obj:
        return ""
    warehouse = item_obj.default_warehouse_id
    if warehouse:
        item.warehouse = warehouse
        database.session.add(item)
        database.session.flush()
    return warehouse or ""


def _item_by_code(item_code: str) -> Item | None:
    """Busca un artículo por su clave primaria histórica o por código."""
    item = database.session.get(Item, item_code)
    if item is not None:
        return item
    return database.session.execute(database.select(Item).filter_by(code=item_code)).scalars().first()


def _base_qty_for_sales_line(item: Any) -> Decimal:
    """Lee la cantidad canónica de una línea de venta en UOM base."""
    try:
        return source_qty_in_base_uom(item)
    except DocumentFlowError as exc:
        raise ValueError(str(exc)) from exc


def _reservation_warehouse_for_delivery_note(dn: DeliveryNote, item: DeliveryNoteItem, item_obj: Item | None) -> str:
    """Obtiene la bodega de la reserva original de una línea entregada."""
    relation = (
        database.session.execute(
            database.select(DocumentRelation)
            .filter_by(
                source_type="sales_order",
                source_id=dn.sales_order_id,
                target_type="delivery_note",
                target_id=dn.id,
                target_item_id=item.id,
                status="active",
            )
            .order_by(DocumentRelation.created.desc())
        )
        .scalars()
        .first()
    )
    if relation and relation.source_item_id:
        source_item = database.session.get(SalesOrderItem, relation.source_item_id)
        if source_item:
            return _resolve_item_warehouse(source_item, item_obj)

    source_item = (
        database.session.execute(
            database.select(SalesOrderItem)
            .filter_by(sales_order_id=dn.sales_order_id, item_code=item.item_code)
            .order_by(SalesOrderItem.created)
        )
        .scalars()
        .first()
    )
    if source_item:
        return _resolve_item_warehouse(source_item, item_obj)
    return item.warehouse or (item_obj.default_warehouse_id if item_obj else None) or ""


def _validate_and_reserve_stock_for_sales_order(so: SalesOrder) -> SalesOrder:
    """Reserva todas las líneas de una OV dentro de una sola transacción.

    La reserva comparte ``StockBin.reserved_qty`` con los demás flujos. El lock
    del documento hace idempotentes las repeticiones; los bins se bloquean en
    orden estable para serializar canales y evitar deadlocks entre órdenes.
    """
    locked_order = _lock_sales_order_for_reservation(so.id)
    if locked_order is None:
        raise ValueError(_("La orden de venta ya no existe."))
    if locked_order.docstatus == 2 or locked_order.status == "closed":
        raise ValueError(_("No se puede reservar inventario para una orden cancelada o cerrada."))
    reservation_status = str(locked_order.stock_reservation_status or "not_reserved")
    if reservation_status == "reserved":
        return locked_order
    if reservation_status == "released":
        raise ValueError(_("La reserva de inventario de esta orden ya fue liberada y no se puede reactivar."))
    if reservation_status != "not_reserved":
        raise ValueError(_("El estado de reserva de la orden de venta no es válido."))

    items = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=locked_order.id)).scalars().all()
    reservations: list[tuple[str, SalesOrderItem, Decimal]] = []
    for item in items:
        item_obj = _item_by_code(item.item_code)
        if item_obj and not item_obj.is_stock_item:
            continue
        warehouse = _resolve_item_warehouse(item, item_obj)
        if not warehouse:
            raise ValueError(
                _("El item %(item_code)s no tiene almacen asignado en la orden de venta.") % {"item_code": item.item_code}
            )
        _require_sales_warehouse(locked_order.company, warehouse)
        reservations.append((warehouse, item, _base_qty_for_sales_line(item)))

    with database.session.begin_nested():
        for warehouse, item, required_qty in sorted(reservations, key=lambda value: (value[1].item_code, value[0])):
            bin_row = _stock_bin_or_create(
                company=locked_order.company,
                item_code=item.item_code,
                warehouse=warehouse,
                for_update=True,
            )
            available = Decimal(str(bin_row.actual_qty or 0)) - Decimal(str(bin_row.reserved_qty or 0))
            if available < required_qty:
                raise InsufficientStockError(item.item_code, warehouse, available, required_qty)
            bin_row.reserved_qty = Decimal(str(bin_row.reserved_qty or 0)) + required_qty
        locked_order.stock_reservation_status = "reserved" if reservations else "not_reserved"
        database.session.flush()
    return locked_order


def reserve_sales_order_stock(order_id: str) -> SalesOrder:
    """Reserva una OV en borrador de manera atómica e idempotente.

    La transacción pertenece al llamador. Si falla una línea, el savepoint
    revierte todas las reservas y permite al llamador revertir también su
    mapeo externo junto con la orden.
    """
    order = _lock_sales_order_for_reservation(str(order_id))
    if order is None:
        raise ValueError(_("La orden de venta no existe."))
    if order.docstatus == 2 or order.status == "closed":
        raise ValueError(_("No se puede reservar inventario para una orden cancelada o cerrada."))
    reservation_status = str(order.stock_reservation_status or "not_reserved")
    if reservation_status == "reserved":
        return order
    if reservation_status == "released":
        raise ValueError(_("La reserva de inventario de esta orden ya fue liberada y no se puede reactivar."))
    if reservation_status != "not_reserved":
        raise ValueError(_("El estado de reserva de la orden de venta no es válido."))
    if order.docstatus != 0:
        raise ValueError(_("Solo se puede reservar inventario para una orden en borrador."))
    return _validate_and_reserve_stock_for_sales_order(order)


def _lock_sales_order_for_reservation(order_id: str) -> SalesOrder | None:
    """Serializa transiciones de reserva y refresca la orden bajo el lock."""
    lock_document_flow_document("sales_order", str(order_id))
    return database.session.execute(
        database.select(SalesOrder)
        .where(SalesOrder.id == order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _release_reservation_for_sales_order(so: SalesOrder) -> None:
    """Libera la reserva de inventario al cancelar una Orden de Venta.

    Idempotente: si la orden est? cerrada o ya cancelada, no altera reservas.
    Evita que una cancelaci?n aprobada tarde (approval engine) consuma reservas
    de otras ?rdenes tras un cierre que ya liber? el remanente.
    """
    locked_order = _lock_sales_order_for_reservation(so.id)
    if locked_order is None:
        return
    so = locked_order
    status = str(getattr(so, "status", "") or "").lower()
    docstatus = int(getattr(so, "docstatus", 0) or 0)
    if status == "closed" or docstatus == 2 or getattr(so, "cancelled_at", None):
        return
    if so.stock_reservation_status != "reserved":
        return
    items = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=so.id)).scalars().all()

    for item in items:
        item_obj = _item_by_code(item.item_code)
        if item_obj and not item_obj.is_stock_item:
            continue

        warehouse = _resolve_item_warehouse(item, item_obj)
        if not warehouse:
            continue
        _require_sales_warehouse(so.company, warehouse)

        bin_row = _stock_bin_or_create(company=so.company, item_code=item.item_code, warehouse=warehouse, for_update=True)
        reserved = Decimal(str(bin_row.reserved_qty or 0))
        release_qty = _reservation_remaining_for_sales_order_line(so, item)
        if reserved < release_qty:
            raise ValueError(
                _("La reserva de %(item_code)s en %(warehouse)s no coincide con el inventario reservado.")
                % {"item_code": item.item_code, "warehouse": warehouse}
            )
        new_reserved = reserved - release_qty
        bin_row.reserved_qty = new_reserved
    so.stock_reservation_status = "released"


def _release_reservation_for_closed_sales_order(so: SalesOrder) -> None:
    """Release only the inventory reservation abandoned by a closed sales order.

    A delivery note has already released its own reservation.  Closing a
    partially fulfilled order must therefore release only the remaining
    delivery balance; subtracting the entire ordered quantity could consume
    reservations belonging to other sales orders for the same stock bin.
    """
    locked_order = _lock_sales_order_for_reservation(so.id)
    if locked_order is None:
        return
    so = locked_order
    if so.stock_reservation_status != "reserved":
        return
    for item in database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=so.id)).scalars():
        delivered_qty = consumed_qty_for_source(
            "sales_order",
            so.id,
            item.id,
            "delivery_note",
            exclude_draft_targets=True,
        )
        release_qty = max(Decimal("0"), _base_qty_for_sales_line(item) - delivered_qty)
        if release_qty <= 0:
            continue
        item_obj = _item_by_code(item.item_code)
        if item_obj and not item_obj.is_stock_item:
            continue
        warehouse = _resolve_item_warehouse(item, item_obj)
        if not warehouse:
            continue
        _require_sales_warehouse(so.company, warehouse)
        bin_row = _stock_bin_or_create(company=so.company, item_code=item.item_code, warehouse=warehouse, for_update=True)
        reserved = Decimal(str(bin_row.reserved_qty or 0))
        if reserved < release_qty:
            raise ValueError(
                _("La reserva de %(item_code)s en %(warehouse)s no coincide con el inventario reservado.")
                % {"item_code": item.item_code, "warehouse": warehouse}
            )
        bin_row.reserved_qty = reserved - release_qty
    so.stock_reservation_status = "released"


def _reservation_remaining_for_sales_order_line(so: SalesOrder, item: SalesOrderItem) -> Decimal:
    """Return the undelivered quantity that still belongs to this order."""
    delivered = consumed_qty_for_source("sales_order", so.id, item.id, "delivery_note", exclude_draft_targets=True)
    return max(Decimal("0"), _base_qty_for_sales_line(item) - delivered)


def _release_reservation_for_delivery_note(dn: DeliveryNote) -> None:
    """Libera reserva al aprobar una Nota de Entrega vinculada a una OV.

    Es idempotente: si la liberacion ya ocurrio (``reservation_released``)
    no resta la cantidad nuevamente, evitando corromper ``reserved_qty`` en
    reintentos o dobles llamadas.
    """
    if dn.docstatus != 1:
        return
    if not dn.sales_order_id:
        return
    if dn.is_return:
        return
    if getattr(dn, "reservation_released", False):
        return

    source_order = _lock_sales_order_for_reservation(dn.sales_order_id)
    if source_order is None or source_order.stock_reservation_status != "reserved":
        return
    items = database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=dn.id)).scalars().all()

    for item in items:
        item_obj = _item_by_code(item.item_code)
        if item_obj and not item_obj.is_stock_item:
            continue

        warehouse = _reservation_warehouse_for_delivery_note(dn, item, item_obj)
        if not warehouse:
            continue

        bin_row = _stock_bin_or_create(company=dn.company, item_code=item.item_code, warehouse=warehouse, for_update=True)
        reserved = Decimal(str(bin_row.reserved_qty or 0))
        new_reserved = max(Decimal("0"), reserved - _base_qty_for_sales_line(item))
        bin_row.reserved_qty = new_reserved
    dn.reservation_released = True


def _restore_reservation_for_delivery_note(dn: DeliveryNote) -> None:
    """Restaura reserva al cancelar una Nota de Entrega vinculada a una OV.

    Incrementa ``reserved_qty`` sumando ``item.qty`` al valor actual.
    No sobrescribe: lee el valor vigente y le suma la cantidad liberada.
    """
    if not dn.sales_order_id:
        return
    if dn.is_return:
        return
    # Si la orden está cerrada, su reserva ya se liberó con el cierre:
    # restaurarla crearía una reserva fantasma (#1820).
    source_order = _lock_sales_order_for_reservation(dn.sales_order_id)
    if source_order is not None and source_order.status == "closed":
        return
    if source_order is None or source_order.stock_reservation_status != "reserved":
        return

    items = database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=dn.id)).scalars().all()

    for item in items:
        item_obj = _item_by_code(item.item_code)
        if item_obj and not item_obj.is_stock_item:
            continue

        warehouse = _reservation_warehouse_for_delivery_note(dn, item, item_obj)
        if not warehouse:
            continue

        bin_row = _stock_bin_or_create(company=dn.company, item_code=item.item_code, warehouse=warehouse, for_update=True)
        reserved = Decimal(str(bin_row.reserved_qty or 0))
        bin_row.reserved_qty = reserved + _base_qty_for_sales_line(item)
    dn.reservation_released = False


def _upsert_customer_company_settings_from_request(customer_id: str, form: dict) -> None:
    """Actualiza la configuracion de compania para un cliente desde el formulario."""
    upsert_party_company_settings_rows(customer_id, "customer", form)


def _capture_sales_state(registro: Any) -> dict[str, Any]:
    """CROSS-01: Captura estado de documento de ventas para auditoría."""
    state = {
        "customer_id": getattr(registro, "customer_id", None),
        "company": getattr(registro, "company", None),
        "posting_date": str(getattr(registro, "posting_date", "")),
        "total": str(getattr(registro, "total", "")),
        "remarks": getattr(registro, "remarks", None),
        "update_inventory": getattr(registro, "update_inventory", None),
        "defer_delivery": getattr(registro, "defer_delivery", None),
    }

    from cacao_accounting.database import (
        SalesRequest,
        SalesRequestItem,
        SalesQuotation,
        SalesQuotationItem,
        SalesOrder,
        SalesOrderItem,
        DeliveryNote,
        DeliveryNoteItem,
        SalesInvoice,
        SalesInvoiceItem,
    )

    mapping = {
        SalesRequest: (SalesRequestItem, "sales_request_id"),
        SalesQuotation: (SalesQuotationItem, "sales_quotation_id"),
        SalesOrder: (SalesOrderItem, "sales_order_id"),
        DeliveryNote: (DeliveryNoteItem, "delivery_note_id"),
        SalesInvoice: (SalesInvoiceItem, "sales_invoice_id"),
    }

    cls = type(registro)
    if cls in mapping:
        item_cls, fk_name = mapping[cls]
        from cacao_accounting.audit_trail_service import capture_lines_snapshot

        state["items"] = capture_lines_snapshot(registro, item_cls, fk_name)

    return state


def _authorized_companies(access_modules: tuple[str, ...]) -> set[str]:
    """Return companies the current user may consult in the given modules."""
    companies: set[str] = set()
    for module in access_modules:
        companies.update(companias_autorizadas_por_accion(module, "consultar"))
    return companies


def _apply_company_scope(base_query: Any, model: Any, access_modules: tuple[str, ...]) -> Any:
    """Apply the requested or authorized company scope to a list query."""
    if not hasattr(model, "company"):
        return base_query
    company = request.args.get("company")
    if company:
        exige_acceso_compania_cualquiera(access_modules, company, "consultar")
        return base_query.filter(model.company == company)
    if getattr(current_user, "classification", None) == "admin" and is_desktop_mode():
        return base_query
    companies = _authorized_companies(access_modules)
    return base_query.where(model.company.in_(companies)) if companies else base_query.where(database.false())


def _period_company_for_query(access_modules: tuple[str, ...]) -> str | None:
    """Resolve the sole authorized company across every module of the query.

    El listado de entregas autoriza Ventas e Inventario a la vez. Elegir la
    compañía del primer módulo con una sola concesión aplicaba un filtro de
    período que contradecía el alcance combinado: por ejemplo, A para Ventas y
    B para Inventario terminaba mostrando solo A (#2110). Solo se inyecta una
    compañía cuando la unión de concesiones tiene exactamente una.
    """
    period_company = request.args.get("company")
    if period_company:
        return period_company
    if getattr(current_user, "classification", None) == "admin" and is_desktop_mode():
        return None
    authorized_companies: set[str] = set()
    has_read_access = False
    for module in access_modules:
        module_id = obtener_id_modulo_por_nombre(module)
        permissions = Permisos(modulo=module_id, usuario=current_user.id)
        if not permissions.consultar:
            continue
        has_read_access = True
        authorized_companies.update(permissions.obtener_companias_autorizadas())
    if has_read_access and len(authorized_companies) == 1:
        return next(iter(authorized_companies))
    return period_company


def _apply_period_scope(base_query: Any, model: Any, access_modules: tuple[str, ...]) -> Any:
    """Apply accounting period filters when the model supports posting dates."""
    from cacao_accounting.list_filters import apply_period_filter, require_period_company

    if not hasattr(model, "posting_date"):
        return base_query
    period_from = request.args.get("accounting_period_from") or request.args.get("period_from")
    period_to = request.args.get("accounting_period_to") or request.args.get("period_to")
    period_company = _period_company_for_query(access_modules)
    if not (period_from or period_to or period_company):
        return base_query
    return apply_period_filter(
        base_query,
        model,
        require_period_company(access_modules, current_user=current_user, default_company=period_company),
        period_from,
        period_to,
        default_when_missing=True,
    )


def _paginate_list(model, search_fields, query=None, *, include_status: bool = True, access_modules=("sales",)):
    """Pagina un listado aplicando los filtros GET comunes."""
    from cacao_accounting.list_filters import attach_period_picker

    base_query = query if query is not None else database.select(model)
    base_query = _apply_company_scope(base_query, model, access_modules)
    base_query = _apply_period_scope(base_query, model, access_modules)
    filtered_query = apply_list_filters(base_query, model, search_fields, include_status=include_status)
    paginated = database.paginate(
        filtered_query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    attach_period_picker(paginated, model, access_modules, current_user=current_user)
    return paginated


def _require_delivery_note_access(document: DeliveryNote, action: str = "consultar") -> None:
    """Require Sales read access or Inventory write access for a delivery note."""
    if not document.company:
        abort(404)
    if action == "consultar":
        exige_acceso_compania_cualquiera(("sales", "inventory"), str(document.company), action)
        return
    exige_acceso_compania("inventory", str(document.company), action)


def _can_manage_delivery_notes() -> bool:
    """Return whether the user can create delivery notes.

    #2052: la creación de remisiones es responsabilidad de Inventario. El
    permiso ``inventory.crear`` es suficiente y no se exige ``sales.crear``;
    Ventas conserva la orden y la información comercial.
    """
    module_id = obtener_id_modulo_por_nombre("inventory")
    inventory = Permisos(modulo=module_id, usuario=current_user.id)
    return bool(inventory.crear)


def _require_sales_document_access(document: Any, action: str = "consultar") -> None:
    """Require granular company access for an O2C document.

    Shares the company-scope check used by the submit/cancel routes so that
    detail, edit and duplicate endpoints cannot read or mutate documents of
    companies outside the user's authorized books.

    Args:
        document: Operational sales document carrying a ``company`` attribute.
        action: Granular action ("consultar", "crear", "editar", "autorizar").

    Raises:
        HTTPException: ``404`` for documents without a company or ``403``
            when the current user lacks access to the document company.
    """
    company = getattr(document, "company", None)
    if not company:
        abort(404)
    exige_acceso_compania("sales", str(company), action)


def _handle_cliente_create(
    form: dict,
    selected_company: str | None,
    company_choices: list,
    formulario: Any,
    titulo: str,
):
    """Maneja la creacion de un nuevo cliente desde el formulario POST."""
    try:
        cliente = Party(
            code=str(ULID()),
            is_customer=True,
            name=validated_party_name(form),
            comercial_name=form.get("comercial_name"),
            tax_id=validated_party_tax_id(form),
            fiscal_name=form.get("fiscal_name"),
            is_active=form.get("is_active") is not None,
        )
        database.session.add(cliente)
        apply_party_group(cliente, form.get("party_group_id") or None, role="customer")
        apply_party_profile(cliente, form)
        database.session.flush()
        cliente.code = generate_party_code(cliente.id, form.get("company"), "customer")
        _upsert_customer_company_settings_from_request(cliente.id, form)
        database.session.commit()
        invalidate_cache("smart-select-master-data")
        return redirect("/sales/customer/list")
    except ValueError as exc:
        database.session.rollback()
        company_settings_rows = draft_party_company_settings_rows("customer", form)
        flash_error(exc)
    return render_template(
        VENTAS_CLIENTE_NUEVO_TEMPLATE,
        form=formulario,
        titulo=titulo,
        company_choices=company_choices,
        selected_company=selected_company,
        company_settings_rows=company_settings_rows,
        company_scope_module="sales",
        company_scope_action="crear",
        group_label=party_group_label(form.get("party_group_id") or None),
    )


def _handle_cliente_update(
    cliente: Party,
    form: dict,
    selected_company: str | None,
    company_choices: list,
    formulario: Any,
    titulo: str,
):
    """Maneja la actualizacion de un cliente existente desde el formulario POST."""
    try:
        cliente.name = validated_party_name(form)
        cliente.comercial_name = form.get("comercial_name") or None
        cliente.tax_id = validated_party_tax_id(form, exclude_party_id=cliente.id)
        cliente.fiscal_name = form.get("fiscal_name")
        cliente.is_active = form.get("is_active") is not None
        apply_party_group(cliente, form.get("party_group_id") or None, role="customer")
        apply_party_profile(cliente, form)
        _upsert_customer_company_settings_from_request(cliente.id, form)
        database.session.commit()
        invalidate_cache("smart-select-master-data")
        flash(_("Cliente actualizado correctamente."), "success")
        return redirect(url_for(_ENDPOINT_CLIENTE, customer_id=cliente.id))
    except ValueError as exc:
        database.session.rollback()
        company_settings_rows = draft_party_company_settings_rows("customer", form)
        flash_error(exc)
    return render_template(
        VENTAS_CLIENTE_NUEVO_TEMPLATE,
        form=formulario,
        titulo=titulo,
        edit=True,
        registro=cliente,
        company_choices=company_choices,
        selected_company=selected_company,
        company_settings_rows=company_settings_rows,
        company_scope_module="sales",
        company_scope_action="editar",
        group_label=party_group_label(cliente.party_group_id),
    )


def _handle_sales_request_update(registro: SalesRequest, form: dict, endpoint: str, request_id: str):
    """Maneja la actualizacion de un pedido de venta desde el formulario POST."""
    if not check_document_version(registro, form.get("version")):
        return redirect(url_for(endpoint, request_id=request_id))
    before_state = _capture_sales_state(registro)
    revert_relations_for_target("sales_request", registro.id, reason="draft_edited")
    refresh_source_caches_for_target("sales_request", registro.id)
    customer_id = form.get("customer_id") or None
    try:
        customer = _validated_customer(customer_id, registro.company)
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(endpoint, request_id=request_id))
    registro.customer_id = customer_id
    registro.customer_name = customer.name if customer else None
    requested_company = form.get("company") or registro.company
    if requested_company != registro.company:
        database.session.rollback()
        flash(str(DOCUMENT_COMPANY_IMMUTABLE_MSG), "danger")
        return redirect(url_for(endpoint, request_id=request_id))
    try:
        registro.posting_date = _parse_date(form.get("posting_date"))
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(endpoint, request_id=request_id))
    registro.remarks = form.get("remarks")
    for item in database.session.execute(database.select(SalesRequestItem).filter_by(sales_request_id=registro.id)).scalars():
        database.session.delete(item)
    try:
        _total_qty, total = _save_sales_request_items(registro.id)
        _set_sales_document_totals(registro, total)
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(endpoint, request_id=request_id))
    after_state = _capture_sales_state(registro)
    log_update(registro, before=before_state, after=after_state)
    if not commit_document_edit():
        return redirect(url_for(endpoint, request_id=request_id))
    flash(_("Pedido de venta actualizado correctamente."), "success")
    return redirect(url_for(endpoint, request_id=request_id))


def _handle_sales_order_update(registro: SalesOrder, form: dict, endpoint: str, order_id: str):
    """Maneja la actualizacion de una orden de venta desde el formulario POST."""
    if not check_document_version(registro, form.get("version")):
        return redirect(url_for(endpoint, order_id=order_id))
    before_state = _capture_sales_state(registro)
    revert_relations_for_target("sales_order", registro.id, reason="draft_edited")
    refresh_source_caches_for_target("sales_order", registro.id)
    customer_id = form.get("customer_id") or None
    try:
        customer = _validated_customer(customer_id, registro.company)
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(endpoint, order_id=order_id))
    registro.customer_id = customer_id
    registro.customer_name = customer.name if customer else None
    requested_company = form.get("company") or registro.company
    if requested_company != registro.company:
        database.session.rollback()
        flash(str(DOCUMENT_COMPANY_IMMUTABLE_MSG), "danger")
        return redirect(url_for(endpoint, order_id=order_id))
    try:
        registro.posting_date = _parse_date(form.get("posting_date"))
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(endpoint, order_id=order_id))
    registro.remarks = form.get("remarks")
    for item in database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=registro.id)).scalars():
        database.session.delete(item)
    try:
        _total_qty, total = _save_sales_order_items(registro.id)
        _set_sales_document_totals(registro, total)
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(endpoint, order_id=order_id))
    after_state = _capture_sales_state(registro)
    log_update(registro, before=before_state, after=after_state)
    if not commit_document_edit():
        return redirect(url_for(endpoint, order_id=order_id))
    flash(_("Orden de venta actualizada correctamente."), "success")
    return redirect(url_for(endpoint, order_id=order_id))


def _form_decimal(field_name: str, default: str = "0", values: Mapping[str, Any] | None = None) -> Decimal:
    """Convierte un valor de formulario a Decimal finito."""
    value = (values if values is not None else request.form).get(field_name)
    raw_value = value if value not in (None, "") else default
    return coerce_decimal(raw_value, field_name)


def _line_amount(index: int) -> Decimal:
    """Calcula el monto de una línea con datos confiables del servidor."""
    return _form_decimal(f"qty_{index}", "1") * _form_decimal(f"rate_{index}", "0")


def _sales_source_line_reference(index: int, values: Mapping[str, Any] | None = None) -> tuple[str, str, str] | None:
    """Read and validate the optional source-line reference from the form."""
    form = values if values is not None else request.form
    source_values = (
        form.get(f"source_type_{index}"),
        form.get(f"source_id_{index}"),
        form.get(f"source_item_id_{index}"),
    )
    if not any(source_values):
        return None
    if not all(source_values):
        raise DocumentFlowError(_("La referencia de documento fuente está incompleta."), 400)
    return cast(tuple[str, str, str], source_values)


def _sales_source_line_model(source_type: str) -> tuple[type[Any], str]:
    """Return the item model and foreign-key field for a sales source type."""
    models = {
        "sales_request": (SalesRequestItem, "sales_request_id"),
        "sales_quotation": (SalesQuotationItem, "sales_quotation_id"),
        "sales_order": (SalesOrderItem, "sales_order_id"),
        "delivery_note": (DeliveryNoteItem, "delivery_note_id"),
        "sales_invoice": (SalesInvoiceItem, "sales_invoice_id"),
    }
    model_data = models.get(source_type)
    if model_data is None:
        raise DocumentFlowError(_("El tipo de documento fuente no es válido para ventas."), 400)
    return model_data


def _source_line_rate(index: int, submitted_rate: Decimal, values: Mapping[str, Any] | None = None) -> Decimal:
    """Return the immutable source-line rate instead of trusting form data."""
    source_reference = _sales_source_line_reference(index, values)
    if source_reference is None:
        return submitted_rate
    source_type, source_id, source_item_id = source_reference
    model, document_id_field = _sales_source_line_model(source_type)
    source_item: Any = database.session.get(model, source_item_id)
    if source_item is None or getattr(source_item, document_id_field) != source_id:
        raise DocumentFlowError(_("La línea de documento fuente no existe o no corresponde al documento indicado."), 400)
    return Decimal(str(source_item.rate or "0"))


def _source_line_discount(
    index: int, gross_amount: Decimal, currency: str, values: Mapping[str, Any] | None = None
) -> tuple[Decimal | None, Decimal | None, Decimal] | None:
    """Resolve a discount inherited from a sales source line, when available."""
    form = values if values is not None else request.form
    source_type = form.get(f"source_type_{index}")
    source_id = form.get(f"source_id_{index}")
    source_item_id = form.get(f"source_item_id_{index}")
    if not source_type or not source_id or not source_item_id:
        return None
    try:
        model_data = _sales_source_line_model(source_type)
    except DocumentFlowError:
        return None
    source_item: Any = database.session.get(model_data[0], source_item_id)
    if source_item is None or getattr(source_item, model_data[1]) != source_id:
        return None
    percentage = Decimal(str(getattr(source_item, "discount_percentage", None) or "0"))
    from cacao_accounting.currency_precision import quantize_currency_amount

    if percentage:
        amount = quantize_currency_amount(gross_amount * percentage / Decimal("100"), currency)
    else:
        source_gross = Decimal(str(source_item.qty or "0")) * Decimal(str(source_item.rate or "0"))
        stored_discount = getattr(source_item, "discount_amount", None)
        if stored_discount is None and source_type == "delivery_note":
            stored_discount = source_gross - Decimal(str(source_item.amount or "0"))
        amount = (
            quantize_currency_amount(gross_amount * Decimal(str(stored_discount or "0")) / source_gross, currency)
            if source_gross
            else Decimal("0")
        )
    return percentage or None, amount or None, gross_amount - amount


def _form_line_discount(
    index: int, gross_amount: Decimal, currency: str, values: Mapping[str, Any] | None = None
) -> tuple[Decimal | None, Decimal | None, Decimal]:
    """Validate and calculate a discount entered directly in the form."""
    percentage = _form_decimal(f"discount_percentage_{index}", "0", values)
    amount = _form_decimal(f"discount_amount_{index}", "0", values)
    if percentage < 0 or percentage > 100 or amount < 0:
        raise ValueError(_("El descuento de línea debe estar entre 0% y 100% y no puede ser negativo."))
    if percentage and amount:
        raise ValueError(str(_MUTUALLY_EXCLUSIVE_DISCOUNT_ERROR))
    if percentage:
        from cacao_accounting.currency_precision import quantize_currency_amount

        amount = quantize_currency_amount(gross_amount * percentage / Decimal("100"), currency)
    if amount > gross_amount:
        raise ValueError(_("El descuento de línea no puede exceder el importe bruto."))
    return percentage or None, amount or None, gross_amount - amount


def _line_discount(
    index: int, gross_amount: Decimal, currency: str, values: Mapping[str, Any] | None = None
) -> tuple[Decimal | None, Decimal | None, Decimal]:
    """Resolve a valid line discount and return percentage, amount and net amount."""
    from cacao_accounting.currency_precision import quantize_currency_amount

    gross_amount = quantize_currency_amount(gross_amount, currency)
    discount = _source_line_discount(index, gross_amount, currency, values) or _form_line_discount(
        index, gross_amount, currency, values
    )
    percentage, amount, net = discount
    if amount is not None:
        amount = quantize_currency_amount(amount, currency)
        net = gross_amount - amount
    return percentage, amount, quantize_currency_amount(net, currency)


def validate_sales_quotation_expiry(quotation: SalesQuotation, conversion_date: date | None) -> None:
    """Reject conversion after a quotation's inclusive validity date."""
    if conversion_date is None:
        raise ValueError(_("La fecha de conversión es obligatoria."))
    if quotation.valid_until and conversion_date > quotation.valid_until:
        raise ValueError(_("No se puede convertir una cotización vencida."))


def _create_line_relation(
    index: int,
    target_type: str,
    target_id: str,
    target_item_id: str,
    qty: Decimal,
    uom: str | None,
    rate: Decimal,
    amount: Decimal,
    values: Mapping[str, Any] | None = None,
) -> None:
    """Crea relacion documental para una linea importada desde un origen."""
    form = values if values is not None else request.form
    source_type = form.get(f"source_type_{index}")
    source_id = form.get(f"source_id_{index}")
    source_item_id = form.get(f"source_item_id_{index}")
    if not (source_type and source_id and source_item_id):
        return
    create_document_relation(
        source_type=source_type,
        source_id=source_id,
        source_item_id=source_item_id,
        target_type=target_type,
        target_id=target_id,
        target_item_id=target_item_id,
        qty=qty,
        uom=uom,
        rate=rate,
        amount=amount,
    )


def _save_sales_order_items(order_id: str) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una orden de venta desde el formulario."""
    order = database.session.get(SalesOrder, order_id)
    if order is None:
        raise ValueError(_("La orden de venta no existe."))
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    seen_item_codes: set[str] = set()
    for i, item_code in form_line_items(request.form, "item_code"):
        if item_code.strip():
            if item_code in seen_item_codes:
                raise DocumentFlowError(_msg_item_repetido(item_code), 400)
            seen_item_codes.add(item_code)
            qty = _form_decimal(f"qty_{i}", "1")
            _require_positive_qty(item_code, qty)
            rate = _source_line_rate(i, _form_decimal(f"rate_{i}", "0"))
            discount_percentage, discount_amount, amount = _line_discount(i, qty * rate, order.transaction_currency)
            uom = request.form.get(f"uom_{i}") or None
            item_obj = _require_sale_item(item_code)
            _validate_sales_catalog_rate(order, i, item_code, qty, uom, rate)
            qty_in_base_uom = convert_item_qty(item_code, qty, uom or item_obj.default_uom, item_obj.default_uom)
            warehouse = (
                request.form.get(f"warehouse_{i}")
                or request.form.get("warehouse")
                or request.form.get("from_warehouse")
                or request.form.get("to_warehouse")
                or None
            )
            if warehouse:
                _require_sales_warehouse(order.company, warehouse)
            linea = SalesOrderItem(
                sales_order_id=order_id,
                item_code=item_code,
                item_name=request.form.get(f"item_name_{i}", ""),
                description=request.form.get(f"description_{i}"),
                qty=qty,
                uom=uom,
                qty_in_base_uom=qty_in_base_uom,
                rate=rate,
                amount=amount,
                discount_percentage=discount_percentage,
                discount_amount=discount_amount,
                warehouse=warehouse,
            )
            database.session.add(linea)
            database.session.flush()
            _create_line_relation(i, "sales_order", order_id, linea.id, qty, uom, rate, amount)
            total_qty += qty
            total += amount
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _save_sales_request_items(request_id: str, values: Mapping[str, Any] | None = None) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de un pedido de venta desde el formulario."""
    sales_request = database.session.get(SalesRequest, request_id)
    if sales_request is None:
        raise ValueError(_("El pedido de venta no existe."))
    from cacao_accounting.currency_precision import quantize_currency_amount

    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    seen_item_codes: set[str] = set()
    form = values if values is not None else request.form
    for i, item_code in form_line_items(form, "item_code"):
        if item_code.strip():
            if item_code in seen_item_codes:
                raise DocumentFlowError(_msg_item_repetido(item_code), 400)
            seen_item_codes.add(item_code)
            qty = _form_decimal(f"qty_{i}", "1", form)
            _require_positive_qty(item_code, qty)
            _require_sale_item(item_code)
            rate = _source_line_rate(i, _form_decimal(f"rate_{i}", "0", form), form)
            discount_percentage, discount_amount, amount = _line_discount(
                i, qty * rate, sales_request.transaction_currency, form
            )
            amount = quantize_currency_amount(amount, sales_request.transaction_currency)
            if discount_amount is not None:
                discount_amount = quantize_currency_amount(discount_amount, sales_request.transaction_currency)
            uom = form.get(f"uom_{i}") or None
            _validate_sales_catalog_rate(sales_request, i, item_code, qty, uom, rate, form)
            linea = SalesRequestItem(
                sales_request_id=request_id,
                item_code=item_code,
                item_name=form.get(f"item_name_{i}", ""),
                description=form.get(f"description_{i}"),
                qty=qty,
                uom=uom,
                rate=rate,
                amount=amount,
                discount_percentage=discount_percentage,
                discount_amount=discount_amount,
            )
            linea.qty_in_base_uom = qty_in_base_uom(item_code, qty, uom)
            database.session.add(linea)
            database.session.flush()
            _create_line_relation(i, "sales_request", request_id, linea.id, qty, uom, rate, amount)
            total_qty += qty
            total += amount
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _save_sales_quotation_items(quotation_id: str) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una cotización de venta desde el formulario."""
    quotation = database.session.get(SalesQuotation, quotation_id)
    if quotation is None:
        raise ValueError(_("La cotización de venta no existe."))
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    seen_item_codes: set[str] = set()
    for i, item_code in form_line_items(request.form, "item_code"):
        if item_code.strip():
            if item_code in seen_item_codes:
                raise DocumentFlowError(_msg_item_repetido(item_code), 400)
            seen_item_codes.add(item_code)
            qty = _form_decimal(f"qty_{i}", "1")
            _require_positive_qty(item_code, qty)
            _require_sale_item(item_code)
            rate = _source_line_rate(i, _form_decimal(f"rate_{i}", "0"))
            discount_percentage, discount_amount, amount = _line_discount(i, qty * rate, quotation.transaction_currency)
            uom = request.form.get(f"uom_{i}") or None
            _validate_sales_catalog_rate(quotation, i, item_code, qty, uom, rate)
            linea = SalesQuotationItem(
                sales_quotation_id=quotation_id,
                item_code=item_code,
                item_name=request.form.get(f"item_name_{i}", ""),
                description=request.form.get(f"description_{i}"),
                qty=qty,
                uom=uom,
                rate=rate,
                amount=amount,
                discount_percentage=discount_percentage,
                discount_amount=discount_amount,
            )
            linea.qty_in_base_uom = qty_in_base_uom(item_code, qty, uom)
            database.session.add(linea)
            database.session.flush()
            _create_line_relation(i, "sales_quotation", quotation_id, linea.id, qty, uom, rate, amount)
            total_qty += qty
            total += amount
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _save_delivery_note_items(note_id: str, values: Mapping[str, Any] | None = None) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una nota de entrega desde el formulario."""
    delivery_note = database.session.get(DeliveryNote, note_id)
    if delivery_note is None:
        raise ValueError(_("La nota de entrega no existe."))
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    seen_item_codes: set[str] = set()
    form = values if values is not None else request.form
    for i, item_code in form_line_items(form, "item_code"):
        if item_code.strip():
            if item_code in seen_item_codes:
                raise DocumentFlowError(_msg_item_repetido(item_code), 400)
            seen_item_codes.add(item_code)
            qty = _form_decimal(f"qty_{i}", "1", form)
            _require_positive_qty(item_code, qty)
            _require_sale_item(item_code)
            rate = _source_line_rate(i, _form_decimal(f"rate_{i}", "0", form), form)
            discount_percentage, discount_amount, amount = _line_discount(
                i, qty * rate, delivery_note.transaction_currency, form
            )
            uom = form.get(f"uom_{i}") or None
            _validate_sales_catalog_rate(delivery_note, i, item_code, qty, uom, rate, form)
            warehouse = form.get("from_warehouse") or form.get("warehouse") or form.get(f"warehouse_{i}") or None
            if not warehouse:
                raise DocumentFlowError(
                    _("El item %(item_code)s requiere un almacén de origen.") % {"item_code": item_code}, 400
                )
            linea = DeliveryNoteItem(
                delivery_note_id=note_id,
                item_code=item_code,
                item_name=form.get(f"item_name_{i}", ""),
                description=form.get(f"description_{i}"),
                qty=qty,
                uom=uom,
                rate=rate,
                amount=amount,
                discount_percentage=discount_percentage,
                discount_amount=discount_amount,
                warehouse=warehouse,
                batch_id=form.get(f"batch_id_{i}") or None,
                serial_no=form.get(f"serial_no_{i}") or None,
            )
            linea.qty_in_base_uom = qty_in_base_uom(item_code, qty, uom)
            database.session.add(linea)
            database.session.flush()
            _create_line_relation(i, "delivery_note", note_id, linea.id, qty, uom, rate, amount, values=form)
            total_qty += qty
            total += amount
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _save_sales_invoice_items(invoice_id: str, values: Mapping[str, Any] | None = None) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una factura de venta desde el formulario.

    El mismo artículo puede aparecer en varias líneas cuando cada una proviene
    de una remisión distinta: la relación documental es por línea y la
    consolidación multi-remisión debe conservar ambos vínculos. Se sigue
    rechazando la repetición de la misma línea de origen (o del mismo artículo
    sin origen).
    """
    invoice = database.session.get(SalesInvoice, invoice_id)
    if invoice is None:
        raise ValueError(_("La factura de venta no existe."))
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    seen_line_keys: set[tuple[str, str, str, str]] = set()
    form = values if values is not None else request.form
    for i, item_code in form_line_items(form, "item_code"):
        if item_code.strip():
            line_key = (
                item_code,
                str(form.get(f"source_type_{i}") or ""),
                str(form.get(f"source_id_{i}") or ""),
                str(form.get(f"source_item_id_{i}") or ""),
            )
            if line_key in seen_line_keys:
                raise DocumentFlowError(_msg_item_repetido(item_code), 400)
            seen_line_keys.add(line_key)
            qty = _form_decimal(f"qty_{i}", "1", form)
            _require_positive_qty(item_code, qty)
            _require_sale_item(item_code)
            rate = _source_line_rate(i, _form_decimal(f"rate_{i}", "0", form), form)
            discount_percentage, discount_amount, amount = _line_discount(i, qty * rate, invoice.transaction_currency, form)
            uom = form.get(f"uom_{i}") or None
            _validate_sales_catalog_rate(invoice, i, item_code, qty, uom, rate, form)
            warehouse = (
                form.get("warehouse")
                or form.get("from_warehouse")
                or form.get("to_warehouse")
                or form.get(f"warehouse_{i}")
                or None
            )
            linea = SalesInvoiceItem(
                sales_invoice_id=invoice_id,
                item_code=item_code,
                item_name=form.get(f"item_name_{i}", ""),
                description=form.get(f"description_{i}"),
                qty=qty,
                uom=uom,
                rate=rate,
                amount=amount,
                discount_percentage=discount_percentage,
                discount_amount=discount_amount,
                warehouse=warehouse,
                batch_id=form.get(f"batch_id_{i}") or None,
                serial_no=form.get(f"serial_no_{i}") or None,
            )
            linea.qty_in_base_uom = qty_in_base_uom(item_code, qty, uom)
            database.session.add(linea)
            database.session.flush()
            _create_line_relation(i, "sales_invoice", invoice_id, linea.id, qty, uom, rate, amount, values=form)
            total_qty += qty
            total += amount
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _invoice_has_active_delivery_source(invoice: SalesInvoice) -> bool:
    """Indica si las líneas de la factura ya consumen una DN aprobada."""
    source_delivery = (
        database.session.execute(
            database.select(DocumentRelation.id)
            .join(DeliveryNote, DeliveryNote.id == DocumentRelation.source_id)
            .where(
                DocumentRelation.source_type == "delivery_note",
                DocumentRelation.target_type == "sales_invoice",
                DocumentRelation.target_id == invoice.id,
                DocumentRelation.status == "active",
                DeliveryNote.docstatus == 1,
                or_(DocumentRelation.company.is_(None), DocumentRelation.company == invoice.company),
            )
        )
        .scalars()
        .first()
    )
    return source_delivery is not None


def _link_delivery_note_to_invoice(
    invoice: SalesInvoice,
    dn: DeliveryNote,
    delivery_links: list[tuple[SalesInvoiceItem, DeliveryNoteItem]],
) -> None:
    """Marca la DN como hija automática de la factura mediante sus líneas.

    La relación conserva la cantidad realmente despachada por la DN, no la
    cantidad total de la línea, para que el saldo pendiente de una entrega
    parcial siga siendo recuperable.
    """
    for si_item, dn_item in delivery_links:
        create_document_relation(
            source_type="delivery_note",
            source_id=dn.id,
            source_item_id=dn_item.id,
            target_type="sales_invoice",
            target_id=invoice.id,
            target_item_id=si_item.id,
            qty=dn_item.qty,
            uom=dn_item.uom,
            qty_in_base_uom=dn_item.qty_in_base_uom,
            rate=dn_item.rate or Decimal("0"),
            amount=dn_item.amount or Decimal("0"),
            relation_type="invoice_delivery_note",
        )


def _delivery_note_currency(invoice: SalesInvoice) -> str:
    """Resuelve la moneda base exigida por la DN derivada de la factura."""
    if not invoice.transaction_currency:
        raise PostingError(
            _("La factura origen no tiene moneda transaccional explicita; no se puede derivar la Nota de Entrega.")
        )
    if invoice.base_currency:
        return invoice.base_currency
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency

    base_currency = company_functional_currency(invoice.company)
    if not base_currency:
        raise PostingError(
            _("La compañía de la factura no tiene moneda funcional configurada; no se puede derivar la Nota de Entrega.")
        )
    return base_currency


def _is_stock_invoice_line(si_item: SalesInvoiceItem) -> bool:
    """Indica si una línea de factura requiere movimiento físico de inventario.

    Un artículo desconocido se conserva como inventariable para no perder su
    movimiento; solo se excluyen los servicios declarados explícitamente.
    """
    item_obj = _item_by_code(si_item.item_code)
    if item_obj is None:
        return True
    return bool(getattr(item_obj, "is_stock_item", True))


@dataclass(frozen=True)
class SalesStockRequirement:
    """Faltante de inventario detectado en una factura pendiente de entrega."""

    item_code: str
    warehouse: str
    required: Decimal
    available: Decimal


def _quantity_text(value: Decimal) -> str:
    """Presenta una cantidad decimal sin ceros fraccionarios innecesarios."""
    normalized = value.normalize()
    if normalized == normalized.to_integral():
        return str(normalized.quantize(Decimal("1")))
    return format(normalized, "f")


def _invoice_item_base_qty(item: SalesInvoiceItem) -> Decimal:
    """Cantidad de la línea en la UOM base del artículo."""
    raw = item.qty_in_base_uom if item.qty_in_base_uom is not None else item.qty
    return Decimal(str(raw or 0))


def _invoice_item_warehouse(item: SalesInvoiceItem) -> str | None:
    """Resuelve la bodega de la línea con la misma regla usada al entregar."""
    if item.warehouse:
        return item.warehouse
    item_obj = _item_by_code(item.item_code)
    return item_obj.default_warehouse_id if item_obj else None


def _posted_delivery_relations(invoice: SalesInvoice) -> list[DocumentRelation]:
    """Relaciones DN→factura cuyo documento de entrega ya está aprobado."""
    return list(
        database.session.execute(
            database.select(DocumentRelation)
            .join(DeliveryNote, DeliveryNote.id == DocumentRelation.source_id)
            .where(
                DocumentRelation.source_type == "delivery_note",
                DocumentRelation.target_type == "sales_invoice",
                DocumentRelation.target_id == invoice.id,
                DocumentRelation.status == "active",
                DeliveryNote.docstatus == 1,
                or_(DocumentRelation.company.is_(None), DocumentRelation.company == invoice.company),
            )
        )
        .scalars()
        .all()
    )


def _relation_base_qty(relation: DocumentRelation) -> Decimal:
    """Cantidad consumida por una relación en UOM base, tolerando legado."""
    raw = relation.qty_in_base_uom if relation.qty_in_base_uom is not None else relation.qty
    return Decimal(str(raw or 0))


def _delivered_base_qty_for_line(
    item: SalesInvoiceItem,
    relations: Sequence[DocumentRelation],
) -> Decimal:
    """Cantidad ya entregada de una línea por notas de entrega aprobadas."""
    line_relations = [relation for relation in relations if relation.target_item_id == item.id]
    if line_relations:
        return sum((_relation_base_qty(relation) for relation in line_relations), Decimal("0"))
    # Una relación heredada sin línea destino cubre la factura completa; se
    # considera entregada para no volver a mover el mismo inventario.
    if any(not relation.target_item_id for relation in relations):
        return _invoice_item_base_qty(item)
    return Decimal("0")


def _pending_delivery_base_qty(
    item: SalesInvoiceItem,
    relations: Sequence[DocumentRelation],
) -> Decimal:
    """Cantidad de la línea que aún falta despachar."""
    pending = _invoice_item_base_qty(item) - _delivered_base_qty_for_line(item, relations)
    return pending if pending > 0 else Decimal("0")


def _invoice_order_has_reservation(invoice: SalesInvoice) -> bool:
    """Indica si la orden origen ya reservó el inventario de esta factura."""
    if not invoice.sales_order_id:
        return False
    status = database.session.execute(
        database.select(SalesOrder.stock_reservation_status).where(SalesOrder.id == invoice.sales_order_id)
    ).scalar_one_or_none()
    return str(status or "not_reserved") == "reserved"


def _invoice_available_stock(invoice: SalesInvoice, item_code: str, warehouse: str) -> Decimal:
    """Disponibilidad efectiva con la misma regla que aplica el posteo de salida."""
    bin_row = database.session.execute(
        database.select(StockBin).filter_by(company=invoice.company, item_code=item_code, warehouse=warehouse)
    ).scalar_one_or_none()
    if bin_row is None:
        return Decimal("0")
    actual = Decimal(str(bin_row.actual_qty or 0))
    if _invoice_order_has_reservation(invoice):
        return actual
    available = actual - Decimal(str(bin_row.reserved_qty or 0))
    return available if available > 0 else Decimal("0")


def sales_invoice_stock_shortages(
    invoice: SalesInvoice,
    items: Sequence[SalesInvoiceItem] | None = None,
) -> list[SalesStockRequirement]:
    """Faltantes de existencias para las unidades inventariables pendientes de entrega.

    Solo considera facturas positivas: notas de crédito, débito y devoluciones
    no despachan inventario. Los servicios no participan y las unidades ya
    entregadas por una nota válida no vuelven a exigir existencias. Una línea
    sin bodega resoluble se reporta como faltante con bodega vacía: sin bodega
    no se puede confirmar disponibilidad y la política debe fallar cerrada.
    """
    if invoice.document_type not in (None, "sales_invoice") or getattr(invoice, "is_return", False):
        return []
    if items is None:
        items = (
            database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice.id)).scalars().all()
        )
    relations = _posted_delivery_relations(invoice)
    pending_by_key: dict[tuple[str, str], Decimal] = {}
    for item in items:
        if not _is_stock_invoice_line(item):
            continue
        pending = _pending_delivery_base_qty(item, relations)
        if pending <= 0:
            continue
        # Sin bodega no se puede confirmar disponibilidad; la línea se conserva
        # con bodega vacía para que la política falle de forma segura.
        warehouse = _invoice_item_warehouse(item) or ""
        key = (item.item_code, warehouse)
        pending_by_key[key] = pending_by_key.get(key, Decimal("0")) + pending

    shortages: list[SalesStockRequirement] = []
    for (item_code, warehouse), required in sorted(pending_by_key.items()):
        available = _invoice_available_stock(invoice, item_code, warehouse) if warehouse else Decimal("0")
        if required > available:
            shortages.append(
                SalesStockRequirement(
                    item_code=item_code,
                    warehouse=warehouse,
                    required=required,
                    available=available,
                )
            )
    return shortages


def company_allows_invoice_without_stock(company: str | None) -> bool:
    """Lee la bandera por compañía; ausencia de configuración equivale a prohibido."""
    if not company:
        return False
    config = database.session.execute(database.select(SalesMatchingConfig).filter_by(company=company)).scalar_one_or_none()
    return bool(config and config.allow_invoice_without_stock)


def validate_sales_invoice_stock_policy(
    invoice: SalesInvoice,
    items: Sequence[SalesInvoiceItem] | None = None,
) -> list[SalesStockRequirement]:
    """Rechaza la contabilización cuando el faltante no está autorizado.

    Con ``update_inventory`` la factura y la entrega automática son una sola
    operación: si falta stock se rechaza salvo que se haya elegido
    explícitamente la entrega diferida y la compañía lo permita.
    """
    shortages = sales_invoice_stock_shortages(invoice, items)
    if not shortages:
        return []
    allowed = company_allows_invoice_without_stock(invoice.company)
    deferred = bool(invoice.update_inventory and getattr(invoice, "defer_delivery", False))
    if not allowed or (invoice.update_inventory and not deferred):
        raise PostingError(_("No se contabilizó la factura por falta de existencias"))
    return shortages


def sales_invoice_stock_warning_messages(
    invoice: SalesInvoice,
    items: Sequence[SalesInvoiceItem] | None = None,
) -> list[str]:
    """Advertencias de existencias para el borrador, sin bloquearlo."""
    messages: list[str] = []
    for shortage in sales_invoice_stock_shortages(invoice, items):
        if not shortage.warehouse:
            messages.append(
                _("El ítem %(item)s no tiene bodega asignada; no se pueden confirmar existencias.")
                % {"item": shortage.item_code}
            )
        elif shortage.available <= 0:
            messages.append(
                _("No hay unidades disponibles en esta bodega: %(item)s en %(warehouse)s.")
                % {"item": shortage.item_code, "warehouse": shortage.warehouse}
            )
        else:
            messages.append(
                _("Existencias insuficientes: solicitado %(required)s, disponible %(available)s (%(item)s en %(warehouse)s).")
                % {
                    "required": _quantity_text(shortage.required),
                    "available": _quantity_text(shortage.available),
                    "item": shortage.item_code,
                    "warehouse": shortage.warehouse,
                }
            )
    return messages


def _delivery_line_qty(si_item: SalesInvoiceItem, pending_base_qty: Decimal) -> Decimal:
    """Convierte el pendiente en UOM base a la UOM comercial de la línea."""
    line_qty = Decimal(str(si_item.qty or 0))
    line_base_qty = _invoice_item_base_qty(si_item)
    if line_qty <= 0 or line_base_qty <= 0:
        return pending_base_qty
    return (pending_base_qty * line_qty / line_base_qty).quantize(Decimal("0.000000001"))


def _delivery_line_amount(si_item: SalesInvoiceItem, line_qty: Decimal) -> Decimal:
    """Distribuye el importe de la línea en proporción a la cantidad despachada."""
    original_qty = Decimal(str(si_item.qty or 0))
    original_amount = Decimal(str(si_item.amount or 0))
    if original_qty <= 0:
        return original_amount
    return (original_amount * line_qty / original_qty).quantize(Decimal("0.00000001"))


def _pending_delivery_lines(
    invoice: SalesInvoice,
    stock_items: Sequence[SalesInvoiceItem],
) -> list[tuple[SalesInvoiceItem, Decimal]]:
    """Devuelve las líneas inventariables con saldo pendiente de entrega."""
    relations = _posted_delivery_relations(invoice)
    pending_lines: list[tuple[SalesInvoiceItem, Decimal]] = []
    for item in stock_items:
        pending = _pending_delivery_base_qty(item, relations)
        if pending > 0:
            pending_lines.append((item, pending))
    return pending_lines


def sales_invoice_pending_delivery_lines(
    invoice: SalesInvoice,
) -> list[tuple[SalesInvoiceItem, Decimal]]:
    """Saldo pendiente de entrega de una factura para estado y reintentos."""
    if invoice.document_type not in (None, "sales_invoice") or getattr(invoice, "is_return", False):
        return []
    items = database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice.id)).scalars().all()
    stock_items = [item for item in items if _is_stock_invoice_line(item)]
    return _pending_delivery_lines(invoice, stock_items)


def _create_delivery_note_from_invoice(invoice: SalesInvoice) -> DeliveryNote | None:
    """Crea y aprueba una Nota de Entrega desde una factura de venta.

    Se utiliza cuando ``update_inventory=True`` y la factura tiene unidades
    inventariables pendientes de entrega. La DN se crea solo con el saldo
    pendiente de los ítems inventariables; los servicios permanecen en la
    factura y no exigen bodega ni movimiento de existencias (#1226). Las
    unidades ya entregadas por una nota aprobada no se despachan de nuevo.

    Devuelve ``None`` cuando la factura no tiene líneas inventariables.
    """
    items = database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice.id)).scalars().all()
    if not items:
        raise PostingError(_("La factura no tiene ítems para crear la Nota de Entrega."))
    stock_items = [si_item for si_item in items if _is_stock_invoice_line(si_item)]
    if not stock_items:
        return None
    pending_lines = _pending_delivery_lines(invoice, stock_items)
    if not pending_lines:
        if _invoice_has_active_delivery_source(invoice):
            raise PostingError(
                _("El documento %(document_id)s está duplicado.") % {"document_id": invoice.document_no or invoice.id}
            )
        return None

    base_currency_value = _delivery_note_currency(invoice)
    dn = DeliveryNote(
        customer_id=invoice.customer_id,
        customer_name=invoice.customer_name,
        company=invoice.company,
        posting_date=invoice.posting_date,
        sales_order_id=invoice.sales_order_id,
        transaction_currency=invoice.transaction_currency,
        base_currency=base_currency_value,
        exchange_rate=invoice.exchange_rate or Decimal("1"),
        remarks=f"Nota de Entrega auto-generada desde factura {invoice.document_no or invoice.id}",
        docstatus=0,
    )
    database.session.add(dn)
    database.session.flush()

    assign_document_identifier(
        document=dn,
        entity_type="delivery_note",
        posting_date_raw=invoice.posting_date,
        naming_series_id=None,
    )

    total = Decimal("0")
    delivery_links: list[tuple[SalesInvoiceItem, DeliveryNoteItem]] = []
    for si_item, pending_base_qty in pending_lines:
        warehouse = _invoice_item_warehouse(si_item)
        if not warehouse:
            raise PostingError(
                _(
                    "El ítem %(item_code)s no tiene bodega predeterminada. "
                    "Configure la bodega del ítem o cree la nota de entrega manualmente."
                )
                % {"item_code": si_item.item_code}
            )
        _require_sales_warehouse(invoice.company, warehouse)
        line_qty = _delivery_line_qty(si_item, pending_base_qty)
        line_amount = _delivery_line_amount(si_item, line_qty)
        dn_item = DeliveryNoteItem(
            delivery_note_id=dn.id,
            item_code=si_item.item_code,
            item_name=si_item.item_name,
            description=getattr(si_item, "description", None),
            qty=line_qty,
            uom=si_item.uom,
            qty_in_base_uom=pending_base_qty,
            rate=si_item.rate,
            amount=line_amount,
            warehouse=warehouse,
            batch_id=si_item.batch_id,
            serial_no=si_item.serial_no,
        )
        database.session.add(dn_item)
        database.session.flush()
        delivery_links.append((si_item, dn_item))
        source_relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                target_type="sales_invoice", target_id=invoice.id, target_item_id=si_item.id, status="active"
            )
        ).scalar_one_or_none()
        if source_relation:
            create_document_relation(
                source_type=source_relation.source_type,
                source_id=source_relation.source_id,
                source_item_id=source_relation.source_item_id,
                target_type="delivery_note",
                target_id=dn.id,
                target_item_id=dn_item.id,
                qty=line_qty,
                uom=si_item.uom,
                rate=si_item.rate or Decimal("0"),
                amount=line_amount,
            )
        total += line_amount

    dn.total = total
    dn.grand_total = total
    exchange_rate = Decimal(str(invoice.exchange_rate or "1"))
    from cacao_accounting.currency_precision import quantize_currency_amount

    dn.base_total = quantize_currency_amount(total * exchange_rate, base_currency_value)
    dn.base_grand_total = dn.base_total

    _validate_delivery_quantities_against_so(dn.id)
    from cacao_accounting.approval_engine import approved_child_execution

    with approved_child_execution(invoice, dn, "delivery_note"):
        submit_document(dn)  # type: ignore[misc]
    refresh_source_caches_for_target("delivery_note", dn.id)
    _link_delivery_note_to_invoice(invoice, dn, delivery_links)
    _release_reservation_for_delivery_note(dn)
    log_submit(dn)

    from cacao_accounting.internal_control_service import sales_delivery_link_transition

    with sales_delivery_link_transition(invoice, dn.id):
        invoice.delivery_note_id = dn.id
        database.session.flush()
    return dn


def _load_sales_tolerance_config(company: str) -> tuple[str, Decimal, bool]:
    """Carga la configuracion de tolerancia de precios para una compania."""
    config = database.session.execute(database.select(SalesMatchingConfig).filter_by(company=company)).scalar_one_or_none()

    if config is None:
        return "percentage", Decimal("0"), False

    return (
        config.price_tolerance_type or "percentage",
        config.price_tolerance_value or Decimal("0"),
        config.allow_price_difference,
    )


def _calculate_price_variance(so_rate: Decimal, si_rate: Decimal, tolerance_type: str) -> Decimal:
    """Calcula la varianza de precio entre orden de venta y factura."""
    if tolerance_type == "absolute":
        return abs(si_rate - so_rate)
    return abs(si_rate - so_rate) / so_rate * Decimal("100")


def _validate_single_item_price(
    si_item: SalesInvoiceItem,
    so_rate: Decimal,
    tolerance_type: str,
    tolerance_value: Decimal,
    allow_diff: bool,
    raise_on_violation: bool,
    reference_label: LazyText = _LABEL_ORDEN_VENTA,
) -> str | None:
    """Valida el precio de un item individual contra la orden de venta.

    Retorna un mensaje de advertencia/error o None si es valido.
    """
    si_rate = Decimal(str(si_item.rate or 0))

    if so_rate <= 0:
        return None

    variance = _calculate_price_variance(so_rate, si_rate, tolerance_type)
    if variance <= tolerance_value:
        return None

    unit = "%" if tolerance_type == "percentage" else ""
    msg = _(
        "El precio del item {item_code} (${rate}) difiere del precio en {reference} "
        "(${source_rate}) en {variance}{unit}. Tolerancia permitida: {tolerance}{unit}."
    ).format(
        item_code=si_item.item_code,
        rate=si_rate,
        reference=reference_label,
        source_rate=so_rate,
        variance=f"{variance:.2f}",
        unit=unit,
        tolerance=tolerance_value,
    )
    if allow_diff:
        return msg
    if raise_on_violation:
        raise ValueError(msg)
    return msg


def _validate_invoice_prices_against_source(invoice: SalesInvoice, raise_on_violation: bool = True) -> list[str]:
    """Valida precios de factura contra la Orden de Venta origen.

    Retorna una lista de mensajes de advertencia si ``allow_price_difference``
    es ``True`` y el precio excede la tolerancia. Si ``allow_price_difference``
    es ``False`` y el precio excede la tolerancia, lanza ``ValueError`` salvo
    que ``raise_on_violation`` sea ``False`` (p.ej. al guardar un borrador), en
    cuyo caso se agrega a las advertencias sin bloquear el guardado.
    """
    tolerance_type, tolerance_value, allow_diff = _load_sales_tolerance_config(invoice.company)

    invoice_items = (
        database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice.id)).scalars().all()
    )

    warnings: list[str] = []
    for si_item in invoice_items:
        so_rate = _resolve_source_item_rate(si_item, invoice.id)
        reference_label = _LABEL_ORDEN_VENTA
        if so_rate is None:
            so_rate = _resolve_catalog_sales_rate(invoice, si_item)
            reference_label = _("la Lista de Precios")
        if so_rate is None:
            continue

        warning = _validate_single_item_price(
            si_item,
            so_rate,
            tolerance_type,
            tolerance_value,
            allow_diff,
            raise_on_violation,
            reference_label=reference_label,
        )
        if warning:
            warnings.append(warning)

    return warnings


def _resolve_sales_price_list(company: str, customer_id: str | None) -> PriceList | None:
    """Obtiene la lista de venta del cliente o la predeterminada de la compañía."""
    company_party = None
    if customer_id:
        company_party = database.session.execute(
            database.select(CompanyParty).filter_by(company=company, party_id=customer_id, is_active=True)
        ).scalar_one_or_none()
    configured_id = getattr(company_party, "default_price_list_id", None)
    if configured_id:
        configured = database.session.get(PriceList, configured_id)
        if configured and configured.is_active and configured.is_selling and configured.company in (None, company):
            return configured
    return (
        database.session.execute(
            database.select(PriceList)
            .where(
                PriceList.is_active.is_(True),
                PriceList.is_default.is_(True),
                PriceList.is_selling.is_(True),
                or_(PriceList.company == company, PriceList.company.is_(None)),
            )
            .order_by(PriceList.company.is_(None), PriceList.name)
        )
        .scalars()
        .first()
    )


def resolve_sales_catalog_price(
    company: str,
    customer_id: str | None,
    item_code: str,
    qty: Decimal,
    uom: str | None,
    pricing_date: date | None,
    transaction_currency: str | None,
) -> SalesCatalogPrice | None:
    """Resuelve el precio de venta vigente en la moneda del documento.

    La moneda de la lista es el importe origen. Cuando difiere de la moneda
    transaccional se convierte con la última tasa válida en la fecha del
    documento; sin tasa o sin moneda configurada en la lista se bloquea.
    """
    if not transaction_currency:
        raise ValueError(_("La moneda transaccional es obligatoria para resolver precios de catálogo."))
    price_list = _resolve_sales_price_list(company, customer_id)
    if not price_list or not pricing_date:
        return None
    list_currency = str(price_list.currency or "").strip()
    if not list_currency:
        raise ValueError(_("La lista de precios %(name)s no tiene moneda configurada.") % {"name": price_list.name})
    item_price = resolve_item_price_record(item_code, price_list.id, qty, uom, pricing_date)
    if item_price is None:
        return None
    source_price = Decimal(str(item_price.price))
    if list_currency == transaction_currency:
        rate = Decimal("1")
        price = source_price
    else:
        from cacao_accounting.contabilidad.posting_service import _lookup_exchange_rate

        try:
            rate = _lookup_exchange_rate(list_currency, transaction_currency, pricing_date)
        except PostingError as error:
            raise ValueError(str(error)) from error
        price = quantize_scale(source_price * rate, 8)
    return SalesCatalogPrice(price, price_list, list_currency, transaction_currency, rate)


def is_sales_price_editor(user_id: str | None) -> bool:
    """Return whether a user may override a sales catalog price."""
    if not user_id:
        return False
    from cacao_accounting.database import User

    user = database.session.get(User, user_id)
    if user and user.classification == "admin":
        return True
    role_ids = database.select(Roles.id).where((Roles.name == "sales_manager") | (Roles.note == "Gerente de Ventas"))
    return (
        database.session.execute(
            database.select(RolesUser).where(
                RolesUser.user_id == user_id,
                RolesUser.role_id.in_(role_ids),
                RolesUser.active.is_(True),
            )
        ).scalar_one_or_none()
        is not None
    )


def _validate_sales_catalog_rate(
    document: Any,
    index: int,
    item_code: str,
    qty: Decimal,
    uom: str | None,
    rate: Decimal,
    values: Mapping[str, Any] | None = None,
) -> None:
    """Reject unauthorized manual rates on catalog-backed sales lines."""
    form = values if values is not None else request.form
    if form.get(f"source_item_id_{index}") or is_sales_price_editor(str(getattr(current_user, "id", "") or "")):
        return
    resolved = resolve_sales_catalog_price(
        str(document.company),
        getattr(document, "customer_id", None),
        item_code,
        qty,
        uom,
        getattr(document, "posting_date", None),
        getattr(document, "transaction_currency", None),
    )
    if resolved is None:
        raise ValueError(
            _("No existe un precio vigente para el item %(item_code)s en la lista de precios aplicable.")
            % {"item_code": item_code}
        )
    expected_rate = resolved.price
    if rate != expected_rate:
        raise ValueError(_("Solo el Administrador del Sistema o el Gerente de Ventas puede modificar un precio de venta."))


def create_delivery_note_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create an idempotent O2C delivery draft from an approved sales order."""
    try:
        return _create_delivery_note_draft_via_mcp(payload, idempotency_key=idempotency_key)
    except Exception:
        database.session.rollback()
        raise


def _create_delivery_note_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Validate and persist one delivery draft using Cacao's document-flow services."""
    from hashlib import sha256
    import json

    from cacao_accounting.config_values import get_or_create_config_value, set_config_value
    from cacao_accounting.internal_control_service import audit_actor
    from cacao_accounting.audit_trail_service import log_create

    if not isinstance(payload, Mapping):
        raise ValueError(_("Los datos de despacho deben ser un objeto."))
    user_id = str(getattr(current_user, "id", "") or "")
    if not user_id or not getattr(current_user, "is_authenticated", False):
        abort(403)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError(str(_IDEMPOTENCY_KEY_LENGTH_ERROR))
    company = _required_delivery_mcp_text(payload.get("company_id"), "company_id", maximum=10)
    order_id = _required_delivery_mcp_text(payload.get("sales_order_id"), "sales_order_id", maximum=26)
    posting_date = _required_delivery_mcp_text(payload.get("posting_date"), "posting_date", maximum=10)
    lines = payload.get("lines")
    if not isinstance(lines, list) or not lines or len(lines) > 500:
        raise ValueError(_("El despacho debe tener entre 1 y 500 líneas."))
    safe_payload = {
        "company_id": company,
        "sales_order_id": order_id,
        "posting_date": posting_date,
        "remarks": payload.get("remarks"),
        "lines": lines,
    }
    fingerprint = sha256(json.dumps(safe_payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    key_digest = sha256(f"{user_id}\0{company}\0{idempotency_key}".encode()).hexdigest()[:40]
    config_key = f"mcp_d_n_{key_digest}"
    reservation = get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")
    if reservation.startswith(_IDEMPOTENCY_CREATED_PREFIX):
        return _existing_mcp_delivery_note(reservation, fingerprint)
    if reservation != f"pending|{fingerprint}":
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    values: dict[str, Any] = {
        "company": company,
        "from_order": order_id,
        "posting_date": posting_date,
        "remarks": payload.get("remarks"),
    }
    order = database.session.get(SalesOrder, order_id)
    if not order or order.docstatus != 1 or order.company != company or order.status == "closed":
        raise ValueError(_("La orden de venta debe estar aprobada, abierta y pertenecer a la compañía indicada."))
    for index, line in enumerate(lines):
        _validate_mcp_delivery_line(line, index, order, values)
    with audit_actor(user_id, str(getattr(current_user, "name", None) or user_id)):
        note = _build_delivery_note_from_values(values)
        note.created_by = user_id
        note.modified_by = user_id
        log_create(note, comment=f"source=mcp; operation=create_draft; idempotency_sha256={key_digest}")
        set_config_value(config_key, f"{_IDEMPOTENCY_CREATED_PREFIX}{note.id}|{fingerprint}")
        database.session.flush()
        database.session.commit()
    return _mcp_delivery_note_result(note)


def _validate_mcp_delivery_line(line: Any, index: int, order: SalesOrder, values: dict[str, Any]) -> None:
    """Map an approved sales-order line into the existing delivery form contract."""
    if not isinstance(line, Mapping):
        raise ValueError(_("Cada línea de despacho debe ser un objeto."))
    source_id = _required_delivery_mcp_text(line.get("sales_order_item_id"), "sales_order_item_id", maximum=26)
    source = database.session.get(SalesOrderItem, source_id)
    if source is None or source.sales_order_id != order.id:
        raise ValueError(_("La línea indicada no pertenece a la orden de venta."))
    qty = line.get("qty")
    try:
        quantity = Decimal(str(qty))
    except (InvalidOperation, ValueError):
        quantity = Decimal("0")
    if isinstance(qty, bool) or not isinstance(qty, (int, float, str, Decimal)) or not quantity.is_finite() or quantity <= 0:
        raise ValueError(_("La cantidad de cada línea debe ser numérica y mayor que cero."))
    warehouse = _required_delivery_mcp_text(line.get("warehouse") or source.warehouse, "warehouse", maximum=26)
    values.update(
        {
            f"item_code_{index}": source.item_code,
            f"item_name_{index}": source.item_name or "",
            f"qty_{index}": str(quantity),
            f"uom_{index}": line.get("uom") or source.uom,
            f"warehouse_{index}": warehouse,
            f"description_{index}": line.get("description") or source.description,
            f"source_type_{index}": "sales_order",
            f"source_id_{index}": order.id,
            f"source_item_id_{index}": source.id,
        }
    )


def _build_delivery_note_from_values(values: Mapping[str, Any]) -> DeliveryNote:
    """Build a delivery note draft using the same validators as the web route."""
    from cacao_accounting.document_flow.context import validate_immutable_header

    posting_date = _parse_date(str(values.get("posting_date") or ""))
    if posting_date is None:
        raise ValueError(_("La fecha de despacho debe ser válida."))
    order_id = str(values.get("from_order") or "")
    source = database.session.get(SalesOrder, order_id)
    company, source_currency = validate_immutable_header(source, values.get("company"), values.get("currency"))
    exige_acceso_compania("inventory", company, "crear")
    customer_id = getattr(source, "customer_id", None)
    customer = _validated_delivery_customer(customer_id, company)
    note = DeliveryNote(
        customer_id=customer_id,
        customer_name=customer.name if customer else None,
        company=company,
        transaction_currency=source_currency,
        base_currency=company_currency(company),
        posting_date=posting_date,
        sales_order_id=order_id,
        is_return=False,
        remarks=values.get("remarks"),
        docstatus=0,
    )
    _copy_sales_logistics(note, source, values)
    database.session.add(note)
    database.session.flush()
    assign_document_identifier(
        document=note,
        entity_type="delivery_note",
        posting_date_raw=posting_date,
        naming_series_id=None,
    )
    _total_qty, total = _save_delivery_note_items(note.id, values)
    _validate_sales_source_link(
        note,
        "sales_order",
        order_id,
        database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=note.id)).scalars().all(),
    )
    _set_sales_document_totals(note, total)
    return note


def _mcp_delivery_note_result(note: DeliveryNote) -> dict[str, Any]:
    """Serialize a stable result for a delivery draft."""
    lines = database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=note.id)).scalars()
    total_qty = sum((Decimal(str(line.qty or 0)) for line in lines), Decimal("0"))
    return {
        "id": str(note.id),
        "document_no": note.document_no,
        "company_id": note.company,
        "customer_id": note.customer_id,
        "sales_order_id": note.sales_order_id,
        "posting_date": note.posting_date.isoformat() if note.posting_date else None,
        "transaction_currency": note.transaction_currency,
        "total_qty": str(total_qty),
        "docstatus": int(note.docstatus or 0),
        "status": "draft" if int(note.docstatus or 0) == 0 else str(note.status or ""),
    }


def _required_delivery_mcp_text(value: Any, field: str, *, maximum: int) -> str:
    """Validate a bounded non-empty string from an O2C MCP payload."""
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(
            _("El campo %(field)s debe ser texto de 1 a %(maximum)s caracteres.") % {"field": field, "maximum": maximum}
        )
    return value.strip()


def _existing_mcp_delivery_note(reservation: str, fingerprint: str) -> dict[str, Any]:
    """Return an earlier delivery draft only for an identical request."""
    parts = reservation.split("|", 2)
    if len(parts) != 3 or parts[2] != fingerprint:
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    note = database.session.get(DeliveryNote, parts[1])
    if note is None:
        raise ValueError(_("La solicitud de creación ya fue consumida; contacte a un administrador."))
    return _mcp_delivery_note_result(note)


def create_sales_invoice_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create an O2C sales invoice draft from an approved delivery note."""
    try:
        return _create_sales_invoice_draft_via_mcp(payload, idempotency_key=idempotency_key)
    except Exception:
        database.session.rollback()
        raise


def _create_sales_invoice_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Validate, reserve, build, audit and commit one idempotent sales invoice."""
    import json
    from hashlib import sha256

    from cacao_accounting.audit_trail_service import log_create
    from cacao_accounting.config_values import get_or_create_config_value, set_config_value
    from cacao_accounting.internal_control_service import audit_actor

    if not isinstance(payload, Mapping):
        raise ValueError(_("Los datos de la factura de venta deben ser un objeto."))
    user_id = str(getattr(current_user, "id", "") or "")
    if not user_id or not getattr(current_user, "is_authenticated", False):
        abort(403)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError(str(_IDEMPOTENCY_KEY_LENGTH_ERROR))
    company = _required_delivery_mcp_text(payload.get("company_id"), "company_id", maximum=10)
    delivery_id = _required_delivery_mcp_text(payload.get("delivery_note_id"), "delivery_note_id", maximum=26)
    posting_date = _required_delivery_mcp_text(payload.get("posting_date"), "posting_date", maximum=10)
    lines = payload.get("lines")
    if not isinstance(lines, list) or not lines or len(lines) > 500:
        raise ValueError(_("La factura de venta debe tener entre 1 y 500 líneas."))
    safe_payload = {
        "company_id": company,
        "delivery_note_id": delivery_id,
        "posting_date": posting_date,
        "remarks": payload.get("remarks"),
        "lines": lines,
    }
    fingerprint = sha256(json.dumps(safe_payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    key_digest = sha256(f"{user_id}\0{company}\0{idempotency_key}".encode()).hexdigest()[:40]
    config_key = f"mcp_s_i_{key_digest}"
    reservation = get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")
    if reservation.startswith(_IDEMPOTENCY_CREATED_PREFIX):
        return _existing_mcp_sales_invoice(reservation, fingerprint)
    if reservation != f"pending|{fingerprint}":
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    source = database.session.get(DeliveryNote, delivery_id)
    if source is None or source.docstatus != 1 or source.is_return or source.company != company:
        raise ValueError(
            _("La nota de entrega debe estar aprobada, no ser una devolución y pertenecer a la compañía indicada.")
        )
    if _parse_date(posting_date) is None:
        raise ValueError(_("La fecha de facturación debe ser válida."))
    exige_acceso_compania("sales", company, "crear")
    values: dict[str, Any] = {
        "company": company,
        "from_note": delivery_id,
        "posting_date": posting_date,
        "remarks": payload.get("remarks"),
    }
    for index, line in enumerate(lines):
        _validate_mcp_sales_invoice_line(line, index, source, values)
    with audit_actor(user_id, str(getattr(current_user, "name", None) or user_id)):
        invoice = _build_sales_invoice_draft_from_values(source, values)
        invoice.created_by = user_id
        invoice.modified_by = user_id
        log_create(invoice, comment=f"source=mcp; operation=create_draft; idempotency_sha256={key_digest}")
        set_config_value(config_key, f"{_IDEMPOTENCY_CREATED_PREFIX}{invoice.id}|{fingerprint}")
        database.session.flush()
        database.session.commit()
    return _mcp_sales_invoice_result(invoice)


def _validate_mcp_sales_invoice_line(line: Any, index: int, source: DeliveryNote, values: dict[str, Any]) -> None:
    """Map a delivery-note item reference into the existing invoice form contract."""
    if not isinstance(line, Mapping):
        raise ValueError(_("Cada línea de factura de venta debe ser un objeto."))
    source_item_id = _required_delivery_mcp_text(line.get("delivery_note_item_id"), "delivery_note_item_id", maximum=26)
    source_item = database.session.get(DeliveryNoteItem, source_item_id)
    if source_item is None or source_item.delivery_note_id != source.id:
        raise ValueError(_("La línea indicada no pertenece a la nota de entrega."))
    qty = line.get("qty")
    try:
        quantity = Decimal(str(qty))
    except (InvalidOperation, ValueError):
        quantity = Decimal("0")
    if isinstance(qty, bool) or not quantity.is_finite() or quantity <= 0:
        raise ValueError(_("La cantidad de cada línea debe ser numérica y mayor que cero."))
    values.update(
        {
            f"item_code_{index}": source_item.item_code,
            f"item_name_{index}": source_item.item_name or "",
            f"qty_{index}": str(quantity),
            f"uom_{index}": source_item.uom,
            f"warehouse_{index}": source_item.warehouse,
            f"description_{index}": source_item.description,
            f"source_type_{index}": "delivery_note",
            f"source_id_{index}": source.id,
            f"source_item_id_{index}": source_item.id,
        }
    )


def _build_sales_invoice_draft_from_values(source: DeliveryNote, values: Mapping[str, Any]) -> SalesInvoice:
    """Create an unposted invoice with the official delivery and tax services."""
    from cacao_accounting.currency_precision import quantize_currency_amount

    posting_date = _parse_date(str(values.get("posting_date") or ""))
    if posting_date is None:
        raise ValueError(_("La fecha de facturación debe ser válida."))
    order = database.session.get(SalesOrder, source.sales_order_id) if source.sales_order_id else None
    tax_template_id = _resolve_sales_tax_template(
        company=source.company,
        customer_id=source.customer_id,
        explicit_template_id=getattr(order, "tax_template_id", None),
        transaction_currency=source.transaction_currency,
    )
    invoice = SalesInvoice(
        customer_id=source.customer_id,
        customer_name=source.customer_name,
        company=source.company,
        posting_date=posting_date,
        document_type="sales_invoice",
        delivery_note_id=source.id,
        tax_template_id=tax_template_id,
        transaction_currency=source.transaction_currency,
        base_currency=company_currency(source.company),
        update_inventory=False,
        defer_delivery=False,
        remarks=values.get("remarks"),
        docstatus=0,
    )
    _copy_sales_logistics(invoice, source, values)
    database.session.add(invoice)
    database.session.flush()
    assign_document_identifier(
        document=invoice,
        entity_type="sales_invoice",
        posting_date_raw=posting_date,
        naming_series_id=None,
    )
    _total_qty, total = _save_sales_invoice_items(invoice.id, values)
    items = database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice.id)).scalars().all()
    source = _validate_sales_invoice_source_links(invoice, items) or source
    grand_total = calculate_document_total_with_taxes(invoice, total, items, None, None)
    grand_total = quantize_currency_amount(grand_total, invoice.transaction_currency)
    _set_sales_invoice_totals(invoice, total, grand_total, source)
    _persist_sales_invoice_fiscal_snapshot(invoice)
    return invoice


def _mcp_sales_invoice_result(invoice: SalesInvoice) -> dict[str, Any]:
    """Serialize a stable result for a draft sales invoice."""
    return {
        "id": str(invoice.id),
        "document_no": invoice.document_no,
        "company_id": invoice.company,
        "customer_id": invoice.customer_id,
        "delivery_note_id": invoice.delivery_note_id,
        "posting_date": invoice.posting_date.isoformat() if invoice.posting_date else None,
        "transaction_currency": invoice.transaction_currency,
        "grand_total": str(invoice.grand_total or 0),
        "docstatus": int(invoice.docstatus or 0),
        "status": "draft" if int(invoice.docstatus or 0) == 0 else str(invoice.status or ""),
    }


def _existing_mcp_sales_invoice(reservation: str, fingerprint: str) -> dict[str, Any]:
    """Return a prior sales invoice only when actor and request match."""
    parts = reservation.split("|", 2)
    if len(parts) != 3 or parts[2] != fingerprint:
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    invoice = database.session.get(SalesInvoice, parts[1])
    if invoice is None:
        raise ValueError(_("La solicitud de creación ya fue consumida; contacte a un administrador."))
    return _mcp_sales_invoice_result(invoice)


def _resolve_catalog_sales_rate(invoice: SalesInvoice, item: SalesInvoiceItem) -> Decimal | None:
    """Resuelve el precio vigente del catálogo en la moneda de la factura."""
    resolved = resolve_sales_catalog_price(
        invoice.company,
        invoice.customer_id,
        item.item_code,
        Decimal(str(item.qty)),
        item.uom,
        invoice.posting_date,
        invoice.transaction_currency,
    )
    return resolved.price if resolved else None


def _resolve_source_item_rate(si_item: SalesInvoiceItem, invoice_id: str) -> Decimal | None:
    """Resuelve la tasa del item fuente para un item de factura."""
    relation = (
        database.session.execute(
            database.select(DocumentRelation).filter_by(
                target_type="sales_invoice",
                target_id=invoice_id,
                target_item_id=si_item.id,
                status="active",
            )
        )
        .scalars()
        .first()
    )
    if not relation or not relation.source_item_id:
        return None
    source_models = {
        "sales_order": SalesOrderItem,
        "delivery_note": DeliveryNoteItem,
        "sales_invoice": SalesInvoiceItem,
    }
    source_model = source_models.get(relation.source_type)
    source_item: Any = database.session.get(source_model, relation.source_item_id) if source_model else None
    if source_item is None:
        return None
    return Decimal(str(source_item.rate or 0))


def _validate_delivery_quantities_against_so(note_id: str) -> None:
    """Valida que las cantidades entregadas no excedan las ordenadas en la Orden de Venta."""
    relations = database.session.execute(
        database.select(DocumentRelation).filter_by(
            target_type="delivery_note",
            target_id=note_id,
            status="active",
        )
    ).scalars()
    for rel in relations:
        if rel.source_type != "sales_order" or not rel.source_item_id:
            continue
        so_item = _lock_flow_source_item(SalesOrderItem, rel.source_item_id)
        if not so_item:
            continue
        consumed = consumed_qty_for_source(
            "sales_order",
            rel.source_id,
            rel.source_item_id,
            "delivery_note",
            exclude_draft_targets=True,
            include_target_id=note_id,
        )
        ordered = source_qty_in_base_uom(so_item)
        if consumed > ordered:
            raise ValueError(
                _("Sobre-entrega: cantidad entregada {} excede la ordenada {} para el artículo {}.").format(
                    consumed, ordered, so_item.item_code
                )
            )


def _validate_sales_invoice_quantities(invoice_id: str) -> None:
    """Valida cantidades facturadas contra Nota de Entrega u Orden de Venta."""
    relations = database.session.execute(
        database.select(DocumentRelation).filter_by(
            target_type="sales_invoice",
            target_id=invoice_id,
            status="active",
        )
    ).scalars()
    for rel in relations:
        if rel.source_item_id:
            _validate_sales_invoice_relation(rel, invoice_id=invoice_id)


def _discounted_line_amount(item: Any, gross_amount: Decimal, currency: str) -> Decimal:
    """Calculate a line's net amount for models with optional discount fields."""
    from cacao_accounting.currency_precision import quantize_currency_amount

    gross_amount = quantize_currency_amount(gross_amount, currency)
    discount_percentage = getattr(item, "discount_percentage", None)
    if discount_percentage:
        discount_amount = quantize_currency_amount(
            gross_amount * Decimal(str(discount_percentage)) / Decimal("100"),
            currency,
        )
    else:
        discount_amount = quantize_currency_amount(Decimal(str(getattr(item, "discount_amount", None) or 0)), currency)
    return quantize_currency_amount(gross_amount - discount_amount, currency)


def _validate_sales_invoice_line_amounts(invoice: Any, items: Sequence[Any]) -> None:
    """Reject inconsistent or negative amounts on ordinary sales invoices and delivery notes."""
    if getattr(invoice, "is_return", False) or getattr(invoice, "document_type", "") in {
        "sales_credit_note",
        "sales_debit_note",
    }:
        return
    from cacao_accounting.currency_precision import currency_amounts_differ

    for item in items:
        qty = Decimal(str(item.qty or 0))
        rate = Decimal(str(item.rate or 0))
        amount = Decimal(str(item.amount or 0))
        gross_amount = qty * rate
        expected = _discounted_line_amount(item, gross_amount, str(invoice.transaction_currency or ""))
        if amount <= 0:
            raise ValueError(_("La línea %(item)s debe tener un monto positivo.") % {"item": item.item_code})
        if currency_amounts_differ(amount, expected, invoice.transaction_currency):
            raise ValueError(
                _("El monto de la línea %(item)s no coincide con cantidad por precio (%(amount)s frente a %(expected)s).")
                % {"item": item.item_code, "amount": amount, "expected": expected}
            )


def _validate_sales_source_link(document: Any, source_type: str, source_id: str, items: Sequence[Any] | None = None) -> Any:
    """Valida estado, compañía, cliente y relaciones de un origen O2C."""
    source_models = {
        "sales_request": SalesRequest,
        "sales_quotation": SalesQuotation,
        "sales_order": SalesOrder,
        "delivery_note": DeliveryNote,
    }
    source_model = source_models.get(source_type)
    source = database.session.get(source_model, source_id) if source_model else None
    if not source:
        raise ValueError(_("El documento origen '%(source)s' no existe.") % {"source": source_id})
    if source.docstatus != 1:
        raise ValueError(_("El documento origen '%(source)s' debe estar aprobado.") % {"source": source_id})
    if source_type == "sales_order" and source.status == "closed":
        raise ValueError(_("La Orden de Venta origen '%(source)s' está cerrada.") % {"source": source_id})
    if source.company != document.company:
        raise ValueError(_("El documento origen y el documento destino deben pertenecer a la misma compañía."))
    customer_id = getattr(source, "customer_id", None)
    if customer_id and customer_id != document.customer_id:
        raise ValueError(_("El documento origen y el documento destino deben pertenecer al mismo cliente."))
    target_currency = getattr(document, "transaction_currency", None)
    if target_currency and effective_currency(source) != target_currency:
        raise ValueError(_("El documento origen y el documento destino deben usar la misma moneda."))
    if source_type == "delivery_note" and getattr(document, "sales_order_id", None):
        if getattr(source, "sales_order_id", None) != document.sales_order_id:
            raise ValueError(_("La nota de entrega no pertenece a la orden de venta indicada."))
    if items is not None:
        target_types = {
            SalesQuotation: "sales_quotation",
            SalesOrder: "sales_order",
            DeliveryNote: "delivery_note",
            SalesInvoice: "sales_invoice",
        }
        require_line_relations(
            target_type=target_types[type(document)],
            target_id=document.id,
            source_type=source_type,
            source_id=source_id,
            items=list(items),
        )
        _validate_sales_source_capacity(document, source_type, source_id, list(items))
    return source


def _validate_sales_source_capacity(
    document: Any,
    source_type: str,
    source_id: str,
    items: list[Any],
) -> None:
    """Revalida que las líneas aprobadas no excedan la capacidad del origen."""
    del items
    target_types = {
        SalesQuotation: "sales_quotation",
        SalesOrder: "sales_order",
        DeliveryNote: "delivery_note",
        SalesInvoice: "sales_invoice",
    }
    target_type = target_types.get(type(document))
    if target_type is None:
        return
    source_models = {
        "sales_request": SalesRequestItem,
        "sales_quotation": SalesQuotationItem,
        "sales_order": SalesOrderItem,
        "delivery_note": DeliveryNoteItem,
    }
    source_item_model = source_models.get(source_type)
    if source_item_model is None:
        return
    relations = database.session.execute(
        database.select(DocumentRelation).filter_by(
            target_type=target_type,
            target_id=document.id,
            source_type=source_type,
            source_id=source_id,
            status="active",
        )
    ).scalars()
    for relation in relations:
        if not relation.source_item_id:
            continue
        source_item = database.session.get(source_item_model, relation.source_item_id)
        if source_item is None:
            continue
        consumed = consumed_qty_for_source(
            source_type,
            source_id,
            relation.source_item_id,
            target_type,
            exclude_draft_targets=True,
            include_target_id=document.id,
        )
        available = source_qty_in_base_uom(source_item)
        if consumed > available:
            raise ValueError(
                _("La cantidad aprobada (%(consumed)s) excede la capacidad disponible del origen (%(available)s).")
                % {"consumed": consumed, "available": available}
            )


def _validate_sales_order_source_capacities(document: Any, items: list[Any]) -> None:
    """Revalida la capacidad de todas las fuentes activas de una orden O2C.

    Una orden puede crearse directamente desde una solicitud de venta sin
    conservar ``sales_quotation_id``. El submit debe recorrer las relaciones
    activas para no omitir la revalidación agregada (#1391).
    """
    sources = database.session.execute(
        database.select(DocumentRelation.source_type, DocumentRelation.source_id)
        .where(
            DocumentRelation.target_type == "sales_order",
            DocumentRelation.target_id == document.id,
            DocumentRelation.status == "active",
            DocumentRelation.source_type.in_(("sales_request", "sales_quotation", "sales_order")),
        )
        .distinct()
    ).all()
    for source_type, source_id in sources:
        _validate_sales_source_capacity(document, source_type, source_id, items)


def _validate_delivery_note_submit_source(document: Any, items: Sequence[Any]) -> None:
    """Valida el origen correcto al aprobar una entrega o su devolución."""
    if getattr(document, "reversal_of", None):
        _validate_sales_source_link(document, "delivery_note", document.reversal_of, items)
    elif getattr(document, "sales_order_id", None):
        _validate_sales_source_link(document, "sales_order", document.sales_order_id, items)


def _validate_sales_invoice_source_links(invoice: SalesInvoice, items: Sequence[Any] | None = None) -> Any | None:
    """Valida y reconcilia los vínculos de orden y nota de entrega."""
    order = None
    delivery = None
    if invoice.sales_order_id:
        order = _validate_sales_source_link(invoice, "sales_order", invoice.sales_order_id, items)
    if invoice.delivery_note_id:
        delivery = _validate_sales_source_link(invoice, "delivery_note", invoice.delivery_note_id, items)
    if order is not None and delivery is not None and delivery.sales_order_id != order.id:
        raise ValueError(_("La orden y la nota de entrega de la factura no pertenecen al mismo flujo."))
    return order or delivery


def _active_delivery_source_ids(invoice_id: str) -> set[str]:
    """Devuelve las notas de entrega vinculadas por línea a una factura."""
    return {
        str(delivery_id)
        for delivery_id in database.session.execute(
            database.select(DocumentRelation.source_id).where(
                DocumentRelation.source_type == "delivery_note",
                DocumentRelation.target_type == "sales_invoice",
                DocumentRelation.target_id == invoice_id,
                DocumentRelation.status == "active",
            )
        ).scalars()
        if delivery_id
    }


def _validate_delivery_source_orders(invoice: SalesInvoice) -> bool:
    """Valida las órdenes subyacentes de las entregas consolidadas por línea."""
    delivery_ids = _active_delivery_source_ids(invoice.id)
    if not delivery_ids:
        return False
    for delivery_id in sorted(delivery_ids):
        delivery = database.session.get(DeliveryNote, delivery_id)
        if delivery is None or not delivery.sales_order_id:
            return False
        _validate_sales_source_link(invoice, "sales_order", delivery.sales_order_id)
    return True


def _validate_3way_delivery_requirement(invoice: SalesInvoice, config: SalesMatchingConfig | None) -> None:
    """Exige y valida la nota de entrega en la modalidad 3-way (#1813)."""
    if not config or config.matching_type != "3-way":
        return
    if not invoice.delivery_note_id and not _active_delivery_source_ids(invoice.id):
        raise ValueError(_("La modalidad 3-way exige una Nota de Entrega vinculada a la factura."))


def _validate_3way_order_source(invoice: SalesInvoice, source: Any) -> None:
    """Valida la orden directa o derivada de la nota de entrega en 3-way."""
    derived_order_id = invoice.sales_order_id or getattr(source, "sales_order_id", None)
    if not derived_order_id:
        raise ValueError(_("La factura debe estar vinculada a una Orden de Venta aprobada."))
    if not invoice.sales_order_id:
        _validate_sales_source_link(invoice, "sales_order", derived_order_id)


def _validate_3way_sales_requirement(
    invoice: SalesInvoice,
    items: Sequence[Any] | None,
    config: SalesMatchingConfig,
) -> None:
    """Valida los vínculos de orden y entrega en la modalidad 3-way."""
    if not invoice.sales_order_id and not invoice.delivery_note_id:
        if not _validate_delivery_source_orders(invoice):
            raise ValueError(_("La modalidad 3-way exige una Orden de Venta y una Nota de Entrega vinculadas a la factura."))
    else:
        source = _validate_sales_invoice_source_links(invoice, items)
        _validate_3way_order_source(invoice, source)
    if not invoice.delivery_note_id and not _active_delivery_source_ids(invoice.id):
        raise ValueError(_("La modalidad 3-way exige una Nota de Entrega vinculada a la factura."))
    _validate_3way_delivery_requirement(invoice, config)


def _has_direct_sales_order_relation(invoice_id: str) -> bool:
    """Indica si la factura se relaciona explícitamente con una orden de venta."""
    linked_order = database.session.execute(
        database.select(DocumentRelation.id)
        .where(
            DocumentRelation.source_type == "sales_order",
            DocumentRelation.source_id.is_not(None),
            DocumentRelation.target_type == "sales_invoice",
            DocumentRelation.target_id == invoice_id,
            DocumentRelation.status == "active",
        )
        .limit(1)
    ).scalar_one_or_none()
    return linked_order is not None


def _validate_sales_order_requirement(invoice: SalesInvoice, items: Sequence[Any] | None = None) -> None:
    """Rechaza facturas sin orden de venta o nota de entrega según la modalidad."""
    if invoice.document_type in {"sales_credit_note", "sales_debit_note", "sales_return"} or invoice.is_return:
        return
    config = database.session.execute(
        database.select(SalesMatchingConfig).filter_by(company=invoice.company)
    ).scalar_one_or_none()
    if config and config.matching_type == "3-way":
        _validate_3way_sales_requirement(invoice, items, config)
        return
    if invoice.sales_order_id or invoice.delivery_note_id:
        source = _validate_sales_invoice_source_links(invoice, items)
        if invoice.sales_order_id or getattr(source, "sales_order_id", None):
            return
    if not config or not config.require_sales_order:
        return
    if _has_direct_sales_order_relation(invoice.id) or _validate_delivery_source_orders(invoice):
        return
    raise ValueError(_("La factura debe estar vinculada a una Orden de Venta aprobada."))


def _validate_sales_invoice_relation(relation: DocumentRelation, invoice_id: str | None = None) -> None:
    """Valida una relación de factura contra su documento fuente."""
    sources = {
        "delivery_note": (DeliveryNoteItem, "entregada"),
        "sales_order": (SalesOrderItem, "ordenada"),
        "sales_invoice": (SalesInvoiceItem, "facturada"),
    }
    source = sources.get(relation.source_type)
    if not source or not relation.source_item_id:
        return
    item: Any = _lock_flow_source_item(source[0], relation.source_item_id)
    if not item:
        return
    if relation.source_type == "sales_invoice" and item.sales_invoice_id != relation.source_id:
        raise ValueError(_("La línea de la factura origen no pertenece al documento indicado."))
    consumed = consumed_qty_for_source(
        relation.source_type,
        relation.source_id,
        relation.source_item_id,
        "sales_invoice",
        exclude_draft_targets=True,
        include_target_id=invoice_id,
    )
    available = (
        Decimal(str(item.qty_in_base_uom))
        if getattr(item, "qty_in_base_uom", None) is not None
        else Decimal(str(item.qty or 0))
    )
    if consumed > available:
        raise ValueError(
            _("Sobre-facturación: cantidad facturada {} excede la {} para el artículo {}.").format(
                consumed, source[1], item.item_code
            )
        )


def _lock_flow_source_item(model: type[Any], item_id: str) -> Any | None:
    """Lock an O2C source line while its consumed quantity is validated.

    The lock serializes competing delivery or invoice submissions that consume
    the same final quantity. It remains held by the caller's document
    transaction through validation, posting and commit.
    """
    return database.session.execute(database.select(model).where(model.id == item_id).with_for_update()).scalar_one_or_none()


def _persist_sales_invoice_fiscal_snapshot(invoice: SalesInvoice) -> None:
    """Persist the editable fiscal snapshot captured in the form."""
    items = list(database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice.id)).scalars())
    subtotal = sum((Decimal(str(item.amount or "0")) for item in items), Decimal("0"))
    persist_document_fiscal_snapshot(
        company=str(invoice.company or ""),
        document_type=invoice.document_type or "sales_invoice",
        document_id=invoice.id,
        currency=effective_currency(invoice),
        tax_lines=request.form.get("tax_lines_payload"),
        tax_summary=request.form.get("tax_summary_payload"),
        server_subtotal=subtotal,
        server_total=Decimal(str(invoice.grand_total or "0")),
        category_subtotals=document_item_category_subtotals(items),
        document=invoice,
    )


def _sales_order_initial_source_type(from_request_id: str | None, from_quotation_id: str | None) -> str:
    """Resolve the initial source type for a sales order form."""
    if from_request_id:
        return "sales_request"
    if from_quotation_id:
        return "sales_quotation"
    return ""


def _build_sales_order_transaction_config(
    items_disponibles, uoms_disponibles, bodegas_disponibles, source_origen, initial_source_type
):

    transaction_config = {
        "formKey": _FORMKEY_SALES_ORDER,
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "warehouses": bodegas_disponibles,
        "showLineWarehouse": True,
        "columns": [{"field": "warehouse", "label": _("Almacén"), "visible": True, "width": 2}],
        "availableSourceTypes": [
            {"value": "sales_request", "label": str(_LABEL_PEDIDO_VENTA)},
            {"value": "sales_quotation", "label": _("Cotización de Venta")},
        ],
        "initialSourceType": initial_source_type,
    }
    if source_origen:
        from cacao_accounting.document_flow.hydration import prepare_derived_document

        source_type = initial_source_type or str(
            getattr(source_origen, "document_type", "") or type(source_origen).__tablename__
        )
        proposal = prepare_derived_document(
            source_type,
            str(source_origen.id),
            "sales_order",
            purpose="order",
            company=source_origen.company,
            include_lines=False,
            allow_draft=True,
        )
        header = {key: value for key, value in proposal["header"].items() if value not in (None, "")}
        header["posting_date"] = str(date.today())
        transaction_config["initialHeader"] = header
    return transaction_config


def _sales_order_source(
    from_quotation_id: str | None, from_request_id: str | None
) -> tuple[str | None, str | None, SalesQuotation | SalesRequest | None]:
    """Resuelve el tipo, identificador y documento origen de una orden de venta."""
    source_type = _sales_order_initial_source_type(from_request_id, from_quotation_id) or None
    source_id = from_quotation_id or from_request_id
    source = database.session.get(SalesQuotation, from_quotation_id) if from_quotation_id else None
    if from_request_id:
        source = database.session.get(SalesRequest, from_request_id)
    return source_type, source_id, source


def create_sales_order_from_lines(
    *,
    company: str | None,
    customer_id: str | None,
    posting_date: date | None,
    transaction_currency: str | None,
    lines: Sequence[Mapping[str, Any]],
    remarks: str | None = None,
    naming_series: str | None = None,
    strict_prices: bool = True,
    reserve_stock: bool = False,
) -> SalesOrder:
    """Crea una orden de venta desde líneas estructuradas.

    Es el punto de entrada para integraciones que no provienen de un formulario
    HTTP. Valida cliente, artículos, bodega, UOM y precios con las reglas del
    flujo de ventas. Si ``reserve_stock`` es verdadero, crea la orden y reserva
    todas sus líneas en el mismo savepoint. No confirma la transacción: el
    adaptador debe hacer ``commit`` o ``rollback`` junto con su registro de
    idempotencia. La autorización por compañía corresponde al adaptador.
    """
    if posting_date is None:
        raise ValueError(_("La fecha de la orden de venta es obligatoria."))
    resolved_company, resolved_currency = validate_immutable_header(None, company, transaction_currency)
    if not resolved_company:
        raise ValueError(_("La compañía de la orden de venta es obligatoria."))
    customer = _validated_customer(customer_id, resolved_company)
    # Un fallo en cualquier línea no debe dejar una cabecera huérfana en la
    # sesión del adaptador. El savepoint revierte solo este documento y
    # conserva el trabajo previo del llamador.
    with database.session.begin_nested():
        order = SalesOrder(
            customer_id=customer_id,
            customer_name=customer.name if customer else None,
            company=resolved_company,
            posting_date=posting_date,
            transaction_currency=resolved_currency,
            base_currency=company_currency(resolved_company),
            remarks=remarks,
            docstatus=0,
        )
        database.session.add(order)
        database.session.flush()
        assign_document_identifier(
            document=order,
            entity_type="sales_order",
            posting_date_raw=posting_date,
            naming_series_id=naming_series,
        )
        total = Decimal("0")
        seen_items: set[str] = set()
        for line in lines:
            total += _create_sales_order_line_from_mapping(
                order,
                line,
                seen_items,
                strict_prices=strict_prices,
            )
        if not seen_items:
            raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
        _set_sales_document_totals(order, total)
        if reserve_stock:
            _validate_and_reserve_stock_for_sales_order(order)
        database.session.flush()
    return order


def create_sales_request_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create an idempotent O2C customer request draft through Cacao."""
    try:
        return _create_sales_request_draft_via_mcp(payload, idempotency_key=idempotency_key)
    except Exception:
        database.session.rollback()
        raise


def _create_sales_request_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create a sales-flow starting document using official item validation."""
    import json
    from hashlib import sha256

    from cacao_accounting.audit_trail_service import log_create
    from cacao_accounting.config_values import get_or_create_config_value, set_config_value
    from cacao_accounting.internal_control_service import audit_actor

    if not isinstance(payload, Mapping):
        raise ValueError(_("Los datos del pedido de venta deben ser un objeto."))
    allowed_fields = {"company_id", "customer_id", "posting_date", "transaction_currency", "remarks", "lines"}
    if set(payload) - allowed_fields:
        raise ValueError(_("El payload contiene campos no permitidos para el pedido MCP."))
    user_id = str(getattr(current_user, "id", "") or "")
    if not user_id or not getattr(current_user, "is_authenticated", False):
        abort(403)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError(str(_IDEMPOTENCY_KEY_LENGTH_ERROR))
    company = _required_delivery_mcp_text(payload.get("company_id"), "company_id", maximum=10)
    posting_date_text = _required_delivery_mcp_text(payload.get("posting_date"), "posting_date", maximum=10)
    currency = _required_delivery_mcp_text(payload.get("transaction_currency"), "transaction_currency", maximum=3)
    customer_id = _optional_sales_mcp_text(payload.get("customer_id"), "customer_id", maximum=26) or None
    remarks = _optional_sales_mcp_text(payload.get("remarks"), "remarks", maximum=1000)
    lines = payload.get("lines")
    if not isinstance(lines, list) or not lines or len(lines) > 500:
        raise ValueError(_("El pedido de venta debe tener entre 1 y 500 líneas."))
    safe_lines = [_normalize_sales_request_line(line) for line in lines]
    safe_payload = {
        "company_id": company,
        "customer_id": customer_id,
        "posting_date": posting_date_text,
        "transaction_currency": currency,
        "remarks": remarks,
        "lines": safe_lines,
    }
    fingerprint = sha256(json.dumps(safe_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    key_digest = sha256(f"{user_id}\0{company}\0{idempotency_key}".encode()).hexdigest()[:40]
    config_key = f"mcp_s_r_{key_digest}"
    reservation = get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")
    if reservation.startswith(_IDEMPOTENCY_CREATED_PREFIX):
        return _existing_mcp_sales_request(reservation, fingerprint)
    if reservation != f"pending|{fingerprint}":
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))

    posting_date = _parse_date(posting_date_text)
    if posting_date is None:
        raise ValueError(_("La fecha del pedido de venta debe ser válida."))
    exige_acceso_compania("sales", company, "crear")
    resolved_company, resolved_currency = validate_immutable_header(None, company, currency)
    if not resolved_company or not resolved_currency:
        raise ValueError(_("La compañía y la moneda del pedido de venta son obligatorias."))
    company, currency = resolved_company, resolved_currency
    customer = _validated_customer(customer_id, company)
    request_document = SalesRequest(
        customer_id=customer_id,
        customer_name=customer.name if customer else None,
        company=company,
        transaction_currency=currency,
        base_currency=company_currency(company),
        posting_date=posting_date,
        remarks=remarks,
        docstatus=0,
        created_by=user_id,
        modified_by=user_id,
    )
    form_values = _sales_request_form_values(safe_lines)
    with audit_actor(user_id, str(getattr(current_user, "name", None) or user_id)):
        database.session.add(request_document)
        database.session.flush()
        assign_document_identifier(
            document=request_document, entity_type="sales_request", posting_date_raw=posting_date, naming_series_id=None
        )
        total_qty, total = _save_sales_request_items(request_document.id, form_values)
        _set_sales_document_totals(request_document, total)
        log_create(request_document, comment=f"source=mcp; operation=create_draft; idempotency_sha256={key_digest}")
        set_config_value(config_key, f"{_IDEMPOTENCY_CREATED_PREFIX}{request_document.id}|{fingerprint}")
        database.session.commit()
    return _mcp_sales_request_result(request_document, total_qty)


def _normalize_sales_request_line(line: Any) -> dict[str, Any]:
    """Validate and normalize one structured sales-request line."""
    allowed = {"item_code", "qty", "rate", "uom", "description", "discount_percentage", "discount_amount"}
    if not isinstance(line, Mapping) or set(line) - allowed:
        raise ValueError(_("Cada línea del pedido de venta debe usar el esquema permitido."))
    percentage = coerce_decimal(line.get("discount_percentage", 0), "discount_percentage", non_negative=True)
    if percentage > 100:
        raise ValueError(_("El descuento porcentual no puede superar el 100%."))
    discount_amount = coerce_decimal(line.get("discount_amount", 0), "discount_amount", non_negative=True)
    if percentage and discount_amount:
        raise ValueError(str(_MUTUALLY_EXCLUSIVE_DISCOUNT_ERROR))
    return {
        "item_code": _required_delivery_mcp_text(line.get("item_code"), "item_code", maximum=26),
        "qty": str(coerce_decimal(line.get("qty"), "cantidad", positive=True)),
        "rate": str(coerce_decimal(line.get("rate", 0), "precio", non_negative=True, max_fractional_digits=8)),
        "uom": _optional_sales_mcp_text(line.get("uom"), "uom", maximum=20),
        "description": _optional_sales_mcp_text(line.get("description"), "description", maximum=500),
        "discount_percentage": str(percentage),
        "discount_amount": str(discount_amount),
    }


def _optional_sales_mcp_text(value: Any, field: str, *, maximum: int) -> str:
    """Return bounded optional MCP text without accepting non-text values."""
    if value is None:
        return ""
    if not isinstance(value, str) or len(value.strip()) > maximum:
        raise ValueError(_("El campo %(field)s supera el límite permitido.") % {"field": field})
    return value.strip()


def _sales_request_form_values(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """Adapt MCP line objects to the official indexed sales-request service."""
    values: dict[str, Any] = {}
    for index, line in enumerate(lines):
        for field in ("item_code", "qty", "rate", "uom", "description", "discount_percentage", "discount_amount"):
            values[f"{field}_{index}"] = line[field]
    return values


def _mcp_sales_request_result(document: SalesRequest, total_qty: Decimal) -> dict[str, Any]:
    """Return a stable summary of a created sales request."""
    return {
        "id": document.id,
        "document_no": getattr(document, "document_no", None),
        "company_id": document.company,
        "customer_id": document.customer_id,
        "posting_date": document.posting_date.isoformat() if document.posting_date else None,
        "transaction_currency": document.transaction_currency,
        "total_qty": str(total_qty),
        "grand_total": str(getattr(document, "grand_total", None) or getattr(document, "total", 0)),
        "docstatus": int(document.docstatus or 0),
        "status": str(document.status or ""),
    }


def _existing_mcp_sales_request(reservation: str, fingerprint: str) -> dict[str, Any]:
    """Return an earlier sales request only for an identical retry."""
    parts = reservation.split("|", 2)
    if len(parts) != 3 or parts[2] != fingerprint:
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    document = database.session.get(SalesRequest, parts[1])
    if document is None:
        raise ValueError(_("El pedido de venta asociado a la clave ya no existe."))
    total_qty = sum(
        (
            Decimal(str(line.qty or 0))
            for line in database.session.execute(
                database.select(SalesRequestItem).filter_by(sales_request_id=document.id)
            ).scalars()
        ),
        Decimal("0"),
    )
    return _mcp_sales_request_result(document, total_qty)


def create_sales_order_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create an idempotent O2C sales-order draft through the official service."""
    try:
        return _create_sales_order_draft_via_mcp(payload, idempotency_key=idempotency_key)
    except Exception:
        database.session.rollback()
        raise


def _create_sales_order_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Validate and persist one sales-order draft without reserving stock."""
    import json
    from hashlib import sha256

    from cacao_accounting.audit_trail_service import log_create
    from cacao_accounting.config_values import get_or_create_config_value, set_config_value
    from cacao_accounting.internal_control_service import audit_actor

    if not isinstance(payload, Mapping):
        raise ValueError(_("Los datos de la orden de venta deben ser un objeto."))
    user_id = str(getattr(current_user, "id", "") or "")
    if not user_id or not getattr(current_user, "is_authenticated", False):
        abort(403)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError(str(_IDEMPOTENCY_KEY_LENGTH_ERROR))
    company = _required_delivery_mcp_text(payload.get("company_id"), "company_id", maximum=10)
    customer_id = _required_delivery_mcp_text(payload.get("customer_id"), "customer_id", maximum=26)
    posting_date = _required_delivery_mcp_text(payload.get("posting_date"), "posting_date", maximum=10)
    transaction_currency = payload.get("transaction_currency")
    lines = payload.get("lines")
    if not isinstance(transaction_currency, str) or len(transaction_currency) != 3:
        raise ValueError(_("La moneda de la orden de venta debe contener tres caracteres."))
    if not isinstance(lines, list) or not lines or len(lines) > 500:
        raise ValueError(_("La orden de venta debe tener entre 1 y 500 líneas."))
    safe_payload = {
        "company_id": company,
        "customer_id": customer_id,
        "posting_date": posting_date,
        "transaction_currency": transaction_currency,
        "remarks": payload.get("remarks"),
        "lines": lines,
    }
    fingerprint = sha256(json.dumps(safe_payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    key_digest = sha256(f"{user_id}\0{company}\0{idempotency_key}".encode()).hexdigest()[:40]
    config_key = f"mcp_s_o_{key_digest}"
    reservation = get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")
    if reservation.startswith(_IDEMPOTENCY_CREATED_PREFIX):
        return _existing_mcp_sales_order(reservation, fingerprint)
    if reservation != f"pending|{fingerprint}":
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    parsed_date = _parse_date(posting_date)
    if parsed_date is None:
        raise ValueError(_("La fecha de la orden de venta debe ser válida."))
    exige_acceso_compania("sales", company, "crear")
    with audit_actor(user_id, str(getattr(current_user, "name", None) or user_id)):
        order = create_sales_order_from_lines(
            company=company,
            customer_id=customer_id,
            posting_date=parsed_date,
            transaction_currency=transaction_currency,
            lines=lines,
            remarks=payload.get("remarks"),
            reserve_stock=False,
        )
        order.created_by = user_id
        order.modified_by = user_id
        log_create(order, comment=f"source=mcp; operation=create_draft; idempotency_sha256={key_digest}")
        set_config_value(config_key, f"{_IDEMPOTENCY_CREATED_PREFIX}{order.id}|{fingerprint}")
        database.session.flush()
        database.session.commit()
    return _mcp_sales_order_result(order)


def _mcp_sales_order_result(order: SalesOrder) -> dict[str, Any]:
    """Return a stable summary for one draft sales order."""
    lines = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=order.id)).scalars().all()
    qty = sum((Decimal(str(line.qty or 0)) for line in lines), Decimal("0"))
    return {
        "id": order.id,
        "document_no": getattr(order, "document_no", None),
        "company_id": order.company,
        "customer_id": order.customer_id,
        "posting_date": order.posting_date.isoformat() if order.posting_date else None,
        "transaction_currency": order.transaction_currency,
        "total_qty": str(qty),
        "grand_total": str(getattr(order, "grand_total", None) or getattr(order, "total", 0)),
        "docstatus": int(order.docstatus or 0),
        "status": str(order.status or ""),
    }


def _existing_mcp_sales_order(reservation: str, fingerprint: str) -> dict[str, Any]:
    """Return a prior order draft for an identical idempotent retry."""
    parts = reservation.split("|", 2)
    if len(parts) != 3 or parts[2] != fingerprint:
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    order = database.session.get(SalesOrder, parts[1])
    if order is None:
        raise ValueError(_("La orden de venta asociada a la clave de idempotencia ya no existe."))
    return _mcp_sales_order_result(order)


def _create_sales_order_line_from_mapping(
    order: SalesOrder,
    line: Mapping[str, Any],
    seen_items: set[str],
    *,
    strict_prices: bool,
) -> Decimal:
    """Valida una línea estructurada y agrega su importe neto al total."""
    if not isinstance(line, Mapping):
        raise ValueError(_("La línea de la orden de venta es inválida."))
    item_code = str(line.get("item_code") or "").strip()
    if not item_code:
        raise ValueError(_("El código de artículo es obligatorio."))
    if item_code in seen_items:
        raise DocumentFlowError(_msg_item_repetido(item_code), 400)
    item = _require_sale_item(item_code)
    qty = coerce_decimal(line.get("qty"), _("cantidad"))
    _require_positive_qty(item_code, qty)
    uom = str(line.get("uom") or "").strip() or item.default_uom
    rate = _structured_sales_line_rate(order, item_code, qty, uom, line, strict_prices=strict_prices)
    from cacao_accounting.currency_precision import quantize_currency_amount

    gross_amount = quantize_currency_amount(qty * rate, order.transaction_currency)
    discount_percentage, discount_amount, amount = _structured_line_discount(line, gross_amount, order.transaction_currency)
    warehouse = str(line.get("warehouse") or "").strip() or None
    if warehouse:
        _require_sales_warehouse(order.company, warehouse)
    sales_line = SalesOrderItem(
        sales_order_id=order.id,
        item_code=item_code,
        item_name=str(line.get("item_name") or item.name or "")[:200] or None,
        description=line.get("description") or None,
        qty=qty,
        uom=uom,
        qty_in_base_uom=convert_item_qty(item_code, qty, uom, item.default_uom),
        rate=rate,
        amount=amount,
        discount_percentage=discount_percentage,
        discount_amount=discount_amount,
        warehouse=warehouse,
    )
    database.session.add(sales_line)
    database.session.flush()
    seen_items.add(item_code)
    return amount


def _structured_sales_line_rate(
    order: SalesOrder,
    item_code: str,
    qty: Decimal,
    uom: str,
    line: Mapping[str, Any],
    *,
    strict_prices: bool,
) -> Decimal:
    """Resuelve el precio de una línea estructurada y evita tarifas manuales."""
    supplied_rate = line.get("rate")
    resolved = resolve_sales_catalog_price(
        str(order.company),
        order.customer_id,
        item_code,
        qty,
        uom,
        order.posting_date,
        order.transaction_currency,
    )
    if supplied_rate in (None, ""):
        if resolved is None:
            raise ValueError(
                _("No existe un precio vigente para el item %(item_code)s en la lista de precios aplicable.")
                % {"item_code": item_code}
            )
        return resolved.price
    rate = coerce_decimal(supplied_rate, _("precio"), non_negative=True, max_fractional_digits=8)
    if strict_prices and (resolved is None or rate != resolved.price):
        raise ValueError(_("El precio de la línea no coincide con el catálogo de ventas vigente."))
    return rate


def _structured_line_discount(
    line: Mapping[str, Any], gross_amount: Decimal, currency: str
) -> tuple[Decimal | None, Decimal | None, Decimal]:
    """Valida descuentos porcentuales o por importe de una línea estructurada."""
    percentage = coerce_decimal(line.get("discount_percentage") or "0", _("descuento"))
    amount = coerce_decimal(line.get("discount_amount") or "0", _("descuento"))
    if percentage < 0 or percentage > 100 or amount < 0:
        raise ValueError(_("El descuento de línea debe estar entre 0% y 100% y no puede ser negativo."))
    if percentage and amount:
        raise ValueError(str(_MUTUALLY_EXCLUSIVE_DISCOUNT_ERROR))
    if percentage:
        from cacao_accounting.currency_precision import quantize_currency_amount

        amount = quantize_currency_amount(gross_amount * percentage / Decimal("100"), currency)
    if amount > gross_amount:
        raise ValueError(_("El descuento de línea no puede exceder el importe bruto."))
    from cacao_accounting.currency_precision import quantize_currency_amount

    amount = quantize_currency_amount(amount, currency)
    return percentage or None, amount or None, quantize_currency_amount(gross_amount - amount, currency)


def _handle_sales_order_new_post(from_quotation_id, from_request_id):

    try:
        customer_id = request.form.get("customer_id") or None
        posting_date = _parse_date(request.form.get("posting_date"))
        source_type, source_id, source = _sales_order_source(from_quotation_id, from_request_id)
        if isinstance(source, SalesQuotation):
            validate_sales_quotation_expiry(source, posting_date)
        company, transaction_currency = validate_immutable_header(
            source,
            request.form.get("company") or None,
            request.form.get("currency") or request.form.get("transaction_currency") or None,
        )
        exige_acceso_compania("sales", company, "crear")
        customer = _validated_customer(customer_id, company)
        orden = SalesOrder(
            customer_id=customer_id,
            customer_name=customer.name if customer else None,
            sales_quotation_id=from_quotation_id or None,
            company=company,
            posting_date=posting_date,
            transaction_currency=transaction_currency,
            base_currency=company_currency(company),
            remarks=request.form.get("remarks"),
            docstatus=0,
        )
        _copy_sales_logistics(orden, source, request.form)
        database.session.add(orden)
        database.session.flush()
        assign_document_identifier(
            document=orden,
            entity_type="sales_order",
            posting_date_raw=posting_date,
            naming_series_id=request.form.get("naming_series") or None,
        )
        _total_qty, total = _save_sales_order_items(orden.id)
        if source_type and source_id:
            order_items = (
                database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=orden.id)).scalars().all()
            )
            _validate_sales_source_link(orden, source_type, source_id, order_items)
        _set_sales_document_totals(orden, total)
        database.session.commit()
        flash(_("Orden de venta creada correctamente."), "success")
        return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=orden.id))
    except IdentifierConfigurationError as exc:
        database.session.rollback()
        flash_error(exc)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    except SQLAlchemyError as exc:
        database.session.rollback()
        flash(_("Error inesperado al crear la orden de venta: %(error)s") % {"error": exc}, "danger")


def _handle_sales_quotation_edit_post(registro):
    if not check_document_version(registro, request.form.get("version")):
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=registro.id))
    before_state = _capture_sales_state(registro)
    revert_relations_for_target("sales_quotation", registro.id, reason="draft_edited")
    refresh_source_caches_for_target("sales_quotation", registro.id)
    customer_id = request.form.get("customer_id") or None
    try:
        customer = _validated_customer(customer_id, registro.company)
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=registro.id))
    registro.customer_id = customer_id
    registro.customer_name = customer.name if customer else None
    requested_company = request.form.get("company") or registro.company
    if requested_company != registro.company:
        database.session.rollback()
        flash(str(DOCUMENT_COMPANY_IMMUTABLE_MSG), "danger")
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=registro.id))
    try:
        registro.posting_date = _parse_date(request.form.get("posting_date"))
        registro.valid_until = _parse_date(request.form.get("valid_until")) if request.form.get("valid_until") else None
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=registro.id))
    registro.remarks = request.form.get("remarks")
    for item in database.session.execute(
        database.select(SalesQuotationItem).filter_by(sales_quotation_id=registro.id)
    ).scalars():
        database.session.delete(item)
    try:
        _total_qty, total = _save_sales_quotation_items(registro.id)
        _set_sales_document_totals(registro, total)
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=registro.id))
    after_state = _capture_sales_state(registro)
    log_update(registro, before=before_state, after=after_state)
    if not commit_document_edit():
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=registro.id))
    flash(_("Cotización de venta actualizada correctamente."), "success")
    return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=registro.id))


def _handle_delivery_note_edit_post(registro):
    if not check_document_version(registro, request.form.get("version")):
        return redirect(url_for(_ENDPOINT_ENTREGA, note_id=registro.id))
    before_state = _capture_sales_state(registro)
    revert_relations_for_target("delivery_note", registro.id, reason="draft_edited")
    refresh_source_caches_for_target("delivery_note", registro.id)
    customer_id = request.form.get("customer_id") or None
    try:
        customer = _validated_delivery_customer(customer_id, registro.company)
        _validate_delivery_customer_source(registro, customer_id)
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(_ENDPOINT_ENTREGA, note_id=registro.id))
    registro.customer_id = customer_id
    registro.customer_name = customer.name if customer else None
    requested_company = request.form.get("company") or registro.company
    if requested_company != registro.company:
        database.session.rollback()
        flash(str(DOCUMENT_COMPANY_IMMUTABLE_MSG), "danger")
        return redirect(url_for(_ENDPOINT_ENTREGA, note_id=registro.id))
    try:
        registro.posting_date = _parse_date(request.form.get("posting_date"))
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(_ENDPOINT_ENTREGA, note_id=registro.id))
    registro.remarks = request.form.get("remarks")
    for item in database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=registro.id)).scalars():
        database.session.delete(item)
    try:
        _total_qty, total = _save_delivery_note_items(registro.id)
        _set_sales_document_totals(registro, total)
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(_ENDPOINT_ENTREGA, note_id=registro.id))
    after_state = _capture_sales_state(registro)
    log_update(registro, before=before_state, after=after_state)
    if not commit_document_edit():
        return redirect(url_for(_ENDPOINT_ENTREGA, note_id=registro.id))
    flash(_("Nota de entrega actualizada correctamente."), "success")
    return redirect(url_for(_ENDPOINT_ENTREGA, note_id=registro.id))


def _execute_delivery_note_cancellation(
    registro: DeliveryNote,
    note_id: str,
    reason: str | None = None,
    actor_user_id: str | None = None,
    cancellation_date: Any = None,
) -> None:
    """Ejecuta la cancelacion de una nota de entrega y restaura reservas."""
    cancel_document(
        registro,
        reason=reason,
        actor_user_id=actor_user_id,
        cancellation_date=cancellation_date,
    )  # type: ignore[misc]
    _restore_reservation_for_delivery_note(registro)
    revert_relations_for_target("delivery_note", note_id)
    refresh_source_caches_for_target("delivery_note", note_id)
    log_cancel(registro)
    database.session.commit()


def _sales_invoice_sources_and_type(formulario) -> dict[str, Any]:
    f_order = request.args.get("from_order") or request.form.get("from_order")
    f_note = request.args.get("from_note") or request.form.get("from_note")
    f_invoice = request.args.get("from_invoice") or request.form.get("from_invoice")
    f_return = request.args.get("from_return") or request.form.get("from_return")
    f_invoice_id = f_invoice or f_return
    doc_type = (
        request.args.get("document_type")
        or request.form.get("document_type")
        or ("sales_invoice" if not f_invoice_id else "sales_credit_note")
    )
    formulario.is_return.data = doc_type in ("sales_credit_note", "sales_return")
    orden_origen = database.session.get(SalesOrder, f_order) if f_order else None
    entrega_origen = database.session.get(DeliveryNote, f_note) if f_note else None
    factura_origen = database.session.get(SalesInvoice, f_invoice_id) if f_invoice_id else None
    for origen in (orden_origen, entrega_origen, factura_origen):
        if origen is not None:
            _require_sales_document_access(origen, "consultar")
    return {
        "from_order_id": f_order,
        "from_note_id": f_note,
        "from_invoice_id": f_invoice_id,
        "from_return_id": f_return,
        "document_type": doc_type,
        "orden_origen": orden_origen,
        "entrega_origen": entrega_origen,
        "factura_origen": factura_origen,
    }


def _sales_invoice_catalogs() -> tuple[list[dict[str, str | None]], list[dict[str, str]]]:
    """Load sales invoice catalogs with batch/serial controls for the transaction grid."""
    items = transaction_form_item_catalog()
    uoms = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    return items, uoms


def _sales_invoice_source(invoice: SalesInvoice, reversal_of: str | None) -> SalesOrder | DeliveryNote | SalesInvoice | None:
    """Obtiene el primer documento origen asociado a una factura de venta."""
    source = database.session.get(SalesOrder, invoice.sales_order_id) if invoice.sales_order_id else None
    if not source and invoice.delivery_note_id:
        source = database.session.get(DeliveryNote, invoice.delivery_note_id)
    if not source and reversal_of:
        source = database.session.get(SalesInvoice, reversal_of)
    return source


def _sales_invoice_has_source_flow(invoice: SalesInvoice, source_type: str, source_id: str) -> bool:
    """Return whether an order or delivery note belongs to an invoice's active flow."""
    if source_type == "sales_order":
        if invoice.sales_order_id == source_id:
            return True
        if invoice.delivery_note_id:
            delivery = database.session.get(DeliveryNote, invoice.delivery_note_id)
            if delivery is not None and delivery.sales_order_id == source_id:
                return True
    elif source_type == "delivery_note":
        if invoice.delivery_note_id == source_id:
            return True
        # #2354: compartir la orden no vincula la entrega con esta factura.
        # Solo la entrega de cabecera o una relación documental activa cuentan;
        # las entregas parciales legítimas se registran como DocumentRelation.
    else:
        return False

    relation_id = database.session.execute(
        database.select(DocumentRelation.id)
        .where(
            DocumentRelation.source_type == source_type,
            DocumentRelation.source_id == source_id,
            DocumentRelation.target_type == "sales_invoice",
            DocumentRelation.target_id == invoice.id,
            DocumentRelation.status == "active",
        )
        .limit(1)
    ).scalar_one_or_none()
    return relation_id is not None


def _validate_sales_reversal_source_links(
    invoice: SalesInvoice,
    order_id: str | None,
    delivery_note_id: str | None,
) -> None:
    """Reject note links that do not belong to the invoice being reversed."""
    if order_id:
        order = database.session.get(SalesOrder, order_id)
        if order is None or not _sales_invoice_has_source_flow(invoice, "sales_order", order_id):
            raise ValueError(_("La orden indicada no pertenece al flujo de la factura origen."))
    if delivery_note_id:
        delivery = database.session.get(DeliveryNote, delivery_note_id)
        if delivery is None or not _sales_invoice_has_source_flow(invoice, "delivery_note", delivery_note_id):
            raise ValueError(_("La nota de entrega indicada no pertenece al flujo de la factura origen."))
        if order_id and delivery.sales_order_id != order_id:
            raise ValueError(_("La nota de entrega no pertenece a la orden de venta indicada."))


def _validate_sales_reversal_document(note: SalesInvoice) -> None:
    """Validate the reversal invoice currency and source links for a saved note."""
    if not note.reversal_of:
        return
    source = database.session.get(SalesInvoice, note.reversal_of)
    if source is None:
        return
    if effective_currency(note) != effective_currency(source):
        raise ValueError(_("La nota y la factura origen deben usar la misma moneda."))
    _validate_sales_reversal_source_links(source, note.sales_order_id, note.delivery_note_id)


def _prepare_sales_invoice_creation() -> dict[str, Any]:
    """Resuelve origen, tipo documental y permisos para una factura de venta."""
    document_type = request.form.get("document_type") or "sales_invoice"
    validate_sales_invoice_document_type(document_type)
    posting_date = _parse_date(request.form.get("posting_date"))
    reversal_of = _sales_reversal_source(document_type)
    source_company = request.form.get("company") or None
    from_order_id = request.form.get("from_order") or None
    from_note_id = request.form.get("from_note") or None
    source_id = from_order_id or from_note_id or reversal_of
    if from_order_id:
        source_model = SalesOrder
    elif from_note_id:
        source_model = DeliveryNote
    else:
        source_model = SalesInvoice
    source_document = database.session.get(source_model, source_id) if source_id else None
    reversal_invoice = database.session.get(SalesInvoice, reversal_of) if reversal_of else None
    source_company = getattr(source_document, "company", None) or source_company
    exige_acceso_compania("sales", source_company, "crear")
    _validated_customer(request.form.get("customer_id") or None, request.form.get("company") or source_company)
    if reversal_of:
        _validate_reversal_of(
            reversal_of,
            request.form.get("customer_id"),
            request.form.get("company"),
        )
        if reversal_invoice is not None:
            _validate_sales_reversal_source_links(reversal_invoice, from_order_id, from_note_id)
    return {
        "document_type": document_type,
        "posting_date": posting_date,
        "reversal_of": reversal_of,
        "from_order_id": from_order_id,
        "from_note_id": from_note_id,
        "reversal_invoice": reversal_invoice,
    }


def _resolve_sales_tax_template(
    *,
    company: str | None,
    customer_id: str | None,
    explicit_template_id: str | None,
    transaction_currency: str | None,
) -> str | None:
    """Resuelve la plantilla documental o la configurada para el cliente."""
    template_id = explicit_template_id
    if not template_id and customer_id and company:
        template_id = database.session.execute(
            database.select(CompanyParty.tax_template_id).filter_by(
                company=company,
                party_id=customer_id,
                is_active=True,
            )
        ).scalar_one_or_none()
    if not template_id:
        return None
    template = database.session.get(TaxTemplate, template_id)
    if template is None or not template.is_active:
        raise ValueError(_("La plantilla de impuestos seleccionada no existe o está inactiva."))
    if template.company not in (None, company):
        raise ValueError(_("La plantilla de impuestos debe pertenecer a la misma compañía."))
    if template.template_type != "selling":
        raise ValueError(_("La plantilla seleccionada no corresponde a ventas."))
    if template.currency and transaction_currency and template.currency != transaction_currency:
        raise ValueError(_("La moneda de la plantilla no coincide con la moneda de la factura."))
    return template_id


def _sales_invoice_line_source_pairs(form: Mapping[str, Any]) -> set[tuple[str, str]]:
    """Devuelve los documentos origen distintos referenciados por las líneas."""
    sources: set[tuple[str, str]] = set()
    for index, item_code in form_line_items(form, "item_code"):
        if not item_code.strip():
            continue
        source_type = str(form.get(f"source_type_{index}") or "").strip()
        source_id = str(form.get(f"source_id_{index}") or "").strip()
        if source_type and source_id:
            sources.add((normalize_doctype(source_type), source_id))
    return sources


def _sales_invoice_header_source_links(context: dict[str, Any], form: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Conserva vínculos de cabecera solo cuando corresponden a la única fuente.

    Una factura consolidada de varias remisiones/órdenes se traza por las
    relaciones de sus líneas; fijar en la cabecera uno de los documentos
    haría que la validación de origen exija que todas las líneas pertenezcan
    a ese único documento.
    """
    line_sources = _sales_invoice_line_source_pairs(form)
    order_id = context["from_order_id"]
    delivery_id = context["from_note_id"]
    if len(line_sources) > 1:
        return None, None
    if line_sources:
        if order_id and ("sales_order", str(order_id)) not in line_sources:
            order_id = None
        if delivery_id and ("delivery_note", str(delivery_id)) not in line_sources:
            delivery_id = None
    return order_id, delivery_id


def _build_sales_invoice_from_context(context: dict[str, Any]) -> SalesInvoice:
    """Construye el documento de venta con los valores normalizados del formulario."""
    document_type = context["document_type"]
    customer_id = request.form.get("customer_id") or None
    company = request.form.get("company") or None
    customer = _validated_customer(customer_id, company)
    transaction_currency = request.form.get("transaction_currency") or request.form.get("currency") or None
    source_template_id = None
    if context["from_order_id"]:
        source_order = database.session.get(SalesOrder, context["from_order_id"])
        source_template_id = getattr(source_order, "tax_template_id", None)
    tax_template_id = _resolve_sales_tax_template(
        company=company,
        customer_id=customer_id,
        explicit_template_id=request.form.get("tax_template_id") or source_template_id,
        transaction_currency=transaction_currency,
    )
    sales_order_id, delivery_note_id = _sales_invoice_header_source_links(context, request.form)
    return SalesInvoice(
        customer_id=customer_id,
        customer_name=customer.name if customer else None,
        company=request.form.get("company") or None,
        posting_date=context["posting_date"],
        document_type=document_type,
        sales_order_id=sales_order_id,
        delivery_note_id=delivery_note_id,
        tax_template_id=tax_template_id,
        transaction_currency=transaction_currency,
        update_inventory=bool(request.form.get("update_inventory"))
        and document_type not in ("sales_credit_note", "sales_debit_note", "sales_return"),
        defer_delivery=request.form.get("defer_delivery") == "1"
        and bool(request.form.get("update_inventory"))
        and document_type not in ("sales_credit_note", "sales_debit_note", "sales_return"),
        is_return=document_type in ("sales_credit_note", "sales_return"),
        reversal_of=context["reversal_of"],
        remarks=request.form.get("remarks"),
        docstatus=0,
    )


def _validate_sales_reversal_submission(note: SalesInvoice, *, lock_source: bool = False) -> None:
    """Validate a sales note's reversal flow, currency and remaining balance."""
    if not note.reversal_of:
        return
    _validate_sales_reversal_document(note)
    note_amount = (
        Decimal(str(note.grand_total or "0")) if note.document_type in {"sales_credit_note", "sales_return"} else None
    )
    _validate_reversal_of(
        note.reversal_of,
        note.customer_id,
        note.company,
        note_amount=note_amount,
        document_type=note.document_type,
        posting_date=note.posting_date,
        lock_source=lock_source,
    )


def _create_sales_invoice_from_form():
    """Crea una factura de venta desde los datos del formulario."""
    factura = None
    try:
        context = _prepare_sales_invoice_creation()
        factura = _build_sales_invoice_from_context(context)
        source = _sales_invoice_source(factura, context["reversal_of"])
        _copy_sales_logistics(factura, source, request.form)
        database.session.add(factura)
        database.session.flush()
        assign_document_identifier(
            document=factura,
            entity_type="sales_invoice",
            posting_date_raw=context["posting_date"],
            naming_series_id=request.form.get("naming_series") or None,
        )
        _total_qty, total = _save_sales_invoice_items(factura.id)
        items = (
            database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=factura.id)).scalars().all()
        )
        source = _validate_sales_invoice_source_links(factura, items) or source
        grand_total = calculate_document_total_with_taxes(
            factura, total, items, request.form.get("tax_summary_payload"), request.form.get("tax_lines_payload")
        )
        currency_source = context["reversal_invoice"] or source
        _set_sales_invoice_totals(factura, total, grand_total, currency_source)
        _validate_sales_reversal_submission(factura)
        _persist_sales_invoice_fiscal_snapshot(factura)
        stock_warnings = sales_invoice_stock_warning_messages(factura, items)
        database.session.commit()
        success_message = {
            "sales_credit_note": _("Nota de crédito de venta creada correctamente."),
            "sales_debit_note": _("Nota de débito de venta creada correctamente."),
            "sales_return": _("Devolución de venta creada correctamente."),
        }.get(factura.document_type, _("Factura de venta creada correctamente."))
        flash(success_message, "success")
        for warning in stock_warnings:
            flash(_(warning), "warning")
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=factura.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return None


def _sales_reversal_source(document_type: str) -> str | None:
    """Obtiene la factura origen para una nota de crédito, débito o devolución."""
    if document_type not in ("sales_credit_note", "sales_debit_note", "sales_return"):
        return None
    return request.form.get("from_invoice") or request.form.get("from_return") or None


def _persist_sales_reversal_relation(invoice: SalesInvoice) -> None:
    """Persist the invoice-to-credit-note relation used by AR outstanding."""
    if invoice.document_type not in {"sales_credit_note", "sales_debit_note", "sales_return"} or not invoice.reversal_of:
        return
    source = database.session.get(SalesInvoice, invoice.reversal_of)
    if source is None:
        return
    target_type = invoice.document_type
    relation = (
        database.session.execute(
            database.select(DocumentRelation)
            .filter_by(
                source_type="sales_invoice",
                source_id=invoice.reversal_of,
                target_type=target_type,
                target_id=invoice.id,
                relation_type="invoice_reversal",
            )
            .order_by(DocumentRelation.revision.desc())
        )
        .scalars()
        .first()
    )
    amount = Decimal(str(invoice.grand_total or "0"))
    if relation:
        if relation.status == "active":
            _refresh_sales_reversal_source(invoice)
            return
        if relation.status == "active":
            from cacao_accounting.internal_control_service import flow_evidence_transition

            with flow_evidence_transition(relation):
                relation.status = "reverted"
                relation.reversed_at = utcnow()
                relation.reversal_reason = "reversal_document_revised"
                database.session.flush()
    if target_type in {"sales_credit_note", "sales_return"}:
        from cacao_accounting.document_flow.payment import compute_outstanding_amount

        # Exclude this note's line relations: they are already present when
        # the header relation is finalized and must not consume its capacity twice.
        amount = min(amount, compute_outstanding_amount(source, exclude_note_id=str(invoice.id)))
    assert_relation_same_party("sales_invoice", invoice.reversal_of, target_type, invoice.id)
    new_relation = DocumentRelation(
        source_type="sales_invoice",
        source_id=invoice.reversal_of,
        source_item_id=None,
        target_type=target_type,
        target_id=invoice.id,
        target_item_id=None,
        company=invoice.company,
        qty=Decimal("1"),
        uom=None,
        rate=amount,
        amount=amount,
        relation_type="invoice_reversal",
        status="active",
    )
    new_relation.revision = next_relation_revision(new_relation)
    database.session.add(new_relation)
    database.session.flush()
    _refresh_sales_reversal_source(invoice)


def _refresh_sales_reversal_source(invoice: SalesInvoice) -> None:
    """Refresh the derived AP/AR balance after appending a reversal link."""
    from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

    refresh_outstanding_amount_cache(invoice)
    source = database.session.get(SalesInvoice, invoice.reversal_of)
    if source:
        refresh_outstanding_amount_cache(source)


def _handle_sales_invoice_edit_post(registro):
    """Maneja edicion de factura de venta.

    ``is_return`` y ``reversal_of`` no se modifican aqui. Son campos
    inmutables despues de la creacion; se preservan del registro existente.
    """
    if not check_document_version(registro, request.form.get("version")):
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=registro.id))
    try:
        customer = _validated_customer(request.form.get("customer_id") or None, registro.company)
        requested_company = request.form.get("company") or registro.company
        if requested_company != registro.company:
            flash(str(DOCUMENT_COMPANY_IMMUTABLE_MSG), "danger")
            return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=registro.id))
        before_state = _capture_sales_state(registro)
        revert_relations_for_target("sales_invoice", registro.id, reason="draft_edited")
        refresh_source_caches_for_target("sales_invoice", registro.id)
        registro.customer_id = request.form.get("customer_id") or None
        registro.customer_name = customer.name if customer else None
        registro.company = requested_company
        registro.posting_date = _parse_date(request.form.get("posting_date"))
        registro.remarks = request.form.get("remarks")
        registro.update_inventory = (
            bool(request.form.get("update_inventory"))
            and not registro.is_return
            and registro.document_type != "sales_debit_note"
        )
        registro.defer_delivery = (
            request.form.get("defer_delivery") == "1" and bool(registro.update_inventory)
            if "defer_delivery" in request.form
            else bool(registro.defer_delivery)
        )
        if registro.reversal_of and (
            before_state.get("customer_id") != registro.customer_id or before_state.get("company") != registro.company
        ):
            _validate_reversal_of(
                registro.reversal_of,
                registro.customer_id,
                registro.company,
            )
        for item in database.session.execute(
            database.select(SalesInvoiceItem).filter_by(sales_invoice_id=registro.id)
        ).scalars():
            database.session.delete(item)
        _total_qty, total = _save_sales_invoice_items(registro.id)
        registro.total = total
        registro.base_total = total
        items = (
            database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=registro.id)).scalars().all()
        )
        if registro.reversal_of:
            source = database.session.get(SalesInvoice, registro.reversal_of)
        else:
            source = _validate_sales_invoice_source_links(registro, items)
        grand_total = calculate_document_total_with_taxes(
            registro, total, items, request.form.get("tax_summary_payload"), request.form.get("tax_lines_payload")
        )
        _set_sales_invoice_totals(registro, total, grand_total, source)
        if registro.reversal_of:
            _validate_sales_reversal_submission(registro)
        warnings = _validate_invoice_prices_against_source(registro, raise_on_violation=False)
        stock_warnings = sales_invoice_stock_warning_messages(registro, items)
        _persist_sales_invoice_fiscal_snapshot(registro)
        after_state = _capture_sales_state(registro)
        log_update(registro, before=before_state, after=after_state)
        if not commit_document_edit():
            return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=registro.id))
        for w in warnings:
            flash(_(w), "warning")
        for warning in stock_warnings:
            flash(_(warning), "warning")
        flash(_("Factura de venta actualizada correctamente."), "success")
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=registro.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=registro.id))


def _cancel_linked_delivery_note(
    invoice: SalesInvoice,
    reason: str | None = None,
    actor_user_id: str | None = None,
    requested_at: Any = None,
) -> None:
    """Cancela la Nota de Entrega vinculada si update_inventory esta activo."""
    if not (invoice.update_inventory and invoice.delivery_note_id):
        return
    dn = database.session.get(DeliveryNote, invoice.delivery_note_id)
    if not dn or dn.docstatus != 1:
        return
    ownership = (
        database.session.execute(
            database.select(DocumentRelation).where(
                DocumentRelation.source_type == "delivery_note",
                DocumentRelation.source_id == dn.id,
                DocumentRelation.target_type == "sales_invoice",
                DocumentRelation.target_id == invoice.id,
                DocumentRelation.relation_type == "invoice_delivery_note",
                DocumentRelation.status == "active",
            )
        )
        .scalars()
        .all()
    )
    if not ownership:
        return
    from cacao_accounting.approval_engine import approved_child_execution
    from cacao_accounting.internal_control_service import flow_evidence_transition

    for relation in ownership:
        with flow_evidence_transition(relation):
            relation.status = "reverted"
            relation.reversed_at = utcnow()
            relation.reversal_reason = "invoice_cancelled"
            database.session.flush()
    with approved_child_execution(invoice, dn, "delivery_note"):
        cancel_document(
            dn,
            reason=reason,
            actor_user_id=actor_user_id,
            cancellation_date=dn.posting_date,
            requested_at=requested_at,
        )  # type: ignore[misc]
    _restore_reservation_for_delivery_note(dn)
    revert_relations_for_target("delivery_note", dn.id)
    refresh_source_caches_for_target("delivery_note", dn.id)
    log_cancel(dn)
    flash(
        _("Se ha cancelado la Nota de Entrega %(document)s asociada.") % {"document": dn.document_no or dn.id},
        "info",
    )


def lock_credit_scope(company: str | None, customer_id: str | None) -> None:
    """Serializa la exposición crediticia por compañía y cliente.

    Debe invocarse antes de cualquier lock documental para conservar un orden
    determinista entre envíos directos y aprobaciones diferidas.
    """
    if not company or not customer_id:
        return
    from cacao_accounting.database import CompanyParty
    from cacao_accounting.default_scope import lock_default_scope

    company_party = database.session.execute(
        database.select(CompanyParty).filter_by(company=company, party_id=customer_id)
    ).scalar_one_or_none()
    if company_party is None:
        return
    if company_party.credit_limit is not None or company_party.block_overdue:
        lock_default_scope("credit_limit", company, customer_id)


def _validate_credit_limit_and_overdue(
    company: str, customer_id: str | None, current_doc_total: Decimal, current_document: Any | None = None
) -> None:
    """Valida el límite de crédito y facturas vencidas de un cliente antes de submit."""
    if not customer_id or not company:
        return

    from cacao_accounting.database import CompanyParty
    from cacao_accounting.document_flow.service import compute_outstanding_amount

    company_party = database.session.execute(
        database.select(CompanyParty).filter_by(company=company, party_id=customer_id)
    ).scalar_one_or_none()

    if not company_party:
        return

    if company_party.credit_limit is not None or company_party.block_overdue:
        lock_credit_scope(company, customer_id)
        database.session.expire(company_party)
        party_query = database.select(CompanyParty).filter_by(company=company, party_id=customer_id)
        if database.session.get_bind().dialect.name != "sqlite":
            party_query = party_query.with_for_update()
        company_party = database.session.execute(party_query).scalar_one()

    invoices = _approved_customer_invoices(company, customer_id)
    if company_party.block_overdue:
        _reject_overdue_invoices(invoices, company_party.payment_terms_id, compute_outstanding_amount)
    if company_party.credit_limit is not None:
        outstanding = sum(
            (
                _sales_base_amount(
                    inv,
                    compute_outstanding_amount(inv),
                    use_stored_total=False,
                )
                for inv in invoices
            ),
            Decimal("0"),
        )
        order_exposure = _approved_customer_order_exposure(company, customer_id, current_document)
        current_doc_base = (
            _sales_base_amount(current_document, current_doc_total) if current_document is not None else current_doc_total
        )
        exposure = outstanding + order_exposure + current_doc_base
        limit = Decimal(str(company_party.credit_limit))
        if exposure > limit:
            base_currency = company_currency(company) or ""
            raise ValueError(
                _(
                    "El límite de crédito para el cliente ha sido excedido. Límite: %(limit)s, "
                    "Saldo actual: %(outstanding)s, Monto del documento: %(current_document_amount)s, "
                    "Exposición total: %(exposure)s. Moneda base: %(base_currency)s."
                )
                % {
                    "limit": limit,
                    "outstanding": outstanding + order_exposure,
                    "current_document_amount": current_doc_base,
                    "exposure": exposure,
                    "base_currency": base_currency,
                }
            )


def _approved_customer_invoices(company: str, customer_id: str) -> list[SalesInvoice]:
    """Obtiene facturas aprobadas del cliente y compañía.

    Las notas de débito vinculadas ya están reflejadas en el saldo de su
    factura origen y se excluyen. Una nota sin vínculo activo sí incrementa la
    exposición del cliente y debe incluirse.
    """
    linked_reversal = exists().where(
        DocumentRelation.source_type == "sales_invoice",
        DocumentRelation.target_type == "sales_debit_note",
        DocumentRelation.target_id == SalesInvoice.id,
        DocumentRelation.status == "active",
    )
    query = (
        database.select(SalesInvoice)
        .filter_by(
            company=company,
            customer_id=customer_id,
            docstatus=1,
            is_return=False,
        )
        .where(or_(SalesInvoice.document_type != "sales_debit_note", ~linked_reversal))
    )
    if database.session.get_bind().dialect.name != "sqlite":
        # La lectura bloqueante del lock de crédito ve las facturas recién
        # aprobadas por otra transacción.
        query = query.with_for_update()
    return list(database.session.execute(query).scalars().all())


def _sales_base_amount(document: Any, amount: Decimal, *, use_stored_total: bool = True) -> Decimal:
    """Convierte un monto comercial a la moneda funcional del documento.

    Los totales base almacenados representan el documento completo y no deben
    sustituir un monto parcial calculado, como el saldo pendiente de una
    factura. ``use_stored_total=False`` fuerza la conversión del monto recibido
    usando la tasa histórica del documento.
    """
    from cacao_accounting.currency_precision import quantize_currency_amount

    base_currency = company_currency(getattr(document, "company", None))
    if use_stored_total:
        base_amount = getattr(document, "base_grand_total", None)
        if base_amount is None:
            base_amount = getattr(document, "base_total", None)
        if base_amount is not None:
            value = Decimal(str(base_amount))
            return quantize_currency_amount(value, base_currency) if base_currency else value
    transaction_currency = effective_currency(document) or company_currency(getattr(document, "company", None))
    if not transaction_currency or transaction_currency == base_currency:
        value = Decimal(str(amount))
        target_currency = base_currency or transaction_currency
        if target_currency:
            return quantize_currency_amount(value, target_currency)
        return value
    exchange_rate = getattr(document, "exchange_rate", None)
    if exchange_rate is None or Decimal(str(exchange_rate)) <= 0:
        raise ValueError(
            _(
                "El documento %(document_number)s no tiene una tasa válida para %(transaction_currency)s "
                "-> %(base_currency)s."
            )
            % {
                "document_number": getattr(document, "document_no", None) or getattr(document, "id", ""),
                "transaction_currency": transaction_currency,
                "base_currency": base_currency,
            }
        )
    return quantize_currency_amount(Decimal(str(amount)) * Decimal(str(exchange_rate)), base_currency)


def _current_document_is_positive(current_document: Any | None) -> bool:
    """Indica si el documento actual aumenta la exposición del cliente."""
    if current_document is None or bool(getattr(current_document, "is_return", False)):
        return False
    return getattr(current_document, "document_type", "sales_invoice") not in {
        "sales_credit_note",
        "sales_return",
        "sales_debit_note",
    }


def _current_document_order_amounts(current_document: Any | None) -> dict[str, Decimal]:
    """Mapea cada orden afectada por la factura actual al importe atribuible.

    Una factura puede consolidar varias órdenes mediante relaciones de línea;
    en ese caso se resta de cada orden solo el importe de su relación. Un
    vínculo de cabecera o entrega descuenta el total del documento en esa orden.
    """
    if not _current_document_is_positive(current_document):
        return {}
    current_document_id = str(getattr(current_document, "id", "") or "")
    full_total = _sales_base_amount(
        current_document,
        Decimal(str(getattr(current_document, "grand_total", 0) or 0)),
    )
    amounts: dict[str, Decimal] = {}
    if current_document_id:
        rows = database.session.execute(
            database.select(DocumentRelation.source_id, func.sum(DocumentRelation.amount))
            .where(
                DocumentRelation.source_type == "sales_order",
                DocumentRelation.target_type == "sales_invoice",
                DocumentRelation.target_id == current_document_id,
                DocumentRelation.status == "active",
            )
            .group_by(DocumentRelation.source_id)
        ).all()
        amounts = {
            source_id: _sales_base_amount(
                current_document,
                Decimal(str(amount or 0)),
                use_stored_total=False,
            )
            for source_id, amount in rows
        }
    header_order_id = getattr(current_document, "sales_order_id", None)
    if header_order_id:
        amounts[str(header_order_id)] = full_total
        return amounts
    delivery_note_id = getattr(current_document, "delivery_note_id", None)
    if delivery_note_id:
        delivery_note = database.session.get(DeliveryNote, delivery_note_id)
        if delivery_note and delivery_note.sales_order_id:
            amounts[str(delivery_note.sales_order_id)] = full_total
    return amounts


def _line_linked_amounts_for_order(order_id: str) -> dict[str, Decimal]:
    """Agrupa los importes facturados de la orden por factura enlazada por línea."""
    rows = database.session.execute(
        database.select(DocumentRelation.target_id, func.sum(DocumentRelation.amount))
        .where(
            DocumentRelation.source_type == "sales_order",
            DocumentRelation.source_id == order_id,
            DocumentRelation.target_type == "sales_invoice",
            DocumentRelation.status == "active",
        )
        .group_by(DocumentRelation.target_id)
    ).all()
    return {target_id: Decimal(str(amount or 0)) for target_id, amount in rows}


def _billed_total_for_order(
    company: str,
    customer_id: str,
    order_id: str,
    delivery_note_ids: set[str],
    line_linked_amounts: dict[str, Decimal],
) -> Decimal:
    """Suma la facturación aprobada atribuible a una orden."""
    billed_invoices = database.session.execute(
        database.select(SalesInvoice).where(
            SalesInvoice.company == company,
            SalesInvoice.customer_id == customer_id,
            SalesInvoice.docstatus == 1,
            SalesInvoice.is_return.is_(False),
            SalesInvoice.document_type.notin_(("sales_credit_note", "sales_return", "sales_debit_note")),
            or_(
                SalesInvoice.sales_order_id == order_id,
                SalesInvoice.delivery_note_id.in_(delivery_note_ids),
                SalesInvoice.id.in_(line_linked_amounts),
            ),
        )
    ).scalars()
    billed_total = Decimal("0")
    for invoice in billed_invoices:
        if invoice.sales_order_id == order_id or invoice.delivery_note_id in delivery_note_ids:
            billed_total += _sales_base_amount(invoice, Decimal(str(invoice.grand_total or "0")))
        else:
            billed_total += _sales_base_amount(
                invoice,
                line_linked_amounts.get(invoice.id, Decimal("0")),
                use_stored_total=False,
            )
    return billed_total


def _approved_customer_order_exposure(company: str, customer_id: str, current_document: Any | None = None) -> Decimal:
    """Calculate exposure from approved sales orders that remain open.

    Closed orders no longer reserve customer credit, even when their approved
    deliveries or invoices have not covered their full monetary amount.
    """
    orders_query = database.select(SalesOrder).where(
        SalesOrder.company == company,
        SalesOrder.customer_id == customer_id,
        SalesOrder.docstatus == 1,
        SalesOrder.status != "closed",
    )
    if database.session.get_bind().dialect.name != "sqlite":
        orders_query = orders_query.with_for_update()
    orders = database.session.execute(orders_query).scalars()
    exposure = Decimal("0")
    current_amounts = _current_document_order_amounts(current_document)
    for order in orders:
        order_total = _sales_base_amount(order, Decimal(str(order.grand_total or "0")))
        delivery_note_ids = set(
            database.session.execute(database.select(DeliveryNote.id).filter_by(sales_order_id=order.id)).scalars().all()
        )
        line_linked_amounts = _line_linked_amounts_for_order(order.id)
        billed_total = _billed_total_for_order(company, customer_id, order.id, delivery_note_ids, line_linked_amounts)
        pending = max(Decimal("0"), order_total - billed_total)
        if order.id in current_amounts:
            pending = max(Decimal("0"), pending - current_amounts[order.id])
        exposure += pending
    return exposure


def _reject_overdue_invoices(invoices, payment_terms_id, outstanding_getter) -> None:
    """Rechaza si existe una factura pendiente y vencida."""
    from cacao_accounting.database import PaymentTerms
    from datetime import date, timedelta

    terms = database.session.get(PaymentTerms, payment_terms_id) if payment_terms_id else None
    due_days = terms.due_days or 0 if terms else 0
    today = date.today()
    for invoice in invoices:
        if outstanding_getter(invoice) <= 0 or not invoice.posting_date:
            continue
        due_date = invoice.posting_date + timedelta(days=due_days)
        if today > due_date:
            raise ValueError(
                _(
                    "El cliente tiene facturas vencidas y su configuración bloquea nuevas ventas. "
                    "Factura vencida: %(invoice_number)s (Vencimiento: %(due_date)s)."
                )
                % {"invoice_number": invoice.document_no or invoice.id, "due_date": due_date}
            )


def _validate_reversal_of(
    reversal_of: str,
    customer_id: str | None,
    company: str | None,
    *,
    note_amount: Decimal | None = None,
    document_type: str | None = None,
    posting_date: date | None = None,
    lock_source: bool = False,
) -> None:
    """Valida origen y limite acumulado de una nota de credito.

    Las notas de debito incrementan la cuenta por cobrar y no se limitan al
    saldo de la factura origen. Las notas de credito, en cambio, no pueden
    superar el saldo pendiente de la factura considerando notas y pagos ya
    aplicados.
    """
    del posting_date
    source_query = database.select(SalesInvoice).where(SalesInvoice.id == reversal_of)
    if lock_source:
        source_query = source_query.with_for_update()
    source = database.session.execute(source_query).scalar_one_or_none()
    if not source:
        raise ValueError(_("La factura origen '%(source)s' no existe.") % {"source": reversal_of})
    if source.docstatus != 1:
        raise ValueError(_("La factura origen '%(source)s' no está aprobada.") % {"source": reversal_of})
    if customer_id and source.customer_id != customer_id:
        raise ValueError(_("La factura origen '%(source)s' no pertenece al mismo cliente.") % {"source": reversal_of})
    if company and source.company != company:
        raise ValueError(_("La factura origen '%(source)s' no pertenece a la misma compañía.") % {"source": reversal_of})
    if document_type in {"sales_credit_note", "sales_return"} and note_amount is not None:
        # The commercial cap includes active posted notes, independent of current AR.
        credited_amount = database.session.execute(
            database.select(func.coalesce(func.sum(SalesInvoice.grand_total), 0))
            .select_from(DocumentRelation)
            .join(SalesInvoice, SalesInvoice.id == DocumentRelation.target_id)
            .where(
                DocumentRelation.source_type == "sales_invoice",
                DocumentRelation.source_id == source.id,
                DocumentRelation.target_type.in_(("sales_credit_note", "sales_return")),
                DocumentRelation.relation_type == "invoice_reversal",
                DocumentRelation.status == "active",
                SalesInvoice.docstatus == 1,
            )
        ).scalar_one()
        available_credit = max(Decimal("0"), Decimal(str(source.grand_total or "0")) - Decimal(str(credited_amount or "0")))
        if note_amount > available_credit:
            raise ValueError(
                _(
                    "La nota de crédito (%(note_amount)s) excede el importe disponible para acreditar "
                    "de la factura origen (%(available)s)."
                )
                % {"note_amount": note_amount, "available": available_credit}
            )


def sales_order_line_closure_reasons(sales_order: SalesOrder) -> dict[str, str]:
    """Return one human-readable closure reason per closable order line."""
    reasons: dict[str, str] = {}
    dn_rows = database.session.execute(
        database.select(DocumentRelation.source_item_id, DeliveryNote)
        .join(DeliveryNote, DeliveryNote.id == DocumentRelation.target_id)
        .where(
            DocumentRelation.source_type == "sales_order",
            DocumentRelation.source_id == sales_order.id,
            DocumentRelation.target_type == "delivery_note",
            DocumentRelation.status == "active",
            DeliveryNote.docstatus == 1,
            DeliveryNote.is_return.is_(False),
        )
    ).all()
    for item_id, dn in dn_rows:
        label = dn.document_no or dn.id
        reasons.setdefault(item_id, f"Nota de Entrega {label} aprobada.")
    invoice_rows = database.session.execute(
        database.select(DocumentRelation.source_item_id, SalesInvoice)
        .join(SalesInvoice, SalesInvoice.id == DocumentRelation.target_id)
        .where(
            DocumentRelation.source_type == "sales_order",
            DocumentRelation.source_id == sales_order.id,
            DocumentRelation.target_type == "sales_invoice",
            DocumentRelation.status == "active",
            SalesInvoice.docstatus == 1,
            SalesInvoice.is_return.is_(False),
            SalesInvoice.document_type.notin_(("sales_credit_note", "sales_return", "sales_debit_note")),
        )
    ).all()
    for item_id, invoice in invoice_rows:
        label = invoice.document_no or invoice.id
        reasons.setdefault(item_id, f"Factura de Venta {label} aprobada.")
    return reasons


def sales_order_is_ready_to_close(sales_order: SalesOrder) -> bool:
    """Return whether every order line has been delivered or invoiced."""
    order_item_ids = set(
        database.session.execute(database.select(SalesOrderItem.id).where(SalesOrderItem.sales_order_id == sales_order.id))
        .scalars()
        .all()
    )
    if not order_item_ids:
        return False
    covered = set(sales_order_line_closure_reasons(sales_order).keys())
    return order_item_ids.issubset(covered)
