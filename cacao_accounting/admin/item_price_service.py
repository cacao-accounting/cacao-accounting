# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Alta y edición de tarifas de catálogo independientes de HTTP."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from cacao_accounting.admin.price_list_service import _require_price_editor
from cacao_accounting.audit_trail_service import log_create, log_update
from cacao_accounting.database import Item, ItemPrice, PriceList, UOM, database
from cacao_accounting.i18n import _
from cacao_accounting.numbers import MAX_CURRENCY_DECIMALS, coerce_decimal
from cacao_accounting.price_management import lock_price_list
from cacao_accounting.pricing_access import user_can_edit_price_list

MENSAJE_TARIFA_DUPLICADA = "Ya existe una tarifa con los mismos criterios para este artículo."


def _decimal_value(
    values: Mapping[str, Any],
    name: str,
    default: str = "0",
    *,
    non_negative: bool = False,
    max_fractional_digits: int | None = None,
) -> Decimal:
    """Convierte un campo decimal del mapping con los mensajes del formulario."""
    value = values.get(name)
    decimal_text = value if value not in (None, "") else default
    return coerce_decimal(decimal_text, name, non_negative=non_negative, max_fractional_digits=max_fractional_digits)


def _date_value(values: Mapping[str, Any], name: str) -> date | None:
    """Convierte una fecha ISO del mapping o lanza un error de validación legible."""
    value = values.get(name)
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(_("El campo %(field)s debe ser una fecha válida.") % {"field": name}) from exc


def validate_item_price_references(item_code: str, uom: str | None) -> str | None:
    """Devuelve un mensaje si el artículo o la unidad de medida no están disponibles."""
    item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if item is None:
        return _("El artículo seleccionado no existe.")
    if not item.is_active:
        return _("El artículo seleccionado no está activo.")
    if not uom:
        return None
    unidad = database.session.execute(database.select(UOM).filter_by(code=uom)).scalar_one_or_none()
    if unidad is None:
        return _("La unidad de medida seleccionada no existe.")
    if not unidad.is_active:
        return _("La unidad de medida seleccionada no está activa.")
    return None


def _criteria_match(candidate: Any, min_qty: Any, valid_from: Any, valid_upto: Any) -> bool:
    """Compara criterios efectivos con igualdad exacta para valores NULL."""
    return candidate.min_qty == min_qty and candidate.valid_from == valid_from and candidate.valid_upto == valid_upto


def duplicate_item_price_error(
    price_list_id: str,
    item_code: str,
    uom: str | None,
    min_qty: Any,
    valid_from: Any,
    valid_upto: Any,
    *,
    exclude_id: str | None = None,
) -> str | None:
    """Rechaza tarifas contradictorias con criterios idénticos."""
    query = database.select(ItemPrice).filter_by(price_list_id=price_list_id, item_code=item_code).with_for_update()
    if uom is None:
        query = query.where(ItemPrice.uom.is_(None))
    else:
        query = query.filter_by(uom=uom)
    if exclude_id:
        query = query.where(ItemPrice.id != exclude_id)
    for candidate in database.session.execute(query).scalars().all():
        if _criteria_match(candidate, min_qty, valid_from, valid_upto):
            return _(MENSAJE_TARIFA_DUPLICADA)
    return None


def _snapshot(item_price: ItemPrice) -> dict[str, Any]:
    """Captura los campos persistentes de una tarifa para auditoría."""
    return {column.name: getattr(item_price, column.name) for column in item_price.__table__.columns}


def _require_editable_price_list(price_list: PriceList) -> None:
    """Exige permiso de edición sobre la lista concreta."""
    if not user_can_edit_price_list(price_list):
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))


def create_item_price(
    values: Mapping[str, Any],
    *,
    lock_fn: Callable[[str], None] | None = None,
    duplicate_fn: Callable[..., str | None] | None = None,
) -> ItemPrice:
    """Crea una tarifa validando referencias, duplicados y bloqueo de lista."""
    _require_price_editor()
    price_list_id = str(values.get("price_list_id") or "")
    price_list = database.session.get(PriceList, price_list_id)
    if price_list is None:
        raise LookupError("Price list not found")
    _require_editable_price_list(price_list)
    price_value = _decimal_value(values, "price", non_negative=True, max_fractional_digits=MAX_CURRENCY_DECIMALS)
    min_qty = _decimal_value(values, "min_qty", max_fractional_digits=9)
    valid_from = _date_value(values, "valid_from")
    valid_upto = _date_value(values, "valid_upto")
    if not price_value.is_finite():
        raise ValueError(_("El precio debe ser finito."))
    item_code = str(values.get("item_code") or "")
    uom = str(values.get("uom") or "") or None
    reference_error = validate_item_price_references(item_code, uom)
    if reference_error:
        raise ValueError(reference_error)
    if lock_fn is not None:
        lock_fn(price_list.id)
    else:
        lock_price_list(price_list.id)
    error_checker = duplicate_fn or duplicate_item_price_error
    duplicate_error = error_checker(price_list.id, item_code, uom, min_qty, valid_from, valid_upto)
    if duplicate_error:
        raise ValueError(duplicate_error)
    item_price = ItemPrice(
        item_code=item_code,
        price_list_id=price_list.id,
        uom=uom,
        price=price_value,
        min_qty=min_qty,
        valid_from=valid_from,
        valid_upto=valid_upto,
    )
    database.session.add(item_price)
    database.session.flush()
    log_create(item_price)
    return item_price


def _validated_expected_price(values: Mapping[str, Any], current: Decimal) -> Decimal:
    """Exige la versión esperada del precio antes de confirmar la edición."""
    expected_price = values.get("expected_price")
    if not expected_price or not str(expected_price).strip():
        raise ValueError(_("La versión del precio enviada no es válida."))
    try:
        expected = Decimal(str(expected_price))
    except Exception as exc:
        raise ValueError(_("La versión del precio enviada no es válida.")) from exc
    if not expected.is_finite():
        raise ValueError(_("La versión del precio enviada no es válida."))
    if expected != current:
        raise ValueError(_("El precio cambió mientras editaba. Recargue la lista antes de guardar."))
    return expected


def update_item_price(
    item_price_id: str,
    values: Mapping[str, Any],
    *,
    lock_fn: Callable[[str], None] | None = None,
    duplicate_fn: Callable[..., str | None] | None = None,
) -> ItemPrice:
    """Actualiza una tarifa bajo bloqueo con control de versión y edición parcial."""
    _require_price_editor()
    item_price = database.session.get(ItemPrice, item_price_id)
    if item_price is None:
        raise LookupError("Item price not found")
    price_list = database.session.get(PriceList, item_price.price_list_id)
    if price_list is None:
        raise LookupError("Price list not found")
    _require_editable_price_list(price_list)
    if lock_fn is not None:
        lock_fn(price_list.id)
    else:
        lock_price_list(price_list.id)
    database.session.expire(item_price)
    item_price = database.session.execute(
        database.select(ItemPrice).filter_by(id=item_price_id).with_for_update()
    ).scalar_one_or_none()
    if item_price is None:
        raise LookupError("Item price not found")
    reference_error = validate_item_price_references(item_price.item_code, item_price.uom)
    if reference_error:
        raise ValueError(reference_error)
    price_value = _decimal_value(values, "price", non_negative=True, max_fractional_digits=MAX_CURRENCY_DECIMALS)
    if not price_value.is_finite():
        raise ValueError(_("El precio debe ser finito."))
    expected = _validated_expected_price(values, item_price.price)
    before = _snapshot(item_price)
    error_checker = duplicate_fn or duplicate_item_price_error
    duplicate_error = error_checker(
        item_price.price_list_id,
        item_price.item_code,
        item_price.uom,
        item_price.min_qty,
        item_price.valid_from,
        item_price.valid_upto,
        exclude_id=item_price.id,
    )
    if duplicate_error:
        raise ValueError(duplicate_error)
    if price_value != expected:
        updated = database.session.execute(
            database.update(ItemPrice)
            .where(ItemPrice.id == item_price.id, ItemPrice.price == expected)
            .values(price=price_value)
            .execution_options(synchronize_session=False)
        )
        if getattr(updated, "rowcount", 0) != 1:
            raise ValueError(_("El precio cambió mientras editaba. Recargue la lista antes de guardar."))
        database.session.expire(item_price, ["price"])
    after = _snapshot(item_price)
    after["price"] = price_value
    log_update(item_price, before=before, after=after)
    return item_price
