# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Logic for importing detail lines from external sources."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from copy import deepcopy
import os
import tempfile
import unicodedata
import zipfile
from typing import Any, Iterable, cast
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from flask import Blueprint, jsonify, request
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_required
from sqlalchemy import or_

from cacao_accounting.api.line_import_registry import LineImportSchemaRegistry
from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_amount_exceeds
from cacao_accounting.database import (
    ARAPOpenItem,
    Accounts,
    BankAccount,
    Book,
    CompanyParty,
    CostCenter,
    Currency,
    Entity,
    Item,
    Party,
    PaymentEntry,
    PurchaseInvoice,
    Project,
    SalesInvoice,
    Unit,
    Warehouse,
    database,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.document_flow.registry import normalize_doctype
from cacao_accounting.document_flow.service import qty_in_base_uom
from cacao_accounting.imports.utils.validation import item_import_uom, validate_import_item, validate_import_uom

from cacao_accounting.i18n import _

EL_ARCHIVO_XLSX_ESTA_DANADO_O_NO_ES_VALIDO = "El archivo XLSX está dañado o no es válido."


line_import_bp = Blueprint("line_import", __name__)

DOCTYPES_MODULES = {
    "purchase_request": "purchases",
    "purchase_quotation": "purchases",
    "supplier_quotation": "purchases",
    "purchase_order": "purchases",
    "purchase_receipt": "inventory",
    "purchase_invoice": "purchases",
    "sales_request": "sales",
    "sales_quotation": "sales",
    "sales_order": "sales",
    "delivery_note": "inventory",
    "sales_invoice": "sales",
    "journal_entry": "accounting",
    "payment_reconciliation": "cash",
    "bank_transaction": "cash",
    "stock_entry": "inventory",
}

PAYMENT_RECONCILIATION_MODELS = {
    "sales_invoice": SalesInvoice,
    "purchase_invoice": PurchaseInvoice,
    "sales_credit_note": SalesInvoice,
    "sales_debit_note": SalesInvoice,
    "purchase_credit_note": PurchaseInvoice,
    "purchase_debit_note": PurchaseInvoice,
}


@dataclass(frozen=True)
class LineValidationPayload:
    """Normalized payload for line import validation."""

    doctype: str | None
    context: dict[str, Any]
    rows: list[dict[str, Any]]


def _allocation_exceeds(amount: Decimal, limit: Decimal, currency: str | None) -> bool:
    """Compare allocation limits, propagating a currency configuration error."""
    return currency_amount_exceeds(amount, limit, currency)


def _is_decimal(value: Any) -> bool:
    """Check if a value can be converted to Decimal."""
    if value is None or str(value).strip() == "":
        return False
    try:
        return Decimal(str(value)).is_finite()
    except (InvalidOperation, ValueError):
        return False


def _is_date(value: Any) -> bool:
    """Check if a value can be converted to date."""
    if value is None or str(value).strip() == "":
        return False
    try:
        date.fromisoformat(str(value))
        return True
    except ValueError:
        return False


@line_import_bp.route("/api/line-import/schema")
@login_required
def get_schema() -> ResponseReturnValue:
    """Return the import schema for a given doctype."""
    doctype = request.args.get("doctype")
    if not doctype:
        return jsonify({"error": _("Doctype no especificado")}), 400
    schema = LineImportSchemaRegistry.get_schema(doctype)
    if not schema:
        return jsonify({"error": _("Doctype no soportado")}), 400
    localized_schema = deepcopy(schema)
    localized_schema["label"] = _(localized_schema["label"])
    for column in localized_schema.get("columns", []):
        column["label"] = _(column["label"])
    return jsonify(localized_schema)


@line_import_bp.route("/api/line-import/open-items")
@login_required
def get_open_items() -> ResponseReturnValue:
    """Return open AP/AR documents for the journal reference selector."""
    from cacao_accounting.contabilidad.arap_allocation import list_cached_open_items, list_open_items

    company = (request.args.get("company") or "").strip()
    party_type = (request.args.get("party_type") or "").strip().lower()
    party = (request.args.get("party") or "").strip()
    reference_type = _normalize_open_item_reference_type((request.args.get("reference_type") or "").strip(), party_type)
    query_text = (request.args.get("q") or "").strip().casefold()
    if not company or party_type not in {"customer", "supplier"} or not party:
        return jsonify({"results": []})
    company_record = database.session.query(Entity).filter(or_(Entity.id == company, Entity.code == company)).first()
    permission = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=current_user.id)
    if company_record is None or not permission.consultar or not permission.tiene_acceso_compania(company_record.code):
        return jsonify({"error": _("No tiene acceso a la compañía seleccionada.")}), 403
    company = str(company_record.code)
    items = list_cached_open_items(company=company, party_type=party_type, party_id=party)
    if not items:
        items = list_open_items(company=company, party_type=party_type, party_id=party)
    return jsonify({"results": _filter_open_item_results(items, reference_type, query_text)})


def _normalize_open_item_reference_type(reference_type: str, party_type: str) -> str:
    """Map selector aliases to the document types stored by the ledger."""
    sales = party_type == "customer"
    reference_aliases = {
        "invoice": "sales_invoice" if sales else "purchase_invoice",
        "debit_note": "sales_debit_note" if sales else "purchase_debit_note",
        "credit_note": "sales_credit_note" if sales else "purchase_credit_note",
        "payment": "payment_entry",
        "payment_entry": "payment_entry",
        "journal_entry": "journal_entry",
    }
    return reference_aliases.get(reference_type, reference_type)


def _filter_open_item_results(items: tuple[Any, ...], reference_type: str, query_text: str) -> list[dict[str, Any]]:
    """Filter open documents and shape the bounded response used by the selector."""
    results = []
    for item in items:
        if reference_type and item.document_type != reference_type:
            continue
        document_id = str(item.document_id)
        label = str(item.document_no or document_id)
        if query_text and query_text not in label.casefold() and query_text not in document_id.casefold():
            continue
        selector_id = str(item.open_item_id or document_id)
        results.append(
            {
                "id": selector_id,
                "value": selector_id,
                "document_id": document_id,
                "label": label,
                "display_name": f"{label} ({item.outstanding} {item.currency})",
                "document_type": item.document_type,
                "currency": item.currency,
                "outstanding": str(item.outstanding),
                "economic_line_id": item.economic_line_id,
                "line_number": item.line_number,
            }
        )
    return results[:100]


def _normalize_header(value: Any) -> str:
    """Normalize a spreadsheet header consistently across locales."""
    text = str(value or "").strip().casefold()
    while text.endswith("*"):
        text = text[:-1].rstrip()
    return " ".join(
        unicodedata.normalize("NFD", text)
        .encode("ascii", "ignore")
        .decode("ascii")
        .replace("_", " ")
        .replace("-", " ")
        .split()
    )


def _xlsx_archive_is_safe(path: str) -> tuple[bool, str | None]:
    """Reject compressed XLSX payloads that can exhaust parser resources."""
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 500:
                return False, _("El archivo contiene demasiados elementos comprimidos.")
            uncompressed = sum(item.file_size for item in entries)
            compressed = max(sum(item.compress_size for item in entries), 1)
            if uncompressed > 64 * 1024 * 1024 or uncompressed / compressed > 100:
                return False, _("El archivo comprimido excede los límites de seguridad.")
            forbidden = ("vbaProject", "externalLink", "embeddings/", "connections.xml")
            if any(any(token in item.filename for token in forbidden) for item in entries):
                return False, _("El archivo contiene macros, enlaces o contenido embebido no permitido.")
            names = {item.filename.replace("\\", "/") for item in entries}
            # #1400: un ZIP válido que no sea OOXML hace que openpyxl lance
            # KeyError al buscar [Content_Types].xml; se rechaza como formato.
            if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
                return False, _(EL_ARCHIVO_XLSX_ESTA_DANADO_O_NO_ES_VALIDO)
            # #2389: las partes obligatorias deben ser XML parseable; truncarlas
            # hacía que openpyxl lanzara ParseError y la ruta respondiera 500.
            # Solo se valida la forma de dos partes ya acotadas por tamaño,
            # relación de compresión y contenido prohibido; el árbol resultante
            # se descarta y nunca se resuelve contra el sistema.
            # La cota por entrada impide que una única parte declarada dentro
            # del total global concentre toda la descompresión en memoria.
            max_part_size = 8 * 1024 * 1024
            for required_part in ("[Content_Types].xml", "xl/workbook.xml"):
                info = archive.getinfo(required_part)
                if info.file_size > max_part_size:
                    return False, _("El archivo comprimido excede los límites de seguridad.")
                try:
                    ElementTree.fromstring(archive.read(required_part))
                except (ParseError, DefusedXmlException):
                    return False, _(EL_ARCHIVO_XLSX_ESTA_DANADO_O_NO_ES_VALIDO)
    except (OSError, zipfile.BadZipFile):
        return False, _(EL_ARCHIVO_XLSX_ESTA_DANADO_O_NO_ES_VALIDO)
    return True, None


def _select_xlsx_worksheet(workbook: Any) -> tuple[Any | None, list[dict[str, Any]]]:
    """Select the named or sole worksheet allowed for line imports."""
    if len(workbook.worksheets) > 10:
        return None, [{"row": None, "field": "file", "message": _("El archivo contiene demasiadas hojas.")}]
    named = [sheet for sheet in workbook.worksheets if _normalize_header(sheet.title) in {"lineas", "lines"}]
    # #1401: dos hojas de líneas obligan a rechazar el archivo; importar solo la
    # primera descartaría filas sin avisar.
    if len(named) > 1:
        return None, [{"row": None, "field": "sheet", "message": _("Debe existir una única hoja de líneas importable.")}]
    if named:
        return named[0], []
    if len(workbook.worksheets) == 1:
        return workbook.worksheets[0], []
    return None, [{"row": None, "field": "sheet", "message": _("Debe existir una única hoja de líneas importable.")}]


def _xlsx_column_mapping(schema: dict[str, Any]) -> dict[str, str]:
    """Map canonical column keys and localized aliases to their schema keys."""
    column_by_header: dict[str, str] = {}
    for column in schema.get("columns", []):
        for candidate in [column.get("key"), column.get("label"), *(column.get("aliases") or [])]:
            column_by_header[_normalize_header(candidate)] = str(column["key"])
    return column_by_header


def _xlsx_header_has_data(row: tuple[Any, ...], index: int) -> bool:
    """Return whether an unlabeled spreadsheet column contains data."""
    return index < len(row) and row[index].value not in (None, "")


def _map_xlsx_headers(
    normalized_headers: list[str], column_by_header: dict[str, str]
) -> tuple[list[str | None], set[str], list[dict[str, Any]]]:
    """Map spreadsheet headers and collect unknown and duplicate-column errors."""
    mapped: list[str | None] = []
    seen: set[str] = set()
    errors: list[dict[str, Any]] = []
    for header in normalized_headers:
        if not header:
            mapped.append(None)
            continue
        key = column_by_header.get(header)
        if key is None:
            errors.append({"row": 1, "field": header, "message": _("La columna no pertenece a la plantilla.")})
        elif key in seen:
            errors.append({"row": 1, "field": key, "message": _("El encabezado está duplicado.")})
        else:
            seen.add(key)
        mapped.append(key)
    return mapped, seen, errors


def _xlsx_cell_value(cell: Any, key: str, row_no: int, errors: list[dict[str, Any]]) -> tuple[bool, Any]:
    """Read one XLSX cell, rejecting formulas and normalizing date values."""
    value = cell.value
    if cell.data_type == "f" or (isinstance(value, str) and value.lstrip().startswith(("=", "+", "@"))):
        errors.append({"row": row_no, "field": key, "message": _("Las fórmulas no están permitidas.")})
        return False, None
    if hasattr(value, "isoformat") and value.__class__.__name__ in {"date", "datetime"}:
        value = value.isoformat()[:10]
    return True, value


def _canonical_xlsx_row(
    row: tuple[Any, ...], excel_row: int, mapped: list[str | None], errors: list[dict[str, Any]]
) -> dict[str, Any]:
    """Convert one non-empty spreadsheet row to canonical import keys."""
    item: dict[str, Any] = {"_excel_row": excel_row}
    for index, cell in enumerate(row):
        key = mapped[index] if index < len(mapped) else None
        if not key:
            continue
        valid, value = _xlsx_cell_value(cell, key, excel_row, errors)
        if valid:
            item[key] = value
    return item


def _xlsx_unlabeled_data_errors(row: tuple[Any, ...], unlabeled: set[int], errors: list[dict[str, Any]]) -> None:
    """Reporta columnas sin encabezado que contienen datos, sin releer la hoja."""
    for index in sorted(unlabeled):
        if _xlsx_header_has_data(row, index):
            errors.append(
                {
                    "row": 1,
                    "field": f"column_{index + 1}",
                    "message": _("La columna tiene datos pero no tiene encabezado."),
                }
            )
            unlabeled.discard(index)


# #2385: openpyxl materializa los huecos hasta la fila física más lejana del
# XML; este tope acota el recorrido sin limitar hojas legítimas con huecos
# moderados (el límite de 500 líneas con datos se aplica por separado).
_XLSX_MAX_PHYSICAL_ROWS = 5000


def _canonical_xlsx_rows(
    rows: Iterable[tuple[Any, ...]], mapped: list[str | None], errors: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Convierte filas de forma incremental y corta al superar el máximo.

    ``rows`` es el iterador del libro abierto: no se materializa la hoja
    completa, por lo que una dimensión inflada o un archivo con muchas filas
    reales no consume memoria más allá del máximo permitido (#1206/#1373).
    #2385: openpyxl rellena los huecos hasta la coordenada más lejana del XML,
    así que también se acota el número de filas físicas recorridas.
    """
    canonical_rows: list[dict[str, Any]] = []
    unlabeled = {index for index, key in enumerate(mapped) if key is None}
    for excel_row, row in enumerate(rows, start=2):
        if excel_row - 1 > _XLSX_MAX_PHYSICAL_ROWS:
            errors.append(
                {"row": excel_row, "field": "file", "message": _("El archivo excede los límites de recursos de importación.")}
            )
            break
        values = [cell.value for cell in row]
        if not any(value not in (None, "") for value in values):
            continue
        if len(row) > 100:
            errors.append({"row": excel_row, "field": "file", "message": _("El archivo contiene demasiadas columnas.")})
            break
        _xlsx_unlabeled_data_errors(row, unlabeled, errors)
        if len(canonical_rows) >= 500:
            errors.append({"row": excel_row, "field": "file", "message": _("Límite máximo de 500 líneas excedido.")})
            break
        canonical_rows.append(_canonical_xlsx_row(row, excel_row, mapped, errors))
    return canonical_rows


def _xlsx_rows(path: str, schema: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read an XLSX sheet and return canonical rows plus structural errors.

    El libro se cierra siempre para liberar el descriptor del archivo; en
    Windows el archivo temporal no se puede eliminar mientras siga abierto.
    """
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        return _read_xlsx_workbook(workbook, schema)
    finally:
        workbook.close()


def _read_xlsx_workbook(workbook, schema: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extrae filas canónicas de un libro XLSX ya abierto.

    La lectura es incremental: se reinicia la dimensión declarada (no es
    confiable) y solo se consumen las filas necesarias hasta el límite
    (#1206/#1373), sin materializar la hoja completa.
    """
    worksheet, structure_errors = _select_xlsx_worksheet(workbook)
    if structure_errors or worksheet is None:
        return [], structure_errors
    if hasattr(worksheet, "reset_dimensions"):
        worksheet.reset_dimensions()
    rows_iter = iter(worksheet.iter_rows())
    header_cells = next(rows_iter, None)
    if header_cells is None:
        return [], [{"row": None, "field": "sheet", "message": _("La hoja no contiene encabezados.")}]
    normalized_headers = [_normalize_header(cell.value) for cell in header_cells]
    if len(normalized_headers) > 100:
        return [], [{"row": 1, "field": "header", "message": _("El archivo contiene demasiadas columnas.")}]
    column_by_header = _xlsx_column_mapping(schema)
    mapped, seen, errors = _map_xlsx_headers(normalized_headers, column_by_header)
    required = {str(column["key"]) for column in schema.get("columns", []) if column.get("required")}
    missing = required - seen
    for key in sorted(missing):
        errors.append({"row": 1, "field": key, "message": _("Campo requerido faltante.")})
    return _canonical_xlsx_rows(rows_iter, mapped, errors), errors


@line_import_bp.route("/api/line-import/parse-xlsx", methods=["POST"])
@login_required
def parse_xlsx_lines() -> ResponseReturnValue:
    """Parse an XLSX on the server before client-side insertion."""
    doctype = request.form.get("doctype") or "journal_entry"
    schema = LineImportSchemaRegistry.get_schema(doctype)
    if not schema:
        return jsonify({"valid": False, "errors": [{"field": "doctype", "message": _("Doctype no soportado.")}]}), 400
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"valid": False, "errors": [{"field": "file", "message": _("Debe seleccionar un archivo XLSX.")}]}), 400
    if not str(uploaded.filename).casefold().endswith(".xlsx"):
        return jsonify({"valid": False, "errors": [{"field": "file", "message": _("Solo se admite formato XLSX.")}]}), 400
    # #2352: el handle se cierra antes de escribir y el archivo temporal
    # permanece dentro del try/finally, de modo que una copia incompleta
    # también se elimina (incluido Windows, donde no se puede borrar abierto).
    with tempfile.NamedTemporaryFile(prefix="cacao-import-", suffix=".xlsx", delete=False) as temporary:
        path = temporary.name
    try:
        uploaded.save(path)
        safe, reason = _xlsx_archive_is_safe(path)
        if not safe:
            return jsonify({"valid": False, "errors": [{"field": "file", "message": reason}]}), 400
        rows, errors = _xlsx_rows(path, schema)
        if errors:
            return jsonify({"valid": False, "rows": [], "errors": errors})
        return jsonify({"valid": True, "rows": rows, "errors": []})
    except (zipfile.BadZipFile, KeyError, ParseError, DefusedXmlException):
        # #1400/#2389: openpyxl lanza KeyError cuando el OOXML no contiene las
        # partes obligatorias y ParseError cuando el XML está malformado; la
        # ruta responde 400 accionable en lugar de 500.
        return (
            jsonify({"valid": False, "errors": [{"field": "file", "message": _(EL_ARCHIVO_XLSX_ESTA_DANADO_O_NO_ES_VALIDO)}]}),
            400,
        )
    except (OSError, ValueError) as exc:
        return jsonify({"valid": False, "errors": [{"field": "file", "message": str(exc)}]}), 400
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


@line_import_bp.route("/api/line-import/validate", methods=["POST"])
@login_required
def validate_lines() -> ResponseReturnValue:
    """Validate detail lines before importing them into a document."""
    payload = _get_validation_payload()
    schema, schema_error = _load_import_schema(payload.doctype)
    if schema_error:
        return schema_error
    if schema is None:
        return _invalid_payload_response("doctype", _("Doctype no soportado."), 400)

    company_id, company_error = _validate_company_context(payload.context)
    if company_error:
        return company_error
    if company_id is None:
        return _invalid_payload_response("company_id", _("Compañía no especificada en el contexto."), 400)

    permission_error = _validate_import_permission(str(payload.doctype))
    if permission_error:
        return permission_error
    module_name = DOCTYPES_MODULES.get(str(payload.doctype), "general")
    granular_permission = Permisos(modulo=obtener_id_modulo_por_nombre(module_name), usuario=current_user.id)
    if not (granular_permission.crear and granular_permission.tiene_acceso_compania(company_id)):
        return _error_response(_("No tiene acceso a la compañía seleccionada."), 403)

    rows_error = _validate_rows_limit(payload.rows)
    if rows_error:
        return rows_error

    party_type, party_id, party_error = _payment_reconciliation_party_context(str(payload.doctype), payload.context)
    if party_error:
        return party_error

    allocation_date = None
    if str(payload.doctype) == "payment_reconciliation":
        try:
            allocation_date = _payment_reconciliation_allocation_date(payload.context)
        except ValueError:
            return _invalid_payload_response("allocation_date", _("La fecha de aplicación no es válida."), 400)

    errors: list[dict[str, Any]] = []
    validated_rows: list[dict[str, Any]] = []
    reconciliation_remaining: dict[str, Decimal] = {}
    document_remaining: dict[str, Decimal] = {}
    for row_index, row in enumerate(payload.rows):
        row_errors, validated_row = _validate_import_row(
            row=row,
            row_no=row_index + 1,
            schema=schema,
            doctype=str(payload.doctype),
            company_id=company_id,
            party_type=party_type,
            party_id=party_id,
            reconciliation_remaining=reconciliation_remaining,
            document_remaining=document_remaining,
            allocation_date=allocation_date,
        )
        errors.extend(row_errors)
        validated_rows.append(validated_row)

    if str(payload.doctype) == "journal_entry" and not errors:
        _validate_complete_journal_import(payload.context, validated_rows, company_id, errors)

    return _validation_result_response(errors, validated_rows)


def _validate_complete_journal_import(
    context: dict[str, Any], imported_rows: list[dict[str, Any]], company_id: str, errors: list[dict[str, Any]]
) -> None:
    """Validate imported lines together with the lines already in the voucher."""
    from cacao_accounting.contabilidad.journal_service import (
        _apply_journal_rounding,
        _normalize_journal_payload,
        _resolve_journal_books,
        _validate_ar_ap_lines,
        _validate_balanced_lines,
        _validate_line_books,
    )

    existing = context.get("existing_lines") or []
    if not isinstance(existing, list) or not all(isinstance(row, dict) for row in existing):
        errors.append(
            {"row": None, "field": "existing_lines", "message": _("Las líneas existentes no tienen un formato válido.")}
        )
        return
    combined_rows = [*existing, *imported_rows]
    try:
        normalized_rows = []
        for row in combined_rows:
            normalized = dict(row)
            if normalized.get("reference_document") and not normalized.get("reference_name"):
                normalized["reference_name"] = normalized["reference_document"]
            normalized_rows.append(normalized)
        data = _normalize_journal_payload(
            {
                "company": company_id,
                "posting_date": context.get("posting_date"),
                "books": context.get("books") or None,
                "transaction_currency": context.get("transaction_currency"),
                "exchange_rate": context.get("exchange_rate"),
                "lines": normalized_rows,
            }
        )
        books = _resolve_journal_books(data)
        data = _apply_journal_rounding(data, books)
        _validate_balanced_lines(data, books=books)
        _validate_line_books(company_id, data.books, data.lines)
        _validate_ar_ap_lines(company_id, data.lines)
    except (ValueError, InvalidOperation) as exc:
        errors.append({"row": None, "field": "voucher", "message": str(exc)})


def _get_validation_payload() -> LineValidationPayload:
    """Read and normalize the validation payload."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return LineValidationPayload(doctype=None, context={}, rows=[])
    context = payload.get("context")
    rows = payload.get("rows")
    return LineValidationPayload(
        doctype=cast(str | None, payload.get("doctype")) if isinstance(payload.get("doctype"), str) else None,
        context=cast(dict[str, Any], context) if isinstance(context, dict) else {},
        rows=cast(list[dict[str, Any]], rows) if isinstance(rows, list) and all(isinstance(row, dict) for row in rows) else [],
    )


def _load_import_schema(doctype: str | None) -> tuple[dict[str, Any] | None, ResponseReturnValue | None]:
    """Load the import schema or return the corresponding HTTP error."""
    if not doctype:
        return None, _error_response(_("Doctype no especificado"), 400)
    schema = LineImportSchemaRegistry.get_schema(doctype)
    if not schema:
        return None, _error_response(_("Doctype no soportado"), 400)
    return schema, None


def _validate_company_context(context: dict[str, Any]) -> tuple[str | None, ResponseReturnValue | None]:
    """Validate that the request context contains an existing company."""
    company_id = context.get("company_id")
    if not company_id:
        return None, _invalid_payload_response("company_id", _("Compañía no especificada en el contexto."), 400)
    if not isinstance(company_id, str):
        # Un valor no escalar llegaría al filtro SQL y provocaría un error de
        # programación en lugar de un 400 (#1966).
        return None, _invalid_payload_response("company_id", _("El identificador de compañía no es válido."), 400)
    company = database.session.query(Entity).filter(or_(Entity.id == company_id, Entity.code == company_id)).first()
    if not company:
        return None, _error_response(_("La compañía seleccionada no existe."), 400)
    return str(company.code), None


def _validate_import_permission(doctype: str) -> ResponseReturnValue | None:
    """Validate the current user's import permission for the document module."""
    module_name = DOCTYPES_MODULES.get(doctype, "general")
    permission = Permisos(modulo=obtener_id_modulo_por_nombre(module_name), usuario=current_user.id)
    if not permission.autorizado or not permission.importar:
        return _error_response(_("No tiene permisos para importar en este módulo."), 403)
    return None


def _validate_rows_limit(rows: list[dict[str, Any]]) -> ResponseReturnValue | None:
    """Validate import row count limits."""
    if not rows:
        return _invalid_payload_response("rows", _("Debe importar al menos una línea."))
    if len(rows) > 500:
        return _invalid_payload_response("rows", _("Límite máximo de 500 líneas excedido."))
    return None


def _validate_import_row(
    *,
    row: dict[str, Any],
    row_no: int,
    schema: dict[str, Any],
    doctype: str,
    company_id: str,
    party_type: str = "",
    party_id: str = "",
    reconciliation_remaining: dict[str, Decimal] | None = None,
    document_remaining: dict[str, Decimal] | None = None,
    allocation_date: date | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Validate and enrich one imported line."""
    errors: list[dict[str, Any]] = []
    validated_row = row.copy()
    _validate_schema_columns(row, row_no, schema, errors)
    if "description" not in {column["key"] for column in schema["columns"]} and str(row.get("description") or "").strip():
        errors.append(
            {
                "row": row_no,
                "field": "description",
                "message": _("Este tipo de documento no admite descripción por línea."),
            }
        )
    _enrich_and_validate_master_data(row, validated_row, row_no, company_id, doctype, errors)
    if doctype == "journal_entry":
        _validate_journal_entry_row(row, row_no, errors)
    elif doctype == "payment_reconciliation":
        _validate_payment_reconciliation_row(
            row,
            row_no,
            company_id,
            errors,
            party_type=party_type,
            party_id=party_id,
            payment_remaining=reconciliation_remaining,
            document_remaining=document_remaining,
            allocation_date=allocation_date,
        )
    return errors, validated_row


def _validate_schema_columns(
    row: dict[str, Any],
    row_no: int,
    schema: dict[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    """Validate required fields and primitive schema types for a row."""
    for column in schema["columns"]:
        key = column["key"]
        value = row.get(key)
        is_empty = value is None or str(value).strip() == ""
        if column["required"] and is_empty:
            errors.append({"row": row_no, "field": key, "message": _("Campo requerido faltante.")})
            continue
        if not is_empty:
            _validate_typed_value(key, value, str(column["type"]), row_no, errors)


def _validate_typed_value(
    key: str,
    value: Any,
    column_type: str,
    row_no: int,
    errors: list[dict[str, Any]],
) -> None:
    """Validate a non-empty value according to its schema type."""
    if column_type == "decimal":
        _validate_decimal_value(key, value, row_no, errors)
    elif column_type == "boolean":
        normalized = str(value).strip().lower()
        if normalized not in {"1", "0", "true", "false", "yes", "no", "si", "sí"}:
            errors.append({"row": row_no, "field": key, "message": _("Valor booleano inválido.")})
    elif column_type == "date" and not _is_date(value):
        errors.append({"row": row_no, "field": key, "message": _("Formato de fecha inválido (AAAA-MM-DD).")})


def _validate_decimal_value(
    key: str,
    value: Any,
    row_no: int,
    errors: list[dict[str, Any]],
) -> None:
    """Validate decimal format and field-specific numeric constraints."""
    if not _is_decimal(value):
        errors.append({"row": row_no, "field": key, "message": _("Valor decimal inválido.")})
        return
    _validate_decimal_constraints(key, Decimal(str(value)), row_no, errors)


def _validate_decimal_constraints(
    key: str,
    decimal_value: Decimal,
    row_no: int,
    errors: list[dict[str, Any]],
) -> None:
    """Validate business constraints for known decimal fields."""
    if key == "quantity" and decimal_value <= 0:
        errors.append({"row": row_no, "field": key, "message": _("La cantidad debe ser mayor que cero.")})
    if key == "rate" and decimal_value < 0:
        errors.append({"row": row_no, "field": key, "message": _("El precio/tasa no puede ser negativo.")})
    if key in {"debit", "credit"} and decimal_value < 0:
        errors.append({"row": row_no, "field": key, "message": _("El débito/crédito no puede ser negativo.")})
    if key == "exchange_rate" and decimal_value <= 0:
        errors.append({"row": row_no, "field": key, "message": _("El tipo de cambio debe ser mayor que cero.")})
    if key in {"reference_exchange_rate", "payment_exchange_rate"} and decimal_value <= 0:
        errors.append({"row": row_no, "field": key, "message": _("El tipo de cambio debe ser mayor que cero.")})
    if key in {"discount_amount", "gain_loss_amount"} and decimal_value < 0:
        errors.append({"row": row_no, "field": key, "message": _("El importe no puede ser negativo.")})


def _enrich_and_validate_master_data(
    row: dict[str, Any],
    validated_row: dict[str, Any],
    row_no: int,
    company_id: str,
    doctype: str,
    errors: list[dict[str, Any]],
) -> None:
    """Validate master-data references and enrich the imported row."""
    item = _validate_item_reference(row, validated_row, row_no, doctype, errors)
    _validate_uom_reference(row, row_no, item, errors)
    _validate_account_reference(row, validated_row, row_no, company_id, errors)
    _validate_bank_account_reference(row, validated_row, row_no, company_id, errors)
    _validate_cost_center_reference(row, row_no, company_id, errors)
    _validate_project_reference(row, row_no, company_id, errors)
    _validate_unit_reference(row, row_no, company_id, errors)
    _validate_warehouse_reference(row, row_no, company_id, errors)
    if row.get("book"):
        _validate_book_reference(row, validated_row, row_no, company_id, errors)
    if row.get("currency"):
        _validate_currency_reference(row, validated_row, row_no, errors)
    _validate_party_reference(row, validated_row, row_no, company_id, errors)
    if doctype != "payment_reconciliation":
        _validate_open_item_reference(row, validated_row, row_no, company_id, errors)


def _validate_bank_account_reference(
    row: dict[str, Any],
    validated_row: dict[str, Any],
    row_no: int,
    company_id: str,
    errors: list[dict[str, Any]],
) -> None:
    """Validate and canonicalize a bank account reference for its company."""
    bank_account_id = str(row.get("bank_account") or "").strip()
    if not bank_account_id:
        return
    bank_account = database.session.get(BankAccount, bank_account_id)
    if bank_account is None or bank_account.company != company_id:
        errors.append(
            {
                "row": row_no,
                "field": "bank_account",
                "message": _("La cuenta bancaria no existe o no pertenece a la compañía."),
            }
        )
        return
    validated_row["bank_account"] = str(bank_account.id)


def _validate_item_reference(
    row: dict[str, Any],
    validated_row: dict[str, Any],
    row_no: int,
    doctype: str,
    errors: list[dict[str, Any]],
) -> Item | None:
    """Validate and enrich an item reference."""
    if not row.get("item_code"):
        return None
    item, item_error = validate_import_item(row["item_code"], doctype)
    if item_error:
        errors.append({"row": row_no, "field": "item_code", "message": item_error})
        return None
    if item is None:
        return None
    validated_row["item_name"] = item.name
    validated_row["item_id"] = item.id
    return item


def _validate_uom_reference(row: dict[str, Any], row_no: int, item: Item | None, errors: list[dict[str, Any]]) -> None:
    """Validate a UOM reference."""
    effective_uom = item_import_uom(item, row.get("uom")) if item else row.get("uom")
    uom_error = validate_import_uom(effective_uom)
    if uom_error:
        errors.append({"row": row_no, "field": "uom", "message": uom_error})
        return
    if item is None or not effective_uom:
        return
    try:
        qty_in_base_uom(item.code, Decimal("1"), effective_uom)
    except ValueError as exc:
        errors.append({"row": row_no, "field": "uom", "message": str(exc)})


def _validate_account_reference(
    row: dict[str, Any],
    validated_row: dict[str, Any],
    row_no: int,
    company_id: str,
    errors: list[dict[str, Any]],
) -> None:
    """Validate an account reference scoped by company."""
    account_value = str(row.get("account") or "").strip()
    if not account_value:
        return
    account = database.session.get(Accounts, account_value)
    if account is None:
        account = database.session.query(Accounts).filter_by(code=account_value, entity=company_id).first()
    if account is None or account.entity != company_id or account.group or account.enabled is False or account.active is False:
        errors.append({"row": row_no, "field": "account", "message": _("La cuenta contable no existe o no está activa.")})
    else:
        # Return canonical ID/code values for downstream adapters.
        validated_row["account"] = str(account.code)


def _validate_cost_center_reference(
    row: dict[str, Any],
    row_no: int,
    company_id: str,
    errors: list[dict[str, Any]],
) -> None:
    """Validate a cost center reference scoped by company."""
    cost_center = row.get("cost_center")
    if cost_center and not database.session.query(CostCenter).filter_by(code=cost_center, entity=company_id).first():
        errors.append({"row": row_no, "field": "cost_center", "message": _("El centro de costo no existe.")})


def _validate_project_reference(
    row: dict[str, Any],
    row_no: int,
    company_id: str,
    errors: list[dict[str, Any]],
) -> None:
    """Validate a project reference scoped by company."""
    if row.get("project") and not database.session.query(Project).filter_by(code=row["project"], entity=company_id).first():
        errors.append({"row": row_no, "field": "project", "message": _("El proyecto no existe.")})


def _validate_unit_reference(
    row: dict[str, Any],
    row_no: int,
    company_id: str,
    errors: list[dict[str, Any]],
) -> None:
    """Validate a business unit reference scoped by company."""
    unit = row.get("unit")
    if unit and not database.session.query(Unit).filter_by(code=unit, entity=company_id).first():
        errors.append({"row": row_no, "field": "unit", "message": _("La unidad no existe.")})


def _validate_warehouse_reference(
    row: dict[str, Any],
    row_no: int,
    company_id: str,
    errors: list[dict[str, Any]],
) -> None:
    """Validate a warehouse reference scoped by company."""
    warehouse = row.get("warehouse")
    if warehouse and not database.session.query(Warehouse).filter_by(code=warehouse, company=company_id).first():
        errors.append({"row": row_no, "field": "warehouse", "message": _("La bodega no existe.")})


def _normalize_party_type(value: Any) -> str | None:
    """Normalize localized customer/supplier labels."""
    normalized = str(value or "").strip().casefold()
    return {
        "customer": "customer",
        "cliente": "customer",
        "customers": "customer",
        "supplier": "supplier",
        "proveedor": "supplier",
        "suppliers": "supplier",
    }.get(normalized)


def _validate_book_reference(
    row: dict[str, Any], validated_row: dict[str, Any], row_no: int, company_id: str, errors: list[dict[str, Any]]
) -> None:
    """Validate an optional line-specific accounting book."""
    value = str(row.get("book") or "").strip()
    book = database.session.query(Book).filter(Book.entity == company_id, (Book.id == value) | (Book.code == value)).first()
    if book is None or book.status != "activo":
        errors.append({"row": row_no, "field": "book", "message": _("El libro contable no existe o no está activo.")})
    else:
        validated_row["book"] = str(book.code)


def _validate_currency_reference(
    row: dict[str, Any], validated_row: dict[str, Any], row_no: int, errors: list[dict[str, Any]]
) -> None:
    """Validate an explicitly supplied currency code."""
    value = str(row.get("currency") or "").strip()
    currency = database.session.query(Currency).filter_by(code=value).first()
    if currency is None or currency.active is False:
        errors.append({"row": row_no, "field": "currency", "message": _("La moneda no existe o está inactiva.")})
    else:
        validated_row["currency"] = str(currency.code)


def _validate_party_reference(
    row: dict[str, Any], validated_row: dict[str, Any], row_no: int, company_id: str, errors: list[dict[str, Any]]
) -> None:
    """Validate and canonicalize a customer/supplier reference."""
    raw_type = row.get("party_type")
    raw_party = str(row.get("party") or "").strip()
    if not raw_type and not raw_party:
        return
    party_type = _normalize_party_type(raw_type)
    if party_type is None:
        errors.append({"row": row_no, "field": "party_type", "message": _("El tipo de tercero debe ser Cliente o Proveedor.")})
        return
    if not raw_party:
        errors.append({"row": row_no, "field": "party", "message": _("Debe indicar el tercero seleccionado.")})
        return
    party = database.session.get(Party, raw_party) or database.session.query(Party).filter_by(code=raw_party).first()
    if party is None or party.is_active is False:
        errors.append({"row": row_no, "field": "party", "message": _("El tercero no existe o está inactivo.")})
        return
    if party_type == "customer" and not party.is_customer:
        errors.append({"row": row_no, "field": "party", "message": _("El tercero no está configurado como Cliente.")})
    if party_type == "supplier" and not party.is_supplier:
        errors.append({"row": row_no, "field": "party", "message": _("El tercero no está configurado como Proveedor.")})
    company_party = database.session.query(CompanyParty).filter_by(company=company_id, party_id=party.id).first()
    if company_party is None or company_party.is_active is False:
        errors.append(
            {"row": row_no, "field": "party", "message": _("El tercero no está activo en la compañía seleccionada.")}
        )
        return
    validated_row["party_type"] = party_type
    validated_row["party"] = str(party.id)


def _normalize_reference_type(value: Any) -> str | None:
    """Normalize user-facing reference labels to stable document types."""
    normalized = str(value or "").strip().casefold()
    return {
        "invoice": "invoice",
        "factura": "invoice",
        "sales invoice": "sales_invoice",
        "purchase invoice": "purchase_invoice",
        "nota de débito": "debit_note",
        "nota de debito": "debit_note",
        "debit note": "debit_note",
        "sales debit note": "sales_debit_note",
        "purchase debit note": "purchase_debit_note",
        "nota de crédito": "credit_note",
        "nota de credito": "credit_note",
        "credit note": "credit_note",
        "sales credit note": "sales_credit_note",
        "purchase credit note": "purchase_credit_note",
        "pago": "payment_entry",
        "payment": "payment_entry",
        "payment entry": "payment_entry",
        "entrada de pago": "payment_entry",
        "journal entry": "journal_entry",
        "comprobante contable": "journal_entry",
        "otro comprobante contable": "journal_entry",
        "other journal entry": "journal_entry",
    }.get(normalized, normalized or None)


def _resolve_open_item_reference_type(reference_type: str, party_type: str | None) -> str:
    """Resolve generic invoice and note types using the party direction."""
    party_document_types = {
        "invoice": ("sales_invoice", "purchase_invoice"),
        "debit_note": ("sales_debit_note", "purchase_debit_note"),
        "credit_note": ("sales_credit_note", "purchase_credit_note"),
    }
    document_types = party_document_types.get(reference_type)
    if document_types is None:
        return reference_type
    return document_types[0] if party_type == "customer" else document_types[1]


def _open_item_reference_query(
    *, company_id: str, reference_type: str, reference_document: str, party_type: str | None, party_id: Any, line_hint: str
) -> Any:
    """Build the query for an available AP/AR open item reference."""
    query = database.session.query(ARAPOpenItem).filter(
        ARAPOpenItem.company == company_id,
        ARAPOpenItem.unallocated_amount > 0,
    )
    query = query.filter(ARAPOpenItem.document_type == reference_type)
    query = query.filter(
        (ARAPOpenItem.id == reference_document)
        | (ARAPOpenItem.document_id == reference_document)
        | (ARAPOpenItem.document_no == reference_document)
    )
    if party_id:
        query = query.filter(ARAPOpenItem.party_id == party_id)
    if party_type:
        query = query.filter(ARAPOpenItem.party_type == party_type)
    return _filter_open_item_reference_line(query, line_hint)


def _filter_open_item_reference_line(query: Any, line_hint: str) -> Any:
    """Restrict an open-item query to a numeric or economic line reference."""
    if not line_hint:
        return query
    if line_hint.isdigit():
        return query.filter(ARAPOpenItem.line_number == int(line_hint))
    return query.filter(ARAPOpenItem.economic_line_id == line_hint)


def _ledger_open_item_matches(
    *,
    company_id: str,
    party_type: str | None,
    party_id: Any,
    reference_type: str,
    reference_document: str,
    line_hint: str = "",
) -> list[Any]:
    """Find available AP/AR references exposed by the financial ledger."""
    from cacao_accounting.contabilidad.arap_allocation import list_open_items

    return [
        item
        for item in list_open_items(company=company_id, party_type=party_type, party_id=party_id)
        if _is_matching_ledger_open_item(item, reference_type, reference_document)
        and _ledger_item_matches_line(item, line_hint)
    ]


def _ledger_item_matches_line(item: Any, line_hint: str) -> bool:
    """Indica si el open item del ledger corresponde a la línea solicitada."""
    if not line_hint:
        return True
    if item.economic_line_id and str(item.economic_line_id) == line_hint:
        return True
    return bool(line_hint.isdigit() and item.line_number is not None and int(item.line_number) == int(line_hint))


def _is_matching_ledger_open_item(item: Any, reference_type: str, reference_document: str) -> bool:
    """Return whether a ledger open item matches the requested document."""
    return (
        item.document_type == reference_type
        and (item.document_id == reference_document or item.document_no == reference_document)
        and item.outstanding > 0
    )


def _record_open_item_reference(
    validated_row: dict[str, Any], reference_type: str, item: Any, *, include_open_item_id: bool
) -> None:
    """Store the canonical open-item reference in an imported row."""
    validated_row["reference_type"] = reference_type
    if include_open_item_id:
        validated_row["reference_open_item_id"] = str(item.id)
    validated_row["reference_document"] = str(item.document_no or item.document_id)


def _append_open_item_reference_error(errors: list[dict[str, Any]], row_no: int, field: str, message: str) -> None:
    """Append a structured error produced while resolving an open-item reference."""
    errors.append({"row": row_no, "field": field, "message": message})


def _resolve_ledger_open_item_fallback(
    *,
    validated_row: dict[str, Any],
    errors: list[dict[str, Any]],
    row_no: int,
    company_id: str,
    party_type: str | None,
    party_id: Any,
    reference_type: str,
    reference_document: str,
    line_hint: str = "",
) -> bool:
    """Resolve a reference from the ledger when no materialized open item exists."""
    ledger_matches = _ledger_open_item_matches(
        company_id=company_id,
        party_type=party_type,
        party_id=party_id,
        reference_type=reference_type,
        reference_document=reference_document,
        line_hint=line_hint,
    )
    if len(ledger_matches) == 1:
        _record_open_item_reference(validated_row, reference_type, ledger_matches[0], include_open_item_id=False)
        return True
    if len(ledger_matches) > 1:
        _append_open_item_reference_error(
            errors,
            row_no,
            "reference_line",
            _("La referencia es ambigua; indique la línea del documento."),
        )
        return True
    return False


def _validate_open_item_reference(
    row: dict[str, Any], validated_row: dict[str, Any], row_no: int, company_id: str, errors: list[dict[str, Any]]
) -> None:
    """Resolve an optional AP/AR reference without applying it during import."""
    reference_type = _normalize_reference_type(row.get("reference_type"))
    reference_document = str(
        row.get("reference_document") or row.get("reference_name") or row.get("reference_id") or ""
    ).strip()
    if not reference_type and not reference_document:
        return
    if not reference_type or not reference_document:
        _append_open_item_reference_error(
            errors, row_no, "reference_type", _("Tipo y documento de referencia deben indicarse juntos.")
        )
        return
    party_type = validated_row.get("party_type") or _normalize_party_type(row.get("party_type"))
    reference_type = _resolve_open_item_reference_type(reference_type, party_type)
    party_id = validated_row.get("party") or row.get("party")
    line_hint = str(row.get("reference_line") or "").strip()
    matches = _open_item_reference_query(
        company_id=company_id,
        reference_type=reference_type,
        reference_document=reference_document,
        party_type=party_type,
        party_id=party_id,
        line_hint=line_hint,
    ).all()
    if not matches and _resolve_ledger_open_item_fallback(
        validated_row=validated_row,
        errors=errors,
        row_no=row_no,
        company_id=company_id,
        party_type=party_type,
        party_id=party_id,
        reference_type=reference_type,
        reference_document=reference_document,
        line_hint=line_hint,
    ):
        return
    if not matches:
        _append_open_item_reference_error(
            errors, row_no, "reference_document", _("El documento abierto no existe o no tiene saldo.")
        )
        return
    if len(matches) > 1:
        _append_open_item_reference_error(
            errors, row_no, "reference_line", _("La referencia es ambigua; indique la línea del documento.")
        )
        return
    _record_open_item_reference(validated_row, reference_type, matches[0], include_open_item_id=True)


def _validate_journal_entry_row(row: dict[str, Any], row_no: int, errors: list[dict[str, Any]]) -> None:
    """Validate debit and credit rules for imported journal lines."""
    debit_amount = Decimal(str(row.get("debit") or 0)) if _is_decimal(row.get("debit")) else Decimal(0)
    credit_amount = Decimal(str(row.get("credit") or 0)) if _is_decimal(row.get("credit")) else Decimal(0)
    if debit_amount == credit_amount == 0:
        errors.append({"row": row_no, "field": "debit", "message": _("Debe especificar un monto en Débito o Crédito.")})
    if debit_amount != 0 and credit_amount != 0:
        errors.append(
            {
                "row": row_no,
                "field": "debit",
                "message": _("No puede especificar Débito y Crédito en la misma línea."),
            }
        )


def _payment_reconciliation_party_context(
    doctype: str, context: dict[str, Any]
) -> tuple[str, str, ResponseReturnValue | None]:
    """Lee el tercero seleccionado en la pantalla de conciliación (#1399).

    El frontend envía ``filters.party_type`` y ``filters.party_id`` dentro del
    contexto. Se validan antes de procesar filas para que una hoja de otro
    tercero no se muestre como válida y falle al aplicar.
    """
    if doctype != "payment_reconciliation":
        return "", "", None
    raw_filters = context.get("filters") if isinstance(context, dict) else None
    if not isinstance(raw_filters, dict):
        return "", "", None
    party_type = str(raw_filters.get("party_type") or "").strip()
    party_id = str(raw_filters.get("party_id") or "").strip()
    if party_type and party_type not in {"customer", "supplier"}:
        return "", "", _invalid_payload_response("party_type", _("Tipo de tercero no válido."), 400)
    if party_id and not party_type:
        return "", "", _invalid_payload_response("party_type", _("Tipo de tercero no especificado."), 400)
    return party_type, party_id, None


def _payment_reconciliation_allocation_date(context: dict[str, Any]) -> date:
    """Resuelve la fecha de aplicación con el mismo default que el POST real."""
    raw_date = context.get("allocation_date")
    if raw_date in (None, ""):
        return date.today()
    return date.fromisoformat(str(raw_date))


def _append_payment_reconciliation_error(errors: list[dict[str, Any]], row_no: int, field: str, message: str) -> None:
    """Append a normalized payment reconciliation validation error."""
    errors.append({"row": row_no, "field": field, "message": message})


def _get_payment_reconciliation_payment(
    row: dict[str, Any], company_id: str, row_no: int, errors: list[dict[str, Any]]
) -> Any:
    """Load the payment and report when it is not valid for the company."""
    payment_id = str(row.get("payment_id") or "").strip()
    payment = database.session.get(PaymentEntry, payment_id)
    if payment is None or payment.company != company_id or payment.docstatus != 1:
        _append_payment_reconciliation_error(
            errors, row_no, "payment_id", _("El pago no existe para la compañía seleccionada.")
        )
    return payment


def _get_payment_reconciliation_reference(
    row: dict[str, Any], company_id: str, row_no: int, errors: list[dict[str, Any]]
) -> tuple[Any, str]:
    """Load the referenced document using its normalized document type."""
    reference_type = normalize_doctype(str(row.get("reference_type") or ""))
    model = PAYMENT_RECONCILIATION_MODELS.get(reference_type)
    if model is None:
        _append_payment_reconciliation_error(errors, row_no, "reference_type", _("Tipo de documento no conciliable."))
        return None, reference_type
    reference_id = str(row.get("reference_id") or "").strip()
    reference = database.session.get(model, reference_id)
    if reference is None or reference.docstatus != 1 or reference.company != company_id:
        _append_payment_reconciliation_error(
            errors, row_no, "reference_id", _("El documento de referencia no existe o no está aprobado.")
        )
        return None, reference_type
    actual_type = normalize_doctype(str(getattr(reference, "document_type", "") or ""))
    if actual_type != reference_type:
        _append_payment_reconciliation_error(
            errors, row_no, "reference_type", _("El subtipo del documento no coincide con la referencia.")
        )
        return None, reference_type
    return reference, reference_type


def _validate_payment_reconciliation_party(
    payment: Any, reference: Any, reference_type: str, row_no: int, errors: list[dict[str, Any]]
) -> None:
    """Ensure the payment and referenced document belong to the same party."""
    expected_party_type = "supplier" if reference_type.startswith("purchase_") else "customer"
    party_attribute = "supplier_id" if expected_party_type == "supplier" else "customer_id"
    expected_party_id = getattr(reference, party_attribute, None)
    if payment.party_type != expected_party_type or str(payment.party_id) != str(expected_party_id):
        _append_payment_reconciliation_error(
            errors, row_no, "reference_id", _("El documento de referencia no coincide con el tercero del pago.")
        )


def _payment_reconciliation_rate(
    row: dict[str, Any],
    payment: Any,
    reference: Any,
    row_no: int,
    errors: list[dict[str, Any]],
    allocation_date: date | None = None,
) -> Decimal:
    """Resuelve la tasa histórica usada por la aplicación, no la declarada."""
    document_currency = getattr(reference, "transaction_currency", None)
    payment_currency = getattr(payment, "currency", None)
    if not document_currency or not payment_currency or document_currency == payment_currency:
        return Decimal("1")
    raw_rate = row.get("payment_exchange_rate")
    if not (_is_decimal(raw_rate) and Decimal(str(raw_rate)) > 0):
        _append_payment_reconciliation_error(
            errors, row_no, "payment_exchange_rate", _("Se requiere una tasa para monedas distintas.")
        )
        return Decimal("1")
    from cacao_accounting.document_flow.payment import _require_available_reconciliation_rate

    try:
        return _require_available_reconciliation_rate(
            document_currency,
            payment_currency,
            Decimal(str(raw_rate)),
            allocation_date or date.today(),
        )
    except ValueError as exc:
        _append_payment_reconciliation_error(errors, row_no, "payment_exchange_rate", str(exc))
        return Decimal("1")


def _reconciliation_available(
    cache: dict[str, Decimal] | None, key: str, current: Decimal
) -> tuple[Decimal, dict[str, Decimal] | None]:
    """Devuelve el saldo disponible por clave, inicializando el acumulador."""
    if cache is None:
        return current, None
    if key not in cache:
        cache[key] = current
    return cache[key], cache


def _currency_precision_error_message(currency: str | None) -> str:
    """Mensaje accionable para una moneda sin precisión configurada."""
    return _("La moneda %(currency)s no tiene una precisión decimal configurada válida.") % {
        "currency": currency or _("desconocida")
    }


def _validate_payment_reconciliation_amounts(
    row: dict[str, Any],
    payment: Any,
    reference: Any,
    rate: Decimal,
    row_no: int,
    errors: list[dict[str, Any]],
    payment_remaining: dict[str, Decimal] | None = None,
    document_remaining: dict[str, Decimal] | None = None,
) -> None:
    """Validate allocated amount against document and payment outstanding balances."""
    from cacao_accounting.document_flow.payment import compute_outstanding_amount, compute_payment_unallocated_amount

    allocated = Decimal(str(row["allocated_amount"])) if _is_decimal(row.get("allocated_amount")) else Decimal("0")
    discount = Decimal(str(row["discount_amount"])) if _is_decimal(row.get("discount_amount")) else Decimal("0")
    gain_loss = Decimal(str(row["gain_loss_amount"])) if _is_decimal(row.get("gain_loss_amount")) else Decimal("0")
    if allocated <= 0:
        return
    # #1204: el flujo de aplicación rechaza ajustes que igualan o superan el monto.
    if discount + gain_loss >= allocated:
        _append_payment_reconciliation_error(
            errors,
            row_no,
            "discount_amount",
            _("El descuento + diferencia de cambio no puede ser igual o mayor al monto aplicado."),
        )
        return

    # #1205: acumula el saldo por documento y por pago a medida que avanzan las
    # filas del lote; solo una fila aceptada consume.
    document_key = str(getattr(reference, "id", ""))
    document_available, document_remaining = _reconciliation_available(
        document_remaining, document_key, compute_outstanding_amount(reference)
    )
    try:
        document_ok = not _allocation_exceeds(allocated, document_available, getattr(reference, "transaction_currency", None))
    except CurrencyPrecisionError:
        _append_payment_reconciliation_error(
            errors,
            row_no,
            "allocated_amount",
            _currency_precision_error_message(getattr(reference, "transaction_currency", None)),
        )
        return
    if not document_ok:
        _append_payment_reconciliation_error(
            errors, row_no, "allocated_amount", _("El monto aplicado excede el saldo pendiente del documento.")
        )

    consumed = max(allocated - discount - gain_loss, Decimal("0")) * rate
    payment_key = str(getattr(payment, "id", ""))
    payment_available, payment_remaining = _reconciliation_available(
        payment_remaining, payment_key, compute_payment_unallocated_amount(payment)
    )
    try:
        payment_ok = not _allocation_exceeds(consumed, payment_available, getattr(payment, "currency", None))
    except CurrencyPrecisionError:
        _append_payment_reconciliation_error(
            errors,
            row_no,
            "allocated_amount",
            _currency_precision_error_message(getattr(payment, "currency", None)),
        )
        return
    if not payment_ok:
        _append_payment_reconciliation_error(
            errors, row_no, "allocated_amount", _("El monto aplicado excede el saldo disponible del pago.")
        )

    if document_ok and payment_ok:
        if document_remaining is not None:
            document_remaining[document_key] = document_available - allocated
        if payment_remaining is not None:
            payment_remaining[payment_key] = payment_available - consumed


def _validate_payment_reconciliation_row(
    row: dict[str, Any],
    row_no: int,
    company_id: str,
    errors: list[dict[str, Any]],
    *,
    party_type: str = "",
    party_id: str = "",
    payment_remaining: dict[str, Decimal] | None = None,
    document_remaining: dict[str, Decimal] | None = None,
    allocation_date: date | None = None,
) -> None:
    """Validate payment/document identity before reconciliation is applied."""
    payment = _get_payment_reconciliation_payment(row, company_id, row_no, errors)
    if payment is not None and party_id and (payment.party_type != party_type or str(payment.party_id) != str(party_id)):
        _append_payment_reconciliation_error(
            errors,
            row_no,
            "payment_id",
            _("El pago no coincide con el tercero seleccionado en la conciliación."),
        )
    reference, reference_type = _get_payment_reconciliation_reference(row, company_id, row_no, errors)
    if reference is not None and payment is not None:
        from cacao_accounting.document_flow.payment import _payment_type_matches_source

        if not _payment_type_matches_source(str(payment.payment_type or ""), reference_type):
            _append_payment_reconciliation_error(
                errors,
                row_no,
                "payment_id",
                _("El tipo de pago no coincide con el documento de referencia."),
            )
        _validate_payment_reconciliation_party(payment, reference, reference_type, row_no, errors)
        rate = _payment_reconciliation_rate(row, payment, reference, row_no, errors, allocation_date=allocation_date)
        _validate_payment_reconciliation_amounts(
            row,
            payment,
            reference,
            rate,
            row_no,
            errors,
            payment_remaining=payment_remaining,
            document_remaining=document_remaining,
        )
    allocated = row.get("allocated_amount")
    if _is_decimal(allocated) and Decimal(str(allocated)) <= 0:
        _append_payment_reconciliation_error(
            errors, row_no, "allocated_amount", _("El monto aplicado debe ser mayor que cero.")
        )


def _error_response(message: str, status_code: int) -> ResponseReturnValue:
    """Build a simple API error response."""
    return jsonify({"error": message}), status_code


def _invalid_payload_response(field: str, message: str, status_code: int = 200) -> ResponseReturnValue:
    """Build a validation response for request-level payload errors."""
    return jsonify({"valid": False, "errors": [{"row": None, "field": field, "message": message}]}), status_code


def _validation_result_response(
    errors: list[dict[str, Any]],
    validated_rows: list[dict[str, Any]],
) -> ResponseReturnValue:
    """Build the final line validation result response."""
    return jsonify({"valid": len(errors) == 0, "rows": validated_rows if len(errors) == 0 else [], "errors": errors})
