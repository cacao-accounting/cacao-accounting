# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Escritura autorizada de listas de precios independiente de HTTP."""

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from cacao_accounting.audit_trail_service import log_create_snapshot, log_update
from cacao_accounting.database import Currency, Entity, Item, ItemPrice, Modules, PriceList, database
from cacao_accounting.default_scope import lock_default_scope
from cacao_accounting.i18n import _
from cacao_accounting.price_management import lock_price_list
from cacao_accounting.pricing_access import user_can_edit_price_list, user_can_manage_price_lists


def _require_price_editor() -> None:
    """Exige actor con permiso de precios y módulo administrativo habilitado."""
    enabled = database.session.execute(database.select(Modules.id).filter_by(module="admin", enabled=True)).first()
    if enabled is None or not user_can_manage_price_lists():
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))


def _require_list_access(price_list: Any) -> None:
    if not user_can_edit_price_list(price_list):
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))


def _validate_references(company: str | None, currency: str | None) -> None:
    if company and database.session.execute(database.select(Entity.id).filter_by(code=company)).scalar_one_or_none() is None:
        raise ValueError(_("La compañía seleccionada no existe."))
    if (
        currency
        and database.session.execute(database.select(Currency.id).filter_by(code=currency, active=True)).scalar_one_or_none()
        is None
    ):
        raise ValueError(_("La moneda seleccionada no existe o no está activa."))


def _flag(values: Mapping[str, Any], field: str, *, presence: bool) -> bool:
    value = values.get(field)
    if isinstance(value, bool):
        return value
    return value is not None if presence else bool(value)


def _price_list_snapshot(price_list: PriceList) -> dict[str, Any]:
    """Captura lista y tarifas asociadas para la auditoría."""
    snapshot = {column.name: getattr(price_list, column.name) for column in price_list.__table__.columns}
    prices = database.session.execute(database.select(ItemPrice).filter_by(price_list_id=price_list.id)).scalars()
    snapshot["item_prices"] = [
        {column.name: getattr(row, column.name) for column in ItemPrice.__table__.columns} for row in prices
    ]
    snapshot["selling_defaults"] = _selling_default_ids(price_list.company)
    return snapshot


def _selling_default_ids(company: str | None) -> list[str]:
    """Identifica las listas predeterminadas afectadas en un ámbito."""
    return list(
        database.session.execute(
            database.select(PriceList.id)
            .where(PriceList.company == company, PriceList.is_selling.is_(True), PriceList.is_default.is_(True))
            .order_by(PriceList.id)
        ).scalars()
    )


def _set_selling_default(price_list: PriceList, *, create_prices: bool) -> None:
    """Sustituye la predeterminada y, en alta, genera tarifas estándar."""
    database.session.execute(
        database.update(PriceList)
        .where(PriceList.id != price_list.id, PriceList.company == price_list.company, PriceList.is_selling.is_(True))
        .values(is_default=False)
    )
    if not create_prices:
        return
    items = database.session.execute(
        database.select(Item).where(
            Item.is_active.is_(True), Item.is_sale_item.is_(True), Item.standard_rate.is_not(None), Item.standard_rate >= 0
        )
    ).scalars()
    for item in items:
        database.session.add(
            ItemPrice(
                item_code=item.code,
                price_list_id=price_list.id,
                uom=item.sale_uom or item.default_uom,
                price=item.standard_rate,
            )
        )


def create_price_list(values: Mapping[str, Any]) -> PriceList:
    """Crea una lista y sus tarifas iniciales sin confirmar la transacción."""
    _require_price_editor()
    name = str(values.get("name") or "").strip()
    if not name:
        raise ValueError(_("El nombre de la lista de precios es obligatorio."))
    company, currency = values.get("company") or None, values.get("currency") or None
    _validate_references(company, currency)
    price_list = PriceList(
        name=name,
        currency=currency,
        company=company,
        is_buying=_flag(values, "is_buying", presence=False),
        is_selling=_flag(values, "is_selling", presence=True),
        is_default=_flag(values, "is_default", presence=False),
        is_active=_flag(values, "is_active", presence=True),
    )
    _require_list_access(price_list)
    if price_list.is_default and not price_list.is_active:
        raise ValueError(_("Una lista inactiva no puede ser predeterminada."))
    if price_list.is_default and price_list.is_selling:
        lock_default_scope("price_list_default", company, "selling")
    previous_defaults = _selling_default_ids(company) if price_list.is_default and price_list.is_selling else []
    database.session.add(price_list)
    database.session.flush()
    if price_list.is_default and price_list.is_selling:
        _set_selling_default(price_list, create_prices=True)
    snapshot = _price_list_snapshot(price_list)
    snapshot["replaced_defaults"] = previous_defaults
    log_create_snapshot(price_list, snapshot)
    return price_list


def _updated_reference(values: Mapping[str, Any], field: str, current: str | None, partial: bool) -> str | None:
    """Conserva una referencia omitida en una edición parcial."""
    if partial and field not in values:
        return current
    return str(values.get(field) or "").strip() or None


def _update_candidate(price_list: PriceList, values: Mapping[str, Any], partial: bool) -> SimpleNamespace:
    """Construye y valida el estado solicitado para la lista bloqueada."""
    company = _updated_reference(values, "company", price_list.company, partial)
    currency = _updated_reference(values, "currency", price_list.currency, partial)
    _validate_references(company, currency)
    if partial and "name" in values:
        name = str(values.get("name") or "").strip()
    else:
        name = str(values.get("edit_name") or values.get("name") or price_list.name or "").strip()
    if not name:
        raise ValueError(_("El nombre de la lista de precios es obligatorio."))
    candidate = SimpleNamespace(name=name, company=company, currency=currency)
    for field in ("is_buying", "is_selling", "is_default", "is_active"):
        setattr(
            candidate,
            field,
            _flag(values, field, presence=True) if not partial or field in values else getattr(price_list, field),
        )
    _require_list_access(candidate)
    if candidate.is_default and not candidate.is_active:
        raise ValueError(_("Una lista inactiva no puede ser predeterminada."))
    if company != price_list.company or currency != price_list.currency:
        has_prices = database.session.execute(
            database.select(ItemPrice.id).filter_by(price_list_id=price_list.id).limit(1)
        ).first()
        if has_prices:
            raise ValueError(_("No se puede cambiar la compañía o moneda de una lista que ya tiene precios."))
    return candidate


def update_price_list(price_list_id: str, values: Mapping[str, Any], *, partial: bool = False) -> PriceList:
    """Actualiza la lista bajo bloqueo, verificando el alcance anterior y nuevo."""
    _require_price_editor()
    price_list = database.session.get(PriceList, price_list_id)
    if price_list is None:
        raise LookupError("Price list not found")
    _require_list_access(price_list)
    lock_price_list(price_list.id)
    database.session.expire(price_list)
    price_list = database.session.get(PriceList, price_list_id)
    if price_list is None:
        raise LookupError("Price list not found")
    _require_list_access(price_list)
    candidate = _update_candidate(price_list, values, partial)
    if candidate.is_default and candidate.is_selling:
        lock_default_scope("price_list_default", candidate.company, "selling")
    before = _price_list_snapshot(price_list)
    price_list.name, price_list.company, price_list.currency = candidate.name, candidate.company, candidate.currency
    for field in ("is_buying", "is_selling", "is_default", "is_active"):
        setattr(price_list, field, getattr(candidate, field))
    if candidate.is_default and candidate.is_selling:
        _set_selling_default(price_list, create_prices=False)
    log_update(price_list, before=before, after=_price_list_snapshot(price_list))
    return price_list
