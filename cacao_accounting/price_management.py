# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de exportación, previsualización e importación de precios."""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
import json
import os
import secrets
import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from sqlalchemy.exc import IntegrityError

from cacao_accounting.database import Item, ItemPrice, PriceList, UOM, database
from cacao_accounting.database.decimal import storage_text
from cacao_accounting.i18n import _
from cacao_accounting.numbers import MAX_CURRENCY_DECIMALS, coerce_decimal, format_decimal_plain

PRICE_IMPORT_HEADERS = (
    "Compañía",
    "Lista de precios",
    "Artículo",
    "UOM",
    "Precio",
    "Cantidad mínima",
    "Válido desde",
    "Válido hasta",
)
PRICE_IMPORT_EXTENSIONS = {"csv", "xlsx", "xls", "ods"}
MAX_IMPORT_BYTES = 5 * 1024 * 1024
PREVIEW_TTL = timedelta(minutes=30)
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%Y/%m/%d",
)
_FORMULA_PREFIXES = ("=", "+", "-", "@")
_FORMULA_LEADING_SPACE = "\x00\t\n\r\v\f \u00a0\ufeff"


class PriceImportError(ValueError):
    """Error de negocio durante la importación de precios."""


def lock_price_list(price_list_id: str) -> None:
    """Serializa validación y escritura de tarifas de una lista."""
    if database.session.get_bind().dialect.name == "sqlite":
        connection = database.session.connection()
        raw_connection = getattr(connection.connection, "driver_connection", None)
        if raw_connection is not None and not raw_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    database.session.execute(database.select(PriceList.id).filter_by(id=price_list_id).with_for_update()).scalar_one_or_none()


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _parse_date_value(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = _normalize_text(value)
    if not raw:
        return None
    for pattern in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, pattern).date()
        except ValueError:
            continue
    raise PriceImportError(_("Fecha '%(value)s' no válida.") % {"value": raw})


def _parse_decimal_value(
    value: Any, label: str, *, non_negative: bool = False, max_digits: int | None = None
) -> Decimal | None:
    raw = _normalize_text(value)
    if not raw:
        return None
    try:
        number = Decimal(raw)
    except (InvalidOperation, ValueError) as exc:
        raise PriceImportError(_("El campo %(field)s debe ser un número válido.") % {"field": label}) from exc
    if not number.is_finite():
        raise PriceImportError(_("El campo %(field)s debe ser un número finito.") % {"field": label})
    try:
        coerce_decimal(number, label, non_negative=non_negative, max_fractional_digits=max_digits)
    except ValueError as exc:
        raise PriceImportError(str(exc)) from exc
    return number


def export_price_rows(price_lists: Sequence[PriceList], search: str | None = None) -> list[dict[str, str]]:
    """Construye filas exportables de precios para las listas indicadas."""
    list_ids = [price_list.id for price_list in price_lists]
    if not list_ids:
        return []
    lists_by_id = {price_list.id: price_list for price_list in price_lists}
    rows: list[dict[str, str]] = []
    prices = (
        database.session.execute(
            database.select(ItemPrice)
            .where(ItemPrice.price_list_id.in_(list_ids))
            .order_by(ItemPrice.item_code, ItemPrice.price_list_id, ItemPrice.min_qty, ItemPrice.valid_from)
        )
        .scalars()
        .all()
    )
    search_term = (search or "").strip().casefold()
    for price in prices:
        price_list = lists_by_id.get(price.price_list_id)
        if price_list is None:
            continue
        row = {
            "Compañía": price_list.company or "",
            "Lista de precios": price_list.name or "",
            "Artículo": price.item_code or "",
            "UOM": price.uom or "",
            "Precio": format_decimal_plain(Decimal(str(price.price))) if price.price is not None else "",
            "Cantidad mínima": (format_decimal_plain(Decimal(str(price.min_qty))) if price.min_qty is not None else ""),
            "Válido desde": price.valid_from.isoformat() if price.valid_from else "",
            "Válido hasta": price.valid_upto.isoformat() if price.valid_upto else "",
        }
        searchable_values = (row["Artículo"], row["UOM"], row["Lista de precios"])
        if search_term and not any(search_term in value.casefold() for value in searchable_values):
            continue
        rows.append(row)
    return rows


def build_price_export(rows: Sequence[Mapping[str, str]], export_format: str = "xlsx") -> tuple[bytes, str, str]:
    """Genera el archivo de plantilla de precios en XLSX o CSV."""
    if export_format == "csv":
        buffer = io.BytesIO()
        writer = csv.DictWriter(codecs.getwriter("utf-8")(buffer), fieldnames=list(PRICE_IMPORT_HEADERS))
        writer.writeheader()
        for row in rows:
            writer.writerow({header: _protect_csv_value(row.get(header, "")) for header in PRICE_IMPORT_HEADERS})
        return buffer.getvalue(), "text/csv", "precios.csv"
    if export_format != "xlsx":
        raise PriceImportError(_("Formato de archivo no soportado. Use CSV o XLSX."))
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Precios")
    sheet.freeze_panes = "A2"
    sheet.append(list(PRICE_IMPORT_HEADERS))
    for row in rows:
        cells = [WriteOnlyCell(sheet, value=row.get(header, "")) for header in PRICE_IMPORT_HEADERS]
        for cell in cells:
            if not isinstance(cell.value, str):
                continue
            leading_text = cell.value.lstrip(_FORMULA_LEADING_SPACE)
            if leading_text.startswith(_FORMULA_PREFIXES):
                cell.data_type = "s"
        sheet.append(cells)
    instructions = workbook.create_sheet("Instrucciones")
    instructions.append([_("Conserve Compañía, Lista, Artículo, UOM, Mínimo y vigencia para actualizar un precio existente.")])
    instructions.append([_("Cambie solo Precio para actualizar; una fila con criterios nuevos crea otra tarifa.")])
    instructions.append([_("Las tarifas existentes que no aparezcan en el archivo no se modifican.")])
    content = io.BytesIO()
    workbook.save(content)
    return content.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "precios.xlsx"


def _protect_csv_value(value: Any) -> Any:
    """Escape formula-like and apostrophe-prefixed CSV text reversibly."""
    if not isinstance(value, str):
        return value
    if value.startswith("'") or value.lstrip(_FORMULA_LEADING_SPACE).startswith(_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _restore_csv_value(value: Any) -> Any:
    """Restore this module's CSV text escape before validating imported rows."""
    if not isinstance(value, str) or not value.startswith("'"):
        return value
    unprefixed = value[1:]
    if unprefixed.startswith("'") or unprefixed.lstrip(_FORMULA_LEADING_SPACE).startswith(_FORMULA_PREFIXES):
        return unprefixed
    return value


def _parse_price_rows(filename: str, file_content: bytes) -> list[dict[str, Any]]:
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension not in PRICE_IMPORT_EXTENSIONS:
        raise PriceImportError(_("Formato de archivo no soportado. Use CSV, XLSX, XLS u ODS."))
    if len(file_content) > MAX_IMPORT_BYTES:
        raise PriceImportError(_("El archivo excede el tamaño máximo permitido."))
    from cacao_accounting.contabilidad.exchange_rate_import_service import ExchangeRateImportError, ExchangeRateImportService

    try:
        rows = ExchangeRateImportService().parse_file(filename, file_content)
    except ExchangeRateImportError as exc:
        raise PriceImportError(str(exc)) from exc
    if extension == "csv":
        rows = [{key: _restore_csv_value(value) for key, value in row.items()} for row in rows]
    if not rows:
        raise PriceImportError(_("El archivo está vacío o no contiene datos."))
    headers = {str(key).strip() for key in rows[0]}
    missing = [header for header in PRICE_IMPORT_HEADERS if header not in headers]
    if missing:
        raise PriceImportError(_("Columnas faltantes: %(columns)s.") % {"columns": ", ".join(missing)})
    return rows


def _price_lists_for_import(price_list_name: str, company: str) -> list[PriceList]:
    return (
        database.session.execute(database.select(PriceList).filter_by(name=price_list_name, company=company)).scalars().all()
    )


def _find_existing_price(
    price_list_id: str,
    item_code: str,
    uom: str | None,
    min_qty: Decimal | None,
    valid_from: date | None,
    valid_upto: date | None,
    *,
    for_update: bool = False,
) -> list[ItemPrice]:
    query = database.select(ItemPrice).filter_by(
        price_list_id=price_list_id,
        item_code=item_code,
        valid_from=valid_from,
        valid_upto=valid_upto,
    )
    if uom is None:
        query = query.where(ItemPrice.uom.is_(None))
    else:
        query = query.filter_by(uom=uom)
    if min_qty is None:
        query = query.where(ItemPrice.min_qty.is_(None))
    else:
        query = query.filter_by(min_qty=min_qty)
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(database.session.execute(query).scalars().all())


def _criteria_key(
    list_id: str,
    item_code: str,
    uom: str | None,
    min_qty: Decimal | None,
    valid_from: date | None,
    valid_upto: date | None,
) -> str:
    return json.dumps(
        [
            list_id,
            item_code,
            uom or "",
            str(min_qty) if min_qty is not None else "",
            str(valid_from or ""),
            str(valid_upto or ""),
        ],
        ensure_ascii=False,
    )


def _row_error(row_number: int, message: str, raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {
        "row_number": row_number,
        "action": "error",
        "message": message,
        "company": _normalize_text((raw or {}).get("Compañía")),
        "price_list_name": _normalize_text((raw or {}).get("Lista de precios")),
        "price_list_currency": None,
        "item_code": _normalize_text((raw or {}).get("Artículo")),
        "uom": _normalize_text((raw or {}).get("UOM")),
        "price": _normalize_text((raw or {}).get("Precio")),
        "min_qty": _normalize_text((raw or {}).get("Cantidad mínima")),
        "valid_from": _normalize_text((raw or {}).get("Válido desde")),
        "valid_upto": _normalize_text((raw or {}).get("Válido hasta")),
        "current_price": None,
        "price_list_id": None,
        "existing_id": None,
        "parsed": None,
    }


def _resolve_import_list(row: Mapping[str, Any], editable_list_ids: set[str]) -> PriceList | None:
    lists = _price_lists_for_import(_normalize_text(row.get("Lista de precios")), _normalize_text(row.get("Compañía")))
    if not lists:
        raise PriceImportError(_("La lista de precios no existe en la compañía indicada."))
    if len(lists) > 1:
        raise PriceImportError(_("La lista de precios es ambigua; indique una lista única por compañía y nombre."))
    price_list = lists[0]
    if price_list.id not in editable_list_ids:
        raise PriceImportError(_("La lista de precios no está disponible para su edición."))
    if not price_list.is_active:
        raise PriceImportError(_("La lista de precios está inactiva."))
    return price_list


def _validate_import_row(row: Mapping[str, Any]) -> dict[str, Any]:
    item_code = _normalize_text(row.get("Artículo"))
    if not item_code:
        raise PriceImportError(_("El artículo es obligatorio."))
    item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if item is None:
        raise PriceImportError(_("El artículo seleccionado no existe."))
    if not item.is_active:
        raise PriceImportError(_("El artículo seleccionado no está activo."))
    uom = _normalize_text(row.get("UOM")) or None
    if uom:
        unidad = database.session.execute(database.select(UOM).filter_by(code=uom)).scalar_one_or_none()
        if unidad is None:
            raise PriceImportError(_("La unidad de medida seleccionada no existe."))
        if not unidad.is_active:
            raise PriceImportError(_("La unidad de medida seleccionada no está activa."))
    price = _parse_decimal_value(row.get("Precio"), "Precio", non_negative=True, max_digits=MAX_CURRENCY_DECIMALS)
    if price is None:
        raise PriceImportError(_("El precio es obligatorio."))
    min_qty = _parse_decimal_value(row.get("Cantidad mínima"), "Cantidad mínima", non_negative=True, max_digits=9)
    valid_from = _parse_date_value(row.get("Válido desde"))
    valid_upto = _parse_date_value(row.get("Válido hasta"))
    if valid_from and valid_upto and valid_from > valid_upto:
        raise PriceImportError(_("La fecha inicial de vigencia no puede ser posterior a la fecha final."))
    try:
        storage_text(price, 24, 8)
    except ValueError as exc:
        raise PriceImportError(_("El precio no conserva la precisión de ocho decimales al almacenarse.")) from exc
    return {
        "item_code": item_code,
        "uom": uom,
        "price": price,
        "min_qty": min_qty,
        "valid_from": valid_from,
        "valid_upto": valid_upto,
    }


def _preview_import_row(
    row_number: int,
    raw: Mapping[str, Any],
    editable_list_ids: set[str],
    seen_keys: set[str],
) -> dict[str, Any]:
    try:
        price_list = _resolve_import_list(raw, editable_list_ids)
        parsed = _validate_import_row(raw)
        key = _criteria_key(
            price_list.id,
            parsed["item_code"],
            parsed["uom"],
            parsed["min_qty"],
            parsed["valid_from"],
            parsed["valid_upto"],
        )
        if key in seen_keys:
            raise PriceImportError(_("La fila repite los mismos criterios de otra fila del archivo."))
        seen_keys.add(key)
        existing = _find_existing_price(
            price_list.id,
            parsed["item_code"],
            parsed["uom"],
            parsed["min_qty"],
            parsed["valid_from"],
            parsed["valid_upto"],
        )
        if len(existing) > 1:
            raise PriceImportError(_("Existen varias tarifas con los mismos criterios; revise la lista antes de importar."))
        current_price = Decimal(str(existing[0].price)) if existing else None
        action = "create"
        if existing:
            action = "unchanged" if current_price == parsed["price"] else "update"
        return {
            "row_number": row_number,
            "action": action,
            "message": "",
            "company": _normalize_text(raw.get("Compañía")),
            "price_list_name": price_list.name,
            "price_list_currency": price_list.currency or "",
            "item_code": parsed["item_code"],
            "uom": parsed["uom"] or "",
            "price": format_decimal_plain(parsed["price"]),
            "min_qty": format_decimal_plain(parsed["min_qty"]) if parsed["min_qty"] is not None else "",
            "valid_from": parsed["valid_from"].isoformat() if parsed["valid_from"] else "",
            "valid_upto": parsed["valid_upto"].isoformat() if parsed["valid_upto"] else "",
            "current_price": format_decimal_plain(current_price) if current_price is not None else None,
            "price_list_id": price_list.id,
            "existing_id": existing[0].id if existing else None,
            "parsed": {
                "item_code": parsed["item_code"],
                "uom": parsed["uom"],
                "price": format_decimal_plain(parsed["price"]),
                "min_qty": format_decimal_plain(parsed["min_qty"]) if parsed["min_qty"] is not None else "",
                "valid_from": parsed["valid_from"].isoformat() if parsed["valid_from"] else "",
                "valid_upto": parsed["valid_upto"].isoformat() if parsed["valid_upto"] else "",
            },
        }
    except PriceImportError as exc:
        return _row_error(row_number, str(exc), raw)


def preview_price_import(filename: str, file_content: bytes, editable_list_ids: set[str]) -> dict[str, Any]:
    """Valida y clasifica un archivo de precios sin modificar la base."""
    raw_rows = _parse_price_rows(filename, file_content)
    seen_keys: set[str] = set()
    rows = [_preview_import_row(index, raw, editable_list_ids, seen_keys) for index, raw in enumerate(raw_rows, start=2)]
    summary = {
        "create": sum(1 for row in rows if row["action"] == "create"),
        "update": sum(1 for row in rows if row["action"] == "update"),
        "unchanged": sum(1 for row in rows if row["action"] == "unchanged"),
        "error": sum(1 for row in rows if row["action"] == "error"),
        "total": len(rows),
    }
    payload = [
        {
            key: row[key]
            for key in (
                "row_number",
                "action",
                "price_list_id",
                "price_list_currency",
                "existing_id",
                "item_code",
                "uom",
                "price",
                "current_price",
                "min_qty",
                "valid_from",
                "valid_upto",
                "message",
            )
        }
        for row in rows
    ]
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    return {"rows": rows, "summary": summary, "fingerprint": fingerprint}


def _apply_preview_row(row: Mapping[str, Any]) -> str:
    action = row.get("action")
    if action in {"unchanged", "error"}:
        return str(action)
    parsed = row.get("parsed") or {}
    price_list_id = str(row.get("price_list_id") or "")
    price = Decimal(str(parsed.get("price") or "0"))
    min_qty = _parse_decimal_value(parsed.get("min_qty") or "", "Cantidad mínima", non_negative=True, max_digits=9)
    valid_from = _parse_date_value(parsed.get("valid_from") or "")
    valid_upto = _parse_date_value(parsed.get("valid_upto") or "")
    existing_id = row.get("existing_id")
    if action == "update":
        item_price = database.session.get(ItemPrice, existing_id) if existing_id else None
        if item_price is None:
            raise PriceImportError(_("La tarifa a actualizar ya no existe; genere una nueva previsualización."))
        item_price.price = price
        return "updated"
    if action == "create":
        item_price = ItemPrice(
            item_code=str(parsed.get("item_code") or ""),
            price_list_id=price_list_id,
            uom=str(parsed.get("uom") or "") or None,
            price=price,
            min_qty=min_qty,
            valid_from=valid_from,
            valid_upto=valid_upto,
        )
        database.session.add(item_price)
        return "created"
    raise PriceImportError(_("Acción de importación no reconocida."))


def _raise_preview_changed() -> None:
    """Reject an application whose imported row no longer matches the preview."""
    raise PriceImportError(
        _("Los datos cambiaron desde la previsualización. Genere una nueva previsualización antes de aplicar.")
    )


def _validate_preview_price_list(row: Mapping[str, Any]) -> str:
    """Valida la lista bloqueada y devuelve su identificador estable."""
    price_list_id = str(row.get("price_list_id") or "")
    price_list = database.session.execute(
        database.select(PriceList)
        .where(PriceList.id == price_list_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if (
        price_list is None
        or not price_list.is_active
        or (price_list.company or "") != str(row.get("company") or "")
        or price_list.name != str(row.get("price_list_name") or "")
        or (price_list.currency or "") != str(row.get("price_list_currency") or "")
    ):
        _raise_preview_changed()

    return price_list_id


def _preview_item_criteria(row: Mapping[str, Any]) -> tuple[str, str | None, Decimal | None, date | None, date | None]:
    """Normaliza los criterios inmutables del precio de la vista previa."""
    parsed = row.get("parsed") or {}
    item_code = str(parsed.get("item_code") or "")
    uom = str(parsed.get("uom") or "") or None
    min_qty = _parse_decimal_value(parsed.get("min_qty") or "", "Cantidad mínima", non_negative=True, max_digits=9)
    valid_from = _parse_date_value(parsed.get("valid_from") or "")
    valid_upto = _parse_date_value(parsed.get("valid_upto") or "")
    return item_code, uom, min_qty, valid_from, valid_upto


def _validate_existing_preview_price(row: Mapping[str, Any], matches: list[ItemPrice], action: str) -> None:
    """Confirma que la tarifa existente no cambió desde la vista previa."""
    if len(matches) != 1 or str(matches[0].id) != str(row.get("existing_id")):
        _raise_preview_changed()
    expected_price = _parse_decimal_value(row.get("current_price"), "Precio actual")
    desired_price = _parse_decimal_value(
        (row.get("parsed") or {}).get("price"), "Precio", non_negative=True, max_digits=MAX_CURRENCY_DECIMALS
    )
    if expected_price is None or desired_price is None or Decimal(str(matches[0].price)) != expected_price:
        _raise_preview_changed()
    if action == "unchanged" and Decimal(str(matches[0].price)) != desired_price:
        _raise_preview_changed()


def _validate_preview_row_current(row: Mapping[str, Any]) -> None:
    """Revalida bajo bloqueo que la fila conserve el estado visto en preview."""
    action = str(row.get("action") or "")
    if action not in {"create", "update", "unchanged"}:
        return
    price_list_id = _validate_preview_price_list(row)
    item_code, uom, min_qty, valid_from, valid_upto = _preview_item_criteria(row)
    matches = _find_existing_price(
        price_list_id,
        item_code,
        uom,
        min_qty,
        valid_from,
        valid_upto,
        for_update=True,
    )
    if action == "create":
        if matches:
            _raise_preview_changed()
        return
    _validate_existing_preview_price(row, matches, action)


def apply_price_import(preview: Mapping[str, Any]) -> dict[str, Any]:
    """Aplica una previsualización ya validada, respetando locks y conflictos."""
    rows = list(preview.get("rows") or [])
    list_ids = sorted({str(row.get("price_list_id")) for row in rows if row.get("price_list_id")})
    for price_list_id in list_ids:
        lock_price_list(price_list_id)
    counts = {"created": 0, "updated": 0, "unchanged": 0, "error": preview.get("summary", {}).get("error", 0), "errors": []}
    try:
        for row in rows:
            _validate_preview_row_current(row)
            if row.get("action") in {"create", "update"}:
                with database.session.begin_nested():
                    result = _apply_preview_row(row)
                    if result == "created":
                        counts["created"] += 1
                    elif result == "updated":
                        counts["updated"] += 1
                    elif result == "unchanged":
                        counts["unchanged"] += 1
            elif row.get("action") == "unchanged":
                counts["unchanged"] += 1
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        raise PriceImportError(_("No se pudo guardar la importación: tarifa duplicada.")) from None
    except PriceImportError as exc:
        database.session.rollback()
        raise exc
    return counts


def save_preview_upload(filename: str, content: bytes, session_data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Guarda temporalmente el archivo subido y devuelve un token de previsualización."""
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension not in PRICE_IMPORT_EXTENSIONS:
        raise PriceImportError(_("Formato de archivo no soportado. Use CSV, XLSX, XLS u ODS."))
    previous = session_data.get("price_import_preview") or {}
    old_token = str(previous.get("token") or "")
    if old_token:
        _remove_preview_file(old_token, str(previous.get("extension") or ""))
    token = secrets.token_urlsafe(18)
    path = _preview_path(token, extension)
    with open(path, "wb") as handle:
        handle.write(content)
    return token, {"token": token, "extension": extension, "filename": filename, "created_at": datetime.now().isoformat()}


def load_preview_upload(session_data: Mapping[str, Any]) -> tuple[str, str, bytes] | None:
    """Recupera el archivo temporal de una previsualización vigente."""
    preview = session_data.get("price_import_preview") or {}
    token = str(preview.get("token") or "")
    extension = str(preview.get("extension") or "")
    filename = str(preview.get("filename") or "")
    created_at_raw = str(preview.get("created_at") or "")
    if not token or not extension or not filename:
        return None
    try:
        created_at = datetime.fromisoformat(created_at_raw)
    except ValueError:
        return None
    if datetime.now() - created_at > PREVIEW_TTL:
        _remove_preview_file(token, extension)
        return None
    path = _preview_path(token, extension)
    if not os.path.exists(path):
        return None
    with open(path, "rb") as handle:
        return token, filename, handle.read()


def clear_preview_upload(session_data: dict[str, Any]) -> None:
    """Elimina el archivo temporal y el token de la sesión."""
    preview = session_data.pop("price_import_preview", None) or {}
    _remove_preview_file(str(preview.get("token") or ""), str(preview.get("extension") or ""))


def _preview_path(token: str, extension: str) -> str:
    safe_token = "".join(char for char in token if char.isalnum() or char in "-_")
    safe_extension = "".join(char for char in extension.lower() if char.isalnum())
    return os.path.join(tempfile.gettempdir(), f"cacao-price-import-{safe_token}.{safe_extension}")


def _remove_preview_file(token: str, extension: str) -> None:
    if not token or not extension:
        return
    path = _preview_path(token, extension)
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
