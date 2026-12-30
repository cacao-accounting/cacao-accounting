# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Rutas para el servicio de importación."""

import os
import csv
import io
from uuid import uuid4
from cacao_accounting.exceptions import flash_error
from flask import (
    Blueprint,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    current_app,
    abort,
    send_file,
)
from flask_login import login_required, current_user
from flask_babel import get_locale
from werkzeug.utils import secure_filename
from cacao_accounting.database import BankAccount, Book, NamingSeries, database
from sqlalchemy import or_
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.imports.csv_dialect import (
    CSV_SAMPLE_BYTES,
    contains_unquoted_tab,
    contains_unquoted_tab_in_stream,
    csv_sample_from_bytes,
    parse_csv_rows,
    sniff_csv_dialect,
)
from cacao_accounting.imports.models import ImportBatch
from cacao_accounting.imports.services.import_service import ImportService
from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.decorators import exige_acceso_compania, modulo_activo
from cacao_accounting.runtime_mode import is_desktop_mode

from typing import Any

from cacao_accounting.i18n import _, _l

EL_ESTADO_ACTUAL_DEL_LOTE_NO_PERMITE_ESTA_ACCION = "El estado actual del lote no permite esta acción."

_MAGIC_EXCEPTION: type[BaseException] = ImportError


def _load_magic() -> Any:
    """Devuelve ``python-magic`` o ``None`` si no se puede importar."""
    from cacao_accounting.logs import log

    global _MAGIC_EXCEPTION

    try:
        import magic as _modulo
    except Exception as exc:  # noqa: BLE001 - libmagic puede faltar o su DLL fallar al cargar
        log.warning("No se pudo importar python-magic: {}.", exc)
        return None
    _MAGIC_EXCEPTION = _modulo.MagicException
    return _modulo


imports = Blueprint("imports", __name__, template_folder="templates")

_ENDPOINT_IMPORTS_DETAIL = "imports.detail"
_ENDPOINT_IMPORTS_NEW = "imports.new"
_INVALID_FILE_TYPE_MSG = _l("Error al validar el tipo de archivo")
_PROCESSED_IMPORT_STATUSES = {4, 5, 6, 8}


def check_desktop_mode():
    """Abortar con 403 si el sistema está en modo escritorio."""
    if is_desktop_mode():
        abort(403)


def check_permission(action):
    """Verifica permisos para el módulo de importación."""
    p = Permisos(modulo=obtener_id_modulo_por_nombre("imports"), usuario=current_user.id)
    if not getattr(p, action, False):
        abort(403)


def _batch_or_404(batch_id: str, action: str = "consultar") -> ImportBatch:
    """Load a batch only after validating the user's company scope."""
    batch = ImportBatch.query.get_or_404(batch_id)
    exige_acceso_compania("imports", batch.company_id, action)
    return batch


def _resolve_company_book(company_id: str, book_value: str | None) -> Book | None:
    """Resolve a book only when it belongs to the selected company."""
    if not book_value:
        return None
    return database.session.execute(
        database.select(Book).where(
            Book.entity == company_id,
            or_(Book.id == book_value, Book.code == book_value),
        )
    ).scalar_one_or_none()


def _import_sequence_error(sequence_id: str | None, record_type: str | None, company_id: str | None) -> str | None:
    """Return a validation message when a selected series does not match the batch."""
    if not sequence_id:
        return None
    series = database.session.get(NamingSeries, sequence_id)
    if not series or series.entity_type != record_type:
        return _("La serie seleccionada no coincide con el tipo de documento.")
    if series.company != company_id:
        return _("La serie seleccionada no pertenece a la compañía indicada.")
    return None


@imports.before_request
def before_request():
    """Ejecutar verificaciones previas a cada solicitud."""
    check_desktop_mode()


@imports.route("/")
@modulo_activo("imports")
@login_required
def index():
    """Listado de lotes de importación."""
    check_permission("consultar")
    permission = Permisos(modulo=obtener_id_modulo_por_nombre("imports"), usuario=current_user.id)
    companies = permission.obtener_companias_autorizadas() if permission.consultar else []
    batches = ImportBatch.query.filter(ImportBatch.company_id.in_(companies)).order_by(ImportBatch.created.desc()).all()
    return render_template("imports/index.html", batches=batches)


@imports.route("/new", methods=["GET", "POST"])
@modulo_activo("imports")
@login_required
def new():
    """Crear un nuevo lote de importación."""
    check_permission("crear")
    if request.method == "POST":
        company_id = request.form.get("company_id")
        record_type = request.form.get("record_type")
        accounting_book_id = request.form.get("accounting_book_id") or None
        sequence_id = request.form.get("sequence_id") or None
        sequence_error = _import_sequence_error(sequence_id, record_type, company_id)

        if not company_id or not record_type or sequence_error:
            flash(sequence_error or _("Debe seleccionar compañía y tipo de registro."), "danger")
            return redirect(url_for(_ENDPOINT_IMPORTS_NEW))

        if record_type not in ImportService.ADAPTERS:
            flash(_("Tipo de registro no soportado: %(record_type)s") % {"record_type": record_type}, "danger")
            return redirect(url_for(_ENDPOINT_IMPORTS_NEW))

        exige_acceso_compania("imports", company_id, "crear")

        if record_type != "journal_entry" and accounting_book_id:
            flash(_("El libro contable solo se permite para comprobantes contables."), "danger")
            return redirect(url_for(_ENDPOINT_IMPORTS_NEW))

        book = _resolve_company_book(company_id, accounting_book_id)
        if accounting_book_id and not book:
            flash(_("El libro contable no pertenece a la compañía seleccionada."), "danger")
            return redirect(url_for(_ENDPOINT_IMPORTS_NEW))
        if book:
            accounting_book_id = book.code

        batch = ImportBatch(
            company_id=company_id,
            record_type=record_type,
            sequence_id=sequence_id,
            accounting_book_id=accounting_book_id,
            import_status=0,
            created_by=current_user.id,
        )
        database.session.add(batch)
        database.session.commit()
        return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch.id))

    record_type_groups = [
        {
            "label": _("Source to Pay"),
            "items": [
                {"value": "purchase_request", "label": _("Solicitud de Compra")},
                {"value": "purchase_quotation", "label": _("Solicitud de Cotización")},
                {"value": "supplier_quotation", "label": _("Cotización de Proveedor")},
                {"value": "purchase_order", "label": _("Orden de Compra")},
                {"value": "purchase_receipt", "label": _("Recepción de Compra")},
                {"value": "purchase_invoice", "label": _("Factura de Compra")},
            ],
        },
        {
            "label": _("Order to Cash"),
            "items": [
                {"value": "sales_request", "label": _("Pedido de Venta")},
                {"value": "sales_quotation", "label": _("Cotización de Venta")},
                {"value": "sales_order", "label": _("Orden de Venta")},
                {"value": "delivery_note", "label": _("Nota de Entrega")},
                {"value": "sales_invoice", "label": _("Factura de Venta")},
            ],
        },
        {
            "label": _("Contabilidad y Maestros"),
            "items": [
                {"value": "journal_entry", "label": _("Comprobantes Contables")},
                {"value": "chart_of_accounts", "label": _("Catálogo de Cuentas")},
                {"value": "customer", "label": _("Clientes")},
                {"value": "vendor", "label": _("Proveedores")},
            ],
        },
        {
            "label": _("Caja y Bancos"),
            "items": [
                {"value": "bank_statement", "label": _("Extractos Bancarios")},
                {"value": "cash_forecast_entry", "label": _("Entradas de Pronóstico de Caja")},
            ],
        },
    ]
    return render_template(
        "imports/new.html",
        record_type_groups=record_type_groups,
    )


@imports.route("/<batch_id>")
@modulo_activo("imports")
@login_required
def detail(batch_id):
    """Detalle y vista previa de un lote de importación."""
    check_permission("consultar")
    batch = _batch_or_404(batch_id)
    service = ImportService()
    has_committed_documents, committed_rows = service.progress_summary(batch_id)
    preview_data = {}
    bank_account_labels = {}
    if batch.import_status >= 1 and batch.record_type in ImportService.ADAPTERS:  # Archivo cargado
        preview_data = service.preview(batch_id)
        if batch.record_type == "bank_statement":
            account_column = next(
                (index for index, column in enumerate(preview_data.get("columns", [])) if column == "bank_account_id"),
                None,
            )
            account_ids = {
                str(row[account_column]).strip()
                for row in preview_data.get("sample_rows", [])
                if account_column is not None and len(row) > account_column and row[account_column]
            }
            if account_ids:
                accounts = database.session.execute(
                    database.select(BankAccount).where(
                        BankAccount.id.in_(account_ids),
                        BankAccount.company == batch.company_id,
                    )
                ).scalars()
                bank_account_labels = {
                    account.id: (
                        f"{account.account_name} - {account.account_no}" if account.account_no else account.account_name
                    )
                    for account in accounts
                }

    return render_template(
        "imports/detail.html",
        batch=batch,
        preview=preview_data,
        bank_account_labels=bank_account_labels,
        has_committed_documents=has_committed_documents,
        committed_rows=committed_rows,
    )


_ALLOWED_MIMES = {
    "text/csv",
    "text/plain",
    "application/csv",
    "text/x-csv",
    "application/x-csv",
    "text/comma-separated-values",
    "text/x-comma-separated-values",
    "application/vnd.ms-excel",
    "application/msexcel",
    "application/x-msexcel",
    "application/x-ms-excel",
    "application/x-excel",
    "application/x-dos_ms_excel",
    "application/xls",
    "application/x-xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.oasis.opendocument.spreadsheet",
    "application/zip",
    "application/x-zip",
    "application/x-zip-compressed",
    "application/octet-stream",
    "application/x-empty",
}


def _extract_file_extension(filename: str) -> str:
    """Extract lowercase file extension, or empty string if none."""
    return filename.rsplit(".", 1)[1].lower() if "." in filename else ""


def _validate_mime_type(file: Any) -> bool:
    """Validate file MIME type using python-magic. Returns True if valid."""
    extension = _extract_file_extension(getattr(file, "filename", ""))
    if is_desktop_mode():
        csv_valid = extension != "csv" or _valid_csv_tab_policy(file)
        if not csv_valid:
            flash(str(_INVALID_FILE_TYPE_MSG), "danger")
        return csv_valid
    magic_modulo = _load_magic()
    if magic_modulo is None:
        chunk = file.read(CSV_SAMPLE_BYTES)
        file.seek(0)
        if extension == "csv" and _valid_csv_fallback(chunk, file):
            return True
        if extension in {"xlsx", "ods"} and chunk.startswith(b"PK"):
            return True
        if extension == "xls" and chunk.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            return True
        flash(_("Tipo de archivo no válido"), "danger")
        return False
    try:
        chunk = file.read(2048)
        file.seek(0)
        mime = magic_modulo.from_buffer(chunk, mime=True)
    except (ImportError, OSError, _MAGIC_EXCEPTION):
        flash(str(_INVALID_FILE_TYPE_MSG), "danger")
        return False
    if mime not in _ALLOWED_MIMES:
        flash(_("Tipo de archivo no válido"), "danger")
        return False
    csv_valid = extension != "csv" or _valid_csv_tab_policy(file)
    if not csv_valid:
        flash(str(_INVALID_FILE_TYPE_MSG), "danger")
    return csv_valid


def _valid_csv_fallback(chunk: bytes, file: Any | None = None) -> bool:
    """Validate minimal CSV structure when python-magic is unavailable."""
    try:
        text = csv_sample_from_bytes(chunk)
    except UnicodeDecodeError:
        return False
    if not text.strip():
        return False
    try:
        dialect = sniff_csv_dialect(text)
        # La tabulación solo es contenido válido dentro de un campo citado;
        # fuera de comillas sería un delimitador que el lector no soporta.
        if contains_unquoted_tab(text, dialect):
            return False
        rows = parse_csv_rows(text, dialect)
    except (csv.Error, ValueError):
        return False
    if file is not None and _file_has_unquoted_tab(file, dialect):
        return False
    return bool(rows and any(cell.strip() for row in rows for cell in row))


def _valid_csv_tab_policy(file: Any) -> bool:
    """Aplica el contrato de tabulaciones al CSV completo tras validar su MIME."""
    try:
        file.seek(0)
        text = csv_sample_from_bytes(file.read(CSV_SAMPLE_BYTES))
    except (OSError, UnicodeDecodeError):
        return False
    finally:
        file.seek(0)
    dialect = sniff_csv_dialect(text)
    return not contains_unquoted_tab(text, dialect) and not _file_has_unquoted_tab(file, dialect)


def _file_has_unquoted_tab(file: Any, dialect: Any) -> bool:
    """Escanea el CSV completo con decodificación y saltos universales."""
    text_stream = None
    try:
        file.seek(0)
        text_stream = io.TextIOWrapper(file.stream, encoding="utf-8-sig", newline=None)
        return contains_unquoted_tab_in_stream(text_stream, dialect)
    except (OSError, UnicodeDecodeError):
        return True
    finally:
        if text_stream is not None:
            text_stream.detach()
        file.seek(0)


def _persist_uploaded_file(file: Any, batch_id: str, filename: str) -> str:
    """Save file to the imports directory and return the full path."""
    safe_batch_id = secure_filename(str(batch_id))
    import_dir = os.path.join(current_app.instance_path, "imports", safe_batch_id)
    os.makedirs(import_dir, exist_ok=True)
    file_path = os.path.join(import_dir, filename)
    file.save(file_path)
    return file_path


@imports.route("/<batch_id>/upload", methods=["POST"])
@modulo_activo("imports")
@login_required
def upload(batch_id):
    """Subir un archivo a un lote de importación."""
    check_permission("actualizar")
    batch = _batch_or_404(batch_id, "editar")
    if batch.record_type not in ImportService.ADAPTERS:
        flash(_("Tipo de registro no soportado: %(record_type)s") % {"record_type": batch.record_type}, "danger")
        return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))
    if batch.import_status in _PROCESSED_IMPORT_STATUSES or batch.success_rows or batch.processed_rows:
        flash(_(EL_ESTADO_ACTUAL_DEL_LOTE_NO_PERMITE_ESTA_ACCION), "warning")
        return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))
    file = request.files.get("file")
    if not file or not file.filename:
        return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))

    filename = secure_filename(file.filename)
    extension = _extract_file_extension(filename)
    if extension not in ["csv", "xls", "xlsx", "ods"]:
        flash(_("Formato de archivo no soportado"), "danger")
        return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))

    if not _validate_mime_type(file):
        return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))

    stored_filename = f"{uuid4().hex}_{filename}"
    file_path = _persist_uploaded_file(file, batch.id, stored_filename)
    if not ImportService().replace_source(
        batch.id,
        filename=filename,
        source_format=extension,
        source_path=file_path,
    ):
        try:
            os.remove(file_path)
        except OSError:
            pass
        flash(_(EL_ESTADO_ACTUAL_DEL_LOTE_NO_PERMITE_ESTA_ACCION), "warning")
        return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))

    flash(_("Archivo cargado correctamente"), "success")
    return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))


@imports.route("/<batch_id>/validate", methods=["POST"])
@modulo_activo("imports")
@login_required
def validate(batch_id):
    """Ejecutar la validación del archivo subido."""
    check_permission("validar")
    _batch_or_404(batch_id, "editar")
    service = ImportService()
    if not service.validate(batch_id):
        flash(_(EL_ESTADO_ACTUAL_DEL_LOTE_NO_PERMITE_ESTA_ACCION), "warning")
    return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))


@imports.route("/<batch_id>/execute", methods=["POST"])
@modulo_activo("imports")
@login_required
def execute(batch_id):
    """Ejecutar el proceso de importación."""
    check_permission("autorizar")
    _batch_or_404(batch_id, "autorizar")
    service = ImportService()
    if service.execute(batch_id):
        flash(_("Importación iniciada"), "info")
    else:
        flash(_(EL_ESTADO_ACTUAL_DEL_LOTE_NO_PERMITE_ESTA_ACCION), "warning")
    return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))


@imports.route("/<batch_id>/cancel", methods=["POST"])
@modulo_activo("imports")
@login_required
def cancel(batch_id):
    """Solicitar la cancelación de un lote en proceso."""
    check_permission("anular")
    _batch_or_404(batch_id, "anular")
    service = ImportService()
    if service.cancel(batch_id):
        flash(_("Cancelación solicitada"), "warning")
    else:
        flash(_(EL_ESTADO_ACTUAL_DEL_LOTE_NO_PERMITE_ESTA_ACCION), "warning")
    return redirect(url_for(_ENDPOINT_IMPORTS_DETAIL, batch_id=batch_id))


def _plantilla_en_memoria(adapter, extension: str) -> tuple[io.BytesIO, str]:
    """Construye la plantilla de importación sobre un buffer en memoria.

    ``send_file`` mantiene el descriptor abierto hasta que el cuerpo se consume,
    por lo que un archivo temporal bajo ``instance_path`` no podía borrarse al
    terminar la petición y quedaba filtrado en el árbol de la aplicación
    (#1678). Generar en memoria elimina el disco del camino de descarga.
    """
    columnas = adapter.localized_columns(str(get_locale()))
    cuerpo = io.BytesIO()
    match extension:
        case "xlsx":
            import openpyxl

            libro = openpyxl.Workbook()
            libro.active.append(columnas)
            libro.save(cuerpo)
            mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        case "ods":
            from odf import opendocument, table as odf_table
            from odf.text import P as odf_paragraph

            doc = opendocument.OpenDocumentSpreadsheet()
            tabla = odf_table.Table(name="Template")
            doc.spreadsheet.addElement(tabla)
            fila = odf_table.TableRow()
            tabla.addElement(fila)
            for columna in columnas:
                celda = odf_table.TableCell(valuetype="string")
                celda.addElement(odf_paragraph(text=columna))
                fila.addElement(celda)
            doc.save(cuerpo)
            mimetype = "application/vnd.oasis.opendocument.spreadsheet"
        case _:
            cuerpo.write(",".join(columnas).encode("utf-8"))
            mimetype = "text/csv"
    # Sin esto el buffer se entrega desde el final de la escritura y el cuerpo sale vacío.
    cuerpo.seek(0)
    return cuerpo, mimetype


@imports.route("/template/<record_type>")
@modulo_activo("imports")
@login_required
def download_template(record_type):
    """Generar y descargar plantilla de importación."""
    check_permission("consultar")
    fmt = request.args.get("format", "csv").lower()
    service = ImportService()
    try:
        adapter = service._get_adapter(record_type)
        extension = fmt if fmt in {"xlsx", "ods"} else "csv"
        output_name = secure_filename(f"template_{record_type}.{extension}")
        cuerpo, mimetype = _plantilla_en_memoria(adapter, extension)
        return send_file(cuerpo, as_attachment=True, download_name=output_name, mimetype=mimetype)

    except (ValueError, OSError) as e:
        flash_error(e)
        return redirect(url_for("imports.index"))
