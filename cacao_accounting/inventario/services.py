# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Inventarios."""

import logging
import re
import sqlite3

from dataclasses import dataclass
from datetime import date

from decimal import Decimal

from typing import Any, Mapping

from sqlalchemy.exc import IntegrityError

from cacao_accounting.exceptions import flash_error
from cacao_accounting.numbers import coerce_decimal, quantize_scale
from cacao_accounting.pricing_access import user_can_edit_price_list

from flask import abort, flash, redirect, render_template, request, url_for

from flask_login import current_user

from cacao_accounting.database import (
    Accounts,
    Batch,
    CostCenter,
    DeliveryNote,
    DocumentRelation,
    Entity,
    Item,
    ItemCategory,
    ItemPrice,
    NamingSeries,
    PriceList,
    Project,
    PurchaseReceipt,
    StockBin,
    StockEntry,
    StockEntryItem,
    UOM,
    Unit,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)

from cacao_accounting.contabilidad.default_accounts import account_label

from cacao_accounting.database.helpers import get_active_naming_series

from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.runtime_mode import is_cloud_mode, is_desktop_mode


from cacao_accounting.document_flow import (
    DocumentFlowError,
    create_document_relation,
)


from cacao_accounting.document_identifiers import assign_document_identifier

from cacao_accounting.decorators import exige_acceso_compania

from cacao_accounting.version import APPNAME

from cacao_accounting.audit_trail_service import log_create, log_update

from cacao_accounting.inventario.service import (
    InventoryServiceError,
    ItemParams,
    convert_item_qty,
    parse_item_account_rows,
    parse_item_uom_rows,
    update_item_with_uoms,
    validate_stock_reconciliation_line_keys,
)

from cacao_accounting.i18n import _, _l

logger = logging.getLogger(__name__)

INVENTARIO_INVENTARIO_ENTRADA_NUEVO = "inventario.inventario_entrada_nuevo"

INVENTARIO_ENTRADA_LISTA_HTML = "inventario/entrada_lista.html"

INVENTARIO_INVENTARIO_ENTRADA = "inventario.inventario_entrada"

_INVENTORY_STOCK_ENTRY = "inventory.stock_entry"

_LABEL_DOCUMENTO_ORIGEN = "documento origen"

STOCK_ENTRY_PURPOSES = frozenset(
    {
        "material_receipt",
        "material_issue",
        "material_transfer",
        "stock_reconciliation",
        "adjustment_positive",
        "adjustment_negative",
    }
)


def _is_duplicate_master_code_violation(error: IntegrityError, table_name: str) -> bool:
    """Identifica colisiones conocidas de código único en UOM y bodegas."""
    constraints_by_table = {
        "uom": {"ix_uom_code"},
        "warehouse": {"uq_warehouse_code", "uq_warehouse_code_global"},
    }
    sqlite_columns_by_table = {"uom": "uom.code", "warehouse": "warehouse.code"}
    constraints = constraints_by_table.get(table_name)
    sqlite_columns = sqlite_columns_by_table.get(table_name)
    if not constraints or not sqlite_columns:
        return False

    original = error.orig
    diagnostic = getattr(original, "diag", None)
    constraint_name = getattr(diagnostic, "constraint_name", None)
    if constraint_name in constraints:
        return True

    message = str(original).lower()
    if any(constraint.lower() in message for constraint in constraints):
        return True

    dialect = database.engine.dialect.name
    if dialect == "sqlite":
        error_code = getattr(original, "sqlite_errorcode", None)
        return bool(
            error_code is not None
            and error_code & 0xFF == sqlite3.SQLITE_CONSTRAINT
            and "unique constraint failed" in message
            and sqlite_columns in message
        )

    return False


def _parse_date(value: str | None) -> date | None:
    """Parsea una fecha en formato ISO."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _inventory_company_scoped_select(model: type[Any]):
    """Build an inventory query restricted to assigned companies."""
    companies = _inventory_authorized_companies()
    query = database.select(model)
    if not companies:
        return query.where(database.false())
    return query.where(model.company.in_(companies))


def _inventory_authorized_companies() -> list[str]:
    """Return companies the current user may consult in inventory."""
    permissions = Permisos(
        modulo=obtener_id_modulo_por_nombre("inventory"),
        usuario=current_user.id,
    )
    return list(permissions.obtener_companias_autorizadas()) if permissions.consultar else []


@dataclass(frozen=True)
class ItemPriceListRow:
    """Precio de un articulo en una lista visible de una compania autorizada."""

    company: str
    price_list_name: str
    is_buying: bool
    is_selling: bool
    currency: str
    uom: str
    min_qty: Decimal | None
    valid_from: date | None
    valid_upto: date | None
    price: Decimal | None
    item_price_id: str | None
    can_edit: bool


def list_item_price_rows_visible(item_code: str) -> list[ItemPriceListRow]:
    """Lista precios de compra y venta del articulo segun el alcance del usuario.

    Solo se incluyen listas activas de companias autorizadas en Inventario. Las
    listas sin tarifa para el articulo se muestran como fila sin precio. Los
    precios de compra son de solo lectura; una tarifa de una lista de venta es
    editable si el usuario tiene permiso vigente para editar precios de venta.
    """
    companies = _inventory_authorized_companies()
    if not companies:
        return []
    price_lists = list(
        database.session.execute(
            database.select(PriceList)
            .where(PriceList.company.in_(companies), PriceList.is_active.is_(True))
            .order_by(PriceList.company, PriceList.is_selling, PriceList.name)
        ).scalars()
    )
    if not price_lists:
        return []
    list_ids = [price_list.id for price_list in price_lists]
    prices = list(
        database.session.execute(
            database.select(ItemPrice).where(
                ItemPrice.item_code == item_code,
                ItemPrice.price_list_id.in_(list_ids),
            )
        ).scalars()
    )
    prices_by_list: dict[str, list[ItemPrice]] = {list_id: [] for list_id in list_ids}
    for price in prices:
        prices_by_list.setdefault(price.price_list_id, []).append(price)
    rows: list[ItemPriceListRow] = []
    for price_list in price_lists:
        editable_list = price_list.is_selling and not price_list.is_buying and user_can_edit_price_list(price_list)
        entries = sorted(
            prices_by_list.get(price_list.id, []),
            key=lambda entry: (
                entry.uom or "",
                entry.min_qty is not None,
                entry.min_qty if entry.min_qty is not None else Decimal("0"),
                entry.valid_from or date.min,
                entry.valid_upto or date.max,
            ),
        )
        if not entries:
            rows.append(
                ItemPriceListRow(
                    company=str(price_list.company or ""),
                    price_list_name=price_list.name,
                    is_buying=bool(price_list.is_buying),
                    is_selling=bool(price_list.is_selling),
                    currency=str(price_list.currency or ""),
                    uom="",
                    min_qty=None,
                    valid_from=None,
                    valid_upto=None,
                    price=None,
                    item_price_id=None,
                    can_edit=False,
                )
            )
            continue
        for entry in entries:
            rows.append(
                ItemPriceListRow(
                    company=str(price_list.company or ""),
                    price_list_name=price_list.name,
                    is_buying=bool(price_list.is_buying),
                    is_selling=bool(price_list.is_selling),
                    currency=str(price_list.currency or ""),
                    uom=str(entry.uom or ""),
                    min_qty=entry.min_qty,
                    valid_from=entry.valid_from,
                    valid_upto=entry.valid_upto,
                    price=entry.price,
                    item_price_id=entry.id,
                    can_edit=editable_list,
                )
            )
    return rows


def _inventory_company_choices() -> list[tuple[str, str]]:
    """Compañías habilitadas sobre las que el usuario actúa en Inventario.

    El selector y la validación del formulario de movimientos deben usar el
    alcance del propio módulo; el helper contable no refleja esos permisos
    (#1173). Se incluyen las compañías con consulta o alta para que un
    operador de bodega sin rol contable pueda registrar movimientos y para
    que el POST de una compañía ajena conserve la validación del servicio.

    Returns:
        Pares ``(código, nombre)`` ordenados por código; vacío sin permiso.
    """
    permissions = Permisos(
        modulo=obtener_id_modulo_por_nombre("inventory"),
        usuario=current_user.id,
    )
    if not (permissions.consultar or permissions.crear):
        return []
    companies = list(permissions.obtener_companias_autorizadas())
    if not companies:
        return []
    entities = database.session.execute(
        database.select(Entity).where(Entity.code.in_(companies), Entity.enabled.is_(True)).order_by(Entity.code)
    ).scalars()
    return [(entity.code, entity.name or entity.company_name) for entity in entities]


def _apply_inventory_company_scope(base_query: Any, model: type[Any]) -> Any:
    """Apply explicit or authorized company scope to an inventory list query."""
    if not hasattr(model, "company"):
        return base_query
    explicit_company = request.args.get("company")
    if explicit_company:
        # #1176/#1543: un parámetro de filtro no debe ampliar el alcance;
        # hay que autorizar en Inventario la compañía pedida antes de usarla.
        if explicit_company not in _inventory_authorized_companies():
            abort(403)
        return base_query.filter(model.company == explicit_company)
    if getattr(current_user, "classification", None) == "admin" and is_desktop_mode():
        return base_query
    companies = _inventory_authorized_companies()
    if not companies:
        return base_query.where(database.false())
    return base_query.where(model.company.in_(companies))


def _inventory_period_company() -> str | None:
    """Resolve the sole authorized company used by inventory period filters."""
    period_company: str | None = request.args.get("company")
    if period_company:
        # Mismo alcance exigido que el filtro de listado: sin autorización de
        # Inventario sobre la compañía pedida, la resolvemos sin ampliarla.
        if period_company not in _inventory_authorized_companies():
            abort(403)
        return period_company
    if getattr(current_user, "classification", None) == "admin" and is_desktop_mode():
        return period_company
    permissions = Permisos(
        modulo=obtener_id_modulo_por_nombre("inventory"),
        usuario=current_user.id,
    )
    if permissions.consultar:
        companies = list(permissions.obtener_companias_autorizadas())
        if len(companies) == 1:
            return companies[0]
    return period_company


def _apply_inventory_period_scope(base_query: Any, model: type[Any]) -> Any:
    """Apply accounting period filters when the inventory model supports posting dates."""
    from cacao_accounting.list_filters import apply_period_filter, require_period_company

    if not hasattr(model, "posting_date"):
        return base_query
    period_from = request.args.get("accounting_period_from") or request.args.get("period_from")
    period_to = request.args.get("accounting_period_to") or request.args.get("period_to")
    period_company = _inventory_period_company()
    if not (period_from or period_to or period_company):
        return base_query
    return apply_period_filter(
        base_query,
        model,
        require_period_company(("inventory",), current_user=current_user, default_company=period_company),
        period_from,
        period_to,
        default_when_missing=True,
    )


def _paginate_list(model: type[Any], search_fields: tuple[Any, ...], query: Any = None, *, include_status: bool = True) -> Any:
    """Pagina un listado de inventario aplicando filtro por período contable."""
    from cacao_accounting.list_filters import apply_list_filters, attach_period_picker

    base_query = query if query is not None else database.select(model)
    base_query = _apply_inventory_company_scope(base_query, model)
    base_query = _apply_inventory_period_scope(base_query, model)
    filtered_query = apply_list_filters(base_query, model, search_fields, include_status=include_status)
    paginated = database.paginate(
        filtered_query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    attach_period_picker(paginated, model, "inventory", current_user=current_user)
    return paginated


def _inventory_writable_company_select():
    """Build a query for companies with inventory write access."""
    permissions = Permisos(
        modulo=obtener_id_modulo_por_nombre("inventory"),
        usuario=current_user.id,
    )
    companies = permissions.obtener_companias_autorizadas() if permissions.crear else []
    if not companies:
        return database.select(Entity.code).where(database.false())
    return database.select(Entity.code).where(Entity.code.in_(companies), Entity.enabled.is_(True))


def _series_choices(entity_type: str, company: str | None) -> list[tuple[str, str]]:
    """Construye las opciones de series activas para un doctype y compania."""
    if not company:
        return []

    return [
        (str(series.id), f"{series.name} ({series.prefix_template})")
        for series in get_active_naming_series(entity_type=entity_type, company=company)
    ]


def _item_params_from_form(form) -> ItemParams:
    """Construye ItemParams desde los datos del formulario."""

    def text(name: str, default: str = "") -> str:
        """Obtiene y normaliza un texto del formulario."""
        return str(form.get(name) or default).strip()

    def optional_text(name: str) -> str | None:
        """Obtiene un texto opcional del formulario."""
        return text(name) or None

    def checked(name: str) -> bool:
        """Indica si el checkbox del formulario fue enviado."""
        return form.get(name) is not None

    return ItemParams(
        name=text("name"),
        description=optional_text("description"),
        item_type=text("item_type", "goods"),
        is_stock_item=checked("is_stock_item"),
        is_purchase_item=checked("is_purchase_item"),
        is_sale_item=checked("is_sale_item"),
        item_category_id=optional_text("item_category_id"),
        default_uom=text("default_uom"),
        purchase_uom=optional_text("purchase_uom"),
        sale_uom=optional_text("sale_uom"),
        weight=_form_decimal("weight"),
        weight_uom=optional_text("weight_uom"),
        volume=_form_decimal("volume"),
        volume_uom=optional_text("volume_uom"),
        default_warehouse_id=optional_text("default_warehouse_id"),
        default_supplier_id=optional_text("default_supplier_id"),
        allow_negative_stock=checked("allow_negative_stock"),
        min_stock_qty=_form_decimal("min_stock_qty"),
        max_stock_qty=_form_decimal("max_stock_qty"),
        reorder_level=_form_decimal("reorder_level"),
        standard_rate=_form_decimal("standard_rate"),
        last_purchase_rate=_form_decimal("last_purchase_rate"),
        currency=optional_text("currency"),
        brand=optional_text("brand"),
        model_name=optional_text("model_name"),
        barcode=optional_text("barcode"),
        has_batch=checked("has_batch"),
        has_serial_no=checked("has_serial_no"),
        has_expiry_date=checked("has_expiry_date"),
        uom_rows=parse_item_uom_rows(form),
        account_rows=parse_item_account_rows(form),
    )


def _process_item_edit(item, formulario):
    """Procesa el POST de edición de un artículo."""
    if not formulario.validate():
        flash(_("Revise los datos del formulario de artículo."), "danger")
        return None
    try:
        update_item_with_uoms(item_code=item.code, params=_item_params_from_form(request.form))
        image_file = request.files.get("image") or request.files.get("product_image") or request.files.get("file")
        if image_file and image_file.filename and is_cloud_mode():
            try:
                from cacao_accounting.attachment_service import upload_item_image
                from flask_login import current_user

                upload_item_image(item.code, image_file, user_id=getattr(current_user, "id", None))
            except Exception as exc:
                flash(_("Imagen no actualizada: %(error)s") % {"error": exc}, "warning")
        database.session.commit()
        from cacao_accounting.cache import invalidate_cache

        invalidate_cache("smart-select-master-data")
        flash(_("Artículo actualizado correctamente."), "success")
        return redirect(url_for("inventario.inventario_articulo", item_id=item.code))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return None


def _uom_choices(include_codes: set[str] | None = None) -> list[tuple[str, str]]:
    """Devuelve las UOM activas y las históricas expresamente incluidas."""
    incluidas = include_codes or set()
    return [
        (u.code, u.name)
        for u in database.session.execute(database.select(UOM).order_by(UOM.name)).scalars().all()
        if u.is_active or u.code in incluidas
    ]


def _lote_item_choices() -> list[tuple[str, str]]:
    """Devuelve items inventariables con control de lote para el formulario de lote."""
    items = (
        database.session.execute(
            database.select(Item)
            .where(
                Item.is_active.is_(True),
                Item.is_stock_item.is_(True),
                (Item.has_batch.is_(True)) | (Item.has_expiry_date.is_(True)),
            )
            .order_by(Item.code)
        )
        .scalars()
        .all()
    )
    return [(item.code, f"{item.code} - {item.name}") for item in items]


def _item_uom_rows_for_template(form_data: Mapping[str, Any]) -> list[dict[str, str]]:
    """Normaliza filas de UOM para re-renderizar el formulario."""
    codes = _form_values(form_data, "uom_code")
    factors = _form_values(form_data, "uom_conversion_factor")
    if not codes and not factors:
        return [{"uom_code": "", "conversion_factor": ""}]
    rows = []
    for index, code in enumerate(codes):
        factor = factors[index] if index < len(factors) else ""
        cleaned_code = str(code or "").strip()
        cleaned_factor = str(factor or "").strip()
        if cleaned_code or cleaned_factor:
            rows.append({"uom_code": cleaned_code, "conversion_factor": cleaned_factor})
    return rows or [{"uom_code": "", "conversion_factor": ""}]


def _form_values(form_data: Mapping[str, Any], field_name: str) -> list[Any]:
    """Read repeated form fields from Flask forms or plain mapping fixtures."""
    getlist = getattr(form_data, "getlist", None)
    values = getlist(field_name) if callable(getlist) else form_data.get(field_name)
    if values is None:
        return []
    if isinstance(values, (list, tuple)):
        return list(values)
    return [values]


def _company_choices() -> list[tuple[str, str]]:
    """Devuelve companias disponibles para el formulario de item."""
    entities = (
        database.session.execute(
            database.select(Entity).where(Entity.code.in_(_inventory_writable_company_select())).order_by(Entity.code)
        )
        .scalars()
        .all()
    )
    return [("", "")] + [(entity.code, entity.name) for entity in entities]


def _account_choices() -> list[dict[str, str]]:
    """Devuelve cuentas activas para la tabla contable del item."""
    accounts = (
        database.session.execute(
            database.select(Accounts)
            .filter_by(active=True, enabled=True, group=False)
            .where(Accounts.entity.in_(_inventory_writable_company_select()))
            .order_by(Accounts.entity, Accounts.code)
        )
        .scalars()
        .all()
    )
    return [{"id": account.id, "label": f"{account.entity} - {account.code} - {account.name}"} for account in accounts]


def _cost_center_choices() -> list[dict[str, str]]:
    """Devuelve centros de costo activos para la tabla contable del item."""
    cost_centers = (
        database.session.execute(
            database.select(CostCenter)
            .filter_by(active=True, enabled=True, group=False)
            .where(CostCenter.entity.in_(_inventory_writable_company_select()))
            .order_by(CostCenter.entity, CostCenter.code)
        )
        .scalars()
        .all()
    )
    return [
        {"code": cost_center.code, "label": f"{cost_center.entity} - {cost_center.code} - {cost_center.name}"}
        for cost_center in cost_centers
    ]


def _item_account_rows_for_template(form_data: Mapping[str, Any]) -> list[dict[str, str]]:
    """Normaliza filas contables para re-renderizar el formulario."""
    parsed_rows = parse_item_account_rows(form_data)
    if not parsed_rows:
        return [
            {
                "company": "",
                "expense_account_id": "",
                "income_account_id": "",
                "cogs_account_id": "",
                "stock_adjustment_account_id": "",
                "cost_center_code": "",
            }
        ]
    return [
        {
            "company": row.company,
            "expense_account_id": row.expense_account_id or "",
            "income_account_id": row.income_account_id or "",
            "cogs_account_id": row.cogs_account_id or "",
            "stock_adjustment_account_id": row.stock_adjustment_account_id or "",
            "cost_center_code": row.cost_center_code or "",
        }
        for row in parsed_rows
    ]


def _item_category_choices() -> list[tuple[str, str]]:
    """Devuelve categorias de articulo disponibles para el formulario."""
    categories = (
        database.session.execute(database.select(ItemCategory).filter_by(is_active=True).order_by(ItemCategory.name))
        .scalars()
        .all()
    )
    return [("", "")] + [(cat.id, cat.name) for cat in categories]


def _currency_choices() -> list[tuple[str, str]]:
    """Devuelve monedas disponibles para el formulario de item."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_monedas_activas

    return obtener_lista_monedas_activas()


def _warehouse_company_rows_for_template(form_data: Any) -> list[dict[str, str]]:
    """Reconstruye filas de configuracion de bodega por compañia desde el formulario.

    Conserva los valores enviados y resuelve sus etiquetas legibles para que un
    POST rechazado no degrade los smart-select a codigos o identificadores.
    """
    companies = form_data.getlist("warehouse_company")
    accounts = form_data.getlist("warehouse_inventory_account_id")
    rows: list[dict[str, str]] = []
    for index, company in enumerate(companies):
        account_id = accounts[index] if index < len(accounts) else ""
        company_code = str(company or "").strip()
        account_id = str(account_id or "").strip()
        entity = database.session.execute(database.select(Entity).filter_by(code=company_code)).scalar_one_or_none()
        account = database.session.get(Accounts, account_id) if account_id else None
        rows.append(
            {
                "company": company_code,
                "company_label": f"{entity.code} - {entity.name}" if entity else company_code,
                "inventory_account_id": account_id,
                "inventory_account_label": f"{account.code} - {account.name}" if account else account_id,
            }
        )
    return rows or [{"company": "", "company_label": "", "inventory_account_id": "", "inventory_account_label": ""}]


def _validate_warehouse_company_rows(rows: list[dict[str, str]]) -> None:
    """Valida filas contables de bodega por compañía."""
    if not rows:
        raise ValueError(_("La bodega requiere al menos una configuración por compañía."))
    if len(rows) > 1:
        raise ValueError(_("El modelo actual permite una sola compañía por bodega."))
    seen: set[str] = set()
    for row in rows:
        company = row["company"]
        if company in seen:
            raise ValueError(_("No se puede repetir la misma compañía en la bodega."))
        seen.add(company)
        company_exists = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
        if company_exists is None:
            raise ValueError(_("La compañía seleccionada no existe."))
        account_id = row["inventory_account_id"]
        if not account_id:
            raise ValueError(_("La cuenta de inventario es obligatoria para la configuración de la bodega."))
        account = database.session.get(Accounts, account_id)
        if account is None or account.entity != company:
            raise ValueError(_("La cuenta de inventario debe pertenecer a la compañía seleccionada."))
        if (account.account_type or "").strip().lower() != "inventory":
            raise ValueError(_("La cuenta seleccionada debe ser de tipo inventario."))
        if not account.active or not account.enabled or account.group:
            raise ValueError(_("La cuenta de inventario debe estar activa, habilitada y ser una cuenta hoja."))


def _save_warehouse_company_rows(warehouse_code: str, rows: list[dict[str, str]]) -> None:
    """Persist warehouse company accounting configuration."""
    for row in rows:
        database.session.add(
            WarehouseCompanyAccount(
                warehouse_code=warehouse_code,
                company=row["company"],
                inventory_account_id=row["inventory_account_id"] or None,
                is_active=True,
            )
        )


def _form_decimal(
    field_name: str,
    default: str = "0",
    *,
    non_negative: bool = False,
    positive: bool = False,
) -> Decimal:
    """Convierte un valor de formulario a Decimal finito o lanza un error de validación."""
    value = request.form.get(field_name)
    return coerce_decimal(
        value if value not in (None, "") else default,
        field_name,
        non_negative=non_negative,
        positive=positive,
    )


def _line_amount(index: int) -> Decimal:
    """Calcula el monto de una línea con datos confiables del servidor."""
    return _form_decimal(f"qty_{index}", "1", non_negative=True) * _form_decimal(f"rate_{index}", "0", non_negative=True)


def _create_line_relation(
    index: int,
    target_type: str,
    target_id: str,
    target_item_id: str,
    qty: Decimal,
    uom: str | None,
    rate: Decimal,
    amount: Decimal,
) -> None:
    """Crea relacion documental para una linea importada desde un origen."""
    source_type = request.form.get(f"source_type_{index}")
    source_id = request.form.get(f"source_id_{index}")
    source_item_id = request.form.get(f"source_item_id_{index}")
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


def _stock_entry_line_detail(entry: StockEntry, index: int) -> tuple[str | None, str | None, str | None]:
    """Devuelve centro de costo, proyecto y observaciones admitidos por la línea.

    El modal genérico también envía cuenta contable y unidad de negocio; se
    rechazan para no descartar en silencio valores editados (#1888).
    """
    if request.form.get(f"account_{index}", "").strip() or request.form.get(f"unit_{index}", "").strip():
        raise ValueError(_("La línea de inventario no admite cuenta contable ni unidad de negocio."))
    cost_center = request.form.get(f"cost_center_{index}", "").strip() or None
    project = request.form.get(f"project_{index}", "").strip() or None
    _validate_stock_entry_dimensions(entry.company, cost_center, None, project)
    return cost_center, project, request.form.get(f"remarks_{index}", "").strip() or None


def _stock_entry_line_batch_id(item_code: str, index: int) -> str | None:
    """Resuelve el lote de la línea por el ID seleccionado o por su número.

    El selector del detalle de línea envía ``batch_id``; el campo visible de la
    grilla captura el número de lote legible (#2642). Se valida que el lote
    exista para el artículo y que no contradiga una selección previa.
    """
    batch_id = (request.form.get(f"batch_id_{index}") or "").strip() or None
    batch_no = (request.form.get(f"batch_no_{index}") or "").strip() or None
    if not batch_no:
        return batch_id
    batch = (
        database.session.execute(database.select(Batch).filter_by(item_code=item_code, batch_no=batch_no)).scalars().first()
    )
    if batch is None:
        raise ValueError(_("El lote %(batch)s no existe para el item %(item)s.") % {"batch": batch_no, "item": item_code})
    if batch_id and batch.id != batch_id:
        raise ValueError(_("El lote capturado no coincide con el lote seleccionado."))
    return str(batch.id)


def _save_stock_entry_item(entry: StockEntry, index: int, item_code: str) -> Decimal:
    """Create one stock movement line and its source relation."""
    line_cost_center, line_project, line_remarks = _stock_entry_line_detail(entry, index)
    qty = _form_decimal(f"qty_{index}", "1", non_negative=True)
    rate = quantize_scale(_form_decimal(f"rate_{index}", "0", non_negative=True), 8)
    amount = quantize_scale(_line_amount(index), 8)
    if qty == 0 and entry.purpose in {"adjustment_positive", "adjustment_negative"}:
        amount = quantize_scale(_form_decimal(f"amount_{index}", "0", non_negative=True), 8)
    default_uom = _item_default_uom(item_code)
    uom = request.form.get(f"uom_{index}") or default_uom
    if not uom:
        raise ValueError(_("La linea del item %(item_code)s requiere una unidad de medida.") % {"item_code": item_code})
    _validate_active_stock_uom(uom)
    qty_in_base_uom = qty
    if uom and default_uom:
        try:
            qty_in_base_uom = convert_item_qty(item_code, qty, uom, default_uom)
        except InventoryServiceError as exc:
            raise ValueError(
                _("No se pudo convertir %(qty)s %(uom)s a %(default_uom)s para el item %(item_code)s.")
                % {"qty": qty, "uom": uom, "default_uom": default_uom, "item_code": item_code}
            ) from exc
    source_wh = request.form.get(f"source_warehouse_{index}", "").strip() or entry.from_warehouse
    target_wh = request.form.get(f"target_warehouse_{index}", "").strip() or entry.to_warehouse
    _validate_stock_entry_warehouses(entry, source_wh, target_wh)
    line = StockEntryItem(
        stock_entry_id=entry.id,
        item_code=item_code,
        source_warehouse=source_wh,
        target_warehouse=target_wh,
        qty=qty,
        uom=uom,
        qty_in_base_uom=qty_in_base_uom,
        basic_rate=rate,
        amount=amount,
        batch_id=_stock_entry_line_batch_id(item_code, index),
        serial_no=request.form.get(f"serial_no_{index}") or None,
        cost_center_code=line_cost_center,
        project_code=line_project,
        remarks=line_remarks,
    )
    database.session.add(line)
    database.session.flush()
    _create_line_relation(index, "stock_entry", entry.id, line.id, qty, uom, rate, amount)
    return amount


def _submitted_item_code_indexes() -> list[int]:
    """Devuelve los índices únicos de artículo enviados, ordenados numéricamente."""
    indexes: set[int] = set()
    for key in request.form:
        if not key.startswith("item_code_"):
            continue
        suffix = key.rsplit("_", 1)[1]
        if suffix.isdigit():
            try:
                indexes.add(int(suffix))
            except ValueError:
                continue
    return sorted(indexes)


def _reject_stock_entry_fiscal_charges() -> None:
    """Rechaza cargos fiscales: StockEntry no tiene contrato contable aprobado (#1888)."""
    for field in ("tax_lines_payload", "tax_summary_payload"):
        payload = (request.form.get(field) or "").strip()
        if payload and payload not in {"[]", "{}"}:
            raise ValueError(_("Las entradas de inventario no admiten cargos fiscales."))


def _save_stock_entry_items(entry: StockEntry) -> Decimal:
    """Guarda lineas de un movimiento de inventario."""
    _reject_stock_entry_fiscal_charges()
    total = Decimal("0")
    line_count = 0
    for i in _submitted_item_code_indexes():
        item_code = request.form.get(f"item_code_{i}", "")
        if item_code.strip():
            total += _save_stock_entry_item(entry, i, item_code)
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(_("El documento requiere al menos una línea."), 400)
    return total


def _stock_bin_snapshot(
    company: str | None, item_code: str, warehouse: str | None
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Devuelve cantidad, tasa, valor y reserva actual para item/bodega."""
    if not company or not warehouse:
        return Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")
    bin_row = (
        database.session.execute(
            database.select(StockBin).filter_by(company=company, item_code=item_code, warehouse=warehouse)
        )
        .scalars()
        .first()
    )
    if not bin_row:
        return Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")
    return (
        Decimal(str(bin_row.actual_qty or "0")),
        Decimal(str(bin_row.valuation_rate or "0")),
        Decimal(str(bin_row.stock_value or "0")),
        Decimal(str(bin_row.reserved_qty or "0")),
    )


def _item_default_uom(item_code: str) -> str | None:
    """Devuelve la unidad base del item por codigo."""
    item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalars().first()
    return item.default_uom if item else None


def _validate_active_stock_uom(uom_code: str) -> None:
    """Rechaza UOM inexistentes o inactivas en una línea de inventario."""
    uom = database.session.execute(database.select(UOM).filter_by(code=uom_code)).scalars().first()
    if uom is None:
        raise ValueError(_("La unidad de medida %(uom)s no existe.") % {"uom": uom_code})
    if not uom.is_active:
        raise ValueError(
            _("La unidad de medida %(uom)s está inactiva y no puede usarse en una configuración nueva.") % {"uom": uom_code}
        )


def _save_stock_reconciliation_item(entry: StockEntry, index: int, item_code: str, warehouse: str) -> Decimal:
    """Create one reconciliation line from the locked stock snapshot."""
    _validate_stock_entry_warehouses(entry, warehouse)
    current_qty, current_rate, current_value, _reserved_qty = _stock_bin_snapshot(entry.company, item_code, warehouse)
    uom = request.form.get(f"uom_{index}") or _item_default_uom(item_code)
    if not uom:
        raise ValueError(_("La conciliación del item %(item_code)s requiere una unidad de medida.") % {"item_code": item_code})
    _validate_active_stock_uom(uom)
    default_uom = _item_default_uom(item_code)
    if not default_uom:
        raise ValueError(_("El item %(item_code)s requiere una UOM base configurada.") % {"item_code": item_code})
    raw_counted_qty = request.form.get(f"counted_qty_{index}")
    counted_qty = _form_decimal(f"counted_qty_{index}", str(current_qty), non_negative=True)
    entered_counted_qty = counted_qty
    current_qty_in_uom = current_qty
    if uom != default_uom:
        try:
            current_qty_in_uom = convert_item_qty(item_code, current_qty, default_uom, uom)
            if raw_counted_qty not in (None, ""):
                counted_qty = convert_item_qty(item_code, counted_qty, uom, default_uom)
        except InventoryServiceError as exc:
            raise ValueError(
                _("No se pudo convertir %(qty)s %(uom)s a %(default_uom)s para el item %(item_code)s.")
                % {"qty": counted_qty, "uom": uom, "default_uom": default_uom, "item_code": item_code}
            ) from exc
    # Columnas Numeric(20, 9): el conteo (crudo o convertido) se ajusta a la
    # escala de la columna antes de derivar diferencias y persistirse.
    counted_qty = quantize_scale(counted_qty, 9)
    batch_id = (request.form.get(f"batch_id_{index}") or "").strip() or None
    serial_no = (request.form.get(f"serial_no_{index}") or "").strip() or None
    target_rate = quantize_scale(_form_decimal(f"target_valuation_rate_{index}", str(current_rate), non_negative=True), 8)
    target_value = quantize_scale(
        _form_decimal(f"target_stock_value_{index}", str(counted_qty * target_rate), non_negative=True), 8
    )
    qty_difference = counted_qty - current_qty
    raw_qty_difference = (
        entered_counted_qty if raw_counted_qty not in (None, "") else current_qty_in_uom
    ) - current_qty_in_uom
    value_difference = target_value - current_value
    base_qty = abs(qty_difference)
    line = StockEntryItem(
        stock_entry_id=entry.id,
        item_code=item_code,
        source_warehouse=warehouse,
        target_warehouse=warehouse,
        qty=abs(quantize_scale(raw_qty_difference, 9)),
        uom=uom,
        qty_in_base_uom=base_qty,
        basic_rate=target_rate,
        amount=abs(value_difference),
        valuation_rate=target_rate,
        current_qty=current_qty,
        counted_qty=counted_qty,
        qty_difference=qty_difference,
        current_valuation_rate=current_rate,
        target_valuation_rate=target_rate,
        current_stock_value=current_value,
        target_stock_value=target_value,
        stock_value_difference=value_difference,
        batch_id=batch_id,
        serial_no=serial_no,
    )
    database.session.add(line)
    database.session.flush()
    return abs(value_difference)


def _save_stock_reconciliation_items(entry: StockEntry) -> Decimal:
    """Guarda lineas de conciliacion con snapshot de cantidad y valuacion."""
    submitted_lines: list[tuple[int, str, str | None]] = []
    dimensions: list[tuple[str | None, str | None, str | None]] = []
    for index in _submitted_item_code_indexes():
        item_code = str(request.form.get(f"item_code_{index}") or "").strip()
        warehouse = request.form.get(f"warehouse_{index}") or entry.to_warehouse or entry.from_warehouse
        if item_code:
            submitted_lines.append((index, item_code, warehouse))
            dimension = (request.form.get(f"batch_id_{index}") or "").strip() or (
                request.form.get(f"serial_no_{index}") or ""
            ).strip()
            dimensions.append((item_code, warehouse, dimension or None))

    validate_stock_reconciliation_line_keys(entry.company, dimensions)

    total_difference = Decimal("0")
    for row_index, item_code, warehouse in submitted_lines:
        total_difference += _save_stock_reconciliation_item(entry, row_index, item_code, warehouse)
    if not submitted_lines:
        raise DocumentFlowError(_("El documento requiere al menos una línea."), 400)
    return total_difference


def _infer_stock_entry_purpose(path: str) -> str | None:
    """Infers purpose from the specific stock entry creation path."""
    if path.endswith("/material-receipt/new"):
        return "material_receipt"
    if path.endswith("/material-issue/new"):
        return "material_issue"
    if path.endswith("/material-transfer/new"):
        return "material_transfer"
    if path.endswith("/reconciliation/new"):
        return "stock_reconciliation"
    if path.endswith("/adjustment-positive/new"):
        return "adjustment_positive"
    if path.endswith("/inventory-issue/new"):
        return "adjustment_negative"
    return None


STOCK_ENTRY_PURPOSE_LABELS: dict[str, Any] = {
    "material_receipt": _l("Recepción de Material"),
    "material_issue": _l("Salida de Material"),
    "material_transfer": _l("Transferencia"),
    "stock_reconciliation": _l("Conciliación de Inventario"),
    "adjustment_positive": _l("Ajuste Positivo"),
    "adjustment_negative": _l("Ajuste Negativo"),
}

_STOCK_ENTRY_NEW_TITLES: dict[str, Any] = {
    "material_receipt": _l("Nueva Recepción de Material"),
    "material_issue": _l("Nueva Salida de Material"),
    "material_transfer": _l("Nueva Transferencia de Material"),
    "stock_reconciliation": _l("Nueva Conciliación de Inventario"),
    "adjustment_positive": _l("Nuevo Ajuste Positivo de Inventario"),
    "adjustment_negative": _l("Nuevo Ajuste Negativo de Inventario"),
}

_STOCK_ENTRY_EDIT_TITLES: dict[str, Any] = {
    "material_receipt": _l("Editar Recepción de Material"),
    "material_issue": _l("Editar Salida de Material"),
    "material_transfer": _l("Editar Transferencia de Material"),
    "stock_reconciliation": _l("Editar Conciliación de Inventario"),
    "adjustment_positive": _l("Editar Ajuste Positivo de Inventario"),
    "adjustment_negative": _l("Editar Ajuste Negativo de Inventario"),
}


def stock_entry_purpose_label(purpose: str | None) -> str:
    """Devuelve etiqueta traducible para el propósito de StockEntry (#1875)."""
    code = str(purpose or "").strip()
    label = STOCK_ENTRY_PURPOSE_LABELS.get(code)
    if label is not None:
        return str(label)
    return code


def _stock_entry_title(purpose: str | None, *, editing: bool = False) -> str:
    """Construye el título traducible del formulario de alta o edición.

    La edición nunca reutiliza el título de alta: cada propósito identifica la
    operación que se está modificando y los códigos persistidos no se traducen.
    """
    if editing:
        label = _STOCK_ENTRY_EDIT_TITLES.get(purpose or "", _l("Editar Entrada de Almacén"))
    else:
        label = _STOCK_ENTRY_NEW_TITLES.get(purpose or "", _l("Nueva Entrada de Almacén"))
    return str(label) + " - " + APPNAME


def _validate_stock_entry_dimensions(
    company: str | None,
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


def _validate_stock_entry_adjustment_account(account_id: str | None, company: str) -> None:
    """Ensure an explicitly selected reconciliation account belongs to its company."""
    if not account_id:
        return
    account = database.session.get(Accounts, account_id)
    if account is None:
        raise ValueError(_("La cuenta contable configurada no existe."))
    if account.entity != company:
        raise ValueError(_("La cuenta contable debe pertenecer a la compañía del documento."))


def _validate_stock_entry_warehouses(entry: StockEntry, *line_warehouses: str | None) -> None:
    """Validate draft warehouses against the entry company and active state.

    Posting repeats this validation, but draft persistence must reject invalid
    cross-company references before they can be stored or displayed.
    """
    warehouse_codes = {
        entry.from_warehouse,
        entry.to_warehouse,
        *line_warehouses,
    }
    for warehouse_code in filter(None, warehouse_codes):
        warehouse = database.session.execute(database.select(Warehouse).filter_by(code=warehouse_code)).scalar_one_or_none()
        if not warehouse or warehouse.company != entry.company:
            raise ValueError(
                _("La bodega %(warehouse)s no pertenece a la compañía %(company)s.")
                % {"warehouse": warehouse_code, "company": entry.company}
            )
        if not warehouse.is_active:
            raise ValueError(_("La bodega %(warehouse)s está inactiva.") % {"warehouse": warehouse_code})


def _validate_stock_entry_posting_date(form_data: Mapping[str, Any]) -> date:
    """Validate and return the posting date before saving a stock entry draft."""
    posting_date_raw = form_data.get("posting_date")
    posting_date = _parse_date(str(posting_date_raw).strip() if posting_date_raw is not None else "")
    if posting_date is None:
        raise ValueError(_("La fecha de contabilización es obligatoria y debe tener formato YYYY-MM-DD."))
    return posting_date


def _validate_stock_entry_purpose(value: Any) -> str:
    """Validate the accounting treatment selected for a stock entry."""
    purpose = str(value or "").strip()
    if purpose not in STOCK_ENTRY_PURPOSES:
        raise ValueError(_("El propósito de la entrada de almacén no es válido."))
    return purpose


def _validate_stock_entry_company(value: Any, action: str) -> str:
    """Validate company presence and the user's inventory ACL."""
    company = str(value or "").strip()
    if not company:
        raise ValueError(_("La compañía es obligatoria."))
    exige_acceso_compania("inventory", company, action)
    return company


def _handle_stock_entry_new_post(form_data: Mapping[str, Any]):
    try:
        posting_date = _validate_stock_entry_posting_date(form_data)
        posted_purpose = _validate_stock_entry_purpose(form_data.get("purpose") or "material_receipt")
        company = _validate_stock_entry_company(form_data.get("company"), "crear")
        _validate_stock_entry_dimensions(
            company,
            form_data.get("cost_center_code") or None,
            form_data.get("unit_code") or None,
            form_data.get("project_code") or None,
        )
        from cacao_accounting.document_flow.currency_resolver import company_functional_currency

        base_currency_value = company_functional_currency(company)
        if not base_currency_value:
            raise ValueError(_("La compañía requiere una moneda funcional configurada."))
        raw_currency = form_data.get("transaction_currency") or form_data.get("currency") or ""
        if not raw_currency and posted_purpose == "stock_reconciliation":
            # #1811: el formulario de conciliación no presenta moneda; se deriva
            # explícitamente de la moneda funcional ya validada de la compañía.
            raw_currency = base_currency_value
        if not raw_currency:
            raise ValueError(_("La entrada de inventario requiere una moneda transaccional explicita."))
        entry = StockEntry(
            purpose=posted_purpose,
            company=company,
            posting_date=posting_date,
            from_warehouse=form_data.get("from_warehouse") or None,
            to_warehouse=form_data.get("to_warehouse") or None,
            adjustment_account_id=form_data.get("adjustment_account_id") or None,
            cost_center_code=form_data.get("cost_center_code") or None,
            unit_code=form_data.get("unit_code") or None,
            project_code=form_data.get("project_code") or None,
            remarks=form_data.get("remarks"),
            transaction_currency=str(raw_currency).strip(),
            base_currency=base_currency_value,
            docstatus=0,
        )
        database.session.add(entry)
        database.session.flush()
        assign_document_identifier(
            document=entry,
            entity_type="stock_entry",
            posting_date_raw=posting_date,
            naming_series_id=form_data.get("naming_series") or None,
        )
        if posted_purpose == "stock_reconciliation":
            entry.total_amount = _save_stock_reconciliation_items(entry)
        else:
            entry.total_amount = _save_stock_entry_items(entry)
        log_create(entry)
        database.session.commit()
        flash(_("Entrada de almacén creada correctamente."), "success")
        return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=entry.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)


_SAFE_SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _source_context(source_type: str | None, source_id: str | None) -> tuple[str | None, str]:
    """Build the source document api context for pre-filling inventory lines."""
    if not source_type or not source_id:
        return None, _LABEL_DOCUMENTO_ORIGEN
    # #1867: source_id is reflected into JS/HTML contexts; reject unsafe shapes.
    if not _SAFE_SOURCE_ID_RE.fullmatch(source_id):
        return None, _LABEL_DOCUMENTO_ORIGEN
    if source_type == "purchase_receipt":
        return f"/api/buying/purchase-receipt/{source_id}/items", "recepción de compra"
    if source_type == "delivery_note":
        return f"/api/sales/delivery-note/{source_id}/items", "remisión de mercadería vendida"
    if source_type == "stock_entry":
        return f"/api/inventory/stock-entry/{source_id}/items", "movimiento de inventario"
    return None, _LABEL_DOCUMENTO_ORIGEN


_SOURCE_MODELS: dict[str, Any] = {
    "purchase_receipt": PurchaseReceipt,
    "delivery_note": DeliveryNote,
    "stock_entry": StockEntry,
}

_SOURCE_READ_MODULES: dict[str, tuple[str, ...]] = {
    "purchase_receipt": ("purchases", "inventory"),
    "delivery_note": ("sales", "inventory"),
    "stock_entry": ("inventory",),
}


def _source_read_allowed(read_modules: tuple[str, ...], company: str) -> bool:
    """Indica si el usuario puede consultar el origen en alguno de sus módulos."""
    for module in read_modules:
        permissions = Permisos(modulo=obtener_id_modulo_por_nombre(module), usuario=current_user.id)
        if permissions.consultar and permissions.tiene_acceso_compania(company):
            return True
    return False


def stock_entry_source_header(source_type: str | None, source_id: str | None) -> dict[str, str] | None:
    """Devuelve la compañía y moneda del origen para hidratar la cabecera bloqueada.

    Solo hidrata cuando el documento existe, declara compañía y moneda
    transaccional, y el usuario puede consultar el documento origen en su
    módulo y compañía. Sin moneda (datos legacy o importados) la cabecera
    queda editable para no bloquear un formulario imposible (#1874). Un origen
    de otra compañía o sin permiso de lectura del origen responde igual que uno
    inexistente para no permitir enumerar IDs (#1874 QA).
    """
    model = _SOURCE_MODELS.get(source_type or "")
    read_modules = _SOURCE_READ_MODULES.get(source_type or "")
    if model is None or not read_modules or not source_id:
        return None
    source = database.session.get(model, source_id)
    company = getattr(source, "company", None)
    if source is None or not company:
        return None
    currency = str(getattr(source, "transaction_currency", "") or "").strip()
    if not currency:
        return None
    # #1874: requiere lectura del origen antes de exponer su existencia/moneda.
    # Sin permiso se responde igual que un origen inexistente para no permitir
    # enumerar IDs por la diferencia entre 403 y 200.
    if not _source_read_allowed(read_modules, str(company)):
        return None
    from cacao_accounting.document_flow.hydration import prepare_source_context

    try:
        context = prepare_source_context(
            "stock_entry",
            [{"source_type": source_type, "source_id": source_id}],
            company=str(company),
            allow_draft=True,
        )
    except ValueError:
        return {"company": str(company), "currency": currency}
    return {
        "company": str(context.get("company") or company),
        "currency": str(context.get("transaction_currency") or currency),
    }


def _handle_stock_entry_edit_post(registro: StockEntry):
    """Procesa el POST para editar entrada de inventario."""
    try:
        before_state = _capture_stock_entry_state(registro)
        _update_stock_entry_from_form(registro)
        _delete_and_resave_stock_entry_items(registro)
        after_state = _capture_stock_entry_state(registro)
        log_update(registro, before=before_state, after=after_state)
        database.session.commit()
        flash(_("Movimiento de inventario actualizado correctamente."), "success")
        return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=registro.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return None


def _submitted_stock_entry_lines() -> list[dict[str, str]]:
    """Return posted line values so a rejected edit can be corrected in place."""
    indexes = _submitted_item_code_indexes()
    fields = (
        ("item_code", "item_code"),
        ("item_name", "item_name"),
        ("qty", "qty"),
        ("uom", "uom"),
        ("rate", "rate"),
        ("amount", "amount"),
        ("batch_id", "batch_id"),
        ("batch_no", "batch_no"),
        ("serial_no", "serial_no"),
        ("source_warehouse", "source_warehouse"),
        ("target_warehouse", "target_warehouse"),
        ("source_type", "source_type"),
        ("source_id", "source_id"),
        ("source_item_id", "source_item_id"),
        ("account", "account"),
        ("cost_center", "cost_center"),
        ("unit", "unit"),
        ("project", "project"),
        ("remarks", "remarks"),
    )
    return [{name: request.form.get(f"{field}_{index}", "") for name, field in fields} for index in indexes]


def _submitted_stock_reconciliation_lines() -> list[dict[str, str]]:
    """Return posted reconciliation values after an edit validation failure."""
    indexes = _submitted_item_code_indexes()
    fields = (
        "item_code",
        "uom",
        "warehouse",
        "current_qty",
        "counted_qty",
        "current_valuation_rate",
        "target_valuation_rate",
        "current_stock_value",
        "target_stock_value",
    )
    return [{field: request.form.get(f"{field}_{index}", "") for field in fields} for index in indexes]


def _stock_entry_snapshot_value(value: Any) -> Any:
    """Serializa valores de cabecera para comparar snapshots de auditoría."""
    if isinstance(value, (date, Decimal)):
        return str(value)
    return value


def _capture_stock_entry_state(registro: StockEntry) -> dict:
    """Captura el estado completo de la cabecera antes/después de la edición."""
    state = {
        "purpose": registro.purpose,
        "company": registro.company,
        "posting_date": _stock_entry_snapshot_value(registro.posting_date or ""),
        "from_warehouse": registro.from_warehouse,
        "to_warehouse": registro.to_warehouse,
        "adjustment_account_id": registro.adjustment_account_id,
        "cost_center_code": registro.cost_center_code,
        "unit_code": registro.unit_code,
        "project_code": registro.project_code,
        "transaction_currency": registro.transaction_currency,
        "base_currency": registro.base_currency,
        "exchange_rate": _stock_entry_snapshot_value(registro.exchange_rate),
        "total_amount": _stock_entry_snapshot_value(registro.total_amount),
        "remarks": registro.remarks or "",
    }

    from cacao_accounting.audit_trail_service import capture_lines_snapshot

    state["items"] = capture_lines_snapshot(registro, StockEntryItem, "stock_entry_id")

    return state


def _update_stock_entry_from_form(registro: StockEntry) -> None:
    """Actualiza campos del registro desde el formulario."""
    purpose = _validate_stock_entry_purpose(request.form.get("purpose") or registro.purpose)
    company = _validate_stock_entry_company(request.form.get("company"), "editar")
    if purpose != registro.purpose:
        raise ValueError(_("No se puede cambiar el propósito de una entrada de almacén existente."))
    if company != registro.company:
        raise ValueError(_("No se puede cambiar la compañía de una entrada de almacén existente."))
    if purpose == "stock_reconciliation":
        adjustment_account_id = request.form.get("adjustment_account_id", registro.adjustment_account_id) or None
        cost_center_code = request.form.get("cost_center_code", registro.cost_center_code) or None
        unit_code = request.form.get("unit_code", registro.unit_code) or None
        project_code = request.form.get("project_code", registro.project_code) or None
    else:
        adjustment_account_id = registro.adjustment_account_id
        cost_center_code = registro.cost_center_code
        unit_code = registro.unit_code
        project_code = registro.project_code
    if purpose == "stock_reconciliation":
        _validate_stock_entry_adjustment_account(adjustment_account_id, company)
    _validate_stock_entry_dimensions(company, cost_center_code, unit_code, project_code)
    registro.purpose = purpose
    registro.company = company
    registro.posting_date = _validate_stock_entry_posting_date(request.form)
    registro.from_warehouse = request.form.get("from_warehouse", registro.from_warehouse) or None
    registro.to_warehouse = request.form.get("to_warehouse", registro.to_warehouse) or None
    registro.adjustment_account_id = adjustment_account_id
    registro.cost_center_code = cost_center_code
    registro.unit_code = unit_code
    registro.project_code = project_code
    registro.remarks = request.form.get("remarks", registro.remarks)
    raw_currency = request.form.get("transaction_currency") or request.form.get("currency") or ""
    if not raw_currency and not registro.transaction_currency:
        raise ValueError(_("La entrada de inventario requiere una moneda transaccional explicita."))
    if raw_currency:
        registro.transaction_currency = str(raw_currency).strip()
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency

    base_currency_value = company_functional_currency(company)
    if not base_currency_value:
        raise ValueError(_("La compañía requiere una moneda funcional configurada."))
    registro.base_currency = base_currency_value


def _normalized_line_number(value: Any) -> str:
    """Normaliza un decimal de línea para comparar sin depender de la escala."""
    return format(Decimal(str(value if value is not None else 0)).normalize(), "f")


def _persisted_stock_entry_line_signatures(entry: StockEntry) -> list[tuple]:
    """Firma de las líneas persistidas usada para detectar cambios reales."""
    lines = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=entry.id)).scalars().all()
    if entry.purpose == "stock_reconciliation":
        return sorted(
            (
                line.item_code,
                line.uom or "",
                line.source_warehouse or "",
                _normalized_line_number(line.counted_qty),
                _normalized_line_number(line.target_valuation_rate),
            )
            for line in lines
        )
    return sorted(
        (
            line.item_code,
            _normalized_line_number(line.qty),
            line.uom or "",
            _normalized_line_number(line.basic_rate),
            _normalized_line_number(line.amount),
            line.batch_id or "",
            line.serial_no or "",
            line.source_warehouse or "",
            line.target_warehouse or "",
            _normalized_line_number(line.qty_in_base_uom if line.qty_in_base_uom is not None else line.qty),
        )
        for line in lines
    )


def _submitted_reconciliation_signatures(entry: StockEntry) -> list[tuple]:
    """Firma de las líneas de conciliación enviadas por el formulario."""
    signatures = []
    for row in _submitted_stock_reconciliation_lines():
        if not row["item_code"].strip():
            continue
        uom = row["uom"] or _item_default_uom(row["item_code"]) or ""
        warehouse = row["warehouse"] or entry.to_warehouse or entry.from_warehouse or ""
        signatures.append(
            (
                row["item_code"],
                uom,
                warehouse,
                _normalized_line_number(row["counted_qty"] or 0),
                _normalized_line_number(row["target_valuation_rate"] or 0),
            )
        )
    return sorted(signatures)


def _converted_line_base_qty(item_code: str, qty: Decimal, uom: str, default_uom: str | None) -> Decimal | None:
    """Convierte la cantidad a la UOM base o devuelve ``None`` si no es comparable."""
    if not uom or not default_uom or uom == default_uom:
        return qty
    from cacao_accounting.inventario.service import InventoryServiceError, convert_item_qty

    try:
        return convert_item_qty(item_code, qty, uom, default_uom)
    except InventoryServiceError:
        return None


def _submitted_material_line_signature(entry: StockEntry, index: int, row: dict[str, str]) -> tuple | None:
    """Firma de una línea material enviada o ``None`` si no puede compararse."""
    item_code = row["item_code"]
    qty = coerce_decimal(row["qty"] or "1", f"qty_{index}")
    rate = coerce_decimal(row["rate"] or "0", f"rate_{index}")
    amount = qty * rate
    if qty == 0 and entry.purpose in {"adjustment_positive", "adjustment_negative"}:
        amount = coerce_decimal(row["amount"] or "0", f"amount_{index}")
    default_uom = _item_default_uom(item_code)
    uom = row["uom"] or default_uom or ""
    qty_in_base_uom = _converted_line_base_qty(item_code, qty, uom, default_uom)
    if qty_in_base_uom is None:
        return None
    return (
        item_code,
        _normalized_line_number(qty),
        uom,
        _normalized_line_number(rate),
        _normalized_line_number(amount),
        row["batch_id"] or "",
        row["serial_no"] or "",
        row["source_warehouse"] or entry.from_warehouse or "",
        row["target_warehouse"] or entry.to_warehouse or "",
        _normalized_line_number(qty_in_base_uom),
    )


def _persisted_stock_entry_origin_signature(entry: StockEntry) -> list[tuple[str, ...]]:
    """Origen documental persistido por línea, incluido el vínculo nulo (#1865)."""
    rows = database.session.execute(
        database.select(
            StockEntryItem.item_code,
            DocumentRelation.source_type,
            DocumentRelation.source_id,
            DocumentRelation.source_item_id,
        )
        .outerjoin(
            DocumentRelation,
            database.and_(
                DocumentRelation.target_type == "stock_entry",
                DocumentRelation.target_id == entry.id,
                DocumentRelation.target_item_id == StockEntryItem.id,
            ),
        )
        .where(StockEntryItem.stock_entry_id == entry.id)
        .distinct()
    ).all()
    return sorted(tuple(str(value or "") for value in row) for row in rows)


def _submitted_stock_entry_origin_signature() -> list[tuple[str, ...]]:
    """Origen documental enviado por el formulario de líneas (#1865)."""
    return sorted(
        (
            row["item_code"].strip(),
            row["source_type"].strip(),
            row["source_id"].strip(),
            row["source_item_id"].strip(),
        )
        for row in _submitted_stock_entry_lines()
        if row["item_code"].strip()
    )


def _submitted_stock_entry_line_signatures(entry: StockEntry) -> list[tuple] | None:
    """Firma de las líneas enviadas; ``None`` si no puede compararse con seguridad."""
    if entry.purpose == "stock_reconciliation":
        return _submitted_reconciliation_signatures(entry)
    signatures = []
    for index, row in enumerate(_submitted_stock_entry_lines()):
        if not row["item_code"].strip():
            continue
        signature = _submitted_material_line_signature(entry, index, row)
        if signature is None:
            return None
        signatures.append(signature)
    return sorted(signatures)


def _delete_and_resave_stock_entry_items(registro: StockEntry) -> None:
    """Replace draft lines only when doing so cannot erase document-flow evidence."""
    relation_exists = database.session.execute(
        database.select(DocumentRelation.id)
        .where(DocumentRelation.target_type == "stock_entry", DocumentRelation.target_id == registro.id)
        .limit(1)
    ).first()
    if relation_exists:
        # #1865: una edición de solo cabecera es válida si conserva exactamente
        # las líneas y cantidades vinculadas. Solo se rechaza un cambio real.
        origin_changed = registro.purpose != "stock_reconciliation" and (
            _submitted_stock_entry_origin_signature() != _persisted_stock_entry_origin_signature(registro)
        )
        if origin_changed or _submitted_stock_entry_line_signatures(registro) != _persisted_stock_entry_line_signatures(
            registro
        ):
            raise ValueError(_("Los vínculos documentales son inmutables; registre una relación nueva."))
        return

    for item in database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=registro.id)).scalars():
        database.session.delete(item)
    if registro.purpose == "stock_reconciliation":
        registro.total_amount = _save_stock_reconciliation_items(registro)
    else:
        registro.total_amount = _save_stock_entry_items(registro)


def _stock_entry_line_origins(entry: StockEntry) -> dict[str, dict[str, str]]:
    """Origen documental persistido por línea para hidratar el editor (#1865).

    La firma de origen compara cada línea con su ``DocumentRelation``; el
    formulario debe publicar los mismos valores que la firma persistida o una
    edición de solo cabecera se rechazaría como si el origen se hubiera
    eliminado. Cuando una línea acumula varios vínculos se conserva el activo y,
    en su defecto, el más antiguo, de forma determinista.
    """
    rows = database.session.execute(
        database.select(
            DocumentRelation.target_item_id,
            DocumentRelation.source_type,
            DocumentRelation.source_id,
            DocumentRelation.source_item_id,
            DocumentRelation.status,
            DocumentRelation.id,
        ).where(DocumentRelation.target_type == "stock_entry", DocumentRelation.target_id == entry.id)
    ).all()
    origins: dict[str, dict[str, str]] = {}
    for target_item_id, source_type, source_id, source_item_id, _status, _relation_id in sorted(
        rows, key=lambda row: (row.status != "active", row.id)
    ):
        if not target_item_id or target_item_id in origins:
            continue
        origins[target_item_id] = {
            "source_type": str(source_type or ""),
            "source_id": str(source_id or ""),
            "source_item_id": str(source_item_id or ""),
        }
    return origins


def _stock_entry_item_names(codes: set[str]) -> dict[str, str]:
    """Devuelve el nombre del artículo para cada código solicitado."""
    if not codes:
        return {}
    return dict(database.session.execute(database.select(Item.code, Item.name).where(Item.code.in_(codes))).all())


def attach_stock_entry_item_names(lineas: list[StockEntryItem]) -> list[StockEntryItem]:
    """Adjunta el nombre del artículo a líneas usadas en vistas de lectura.

    ``StockEntryItem`` no denormaliza ``item_name`` y las plantillas de detalle
    lo leen; sin este atributo la descripción se renderiza vacía (#1810).
    """
    item_names = _stock_entry_item_names({line.item_code for line in lineas if line.item_code})
    for line in lineas:
        setattr(line, "item_name", item_names.get(line.item_code or "", ""))
    return lineas


def _stock_entry_line_form_data(
    item: StockEntryItem,
    item_names: dict[str, str],
    origins: dict[str, dict[str, str]],
) -> dict[str, str]:
    """Serializa una línea persistida, incluido su origen documental (#1865)."""
    origin = origins.get(item.id, {})
    lote = database.session.get(Batch, item.batch_id) if item.batch_id else None
    return {
        "item_code": item.item_code,
        "item_name": item_names.get(item.item_code or "", ""),
        "qty": str(item.qty),
        "uom": item.uom or "",
        "rate": str(item.basic_rate or 0),
        "amount": str(item.amount or 0),
        "batch_id": item.batch_id or "",
        "batch_no": lote.batch_no if lote else "",
        "serial_no": item.serial_no or "",
        "source_warehouse": item.source_warehouse or "",
        "target_warehouse": item.target_warehouse or "",
        "source_type": origin.get("source_type", ""),
        "source_id": origin.get("source_id", ""),
        "source_item_id": origin.get("source_item_id", ""),
    }


def _render_stock_entry_edit_form(
    registro: StockEntry,
    items_disponibles: list,
    uoms_disponibles: list,
    formulario=None,
):
    """Renderiza el formulario de edición de entrada de inventario."""
    from cacao_accounting.inventario.forms import FormularioEntradaAlmacen

    formulario = formulario or FormularioEntradaAlmacen(obj=registro)

    lineas = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=registro.id)).scalars().all()
    item_names = _stock_entry_item_names({item.item_code for item in lineas if item.item_code})
    origins = {} if request.method == "POST" else _stock_entry_line_origins(registro)
    initial_lines = (
        _submitted_stock_entry_lines()
        if request.method == "POST"
        else [_stock_entry_line_form_data(item, item_names, origins) for item in lineas]
    )
    bodegas_disponibles = [
        {"code": warehouse.code, "name": warehouse.name}
        for (warehouse,) in database.session.execute(
            database.select(Warehouse).filter_by(company=registro.company, is_active=True)
        ).all()
    ]
    transaction_config = {
        "formKey": _INVENTORY_STOCK_ENTRY,
        "viewKey": "draft",
        "enableBatchSerial": True,
        "allowManualAmount": registro.purpose in {"adjustment_positive", "adjustment_negative"},
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "warehouses": bodegas_disponibles,
        "showLineWarehouses": True,
        "columns": [
            {"field": "source_warehouse", "label": _("Bodega origen"), "visible": True, "width": 2},
            {"field": "target_warehouse", "label": _("Bodega destino"), "visible": True, "width": 2},
            {"field": "batch_id", "label": _("Lote"), "visible": True, "width": 2},
            {"field": "serial_no", "label": _("Serial"), "visible": True, "width": 2},
        ],
        "availableSourceTypes": [
            {"value": "purchase_receipt", "label": _("Recepción de Compra")},
            {"value": "delivery_note", "label": _("Remisión de Mercadería Vendida")},
        ],
        "initialHeader": {
            "company": request.form.get("company", registro.company or ""),
            "naming_series": request.form.get("naming_series", registro.naming_series_id or ""),
            "currency": request.form.get("currency", registro.transaction_currency or ""),
            "posting_date": request.form.get("posting_date", str(registro.posting_date or "")),
            "from_warehouse": request.form.get("from_warehouse", registro.from_warehouse or ""),
            "to_warehouse": request.form.get("to_warehouse", registro.to_warehouse or ""),
            "remarks": request.form.get("remarks", registro.remarks or ""),
        },
        "initialLines": initial_lines,
    }
    titulo = _stock_entry_title(registro.purpose, editing=True)
    return render_template(
        "inventario/entrada_nuevo.html",
        form=formulario,
        titulo=titulo,
        edit=True,
        registro=registro,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        source_api_url=None,
        source_label=_LABEL_DOCUMENTO_ORIGEN,
        transaction_config=transaction_config,
    )


def _stock_reconciliation_account_label(account_id: str | None, company: str) -> str:
    """Etiqueta visible de la cuenta de diferencia dentro de la compañía."""
    if not account_id:
        return ""
    account = database.session.get(Accounts, account_id)
    if account is None or account.entity != company:
        return ""
    return account_label(account)


def _stock_reconciliation_series_label(series_id: str | None, company: str) -> str:
    """Etiqueta visible de la serie de numeración dentro de la compañía."""
    if not series_id:
        return ""
    series = database.session.get(NamingSeries, series_id)
    if series is None or series.company not in (None, company):
        return ""
    return f"{series.name} ({series.prefix_template})"


def _render_stock_reconciliation_edit_form(
    registro: StockEntry,
    items_disponibles: list,
    uoms_disponibles: list,
    formulario=None,
):
    """Renderiza el formulario específico para editar una conciliación."""
    from cacao_accounting.inventario.forms import FormularioEntradaAlmacen

    formulario = formulario or FormularioEntradaAlmacen(obj=registro)
    lineas = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=registro.id)).scalars()
    submitted = request.method == "POST"
    header: dict[str, str] = {
        "company": request.form.get("company", registro.company or ""),
        "posting_date": request.form.get("posting_date", str(registro.posting_date or "")),
        "naming_series": request.form.get("naming_series", registro.naming_series_id or ""),
        "from_warehouse": request.form.get("from_warehouse", registro.from_warehouse or ""),
        "to_warehouse": request.form.get("to_warehouse", registro.to_warehouse or ""),
        "adjustment_account_id": request.form.get("adjustment_account_id", registro.adjustment_account_id or ""),
        "cost_center_code": request.form.get("cost_center_code", registro.cost_center_code or ""),
        "unit_code": request.form.get("unit_code", registro.unit_code or ""),
        "project_code": request.form.get("project_code", registro.project_code or ""),
        "remarks": request.form.get("remarks", registro.remarks or ""),
    }
    # #2380: la edición mostraba el ID interno como etiqueta. El ID sigue
    # siendo el valor enviado; la etiqueta visible se resuelve con alcance de
    # compañía y solo para presentación.
    header["adjustment_account_label"] = _stock_reconciliation_account_label(
        header["adjustment_account_id"], header["company"]
    )
    header["naming_series_label"] = _stock_reconciliation_series_label(header["naming_series"], header["company"])
    reconciliation_config = {
        "header": header,
        "lines": (
            _submitted_stock_reconciliation_lines()
            if submitted
            else [
                {
                    "item_code": line.item_code,
                    "warehouse": line.target_warehouse or line.source_warehouse or "",
                    "uom": line.uom or "",
                    "current_qty": str(line.current_qty or 0),
                    "counted_qty": str(line.counted_qty or 0),
                    "current_valuation_rate": str(line.current_valuation_rate or 0),
                    "target_valuation_rate": str(line.target_valuation_rate or 0),
                    "current_stock_value": str(line.current_stock_value or 0),
                    "target_stock_value": str(line.target_stock_value or 0),
                }
                for line in lineas
            ]
        ),
    }
    return render_template(
        "inventario/stock_reconciliation_nuevo.html",
        form=formulario,
        titulo=_("Editar Conciliación de Inventario") + " - " + APPNAME,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        reconciliation_config=reconciliation_config,
        edit=True,
        registro=registro,
    )
