# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Catálogo comercial genérico para plugins de eCommerce.

Este módulo forma parte del core y no conoce a ningún proveedor externo. Expone
lecturas y escrituras acotadas por compañía para artículos, propiedades,
grupos de variantes, precios de venta y disponibilidad.

Los plugins consumen estas funciones desde su propio contexto de autorización.
El catálogo nunca reemplaza los servicios documentales: los grupos de variantes
no tienen saldo, precio contabilizable ni participación en O2C, I2F o R2R. Cada
combinación publicable es un ``Item`` con su propio SKU.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Mapping, Sequence

from sqlalchemy import delete, func, or_, select

from cacao_accounting.database import (
    EcommerceProductGroup,
    EcommerceProductGroupAxis,
    EcommerceProductGroupItem,
    Entity,
    Item,
    ItemCategory,
    ItemProperty,
    PriceList,
    StockBin,
    Warehouse,
    database,
)
from cacao_accounting.i18n import _
from cacao_accounting.numbers import MAX_CURRENCY_DECIMALS, quantize_money
from cacao_accounting.inventario.service import convert_item_qty
from cacao_accounting.numbers import coerce_decimal
from cacao_accounting.tax_pricing_service import resolve_item_price_record

EL_GRUPO_DE_PRODUCTOS_CODE_S_NO_EXISTE = "El grupo de productos %(code)s no existe."
CODIGO_DE_GRUPO = "código de grupo"

MAX_CATALOG_CODE_LENGTH = 50
MAX_CATALOG_AXES = 10
DEFAULT_CATALOG_PAGE_SIZE = 50
MAX_CATALOG_PAGE_SIZE = 200


class CatalogError(ValueError):
    """Error controlado del catálogo comercial.

    ``code`` permite que un adaptador traduzca el fallo a su propio contrato
    sin inspeccionar el texto. ``status_code`` sugiere el estado HTTP cuando el
    servicio se expone desde una ruta.
    """

    def __init__(self, message: str, code: str = "catalog_error", status_code: int = 400) -> None:
        """Conserva el texto visible y el código estable del fallo."""
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class CatalogNotFound(CatalogError):
    """El recurso solicitado no existe en el ámbito indicado."""

    def __init__(self, message: str) -> None:
        """Marca el fallo como recurso inexistente."""
        super().__init__(message, code="not_found", status_code=404)


class CatalogScopeError(CatalogError):
    """La compañía o el ámbito solicitado no está autorizado."""

    def __init__(self, message: str) -> None:
        """Marca el fallo como acceso fuera del ámbito autorizado."""
        super().__init__(message, code="scope_error", status_code=403)


@dataclass(frozen=True)
class CatalogProperty:
    """Valor textual de una propiedad comercial de un artículo."""

    property_code: str
    value_code: str
    display_value: str


@dataclass(frozen=True)
class CatalogItem:
    """Artículo vendible con sus datos base y propiedades comerciales."""

    code: str
    name: str
    description: str | None
    category_id: str | None
    category_name: str | None
    brand: str | None
    model_name: str | None
    barcode: str | None
    item_type: str
    is_active: bool
    is_sale_item: bool
    is_stock_item: bool
    default_uom: str
    sale_uom: str | None
    weight: Decimal | None
    weight_uom: str | None
    volume: Decimal | None
    volume_uom: str | None
    properties: tuple[CatalogProperty, ...] = ()


@dataclass(frozen=True)
class CatalogGroupMember:
    """SKU miembro de un grupo y sus valores por eje."""

    item: CatalogItem
    values: Mapping[str, str]


@dataclass(frozen=True)
class CatalogGroup:
    """Ficha comercial de un grupo de variantes."""

    id: str
    company: str
    code: str
    name: str
    is_active: bool
    axes: tuple[str, ...]
    members: tuple[CatalogGroupMember, ...] = ()


@dataclass(frozen=True)
class CatalogPrice:
    """Precio resuelto para un SKU en una lista y moneda explícitas."""

    item_code: str
    price_list_id: str
    price_list_name: str
    currency: str
    price: Decimal
    uom: str | None
    min_qty: Decimal | None
    valid_from: date | None
    valid_upto: date | None


@dataclass(frozen=True)
class CatalogAvailability:
    """Disponibilidad vendible convertida a la UOM solicitada."""

    company: str
    item_code: str
    warehouse: str
    uom: str
    actual_qty: Decimal
    reserved_qty: Decimal
    available_qty: Decimal
    managed: bool


def normalize_catalog_code(value: Any, field_name: str = "código") -> str:
    """Normaliza un código estable de propiedad, valor o grupo.

    La identidad se compara en minúsculas, sin espacios extremos y con los
    espacios internos colapsados. Las tildes y la puntuación se conservan para
    no mezclar valores distintos. La etiqueta visible nunca se normaliza aquí:
    ``display_value`` puede cambiar sin alterar la identidad del valor.
    """
    raw = str(value or "").strip()
    if not raw:
        raise CatalogError(_("El %(field)s del catálogo es obligatorio.") % {"field": field_name})
    normalized = " ".join(unicodedata.normalize("NFKC", raw).split()).casefold()
    if len(normalized) > MAX_CATALOG_CODE_LENGTH:
        raise CatalogError(
            _("El %(field)s del catálogo supera los %(length)s caracteres.")
            % {"field": field_name, "length": MAX_CATALOG_CODE_LENGTH}
        )
    return normalized


def _require_company(company: str | None) -> Entity:
    """Valida que la compañía exista y esté habilitada."""
    code = str(company or "").strip()
    if not code:
        raise CatalogScopeError(_("La compañía es obligatoria para consultar el catálogo."))
    entity = database.session.execute(select(Entity).filter_by(code=code)).scalar_one_or_none()
    if entity is None or not entity.enabled:
        raise CatalogScopeError(_("La compañía no está disponible para consultar el catálogo."))
    return entity


def _require_item(item_code: str | None, *, sale_only: bool = False) -> Item:
    """Devuelve un artículo existente y, opcionalmente, exige venta activa."""
    code = str(item_code or "").strip()
    if not code:
        raise CatalogError(_("El código de artículo es obligatorio."))
    item = database.session.execute(select(Item).filter_by(code=code)).scalar_one_or_none()
    if item is None:
        raise CatalogNotFound(_("El artículo %(item_code)s no existe.") % {"item_code": code})
    if sale_only and (not item.is_active or not item.is_sale_item):
        raise CatalogError(
            _("El artículo %(item_code)s no está habilitado para venta.") % {"item_code": code},
            code="item_not_sellable",
        )
    return item


def _require_page(page: Any, per_page: Any) -> tuple[int, int]:
    """Normaliza la paginación a límites seguros y estables."""
    try:
        current = int(page)
        size = int(per_page)
    except (TypeError, ValueError) as exc:
        raise CatalogError(_("La paginación del catálogo es inválida.")) from exc
    if current < 1 or size < 1 or size > MAX_CATALOG_PAGE_SIZE:
        raise CatalogError(
            _("La paginación del catálogo debe usar página positiva y tamaño entre 1 y %(max)s.")
            % {"max": MAX_CATALOG_PAGE_SIZE}
        )
    return current, size


def _properties_by_item(item_codes: Sequence[str]) -> dict[str, tuple[CatalogProperty, ...]]:
    """Carga en lote las propiedades de los artículos indicados."""
    if not item_codes:
        return {}
    rows = database.session.execute(
        select(ItemProperty)
        .where(ItemProperty.item_code.in_(list(item_codes)))
        .order_by(ItemProperty.item_code, ItemProperty.property_code)
    ).scalars()
    grouped: dict[str, list[CatalogProperty]] = {}
    for row in rows:
        grouped.setdefault(row.item_code, []).append(
            CatalogProperty(
                property_code=row.property_code,
                value_code=row.value_code,
                display_value=row.display_value,
            )
        )
    return {code: tuple(values) for code, values in grouped.items()}


def _category_names(category_ids: Sequence[str]) -> dict[str, str]:
    """Resuelve nombres de categoría en una sola consulta."""
    ids = [category_id for category_id in category_ids if category_id]
    if not ids:
        return {}
    rows = database.session.execute(select(ItemCategory.id, ItemCategory.name).where(ItemCategory.id.in_(ids))).all()
    return {str(category_id): name for category_id, name in rows}


def _serialize_item(item: Item, properties: tuple[CatalogProperty, ...], category_name: str | None) -> CatalogItem:
    """Construye la representación de lectura de un artículo."""
    return CatalogItem(
        code=item.code,
        name=item.name,
        description=item.description,
        category_id=item.item_category_id,
        category_name=category_name,
        brand=item.brand,
        model_name=item.model_name,
        barcode=item.barcode,
        item_type=item.item_type,
        is_active=bool(item.is_active),
        is_sale_item=bool(item.is_sale_item),
        is_stock_item=bool(item.is_stock_item),
        default_uom=item.default_uom,
        sale_uom=item.sale_uom,
        weight=item.weight,
        weight_uom=item.weight_uom,
        volume=item.volume,
        volume_uom=item.volume_uom,
        properties=properties,
    )


def get_catalog_item(company: str | None, item_code: str, *, sale_only: bool = False) -> CatalogItem:
    """Lee un artículo por SKU dentro del ámbito de la compañía."""
    _require_company(company)
    item = _require_item(item_code, sale_only=sale_only)
    properties = _properties_by_item([item.code]).get(item.code, ())
    category_name = _category_names([item.item_category_id]).get(item.item_category_id or "")
    return _serialize_item(item, properties, category_name)


def list_catalog_items(
    company: str | None,
    *,
    page: int = 1,
    per_page: int = DEFAULT_CATALOG_PAGE_SIZE,
    search: str | None = None,
    active_only: bool = True,
    sale_only: bool = True,
) -> tuple[list[CatalogItem], int]:
    """Lista artículos de forma paginada y con orden estable por SKU."""
    _require_company(company)
    current, size = _require_page(page, per_page)
    filters = []
    if active_only:
        filters.append(Item.is_active.is_(True))
    if sale_only:
        filters.append(Item.is_sale_item.is_(True))
    term = str(search or "").strip()
    if term:
        pattern = f"%{term}%"
        filters.append(or_(Item.code.ilike(pattern), Item.name.ilike(pattern), Item.barcode.ilike(pattern)))
    total = int(database.session.execute(select(func.count(Item.code)).where(*filters)).scalar_one())
    rows = list(
        database.session.execute(
            select(Item).where(*filters).order_by(Item.code).offset((current - 1) * size).limit(size)
        ).scalars()
    )
    item_codes = [item.code for item in rows]
    properties = _properties_by_item(item_codes)
    categories = _category_names([item.item_category_id or "" for item in rows])
    items = [
        _serialize_item(
            item,
            properties.get(item.code, ()),
            categories.get(item.item_category_id or ""),
        )
        for item in rows
    ]
    return items, total


def _group_by_company_code(company: str, code: str, *, for_update: bool = False) -> EcommerceProductGroup | None:
    """Busca un grupo por compañía y código, opcionalmente bajo bloqueo."""
    query = select(EcommerceProductGroup).filter_by(company=company, code=code)
    if for_update:
        query = query.with_for_update()
    return database.session.execute(query).scalar_one_or_none()


def _group_axes(group_ids: Sequence[str]) -> dict[str, tuple[str, ...]]:
    """Carga en lote los ejes ordenados de los grupos indicados."""
    if not group_ids:
        return {}
    rows = database.session.execute(
        select(EcommerceProductGroupAxis)
        .where(EcommerceProductGroupAxis.group_id.in_(list(group_ids)))
        .order_by(EcommerceProductGroupAxis.group_id, EcommerceProductGroupAxis.position)
    ).scalars()
    grouped: dict[str, list[str]] = {}
    for row in rows:
        grouped.setdefault(row.group_id, []).append(row.property_code)
    return {group_id: tuple(axes) for group_id, axes in grouped.items()}


def _group_member_rows(group_ids: Sequence[str]) -> list[tuple[EcommerceProductGroupItem, Item]]:
    """Carga en lote los miembros de los grupos junto con su artículo."""
    if not group_ids:
        return []
    return list(
        database.session.execute(
            select(EcommerceProductGroupItem, Item)
            .join(Item, Item.code == EcommerceProductGroupItem.item_code)
            .where(EcommerceProductGroupItem.group_id.in_(list(group_ids)))
            .order_by(EcommerceProductGroupItem.group_id, Item.code)
        ).all()
    )


def _build_groups(
    groups: Sequence[EcommerceProductGroup],
    axes: Mapping[str, tuple[str, ...]],
    member_rows: Sequence[tuple[EcommerceProductGroupItem, Item]],
    properties: Mapping[str, tuple[CatalogProperty, ...]],
    categories: Mapping[str, str],
) -> list[CatalogGroup]:
    """Ensambla grupos y miembros a partir de datos ya cargados en lote."""
    members_by_group: dict[str, list[CatalogGroupMember]] = {}
    for membership, item in member_rows:
        item_properties = properties.get(item.code, ())
        values = {
            prop.property_code: prop.value_code
            for prop in item_properties
            if prop.property_code in axes.get(membership.group_id, ())
        }
        members_by_group.setdefault(membership.group_id, []).append(
            CatalogGroupMember(
                item=_serialize_item(item, item_properties, categories.get(item.item_category_id or "")),
                values=values,
            )
        )
    return [
        CatalogGroup(
            id=group.id,
            company=group.company,
            code=group.code,
            name=group.name,
            is_active=bool(group.is_active),
            axes=axes.get(group.id, ()),
            members=tuple(members_by_group.get(group.id, ())),
        )
        for group in groups
    ]


def _serialize_groups(groups: Sequence[EcommerceProductGroup]) -> list[CatalogGroup]:
    """Carga y ensambla un lote acotado de grupos."""
    group_ids = [group.id for group in groups]
    axes = _group_axes(group_ids)
    member_rows = _group_member_rows(group_ids)
    item_codes = sorted({item.code for _, item in member_rows})
    properties = _properties_by_item(item_codes)
    categories = _category_names([item.item_category_id or "" for _, item in member_rows])
    return _build_groups(groups, axes, member_rows, properties, categories)


def get_catalog_group(company: str | None, group_code: str) -> CatalogGroup:
    """Lee un grupo por código dentro del ámbito de la compañía."""
    entity = _require_company(company)
    code = normalize_catalog_code(group_code, _(CODIGO_DE_GRUPO))
    group = _group_by_company_code(entity.code, code)
    if group is None:
        raise CatalogNotFound(_(EL_GRUPO_DE_PRODUCTOS_CODE_S_NO_EXISTE) % {"code": code})
    return _serialize_groups([group])[0]


def list_catalog_groups(
    company: str | None,
    *,
    page: int = 1,
    per_page: int = DEFAULT_CATALOG_PAGE_SIZE,
    active_only: bool = True,
) -> tuple[list[CatalogGroup], int]:
    """Lista grupos de variantes de forma paginada y con orden estable."""
    entity = _require_company(company)
    current, size = _require_page(page, per_page)
    filters = [EcommerceProductGroup.company == entity.code]
    if active_only:
        filters.append(EcommerceProductGroup.is_active.is_(True))
    total = int(database.session.execute(select(func.count(EcommerceProductGroup.id)).where(*filters)).scalar_one())
    groups = list(
        database.session.execute(
            select(EcommerceProductGroup)
            .where(*filters)
            .order_by(EcommerceProductGroup.code)
            .offset((current - 1) * size)
            .limit(size)
        ).scalars()
    )
    return _serialize_groups(groups), total


def _require_selling_price_list(company: str, price_list_id: str | None) -> PriceList:
    """Valida una lista de venta activa y perteneciente a la compañía."""
    list_id = str(price_list_id or "").strip()
    if not list_id:
        raise CatalogError(_("La lista de precios es obligatoria."), code="price_list_required")
    price_list = database.session.get(PriceList, list_id)
    if price_list is None:
        raise CatalogNotFound(_("La lista de precios no existe."))
    if not price_list.is_active or not price_list.is_selling:
        raise CatalogError(_("La lista de precios no está habilitada para venta."), code="price_list_inactive")
    if price_list.company not in (None, company):
        raise CatalogScopeError(_("La lista de precios no pertenece a la compañía indicada."))
    if not str(price_list.currency or "").strip():
        raise CatalogError(_("La lista de precios no tiene moneda configurada."), code="price_list_currency")
    return price_list


def _convert_source_price(source_price: Decimal, source_currency: str, target_currency: str, pricing_date: date) -> Decimal:
    """Convert a unit price while retaining precision until document totals are calculated."""
    if source_currency == target_currency:
        return quantize_money(source_price, MAX_CURRENCY_DECIMALS)
    from cacao_accounting.contabilidad.posting_service import PostingError, _lookup_exchange_rate

    try:
        rate = _lookup_exchange_rate(source_currency, target_currency, pricing_date)
    except PostingError as error:
        raise CatalogError(str(error), code="price_currency_unavailable") from error
    return quantize_money(source_price * rate, MAX_CURRENCY_DECIMALS)


def get_catalog_price(
    company: str | None,
    price_list_id: str | None,
    item_code: str,
    *,
    qty: Any = Decimal("1"),
    uom: str | None = None,
    pricing_date: date | None = None,
    currency: str | None = None,
) -> CatalogPrice:
    """Resuelve el precio de venta de un SKU con ámbito explícito.

    La lista de precios debe ser de venta, estar activa y pertenecer a la
    compañía o ser global. Si se solicita una moneda distinta a la de la lista,
    el importe se convierte con la tasa vigente en ``pricing_date``. La ausencia
    de precio o de tasa se informa como error de catálogo, nunca como cero.
    """
    entity = _require_company(company)
    price_list = _require_selling_price_list(entity.code, price_list_id)
    item = _require_item(item_code, sale_only=True)
    quantity = coerce_decimal(qty, _("cantidad"), positive=True)
    effective_date = pricing_date or date.today()
    requested_uom = str(uom or "").strip() or None
    record = resolve_item_price_record(item.code, price_list.id, quantity, requested_uom, effective_date)
    if record is None:
        raise CatalogError(
            _("No existe un precio vigente para %(item_code)s en la lista indicada.") % {"item_code": item.code},
            code="price_missing",
        )
    if record.uom and requested_uom and record.uom != requested_uom:
        raise CatalogError(
            _("El precio de %(item_code)s no es compatible con la unidad solicitada.") % {"item_code": item.code},
            code="price_incompatible",
        )
    source_price = coerce_decimal(record.price, _("precio"), non_negative=True, max_fractional_digits=MAX_CURRENCY_DECIMALS)
    list_currency = str(price_list.currency).strip()
    target_currency = str(currency or list_currency).strip()
    if not target_currency:
        raise CatalogError(_("La moneda de destino del precio es obligatoria."), code="price_currency_required")
    price = _convert_source_price(source_price, list_currency, target_currency, effective_date)
    return CatalogPrice(
        item_code=item.code,
        price_list_id=price_list.id,
        price_list_name=price_list.name,
        currency=target_currency,
        price=price,
        uom=requested_uom or record.uom,
        min_qty=record.min_qty,
        valid_from=record.valid_from,
        valid_upto=record.valid_upto,
    )


def _require_warehouse(company: str, warehouse_code: str | None) -> Warehouse:
    """Valida que la bodega exista, esté activa y pertenezca a la compañía."""
    code = str(warehouse_code or "").strip()
    if not code:
        raise CatalogError(_("La bodega es obligatoria."), code="warehouse_required")
    warehouse = database.session.execute(select(Warehouse).filter_by(code=code)).scalar_one_or_none()
    if warehouse is None:
        raise CatalogNotFound(_("La bodega %(code)s no existe.") % {"code": code})
    if warehouse.company != company:
        raise CatalogScopeError(_("La bodega no pertenece a la compañía indicada."))
    if not warehouse.is_active:
        raise CatalogError(_("La bodega no está activa."), code="warehouse_inactive")
    return warehouse


def validate_catalog_scope(
    company: str | None,
    *,
    price_list_id: str | None = None,
    warehouse_code: str | None = None,
) -> Entity:
    """Valida compañía, lista de venta y bodega antes de publicar o vender.

    Los plugins deben llamar esta función al guardar una conexión y antes de
    cualquier operación de catálogo que dependa de esos ámbitos. La compañía
    siempre se valida; lista y bodega solo cuando se informan.
    """
    entity = _require_company(company)
    if price_list_id:
        _require_selling_price_list(entity.code, price_list_id)
    if warehouse_code:
        _require_warehouse(entity.code, warehouse_code)
    return entity


def get_catalog_availability(
    company: str | None,
    warehouse_code: str | None,
    item_code: str,
    *,
    uom: str | None = None,
) -> CatalogAvailability:
    """Calcula la cantidad vendible de un SKU en una bodega y UOM.

    La fuente es el ``StockBin`` oficial de la compañía. Las cantidades se
    convierten desde la UOM base del artículo con la conversión existente. Los
    artículos sin control de inventario se informan con ``managed=False`` y
    cantidades en cero; el plugin decide cómo tratarlos en su canal.
    """
    entity = _require_company(company)
    item = _require_item(item_code, sale_only=True)
    warehouse = _require_warehouse(entity.code, warehouse_code)
    requested_uom = str(uom or "").strip() or item.sale_uom or item.default_uom
    if not requested_uom:
        raise CatalogError(_("El artículo no tiene unidad de medida configurada."), code="item_uom_missing")
    bin_row = database.session.execute(
        select(StockBin).filter_by(company=entity.code, item_code=item.code, warehouse=warehouse.code)
    ).scalar_one_or_none()
    actual = Decimal(str(bin_row.actual_qty or 0)) if bin_row else Decimal("0")
    reserved = Decimal(str(bin_row.reserved_qty or 0)) if bin_row else Decimal("0")
    if not item.is_stock_item:
        return CatalogAvailability(
            company=entity.code,
            item_code=item.code,
            warehouse=warehouse.code,
            uom=requested_uom,
            actual_qty=Decimal("0"),
            reserved_qty=Decimal("0"),
            available_qty=Decimal("0"),
            managed=False,
        )
    actual_requested = convert_item_qty(item.code, actual, item.default_uom, requested_uom)
    reserved_requested = convert_item_qty(item.code, reserved, item.default_uom, requested_uom)
    return CatalogAvailability(
        company=entity.code,
        item_code=item.code,
        warehouse=warehouse.code,
        uom=requested_uom,
        actual_qty=actual_requested,
        reserved_qty=reserved_requested,
        available_qty=actual_requested - reserved_requested,
        managed=True,
    )


def _properties_for_member(item_code: str) -> dict[str, CatalogProperty]:
    """Devuelve las propiedades del artículo indexadas por código."""
    return {prop.property_code: prop for prop in _properties_by_item([item_code]).get(item_code, ())}


def _validate_member(
    company: str,
    group_id: str | None,
    member: Mapping[str, Any],
    axes: Sequence[str],
) -> tuple[Item, dict[str, str]]:
    """Valida un miembro y devuelve su artículo y los valores por eje."""
    item = _require_item(str(member.get("item_code") or ""), sale_only=True)
    values = member.get("values") or {}
    if not isinstance(values, Mapping):
        raise CatalogError(_("Los valores de propiedad del miembro son inválidos."), code="member_values_invalid")
    properties = _properties_for_member(item.code)
    selected: dict[str, str] = {}
    for axis in axes:
        prop = properties.get(axis)
        if prop is None:
            raise CatalogError(
                _("El artículo %(item_code)s no tiene la propiedad %(property)s requerida por el grupo.")
                % {"item_code": item.code, "property": axis},
                code="member_incomplete",
            )
        requested = str(values.get(axis) or "").strip()
        if requested and normalize_catalog_code(requested, _("valor de propiedad")) != prop.value_code:
            raise CatalogError(
                _("El valor %(value)s no corresponde al artículo %(item_code)s en la propiedad %(property)s.")
                % {"value": requested, "item_code": item.code, "property": axis},
                code="member_value_mismatch",
            )
        selected[axis] = prop.value_code
    foreign_group = database.session.execute(
        select(EcommerceProductGroupItem).filter_by(company=company, item_code=item.code)
    ).scalar_one_or_none()
    if foreign_group is not None and (group_id is None or foreign_group.group_id != group_id):
        raise CatalogError(
            _("El artículo %(item_code)s ya pertenece a otro grupo de la compañía.") % {"item_code": item.code},
            code="member_conflict",
        )
    return item, selected


def _normalize_axes(axes: Sequence[Any]) -> tuple[str, ...]:
    """Normaliza y valida los ejes ordenados de un grupo."""
    normalized = [normalize_catalog_code(axis, _("eje")) for axis in axes]
    if not normalized:
        raise CatalogError(_("El grupo requiere al menos un eje."), code="axes_required")
    if len(normalized) > MAX_CATALOG_AXES:
        raise CatalogError(_("El grupo admite como máximo %(max)s ejes.") % {"max": MAX_CATALOG_AXES}, code="axes_limit")
    if len(set(normalized)) != len(normalized):
        raise CatalogError(_("Los ejes del grupo deben ser distintos."), code="axes_duplicate")
    return tuple(normalized)


def _validate_members(
    company: str, group_id: str | None, axes: Sequence[str], members: Sequence[Mapping[str, Any]]
) -> list[tuple[Item, dict[str, str]]]:
    """Valida composición, completitud y unicidad de combinaciones."""
    validated: list[tuple[Item, dict[str, str]]] = []
    seen_items: set[str] = set()
    seen_combinations: set[tuple[str, ...]] = set()
    for member in members:
        if not isinstance(member, Mapping):
            raise CatalogError(_("La lista de miembros del grupo es inválida."), code="members_invalid")
        item, values = _validate_member(company, group_id, member, axes)
        if item.code in seen_items:
            raise CatalogError(
                _("El artículo %(item_code)s está repetido en el grupo.") % {"item_code": item.code},
                code="member_duplicate",
            )
        combination = tuple(values[axis] for axis in axes)
        if combination in seen_combinations:
            raise CatalogError(_("La combinación de valores del grupo está repetida."), code="combination_duplicate")
        seen_items.add(item.code)
        seen_combinations.add(combination)
        validated.append((item, values))
    return validated


def _group_snapshot(group: CatalogGroup) -> dict[str, Any]:
    """Resume un grupo para la bitácora de auditoría."""
    return {
        "id": group.id,
        "document_type": "ecommerce_product_group",
        "company": group.company,
        "code": group.code,
        "name": group.name,
        "is_active": group.is_active,
        "axes": list(group.axes),
        "members": [{"item_code": member.item.code, "values": dict(member.values)} for member in group.members],
    }


def _replace_group_contents(
    group: EcommerceProductGroup,
    axes: Sequence[str],
    members: Sequence[tuple[Item, dict[str, str]]],
) -> None:
    """Reemplaza ejes y miembros dentro de la transacción en curso."""
    database.session.execute(delete(EcommerceProductGroupAxis).where(EcommerceProductGroupAxis.group_id == group.id))
    database.session.execute(delete(EcommerceProductGroupItem).where(EcommerceProductGroupItem.group_id == group.id))
    database.session.flush()
    for position, axis in enumerate(axes):
        database.session.add(EcommerceProductGroupAxis(group_id=group.id, property_code=axis, position=position))
    for item, _values in members:
        database.session.add(EcommerceProductGroupItem(group_id=group.id, company=group.company, item_code=item.code))
    database.session.flush()


def save_catalog_group(
    company: str | None,
    code: str,
    name: str,
    axes: Sequence[Any],
    members: Sequence[Mapping[str, Any]],
    *,
    is_active: bool = True,
) -> CatalogGroup:
    """Crea o reemplaza un grupo de variantes de forma atómica.

    Los ejes y miembros se validan completos antes de mutar el grupo. El código
    es único por compañía y cada artículo pertenece como máximo a un grupo de
    la compañía. Las combinaciones de valores deben ser únicas. La operación
    registra auditoría y no crea ni modifica artículos, precios o documentos.
    """
    entity = _require_company(company)
    normalized_code = normalize_catalog_code(code, _(CODIGO_DE_GRUPO))
    normalized_name = str(name or "").strip()
    if not normalized_name:
        raise CatalogError(_("El nombre del grupo es obligatorio."), code="name_required")
    normalized_axes = _normalize_axes(axes)
    group = _group_by_company_code(entity.code, normalized_code, for_update=True)
    group_id = group.id if group else None
    validated_members = _validate_members(entity.code, group_id, normalized_axes, members)
    before = _group_snapshot(_serialize_groups([group])[0]) if group else None
    if group is None:
        group = EcommerceProductGroup(company=entity.code, code=normalized_code, name=normalized_name)
        database.session.add(group)
        database.session.flush()
    else:
        group.name = normalized_name
        group.is_active = bool(is_active)
    group.is_active = bool(is_active)
    _replace_group_contents(group, normalized_axes, validated_members)
    try:
        database.session.flush()
    except Exception as exc:  # pragma: no cover - depende del motor
        raise CatalogError(_("El grupo fue modificado por otra operación concurrente."), code="group_conflict") from exc
    saved = get_catalog_group(entity.code, normalized_code)
    from cacao_accounting.audit_trail_service import log_create, log_update

    after = _group_snapshot(saved)
    if before is None:
        log_create(after)
    else:
        log_update(after, before, after)
    return saved


def delete_catalog_group(company: str | None, group_code: str) -> None:
    """Elimina la ficha del grupo preservando sus artículos y documentos."""
    entity = _require_company(company)
    code = normalize_catalog_code(group_code, _(CODIGO_DE_GRUPO))
    group = _group_by_company_code(entity.code, code, for_update=True)
    if group is None:
        raise CatalogNotFound(_(EL_GRUPO_DE_PRODUCTOS_CODE_S_NO_EXISTE) % {"code": code})
    snapshot = _group_snapshot(_serialize_groups([group])[0])
    database.session.delete(group)
    database.session.flush()
    from cacao_accounting.audit_trail_service import log_task_event

    log_task_event(snapshot, "deleted", str(_("Grupo de productos eliminado: %(code)s") % {"code": code}))


def remove_catalog_group_member(company: str | None, group_code: str, item_code: str) -> CatalogGroup:
    """Retira un miembro del grupo sin alterar el artículo ni su historial."""
    entity = _require_company(company)
    code = normalize_catalog_code(group_code, _(CODIGO_DE_GRUPO))
    group = _group_by_company_code(entity.code, code, for_update=True)
    if group is None:
        raise CatalogNotFound(_(EL_GRUPO_DE_PRODUCTOS_CODE_S_NO_EXISTE) % {"code": code})
    member = database.session.execute(
        select(EcommerceProductGroupItem)
        .filter_by(group_id=group.id, item_code=str(item_code or "").strip())
        .with_for_update()
    ).scalar_one_or_none()
    if member is None:
        raise CatalogNotFound(_("El artículo no pertenece al grupo indicado."))
    before = _group_snapshot(_serialize_groups([group])[0])
    database.session.delete(member)
    database.session.flush()
    saved = get_catalog_group(entity.code, code)
    from cacao_accounting.audit_trail_service import log_update

    log_update(_group_snapshot(saved), before, _group_snapshot(saved))
    return saved


def save_item_properties(item_code: str, properties: Sequence[Mapping[str, Any]]) -> tuple[CatalogProperty, ...]:
    """Reemplaza las propiedades comerciales de un artículo.

    Cada código de propiedad aparece una sola vez por artículo. La etiqueta
    visible es libre; ``value_code`` conserva la identidad estable. La
    operación no cambia precios, existencias ni documentos.
    """
    item = _require_item(item_code)
    normalized: list[CatalogProperty] = []
    seen: set[str] = set()
    for prop in properties:
        if not isinstance(prop, Mapping):
            raise CatalogError(_("La lista de propiedades es inválida."), code="properties_invalid")
        property_code = normalize_catalog_code(prop.get("property_code"), _("código de propiedad"))
        if property_code in seen:
            raise CatalogError(
                _("La propiedad %(property)s está repetida en el artículo.") % {"property": property_code},
                code="property_duplicate",
            )
        value_code = normalize_catalog_code(prop.get("value_code"), _("valor de propiedad"))
        display_value = str(prop.get("display_value") or value_code).strip()
        if not display_value:
            raise CatalogError(_("El valor visible de la propiedad es obligatorio."), code="display_value_required")
        seen.add(property_code)
        normalized.append(
            CatalogProperty(
                property_code=property_code,
                value_code=value_code,
                display_value=display_value,
            )
        )
    database.session.execute(delete(ItemProperty).where(ItemProperty.item_code == item.code))
    for saved in normalized:
        database.session.add(
            ItemProperty(
                item_code=item.code,
                property_code=saved.property_code,
                value_code=saved.value_code,
                display_value=saved.display_value,
            )
        )
    database.session.flush()
    return tuple(normalized)
